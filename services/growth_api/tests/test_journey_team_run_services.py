from __future__ import annotations

from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_contracts import (
    JOURNEY_AGENT_ORDER,
    JourneyAgentRole,
    JourneyStage,
)
from growth_runtime.journey_django_port import (
    DjangoJourneyRuntimePortV1,
    build_journey_run_input,
)
from journeys import slice3_scenario
from journeys.models import DeliveryAttempt, PersonalizedPageVersion
from organizations.models import Organization
from team_runtime.journey_services import (
    JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER,
    JourneyTeamRunExecutionError,
    journey_team_run_summary,
    prepare_journey_team_run,
    record_journey_temporal_run_id,
)
from team_runtime.models import (
    AgentArtifact,
    ArtifactApplication,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_journey_django_port import _artifact_write, _stage_request
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db


def _prepared_subject(slug: str):
    graph, campaign_id, providers = _subject(slug)
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = graph["team_run"].runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    return graph, campaign_id, providers


def test_prepare_journey_team_run_creates_exact_four_role_bundle_idempotently() -> None:
    graph, campaign_id, _ = _prepared_subject("journey-team-run-prepare")

    first = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    replay = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )

    assert replay == first
    assert first.completed is False
    assert first.task_queue == COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    team_run = TeamRun.objects.get(id=first.team_run_id)
    assert team_run.status == TeamRunStatus.QUEUED
    assert team_run.usage["campaign_id"] == str(campaign_id)
    assert team_run.usage["provider_scenario_ref"] == "sintera-slice3-journey-v1"
    items = list(TeamWorkItem.objects.filter(team_run=team_run).order_by("priority"))
    assert [item.assigned_role for item in items] == [role.value for role in JOURNEY_AGENT_ORDER]
    assert len({item.idempotency_key for item in items}) == 4
    assert [item.parent_work_item_id for item in items] == [
        None,
        items[0].id,
        items[1].id,
        items[2].id,
    ]


def test_completed_campaign_cannot_create_or_resume_an_incomplete_team_run() -> None:
    graph, campaign_id, _ = _prepared_subject("journey-team-run-settled-fence")
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    campaign = AutopilotCampaign.objects.get(id=campaign_id)
    AutopilotCampaign.objects.filter(id=campaign.id).update(
        status=AutopilotCampaignStatus.COMPLETED,
        completed_at=timezone.now(),
    )
    MarketExperiment.objects.filter(id=campaign.experiment_id).update(
        status=MarketExperimentStatus.PROMOTED,
        completed_at=timezone.now(),
    )

    with pytest.raises(JourneyTeamRunExecutionError, match="CAMPAIGN_NOT_RUNNABLE"):
        prepare_journey_team_run(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
        )

    assert TeamRun.objects.get(id=prepared.team_run_id).status == TeamRunStatus.QUEUED
    assert TeamRun.objects.filter(usage__campaign_id=str(campaign_id)).count() == 1


def test_journey_team_run_fails_closed_across_org_and_runtime_queue() -> None:
    graph, campaign_id, _ = _prepared_subject("journey-team-run-fences")
    other = Organization.objects.create(name="Other", slug="journey-team-run-other")
    with pytest.raises(JourneyTeamRunExecutionError, match="JOURNEY_CAMPAIGN_NOT_FOUND"):
        prepare_journey_team_run(organization_id=other.id, campaign_id=campaign_id)

    binding = graph["team_run"].runtime_binding
    binding.task_queue = "unexpected-queue"
    binding.save(update_fields=["task_queue", "updated_at"])
    with pytest.raises(JourneyTeamRunExecutionError, match="RUNTIME_BINDING_FENCE_MISMATCH"):
        prepare_journey_team_run(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
        )


def test_record_journey_temporal_run_id_is_idempotent_and_conflict_safe() -> None:
    graph, campaign_id, _ = _prepared_subject("journey-team-run-temporal-id")
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )

    record_journey_temporal_run_id(
        team_run_id=prepared.team_run_id,
        temporal_run_id="temporal-run-alpha",
    )
    record_journey_temporal_run_id(
        team_run_id=prepared.team_run_id,
        temporal_run_id="temporal-run-alpha",
    )
    summary = journey_team_run_summary(team_run_id=prepared.team_run_id)
    assert summary.team_run_id == prepared.team_run_id
    with pytest.raises(JourneyTeamRunExecutionError, match="TEMPORAL_RUN_ID_CONFLICT"):
        record_journey_temporal_run_id(
            team_run_id=prepared.team_run_id,
            temporal_run_id="temporal-run-beta",
        )


