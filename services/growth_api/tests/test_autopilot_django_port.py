from __future__ import annotations

import pytest
from asgiref.sync import async_to_sync
from django.db.models import QuerySet

from experiments.models import AutopilotCampaign, GraduationDecision
from growth_runtime.autopilot_contracts import (
    AutopilotExperimentDisposition,
    AutopilotExperimentPlanRequestV1,
    AutopilotPortfolioDisposition,
    AutopilotPortfolioPlanRequestV1,
    AutopilotProgramDisposition,
    AutopilotProgramPlanRequestV1,
)
from growth_runtime.autopilot_django_port import DjangoAutopilotRuntimePortV1
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from journeys.slice3_scenario import run_sintera_slice3_scenario
from team_runtime.journey_services import prepare_journey_team_run
from team_runtime.management.commands.check_growth_mode_isolation import (
    INSERT_TABLES,
    READ_TABLES,
    UPDATE_COLUMNS,
    expected_column_privileges,
)
from team_runtime.models import TeamRun, TeamRunOutcome, TeamRunStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_portfolio_django_port import _prepare_runtime
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db(transaction=True)


def test_django_autopilot_port_plans_the_pinned_portfolio_child() -> None:
    graph, child_input = _prepare_runtime("autopilot-django-plan")
    team_run = graph["team_run"]
    binding = team_run.runtime_binding
    team_run.child_workflow_id = f"growth-team-run:portfolio-scan:{binding.id}:v1"
    team_run.save(update_fields=["child_workflow_id", "updated_at"])
    binding.last_domain_revision = 1
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["last_domain_revision", "task_queue", "updated_at"])
    request = AutopilotPortfolioPlanRequestV1(
        organization_id=child_input.organization_id,
        team_id=child_input.team_id,
        runtime_binding_id=child_input.runtime_binding_id,
        activation_epoch=child_input.activation_epoch,
        binding_generation=child_input.binding_generation,
        domain_revision=binding.last_domain_revision,
        scenario_id=child_input.scenario_id,
        scenario_version=child_input.scenario_version,
        scenario_content_hash=child_input.scenario_content_hash,
        mandate_ref=child_input.mandate_ref,
        mandate_version=child_input.mandate_version,
        preferred_team_run_id=child_input.team_run_id,
    )

    plan = async_to_sync(DjangoAutopilotRuntimePortV1().plan_portfolio)(request)

    assert plan.disposition is AutopilotPortfolioDisposition.RUN_CHILD
    assert plan.team_run_id == child_input.team_run_id
    assert plan.child_workflow_id == (
        f"growth-team-run:portfolio-scan:{child_input.runtime_binding_id}:v1"
    )
    assert plan.run_input == child_input
    assert plan.external_side_effect_count == 0


def test_django_autopilot_port_reuses_completed_experiment_and_bootstraps_program(
    monkeypatch,
) -> None:
    graph, campaign_id, providers = _subject("autopilot-django-vertical-slice")
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = graph["team_run"].runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.last_domain_revision = 1
    binding.save(update_fields=["task_queue", "last_domain_revision", "updated_at"])
    mandate = graph["team_run"].mandate
    mandate.allow_auto_promote = True
    mandate.save(update_fields=["allow_auto_promote", "updated_at"])
    scenario_result = run_sintera_slice3_scenario(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    assert scenario_result.accepted is True
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    team_run.status = TeamRunStatus.COMPLETED
    team_run.outcome = TeamRunOutcome.PROGRESSED
    team_run.completed_at = graph["evaluation_due_at"]
    team_run.usage = {**team_run.usage, "external_side_effect_count": 0}
    team_run.save(update_fields=["status", "outcome", "completed_at", "usage", "updated_at"])
    hypothesis = AutopilotCampaign.objects.get(id=campaign_id).hypothesis
    root = {
        "organization_id": str(graph["organization"].id),
        "team_id": str(team.id),
        "runtime_binding_id": str(binding.id),
        "activation_epoch": binding.activation_epoch,
        "binding_generation": binding.generation,
        "domain_revision": binding.last_domain_revision,
        "scenario_id": str(graph["scenario"].id),
        "scenario_version": graph["scenario"].version,
        "scenario_content_hash": graph["scenario"].content_hash.removeprefix("sha256:"),
        "mandate_ref": f"growth-mandate:{mandate.id}:v{mandate.version}",
        "mandate_version": mandate.version,
        "selected_hypothesis_ref": f"product-market-hypothesis:{hypothesis.id}",
    }
    port = DjangoAutopilotRuntimePortV1()

    experiment_plan = async_to_sync(port.plan_experiment)(AutopilotExperimentPlanRequestV1(**root))

    assert experiment_plan.disposition is AutopilotExperimentDisposition.COMPLETED
    assert experiment_plan.team_run_id == str(team_run.id)
    assert experiment_plan.run_input is None
    program_request = AutopilotProgramPlanRequestV1(
        **root,
        experiment_ref=experiment_plan.experiment_ref,
        campaign_ref=experiment_plan.campaign_ref,
    )
    table = GraduationDecision._meta.db_table
    assert table in READ_TABLES
    assert table in INSERT_TABLES
    assert table not in UPDATE_COLUMNS
    for field in GraduationDecision._meta.fields:
        assert expected_column_privileges(
            table=table,
            column=field.column,
            expected_role="showra_growth_dry_run",
        ) == {
            "SELECT": True,
            "INSERT": True,
            "UPDATE": False,
            "REFERENCES": False,
        }

    original_select_for_update = QuerySet.select_for_update

    def reject_graduation_decision_lock(queryset, *args, **kwargs):
        if queryset.model is GraduationDecision:
            raise AssertionError("plan_program must not lock append-only GraduationDecision rows")
        return original_select_for_update(queryset, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", reject_graduation_decision_lock)
    program_plan = async_to_sync(port.plan_program)(program_request)
    replay = async_to_sync(port.plan_program)(program_request)

    assert program_plan.disposition is AutopilotProgramDisposition.RUN_SUPERVISOR
    assert program_plan == replay
    assert program_plan.growth_program_ref is not None
    assert program_plan.campaign_ref is not None
    assert program_plan.child_workflow_id == program_plan.run_input.supervisor_workflow_id
    assert program_plan.run_input.program_ref == program_plan.growth_program_ref
    assert program_plan.external_side_effect_count == 0
    assert providers.external_side_effect_count == 0
