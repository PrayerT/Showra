"""把火山引擎全网搜索（Doubao）定义成 Agent 可调用的工具。

AccountResearcher（或独立搜索角色）通过该工具自主发起一次有界全网检索，得到 receipt
校验通过、永久 UNVERIFIED 的企业候选（legal_name_hint + source_uri）。工具本体只做
只读检索；企业名的 corporate-designator + PII 门仍由协议契约确定性校验（代码验证，
不是模型幻觉），候选永久 UNVERIFIED、零外发。

工具函数是纯 async 无副作用边界：provider 通过 factory 注入（测试用 MockTransport）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from providers.contracts import canonical_sha256
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.doubao_loader import load_doubao_account_discovery_provider
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)

ToolTerm = Annotated[str, Field(min_length=1, max_length=80)]


class DoubaoWebSearchCandidateV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    legal_name_hint: str
    source_uri: str
    jurisdiction_hint: str | None = None
    candidate_ref: str


class DoubaoWebSearchToolResultV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    candidates: tuple[DoubaoWebSearchCandidateV1, ...] = Field(default=())
    raw_hit_count: int = Field(ge=0)
    accepted_hit_count: int = Field(ge=0)
    qualification_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    receipt_verified: Literal[True] = True
    customer_side_effect_count: Literal[0] = 0

    @property
    def rejected_hit_count(self) -> int:
        return self.raw_hit_count - self.accepted_hit_count


DoubaoProviderFactory = Callable[[], AbstractContextManager[DoubaoAccountDiscoveryProvider]]


def _default_provider_factory() -> AbstractContextManager[DoubaoAccountDiscoveryProvider]:
    return load_doubao_account_discovery_provider()


async def doubao_whole_web_search(
    *,
    product_terms: tuple[ToolTerm, ...],
    application_terms: tuple[ToolTerm, ...],
    role_terms: tuple[ToolTerm, ...],
) -> DoubaoWebSearchToolResultV1:
    """Agent 工具：火山引擎全网搜索找企业，返回 receipt 校验通过的 UNVERIFIED 候选。"""

    if not product_terms:
        raise ValueError("product_terms must be non-empty")
    factory = _default_provider_factory
    stable_suffix = hashlib.sha256(
        "|".join((*product_terms, *application_terms, *role_terms)).encode()
    ).hexdigest()[:32]
    plan_hash = hashlib.sha256(f"plan:{stable_suffix}".encode()).hexdigest()
    artifact_hash = hashlib.sha256(f"artifact:{stable_suffix}".encode()).hexdigest()
    product_hash = hashlib.sha256(f"product:{stable_suffix}".encode()).hexdigest()

    query = LiveAccountDiscoveryQueryV2(
        query_id=f"doubao-tool-query:{stable_suffix}",
        query_plan_ref="doubao-tool-plan:agent",
        query_plan_hash=plan_hash,
        query_plan_artifact_ref="doubao-tool-artifact:agent",
        query_plan_artifact_hash=artifact_hash,
        variant_id="doubao-tool-variant:whole-web",
        intent_code="DIRECT_ACCOUNT_DISCOVERY",
        product_snapshot_ref=f"doubao-tool-product:{stable_suffix}",
        product_snapshot_hash=product_hash,
        source_ids=(DOUBAO_WEB_SEARCH_SOURCE_ID,),
        product_terms=product_terms,
        application_terms=application_terms or ("采购",),
        direct_account_role_terms=role_terms or ("OEM",),
        negative_terms=(),
        regions=("CN",),
        language="zh-CN",
        source_types=(
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
            LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
        ),
        page_size=10,
        max_pages=1,
        max_calls=1,
        max_cost_micros=1_000_000,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        cursor=None,
        evidence_goal_codes=("DIRECT_ACCOUNT_ROLE", "CORPORATE_IDENTITY"),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )

    with factory() as provider:
        capabilities = provider.account_discovery_capabilities_v2()
        request = LiveAccountDiscoveryExecutionRequestV2(
            search_attempt_ref=f"doubao-tool-attempt:{stable_suffix}",
            provider_binding_ref="doubao-tool-binding:account-discovery-v2",
            request_nonce=canonical_sha256({"variant": query.variant_id, "plan_hash": plan_hash}),
            provider_capabilities_hash=canonical_sha256(capabilities),
            query_hash=canonical_sha256(query),
            query=query,
        )
        page = provider.discover_accounts_v2(request)
        if not provider.verify_account_discovery_receipt_v2(page):
            raise RuntimeError("DOUBAO_WHOLE_WEB_SEARCH_RECEIPT_VERIFICATION_FAILED")

    return DoubaoWebSearchToolResultV1(
        candidates=tuple(
            DoubaoWebSearchCandidateV1(
                legal_name_hint=observation.legal_name_hint,
                source_uri=observation.source_refs[0].source_uri,
                jurisdiction_hint=observation.jurisdiction_hint,
                candidate_ref=observation.candidate_ref,
            )
            for observation in page.observations
        ),
        raw_hit_count=page.raw_hit_count,
        accepted_hit_count=page.accepted_hit_count,
    )


__all__ = [
    "DoubaoProviderFactory",
    "DoubaoWebSearchCandidateV1",
    "DoubaoWebSearchToolResultV1",
    "doubao_whole_web_search",
]
