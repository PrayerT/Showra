from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from audit.models import AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgramStatus,
)
from experiments.program_activation_policy import ProgramActivationDecision
from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from experiments.program_evaluation_services import (
    PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION,
    ProgramCampaignEvaluationError,
)
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.management.commands import run_sintera_slice4_program_team_run as command
from growth_runtime.management.commands.run_sintera_slice4_program_team_run import (
    TemporalProgramJourneyExecution,
)
from journeys.slice4_program_scenario import build_sintera_slice4_program_provider_bundle
from team_runtime.models import MemoryRecord, MemoryRecordStatus, TeamRun, TeamRunStatus
from team_runtime.program_journey_services import (
    ProgramJourneyTeamRunError,
    prepare_program_journey_team_run,
)
from team_runtime.program_memory_services import ProgramMemoryError
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_program_campaign_services import _command, _promoted_program
from tests.test_program_journey_django_temporal_integration import (
    _run_program_workflow,
)

pytestmark = pytest.mark.django_db(transaction=True)


class _RealTemporalWrapper:
    """Mock only the remote-client wrapper; execute and Replay the real v2 Workflow."""

    def __init__(self) -> None:
        self.calls = 0
        self.external_side_effect_count = 0

    async def __call__(self, *, prepared, run_input, timeout_seconds, configured):
        self.calls += 1
        assert timeout_seconds == 180
        assert configured.namespace == prepared.temporal_namespace
        assert configured.task_queue == prepared.task_queue
        providers = build_sintera_slice4_program_provider_bundle()
        result = await _run_program_workflow(run_input, providers)
        self.external_side_effect_count += providers.external_side_effect_count
        return TemporalProgramJourneyExecution(
            result=result,
            run_id="real-temporal-program-command-run-v2",
            reused=False,
        )


