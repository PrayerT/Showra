"""Doubao whole-web 候选 → CNInfo 官方复取 的 SourceVerifier 执行器。

Search stage 产出 Doubao 全网 UNVERIFIED 候选 batch 后，SourceVerifier 独立复取：
对选定候选的 legal_name_hint 调用 CNInfo 官方披露 lookup（只读官方接口），得到该企业
的官方 PDF 目标（annual/half-year report）。这是「筛选通过」的复取前置——lookup 产出
official_pdf_url 后，再由 canonical SourceFetch 复取正文 → SourceEvidenceSnapshot →
资格门 → SPU → 流水线出页。

边界：lookup 是只读官方披露检索，不 fetch PDF、不写业务状态、不授予资格。企业名来自
Search stage 已落账本的候选 batch（只作为 lookup 唯一业务输入，不得升级为事实）。本
模块是控制面+网络执行合一的 Demo 形态（与 CninfoOfficialSearchExecutorV1 同构）；
Slice 7B broker/Network Worker 3-RPC 加密分派不在此模块。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime
from typing import Literal, Protocol

from pydantic import Field, model_validator

from market_research.doubao_source_verifier_bridge import (
    lookup_official_disclosure_for_legal_name,
)
from providers.contracts import DataAuthorizationBasis, canonical_sha256
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_PROVIDER_ID
from providers.errors import LiveProviderError
from providers.live_source_fetch_contracts import LiveSourceFetchProviderV2, SourcePolicyState
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureDiscoveryTargetV1,
    OfficialDisclosureLookup,
    OfficialDisclosureTargetV1,
)
from providers.official_public_document import OfficialPublicDocumentProvider

from .journey_contracts import ContentHash, Reference, StrictJourneyRuntimeDTO
from .live_research_official_search import (
    _NETWORK_POLICY_HASH,
    _ROUTES,
    _SOURCE_POLICY_HASH,
    _TERMS_HASH,
    _TERMS_URI,
    LiveResearchOfficialSourceFetchAuthorityV1,
)
from .pilot_account_discovery import PilotOfficialEvidenceTarget
from .pilot_doubao_account_discovery import (
    DoubaoAccountDiscoveryBatch,
    DoubaoAccountDiscoveryCandidateV1,
)
from .pilot_official_evidence import (
    PilotOfficialEvidenceBundleV1,
    PilotOfficialEvidenceError,
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)

LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_RESULT_SCHEMA_V1 = (
    "showra.growth.live-research-doubao-source-verifier-result.v1"
)
LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_VERSION_V1 = "doubao-cninfo-refetch-v1"

LookupProviderFactory = Callable[[], AbstractContextManager[OfficialDisclosureLookup]]


class LiveResearchDoubaoSourceVerifierConfigurationError(RuntimeError):
    """fail-closed 的 Doubao SourceVerifier 配置错误。"""


class LiveResearchDoubaoSourceVerifierRequestV1(StrictJourneyRuntimeDTO):
    """冻结的复取请求：选定一个 Doubao 候选 + 其 Search stage 产出 batch。"""

    schema_version: Literal["showra.growth.live-research-doubao-source-verifier-request.v1"] = (
        "showra.growth.live-research-doubao-source-verifier-request.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    batch: DoubaoAccountDiscoveryBatch
    selected_candidate_ref: Reference
    reporting_year: int | None = Field(default=None, ge=2000, le=2100)
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def candidate_is_within_batch(self) -> LiveResearchDoubaoSourceVerifierRequestV1:
        if not any(
            item.candidate_ref == self.selected_candidate_ref for item in self.batch.candidates
        ):
            raise ValueError("selected candidate is absent from the Doubao batch")
        return self


class LiveResearchDoubaoSourceVerifierResultV1(StrictJourneyRuntimeDTO):
    """receipt 校验通过的 CNInfo 官方 PDF 目标；候选身份仍 UNVERIFIED。"""

    schema_version: Literal["showra.growth.live-research-doubao-source-verifier-result.v1"] = (
        LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_RESULT_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    execution_provider_version: Literal["doubao-cninfo-refetch-v1"] = (
        LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_VERSION_V1
    )
    selected_candidate_ref: Reference
    legal_name_hint: str = Field(min_length=1, max_length=240)
    official_targets: tuple[OfficialDisclosureTargetV1, ...] = Field(default=(), max_length=8)
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    candidate_region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    source_fetch_attempt_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    result_hash: ContentHash

    @model_validator(mode="after")
    def result_hash_is_bound(self) -> LiveResearchDoubaoSourceVerifierResultV1:
        body = self.model_dump(mode="json", exclude={"result_hash"})
        if self.result_hash != canonical_sha256(body).removeprefix("sha256:"):
            raise ValueError("Doubao SourceVerifier result hash is invalid")
        return self


class LiveResearchDoubaoSourceVerifierExecutorV1(Protocol):
    def execute(
        self,
        request: LiveResearchDoubaoSourceVerifierRequestV1,
    ) -> LiveResearchDoubaoSourceVerifierResultV1: ...


class DoubaoWholeWebSourceVerifierExecutorV1:
    """对选定 Doubao 候选做一次 CNInfo 官方披露 lookup，产出官方 PDF 目标。"""

    def __init__(self, *, lookup_provider_factory: LookupProviderFactory | None = None) -> None:
        self._lookup_provider_factory = lookup_provider_factory

    def execute(
        self,
        request: LiveResearchDoubaoSourceVerifierRequestV1,
    ) -> LiveResearchDoubaoSourceVerifierResultV1:
        request = LiveResearchDoubaoSourceVerifierRequestV1.model_validate(
            request.model_dump(mode="python")
        )
        candidate = next(
            item
            for item in request.batch.candidates
            if item.candidate_ref == request.selected_candidate_ref
        )
        factory = self._lookup_provider_factory or _default_lookup_provider_factory
        with factory() as provider:
            targets = lookup_official_disclosure_for_legal_name(
                legal_name=candidate.legal_name_hint,
                lookup_provider=provider,
                reporting_year=request.reporting_year,
            )
        payload = {
            "schema_version": LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_RESULT_SCHEMA_V1,
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "execution_provider_version": LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_VERSION_V1,
            "selected_candidate_ref": request.selected_candidate_ref,
            "legal_name_hint": candidate.legal_name_hint,
            "official_targets": tuple(targets),
            "candidate_identity_status": "UNVERIFIED",
            "candidate_region_scope_status": "UNKNOWN",
            "source_fetch_attempt_count": 0,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
        return LiveResearchDoubaoSourceVerifierResultV1(
            **payload,
            result_hash=canonical_sha256(payload).removeprefix("sha256:"),
        )


def _default_lookup_provider_factory() -> AbstractContextManager[OfficialDisclosureLookup]:
    """从环境装载 CNInfo 官方披露 lookup（缺凭据 fail-closed）。"""
    import os

    receipt_key = os.environ.get("GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY", "").strip()
    if not receipt_key:
        receipt_key = os.environ.get("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", "").strip()
    if len(receipt_key.encode("utf-8")) < 32:
        raise LiveResearchDoubaoSourceVerifierConfigurationError(
            "LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_RECEIPT_KEY_REQUIRED"
        )
    return OfficialDisclosureLookup(
        receipt_hmac_key=receipt_key.encode("utf-8"),
        receipt_key_id="live-official-disclosure-search-receipt-key",
        receipt_key_version=os.environ.get(
            "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION", "v1"
        ),
    )


def build_doubao_cninfo_refetch_providers_v1(
    *,
    source_fetch_authority: LiveResearchOfficialSourceFetchAuthorityV1,
) -> tuple[OfficialDisclosureLookup, OfficialPublicDocumentProvider]:
    """Build the CNInfo lookup + PDF fetch providers for the Doubao→CNInfo refetch.

    Receipt keys come from the LIVE worker environment (fail closed when absent).
    The immutable source/network policy bindings are shared with the CNInfo
    official lane; only the per-provider receipt keys differ.
    """

    import os

    lookup_key = os.environ.get("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", "").strip()
    fetch_key = os.environ.get("GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY", "").strip()
    if len(lookup_key.encode("utf-8")) < 32 or len(fetch_key.encode("utf-8")) < 32:
        raise LiveResearchDoubaoSourceVerifierConfigurationError(
            "LIVE_RESEARCH_DOUBAO_SOURCE_VERIFIER_RECEIPT_KEY_REQUIRED"
        )
    key_version = os.environ.get("GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION", "v1")
    lookup = OfficialDisclosureLookup(
        receipt_hmac_key=lookup_key.encode("utf-8"),
        receipt_key_id="live-official-disclosure-search-receipt-key",
        receipt_key_version=key_version,
    )
    fetch = OfficialPublicDocumentProvider(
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
        receipt_hmac_key=fetch_key.encode("utf-8"),
        receipt_key_id=source_fetch_authority.receipt_key_id,
        receipt_key_version=source_fetch_authority.receipt_key_version,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        max_response_bytes=source_fetch_authority.max_response_bytes,
        max_pdf_pages=source_fetch_authority.max_pdf_pages,
        max_projection_pages=source_fetch_authority.max_projection_pages,
        max_sanitized_text_bytes=200_000,
        timeout_seconds=30,
        retention_days=30,
    )
    return lookup, fetch


def build_pilot_official_evidence_target_from_doubao(
    *,
    candidate: DoubaoAccountDiscoveryCandidateV1,
    batch: DoubaoAccountDiscoveryBatch,
    target: OfficialDisclosureTargetV1,
) -> PilotOfficialEvidenceTarget:
    """把 ③ 的 CNInfo 官方 PDF 目标桥成 ④ fetch 需要的 PilotOfficialEvidenceTarget。

    Doubao 候选的 source 是网页 URL，而 ③ 的 CNInfo 目标 origin 是 static.cninfo.com.cn
    （跨源），故不能走 canonical 同源 SourceFetch；这里把 Doubao 候选的 discovery 溯源 +
    CNInfo 目标的精确 PDF 位置冻结成一个窄桥 fetch 目标，交给
    fetch_pilot_official_evidence_v1 复取正文 → evidence_index。
    """

    locator_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-locator.v1",
            "source_uri": target.official_pdf_url,
        }
    )
    return PilotOfficialEvidenceTarget(
        candidate_ref=candidate.candidate_ref,
        legal_name_hint=target.legal_name,
        issuer_name_hint=None,
        source_uri=target.official_pdf_url,
        source_host="static.cninfo.com.cn",
        source_document_hash=canonical_sha256({"source_uri": target.official_pdf_url}),
        source_locator_hash=locator_hash,
        discovery_provider_id=DOUBAO_WEB_SEARCH_PROVIDER_ID,
        discovery_provider_kind="AI_WEB_SEARCH",
        discovery_provider_version="account-discovery-v1",
        discovery_query_hash=candidate.query_hash,
        discovery_receipt_ref=f"doubao-search-receipt:{candidate.candidate_ref}",
        discovery_receipt_hash=canonical_sha256({"candidate_ref": candidate.candidate_ref}),
        discovery_result_set_hash=canonical_sha256({"plan_hash": batch.query_plan_hash}),
        discovery_prompt_hash=canonical_sha256({"plan_ref": batch.query_plan_ref}),
        discovery_query_plan_ref=batch.query_plan_ref,
        discovery_query_plan_hash=batch.query_plan_hash,
        discovery_query_plan_artifact_ref=batch.query_plan_artifact_ref,
        discovery_query_plan_artifact_hash=batch.query_plan_artifact_hash,
        discovery_variant_id=candidate.variant_id,
        discovery_source_ref=f"doubao-source-ref:{candidate.candidate_ref}",
    )


def fetch_cninfo_evidence_for_doubao_candidate(
    *,
    candidate: DoubaoAccountDiscoveryCandidateV1,
    batch: DoubaoAccountDiscoveryBatch,
    product_terms: tuple[str, ...],
    application_terms: tuple[str, ...],
    lookup_provider: OfficialDisclosureLookup,
    fetch_provider: LiveSourceFetchProviderV2,
    organization_id: str,
    reporting_year: int | None = None,
) -> PilotOfficialEvidenceBundleV1:
    """对选定 Doubao 候选执行完整「筛选(CNInfo 复取)」并产出 evidence bundle。

    ③ CNInfo 官方披露 lookup → 类型桥 → ④ 窄化 official PDF bridge fetch →
    `PilotOfficialEvidenceBundleV1.evidence_index`（SourceVerifier 直接消费）。
    企业名来自已落账本候选 batch，只作 lookup 唯一业务输入，不得升级为事实；
    product/application terms 由调用方从冻结 QueryPlan 传入（不进候选 batch）。
    """

    targets = lookup_official_disclosure_for_legal_name(
        legal_name=candidate.legal_name_hint,
        lookup_provider=lookup_provider,
        reporting_year=reporting_year,
    )
    if not targets:
        raise LiveResearchDoubaoSourceVerifierConfigurationError(
            "LIVE_RESEARCH_DOUBAO_NO_OFFICIAL_DISCLOSURE_TARGET"
        )
    evidence_target = build_pilot_official_evidence_target_from_doubao(
        candidate=candidate,
        batch=batch,
        target=targets[0],
    )
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=product_terms,
        application_terms=application_terms,
    )
    return fetch_pilot_official_evidence_v1(
        evidence_target,
        provider=fetch_provider,
        queries=queries,
        organization_id=organization_id,
    )


def build_pilot_official_evidence_target_from_discovery(
    *,
    target: OfficialDisclosureDiscoveryTargetV1,
) -> PilotOfficialEvidenceTarget:
    """把 CNInfo 官方 discovery target 桥成 ④ fetch 需要的 PilotOfficialEvidenceTarget。

    discovery lane 命中「上市企业 + 官方披露」，issuer_name_hint 是披露主体短名
    （如 美湖股份），保持 UNVERIFIED；official_pdf_url 是 static.cninfo.com.cn
    官方 PDF，供 canonical SourceFetch 复取。discovery 溯源用 CNInfo discovery
    receipt（lookup_receipt_ref/hash、lookup_query/prompt hash）冻结，不伪造
    AI_WEB_SEARCH 来源。
    """

    source_uri = target.official_pdf_url
    fingerprint = target.lookup_query_hash.removeprefix("sha256:")
    locator_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-locator.v1",
            "source_uri": source_uri,
        }
    )
    document_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-document.v1",
            "source_uri": source_uri,
            "source_locator_hash": locator_hash,
            "discovery_receipt_hash": target.lookup_receipt_payload_hash,
        }
    )
    result_set_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.cninfo-discovery-result.v1",
            "query_hash": target.lookup_query_hash,
            "source_locator_hash": locator_hash,
        }
    )
    return PilotOfficialEvidenceTarget(
        candidate_ref=f"cninfo-discovery-candidate:{fingerprint}",
        legal_name_hint=None,
        issuer_name_hint=target.issuer_name_hint,
        identity_status="UNVERIFIED",
        source_uri=source_uri,
        source_host="static.cninfo.com.cn",
        source_document_hash=document_hash,
        source_locator_hash=locator_hash,
        discovery_provider_id="cninfo-official-disclosure-lookup",
        discovery_provider_kind="OFFICIAL_DISCLOSURE_SEARCH",
        discovery_provider_version="cninfo-public-title-search-v1",
        discovery_query_hash=target.lookup_query_hash,
        discovery_receipt_ref=target.lookup_receipt_ref,
        discovery_receipt_hash=target.lookup_receipt_payload_hash,
        discovery_result_set_hash=result_set_hash,
        discovery_prompt_hash=target.lookup_prompt_hash,
        discovery_query_plan_ref=f"cninfo-discovery-query:{fingerprint[:32]}",
        discovery_query_plan_hash=fingerprint,
        discovery_query_plan_artifact_ref=f"cninfo-discovery-input:{fingerprint[:32]}",
        discovery_query_plan_artifact_hash=target.lookup_prompt_hash.removeprefix("sha256:"),
        discovery_variant_id="cninfo-discovery-variant:whole-web-refetch-v1",
        discovery_source_ref=f"officialdoc:{document_hash.removeprefix('sha256:')}",
    )


def refetch_cninfo_discovery_evidence(
    *,
    lookup_provider: OfficialDisclosureLookup,
    fetch_provider: LiveSourceFetchProviderV2,
    product_terms: tuple[str, ...],
    application_terms: tuple[str, ...],
    organization_id: str,
) -> tuple[PilotOfficialEvidenceBundleV1, ...]:
    """CNInfo 官方 discovery 兜底：关键词找到上市企业并复取出 evidence bundle。

    这是 whole-web lane「筛选(CNInfo 复取)」的确定性兜底——当 Doubao 候选的
    legal-name 精确 lookup 命中 0 时，用 Agent 冻结的 product/application terms
    做 CNInfo 关键词全文检索，把命中的上市企业披露（美湖股份/海昌新材 半年度报告）
    直接复取成 evidence bundle。候选/主体保持 UNVERIFIED，qualification/send=0。
    """

    # Use the primary product + application terms only: the full alias list
    # (English suffixes, noise terms like 制造/积泵) over-constrains CNInfo
    # full-text ranking and returns no half-year/annual report titles.
    primary_terms = tuple(
        dict.fromkeys(
            item.strip()
            for item in (product_terms[0], application_terms[0])
            if item and item.strip()
        )
    )
    if len(primary_terms) < 2:
        return ()
    try:
        # Match the provider's UTC clock: the discovery request must not run
        # ahead of the CNInfo adapter's aware-now (container TZ may be +08:00).
        today = datetime.now(UTC).date()
        request = OfficialDisclosureDiscoveryRequestV1(
            query_terms=primary_terms,
            date_from=date(today.year - 1, today.month, today.day),
            date_to=today,
            max_results=6,
        )
        result = lookup_provider.discover(request)
    except (LiveProviderError, ValueError):
        return ()
    bundles: list[PilotOfficialEvidenceBundleV1] = []
    for target in result.targets:
        title = target.title
        if "摘要" in title or "年度报告" not in title:
            continue
        try:
            evidence_target = build_pilot_official_evidence_target_from_discovery(
                target=target,
            )
            queries = build_real_buyer_evidence_queries_v1(
                product_terms=product_terms,
                application_terms=application_terms,
            )
            bundles.append(
                fetch_pilot_official_evidence_v1(
                    evidence_target,
                    provider=fetch_provider,
                    queries=queries,
                    organization_id=organization_id,
                )
            )
        except (LiveProviderError, PilotOfficialEvidenceError, ValueError):
            continue
    return tuple(bundles)


def refetch_doubao_candidates_cninfo(
    *,
    batch: DoubaoAccountDiscoveryBatch,
    product_terms: tuple[str, ...],
    application_terms: tuple[str, ...],
    lookup_provider: OfficialDisclosureLookup,
    fetch_provider: LiveSourceFetchProviderV2,
    organization_id: str,
    reporting_year: int | None = None,
) -> tuple[PilotOfficialEvidenceBundleV1, ...]:
    """Run the CNInfo refetch for every Doubao candidate in one frozen batch.

    Each candidate stays UNVERIFIED; the refetch only produces the
    ``evidence_index`` the independent SourceVerifier consumes downstream.  A
    candidate whose legal name has no official disclosure target raises
    fail-closed, so a batch either refetches every candidate or none.
    """

    return tuple(
        fetch_cninfo_evidence_for_doubao_candidate(
            candidate=candidate,
            batch=batch,
            product_terms=product_terms,
            application_terms=application_terms,
            lookup_provider=lookup_provider,
            fetch_provider=fetch_provider,
            organization_id=organization_id,
            reporting_year=reporting_year,
        )
        for candidate in batch.candidates
    )


__all__ = [
    "DoubaoWholeWebSourceVerifierExecutorV1",
    "LiveResearchDoubaoSourceVerifierConfigurationError",
    "LiveResearchDoubaoSourceVerifierExecutorV1",
    "LiveResearchDoubaoSourceVerifierRequestV1",
    "LiveResearchDoubaoSourceVerifierResultV1",
    "LookupProviderFactory",
    "build_doubao_cninfo_refetch_providers_v1",
    "build_pilot_official_evidence_target_from_doubao",
    "fetch_cninfo_evidence_for_doubao_candidate",
    "refetch_doubao_candidates_cninfo",
]
