"""火山引擎联网搜索（通用网页索引）的 Agent QueryPlan → 全网搜索 batch 执行器。

把 AccountResearcher 冻结的 AccountDiscoveryQueryPlanV2 的每个 variant 逐个执行
DoubaoAccountDiscoveryProvider.discover_accounts_v2，得到 receipt 校验通过、永久
UNVERIFIED 的企业主体候选（legal_name_hint + source_uri）。

与 run_pilot_account_discovery（DashScope → 官方 PDF 目标发现）不同：Doubao 是
通用网页索引，返回的是企业网页候选而非官方 PDF locator，因此不产生 official
evidence target、不接 SourceFetch、不做 locator handoff。筛选/复取/资格门/出页由
下游（SourceVerifier + 编排层）另行处理。

边界：只读检索、零外发、候选一律 UNVERIFIED；本模块不落账本、不写 Journey/页面/
渠道/发送。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    canonical_live_research_agent_hash,
)
from providers.contracts import canonical_sha256
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.doubao_loader import load_doubao_account_discovery_provider
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.live_search_contracts import _has_corporate_legal_entity_designator

AgentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class _StrictPilotDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


@dataclass(frozen=True, slots=True)
class DoubaoAccountDiscoveryCandidateV1:
    candidate_ref: str
    legal_name_hint: str
    jurisdiction_hint: str | None
    source_uri: str
    variant_id: str
    query_hash: str


class DoubaoAccountDiscoveryBatch(_StrictPilotDTO):
    """Receipt 校验通过的 Doubao 全网候选 batch（无官方 PDF 目标）。"""

    schema_version: Literal["showra.growth.doubao-account-discovery-batch.v1"] = (
        "showra.growth.doubao-account-discovery-batch.v1"
    )
    query_plan_ref: str
    query_plan_hash: AgentHash
    query_plan_artifact_ref: str
    query_plan_artifact_hash: AgentHash
    result_pages: tuple[LiveAccountDiscoveryResultPageV2, ...]
    candidates: tuple[DoubaoAccountDiscoveryCandidateV1, ...]
    raw_hit_count: int = Field(ge=0)
    accepted_hit_count: int = Field(ge=0)
    rejected_hit_count: int = Field(ge=0)
    verified_receipt_count: int = Field(ge=0)
    execution_mode: Literal["LIVE"] = "LIVE"
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def counts_reconcile(self) -> DoubaoAccountDiscoveryBatch:
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            raise ValueError("raw hit count does not reconcile")
        if self.verified_receipt_count != len(self.result_pages):
            raise ValueError("every result page must have one verified receipt")
        if self.accepted_hit_count != len(self.candidates):
            raise ValueError("accepted hit count must match candidates")
        return self


DoubaoProviderFactory = Callable[[], AbstractContextManager[DoubaoAccountDiscoveryProvider]]


def _default_provider_factory() -> AbstractContextManager[DoubaoAccountDiscoveryProvider]:
    return load_doubao_account_discovery_provider()


def _is_agent_hash(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _expressible_negative_terms(terms: tuple[str, ...]) -> tuple[str, ...]:
    """在 Provider 查询边界丢弃带企业法人 designator 的负向排除词。

    负向词是排除意图（例如排除贸易公司/供应商），不是正向企业 seed。V2 查询契约
    把任何以「公司/有限公司/集团…」结尾的词都当作 corporate account seed 拒绝；
    因此把这类无法表达为负向词的排除词确定性丢弃，只弱化排除、绝不引入 seed。
    丢弃后候选仍永久 UNVERIFIED，下游 SourceVerifier + CNInfo 复取负责精度。
    """

    return tuple(term for term in terms if not _has_corporate_legal_entity_designator(term))


def build_doubao_account_discovery_query(
    query_plan: AccountDiscoveryQueryPlanV2,
    *,
    query_plan_artifact_ref: str,
    query_plan_artifact_hash: str,
    canonical_product_snapshot_ref: str | None = None,
    canonical_product_snapshot_hash: str | None = None,
    canonical_product_terms: tuple[str, ...] | None = None,
    max_page_size: int = 20,
    provider_max_page_size: int = 20,
) -> LiveAccountDiscoveryQueryV2:
    """Project one frozen Agent variant into the canonical provider query.

    Agent artifacts keep their namespaced product reference.  A canonical
    ``LiveShadowStudy`` stores the same snapshot under its database UUID, so
    the materializer may supply that ledger identity without changing the
    frozen Agent plan or either of its hashes.
    """

    plan_hash = canonical_live_research_agent_hash(query_plan)
    if not _is_agent_hash(query_plan_artifact_hash):
        raise ValueError("query_plan_artifact_hash must be a 64-hex Agent hash")
    if not query_plan_artifact_ref or len(query_plan_artifact_ref) > 256:
        raise ValueError("query_plan_artifact_ref is invalid")
    if len(query_plan.variants) != 1:
        raise ValueError("Doubao query projection requires exactly one variant")
    if not 1 <= max_page_size <= 20 or not 1 <= provider_max_page_size <= 20:
        raise ValueError("page-size bounds must be between 1 and 20")
    variant = query_plan.variants[0]
    if (
        variant.cursor_strategy != "FIRST_PAGE_ONLY"
        or variant.max_pages != 1
        or variant.max_calls != 1
    ):
        raise ValueError("Doubao query requires one exact FIRST_PAGE_ONLY call")
    stable_suffix = hashlib.sha256(
        f"{query_plan.plan_ref}:{variant.variant_id}".encode()
    ).hexdigest()[:32]
    return LiveAccountDiscoveryQueryV2(
        query_id=f"doubao-account-query:{stable_suffix}",
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=plan_hash,
        query_plan_artifact_ref=query_plan_artifact_ref,
        query_plan_artifact_hash=query_plan_artifact_hash,
        variant_id=variant.variant_id,
        intent_code=variant.intent_code,
        product_snapshot_ref=(canonical_product_snapshot_ref or query_plan.product_snapshot_ref),
        product_snapshot_hash=(canonical_product_snapshot_hash or query_plan.product_snapshot_hash),
        source_ids=(DOUBAO_WEB_SEARCH_SOURCE_ID,),
        product_terms=canonical_product_terms or variant.product_terms,
        application_terms=variant.application_terms,
        direct_account_role_terms=variant.direct_account_role_terms,
        negative_terms=_expressible_negative_terms(variant.negative_terms),
        regions=variant.regions,
        language=variant.language,
        source_types=tuple(
            LiveAccountDiscoverySourceTypeV2(value) for value in variant.source_types
        ),
        page_size=min(max_page_size, provider_max_page_size),
        max_pages=variant.max_pages,
        max_calls=variant.max_calls,
        max_cost_micros=variant.max_cost_micros,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        cursor=None,
        evidence_goal_codes=variant.evidence_goal_codes,
        stop_condition_codes=variant.stop_condition_codes,
    )


def run_doubao_account_discovery_batch(
    query_plan: AccountDiscoveryQueryPlanV2,
    *,
    query_plan_artifact_ref: str,
    query_plan_artifact_hash: str,
    provider_factory: DoubaoProviderFactory | None = None,
) -> DoubaoAccountDiscoveryBatch:
    """执行 Agent 冻结的每个 exact variant，返回 receipt 校验通过的 UNVERIFIED 候选。"""

    plan_hash = canonical_live_research_agent_hash(query_plan)
    if not _is_agent_hash(query_plan_artifact_hash):
        raise ValueError("query_plan_artifact_hash must be a 64-hex Agent hash")
    if not query_plan_artifact_ref or len(query_plan_artifact_ref) > 256:
        raise ValueError("query_plan_artifact_ref is invalid")

    factory = provider_factory or _default_provider_factory
    pages: list[LiveAccountDiscoveryResultPageV2] = []
    candidates: list[DoubaoAccountDiscoveryCandidateV1] = []
    with factory() as provider:
        capabilities = provider.account_discovery_capabilities_v2()
        capabilities_hash = canonical_sha256(capabilities)
        variant = query_plan.variants[0]
        query = build_doubao_account_discovery_query(
            query_plan,
            query_plan_artifact_ref=query_plan_artifact_ref,
            query_plan_artifact_hash=query_plan_artifact_hash,
            provider_max_page_size=capabilities.max_page_size,
        )
        stable_suffix = hashlib.sha256(
            f"{query_plan.plan_ref}:{variant.variant_id}".encode()
        ).hexdigest()[:32]
        request = LiveAccountDiscoveryExecutionRequestV2(
            search_attempt_ref=f"doubao-search-attempt:{stable_suffix}",
            provider_binding_ref="doubao-provider-binding:account-discovery-v2",
            request_nonce=canonical_sha256(
                {
                    "schema_version": "showra.growth.doubao-search-nonce.v1",
                    "plan_hash": plan_hash,
                    "variant_id": variant.variant_id,
                }
            ),
            provider_capabilities_hash=capabilities_hash,
            query_hash=canonical_sha256(query),
            query=query,
        )
        page = provider.discover_accounts_v2(request)
        if not provider.verify_account_discovery_receipt_v2(page):
            raise RuntimeError("Doubao AccountDiscovery V2 receipt verification failed")
        pages.append(page)
        for observation in page.observations:
            candidates.append(
                DoubaoAccountDiscoveryCandidateV1(
                    candidate_ref=observation.candidate_ref,
                    legal_name_hint=observation.legal_name_hint,
                    jurisdiction_hint=observation.jurisdiction_hint,
                    source_uri=observation.source_refs[0].source_uri,
                    variant_id=variant.variant_id,
                    query_hash=page.query_hash,
                )
            )

    return DoubaoAccountDiscoveryBatch(
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=plan_hash,
        query_plan_artifact_ref=query_plan_artifact_ref,
        query_plan_artifact_hash=query_plan_artifact_hash,
        result_pages=tuple(pages),
        candidates=tuple(candidates),
        raw_hit_count=sum(page.raw_hit_count for page in pages),
        accepted_hit_count=sum(page.accepted_hit_count for page in pages),
        rejected_hit_count=sum(page.rejected_hit_count for page in pages),
        verified_receipt_count=len(pages),
    )


__all__ = [
    "DoubaoAccountDiscoveryBatch",
    "DoubaoAccountDiscoveryCandidateV1",
    "DoubaoProviderFactory",
    "build_doubao_account_discovery_query",
    "run_doubao_account_discovery_batch",
]
