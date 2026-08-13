"""Run one bounded, read-only buyer-research batch from an accepted TeamRun.

The operator supplies only tenant and completed TeamRun identifiers.  Company
names, source URLs, and search terms are loaded from the already accepted
AccountResearcher Artifact and cannot be overridden by command-line input.

This command performs public read-only discovery/fetch operations and bounded
SourceVerifier proposals.  It never persists an Artifact, grants account
qualification, creates a Journey/page/channel, or sends to a third party.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from argparse import ArgumentParser
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError

from growth_runtime import live_research_official_search as official_search
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryVariantV2,
    AccountDiscoverySourceTypeV2,
)
from growth_runtime.live_research_batch_query_source import (
    LiveResearchBatchQuerySourceError,
    LiveResearchBatchQuerySourceV1,
    load_live_research_batch_query_source_v1,
)
from growth_runtime.live_research_official_batch import (
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
    LiveResearchOfficialBatchExecutionRequestV2,
    LiveResearchOfficialIssuerFetchError,
    LiveResearchOfficialIssuerFetchRequestV2,
    execute_live_research_official_batch_v2,
)
from growth_runtime.pilot_account_discovery import (
    build_pilot_official_evidence_target_from_disclosure,
    pilot_disclosure_query_terms_for_variant,
)
from growth_runtime.pilot_official_evidence import (
    PilotOfficialEvidenceBundleV1,
    PilotOfficialEvidenceError,
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)
from growth_runtime.pilot_source_verifier import (
    PilotSourceVerifierError,
    _evidence_facts,
    build_pilot_source_verifier_context_v1,
    run_pilot_source_verifier,
)
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
)
from providers.contracts import DataAuthorizationBasis
from providers.errors import LiveProviderError
from providers.live_source_fetch_contracts import SourcePolicyState
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureDiscoveryResultV1,
    OfficialDisclosureLookup,
)
from providers.official_public_document import OfficialPublicDocumentProvider

from .run_real_buyer_evidence_acceptance import (
    run_acceptance_source_verifier_model_v1,
)

_REQUIRED_CORE_PREDICATES = frozenset({"DIRECT_ACCOUNT_ROLE", "MAKE_OR_BUY"})


def _selected_official_variant(
    source: LiveResearchBatchQuerySourceV1,
) -> AccountDiscoveryQueryVariantV2:
    eligible = tuple(
        variant
        for variant in source.query_plan.variants
        if AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE in variant.source_types
    )
    selected = next(
        (
            variant
            for variant in eligible
            if variant.intent_code == "OFFICIAL_BUYER_EVIDENCE_DISCOVERY"
        ),
        eligible[0] if eligible else None,
    )
    if selected is None:
        raise CommandError(
            "LIVE_RESEARCH_BUYER_BATCH_OFFICIAL_VARIANT_REQUIRED: "
            "the accepted AccountResearcher plan has no official-disclosure variant"
        )
    return selected


def _build_batch_request_v2(
    source: LiveResearchBatchQuerySourceV1,
) -> LiveResearchOfficialBatchExecutionRequestV2:
    variant = _selected_official_variant(source)
    original = source.source_execution_request
    max_fetches = min(
        LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
        original.max_target_fetches,
        original.source_fetch_authority.max_fetch_attempts,
        original.official_public_document_fetch_authority.max_fetches_per_search,
    )
    return LiveResearchOfficialBatchExecutionRequestV2(
        organization_id=source.organization_id,
        team_run_id=source.team_run_ref,
        query_plan_ref=source.query_plan.plan_ref,
        query_plan_hash=source.query_plan_artifact_hash,
        query_plan_artifact_ref=source.query_plan_artifact_ref,
        query_plan_artifact_hash=source.query_plan_artifact_hash,
        variant_id=variant.variant_id,
        allowed_regions=tuple(variant.regions),
        discovery_request=OfficialDisclosureDiscoveryRequestV1(
            query_terms=pilot_disclosure_query_terms_for_variant(variant),
            date_from=original.date_from,
            date_to=original.date_to,
            max_results=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
        ),
        discovery_document_limit=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
        max_issuer_verifications=max_fetches,
        max_source_fetches=max_fetches,
        source_fetch_authority_ref=source.source_fetch_authority_ref,
        source_fetch_authority_hash=source.source_fetch_authority_hash,
        excluded_issuer_key_refs=(),
        qualification_grant_count=0,
        journey_write_count=0,
        page_write_count=0,
        channel_write_count=0,
        provider_send_count=0,
        customer_side_effect_count=0,
        external_side_effect_count=0,
    )


def _derived_receipt_key(root_key: bytes, label: bytes) -> bytes:
    return hmac.new(
        root_key,
        b"showra-live-official-research-v1\0" + label,
        hashlib.sha256,
    ).digest()


def _formal_root_receipt_key(
    source: LiveResearchBatchQuerySourceV1,
) -> tuple[bytes, str]:
    configured = (
        os.environ.get("GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY", "").strip()
        or os.environ.get("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", "").strip()
    )
    if len(configured.encode()) < 32:
        raise CommandError(
            "LIVE_RESEARCH_BUYER_BATCH_RECEIPT_KEY_REQUIRED: configure the same durable "
            "official research receipt key used by the source TeamRun"
        )
    root_key = configured.encode()
    key_version = os.environ.get(
        "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION",
        "v1",
    ).strip()
    authority = source.source_execution_request.source_fetch_authority
    if (
        not key_version
        or authority.receipt_key_version != key_version
        or authority.receipt_key_sha256 != f"sha256:{hashlib.sha256(root_key).hexdigest()}"
    ):
        raise CommandError(
            "LIVE_RESEARCH_BUYER_BATCH_RECEIPT_KEY_MISMATCH: current receipt key "
            "does not match the frozen source authority"
        )
    return root_key, key_version


@contextmanager
def _build_live_research_buyer_batch_providers_v1(
    source: LiveResearchBatchQuerySourceV1,
) -> Iterator[tuple[OfficialDisclosureLookup, OfficialPublicDocumentProvider]]:
    """Build the exact formal read-only adapters under the frozen root key."""

    root_key, key_version = _formal_root_receipt_key(source)
    fetch_authority = source.source_execution_request.source_fetch_authority
    lookup = OfficialDisclosureLookup(
        receipt_hmac_key=_derived_receipt_key(root_key, b"cninfo-discovery"),
        receipt_key_id="live-official-disclosure-search-receipt-key",
        receipt_key_version=key_version,
    )
    fetch_provider = OfficialPublicDocumentProvider(
        provider_id="official-public-document-v2",
        origin_source_id="cninfo-official-public-documents",
        terms_uri=official_search._TERMS_URI,
        terms_content_hash=official_search._TERMS_HASH,
        source_policy_version="live-official-disclosure-pdf-policy-v1",
        source_policy_hash=official_search._SOURCE_POLICY_HASH,
        network_policy_version="live-official-disclosure-read-only-egress-v1",
        network_policy_hash=official_search._NETWORK_POLICY_HASH,
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=official_search._ROUTES,
        receipt_hmac_key=_derived_receipt_key(root_key, b"official-pdf-fetch"),
        receipt_key_id="live-official-document-fetch-receipt-key",
        receipt_key_version=key_version,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        max_response_bytes=fetch_authority.max_response_bytes,
        max_pdf_pages=fetch_authority.max_pdf_pages,
        max_projection_pages=fetch_authority.max_projection_pages,
        max_sanitized_text_bytes=200_000,
        timeout_seconds=30,
        retention_days=30,
    )
    with lookup, fetch_provider:
        yield lookup, fetch_provider


def _fetch_callback(
    *,
    source: LiveResearchBatchQuerySourceV1,
    variant: AccountDiscoveryQueryVariantV2,
    lookup_provider: OfficialDisclosureLookup,
    provider: OfficialPublicDocumentProvider,
    discovery_result_holder: dict[str, OfficialDisclosureDiscoveryResultV1],
):
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=variant.product_terms,
        application_terms=variant.application_terms,
    )

    def fetch(
        request: LiveResearchOfficialIssuerFetchRequestV2,
    ) -> PilotOfficialEvidenceBundleV1:
        try:
            discovery_result = discovery_result_holder["result"]
            target = build_pilot_official_evidence_target_from_disclosure(
                request.selected_target,
                discovery_result,
                provider=lookup_provider,
                query_plan=source.query_plan,
                query_plan_artifact_ref=source.query_plan_artifact_ref,
                query_plan_artifact_hash=source.query_plan_artifact_hash,
                variant_id=variant.variant_id,
            )
            return fetch_pilot_official_evidence_v1(
                target,
                provider=provider,
                queries=queries,
                organization_id=source.organization_id,
            )
        except LiveProviderError as exc:
            raise LiveResearchOfficialIssuerFetchError(
                exc.code,
                "the official issuer document fetch failed at the Provider boundary",
                ambiguous=exc.retryable,
            ) from exc
        except PilotOfficialEvidenceError as exc:
            raise LiveResearchOfficialIssuerFetchError(
                exc.reason_code,
                "the official issuer document did not form valid bounded evidence",
                ambiguous=False,
            ) from exc

    return fetch


def _business_write_snapshot(organization_id: str | UUID) -> dict[str, int]:
    """Read every downstream table that this report-only command must not mutate."""

    from journeys.models import (
        ChannelEndpoint,
        DeliveryAttempt,
        PersonalizedPageVersion,
        ProspectJourney,
    )
    from market_research.models import (
        ShadowQualificationDecision,
        SourceEvidenceSnapshot,
    )
    from team_runtime.models import AgentArtifact

    organization_uuid = UUID(str(organization_id).removeprefix("organization:"))
    scoped = {"organization_id": organization_uuid}
    return {
        "agent_artifact": AgentArtifact.objects.filter(**scoped).count(),
        "source_evidence_snapshot": SourceEvidenceSnapshot.objects.filter(**scoped).count(),
        "shadow_qualification_decision": (
            ShadowQualificationDecision.objects.filter(**scoped).count()
        ),
        "prospect_journey": ProspectJourney.objects.filter(**scoped).count(),
        "personalized_page_version": (PersonalizedPageVersion.objects.filter(**scoped).count()),
        "channel_endpoint": ChannelEndpoint.objects.filter(**scoped).count(),
        "delivery_attempt": DeliveryAttempt.objects.filter(**scoped).count(),
    }


def _has_complete_core_evidence(bundle: PilotOfficialEvidenceBundleV1) -> bool:
    present = {
        item.predicate.value
        for item in bundle.evidence_index.predicate_evidence
        if any(evidence.official_excerpt is not None for evidence in item.evidence)
    }
    return _REQUIRED_CORE_PREDICATES.issubset(present)


def _unknowns_without_model() -> list[dict[str, object]]:
    return [
        {
            "predicate": predicate.value,
            "reason_codes": [
                "REQUIRED_CORE_OFFICIAL_EVIDENCE_INCOMPLETE",
                "SOURCE_VERIFIER_MODEL_CALL_SKIPPED",
            ],
        }
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    ]


async def _run_source_verifiers(
    issuer_results: list[dict[str, Any]],
) -> tuple[list[dict[str, object]], int]:
    projections: list[dict[str, object]] = []
    total_model_requests = 0
    for terminal in issuer_results:
        raw_evidence = terminal.get("official_evidence")
        evidence = (
            None
            if raw_evidence is None
            else PilotOfficialEvidenceBundleV1.model_validate(raw_evidence)
        )
        terminal_without_evidence = {
            key: value for key, value in terminal.items() if key != "official_evidence"
        }
        if evidence is None:
            projections.append(
                {
                    "issuer_terminal": terminal_without_evidence,
                    "identity_status": "UNVERIFIED",
                    "region_status": "UNKNOWN",
                    "source_verifier_status": "SKIPPED_NO_COMPLETE_EVIDENCE",
                    "model_request_count": 0,
                    "facts": [],
                    "inferences": [],
                    "unknowns": _unknowns_without_model(),
                }
            )
            continue

        facts = [
            item.model_dump(mode="json")
            for item in _evidence_facts(evidence.evidence_index, evidence.citations)
        ]
        if not _has_complete_core_evidence(evidence):
            projections.append(
                {
                    "issuer_terminal": terminal_without_evidence,
                    "identity_status": "UNVERIFIED",
                    "region_status": "UNKNOWN",
                    "source_verifier_status": "SKIPPED_NO_COMPLETE_EVIDENCE",
                    "model_request_count": 0,
                    "facts": facts,
                    "inferences": [],
                    "unknowns": _unknowns_without_model(),
                    "official_evidence": evidence.model_dump(mode="json"),
                }
            )
            continue

        context = build_pilot_source_verifier_context_v1(
            evidence.evidence_index,
            candidate_name_hint=evidence.candidate_name_hint,
            candidate_name_hint_kind=evidence.candidate_name_hint_kind,
        )
        report = await run_pilot_source_verifier(
            evidence.evidence_index,
            context=context,
            citations=evidence.citations,
            model_runner=run_acceptance_source_verifier_model_v1,
        )
        if report.run_status != "PROPOSAL_READY" or report.model_request_count != 1:
            raise CommandError(
                "LIVE_RESEARCH_BUYER_BATCH_SOURCE_VERIFIER_NOT_TERMINAL: "
                "complete evidence must produce exactly one proposal request"
            )
        total_model_requests += report.model_request_count
        projections.append(
            {
                "issuer_terminal": terminal_without_evidence,
                "identity_status": "UNVERIFIED",
                "region_status": "UNKNOWN",
                "source_verifier_status": "PROPOSAL_READY",
                "model_request_count": report.model_request_count,
                "facts": [item.model_dump(mode="json") for item in report.facts],
                "inferences": [item.model_dump(mode="json") for item in report.inferences],
                "unknowns": [item.model_dump(mode="json") for item in report.unknowns],
                "source_verifier_report": report.model_dump(mode="json"),
                "official_evidence": evidence.model_dump(mode="json"),
            }
        )
    return projections, total_model_requests


class Command(BaseCommand):
    help = (
        "Run one bounded LIVE buyer-research batch from an accepted AccountResearcher "
        "TeamRun. Public read-only research only; no qualification, Journey, page, "
        "channel, or send writes."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--source-team-run-id", required=True)

    def handle(self, *args: object, **options: Any) -> None:
        del args
        organization_id = str(options["organization_id"])
        source_team_run_id = str(options["source_team_run_id"])
        try:
            organization_uuid = UUID(organization_id)
            source_team_run_uuid = UUID(source_team_run_id)
        except (TypeError, ValueError) as exc:
            raise CommandError(
                "--organization-id and --source-team-run-id must be canonical UUIDs"
            ) from exc
        if (
            str(organization_uuid) != organization_id
            or str(source_team_run_uuid) != source_team_run_id
        ):
            raise CommandError("--organization-id and --source-team-run-id must be canonical UUIDs")

        before = _business_write_snapshot(organization_uuid)
        try:
            source = load_live_research_batch_query_source_v1(
                organization_id=organization_uuid,
                team_run_id=source_team_run_uuid,
            )
            request = _build_batch_request_v2(source)
            variant = _selected_official_variant(source)
            with _build_live_research_buyer_batch_providers_v1(source) as (
                lookup,
                fetch_provider,
            ):
                discovery_result_holder: dict[str, OfficialDisclosureDiscoveryResultV1] = {}

                def lookup_and_remember(
                    discovery_request: OfficialDisclosureDiscoveryRequestV1,
                ) -> OfficialDisclosureDiscoveryResultV1:
                    discovery_result = lookup.discover(discovery_request)
                    discovery_result_holder["result"] = discovery_result
                    return discovery_result

                result = execute_live_research_official_batch_v2(
                    request,
                    lookup=lookup_and_remember,
                    verify_discovery_receipt=lookup.verify_discovery_receipt,
                    fetch=_fetch_callback(
                        source=source,
                        variant=variant,
                        lookup_provider=lookup,
                        provider=fetch_provider,
                        discovery_result_holder=discovery_result_holder,
                    ),
                )
            result_payload = result.model_dump(mode="json")
            issuer_results = list(result_payload["issuer_terminal_results"])
            candidate_reports, model_request_count = asyncio.run(
                _run_source_verifiers(issuer_results)
            )
        except CommandError:
            raise
        except (
            KeyError,
            LiveResearchBatchQuerySourceError,
            PilotSourceVerifierError,
            RuntimeError,
            TypeError,
            ValidationError,
            ValueError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        after = _business_write_snapshot(organization_uuid)
        deltas = {key: after[key] - before[key] for key in before}
        if any(deltas.values()):
            raise CommandError(f"LIVE_RESEARCH_BUYER_BATCH_UNEXPECTED_BUSINESS_WRITE: {deltas}")
        if model_request_count > LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2:
            raise CommandError(
                "LIVE_RESEARCH_BUYER_BATCH_MODEL_LIMIT_EXCEEDED: "
                "more than five issuer proposals were attempted"
            )

        output = {
            "schema_version": "showra.growth.live-research-buyer-batch-command.v1",
            "completion_status": "COMPLETED_READ_ONLY_BATCH",
            "execution_mode": "LIVE",
            "simulation": False,
            "candidate_identity_status": "UNVERIFIED",
            "candidate_region_scope_status": "UNKNOWN",
            "input_mode": "ACCEPTED_ACCOUNT_RESEARCHER_TEAM_RUN",
            "organization_id": source.organization_id,
            "source_team_run_ref": source.team_run_ref,
            "runtime_binding_ref": source.runtime_binding_ref,
            "mandate_ref": source.mandate_ref,
            "query_plan_artifact_ref": source.query_plan_artifact_ref,
            "query_plan_artifact_hash": source.query_plan_artifact_hash,
            "operator_company_input_count": 0,
            "operator_source_url_input_count": 0,
            "operator_query_input_count": 0,
            "batch_rounds": 1,
            "maximum_batch_rounds": 3,
            "max3_not_yet_scheduled": True,
            "round_scheduling_status": "MAX3_NOT_YET_SCHEDULED",
            "limits": {
                "documents_per_round": LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
                "issuer_verifications_per_round": (LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2),
            },
            "official_batch": result_payload,
            "candidate_reports": candidate_reports,
            "source_verifier_model_request_count": model_request_count,
            "facts": [
                {
                    "issuer_terminal": item["issuer_terminal"],
                    "items": item["facts"],
                }
                for item in candidate_reports
            ],
            "inferences": [
                {
                    "issuer_terminal": item["issuer_terminal"],
                    "items": item["inferences"],
                }
                for item in candidate_reports
            ],
            "unknowns": [
                {
                    "issuer_terminal": item["issuer_terminal"],
                    "items": item["unknowns"],
                }
                for item in candidate_reports
            ],
            "business_table_counts_before": before,
            "business_table_counts_after": after,
            "business_write_deltas": deltas,
            "artifact_persisted": False,
            "application_persisted": False,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "page_write_count": 0,
            "channel_write_count": 0,
            "delivery_attempt_write_count": 0,
            "provider_send_count": 0,
            "external_send_count": 0,
            "customer_side_effect_count": 0,
            "external_side_effect_count": 0,
        }
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
