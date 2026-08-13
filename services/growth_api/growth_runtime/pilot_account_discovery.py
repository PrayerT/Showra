"""Small, synchronous LIVE Pilot bridge from Agent query plan to public URLs.

This module is deliberately not a new ledger or Provider protocol.  It runs
the existing AccountDiscovery V2 Provider, verifies its signed receipt and
uses an explicitly enabled process-local callback to hand an accepted exact
public URL to the immediately following SourceVerifier step.  Normal Provider
DTOs remain origin-only and no URL is written to a candidate or exposed by an
API.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from providers.contracts import ExecutionMode, canonical_sha256
from providers.dashscope_loader import load_dashscope_web_search_provider
from providers.dashscope_web_search import (
    DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
    DASHSCOPE_WEB_SEARCH_SOURCE_ID,
    AccountDiscoveryLocatorHandoffV1,
    DashScopeWebSearchProvider,
)
from providers.http_safety import validate_public_https_url
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureDiscoveryResultV1,
    OfficialDisclosureDiscoveryTargetV1,
    OfficialDisclosureLookup,
    exact_source_locator_hash,
)

from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    canonical_live_research_agent_hash,
)

AgentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ProviderHash = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]

_OFFICIAL_PDF_ROUTES: dict[str, tuple[str, ...]] = {
    "static.cninfo.com.cn": ("/finalpage/",),
    "static.sse.com.cn": ("/disclosure/listedinfo/announcement/",),
}


class _StrictPilotDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class PilotOfficialEvidenceTarget(_StrictPilotDTO):
    """A fetch target with both discovery and exact-locator provenance.

    This DTO is operator-internal.  It authorizes only a subsequent read-only
    fetch against one of the two explicit official disclosure routes; it is
    not a buyer fact, qualification grant or contact permission.
    """

    schema_version: Literal["showra.growth.pilot-official-evidence-target.v1"] = (
        "showra.growth.pilot-official-evidence-target.v1"
    )
    candidate_ref: Reference
    legal_name_hint: str | None = Field(default=None, min_length=4, max_length=120)
    issuer_name_hint: str | None = Field(default=None, min_length=2, max_length=120)
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    source_uri: str = Field(min_length=9, max_length=2048)
    source_host: Literal["static.cninfo.com.cn", "static.sse.com.cn"]
    source_document_hash: ProviderHash
    source_locator_hash: ProviderHash
    discovery_provider_id: Reference
    discovery_provider_kind: Literal["AI_WEB_SEARCH", "OFFICIAL_DISCLOSURE_SEARCH"]
    discovery_provider_version: Reference
    discovery_query_hash: ProviderHash
    discovery_receipt_ref: Reference
    discovery_receipt_hash: ProviderHash
    discovery_result_set_hash: ProviderHash
    discovery_prompt_hash: ProviderHash
    discovery_query_plan_ref: Reference
    discovery_query_plan_hash: AgentHash
    discovery_query_plan_artifact_ref: Reference
    discovery_query_plan_artifact_hash: AgentHash
    discovery_variant_id: Reference
    discovery_source_ref: Reference
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @field_validator("source_uri")
    @classmethod
    def exact_official_pdf_is_allowlisted(cls, value: str) -> str:
        return validate_pilot_official_pdf_url(value)

    @model_validator(mode="after")
    def host_and_hash_match_locator(self) -> PilotOfficialEvidenceTarget:
        if urlsplit(self.source_uri).hostname != self.source_host:
            raise ValueError("source_host does not match source_uri")
        expected_locator_hash = canonical_sha256(
            {
                "schema_version": "showra.growth.pilot-source-locator.v1",
                "source_uri": self.source_uri,
            }
        )
        if self.source_locator_hash != expected_locator_hash:
            raise ValueError("source_locator_hash does not bind the exact official PDF URL")
        if self.legal_name_hint is None and self.issuer_name_hint is None:
            raise ValueError("an unverified legal-name or issuer-name hint is required")
        if self.discovery_provider_kind == "AI_WEB_SEARCH" and self.legal_name_hint is None:
            raise ValueError("AI_WEB_SEARCH target requires its accepted legal-name hint")
        return self


class PilotAcceptedDocumentHit(_StrictPilotDTO):
    """One accepted Search document/URL hit, not a verified company account."""

    schema_version: Literal["showra.growth.pilot-accepted-document-hit.v1"] = (
        "showra.growth.pilot-accepted-document-hit.v1"
    )
    candidate_ref: Reference
    legal_name_hint: str = Field(min_length=4, max_length=120)
    discovery_provider_id: Literal["dashscope-web-search-v1"] = DASHSCOPE_WEB_SEARCH_PROVIDER_ID
    discovery_provider_version: Reference
    discovery_query_hash: ProviderHash
    discovery_receipt_ref: Reference
    discovery_receipt_hash: ProviderHash
    discovery_result_set_hash: ProviderHash
    discovery_prompt_hash: ProviderHash
    discovery_query_plan_ref: Reference
    discovery_query_plan_hash: AgentHash
    discovery_query_plan_artifact_ref: Reference
    discovery_query_plan_artifact_hash: AgentHash
    discovery_variant_id: Reference
    discovery_source_ref: Reference
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0


class PilotAccountDiscoveryRejection(_StrictPilotDTO):
    reason_code: Reference
    count: int = Field(ge=1, le=10_000)


class PilotAccountDiscoveryBatch(_StrictPilotDTO):
    """Receipt-verified result of all executable variants in one Agent plan."""

    schema_version: Literal["showra.growth.pilot-account-discovery-batch.v1"] = (
        "showra.growth.pilot-account-discovery-batch.v1"
    )
    query_plan_ref: Reference
    query_plan_hash: AgentHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: AgentHash
    result_pages: tuple[LiveAccountDiscoveryResultPageV2, ...]
    execution_prompt_hashes: tuple[ProviderHash, ...]
    accepted_document_hits: tuple[PilotAcceptedDocumentHit, ...]
    official_evidence_targets: tuple[PilotOfficialEvidenceTarget, ...]
    raw_hit_count: int = Field(ge=0)
    accepted_document_hit_count: int = Field(ge=0)
    unique_legal_name_hint_count: int = Field(ge=0)
    official_document_target_count: int = Field(ge=0)
    identity_verified_account_count: Literal[0] = 0
    rejected_hit_count: int = Field(ge=0)
    rejection_reason_counts: tuple[PilotAccountDiscoveryRejection, ...]
    discarded_non_official_locator_count: int = Field(ge=0)
    verified_search_receipt_count: int = Field(ge=0)
    retained_non_official_exact_url_count: Literal[0] = 0
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    simulation: Literal[False] = False
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def counts_reconcile(self) -> PilotAccountDiscoveryBatch:
        if self.raw_hit_count != self.accepted_document_hit_count + self.rejected_hit_count:
            raise ValueError("raw hit count does not reconcile")
        if self.verified_search_receipt_count != len(self.result_pages):
            raise ValueError("every result page must have one verified receipt")
        if len(self.execution_prompt_hashes) != len(self.result_pages):
            raise ValueError("every result page must retain its exact prompt hash")
        if self.accepted_document_hit_count != len(self.accepted_document_hits):
            raise ValueError("every accepted document hit must have one safe handoff")
        expected_unique_hints = len(
            {item.legal_name_hint.casefold() for item in self.accepted_document_hits}
        )
        if self.unique_legal_name_hint_count != expected_unique_hints:
            raise ValueError("unique legal-name hint count does not reconcile")
        if self.official_document_target_count != len(self.official_evidence_targets):
            raise ValueError("official document target count does not reconcile")
        if sum(item.count for item in self.rejection_reason_counts) != self.rejected_hit_count:
            raise ValueError("rejection counts do not reconcile")
        return self


class PilotAccountDiscoveryBenchmark(_StrictPilotDTO):
    """Small reproducible readout for a real or mocked discovery call."""

    schema_version: Literal["showra.growth.pilot-account-discovery-benchmark.v1"] = (
        "showra.growth.pilot-account-discovery-benchmark.v1"
    )
    outcome: Literal[
        "OFFICIAL_DOCUMENT_TARGET_FOUND",
        "ACCEPTED_DOCUMENT_WITHOUT_OFFICIAL_TARGET",
        "NO_ACCEPTED_DOCUMENT",
    ]
    query_plan_ref: Reference
    query_plan_hash: AgentHash
    provider_call_count: int = Field(ge=0)
    raw_hit_count: int = Field(ge=0)
    accepted_document_hit_count: int = Field(ge=0)
    unique_legal_name_hint_count: int = Field(ge=0)
    identity_verified_account_count: Literal[0] = 0
    rejected_hit_count: int = Field(ge=0)
    official_document_target_count: int = Field(ge=0)
    rejection_reason_counts: tuple[PilotAccountDiscoveryRejection, ...]
    execution_prompt_hashes: tuple[ProviderHash, ...]
    result_set_hashes: tuple[ProviderHash, ...]
    provider_receipt_hashes: tuple[ProviderHash, ...]
    benchmark_hash: ProviderHash
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def benchmark_is_self_consistent(self) -> PilotAccountDiscoveryBenchmark:
        expected = canonical_sha256(self.model_dump(mode="json", exclude={"benchmark_hash"}))
        if self.benchmark_hash != expected:
            raise ValueError("benchmark_hash does not match the benchmark payload")
        return self


class PilotOfficialDisclosureDiscoveryBatch(_StrictPilotDTO):
    """One signed CNINFO query-first result owned by an Agent variant."""

    schema_version: Literal["showra.growth.pilot-official-disclosure-batch.v1"] = (
        "showra.growth.pilot-official-disclosure-batch.v1"
    )
    query_plan_ref: Reference
    query_plan_hash: AgentHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: AgentHash
    variant_id: Reference
    query_terms: tuple[str, ...] = Field(min_length=2, max_length=8)
    disclosure_result_hash: ProviderHash
    disclosure_receipt_ref: Reference
    disclosure_receipt_hash: ProviderHash
    upstream_total_record_count: int = Field(ge=0)
    returned_announcement_count: int = Field(ge=0)
    targets: tuple[PilotOfficialEvidenceTarget, ...]
    official_document_target_count: int = Field(ge=0)
    unique_issuer_name_hint_count: int = Field(ge=0)
    identity_verified_account_count: Literal[0] = 0
    provider_call_count: Literal[1] = 1
    verified_receipt_count: Literal[1] = 1
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def document_and_issuer_counts_reconcile(
        self,
    ) -> PilotOfficialDisclosureDiscoveryBatch:
        if self.official_document_target_count != len(self.targets):
            raise ValueError("official document target count does not reconcile")
        unique_hints = {
            target.issuer_name_hint or target.legal_name_hint
            for target in self.targets
            if target.issuer_name_hint or target.legal_name_hint
        }
        if self.unique_issuer_name_hint_count != len(unique_hints):
            raise ValueError("unique issuer-name hint count does not reconcile")
        return self


PilotProviderFactory = Callable[
    [Callable[[tuple[AccountDiscoveryLocatorHandoffV1, ...]], None]],
    AbstractContextManager[DashScopeWebSearchProvider],
]


def validate_pilot_official_pdf_url(value: str) -> str:
    """Admit only exact, query-free CNINFO/SSE public PDF routes."""

    canonical = validate_public_https_url(value)
    parsed = urlsplit(canonical)
    host = parsed.hostname
    prefixes = _OFFICIAL_PDF_ROUTES.get(host or "")
    if (
        prefixes is None
        or parsed.query
        or not parsed.path.lower().endswith(".pdf")
        or not any(parsed.path.startswith(prefix) for prefix in prefixes)
    ):
        raise ValueError("source URL is not an allowlisted official disclosure PDF")
    return canonical


def build_pilot_official_evidence_target(
    handoff: AccountDiscoveryLocatorHandoffV1,
) -> PilotOfficialEvidenceTarget:
    """Convert one accepted exact locator into a bounded SourceVerifier target."""

    source_uri = validate_pilot_official_pdf_url(handoff.exact_source_uri)
    source_host = urlsplit(source_uri).hostname
    assert source_host in _OFFICIAL_PDF_ROUTES
    source_document_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-document.v1",
            "candidate_ref": handoff.candidate_ref,
            "source_ref": handoff.source_ref,
            "source_uri": source_uri,
            "source_locator_hash": handoff.source_locator_hash,
            "discovery_query_hash": handoff.query_hash,
            "discovery_receipt_hash": handoff.provider_receipt_payload_hash,
            "discovery_result_set_hash": handoff.result_set_hash,
            "discovery_prompt_hash": handoff.execution_prompt_hash,
            "discovery_query_plan_hash": handoff.query_plan_hash,
            "discovery_query_plan_artifact_hash": handoff.query_plan_artifact_hash,
        }
    )
    return PilotOfficialEvidenceTarget(
        candidate_ref=handoff.candidate_ref,
        legal_name_hint=handoff.legal_name_hint,
        source_uri=source_uri,
        source_host=source_host,
        source_document_hash=source_document_hash,
        source_locator_hash=handoff.source_locator_hash,
        discovery_provider_id=handoff.provider_id,
        discovery_provider_kind="AI_WEB_SEARCH",
        discovery_provider_version=handoff.provider_version,
        discovery_query_hash=handoff.query_hash,
        discovery_receipt_ref=handoff.provider_receipt_ref,
        discovery_receipt_hash=handoff.provider_receipt_payload_hash,
        discovery_result_set_hash=handoff.result_set_hash,
        discovery_prompt_hash=handoff.execution_prompt_hash,
        discovery_query_plan_ref=handoff.query_plan_ref,
        discovery_query_plan_hash=handoff.query_plan_hash,
        discovery_query_plan_artifact_ref=handoff.query_plan_artifact_ref,
        discovery_query_plan_artifact_hash=handoff.query_plan_artifact_hash,
        discovery_variant_id=handoff.variant_id,
        discovery_source_ref=handoff.source_ref,
    )


def build_pilot_official_evidence_target_from_disclosure(
    disclosure_target: OfficialDisclosureDiscoveryTargetV1,
    disclosure_result: OfficialDisclosureDiscoveryResultV1,
    *,
    provider: OfficialDisclosureLookup,
    query_plan: AccountDiscoveryQueryPlanV2,
    query_plan_artifact_ref: str,
    query_plan_artifact_hash: str,
    variant_id: str,
) -> PilotOfficialEvidenceTarget:
    """Bridge one signed CNINFO discovery hit without upgrading its identity hint."""

    if not provider.verify_discovery_receipt(disclosure_result.receipt):
        raise RuntimeError("official disclosure discovery receipt verification failed")
    matching = tuple(
        item
        for item in disclosure_result.targets
        if item.candidate_ref == disclosure_target.candidate_ref
    )
    if matching != (disclosure_target,):
        raise ValueError("official disclosure target is not unique in its signed result")
    if disclosure_target.source_locator_hash != exact_source_locator_hash(
        disclosure_target.official_pdf_url
    ):
        raise ValueError("official disclosure target does not bind its exact URL")
    variant = next(
        (item for item in query_plan.variants if item.variant_id == variant_id),
        None,
    )
    if variant is None:
        raise ValueError("official disclosure target is not linked to an Agent variant")
    if "REGULATORY_DISCLOSURE" not in {source_type.value for source_type in variant.source_types}:
        raise ValueError("Agent variant did not admit regulatory disclosures")
    if not _is_agent_hash(query_plan_artifact_hash):
        raise ValueError("query_plan_artifact_hash must be a 64-hex Agent hash")
    if disclosure_result.receipt.query_terms != pilot_disclosure_query_terms_for_variant(variant):
        raise ValueError("official disclosure query does not match the Agent variant terms")

    source_uri = validate_pilot_official_pdf_url(disclosure_target.official_pdf_url)
    source_host = urlsplit(source_uri).hostname
    assert source_host in _OFFICIAL_PDF_ROUTES
    source_locator_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-locator.v1",
            "source_uri": source_uri,
        }
    )
    plan_hash = canonical_live_research_agent_hash(query_plan)
    source_document_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-document.v1",
            "candidate_ref": disclosure_target.candidate_ref,
            "source_ref": disclosure_target.candidate_ref,
            "source_uri": source_uri,
            "provider_source_locator_hash": disclosure_target.source_locator_hash,
            "source_locator_hash": source_locator_hash,
            "discovery_provider_id": disclosure_target.provider_id,
            "discovery_provider_version": disclosure_target.provider_version,
            "discovery_provider_kind": disclosure_target.provider_kind.value,
            "discovery_query_hash": disclosure_target.lookup_query_hash,
            "discovery_prompt_hash": disclosure_target.lookup_prompt_hash,
            "discovery_receipt_hash": disclosure_target.lookup_receipt_payload_hash,
            "discovery_result_set_hash": disclosure_result.result_hash,
            "discovery_query_plan_hash": plan_hash,
            "discovery_query_plan_artifact_hash": query_plan_artifact_hash,
            "discovery_variant_id": variant_id,
        }
    )
    return PilotOfficialEvidenceTarget(
        candidate_ref=disclosure_target.candidate_ref,
        issuer_name_hint=disclosure_target.issuer_name_hint,
        source_uri=source_uri,
        source_host=source_host,
        source_document_hash=source_document_hash,
        source_locator_hash=source_locator_hash,
        discovery_provider_id=disclosure_target.provider_id,
        discovery_provider_kind="OFFICIAL_DISCLOSURE_SEARCH",
        discovery_provider_version=disclosure_target.provider_version,
        discovery_query_hash=disclosure_target.lookup_query_hash,
        discovery_receipt_ref=disclosure_target.lookup_receipt_ref,
        discovery_receipt_hash=disclosure_target.lookup_receipt_payload_hash,
        discovery_result_set_hash=disclosure_result.result_hash,
        discovery_prompt_hash=disclosure_target.lookup_prompt_hash,
        discovery_query_plan_ref=query_plan.plan_ref,
        discovery_query_plan_hash=plan_hash,
        discovery_query_plan_artifact_ref=query_plan_artifact_ref,
        discovery_query_plan_artifact_hash=query_plan_artifact_hash,
        discovery_variant_id=variant_id,
        discovery_source_ref=disclosure_target.candidate_ref,
    )


def pilot_disclosure_query_terms_for_variant(
    variant: AccountDiscoveryQueryVariantV2,
) -> tuple[str, ...]:
    """Project only Agent-owned product/application terms into CNINFO Search."""

    projected = tuple(dict.fromkeys((*variant.product_terms, *variant.application_terms)))
    if not 2 <= len(projected) <= 8:
        raise ValueError("official disclosure query requires two to eight unique Agent terms")
    return projected


def run_pilot_official_disclosure_discovery(
    query_plan: AccountDiscoveryQueryPlanV2,
    *,
    query_plan_artifact_ref: str,
    query_plan_artifact_hash: str,
    date_from: date,
    date_to: date,
    provider: OfficialDisclosureLookup,
    max_results: int = 10,
) -> PilotOfficialDisclosureDiscoveryBatch:
    """Primary Pilot backend: Agent terms -> signed official PDF targets."""

    if not _is_agent_hash(query_plan_artifact_hash):
        raise ValueError("query_plan_artifact_hash must be a 64-hex Agent hash")
    eligible = tuple(
        variant
        for variant in query_plan.variants
        if "REGULATORY_DISCLOSURE" in {source_type.value for source_type in variant.source_types}
    )
    if not eligible:
        raise ValueError("AccountResearcher plan has no regulatory-disclosure variant")
    variant = next(
        (item for item in eligible if item.intent_code == "OFFICIAL_BUYER_EVIDENCE_DISCOVERY"),
        eligible[0],
    )
    query_terms = pilot_disclosure_query_terms_for_variant(variant)
    result = provider.discover(
        OfficialDisclosureDiscoveryRequestV1(
            query_terms=query_terms,
            date_from=date_from,
            date_to=date_to,
            max_results=max_results,
        )
    )
    if not provider.verify_discovery_receipt(result.receipt):
        raise RuntimeError("official disclosure discovery receipt verification failed")
    targets = tuple(
        build_pilot_official_evidence_target_from_disclosure(
            item,
            result,
            provider=provider,
            query_plan=query_plan,
            query_plan_artifact_ref=query_plan_artifact_ref,
            query_plan_artifact_hash=query_plan_artifact_hash,
            variant_id=variant.variant_id,
        )
        for item in result.targets
    )
    return PilotOfficialDisclosureDiscoveryBatch(
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(query_plan),
        query_plan_artifact_ref=query_plan_artifact_ref,
        query_plan_artifact_hash=query_plan_artifact_hash,
        variant_id=variant.variant_id,
        query_terms=query_terms,
        disclosure_result_hash=result.result_hash,
        disclosure_receipt_ref=result.lookup_receipt_ref,
        disclosure_receipt_hash=result.lookup_receipt_payload_hash,
        upstream_total_record_count=result.receipt.upstream_total_record_count,
        returned_announcement_count=result.receipt.returned_announcement_count,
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


def run_pilot_account_discovery(
    query_plan: AccountDiscoveryQueryPlanV2,
    *,
    query_plan_artifact_ref: str,
    query_plan_artifact_hash: str,
    provider_factory: PilotProviderFactory | None = None,
) -> PilotAccountDiscoveryBatch:
    """Run exact Agent variants and retain only allowlisted official PDF URLs.

    The function is synchronous by design: exact locators live only inside
    this call and in returned official fetch targets.  Non-official locators
    are counted and then discarded.  No DB, page, channel or send service is
    called.
    """

    plan_hash = canonical_live_research_agent_hash(query_plan)
    if not _is_agent_hash(query_plan_artifact_hash):
        raise ValueError("query_plan_artifact_hash must be a 64-hex Agent hash")
    if not query_plan_artifact_ref or len(query_plan_artifact_ref) > 256:
        raise ValueError("query_plan_artifact_ref is invalid")

    handoffs: list[AccountDiscoveryLocatorHandoffV1] = []

    def collect(items: tuple[AccountDiscoveryLocatorHandoffV1, ...]) -> None:
        handoffs.extend(items)

    factory = provider_factory or _default_provider_factory
    pages: list[LiveAccountDiscoveryResultPageV2] = []
    execution_prompt_hashes: list[str] = []
    with factory(collect) as provider:
        capabilities = provider.account_discovery_capabilities_v2()
        capabilities_hash = canonical_sha256(capabilities)
        for variant in query_plan.variants:
            if (
                variant.cursor_strategy != "FIRST_PAGE_ONLY"
                or variant.max_pages != 1
                or variant.max_calls != 1
            ):
                raise ValueError(
                    "Pilot requires an exact FIRST_PAGE_ONLY Agent variant with one call"
                )
            stable_suffix = hashlib.sha256(
                f"{query_plan.plan_ref}\0{variant.variant_id}".encode()
            ).hexdigest()[:32]
            query = LiveAccountDiscoveryQueryV2(
                query_id=f"pilot-account-query:{stable_suffix}",
                query_plan_ref=query_plan.plan_ref,
                query_plan_hash=plan_hash,
                query_plan_artifact_ref=query_plan_artifact_ref,
                query_plan_artifact_hash=query_plan_artifact_hash,
                variant_id=variant.variant_id,
                intent_code=variant.intent_code,
                product_snapshot_ref=query_plan.product_snapshot_ref,
                product_snapshot_hash=query_plan.product_snapshot_hash,
                source_ids=(DASHSCOPE_WEB_SEARCH_SOURCE_ID,),
                product_terms=variant.product_terms,
                application_terms=variant.application_terms,
                direct_account_role_terms=variant.direct_account_role_terms,
                negative_terms=variant.negative_terms,
                regions=variant.regions,
                language=variant.language,
                source_types=tuple(
                    LiveAccountDiscoverySourceTypeV2(value) for value in variant.source_types
                ),
                page_size=min(20, capabilities.max_page_size),
                max_pages=variant.max_pages,
                max_calls=variant.max_calls,
                max_cost_micros=variant.max_cost_micros,
                cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
                cursor=None,
                evidence_goal_codes=variant.evidence_goal_codes,
                stop_condition_codes=variant.stop_condition_codes,
            )
            request = LiveAccountDiscoveryExecutionRequestV2(
                search_attempt_ref=f"pilot-search-attempt:{stable_suffix}",
                provider_binding_ref="pilot-provider-binding:dashscope-account-discovery-v2",
                request_nonce=canonical_sha256(
                    {
                        "schema_version": "showra.growth.pilot-search-nonce.v1",
                        "query_plan_hash": plan_hash,
                        "variant_id": variant.variant_id,
                    }
                ),
                provider_capabilities_hash=capabilities_hash,
                query_hash=canonical_sha256(query),
                query=query,
            )
            page = provider.discover_accounts_v2(request)
            if not provider.verify_account_discovery_receipt_v2(page):
                raise RuntimeError("DashScope AccountDiscovery V2 receipt verification failed")
            pages.append(page)
            execution_prompt_hashes.append(
                provider.account_discovery_execution_prompt_hash_v2(query)
            )

    accepted_document_hit_count = sum(page.accepted_hit_count for page in pages)
    if len(handoffs) != accepted_document_hit_count:
        raise RuntimeError("process-local locator handoff did not match accepted document hits")

    official_targets: list[PilotOfficialEvidenceTarget] = []
    for handoff in handoffs:
        try:
            target = build_pilot_official_evidence_target(handoff)
        except (ValueError, TypeError):
            continue
        official_targets.append(target)

    accepted_document_hits = tuple(
        PilotAcceptedDocumentHit(
            candidate_ref=handoff.candidate_ref,
            legal_name_hint=handoff.legal_name_hint,
            discovery_provider_version=handoff.provider_version,
            discovery_query_hash=handoff.query_hash,
            discovery_receipt_ref=handoff.provider_receipt_ref,
            discovery_receipt_hash=handoff.provider_receipt_payload_hash,
            discovery_result_set_hash=handoff.result_set_hash,
            discovery_prompt_hash=handoff.execution_prompt_hash,
            discovery_query_plan_ref=handoff.query_plan_ref,
            discovery_query_plan_hash=handoff.query_plan_hash,
            discovery_query_plan_artifact_ref=handoff.query_plan_artifact_ref,
            discovery_query_plan_artifact_hash=handoff.query_plan_artifact_hash,
            discovery_variant_id=handoff.variant_id,
            discovery_source_ref=handoff.source_ref,
        )
        for handoff in handoffs
    )

    rejection_counts: Counter[str] = Counter()
    for page in pages:
        rejection_counts.update(
            {item.reason_code: item.count for item in page.rejection_reason_counts}
        )
    return PilotAccountDiscoveryBatch(
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=plan_hash,
        query_plan_artifact_ref=query_plan_artifact_ref,
        query_plan_artifact_hash=query_plan_artifact_hash,
        result_pages=tuple(pages),
        execution_prompt_hashes=tuple(execution_prompt_hashes),
        accepted_document_hits=accepted_document_hits,
        official_evidence_targets=tuple(official_targets),
        raw_hit_count=sum(page.raw_hit_count for page in pages),
        accepted_document_hit_count=accepted_document_hit_count,
        unique_legal_name_hint_count=len(
            {item.legal_name_hint.casefold() for item in accepted_document_hits}
        ),
        official_document_target_count=len(official_targets),
        identity_verified_account_count=0,
        rejected_hit_count=sum(page.rejected_hit_count for page in pages),
        rejection_reason_counts=tuple(
            PilotAccountDiscoveryRejection(reason_code=reason, count=count)
            for reason, count in sorted(rejection_counts.items())
        ),
        discarded_non_official_locator_count=len(handoffs) - len(official_targets),
        verified_search_receipt_count=len(pages),
    )


def build_pilot_account_discovery_benchmark(
    batch: PilotAccountDiscoveryBatch,
) -> PilotAccountDiscoveryBenchmark:
    """Return a stable summary without rerunning or reinterpreting Search."""

    outcome = (
        "OFFICIAL_DOCUMENT_TARGET_FOUND"
        if batch.official_evidence_targets
        else (
            "ACCEPTED_DOCUMENT_WITHOUT_OFFICIAL_TARGET"
            if batch.accepted_document_hit_count
            else "NO_ACCEPTED_DOCUMENT"
        )
    )
    payload = {
        "schema_version": "showra.growth.pilot-account-discovery-benchmark.v1",
        "outcome": outcome,
        "query_plan_ref": batch.query_plan_ref,
        "query_plan_hash": batch.query_plan_hash,
        "provider_call_count": len(batch.result_pages),
        "raw_hit_count": batch.raw_hit_count,
        "accepted_document_hit_count": batch.accepted_document_hit_count,
        "unique_legal_name_hint_count": batch.unique_legal_name_hint_count,
        "identity_verified_account_count": batch.identity_verified_account_count,
        "rejected_hit_count": batch.rejected_hit_count,
        "official_document_target_count": batch.official_document_target_count,
        "rejection_reason_counts": batch.rejection_reason_counts,
        "execution_prompt_hashes": batch.execution_prompt_hashes,
        "result_set_hashes": tuple(page.result_set_hash for page in batch.result_pages),
        "provider_receipt_hashes": tuple(
            page.provider_receipt_payload_hash for page in batch.result_pages
        ),
        "execution_mode": ExecutionMode.LIVE,
        "simulation": False,
        "customer_side_effect_count": 0,
    }
    benchmark_hash = canonical_sha256(
        {
            key: (
                [item.model_dump(mode="json") for item in value]
                if key == "rejection_reason_counts"
                else value
            )
            for key, value in payload.items()
        }
    )
    return PilotAccountDiscoveryBenchmark(
        **payload,
        benchmark_hash=benchmark_hash,
    )


def _default_provider_factory(
    sink: Callable[[tuple[AccountDiscoveryLocatorHandoffV1, ...]], None],
) -> AbstractContextManager[DashScopeWebSearchProvider]:
    return load_dashscope_web_search_provider(
        operator_locator_handoff=True,
        operator_locator_sink=sink,
    )


def _is_agent_hash(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


__all__ = [
    "PilotAccountDiscoveryBatch",
    "PilotAccountDiscoveryBenchmark",
    "PilotAccountDiscoveryRejection",
    "PilotAcceptedDocumentHit",
    "PilotOfficialEvidenceTarget",
    "PilotOfficialDisclosureDiscoveryBatch",
    "build_pilot_official_evidence_target",
    "build_pilot_official_evidence_target_from_disclosure",
    "build_pilot_account_discovery_benchmark",
    "run_pilot_account_discovery",
    "run_pilot_official_disclosure_discovery",
    "pilot_disclosure_query_terms_for_variant",
    "validate_pilot_official_pdf_url",
]
