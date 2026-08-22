"""Canonical, zero-send materialization for one Agent-led Pilot checkpoint."""

from __future__ import annotations

import json
from datetime import timedelta
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from growth_runtime.live_research_doubao_search import (
    LiveResearchDoubaoExecutionAdmissionV1,
    LiveResearchDoubaoSearchExecutionRequestV1,
    LiveResearchDoubaoSearchExecutionResultV1,
)
from growth_runtime.live_research_exact_search_contracts import (
    LiveResearchExactSearchPreparationLedgerEntryV1,
)
from growth_runtime.live_research_hypothesis_application import (
    apply_live_research_exact_preparation_to_hypothesis_v1,
)
from growth_runtime.pilot_doubao_account_discovery import (
    build_doubao_account_discovery_query,
)
from market_research.doubao_production_pilot import execute_doubao_account_discovery_round
from market_research.models import (
    LiveShadowStudy,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
)
from market_research.services import create_live_shadow_study
from organizations.models import Membership
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from providers.contracts import canonical_sha256
from team_runtime.models import TeamRun
from teams.models import MandateStatus

_EXACT_KEY = "live_research_exact_search_preparations_v1"
_DOUBAO_ADMISSION_KEY = "live_research_doubao_execution_admissions_v1"
_DOUBAO_RESULT_KEY = "live_research_doubao_search_results_v1"


class PilotCheckpointMaterializationError(RuntimeError):
    pass


def _only_ledger_receipt(usage: dict, key: str, model):
    rows = usage.get(key, [])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise PilotCheckpointMaterializationError(f"{key}: expected exactly one ledger row")
    receipt = rows[0].get("receipt")
    if not isinstance(receipt, dict):
        raise PilotCheckpointMaterializationError(f"{key}: receipt is missing")
    return model.model_validate(receipt)


def _doubao_request_and_result(usage: dict):
    rows = usage.get(_DOUBAO_RESULT_KEY, [])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise PilotCheckpointMaterializationError(
            f"{_DOUBAO_RESULT_KEY}: expected exactly one ledger row"
        )
    request = rows[0].get("request")
    receipt = rows[0].get("receipt")
    if not isinstance(request, dict) or not isinstance(receipt, dict):
        raise PilotCheckpointMaterializationError(
            f"{_DOUBAO_RESULT_KEY}: request or receipt is missing"
        )
    return (
        LiveResearchDoubaoSearchExecutionRequestV1.model_validate(request),
        LiveResearchDoubaoSearchExecutionResultV1.model_validate_json(
            json.dumps(receipt),
            strict=False,
        ),
    )


def _actor_for_run(run: TeamRun):
    actor = run.mandate.activated_by
    if (
        actor is None
        or not Membership.objects.filter(
            organization_id=run.organization_id,
            user=actor,
            is_active=True,
        ).exists()
    ):
        raise PilotCheckpointMaterializationError("active Mandate operator is unavailable")
    return actor


def _uuid_ref(value: str, prefix: str) -> UUID:
    if not value.startswith(prefix):
        raise PilotCheckpointMaterializationError(f"invalid reference: {value}")
    try:
        return UUID(value.removeprefix(prefix))
    except ValueError as exc:
        raise PilotCheckpointMaterializationError(f"invalid UUID reference: {value}") from exc


def _reusable_checkpoint_study(
    *,
    team_run: TeamRun,
    study_key: str,
    hypothesis: ProductMarketHypothesis,
    binding: SearchProviderBinding,
    query_hash: str,
    budget_limit_micros: int,
    checked_at,
) -> LiveShadowStudy | None:
    study = LiveShadowStudy.objects.filter(
        organization_id=team_run.organization_id,
        study_key=study_key,
    ).first()
    if study is None:
        return None
    if (
        study.execution_mode != "LIVE"
        or study.simulation
        or study.product_snapshot_id != hypothesis.product_snapshot_id
        or study.product_promotion_assessment_id != hypothesis.product_promotion_assessment_id
        or study.product_market_hypothesis_id != hypothesis.id
        or study.search_provider_binding_id != binding.id
        or study.mandate_id != team_run.mandate_id
        or study.runtime_binding_id != team_run.runtime_binding_id
        or study.initial_query_strategy_hash != query_hash
        or study.budget_limit_micros != budget_limit_micros
        or study.planned_round_count != 1
        or study.research_scope_document.get("schema_version") != "live-shadow-research-scope-v1"
        or study.research_scope_document.get("product_terms")
        != [hypothesis.product_snapshot.product_name]
        or study.multiround_authority_document != {}
        or study.multiround_authority_hash != ""
    ):
        raise PilotCheckpointMaterializationError("canonical checkpoint Study lineage drifted")
    if study.expires_at <= checked_at:
        return None
    completed_round_exists = SearchRun.objects.filter(
        organization_id=team_run.organization_id,
        study=study,
        status="COMPLETED",
    ).exists()
    remaining_budget_micros = (
        study.budget_limit_micros - study.reserved_cost_micros - study.charged_cost_micros
    )
    if not completed_round_exists and remaining_budget_micros < budget_limit_micros:
        # Study 预算不可扩写；失败轮次已保守扣费时，保留旧账本并由调用方
        # 使用下一个确定性 study_key 创建新的单轮有界 Study。
        return None
    return study