def _configure_runtime(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_TEMPORAL_ADDRESS", "127.0.0.1:7233")
    monkeypatch.setenv("GROWTH_TEMPORAL_NAMESPACE", "showra-growth-dry-run-v1")
    monkeypatch.setenv(
        "GROWTH_TEMPORAL_TASK_QUEUE",
        COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
    )


def _program_campaign(slug: str):
    graph, source_providers, program = _promoted_program(slug)
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = program.runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    campaign = create_dry_run_growth_program_campaign(**_command(graph, program))
    return graph, source_providers, program, campaign


def _call_program_command(*, graph, campaign) -> dict[str, object]:
    stdout = StringIO()
    call_command(
        "run_sintera_slice4_program_team_run",
        organization_id=str(graph["organization"].id),
        campaign_id=str(campaign.campaign_id),
        timeout=180,
        stdout=stdout,
    )
    return json.loads(stdout.getvalue())


def test_command_heals_both_post_commit_crash_windows_without_restarting_temporal(
    monkeypatch,
) -> None:
    _configure_runtime(monkeypatch)
    graph, source_providers, program, campaign_result = _program_campaign(
        "slice4-program-command-crash-replay"
    )
    temporal = _RealTemporalWrapper()
    monkeypatch.setattr(command, "execute_program_journey_temporal_workflow", temporal)
    actual_evaluation = command.complete_and_evaluate_program_campaign
    actual_memory = command.record_completed_program_campaign_memory

    def crash_after_team_run_commit(**_kwargs):
        raise ProgramCampaignEvaluationError(
            "SIMULATED_AFTER_TEAM_RUN_COMMIT",
            "injected post-commit crash",
        )

    monkeypatch.setattr(
        command,
        "complete_and_evaluate_program_campaign",
        crash_after_team_run_commit,
    )
    with pytest.raises(CommandError, match="SIMULATED_AFTER_TEAM_RUN_COMMIT"):
        _call_program_command(graph=graph, campaign=campaign_result)

    campaign = AutopilotCampaign.objects.get(id=campaign_result.campaign_id)
    team_run = TeamRun.objects.get(
        input_cursor=f"autopilot-campaign:{campaign.id}:v{campaign.version}"
    )
    assert temporal.calls == 1
    assert team_run.status == TeamRunStatus.COMPLETED
    assert team_run.child_workflow_run_id == "real-temporal-program-command-run-v2"
    assert campaign.status == AutopilotCampaignStatus.RUNNING
    assert MemoryRecord.objects.filter(scope_id=program.id).count() == 1

    def crash_after_campaign_commit(**_kwargs):
        raise ProgramMemoryError(
            "SIMULATED_AFTER_CAMPAIGN_COMMIT",
            "injected post-commit crash",
        )

    monkeypatch.setattr(
        command,
        "complete_and_evaluate_program_campaign",
        actual_evaluation,
    )
    monkeypatch.setattr(
        command,
        "record_completed_program_campaign_memory",
        crash_after_campaign_commit,
    )
    with pytest.raises(CommandError, match="SIMULATED_AFTER_CAMPAIGN_COMMIT"):
        _call_program_command(graph=graph, campaign=campaign_result)

    campaign.refresh_from_db()
    program.refresh_from_db()
    assert temporal.calls == 1
    assert campaign.status == AutopilotCampaignStatus.COMPLETED
    assert program.status == GrowthProgramStatus.RAMPING
    assert MemoryRecord.objects.filter(scope_id=program.id).count() == 1
    assert len(program.statistics["activation_history"]["entries"]) == 1

    class _RuntimeMustNotBeLoaded:
        @classmethod
        def from_environment(cls):
            raise AssertionError("settlement replay must not load Temporal configuration")

    monkeypatch.setattr(
        command,
        "record_completed_program_campaign_memory",
        actual_memory,
    )
    monkeypatch.setattr(command, "RuntimeConnectionSettings", _RuntimeMustNotBeLoaded)
    settled = _call_program_command(graph=graph, campaign=campaign_result)
    replay = _call_program_command(graph=graph, campaign=campaign_result)

    assert temporal.calls == 1
    assert temporal.external_side_effect_count == 0
    assert source_providers.external_side_effect_count == 0
    assert settled["team_run_status"] == TeamRunStatus.COMPLETED
    assert settled["campaign_status"] == AutopilotCampaignStatus.COMPLETED
    assert settled["program_status"] == GrowthProgramStatus.RAMPING
    assert settled["activation_decision"] == ProgramActivationDecision.KEEP_RAMPING
    assert settled["activation_reason_codes"] == [
        "MINIMUM_COMPLETED_CAMPAIGNS_NOT_MET",
        "MINIMUM_DELIVERED_ACCOUNTS_NOT_MET",
    ]
    assert settled["external_side_effect_count"] == 0
    assert settled["temporal_workflow_reused"] is True
    assert settled["temporal_run_id"] == "real-temporal-program-command-run-v2"
    assert settled["evaluation_created"] is False
    assert settled["program_memory"]["version"] == 2
    assert settled["program_memory"]["created"] is True
    assert settled["program_memory"]["authority"] == "CONTEXT_ONLY"
    assert settled["program_memory"]["real_market_evidence"] is False
    assert settled["program_memory"]["lineage"]["latest_campaign_ref"] == (
        f"autopilot-campaign:{campaign.id}:v{campaign.version}"
    )
    assert settled["program_memory"]["lineage"]["latest_team_run_ref"] == (
        f"team-run:{team_run.id}"
    )

    assert replay["evaluation_created"] is False
    assert replay["program_memory"]["created"] is False
    assert replay["program_memory"]["memory_ref"] == settled["program_memory"]["memory_ref"]
    assert replay["program_memory"]["content_hash"] == (settled["program_memory"]["content_hash"])
    assert MemoryRecord.objects.filter(scope_id=program.id).count() == 2
    assert MemoryRecord.objects.get(scope_id=program.id, version=2).status == (
        MemoryRecordStatus.ACTIVE
    )
    assert (
        AuditEvent.objects.filter(
            action=PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION,
            entity_id=campaign.id,
        ).count()
        == 1
    )
    assert (
        AuditEvent.objects.filter(
            action="growth_program.memory.learned",
            entity_id=MemoryRecord.objects.get(scope_id=program.id, version=2).id,
        ).count()
        == 1
    )


def test_settled_campaign_without_matching_completed_team_run_cannot_start_temporal() -> None:
    graph, source_providers, program, campaign_result = _program_campaign(
        "slice4-program-command-settled-without-run"
    )
    campaign = AutopilotCampaign.objects.get(id=campaign_result.campaign_id)
    AutopilotCampaign.objects.filter(id=campaign.id).update(
        status=AutopilotCampaignStatus.COMPLETED,
        completed_at=program.started_at,
    )

    with pytest.raises(ProgramJourneyTeamRunError, match="PROGRAM_CAMPAIGN_FENCE_MISMATCH"):
        prepare_program_journey_team_run(
            organization_id=graph["organization"].id,
            campaign_id=campaign.id,
        )

    assert not TeamRun.objects.filter(
        input_cursor=f"autopilot-campaign:{campaign.id}:v{campaign.version}"
    ).exists()
    assert source_providers.external_side_effect_count == 0
