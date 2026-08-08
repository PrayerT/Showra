from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_contracts import (
    JourneyAgentRole,
    JourneyRunResultV1,
    JourneyStage,
)
from growth_runtime.journey_django_port import DjangoJourneyRuntimePortV1
from growth_runtime.management.commands.run_sintera_slice3_team_run import (
    TemporalJourneyExecution,
)
from journeys.models import (
    DeliveryAttempt,
    Handoff,
    HandoffType,
    ProspectJourney,
    SuppressionEntry,
)
from team_runtime.models import AgentArtifact, ArtifactApplication, TeamRun, TeamRunStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_journey_django_port import _artifact_write, _stage_request
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db(transaction=True)


class _FakeTemporalExecution:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, *, prepared, run_input, timeout_seconds, configured):
        self.calls += 1
        assert timeout_seconds == 180
        assert configured.namespace == prepared.temporal_namespace
        assert configured.task_queue == prepared.task_queue
        port = DjangoJourneyRuntimePortV1()
        assert (await port.admit_run(run_input)).admitted is True
        artifact_refs = []
        stage_receipts = []
        previous_receipt_ref = None
        for role, stage in zip(JourneyAgentRole, JourneyStage, strict=True):
            write = _artifact_write(
                run_input=run_input,
                role=role,
                source_refs=tuple(item.artifact_ref for item in artifact_refs),
            )
            artifact = await port.persist_artifact(write)
            receipt = await port.apply_stage(
                _stage_request(
                    run_input=run_input,
                    artifact_ref=artifact.artifact_ref,
                    artifact_hash=artifact.content_hash,
                    stage=stage,
                    previous_receipt_ref=previous_receipt_ref,
                )
            )
            artifact_refs.append(artifact)
            stage_receipts.append(receipt)
            previous_receipt_ref = receipt.receipt_ref
        final = stage_receipts[-1]
        return TemporalJourneyExecution(
            result=JourneyRunResultV1(
                organization_id=run_input.organization_id,
                team_id=run_input.team_id,
                runtime_binding_id=run_input.runtime_binding_id,
                team_run_id=run_input.team_run_id,
                scenario_id=run_input.scenario_id,
                campaign_ref=run_input.campaign_ref,
                artifact_refs=tuple(artifact_refs),
                agent_execution_order=tuple(JourneyAgentRole),
                stage_receipts=tuple(stage_receipts),
                journey_count=final.journey_count,
                delivery_count=final.delivery_count,
                followup_count=final.followup_count,
                handoff_count=final.handoff_count,
                suppression_count=final.suppression_count,
                accepted=True,
                reason_codes=("DRY_RUN_JOURNEY_ACCEPTED",),
            ),
            run_id="fake-temporal-journey-run-v1",
            reused=False,
        )


def _configure_runtime(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_TEMPORAL_ADDRESS", "127.0.0.1:7233")
    monkeypatch.setenv("GROWTH_TEMPORAL_NAMESPACE", "showra-growth-dry-run-v1")
    monkeypatch.setenv("GROWTH_TEMPORAL_TASK_QUEUE", COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1)


def test_command_runs_real_django_stages_and_reuses_completed_temporal_result(
    monkeypatch,
) -> None:
    _configure_runtime(monkeypatch)
    graph, campaign_id, _providers = _subject("slice3-temporal-command")
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = graph["team_run"].runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    fake_temporal = _FakeTemporalExecution()
    monkeypatch.setattr(
        "growth_runtime.management.commands.run_sintera_slice3_team_run."
        "execute_journey_temporal_workflow",
        fake_temporal,
    )

    outputs = []
    for _ in range(2):
        stdout = StringIO()
        call_command(
            "run_sintera_slice3_team_run",
            organization_id=str(graph["organization"].id),
            campaign_id=str(campaign_id),
            timeout=180,
            stdout=stdout,
        )
        outputs.append(json.loads(stdout.getvalue()))

    campaign = AutopilotCampaign.objects.get(id=campaign_id)
    AutopilotCampaign.objects.filter(id=campaign.id).update(
        status=AutopilotCampaignStatus.COMPLETED,
        completed_at=timezone.now(),
    )
    MarketExperiment.objects.filter(id=campaign.experiment_id).update(
        status=MarketExperimentStatus.PROMOTED,
        completed_at=timezone.now(),
    )
    settled_stdout = StringIO()
    call_command(
        "run_sintera_slice3_team_run",
        organization_id=str(graph["organization"].id),
        campaign_id=str(campaign_id),
        timeout=180,
        stdout=settled_stdout,
    )
    outputs.append(json.loads(settled_stdout.getvalue()))

    first, replay, settled_replay = outputs
    assert fake_temporal.calls == 1
    assert first["status"] == TeamRunStatus.COMPLETED
    assert first["journey_count"] == 8
    assert first["initial_delivery_count"] == 6
    assert first["followup_count"] == 1
    assert first["handoff_count"] == 2
    assert first["suppression_count"] == 1
    assert first["external_side_effect_count"] == 0
    assert first["artifact_count"] == 4
    assert first["artifact_application_count"] == 4
    assert first["temporal_workflow_reused"] is False
    assert replay["temporal_workflow_reused"] is True
    assert replay["temporal_run_id"] == first["temporal_run_id"]
    assert settled_replay["temporal_workflow_reused"] is True
    assert settled_replay["temporal_run_id"] == first["temporal_run_id"]

    team_run = TeamRun.objects.get(id=first["team_run_id"])
    assert team_run.child_workflow_run_id == "fake-temporal-journey-run-v1"
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 4
    assert ArtifactApplication.objects.filter(artifact__team_run=team_run).count() == 4
    assert ProspectJourney.objects.filter(campaign_id=campaign_id).count() == 8
    assert DeliveryAttempt.objects.filter(journey__campaign_id=campaign_id).count() == 7
    assert (
        Handoff.objects.filter(
            journey__campaign_id=campaign_id,
            handoff_type__in=[HandoffType.INQUIRY, HandoffType.SAMPLE_REQUEST],
        ).count()
        == 2
    )
    assert SuppressionEntry.objects.filter(organization=graph["organization"]).count() == 1
