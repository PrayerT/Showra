"""Read-only customer projection for one LIVE, zero-send Pilot checkpoint run."""

from __future__ import annotations

from uuid import UUID

from market_research.models import (
    SearchCandidateObservation,
    ShadowQualificationDecision,
)
from portfolio.models import PortfolioSnapshot, ProductMarketHypothesis
from team_runtime.models import TeamRun


def _reference_uuid(value: object, *, prefix: str) -> UUID | None:
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    try:
        return UUID(value.removeprefix(prefix))
    except ValueError:
        return None


def resolve_pilot_checkpoint_portfolio(*, team_run: TeamRun) -> PortfolioSnapshot | None:
    """Resolve the frozen product-truth portfolio for a customer-facing TeamRun."""

    direct = (
        PortfolioSnapshot.objects.select_related("team_run")
        .filter(
            organization_id=team_run.organization_id,
            team_run=team_run,
            execution_mode="LIVE",
            simulation=False,
        )
        .first()
    )
    if direct is not None:
        return direct

    usage = team_run.usage if isinstance(team_run.usage, dict) else {}
    run_input = usage.get("run_input")
    if not isinstance(run_input, dict):
        return None
    receipt = run_input.get("product_truth_receipt")
    if not isinstance(receipt, dict):
        return None
    portfolio_id = _reference_uuid(
        receipt.get("portfolio_snapshot_ref"),
        prefix="portfolio-snapshot:",
    )
    materialization_run_id = _reference_uuid(
        receipt.get("materialization_team_run_ref"),
        prefix="team-run:",
    )
    if portfolio_id is None or materialization_run_id is None:
        return None
    return (
        PortfolioSnapshot.objects.select_related("team_run")
        .filter(
            id=portfolio_id,
            organization_id=team_run.organization_id,
            team_run_id=materialization_run_id,
            execution_mode="LIVE",
            simulation=False,
        )
        .first()
    )


def _source_urls(candidate: SearchCandidateObservation) -> list[str]:
    urls: list[str] = []
    for item in candidate.source_ref_documents:
        if isinstance(item, dict):
            value = item.get("source_uri")
            if isinstance(value, str) and value.startswith("https://") and value not in urls:
                urls.append(value)
    for evidence in candidate.source_evidence_snapshots.all():
        if evidence.source_uri not in urls:
            urls.append(evidence.source_uri)
    return urls


def _qualification(candidate: SearchCandidateObservation) -> tuple[str, list[str]]:
    if candidate.resolved_identity_id:
        decision = (
            ShadowQualificationDecision.objects.filter(
                organization_id=candidate.organization_id,
                search_run_id=candidate.search_run_id,
                legal_entity_id=candidate.resolved_identity_id,
            )
            .order_by("-decision_version", "-created_at")
            .first()
        )
        if decision is not None:
            return decision.recommendation, list(decision.reason_codes)
    if candidate.source_evidence_snapshots.filter(fetch_receipt_verified=True).exists():
        return "REVIEW", ["QUALIFICATION_GATE_NOT_COMPLETED"]
    return "UNVERIFIED", ["INDEPENDENT_SOURCE_FETCH_REQUIRED"]


def _catalogs(result_refs: list[str]) -> list[dict[str, str]]:
    catalogs: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for ref in result_refs:
        if ref.startswith("product-catalog-candidate:"):
            if current:
                catalogs.append(current)
            current = {"candidate_id": ref.split(":", 1)[1]}
        elif ref.startswith("product-catalog-page-version:"):
            current["page_version_id"] = ref.split(":", 1)[1]
        elif ref.startswith("product-catalog-preview:"):
            current["preview_ref"] = ref.split(":", 1)[1]
    if current:
        catalogs.append(current)
    return catalogs


