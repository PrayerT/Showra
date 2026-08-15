"""火山引擎联网搜索（通用网页索引）作为 Agent-led LIVE 研究 Search stage 的 whole-web 分支执行器。

AccountResearcher 冻结的 AccountDiscoveryQueryPlanV2 里出现 WHOLE_WEB_BUYER_DISCOVERY
variant 时，Search stage 走本分支：对火山引擎通用网页索引执行一次有界只读检索，产出 receipt
校验通过、永久 UNVERIFIED 的企业候选（legal_name_hint + source_uri）。本分支不做官方 PDF 复取、
不做 SourceFetch、不接 locator handoff——筛选/复取/资格门/出页仍由下游（SourceVerifier + CNInfo
官方复取桥 + 页面流水线）处理。

边界：只读检索、零外发、候选一律 UNVERIFIED；Doubao egress（mercury.volcengineapi.com）已冻结于
DOUBAO_NETWORK_POLICY_HASH。本模块是控制面+网络执行合一的 Demo 形态（与
CninfoOfficialSearchExecutorV1 同构）；Slice 7B broker/Network Worker 3-RPC 加密分派不在此模块，
也不被本模块绕过。
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import Field, model_validator

from market_research.doubao_production_pilot import DOUBAO_NETWORK_POLICY_HASH
from providers.contracts import canonical_sha256
from providers.doubao_loader import doubao_web_search_enabled
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID

from .journey_contracts import ContentHash, ReasonCode, Reference, StrictJourneyRuntimeDTO
from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    AccountDiscoverySourceTypeV2,
    canonical_live_research_agent_hash,
)
from .live_research_exact_search_contracts import PrefixedSha256
from .pilot_doubao_account_discovery import (
    DoubaoAccountDiscoveryBatch,
    run_doubao_account_discovery_batch,
)

LIVE_RESEARCH_DOUBAO_SEARCH_RESULT_SCHEMA_V1 = "showra.growth.live-research-doubao-search-result.v1"
LIVE_RESEARCH_DOUBAO_SEARCH_PROVIDER_VERSION_V1 = "doubao-whole-web-discovery-v1"
LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_SCHEMA_V1 = (
    "showra.growth.live-research-doubao-execution-admission.v1"
)

_WHOLE_WEB_INTENT_CODE = "WHOLE_WEB_BUYER_DISCOVERY"
_WHOLE_WEB_SOURCE_TYPES = (
    AccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
    AccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
    AccountDiscoverySourceTypeV2.INDUSTRY_STANDARD,
)


class LiveResearchDoubaoSearchConfigurationError(RuntimeError):
    """fail-closed 的 Doubao whole-web 执行器配置错误。"""


class LiveResearchDoubaoSearchExecutionError(RuntimeError):
    """Doubao whole-web 检索执行的 fail-closed 错误。"""


def _selected_whole_web_variant(
    query_plan: AccountDiscoveryQueryPlanV2,
) -> AccountDiscoveryQueryVariantV2 | None:
    return next(
        (item for item in query_plan.variants if item.intent_code == _WHOLE_WEB_INTENT_CODE),
        None,
    )


class LiveResearchDoubaoSearchExecutionRequestV1(StrictJourneyRuntimeDTO):
    """冻结的 whole-web 检索请求：单 variant、单调用、有界成本、零副作用。"""

    schema_version: Literal["showra.growth.live-research-doubao-search-request.v1"] = (
        "showra.growth.live-research-doubao-search-request.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    query_plan: AccountDiscoveryQueryPlanV2
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: ContentHash
    allowed_regions: tuple[str, ...] = Field(min_length=1, max_length=8)
    variant_id: Reference
    source_id: Reference
    network_policy_hash: PrefixedSha256
    max_calls: Literal[1] = 1
    max_cost_micros: int = Field(ge=1, le=100_000_000)
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def request_is_agent_owned_and_bounded(self) -> LiveResearchDoubaoSearchExecutionRequestV1:
        if self.query_plan_artifact_hash != canonical_live_research_agent_hash(self.query_plan):
            raise ValueError("whole-web query-plan Artifact hash does not bind the Agent plan")
        if len(self.query_plan.variants) != 1:
            raise ValueError("whole-web discovery requires exactly one bounded variant")
        variant = self.query_plan.variants[0]
        if variant.intent_code != _WHOLE_WEB_INTENT_CODE:
            raise ValueError("whole-web variant does not carry the buyer-discovery intent")
        if variant.variant_id != self.variant_id:
            raise ValueError("whole-web variant id changed after deterministic admission")
        if tuple(variant.regions) != self.allowed_regions:
            raise ValueError("whole-web variant regions changed after deterministic admission")
        if (
            set(variant.source_types) != set(_WHOLE_WEB_SOURCE_TYPES)
            or variant.max_cost_micros != self.max_cost_micros
            or variant.max_pages != 1
            or variant.max_calls != 1
            or variant.cursor_strategy != "FIRST_PAGE_ONLY"
        ):
            raise ValueError(
                "whole-web discovery requires one FIRST_PAGE_ONLY call with a positive bounded cost"
            )
        if self.source_id != DOUBAO_WEB_SEARCH_SOURCE_ID:
            raise ValueError("whole-web discovery requires the Doubao authorized web index")
        if self.network_policy_hash != DOUBAO_NETWORK_POLICY_HASH:
            raise ValueError("whole-web discovery network policy hash drifted")
        return self


class LiveResearchDoubaoSearchExecutionResultV1(StrictJourneyRuntimeDTO):
    """receipt 校验通过的 whole-web 候选 batch，永久 UNVERIFIED、零下游副作用。"""

    schema_version: Literal["showra.growth.live-research-doubao-search-result.v1"] = (
        LIVE_RESEARCH_DOUBAO_SEARCH_RESULT_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    execution_provider_version: Literal["doubao-whole-web-discovery-v1"] = (
        LIVE_RESEARCH_DOUBAO_SEARCH_PROVIDER_VERSION_V1
    )
    query_plan_ref: Reference
    query_plan_hash: ContentHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: ContentHash
    variant_id: Reference
    frozen_regions: tuple[str, ...] = Field(min_length=1, max_length=8)
    source_id: Reference
    network_policy_hash: PrefixedSha256
    candidate_region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    discovery: DoubaoAccountDiscoveryBatch
    discovery_provider_call_count: int = Field(ge=1, le=1)
    source_fetch_attempt_count: Literal[0] = 0
    source_fetch_verified_document_count: Literal[0] = 0
    selected_target_rank: int | None = Field(default=None, ge=1, le=6)
    research_provider_call_count: int = Field(ge=1, le=1)
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    result_hash: ContentHash

    @model_validator(mode="after")
    def result_reconciles_discovery_and_hash(self) -> LiveResearchDoubaoSearchExecutionResultV1:
        discovery = self.discovery
        if (
            discovery.query_plan_ref != self.query_plan_ref
            or discovery.query_plan_hash != self.query_plan_hash
            or discovery.query_plan_artifact_ref != self.query_plan_artifact_ref
            or discovery.query_plan_artifact_hash != self.query_plan_artifact_hash
        ):
            raise ValueError("whole-web discovery crossed its frozen Agent plan")
        if self.discovery_provider_call_count != len(discovery.result_pages):
            raise ValueError("whole-web discovery call count does not reconcile with result pages")
        if self.research_provider_call_count != self.discovery_provider_call_count:
            raise ValueError("whole-web research provider count does not reconcile")
        candidate_refs = tuple(item.candidate_ref for item in discovery.candidates)
        if len(candidate_refs) != len(set(candidate_refs)):
            raise ValueError("whole-web candidate refs must be unique")
        if any(item.variant_id != self.variant_id for item in discovery.candidates):
            raise ValueError("whole-web candidate crossed its frozen variant")
        body = self.model_dump(mode="json", exclude={"result_hash"})
        if self.result_hash != canonical_sha256(body).removeprefix("sha256:"):
            raise ValueError("whole-web search result hash is invalid")
        return self


class LiveResearchDoubaoExecutionAdmissionV1(StrictJourneyRuntimeDTO):
    """whole-web 检索的事前授权：仅一次有界只读检索，零下游写入。"""

    schema_version: Literal["showra.growth.live-research-doubao-execution-admission.v1"] = (
        LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    admission_ref: Reference
    admission_hash: PrefixedSha256
    exact_search_preparation_ref: Reference
    exact_search_preparation_hash: ContentHash
    generic_preparation_execution_disposition: Literal["BLOCKED_CONTRACT_GAP"] = (
        "BLOCKED_CONTRACT_GAP"
    )
    generic_preparation_execution_admitted: Literal[False] = False
    query_plan_ref: Reference
    query_plan_hash: ContentHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: ContentHash
    variant_id: Reference
    frozen_regions: tuple[str, ...] = Field(min_length=1, max_length=8)
    search_provider_binding_ref: Reference
    search_provider_binding_fingerprint: PrefixedSha256
    search_provider_admission_ref: Reference
    search_provider_admission_hash: PrefixedSha256
    search_provider_operation_scope: Literal["SEARCH_ONLY"] = "SEARCH_ONLY"
    search_provider_call_limit: Literal[1] = 1
    authorized_network_operations: tuple[Literal["DOUBAO_WHOLE_WEB_SEARCH_GET"], ...] = (
        "DOUBAO_WHOLE_WEB_SEARCH_GET",
    )
    monetary_cost_limit_micros: int = Field(ge=1, le=100_000_000)
    legacy_hypothesis_write_count: Literal[0] = 0
    legacy_study_write_count: Literal[0] = 0
    legacy_search_run_write_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    admitted: Literal[True] = True
    reason_codes: tuple[ReasonCode, ...] = (
        "TEAM_RUN_DOUBAO_WHOLE_WEB_DISCOVERY_ADMITTED",
        "GENERIC_LEGACY_MATERIALIZATION_REMAINS_BLOCKED",
        "ONE_BOUNDED_READ_ONLY_WHOLE_WEB_SEARCH",
        "QUALIFICATION_REMAINS_DOWNSTREAM",
    )

    @model_validator(mode="after")
    def admission_is_hash_bound(self) -> LiveResearchDoubaoExecutionAdmissionV1:
        if self.authorized_network_operations != ("DOUBAO_WHOLE_WEB_SEARCH_GET",):
            raise ValueError("whole-web admission operations drifted")
        body = self.model_dump(mode="json", exclude={"admission_ref", "admission_hash"})
        expected = canonical_sha256(body)
        if self.admission_hash != expected or self.admission_ref != (
            f"doubao-execution-admission:{expected[7:39]}"
        ):
            raise ValueError("whole-web execution admission hash is invalid")
        return self


def build_live_research_doubao_execution_admission_v1(
    *,
    preparation_receipt,
    provider_snapshot,
    execution_request: LiveResearchDoubaoSearchExecutionRequestV1,
) -> LiveResearchDoubaoExecutionAdmissionV1:
    """只准入一次有界只读 whole-web 检索，不开放任何 legacy materialization。"""

    from .live_research_exact_search_contracts import (
        ExactSearchExecutionDispositionV1,
        ExactSearchPreparationStatusV1,
    )

    if (
        preparation_receipt.status is not ExactSearchPreparationStatusV1.PREPARED
        or preparation_receipt.execution_disposition
        is not ExactSearchExecutionDispositionV1.BLOCKED_CONTRACT_GAP
        or preparation_receipt.execution_admitted
    ):
        raise ValueError("whole-web bridge requires a fail-closed PREPARED V1 receipt")
    variant = _selected_whole_web_variant(execution_request.query_plan)
    assert variant is not None
    plans = tuple(
        item for item in preparation_receipt.variant_plans if item.variant_id == variant.variant_id
    )
    if len(plans) != 1:
        raise ValueError("whole-web variant is absent from exact preparation")
    exact_query = plans[0].search_run_plan.query_document
    if (
        exact_query.query_plan_ref != execution_request.query_plan.plan_ref
        or exact_query.query_plan_hash
        != canonical_live_research_agent_hash(execution_request.query_plan)
        or exact_query.variant_id != variant.variant_id
        or exact_query.product_terms != variant.product_terms
        or exact_query.application_terms != variant.application_terms
        or exact_query.direct_account_role_terms != variant.direct_account_role_terms
        or exact_query.negative_terms != variant.negative_terms
        or exact_query.regions != execution_request.allowed_regions
        or exact_query.source_types != variant.source_types
        or exact_query.max_pages != 1
        or exact_query.max_calls != 1
        or exact_query.max_cost_micros != variant.max_cost_micros
    ):
        raise ValueError("whole-web execution request drifted from exact Agent plan")
    if (
        provider_snapshot.organization_id != execution_request.organization_id
        or provider_snapshot.provider_binding_ref != exact_query.provider_binding_ref
        or provider_snapshot.provider_binding_fingerprint
        != exact_query.provider_binding_fingerprint
        or provider_snapshot.provider_admission_ref != exact_query.provider_admission_ref
        or provider_snapshot.provider_admission_hash != exact_query.provider_admission_hash
        or provider_snapshot.source_id != DOUBAO_WEB_SEARCH_SOURCE_ID
        or provider_snapshot.operation_scope != "SEARCH_ONLY"
        or provider_snapshot.max_source_fetches != 0
        or provider_snapshot.stage_call_limit < 1
        or provider_snapshot.stage_cost_limit_micros < variant.max_cost_micros
        or provider_snapshot.max_cost_micros_per_request < variant.max_cost_micros
    ):
        raise ValueError("whole-web Search authority is not exact, positive-cost, read-only")
    body = {
        "schema_version": LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_SCHEMA_V1,
        "organization_id": execution_request.organization_id,
        "team_run_id": execution_request.team_run_id,
        "exact_search_preparation_ref": preparation_receipt.preparation_ref,
        "exact_search_preparation_hash": preparation_receipt.receipt_hash,
        "generic_preparation_execution_disposition": "BLOCKED_CONTRACT_GAP",
        "generic_preparation_execution_admitted": False,
        "query_plan_ref": execution_request.query_plan.plan_ref,
        "query_plan_hash": canonical_live_research_agent_hash(execution_request.query_plan),
        "query_plan_artifact_ref": execution_request.query_plan_artifact_ref,
        "query_plan_artifact_hash": execution_request.query_plan_artifact_hash,
        "variant_id": variant.variant_id,
        "frozen_regions": execution_request.allowed_regions,
        "search_provider_binding_ref": provider_snapshot.provider_binding_ref,
        "search_provider_binding_fingerprint": provider_snapshot.provider_binding_fingerprint,
        "search_provider_admission_ref": provider_snapshot.provider_admission_ref,
        "search_provider_admission_hash": provider_snapshot.provider_admission_hash,
        "search_provider_operation_scope": "SEARCH_ONLY",
        "search_provider_call_limit": 1,
        "authorized_network_operations": ("DOUBAO_WHOLE_WEB_SEARCH_GET",),
        "monetary_cost_limit_micros": variant.max_cost_micros,
        "legacy_hypothesis_write_count": 0,
        "legacy_study_write_count": 0,
        "legacy_search_run_write_count": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "admitted": True,
        "reason_codes": (
            "TEAM_RUN_DOUBAO_WHOLE_WEB_DISCOVERY_ADMITTED",
            "GENERIC_LEGACY_MATERIALIZATION_REMAINS_BLOCKED",
            "ONE_BOUNDED_READ_ONLY_WHOLE_WEB_SEARCH",
            "QUALIFICATION_REMAINS_DOWNSTREAM",
        ),
    }
    admission_hash = canonical_sha256(body)
    return LiveResearchDoubaoExecutionAdmissionV1(
        **body,
        admission_ref=f"doubao-execution-admission:{admission_hash[7:39]}",
        admission_hash=admission_hash,
    )


class LiveResearchDoubaoSearchExecutorV1(Protocol):
    def execute(
        self,
        request: LiveResearchDoubaoSearchExecutionRequestV1,
    ) -> LiveResearchDoubaoSearchExecutionResultV1: ...


class DoubaoWholeWebSearchExecutorV1:
    """一次火山引擎通用网页索引检索，产出 receipt 校验通过的 UNVERIFIED 候选。"""

    def __init__(self, *, provider_factory: Any = None) -> None:
        self._provider_factory = provider_factory

    def execute(
        self,
        request: LiveResearchDoubaoSearchExecutionRequestV1,
    ) -> LiveResearchDoubaoSearchExecutionResultV1:
        request = LiveResearchDoubaoSearchExecutionRequestV1.model_validate(
            request.model_dump(mode="json")
        )
        variant = _selected_whole_web_variant(request.query_plan)
        assert variant is not None
        batch = run_doubao_account_discovery_batch(
            request.query_plan,
            query_plan_artifact_ref=request.query_plan_artifact_ref,
            query_plan_artifact_hash=request.query_plan_artifact_hash,
            provider_factory=self._provider_factory,
        )
        if (
            batch.query_plan_hash != canonical_live_research_agent_hash(request.query_plan)
            or batch.query_plan_artifact_hash != request.query_plan_artifact_hash
        ):
            raise LiveResearchDoubaoSearchExecutionError(
                "LIVE_RESEARCH_DOUBAO_DISCOVERY_LINEAGE_DRIFT",
                "whole-web discovery crossed its frozen Agent plan",
            )
        payload = {
            "schema_version": LIVE_RESEARCH_DOUBAO_SEARCH_RESULT_SCHEMA_V1,
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "execution_provider_version": LIVE_RESEARCH_DOUBAO_SEARCH_PROVIDER_VERSION_V1,
            "query_plan_ref": request.query_plan.plan_ref,
            "query_plan_hash": canonical_live_research_agent_hash(request.query_plan),
            "query_plan_artifact_ref": request.query_plan_artifact_ref,
            "query_plan_artifact_hash": request.query_plan_artifact_hash,
            "variant_id": variant.variant_id,
            "frozen_regions": request.allowed_regions,
            "source_id": DOUBAO_WEB_SEARCH_SOURCE_ID,
            "network_policy_hash": DOUBAO_NETWORK_POLICY_HASH,
            "candidate_region_scope_status": "UNKNOWN",
            "candidate_identity_status": "UNVERIFIED",
            "discovery": batch,
            "discovery_provider_call_count": len(batch.result_pages),
            "source_fetch_attempt_count": 0,
            "source_fetch_verified_document_count": 0,
            "selected_target_rank": None,
            "research_provider_call_count": len(batch.result_pages),
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
        return LiveResearchDoubaoSearchExecutionResultV1(
            **payload,
            result_hash=canonical_sha256(payload).removeprefix("sha256:"),
        )


def build_live_research_doubao_search_executor_v1() -> DoubaoWholeWebSearchExecutorV1:
    if not doubao_web_search_enabled():
        raise LiveResearchDoubaoSearchConfigurationError(
            "LIVE_RESEARCH_DOUBAO_SEARCH_CREDENTIALS_REQUIRED: "
            "configure Volcano Engine web-search AK/SK"
        )
    return DoubaoWholeWebSearchExecutorV1()


__all__ = [
    "DOUBAO_NETWORK_POLICY_HASH",
    "DoubaoWholeWebSearchExecutorV1",
    "LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_SCHEMA_V1",
    "LIVE_RESEARCH_DOUBAO_SEARCH_PROVIDER_VERSION_V1",
    "LIVE_RESEARCH_DOUBAO_SEARCH_RESULT_SCHEMA_V1",
    "LiveResearchDoubaoExecutionAdmissionV1",
    "LiveResearchDoubaoSearchConfigurationError",
    "LiveResearchDoubaoSearchExecutionError",
    "LiveResearchDoubaoSearchExecutionRequestV1",
    "LiveResearchDoubaoSearchExecutionResultV1",
    "LiveResearchDoubaoSearchExecutorV1",
    "build_live_research_doubao_execution_admission_v1",
    "build_live_research_doubao_search_executor_v1",
]
