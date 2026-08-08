from __future__ import annotations

import json
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from growth_runtime.management.commands.run_growth_portfolio_worker import (
    unsafe_worker_environment_names,
)
from growth_runtime.management.commands.run_sintera_slice2_team_run import (
    TemporalPortfolioExecution,
)
from growth_runtime.portfolio_contracts import (
    PortfolioAgentRole,
    PortfolioAgentUsageV1,
    PortfolioArtifactType,
    PortfolioRunDecisionV1,
    PortfolioRunResultV1,
)
from growth_runtime.portfolio_django_port import DjangoPortfolioRuntimePortV1
from portfolio.models import (
    OpportunityBacklogItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
)
from team_runtime.models import (
    AgentArtifact,
    ArtifactApplication,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
)
from team_runtime.portfolio_services import (
    PORTFOLIO_PRE_ARTIFACT_RECOVERY_MARKER,
    PortfolioTeamRunExecutionError,
    portfolio_team_run_summary,
    prepare_portfolio_team_run,
)
from tests.test_portfolio_django_port import _artifact_write, _outputs
from tests.test_sintera_slice2_acceptance_command import (
    _project_frozen_catalog,
)
from tests.test_sintera_slice2_acceptance_command import (
    _run_command as run_scan_command,
)

pytestmark = pytest.mark.django_db(transaction=True)


class _FakeTemporalExecution:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, *, prepared, run_input, timeout_seconds, configured):
        self.calls += 1
        assert timeout_seconds == 120
        assert configured.namespace == prepared.temporal_namespace
        assert configured.task_queue == prepared.task_queue
        port = DjangoPortfolioRuntimePortV1()
        admission = await port.admit_run(run_input)
        assert admission.admitted is True

        outputs = _outputs(run_input)
        source_refs: list[str] = []
        receipts = []
        for role, artifact_type, output in zip(
            PortfolioAgentRole,
            PortfolioArtifactType,
            outputs,
            strict=True,
        ):
            receipt = await port.persist_artifact(
                _artifact_write(
                    run_input=run_input,
                    role=role,
                    artifact_type=artifact_type,
                    structured_output=output,
                    source_refs=tuple(source_refs),
                )
            )
            receipts.append(receipt)
            source_refs.append(receipt.artifact_ref)

        proposal = outputs[0].proposals[0]
        result = PortfolioRunResultV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            scenario_id=run_input.scenario_id,
            scenario_version=run_input.scenario_version,
            scenario_content_hash=run_input.scenario_content_hash,
            decision=PortfolioRunDecisionV1(
                decision="SELECT",
                selected_proposal_key=proposal.proposal_key,
                selected_product_snapshot_ref=proposal.product_snapshot_ref,
                selected_promotion_assessment_ref=proposal.promotion_assessment_ref,
                selected_proposal_artifact_ref=receipts[0].artifact_ref,
                reason_codes=("ELIGIBLE_PRODUCT_SELECTED",),
                requires_application_service=True,
            ),
            artifact_refs=tuple(receipts),
            agent_execution_order=tuple(PortfolioAgentRole),
            usage=tuple(
                PortfolioAgentUsageV1(
                    role=role,
                    requests=1,
                    input_tokens=32,
                    output_tokens=32,
                )
                for role in PortfolioAgentRole
            ),
        )
        return TemporalPortfolioExecution(
            result=result,
            run_id="fake-temporal-portfolio-run-v1",
            reused=False,
        )


def _run_team_command(*, slug: str) -> dict:
    stdout = StringIO()
    call_command(
        "run_sintera_slice2_team_run",
        organization_slug=slug,
        timeout=120,
        stdout=stdout,
    )
    return json.loads(stdout.getvalue())