def build_pilot_checkpoint_projection(*, team_run: TeamRun) -> dict[str, object]:
    if team_run.execution_mode != "LIVE" or team_run.simulation:
        return {
            "checkpoint": "NOT_APPLICABLE",
            "pilot_completed": False,
            "execution_mode": team_run.execution_mode,
            "simulation": team_run.simulation,
            "team_run_id": str(team_run.id),
            "products": [],
            "candidates": [],
            "catalogs": [],
            "next_gate": "该运行不是 LIVE 甲方可见交付检查点。",
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }

    portfolio = resolve_pilot_checkpoint_portfolio(team_run=team_run)
    products: list[dict[str, object]] = []
    if portfolio is not None:
        hypotheses = ProductMarketHypothesis.objects.select_related("product_snapshot").filter(
            organization_id=team_run.organization_id,
            portfolio_snapshot=portfolio,
            execution_mode="LIVE",
            simulation=False,
        )
        for hypothesis in hypotheses.order_by("-product_market_score", "id"):
            products.append(
                {
                    "product_snapshot_id": str(hypothesis.product_snapshot_id),
                    "product_name": hypothesis.product_snapshot.product_name,
                    "model_number": hypothesis.product_snapshot.model_number or "",
                    "category": hypothesis.product_snapshot.category or "",
                    "application_scenario": hypothesis.application_scenario,
                    "downstream_industry": hypothesis.downstream_industry,
                    "target_account_type": hypothesis.target_account_type,
                    "geographic_region": hypothesis.geographic_region,
                    "selection_rationale": hypothesis.selection_rationale,
                    "unknowns": hypothesis.unknowns,
                    "status": hypothesis.status,
                }
            )

    candidate_query = SearchCandidateObservation.objects.select_related(
        "search_run",
        "resolved_identity",
    ).prefetch_related(
        "source_evidence_snapshots",
        "b2b_directory_evidence",
        "website_attribution_evidence",
        "downstream_match_receipts",
    )
    if portfolio is None:
        candidate_query = candidate_query.none()
    else:
        candidate_query = candidate_query.filter(
            organization_id=team_run.organization_id,
            search_run__study__portfolio_snapshot=portfolio,
        )

    candidates: list[dict[str, object]] = []
    for candidate in candidate_query.order_by("created_at", "id"):
        qualification_status, reason_codes = _qualification(candidate)
        downstream = candidate.downstream_match_receipts.first()
        b2b_channels = [
            channel
            for evidence in candidate.b2b_directory_evidence.all()
            for channel in evidence.public_contact
            if isinstance(channel, dict)
        ]
        website_channels = [
            channel
            for evidence in candidate.website_attribution_evidence.all()
            for channel in evidence.public_channels
            if isinstance(channel, dict)
        ]
        evidence_rows = list(candidate.source_evidence_snapshots.all())
        candidates.append(
            {
                "id": str(candidate.id),
                "company_name": candidate.legal_name_hint,
                "jurisdiction": candidate.jurisdiction_hint,
                "qualification_status": qualification_status,
                "reason_codes": reason_codes,
                "downstream_fit": downstream.verdict if downstream is not None else "UNKNOWN",
                "downstream_rationale": downstream.rationale if downstream is not None else "",
                "public_channel_count": len(b2b_channels) + len(website_channels),
                "source_urls": _source_urls(candidate),
                "source_fetch_count": len(evidence_rows),
                "verified_source_fetch_count": sum(
                    1 for evidence in evidence_rows if evidence.fetch_receipt_verified
                ),
                "latest_source_captured_at": (
                    max(evidence.captured_at for evidence in evidence_rows).isoformat()
                    if evidence_rows
                    else None
                ),
            }
        )

    result_refs = list(team_run.result_refs)
    if portfolio is not None and portfolio.team_run_id != team_run.id:
        result_refs.extend(portfolio.team_run.result_refs)
    catalogs = _catalogs(list(dict.fromkeys(result_refs)))
    ready_count = sum(
        1
        for candidate in candidates
        if candidate["qualification_status"] in {"CANARY_CANDIDATE", "ALLOW"}
        and candidate["public_channel_count"] > 0
    )
    if not candidates:
        next_gate = "本轮尚未形成自主发现候选。"
    elif not any(candidate["verified_source_fetch_count"] for candidate in candidates):
        next_gate = "等待独立公开来源复取。"
    elif not catalogs:
        next_gate = "等待生成专属产品图册。"
    elif ready_count == 0:
        next_gate = "候选尚未同时通过主体、下游匹配和企业渠道门。"
    else:
        next_gate = "可由甲方决定是否创建并授权真实 Campaign。"

    usage = team_run.usage if isinstance(team_run.usage, dict) else {}
    return {
        "checkpoint": "PILOT_PREVIEW_A",
        "pilot_completed": False,
        "execution_mode": team_run.execution_mode,
        "simulation": team_run.simulation,
        "team_run_id": str(team_run.id),
        "products": products,
        "candidates": candidates,
        "catalogs": catalogs,
        "next_gate": next_gate,
        "provider_send_count": int(usage.get("provider_send_count", 0)),
        "customer_side_effect_count": int(usage.get("customer_side_effect_count", 0)),
    }


__all__ = ["build_pilot_checkpoint_projection", "resolve_pilot_checkpoint_portfolio"]
