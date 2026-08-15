"""Doubao 候选 → CNInfo 官方披露复取 的桥接（SourceVerifier 筛选的第一步）。

把 Doubao 全网候选的 legal_name_hint（企业名）作为唯一业务输入，调用已获准的
CNInfo 官方披露 lookup（OfficialDisclosureLookup.lookup，只读官方接口），得到该
企业的官方 PDF 目标（annual/half-year report）。这是「筛选通过」的复取前置：
lookup 产出 official_pdf_url 后，再由 canonical SourceFetch 复取正文 →
SourceEvidenceSnapshot → 资格门。

边界：lookup 是只读官方披露检索；本模块不 fetch PDF、不写业务状态、不授予资格。
企业名必须来自已落账本的候选（search metadata），只作为 lookup 的唯一业务输入，
不得被升级为事实（lookup 结果与资格判定由下游确定性门决定）。
"""

from __future__ import annotations

from market_research.models import SearchCandidateObservation
from providers.official_disclosure_lookup import (
    OfficialDisclosureLookup,
    OfficialDisclosureLookupRequestV1,
    OfficialDisclosureTargetV1,
)


class DoubaoSourceVerifierBridgeError(ValueError):
    pass


def lookup_official_disclosure_for_legal_name(
    *,
    legal_name: str,
    lookup_provider: OfficialDisclosureLookup,
    reporting_year: int | None = None,
) -> tuple[OfficialDisclosureTargetV1, ...]:
    """把一个企业名喂给 CNInfo 官方披露 lookup，返回 receipt 校验通过的官方 PDF 目标。"""

    normalized = legal_name.strip()
    if not normalized:
        raise DoubaoSourceVerifierBridgeError("legal_name must be a non-empty company name")
    result = lookup_provider.lookup(
        OfficialDisclosureLookupRequestV1(
            legal_name=normalized,
            reporting_year=reporting_year,
        )
    )
    if not lookup_provider.verify_receipt(result.receipt):
        raise DoubaoSourceVerifierBridgeError(
            "official disclosure lookup receipt verification failed"
        )
    return result.targets


def lookup_official_disclosure_for_candidate(
    *,
    candidate: SearchCandidateObservation,
    lookup_provider: OfficialDisclosureLookup,
    reporting_year: int | None = None,
) -> tuple[OfficialDisclosureTargetV1, ...]:
    """从 Doubao 候选的企业名出发做 CNInfo 官方披露 lookup。"""

    legal_name = (candidate.legal_name_hint or "").strip()
    if not legal_name:
        raise DoubaoSourceVerifierBridgeError("candidate has no company name")
    return lookup_official_disclosure_for_legal_name(
        legal_name=legal_name,
        lookup_provider=lookup_provider,
        reporting_year=reporting_year,
    )


__all__ = [
    "DoubaoSourceVerifierBridgeError",
    "lookup_official_disclosure_for_candidate",
    "lookup_official_disclosure_for_legal_name",
]