@transaction.atomic
def _close_completed_research_selection(*, team_run: TeamRun, actor) -> bool:
    hypothesis = (
        ProductMarketHypothesis.objects.select_for_update()
        .select_related("mandate")
        .filter(
            team_id=team_run.team_id,
            execution_mode="LIVE",
            simulation=False,
            status__in=[
                ProductMarketHypothesisStatus.SELECTED,
                ProductMarketHypothesisStatus.TESTING,
            ],
        )
        .first()
    )
    if hypothesis is None:
        return False
    rationale = hypothesis.selection_rationale
    superseded_research_selection = (
        hypothesis.mandate_id != team_run.mandate_id
        and hypothesis.mandate.status == MandateStatus.SUPERSEDED
    )
    completed_canonical_search = SearchRun.objects.filter(
        organization_id=team_run.organization_id,
        study__product_market_hypothesis=hypothesis,
        status="COMPLETED",
    ).exists()
    if (
        hypothesis.preferred_channel != "NO_OUTBOUND_CHANNEL"
        or not isinstance(rationale, dict)
        or rationale.get("research_only") is not True
        or rationale.get("delivery_authorization") != "NONE"
        or not (completed_canonical_search or superseded_research_selection)
    ):
        return False
    before = hypothesis.status
    updated_rationale = dict(rationale)
    updated_rationale.update(
        {
            "checkpoint_status": (
                "COMPLETED_ZERO_SEND"
                if completed_canonical_search
                else "SUPERSEDED_BEFORE_CANONICAL_CHECKPOINT"
            ),
            "commercial_result": "INCONCLUSIVE",
        }
    )
    hypothesis.status = ProductMarketHypothesisStatus.INCONCLUSIVE
    hypothesis.selection_rationale = updated_rationale
    hypothesis.save(update_fields=["status", "selection_rationale", "updated_at"])
    AuditEvent.objects.create(
        organization_id=team_run.organization_id,
        execution_mode="LIVE",
        actor_type=ActorType.USER,
        actor_id=str(actor.id),
        action="portfolio.live_research_checkpoint_closed",
        entity_type="ProductMarketHypothesis",
        entity_id=hypothesis.id,
        before={"status": before},
        after={
            "status": ProductMarketHypothesisStatus.INCONCLUSIVE,
            "checkpoint_status": updated_rationale["checkpoint_status"],
            "commercial_result": "INCONCLUSIVE",
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        },
        request_id=f"pilot-checkpoint:{team_run.id}",
    )
    return True