def test_expired_artifact_prefix_gets_bounded_idempotent_recovery() -> None:
    graph, campaign_id, _ = _prepared_subject("journey-team-run-recovery")
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    run_input = build_journey_run_input(team_run_id=prepared.team_run_id)
    port = DjangoJourneyRuntimePortV1()
    assert async_to_sync(port.admit_run)(run_input).admitted is True
    artifact = async_to_sync(port.persist_artifact)(
        _artifact_write(
            run_input=run_input,
            role=JourneyAgentRole.ACCOUNT_RESEARCHER,
            source_refs=(),
        )
    )
    assert AgentArtifact.objects.filter(team_run_id=prepared.team_run_id).count() == 1
    assert artifact.artifact_ref.startswith("agent-artifact:")
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=prepared.team_run_id).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=prepared.team_run_id).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )

    replay = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )

    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    assert replay.team_run_id == prepared.team_run_id
    assert team_run.recovery_count == 1
    assert team_run.error_code == JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER
    assert team_run.deadline_at > timezone.now()
    assert set(
        TeamWorkItem.objects.filter(team_run=team_run).values_list("deadline_at", flat=True)
    ) == {team_run.deadline_at}

    for expected_recovery_count in range(2, 7):
        TeamRun.objects.filter(id=team_run.id).update(deadline_at=expired_at)
        prepare_journey_team_run(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
        )
        team_run.refresh_from_db()
        assert team_run.recovery_count == expected_recovery_count

    TeamRun.objects.filter(id=team_run.id).update(deadline_at=expired_at)
    with pytest.raises(
        JourneyTeamRunExecutionError,
        match="JOURNEY_TEAM_RUN_RECOVERY_EXHAUSTED",
    ):
        prepare_journey_team_run(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
        )


def test_expired_committed_stage_and_next_proposal_resume_only_after_full_validation() -> None:
    graph, campaign_id, _ = _prepared_subject("journey-team-run-committed-recovery")
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    run_input = build_journey_run_input(team_run_id=prepared.team_run_id)
    port = DjangoJourneyRuntimePortV1()
    assert async_to_sync(port.admit_run)(run_input).admitted is True

    research = async_to_sync(port.persist_artifact)(
        _artifact_write(
            run_input=run_input,
            role=JourneyAgentRole.ACCOUNT_RESEARCHER,
            source_refs=(),
        )
    )
    discovery_receipt = async_to_sync(port.apply_stage)(
        _stage_request(
            run_input=run_input,
            artifact_ref=research.artifact_ref,
            artifact_hash=research.content_hash,
            stage=JourneyStage.DISCOVER_AND_SCREEN,
            previous_receipt_ref=None,
        )
    )
    content = async_to_sync(port.persist_artifact)(
        _artifact_write(
            run_input=run_input,
            role=JourneyAgentRole.CONTENT_SPECIALIST,
            source_refs=(research.artifact_ref,),
        )
    )
    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=prepared.team_run_id).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=prepared.team_run_id).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )

    replay = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )

    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    assert replay.team_run_id == prepared.team_run_id
    assert team_run.recovery_count == 1
    assert team_run.error_code == JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 2
    assert ArtifactApplication.objects.filter(artifact__team_run=team_run).count() == 1
    assert discovery_receipt.journey_count == 8
    assert content.producer_role is JourneyAgentRole.CONTENT_SPECIALIST

    usage = dict(team_run.usage)
    ledger = dict(usage["journey_stage_receipts"])
    entries = list(ledger["entries"])
    tampered = dict(entries[0])
    tampered["request_hash"] = "0" * 64
    entries[0] = tampered
    ledger["entries"] = entries
    usage["journey_stage_receipts"] = ledger
    TeamRun.objects.filter(id=team_run.id).update(
        usage=usage,
        deadline_at=expired_at,
    )
    with pytest.raises(
        JourneyTeamRunExecutionError,
        match="JOURNEY_STAGE_IDEMPOTENCY_CONFLICT",
    ):
        prepare_journey_team_run(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
        )


def test_expired_pending_delivery_subprefix_is_validated_before_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph, campaign_id, providers = _prepared_subject("journey-team-run-pending-delivery-recovery")
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    run_input = build_journey_run_input(team_run_id=prepared.team_run_id)
    port = DjangoJourneyRuntimePortV1()
    assert async_to_sync(port.admit_run)(run_input).admitted is True
    research = async_to_sync(port.persist_artifact)(
        _artifact_write(
            run_input=run_input,
            role=JourneyAgentRole.ACCOUNT_RESEARCHER,
            source_refs=(),
        )
    )
    async_to_sync(port.apply_stage)(
        _stage_request(
            run_input=run_input,
            artifact_ref=research.artifact_ref,
            artifact_hash=research.content_hash,
            stage=JourneyStage.DISCOVER_AND_SCREEN,
            previous_receipt_ref=None,
        )
    )
    async_to_sync(port.persist_artifact)(
        _artifact_write(
            run_input=run_input,
            role=JourneyAgentRole.CONTENT_SPECIALIST,
            source_refs=(research.artifact_ref,),
        )
    )

    def _fail_after_preparation(**_kwargs):
        raise RuntimeError("injected before provider submission")

    monkeypatch.setattr(
        slice3_scenario,
        "submit_delivery_attempt",
        _fail_after_preparation,
    )
    with pytest.raises(RuntimeError, match="injected before provider submission"):
        slice3_scenario.prepare_and_deliver_sintera_slice3(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
            providers=providers,
        )
    assert PersonalizedPageVersion.objects.filter(journey__campaign_id=campaign_id).count() == 1
    assert DeliveryAttempt.objects.filter(journey__campaign_id=campaign_id).count() == 1

    expired_at = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=prepared.team_run_id).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=prepared.team_run_id).update(
        not_before=expired_at - timedelta(seconds=1),
        deadline_at=expired_at,
    )
    replay = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    assert replay.team_run_id == prepared.team_run_id
    assert team_run.recovery_count == 1
    assert team_run.error_code == JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER
