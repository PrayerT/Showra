from __future__ import annotations

import json
from io import StringIO
from pathlib import Path
from uuid import UUID

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from audit.models import AuditEvent
from experiments.models import MarketExperiment
from growth_runtime.portfolio_contracts import PortfolioAgentRole, PortfolioArtifactType
from growth_runtime.portfolio_django_port import (
    DjangoPortfolioRuntimePortV1,
    build_portfolio_run_input,
)
from portfolio.hypothesis_services import apply_product_market_hypothesis_artifacts
from portfolio.models import (
    OpportunityBacklogItem,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
)
from team_runtime.models import (
    OutboxStatus,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
)
from team_runtime.slice3_context_services import (
    LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR,
    MANDATE_SUPERSEDED_REASON,
    Slice3ContextUpgradeError,
    upgrade_sintera_slice3_context,
)
from teams.models import GrowthMandate, MandateStatus
from teams.services import control_team
from tests.test_experiment_services import _create, _prepared_graph
from tests.test_hypothesis_application_services import _application_graph, _apply
from tests.test_portfolio_django_port import _artifact_write, _outputs

pytestmark = pytest.mark.django_db(transaction=True)


def _actor(slug: str):
    return get_user_model().objects.create_user(
        username=f"{slug}-operator",
        password="test-only-password",
    )


def _complete_legacy_lineage(slug: str):
    graph = _application_graph(slug)
    application = _apply(graph)
    team_run = graph["team_run"]
    team_run.status = TeamRunStatus.COMPLETED
    team_run.outcome = TeamRunOutcome.PROGRESSED
    team_run.completed_at = timezone.now()
    team_run.save(update_fields=["status", "outcome", "completed_at", "updated_at"])
    return graph, application


def _upgrade(graph):
    return upgrade_sintera_slice3_context(
        organization_slug=graph["organization"].slug,
        manifest_payload=graph["manifest"],
        override_bundle_payload=graph["overrides"],
        catalog_bundle_payload=graph["catalog"],
    )


def _apply_new_portfolio_lineage(team_run_id: UUID):
    run_input = build_portfolio_run_input(team_run_id=team_run_id)
    port = DjangoPortfolioRuntimePortV1()
    admission = async_to_sync(port.admit_run)(run_input)
    assert admission.admitted is True
    outputs = _outputs(run_input)
    artifact_ids: list[UUID] = []
    source_refs: list[str] = []
    for role, artifact_type, output in zip(
        PortfolioAgentRole,
        PortfolioArtifactType,
        outputs,
        strict=True,
    ):
        receipt = async_to_sync(port.persist_artifact)(
            _artifact_write(
                run_input=run_input,
                role=role,
                artifact_type=artifact_type,
                structured_output=output,
                source_refs=tuple(source_refs),
            )
        )
        artifact_ids.append(UUID(receipt.artifact_ref.rsplit(":", 1)[1]))
        source_refs.append(receipt.artifact_ref)
    return apply_product_market_hypothesis_artifacts(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        portfolio_strategist_artifact_id=artifact_ids[0],
        market_research_artifact_id=artifact_ids[1],
        risk_review_artifact_id=artifact_ids[2],
        growth_lead_artifact_id=artifact_ids[3],
    )


def test_context_upgrade_preserves_history_and_replays_with_new_lineage() -> None:
    graph, old_application = _complete_legacy_lineage("slice3-context-upgrade")
    old_run = graph["team_run"]
    old_binding = old_run.runtime_binding
    old_mandate = old_run.mandate
    old_snapshot = graph["portfolio_snapshot"]

    first = _upgrade(graph)

    old_mandate.refresh_from_db()
    old_binding.refresh_from_db()
    old_selected = ProductMarketHypothesis.objects.get(id=old_application.selected_hypothesis_id)
    new_mandate = GrowthMandate.objects.get(id=first.mandate_id)
    new_binding = TeamRuntimeBinding.objects.get(id=first.binding_id)
    new_run = TeamRun.objects.get(id=first.team_run_id)
    assert first.created is True
    assert old_mandate.status == MandateStatus.SUPERSEDED
    assert old_binding.desired_state == RuntimeDesiredState.STOPPED
    assert old_binding.observed_state == RuntimeObservedState.STOPPED
    assert old_selected.status == ProductMarketHypothesisStatus.STALE
    assert MANDATE_SUPERSEDED_REASON in old_selected.stale_reason_codes
    assert (
        MANDATE_SUPERSEDED_REASON
        in OpportunityBacklogItem.objects.get(hypothesis=old_selected).blocked_reason_codes
    )
    assert new_mandate.supersedes_id == old_mandate.id
    assert new_mandate.version == old_mandate.version + 1
    assert new_mandate.status == MandateStatus.ACTIVE
    assert new_mandate.daily_delivery_limit == 10
    assert str(new_mandate.total_budget) == "500.00"
    assert new_mandate.max_followups == 1
    assert new_mandate.allow_auto_create_experiment is True
    assert new_mandate.effective_from == graph["scenario"].clock_origin
    assert new_mandate.allow_auto_promote is True
    assert new_binding.activation_epoch == old_binding.activation_epoch + 1
    assert new_binding.mandate_id == new_mandate.id
    assert new_run.mandate_id == new_mandate.id
    assert new_run.portfolio_snapshot_id == first.portfolio_snapshot_id
    assert ProductPromotionAssessment.objects.filter(team_run=new_run).count() == 50
    assert TeamWorkItem.objects.filter(team_run=new_run).count() == 4
    assert TeamRun.objects.filter(id=old_run.id).exists()
    assert PortfolioSnapshot.objects.filter(id=old_snapshot.id).exists()

    new_application = _apply_new_portfolio_lineage(first.team_run_id)
    new_selected = ProductMarketHypothesis.objects.get(id=new_application.selected_hypothesis_id)
    assert new_selected.id != old_selected.id
    assert new_selected.mandate_id == new_mandate.id
    assert new_selected.portfolio_snapshot_id == first.portfolio_snapshot_id
    assert new_selected.status == ProductMarketHypothesisStatus.SELECTED
    assert ProductMarketHypothesis.objects.filter(team=graph["team"]).count() == 12

    replay = _upgrade(graph)

    assert replay.created is False
    assert replay.mandate_id == first.mandate_id
    assert replay.binding_id == first.binding_id
    assert replay.team_run_id == first.team_run_id
    assert replay.portfolio_snapshot_id == first.portfolio_snapshot_id
    assert GrowthMandate.objects.filter(company_growth_team=graph["team"]).count() == 2
    assert TeamRuntimeBinding.objects.filter(team=graph["team"]).count() == 2
    assert TeamRun.objects.filter(team=graph["team"]).count() == 2
    assert (
        AuditEvent.objects.filter(
            action="runtime_binding.drained_offline_replay_retired",
            entity_id=old_binding.id,
        ).count()
        == 1
    )
    assert (
        AuditEvent.objects.filter(
            action="portfolio.slice3_context_rebuilt",
            entity_id=first.portfolio_snapshot_id,
        ).count()
        == 1
    )


def test_bootstrap_command_reuses_the_upgraded_context(monkeypatch) -> None:
    graph, _old_application = _complete_legacy_lineage("slice3-context-command")
    pinned_hypothesis_id = None

    def fake_portfolio_run(*, organization_slug: str, timeout_seconds: int):
        nonlocal pinned_hypothesis_id
        assert organization_slug == graph["organization"].slug
        assert timeout_seconds == 120
        assert GrowthMandate.objects.filter(
            company_growth_team=graph["team"],
            status=MandateStatus.ACTIVE,
        ).exists()
        if pinned_hypothesis_id is None:
            graph["team"].refresh_from_db()
            team_run = TeamRun.objects.get(
                runtime_binding_id=graph["team"].active_runtime_binding_id
            )
            application = _apply_new_portfolio_lineage(team_run.id)
            pinned_hypothesis_id = application.selected_hypothesis_id
        return {
            "selected_hypothesis_id": str(pinned_hypothesis_id),
            "external_side_effect_count": 0,
        }

    monkeypatch.setattr(
        "growth_runtime.management.commands.bootstrap_sintera_slice3_context."
        "run_sintera_slice2_team_run",
        fake_portfolio_run,
    )
    fixture_dir = Path(__file__).parent / "fixtures" / "portfolio" / "sintera_slice2_v1"

    def invoke():
        stdout = StringIO()
        call_command(
            "bootstrap_sintera_slice3_context",
            organization_slug=graph["organization"].slug,
            fixture_dir=str(fixture_dir),
            timeout=120,
            stdout=stdout,
        )
        return json.loads(stdout.getvalue())

    first = invoke()
    ProductMarketHypothesis.objects.filter(id=first["selected_hypothesis_id"]).update(
        status=ProductMarketHypothesisStatus.TESTING
    )
    replay = invoke()
    ProductMarketHypothesis.objects.filter(id=first["selected_hypothesis_id"]).update(
        status=ProductMarketHypothesisStatus.VALIDATED
    )
    with pytest.raises(
        CommandError,
        match="SLICE3_CONTEXT_VALIDATED_LINEAGE_INVALID",
    ):
        invoke()

    assert first["context_created"] is True
    assert replay["context_created"] is False
    assert replay["mandate_id"] == first["mandate_id"]
    assert replay["runtime_binding_id"] == first["runtime_binding_id"]
    assert replay["team_run_id"] == first["team_run_id"]
    assert replay["selected_hypothesis_id"] == first["selected_hypothesis_id"]
    assert first["external_side_effect_count"] == 0


def test_existing_stop_intent_is_terminalized_before_local_retirement() -> None:
    graph, _application = _complete_legacy_lineage("slice3-context-stop-intent")
    command = control_team(
        organization=graph["organization"],
        actor=_actor("slice3-context-stop-intent"),
        command_type=RuntimeCommandType.STOP,
        idempotency_key="slice3-context-existing-stop:v1",
    )
    outbox = RuntimeOutboxMessage.objects.get(command=command)

    result = _upgrade(graph)

    command.refresh_from_db()
    outbox.refresh_from_db()
    assert result.created is True
    assert command.status == RuntimeCommandStatus.APPLIED
    assert command.error_details["reason_code"] == LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR
    assert outbox.status == OutboxStatus.DEAD_LETTER
    assert outbox.last_error == LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR
    assert (
        AuditEvent.objects.filter(
            action="runtime_binding.legacy_stop_intents_settled",
            entity_id=graph["team_run"].runtime_binding_id,
        ).count()
        == 1
    )


def test_open_team_run_fails_closed() -> None:
    running = _application_graph("slice3-context-running")
    _apply(running)
    with pytest.raises(Slice3ContextUpgradeError, match="SLICE3_CONTEXT_TEAM_RUN_OPEN"):
        _upgrade(running)
    assert GrowthMandate.objects.filter(company_growth_team=running["team"]).count() == 1
    assert (
        ProductMarketHypothesis.objects.filter(
            team=running["team"], status=ProductMarketHypothesisStatus.SELECTED
        ).count()
        == 1
    )


def test_open_experiment_fails_closed() -> None:
    experiment_graph, binding, mandate, hypothesis = _prepared_graph("slice3-context-experiment")
    team_run = experiment_graph["team_run"]
    team_run.status = TeamRunStatus.COMPLETED
    team_run.outcome = TeamRunOutcome.PROGRESSED
    team_run.completed_at = timezone.now()
    team_run.save(update_fields=["status", "outcome", "completed_at", "updated_at"])
    _create(experiment_graph, binding, mandate, hypothesis)
    assert MarketExperiment.objects.filter(team=experiment_graph["team"]).exists()
    with pytest.raises(Slice3ContextUpgradeError, match="SLICE3_CONTEXT_EXPERIMENT_OPEN"):
        _upgrade(experiment_graph)
    assert GrowthMandate.objects.filter(company_growth_team=experiment_graph["team"]).count() == 1


def test_non_stop_runtime_command_blocks_context_replacement() -> None:
    graph, _application = _complete_legacy_lineage("slice3-context-pause-intent")
    control_team(
        organization=graph["organization"],
        actor=_actor("slice3-context-pause-intent"),
        command_type=RuntimeCommandType.PAUSE,
        idempotency_key="slice3-context-pause:v1",
    )

    with pytest.raises(
        Slice3ContextUpgradeError,
        match="SLICE3_CONTEXT_RUNTIME_COMMAND_PENDING",
    ):
        _upgrade(graph)

    assert GrowthMandate.objects.filter(company_growth_team=graph["team"]).count() == 1
    assert (
        TeamRuntimeBinding.objects.get(id=graph["team_run"].runtime_binding_id).observed_state
        != RuntimeObservedState.STOPPED
    )