def _configure_temporal_env(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_TEMPORAL_ADDRESS", "127.0.0.1:7233")
    monkeypatch.setenv("GROWTH_TEMPORAL_NAMESPACE", "showra-growth-dry-run-v1")
    monkeypatch.setenv(
        "GROWTH_TEMPORAL_TASK_QUEUE",
        "showra-growth-portfolio-offline-replay-v1",
    )


def test_real_port_application_path_completes_slice2_idempotently(monkeypatch) -> None:
    _configure_temporal_env(monkeypatch)
    organization = _project_frozen_catalog(slug="slice2-temporal-command")
    scan = run_scan_command(slug=organization.slug)
    binding = TeamRuntimeBinding.objects.get(id=scan["runtime_binding_id"])
    assert binding.observed_state == RuntimeObservedState.STARTING
    assert TeamRun.objects.get(id=scan["team_run_id"]).status == TeamRunStatus.RUNNING

    fake_temporal = _FakeTemporalExecution()
    monkeypatch.setattr(
        "growth_runtime.management.commands.run_sintera_slice2_team_run."
        "execute_portfolio_temporal_workflow",
        fake_temporal,
    )

    first = _run_team_command(slug=organization.slug)
    portfolio_run = TeamRun.objects.get(id=first["team_run_id"])
    now = timezone.now()
    journey_run = TeamRun.objects.create(
        organization=organization,
        execution_mode=portfolio_run.execution_mode,
        correlation_id=portfolio_run.correlation_id,
        simulation=portfolio_run.simulation,
        scenario_id=portfolio_run.scenario_id,
        team=portfolio_run.team,
        runtime_binding=portfolio_run.runtime_binding,
        trigger_type=portfolio_run.trigger_type,
        mandate=portfolio_run.mandate,
        mandate_version=portfolio_run.mandate_version,
        portfolio_snapshot_id=portfolio_run.portfolio_snapshot_id,
        input_cursor="autopilot-campaign:coexisting-completed-journey:v1",
        limits=portfolio_run.limits,
        status=TeamRunStatus.COMPLETED,
        outcome=TeamRunOutcome.PROGRESSED,
        child_workflow_id=(
            "showra-growth-journey:00000000-0000-0000-0000-000000000001:"
            "epoch-1:campaign-00000000-0000-0000-0000-000000000002:v1"
        ),
        child_workflow_run_id="fake-temporal-journey-run-v1",
        deadline_at=now,
        started_at=now,
        completed_at=now,
    )
    second = _run_team_command(slug=organization.slug)
    with pytest.raises(PortfolioTeamRunExecutionError, match="TEAM_RUN_SCOPE_MISMATCH"):
        portfolio_team_run_summary(
            organization_slug=organization.slug,
            team_run_id=journey_run.id,
        )
    ProductMarketHypothesis.objects.filter(id=first["selected_hypothesis_id"]).update(
        status=ProductMarketHypothesisStatus.TESTING
    )
    after_experiment_start = _run_team_command(slug=organization.slug)
    ProductMarketHypothesis.objects.filter(id=first["selected_hypothesis_id"]).update(
        status=ProductMarketHypothesisStatus.VALIDATED
    )
    with pytest.raises(
        PortfolioTeamRunExecutionError,
        match="SLICE2_COMPLETION_SUMMARY_MISMATCH",
    ):
        portfolio_team_run_summary(
            organization_slug=organization.slug,
            team_run_id=first["team_run_id"],
        )
    after_graduation = _run_team_command(slug=organization.slug)

    assert fake_temporal.calls == 1
    assert first["product_count"] == 50
    assert first["readiness"] == {
        "READY": 6,
        "REVIEW_REQUIRED": 6,
        "NOT_READY": 38,
    }
    assert first["detail_load_count"] == 12
    assert first["artifact_count"] == 4
    assert first["hypothesis_count"] == 6
    assert first["selected_model_number"] == "PM-BATCH-G-01"
    assert first["opportunity_backlog_count"] == 1
    assert first["artifact_application_count"] == 24
    assert first["provider_call_count"] == 0
    assert first["external_side_effect_count"] == 0
    assert first["temporal_workflow_reused"] is False
    assert second["temporal_workflow_reused"] is True
    assert second["temporal_run_id"] == first["temporal_run_id"]
    assert second["team_run_id"] == first["team_run_id"]
    assert second["selected_hypothesis_id"] == first["selected_hypothesis_id"]
    assert after_experiment_start["temporal_workflow_reused"] is True
    assert after_experiment_start["selected_hypothesis_id"] == first["selected_hypothesis_id"]
    assert after_graduation["temporal_workflow_reused"] is True
    assert after_graduation["selected_hypothesis_id"] == first["selected_hypothesis_id"]

    team_run = TeamRun.objects.get(id=first["team_run_id"])
    assert team_run.status == TeamRunStatus.COMPLETED
    assert team_run.child_workflow_run_id == "fake-temporal-portfolio-run-v1"
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 4
    assert ProductMarketHypothesis.objects.filter(team=team_run.team).count() == 6
    assert (
        ProductMarketHypothesis.objects.get(
            team=team_run.team,
            status=ProductMarketHypothesisStatus.VALIDATED,
        ).product_snapshot.model_number
        == "PM-BATCH-G-01"
    )
    assert OpportunityBacklogItem.objects.filter(team=team_run.team).count() == 1
    assert ArtifactApplication.objects.filter(artifact__team_run=team_run).count() == 24


def test_paused_binding_fails_closed_before_temporal_start(monkeypatch) -> None:
    _configure_temporal_env(monkeypatch)
    organization = _project_frozen_catalog(slug="slice2-temporal-paused")
    scan = run_scan_command(slug=organization.slug)
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=scan["team_run_id"]).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )
    TeamRuntimeBinding.objects.filter(id=scan["runtime_binding_id"]).update(
        desired_state=RuntimeDesiredState.PAUSED
    )
    fake_temporal = _FakeTemporalExecution()
    monkeypatch.setattr(
        "growth_runtime.management.commands.run_sintera_slice2_team_run."
        "execute_portfolio_temporal_workflow",
        fake_temporal,
    )

    with pytest.raises(CommandError, match="RUNTIME_NOT_RUNNING"):
        _run_team_command(slug=organization.slug)

    assert fake_temporal.calls == 0
    assert not AgentArtifact.objects.filter(organization=organization).exists()
    assert not ProductMarketHypothesis.objects.filter(organization=organization).exists()
    team_run = TeamRun.objects.get(id=scan["team_run_id"])
    assert team_run.deadline_at == expired_at
    assert team_run.error_code == ""
    assert set(
        TeamWorkItem.objects.filter(team_run=team_run).values_list(
            "deadline_at",
            flat=True,
        )
    ) == {expired_at}