def materialize_agent_canonical_discovery(*, team_run: TeamRun) -> dict[str, str | int]:
    """Replay one frozen Agent query through the canonical Study/Search ledger."""

    usage = team_run.usage if isinstance(team_run.usage, dict) else {}
    exact = _only_ledger_receipt(
        usage,
        _EXACT_KEY,
        LiveResearchExactSearchPreparationLedgerEntryV1,
    )
    admission = _only_ledger_receipt(
        usage,
        _DOUBAO_ADMISSION_KEY,
        LiveResearchDoubaoExecutionAdmissionV1,
    )
    request, result = _doubao_request_and_result(usage)
    if (
        admission.exact_search_preparation_hash != exact.preparation_receipt_hash
        or request.query_plan.plan_ref != result.query_plan_ref
        or request.query_plan_artifact_hash != result.query_plan_artifact_hash
        or admission.query_plan_ref != result.query_plan_ref
        or admission.query_plan_hash != result.query_plan_hash
    ):
        raise PilotCheckpointMaterializationError("Agent discovery lineage does not reconcile")

    actor = _actor_for_run(team_run)
    _close_completed_research_selection(team_run=team_run, actor=actor)
    # The first doubao round selects the team's unique research hypothesis;
    # later continuation rounds must reuse that already-SELECTED hypothesis
    # instead of re-selecting (which the unique-selection fence rejects).
    hypothesis = (
        ProductMarketHypothesis.objects.select_related("product_snapshot")
        .filter(
            team=team_run.team,
            execution_mode="LIVE",
            simulation=False,
            status=ProductMarketHypothesisStatus.SELECTED,
        )
        .first()
    )
    if hypothesis is None:
        application = apply_live_research_exact_preparation_to_hypothesis_v1(
            organization=team_run.organization,
            actor=actor,
            research_team_run_id=team_run.id,
            preparation_receipt_hash=exact.preparation_receipt_hash,
            request_id=f"pilot-checkpoint:{team_run.id}",
        )
        hypothesis = application.hypothesis
    binding_id = _uuid_ref(admission.search_provider_binding_ref, "search-provider-binding:")
    admission_id = _uuid_ref(admission.search_provider_admission_ref, "search-provider-admission:")
    binding = SearchProviderBinding.objects.get(
        id=binding_id,
        organization_id=team_run.organization_id,
        execution_mode="LIVE",
        simulation=False,
    )
    database_admission = SearchProviderAdmission.objects.get(
        id=admission_id,
        organization_id=team_run.organization_id,
        provider_binding=binding,
        operation_scope="SEARCH_ONLY",
    )
    now = timezone.now()
    upper_bounds = [binding.expires_at, database_admission.expires_at, now + timedelta(hours=1)]
    if team_run.mandate.expires_at is not None:
        upper_bounds.append(team_run.mandate.expires_at)
    expires_at = min(value for value in upper_bounds if value is not None)
    if expires_at <= now:
        raise PilotCheckpointMaterializationError("canonical Search authority has expired")

    query = build_doubao_account_discovery_query(
        request.query_plan,
        query_plan_artifact_ref=request.query_plan_artifact_ref,
        query_plan_artifact_hash=request.query_plan_artifact_hash,
        canonical_product_snapshot_ref=str(hypothesis.product_snapshot_id),
        canonical_product_snapshot_hash=(
            hypothesis.product_snapshot.content_hash.removeprefix("sha256:")
        ),
        canonical_product_terms=(hypothesis.product_snapshot.product_name,),
        max_page_size=5,
        provider_max_page_size=int(binding.source_policy_document["max_page_size"]),
    )
    base_study_key = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-checkpoint-study-key.v3",
            "result_hash": result.result_hash,
        }
    )
    query_hash = canonical_sha256(query)
    study = None
    study_key = base_study_key
    for attempt_ordinal in range(1, 33):
        if attempt_ordinal > 1:
            study_key = canonical_sha256(
                {
                    "schema_version": "showra.growth.pilot-checkpoint-study-key.v4",
                    "result_hash": result.result_hash,
                    "attempt_ordinal": attempt_ordinal,
                }
            )
        study = _reusable_checkpoint_study(
            team_run=team_run,
            study_key=study_key,
            hypothesis=hypothesis,
            binding=binding,
            query_hash=query_hash,
            budget_limit_micros=query.max_cost_micros,
            checked_at=now,
        )
        if study is not None:
            break
        if not LiveShadowStudy.objects.filter(
            organization_id=team_run.organization_id,
            study_key=study_key,
        ).exists():
            break
    else:
        raise PilotCheckpointMaterializationError(
            "canonical checkpoint Study retry limit exhausted"
        )
    if study is None:
        study = create_live_shadow_study(
            organization_id=team_run.organization_id,
            study_key=study_key,
            product_snapshot_id=hypothesis.product_snapshot_id,
            product_promotion_assessment_id=hypothesis.product_promotion_assessment_id,
            product_market_hypothesis_id=hypothesis.id,
            provider_binding_id=binding.id,
            mandate_id=team_run.mandate_id,
            runtime_binding_id=team_run.runtime_binding_id,
            planned_round_count=1,
            schedule_document={"rounds": [{"round_number": 1, "scheduled_for": now.isoformat()}]},
            initial_query_strategy_hash=query_hash,
            budget_limit_micros=query.max_cost_micros,
            admitted_at=max(binding.admitted_at, database_admission.issued_at),
            expires_at=expires_at,
            correlation_id=team_run.correlation_id,
        )
    outcome = execute_doubao_account_discovery_round(
        organization=team_run.organization,
        study=study,
        query=query,
        round_number=1,
    )
    _close_completed_research_selection(team_run=team_run, actor=actor)
    return {
        "study_id": str(study.id),
        "hypothesis_id": str(hypothesis.id),
        "search_run_id": str(outcome["run_id"]),
        "candidate_count": int(outcome.get("candidate_count", 0)),
    }


__all__ = [
    "PilotCheckpointMaterializationError",
    "materialize_agent_canonical_discovery",
]
