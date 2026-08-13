"""Production adapter from the bounded official batch to the legacy V1 bridge.

The V2 batch is the only owner of public network calls.  Its legacy V1 result
is a deterministic compatibility projection used by the existing one-
candidate SearchStage/SourceVerifier V3 boundary; projecting it performs no
additional I/O and cannot promote an issuer key to a verified identity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from providers.contracts import DataAuthorizationBasis, canonical_sha256
from providers.errors import LiveProviderError
from providers.live_source_fetch_contracts import SourcePolicyState
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureDiscoveryResultV1,
    OfficialDisclosureLookup,
)
from providers.official_public_document import OfficialPublicDocumentProvider

from .live_research_official_batch import (
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
    LiveResearchOfficialBatchClaimStateV2,
    LiveResearchOfficialBatchExecutionRequestV2,
    LiveResearchOfficialBatchExecutionResultV2,
    LiveResearchOfficialIssuerFetchError,
    LiveResearchOfficialIssuerFetchRequestV2,
    execute_live_research_official_batch_v2,
)
from .live_research_official_search import (
    _NETWORK_POLICY_HASH,
    _ROUTES,
    _SOURCE_POLICY_HASH,
    _TERMS_HASH,
    _TERMS_URI,
    LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_SCHEMA_V1,
    CninfoOfficialSearchExecutorV1,
    LiveResearchOfficialSearchExecutionRequestV1,
    LiveResearchOfficialSearchExecutionResultV1,
    _derived_receipt_key,
    _has_required_buyer_evidence,
    _selected_official_variant,
)
from .pilot_account_discovery import (
    PilotOfficialDisclosureDiscoveryBatch,
    PilotOfficialEvidenceTarget,
    build_pilot_official_evidence_target_from_disclosure,
    pilot_disclosure_query_terms_for_variant,
)
from .pilot_official_evidence import (
    PilotOfficialEvidenceBundleV1,
    PilotOfficialEvidenceError,
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)


@dataclass(frozen=True, slots=True)
class LiveResearchOfficialBatchAdapterResultV2:
    """Atomic in-memory output committed by one Search-stage CAS."""

    legacy_result: LiveResearchOfficialSearchExecutionResultV1
    batch_result: LiveResearchOfficialBatchExecutionResultV2


class LiveResearchOfficialBatchSearchExecutorV2(Protocol):
    @property
    def receipt_key_version(self) -> str: ...

    @property
    def receipt_key_sha256(self) -> str: ...

    def execute(
        self,
        request: LiveResearchOfficialSearchExecutionRequestV1,
        *,
        excluded_issuer_key_refs: tuple[str, ...] = (),
    ) -> LiveResearchOfficialBatchAdapterResultV2: ...


def _legacy_discovery_projection(
    *,
    request: LiveResearchOfficialSearchExecutionRequestV1,
    discovery: OfficialDisclosureDiscoveryResultV1,
    lookup: OfficialDisclosureLookup,
) -> tuple[PilotOfficialDisclosureDiscoveryBatch, tuple[PilotOfficialEvidenceTarget, ...]]:
    variant = _selected_official_variant(request.query_plan)
    assert variant is not None
    targets = tuple(
        build_pilot_official_evidence_target_from_disclosure(
            target,
            discovery,
            provider=lookup,
            query_plan=request.query_plan,
            query_plan_artifact_ref=request.query_plan_artifact_ref,
            query_plan_artifact_hash=request.query_plan_artifact_hash,
            variant_id=variant.variant_id,
        )
        for target in discovery.targets
    )
    projected = PilotOfficialDisclosureDiscoveryBatch(
        query_plan_ref=request.query_plan.plan_ref,
        query_plan_hash=request.query_plan_artifact_hash,
        query_plan_artifact_ref=request.query_plan_artifact_ref,
        query_plan_artifact_hash=request.query_plan_artifact_hash,
        variant_id=variant.variant_id,
        query_terms=discovery.receipt.query_terms,
        disclosure_result_hash=discovery.result_hash,
        disclosure_receipt_ref=discovery.lookup_receipt_ref,
        disclosure_receipt_hash=discovery.lookup_receipt_payload_hash,
        upstream_total_record_count=discovery.receipt.upstream_total_record_count,
        returned_announcement_count=discovery.receipt.returned_announcement_count,
        targets=targets,
        official_document_target_count=len(targets),
        unique_issuer_name_hint_count=len(
            {
                target.issuer_name_hint or target.legal_name_hint
                for target in targets
                if target.issuer_name_hint or target.legal_name_hint
            }
        ),
    )
    return projected, targets


def project_live_research_official_batch_to_legacy_v1(
    *,
    request: LiveResearchOfficialSearchExecutionRequestV1,
    batch_result: LiveResearchOfficialBatchExecutionResultV2,
    discovery: PilotOfficialDisclosureDiscoveryBatch,
    legacy_targets: tuple[PilotOfficialEvidenceTarget, ...],
) -> LiveResearchOfficialSearchExecutionResultV1:
    """Project the first evidence-complete issuer without any provider call."""

    targets_by_candidate_ref = {item.candidate_ref: item for item in legacy_targets}
    successful = tuple(
        item
        for item in batch_result.issuer_terminal_results
        if item.terminal_fetch_claim.state is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED
    )
    verified_bundles = tuple(
        item.official_evidence for item in successful if item.official_evidence is not None
    )
    selected_terminal = next(
        (
            item
            for item in successful
            if item.official_evidence is not None
            and _has_required_buyer_evidence(item.official_evidence)
        ),
        None,
    )
    selected_target = (
        targets_by_candidate_ref[selected_terminal.selected_target.candidate_ref]
        if selected_terminal is not None
        else None
    )
    selected_evidence = (
        selected_terminal.official_evidence if selected_terminal is not None else None
    )
    selected_rank = (
        batch_result.issuer_terminal_results.index(selected_terminal) + 1
        if selected_terminal is not None
        else None
    )
    failures: list[str] = []
    for item in batch_result.issuer_terminal_results:
        if item.failure_code is not None:
            failures.append(item.failure_code)
        elif item.official_evidence is not None and not _has_required_buyer_evidence(
            item.official_evidence
        ):
            failures.append("REQUIRED_BUYER_EVIDENCE_INCOMPLETE")

    fetch_authority = request.source_fetch_authority
    payload = {
        "schema_version": LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_SCHEMA_V1,
        "organization_id": request.organization_id,
        "team_run_id": request.team_run_id,
        "execution_provider_version": LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1,
        "query_plan_ref": request.query_plan.plan_ref,
        "query_plan_hash": request.query_plan_artifact_hash,
        "query_plan_artifact_ref": request.query_plan_artifact_ref,
        "query_plan_artifact_hash": request.query_plan_artifact_hash,
        "mandate_official_document_fetch_authority_ref": (fetch_authority.mandate_authority_ref),
        "mandate_official_document_fetch_authority_hash": (fetch_authority.mandate_authority_hash),
        "mandate_official_research_cycle_authority_ref": (
            request.official_research_cycle_authority.authority_ref
            if request.official_research_cycle_authority is not None
            else None
        ),
        "mandate_official_research_cycle_authority_hash": (
            request.official_research_cycle_authority_hash
        ),
        "source_fetch_authority_ref": fetch_authority.authority_ref,
        "source_fetch_authority_hash": fetch_authority.authority_hash,
        "variant_id": batch_result.request.variant_id,
        "frozen_regions": request.allowed_regions,
        "candidate_region_scope_status": "UNKNOWN",
        "candidate_identity_status": "UNVERIFIED",
        "discovery": discovery,
        "selected_target": selected_target,
        "official_evidence": selected_evidence,
        "verified_evidence_bundles": verified_bundles,
        "discovery_provider_call_count": batch_result.discovery_provider_call_count,
        "source_fetch_attempt_count": batch_result.source_fetch_provider_call_count,
        "source_fetch_verified_document_count": batch_result.verified_document_count,
        "selected_target_rank": selected_rank,
        "attempted_target_count": batch_result.source_fetch_provider_call_count,
        "target_failure_codes": tuple(failures[:5]),
        "research_provider_call_count": batch_result.research_provider_call_count,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    return LiveResearchOfficialSearchExecutionResultV1(
        **payload,
        result_hash=canonical_sha256(payload).removeprefix("sha256:"),
    )


def assert_live_research_official_batch_legacy_projection_v2(
    *,
    legacy_result: LiveResearchOfficialSearchExecutionResultV1,
    batch_result: LiveResearchOfficialBatchExecutionResultV2,
) -> None:
    """Independently prove that only the first complete issuer reached V1."""

    successful_evidence = tuple(
        item.official_evidence
        for item in batch_result.issuer_terminal_results
        if item.terminal_fetch_claim.state is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED
        and item.official_evidence is not None
    )
    first_complete = next(
        (item for item in successful_evidence if _has_required_buyer_evidence(item)),
        None,
    )
    selected_terminal = (
        next(
            (
                item
                for item in batch_result.issuer_terminal_results
                if item.official_evidence == first_complete
            ),
            None,
        )
        if first_complete is not None
        else None
    )
    if (
        legacy_result.verified_evidence_bundles != successful_evidence
        or legacy_result.official_evidence != first_complete
        or (legacy_result.selected_target is None) != (first_complete is None)
        or (
            selected_terminal is not None
            and (
                legacy_result.selected_target is None
                or legacy_result.selected_target.candidate_ref
                != selected_terminal.selected_target.candidate_ref
                or legacy_result.selected_target.source_uri
                != selected_terminal.selected_target.official_pdf_url
                or legacy_result.selected_target_rank
                != batch_result.issuer_terminal_results.index(selected_terminal) + 1
            )
        )
        or legacy_result.discovery_provider_call_count != batch_result.discovery_provider_call_count
        or legacy_result.source_fetch_attempt_count != batch_result.source_fetch_provider_call_count
        or legacy_result.source_fetch_verified_document_count
        != batch_result.verified_document_count
        or legacy_result.research_provider_call_count != batch_result.research_provider_call_count
    ):
        raise ValueError("legacy official result is not the deterministic V2 batch projection")


class CninfoOfficialBatchSearchAdapterV2:
    """One CNInfo lookup plus one PDF attempt for each of at most five issuers."""

    def __init__(self, *, root_receipt_key: bytes, receipt_key_version: str) -> None:
        if len(root_receipt_key) < 32:
            raise ValueError("root_receipt_key must contain at least 32 bytes")
        self._root_receipt_key = bytes(root_receipt_key)
        self._receipt_key_version = receipt_key_version

    @property
    def receipt_key_version(self) -> str:
        return self._receipt_key_version

    @property
    def receipt_key_sha256(self) -> str:
        import hashlib

        return f"sha256:{hashlib.sha256(self._root_receipt_key).hexdigest()}"

    def execute(
        self,
        request: LiveResearchOfficialSearchExecutionRequestV1,
        *,
        excluded_issuer_key_refs: tuple[str, ...] = (),
    ) -> LiveResearchOfficialBatchAdapterResultV2:
        request = LiveResearchOfficialSearchExecutionRequestV1.model_validate(
            request.model_dump(mode="json")
        )
        variant = _selected_official_variant(request.query_plan)
        assert variant is not None
        query_terms = pilot_disclosure_query_terms_for_variant(variant)
        discovery_request = OfficialDisclosureDiscoveryRequestV1(
            query_terms=query_terms,
            date_from=request.date_from,
            date_to=request.date_to,
            max_results=10,
        )
        fetch_limit = min(
            LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
            request.max_target_fetches,
            request.source_fetch_authority.max_fetch_attempts,
        )
        batch_request = LiveResearchOfficialBatchExecutionRequestV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            query_plan_ref=request.query_plan.plan_ref,
            query_plan_hash=request.query_plan_artifact_hash,
            query_plan_artifact_ref=request.query_plan_artifact_ref,
            query_plan_artifact_hash=request.query_plan_artifact_hash,
            variant_id=variant.variant_id,
            allowed_regions=request.allowed_regions,
            discovery_request=discovery_request,
            max_issuer_verifications=fetch_limit,
            max_source_fetches=fetch_limit,
            source_fetch_authority_ref=request.source_fetch_authority.authority_ref,
            source_fetch_authority_hash=request.source_fetch_authority.authority_hash,
            official_research_cycle_authority=(request.official_research_cycle_authority),
            official_research_cycle_authority_ref=(
                request.official_research_cycle_authority.authority_ref
                if request.official_research_cycle_authority is not None
                else None
            ),
            official_research_cycle_authority_hash=(request.official_research_cycle_authority_hash),
            excluded_issuer_key_refs=excluded_issuer_key_refs,
        )
        queries = build_real_buyer_evidence_queries_v1(
            product_terms=variant.product_terms,
            application_terms=variant.application_terms,
        )
        discovery_holder: list[OfficialDisclosureDiscoveryResultV1] = []
        with (
            OfficialDisclosureLookup(
                receipt_hmac_key=_derived_receipt_key(
                    self._root_receipt_key,
                    b"cninfo-discovery",
                ),
                receipt_key_id="live-official-disclosure-search-receipt-key",
                receipt_key_version=self._receipt_key_version,
            ) as lookup,
            OfficialPublicDocumentProvider(
                provider_id="official-public-document-v2",
                origin_source_id="cninfo-official-public-documents",
                terms_uri=_TERMS_URI,
                terms_content_hash=_TERMS_HASH,
                source_policy_version="live-official-disclosure-pdf-policy-v1",
                source_policy_hash=_SOURCE_POLICY_HASH,
                network_policy_version="live-official-disclosure-read-only-egress-v1",
                network_policy_hash=_NETWORK_POLICY_HASH,
                policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
                routes=_ROUTES,
                receipt_hmac_key=_derived_receipt_key(
                    self._root_receipt_key,
                    b"official-pdf-fetch",
                ),
                receipt_key_id="live-official-document-fetch-receipt-key",
                receipt_key_version=self._receipt_key_version,
                authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
                max_response_bytes=5_000_000,
                max_pdf_pages=request.source_fetch_authority.max_pdf_pages,
                max_projection_pages=request.source_fetch_authority.max_projection_pages,
                max_sanitized_text_bytes=200_000,
                timeout_seconds=30,
                retention_days=30,
            ) as fetch_provider,
        ):

            def discover(
                discovery_input: OfficialDisclosureDiscoveryRequestV1,
            ) -> OfficialDisclosureDiscoveryResultV1:
                result = lookup.discover(discovery_input)
                discovery_holder.append(result)
                return result

            def fetch(
                fetch_request: LiveResearchOfficialIssuerFetchRequestV2,
            ) -> PilotOfficialEvidenceBundleV1:
                if len(discovery_holder) != 1:
                    raise LiveResearchOfficialIssuerFetchError(
                        "OFFICIAL_BATCH_DISCOVERY_RESULT_MISSING",
                        "issuer fetch requires the exact signed discovery result",
                        ambiguous=True,
                    )
                target = build_pilot_official_evidence_target_from_disclosure(
                    fetch_request.selected_target,
                    discovery_holder[0],
                    provider=lookup,
                    query_plan=request.query_plan,
                    query_plan_artifact_ref=request.query_plan_artifact_ref,
                    query_plan_artifact_hash=request.query_plan_artifact_hash,
                    variant_id=variant.variant_id,
                )
                try:
                    return fetch_pilot_official_evidence_v1(
                        target,
                        provider=fetch_provider,
                        queries=queries,
                        organization_id=request.organization_id,
                    )
                except LiveProviderError as exc:
                    raise LiveResearchOfficialIssuerFetchError(
                        exc.code,
                        "official issuer PDF fetch failed",
                        ambiguous=exc.retryable,
                    ) from exc
                except PilotOfficialEvidenceError as exc:
                    raise LiveResearchOfficialIssuerFetchError(
                        exc.reason_code,
                        "official issuer evidence extraction failed",
                    ) from exc

            batch_result = execute_live_research_official_batch_v2(
                batch_request,
                lookup=discover,
                verify_discovery_receipt=lookup.verify_discovery_receipt,
                fetch=fetch,
            )
            if len(discovery_holder) != 1:
                raise RuntimeError("official batch did not settle exactly one discovery call")
            legacy_discovery, legacy_targets = _legacy_discovery_projection(
                request=request,
                discovery=discovery_holder[0],
                lookup=lookup,
            )

        legacy_result = project_live_research_official_batch_to_legacy_v1(
            request=request,
            batch_result=batch_result,
            discovery=legacy_discovery,
            legacy_targets=legacy_targets,
        )
        assert_live_research_official_batch_legacy_projection_v2(
            legacy_result=legacy_result,
            batch_result=batch_result,
        )
        return LiveResearchOfficialBatchAdapterResultV2(
            legacy_result=legacy_result,
            batch_result=batch_result,
        )


def build_live_research_official_batch_adapter_from_v1(
    executor: CninfoOfficialSearchExecutorV1,
) -> CninfoOfficialBatchSearchAdapterV2:
    """Upgrade only the exact production executor; test doubles stay on V1."""

    root_receipt_key = getattr(executor, "_root_receipt_key", None)
    if not isinstance(root_receipt_key, bytes):
        raise TypeError("production official executor does not expose its frozen receipt key")
    return CninfoOfficialBatchSearchAdapterV2(
        root_receipt_key=root_receipt_key,
        receipt_key_version=executor.receipt_key_version,
    )


__all__ = [
    "CninfoOfficialBatchSearchAdapterV2",
    "LiveResearchOfficialBatchAdapterResultV2",
    "LiveResearchOfficialBatchSearchExecutorV2",
    "assert_live_research_official_batch_legacy_projection_v2",
    "build_live_research_official_batch_adapter_from_v1",
    "project_live_research_official_batch_to_legacy_v1",
]