def test_expired_pristine_team_run_gets_one_bounded_recovery() -> None:
    organization = _project_frozen_catalog(slug="slice2-temporal-expired-pristine")
    scan = run_scan_command(slug=organization.slug)
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=scan["team_run_id"]).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )

    prepare_portfolio_team_run(organization_slug=organization.slug)

    team_run = TeamRun.objects.get(id=scan["team_run_id"])
    work_items = list(TeamWorkItem.objects.filter(team_run=team_run))
    assert team_run.error_code == PORTFOLIO_PRE_ARTIFACT_RECOVERY_MARKER
    assert team_run.recovery_count == 0
    assert team_run.deadline_at > timezone.now()
    assert len(work_items) == 4
    assert all(item.deadline_at == team_run.deadline_at for item in work_items)
    assert all(item.not_before <= team_run.deadline_at for item in work_items)

    TeamRun.objects.filter(id=team_run.id).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run=team_run).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )
    with pytest.raises(PortfolioTeamRunExecutionError, match="TEAM_RUN_RECOVERY_EXHAUSTED"):
        prepare_portfolio_team_run(organization_slug=organization.slug)


def test_prepare_portfolio_run_ignores_coexisting_journey_team_run() -> None:
    organization = _project_frozen_catalog(slug="slice2-temporal-coexisting-journey")
    scan = run_scan_command(slug=organization.slug)
    portfolio_run = TeamRun.objects.get(id=scan["team_run_id"])
    TeamRun.objects.create(
        organization=organization,
        execution_mode=portfolio_run.execution_mode,
        correlation_id=portfolio_run.correlation_id,
        simulation=portfolio_run.simulation,
        scenario_id=portfolio_run.scenario_id,
        team=portfolio_run.team,
        runtime_binding=portfolio_run.runtime_binding,
        trigger_type=portfolio_run.trigger_type,
        mandate=portfolio_run.mandate,
        mandate_version=portfolio_run.mandate_version,
        portfolio_snapshot_id=portfolio_run.portfolio_snapshot_id,
        input_cursor="autopilot-campaign:00000000-0000-0000-0000-000000000001:v1",
        limits=portfolio_run.limits,
        status=TeamRunStatus.RUNNING,
        child_workflow_id=(
            "showra-growth-journey:00000000-0000-0000-0000-000000000001:"
            "epoch-1:campaign-00000000-0000-0000-0000-000000000002:v1"
        ),
        deadline_at=timezone.now() + timedelta(minutes=3),
        started_at=timezone.now(),
    )

    prepared = prepare_portfolio_team_run(organization_slug=organization.slug)

    assert prepared.team_run_id == portfolio_run.id


