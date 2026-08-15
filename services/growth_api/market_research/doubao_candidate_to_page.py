"""Doubao 候选 → 出页 的编排层（把 agent 编排串起来）。

对『筛选通过』的 Doubao 候选（已由 SourceVerifier 经 CNInfo 官方复取形成
SourceEvidenceSnapshot），确定性校验其 LIVE/UNVERIFIED/Doubao 来源/企业名/
已复取证据/study 冻结 SPU/lineage，选定 study 冻结的 SPU(ProductSnapshot)，
调用现有 create_direct_research_preview 流水线自动出页。

边界：页面正文来自 SPU 的批准 Claim 与产品事实，企业只是目标对象；本编排不把
Doubao 检索摘要当页面事实，也不绕过 SourceVerifier 复取与资格门（fail-closed）。
SourceVerifier 的 CNInfo 复取+资格门是前置步骤（本模块只消费其产出），不在本
模块内实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from journeys.direct_research_preview_services import (
    ContentGenerator,
    ShowraPageProvider,
    create_direct_research_preview,
)
from market_research.models import LiveShadowStudy, SearchCandidateObservation
from portfolio.models import ProductSnapshot

DOUBAO_SEARCH_SOURCE_ID = "doubao-authorized-web-search"
CNINFO_DISCLOSURE_SOURCE_ID = "cninfo-official-disclosure"
_ADMITTED_CANDIDATE_SOURCE_IDS = (DOUBAO_SEARCH_SOURCE_ID, CNINFO_DISCLOSURE_SOURCE_ID)


class DoubaoCandidateToPageError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class DoubaoCandidateToPagePreflightV1:
    organization_id: UUID
    study_id: UUID
    candidate_id: UUID
    product_snapshot_id: UUID
    candidate_name: str
    source_evidence_snapshot_id: UUID
    state: str = "READY"
    customer_side_effect_count: int = 0


def _uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise DoubaoCandidateToPageError(f"{field_name} must be a UUID") from exc


def preflight_doubao_candidate_to_page(
    *,
    organization_id: UUID | str,
    candidate_id: UUID | str,
    study_id: UUID | str,
) -> DoubaoCandidateToPagePreflightV1:
    """确定性校验一个『筛选通过』的 Doubao 候选可安全进入出页流水线（零副作用）。"""

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    candidate_uuid = _uuid(candidate_id, field_name="candidate_id")
    study_uuid = _uuid(study_id, field_name="study_id")

    study = LiveShadowStudy.objects.filter(id=study_uuid, organization_id=organization_uuid).first()
    if study is None:
        raise DoubaoCandidateToPageError("study not found in organization")
    candidate = (
        SearchCandidateObservation.objects.select_related("search_run")
        .filter(id=candidate_uuid, organization_id=organization_uuid)
        .first()
    )
    if candidate is None:
        raise DoubaoCandidateToPageError("candidate not found in organization")
    if candidate.source_id not in _ADMITTED_CANDIDATE_SOURCE_IDS:
        raise DoubaoCandidateToPageError(
            "candidate is not a Doubao whole-web or CNInfo-refetch candidate"
        )
    if candidate.execution_mode != "LIVE" or candidate.simulation:
        raise DoubaoCandidateToPageError("candidate must be LIVE and non-simulated")
    if not (candidate.legal_name_hint or "").strip():
        raise DoubaoCandidateToPageError("candidate has no company name")
    if candidate.search_run.study_id != study.id:
        raise DoubaoCandidateToPageError("candidate search run does not belong to study")
    evidence = candidate.source_evidence_snapshots.order_by("-captured_at", "-id").first()
    if evidence is None:
        raise DoubaoCandidateToPageError(
            "candidate has no SourceVerifier-fetched evidence (not yet 筛选通过)"
        )
    product = ProductSnapshot.objects.filter(
        id=study.product_snapshot_id, organization_id=organization_uuid
    ).first()
    if product is None:
        raise DoubaoCandidateToPageError("study has no frozen SPU (ProductSnapshot)")
    if (
        study.execution_mode != "LIVE"
        or study.simulation
        or product.execution_mode != "LIVE"
        or product.simulation
    ):
        raise DoubaoCandidateToPageError("study and SPU must share LIVE non-simulated lineage")
    return DoubaoCandidateToPagePreflightV1(
        organization_id=organization_uuid,
        study_id=study.id,
        candidate_id=candidate.id,
        product_snapshot_id=product.id,
        candidate_name=candidate.legal_name_hint.strip(),
        source_evidence_snapshot_id=evidence.id,
    )


def run_doubao_candidate_to_page(
    *,
    organization_id: UUID | str,
    candidate_id: UUID | str,
    study_id: UUID | str,
    content_generator: ContentGenerator | None = None,
    page_provider: ShowraPageProvider | None = None,
) -> Any:
    """对一个『筛选通过』的 Doubao 候选挑选 SPU 并出页（单一编排入口）。

    SPU 由 study 冻结的 ProductSnapshot 决定（agent 在上游假设选择阶段已选定
    产品市场）；本函数只做确定性校验 + 复用现有流水线，不引入新的页面事实。
    """

    preflight = preflight_doubao_candidate_to_page(
        organization_id=organization_id,
        candidate_id=candidate_id,
        study_id=study_id,
    )
    return create_direct_research_preview(
        organization_id=organization_id,
        study_id=study_id,
        candidate_id=candidate_id,
        product_snapshot_id=preflight.product_snapshot_id,
        content_generator=content_generator,
        page_provider=page_provider,
    )


__all__ = [
    "CNINFO_DISCLOSURE_SOURCE_ID",
    "DOUBAO_SEARCH_SOURCE_ID",
    "DoubaoCandidateToPageError",
    "DoubaoCandidateToPagePreflightV1",
    "preflight_doubao_candidate_to_page",
    "run_doubao_candidate_to_page",
]