def test_missing_temporal_configuration_does_not_consume_recovery(monkeypatch) -> None:
    organization = _project_frozen_catalog(slug="slice2-temporal-config-preflight")
    scan = run_scan_command(slug=organization.slug)
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=scan["team_run_id"]).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )
    for name in (
        "GROWTH_TEMPORAL_ADDRESS",
        "GROWTH_TEMPORAL_NAMESPACE",
        "GROWTH_TEMPORAL_TASK_QUEUE",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(CommandError, match="missing Growth Temporal environment variables"):
        _run_team_command(slug=organization.slug)

    team_run = TeamRun.objects.get(id=scan["team_run_id"])
    assert team_run.deadline_at == expired_at
    assert team_run.error_code == ""
    assert set(
        TeamWorkItem.objects.filter(team_run=team_run).values_list(
            "deadline_at",
            flat=True,
        )
    ) == {expired_at}


def test_queued_team_run_start_synchronizes_all_work_item_deadlines() -> None:
    organization = _project_frozen_catalog(slug="slice2-temporal-queued-start")
    scan = run_scan_command(slug=organization.slug)
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRuntimeBinding.objects.filter(id=scan["runtime_binding_id"]).update(
        observed_state=RuntimeObservedState.PROVISIONED
    )
    TeamRun.objects.filter(id=scan["team_run_id"]).update(
        status=TeamRunStatus.QUEUED,
        deadline_at=expired_at,
    )
    TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )

    prepare_portfolio_team_run(organization_slug=organization.slug)

    binding = TeamRuntimeBinding.objects.get(id=scan["runtime_binding_id"])
    team_run = TeamRun.objects.get(id=scan["team_run_id"])
    work_items = list(TeamWorkItem.objects.filter(team_run=team_run))
    assert binding.observed_state == RuntimeObservedState.STARTING
    assert team_run.status == TeamRunStatus.RUNNING
    assert team_run.deadline_at > timezone.now()
    assert len(work_items) == 4
    assert all(item.deadline_at == team_run.deadline_at for item in work_items)
    assert team_run.error_code == ""


def test_expired_attempted_team_run_cannot_be_renewed() -> None:
    organization = _project_frozen_catalog(slug="slice2-temporal-expired-attempted")
    scan = run_scan_command(slug=organization.slug)
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=scan["team_run_id"]).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )
    attempted = TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).first()
    assert attempted is not None
    attempted.attempt_count = 1
    attempted.save(update_fields=["attempt_count", "updated_at"])

    with pytest.raises(PortfolioTeamRunExecutionError, match="TEAM_RUN_RECOVERY_UNSAFE"):
        prepare_portfolio_team_run(organization_slug=organization.slug)

    team_run = TeamRun.objects.get(id=scan["team_run_id"])
    assert team_run.deadline_at == expired_at
    assert team_run.error_code == ""


@pytest.mark.parametrize("execution_evidence", ["child_run_id", "work_item_output"])
def test_expired_team_run_with_execution_evidence_cannot_be_renewed(
    execution_evidence: str,
) -> None:
    organization = _project_frozen_catalog(slug=f"slice2-temporal-expired-{execution_evidence}")
    scan = run_scan_command(slug=organization.slug)
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=scan["team_run_id"]).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )
    if execution_evidence == "child_run_id":
        TeamRun.objects.filter(id=scan["team_run_id"]).update(
            child_workflow_run_id="temporal-execution-already-observed"
        )
    else:
        item = TeamWorkItem.objects.filter(team_run_id=scan["team_run_id"]).first()
        assert item is not None
        item.output_artifact_ids = ["artifact-output-already-observed"]
        item.save(update_fields=["output_artifact_ids", "updated_at"])

    with pytest.raises(PortfolioTeamRunExecutionError, match="TEAM_RUN_RECOVERY_UNSAFE"):
        prepare_portfolio_team_run(organization_slug=organization.slug)


def test_portfolio_worker_rejects_credential_bearing_environment(monkeypatch) -> None:
    monkeypatch.setenv("LIVE_CHANNEL_API_KEY", "must-not-load")
    assert "LIVE_CHANNEL_API_KEY" in unsafe_worker_environment_names()
