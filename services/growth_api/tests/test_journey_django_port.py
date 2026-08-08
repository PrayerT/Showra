from __future__ import annotations

import hashlib

import pytest
from asgiref.sync import async_to_sync

from experiments.models import AutopilotCampaign
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_contracts import (
    JourneyAgentProposalV1,
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyArtifactWriteV1,
    JourneyRunInputV1,
    JourneyStage,
    JourneyStageRequestV1,
    canonical_payload_hash,
)
from growth_runtime.journey_django_port import (
    JOURNEY_ADMISSION_USAGE_KEY,
    JOURNEY_STAGE_RECEIPTS_USAGE_KEY,
    DjangoJourneyRuntimePortV1,
    JourneyRuntimePersistenceConflict,
    build_journey_run_input,
    campaign_ref,
)
from team_runtime.journey_services import prepare_journey_team_run
from team_runtime.models import (
    AgentArtifact,
    ArtifactApplication,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db(transaction=True)

_ROLE_CONTRACTS = {
    JourneyAgentRole.ACCOUNT_RESEARCHER: (
        JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
        JourneyStage.DISCOVER_AND_SCREEN,
    ),
    JourneyAgentRole.CONTENT_SPECIALIST: (
        JourneyArtifactType.CONTENT_PLAN,
        JourneyStage.PREPARE_AND_DELIVER,
    ),
    JourneyAgentRole.EXPERIMENT_MANAGER: (
        JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN,
        JourneyStage.SCHEDULE_FOLLOWUP,
    ),
    JourneyAgentRole.ENGAGEMENT_AGENT: (
        JourneyArtifactType.ENGAGEMENT_PLAN,
        JourneyStage.APPLY_EVENTS_AND_FOLLOWUP,
    ),
}


def _prepare_runtime(
    slug: str,
) -> tuple[dict[str, object], AutopilotCampaign, TeamRun, JourneyRunInputV1]:
    graph, campaign_id, _providers = _subject(slug)
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = graph["team_run"].runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    campaign = AutopilotCampaign.objects.select_related(
        "hypothesis",
        "product_snapshot",
        "experiment",
    ).get(pk=campaign_id)
    team_run = TeamRun.objects.get(pk=prepared.team_run_id)
    run_input = build_journey_run_input(team_run_id=prepared.team_run_id)
    return graph, campaign, team_run, run_input


def _work_item_ref(run_input: JourneyRunInputV1, role: JourneyAgentRole) -> str:
    return {
        JourneyAgentRole.ACCOUNT_RESEARCHER: run_input.work_items.account_researcher,
        JourneyAgentRole.CONTENT_SPECIALIST: run_input.work_items.content_specialist,
        JourneyAgentRole.EXPERIMENT_MANAGER: run_input.work_items.experiment_manager,
        JourneyAgentRole.ENGAGEMENT_AGENT: run_input.work_items.engagement_agent,
    }[role]


def _artifact_write(
    *,
    run_input: JourneyRunInputV1,
    role: JourneyAgentRole,
    source_refs: tuple[str, ...],
) -> JourneyArtifactWriteV1:
    artifact_type, stage = _ROLE_CONTRACTS[role]
    ordinal = tuple(JourneyAgentRole).index(role) + 1
    proposal = JourneyAgentProposalV1(
        role=role,
        artifact_type=artifact_type,
        artifact_payload_ref=f"journey-payload:{role.value.lower()}:v1",
        artifact_payload_hash=str(ordinal) * 64,
        proposed_action=stage,
        reason_codes=(f"{role.value}_PROPOSED",),
    )
    content_hash = canonical_payload_hash(proposal)
    digest = hashlib.sha256(
        f"{run_input.team_run_id}:{role.value}:{content_hash}".encode()
    ).hexdigest()[:32]
    return JourneyArtifactWriteV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        team_run_id=run_input.team_run_id,
        scenario_id=run_input.scenario_id,
        work_item_ref=_work_item_ref(run_input, role),
        producer_role=role,
        artifact_type=artifact_type,
        structured_output=proposal,
        source_artifact_refs=source_refs,
        content_hash=content_hash,
        idempotency_key=f"journey-artifact:{digest}",
    )


def _stage_request(
    *,
    run_input: JourneyRunInputV1,
    artifact_ref: str,
    artifact_hash: str,
    stage: JourneyStage,
    previous_receipt_ref: str | None,
) -> JourneyStageRequestV1:
    digest = hashlib.sha256(
        f"{run_input.team_run_id}:{stage.value}:{artifact_hash}".encode()
    ).hexdigest()[:32]
    return JourneyStageRequestV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        scenario_id=run_input.scenario_id,
        campaign_ref=run_input.campaign_ref,
        stage=stage,
        artifact_ref=artifact_ref,
        artifact_content_hash=artifact_hash,
        previous_receipt_ref=previous_receipt_ref,
        idempotency_key=f"journey-stage:{digest}",
    )


def test_port_runs_four_real_db_stages_idempotently_across_fresh_workers() -> None:
    _graph, campaign, team_run, run_input = _prepare_runtime("journey-port-success")
    admission_port = DjangoJourneyRuntimePortV1()

    admission = async_to_sync(admission_port.admit_run)(run_input)
    replayed_admission = async_to_sync(admission_port.admit_run)(run_input)
    assert admission == replayed_admission
    assert admission.admitted is True
    assert admission.external_side_effect_count == 0

    artifact_refs: list[str] = []
    stage_requests: list[JourneyStageRequestV1] = []
    stage_receipts = []
    previous_receipt_ref = None
    for role in JourneyAgentRole:
        artifact_write = _artifact_write(
            run_input=run_input,
            role=role,
            source_refs=tuple(artifact_refs),
        )
        artifact_port = DjangoJourneyRuntimePortV1()
        artifact = async_to_sync(artifact_port.persist_artifact)(artifact_write)
        assert async_to_sync(artifact_port.persist_artifact)(artifact_write) == artifact
        artifact_refs.append(artifact.artifact_ref)

        _artifact_type, stage = _ROLE_CONTRACTS[role]
        request = _stage_request(
            run_input=run_input,
            artifact_ref=artifact.artifact_ref,
            artifact_hash=artifact.content_hash,
            stage=stage,
            previous_receipt_ref=previous_receipt_ref,
        )
        # A fresh port for every Stage models an activity moving to another
        # Worker process.  In particular, engagement must rehydrate the frozen
        # channel-validation state before preparing its follow-up.
        stage_port = DjangoJourneyRuntimePortV1()
        receipt = async_to_sync(stage_port.apply_stage)(request)
        assert async_to_sync(stage_port.apply_stage)(request) == receipt
        assert receipt.external_side_effect_count == 0
        stage_requests.append(request)
        stage_receipts.append(receipt)
        previous_receipt_ref = receipt.receipt_ref

    final = stage_receipts[-1]
    assert (
        final.journey_count,
        final.eligible_count,
        final.excluded_count,
        final.review_count,
        final.delivery_count,
        final.followup_count,
        final.handoff_count,
        final.suppression_count,
    ) == (8, 6, 1, 1, 6, 1, 2, 1)
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 4
    assert ArtifactApplication.objects.filter(artifact__team_run=team_run).count() == 4
    assert (
        TeamWorkItem.objects.filter(
            team_run=team_run,
            status=TeamWorkItemStatus.SUCCEEDED,
        ).count()
        == 4
    )
    team_run.refresh_from_db()
    assert team_run.status == TeamRunStatus.RUNNING
    assert JOURNEY_ADMISSION_USAGE_KEY in team_run.usage
    ledger = team_run.usage[JOURNEY_STAGE_RECEIPTS_USAGE_KEY]
    assert len(ledger["entries"]) == 4
    assert [entry["stage"] for entry in ledger["entries"]] == [
        stage.value for stage in JourneyStage
    ]
    assert all(
        entry["result_document"]["campaign_ref"] == campaign_ref(campaign)
        for entry in ledger["entries"]
    )

    # A later Worker can return every receipt from PostgreSQL alone.  No live
    # Provider state or customer-side action is needed for the replay path.
    replay_port = DjangoJourneyRuntimePortV1()
    assert [
        async_to_sync(replay_port.apply_stage)(request) for request in stage_requests
    ] == stage_receipts
    assert replay_port.providers.external_side_effect_count == 0

    team_run.refresh_from_db()
    usage = dict(team_run.usage)
    ledger = dict(usage[JOURNEY_STAGE_RECEIPTS_USAGE_KEY])
    entries = list(ledger["entries"])
    tampered_entry = dict(entries[-1])
    tampered_receipt = dict(tampered_entry["receipt"])
    tampered_receipt["handoff_count"] = 1
    tampered_entry["receipt"] = tampered_receipt
    entries[-1] = tampered_entry
    ledger["entries"] = entries
    usage[JOURNEY_STAGE_RECEIPTS_USAGE_KEY] = ledger
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])
    with pytest.raises(
        JourneyRuntimePersistenceConflict,
        match="JOURNEY_STAGE_LEDGER_INVALID",
    ):
        async_to_sync(replay_port.apply_stage)(stage_requests[-1])


def test_port_rejects_hash_drift_and_noncanonical_source_order() -> None:
    _graph, _campaign, team_run, run_input = _prepare_runtime("journey-port-fences")
    port = DjangoJourneyRuntimePortV1()

    drifted = run_input.model_copy(update={"provider_registry_hash": "0" * 64})
    denied = async_to_sync(port.admit_run)(drifted)
    assert denied.admitted is False
    assert denied.reason_codes == ("JOURNEY_RUN_INPUT_MISMATCH",)
    assert JOURNEY_ADMISSION_USAGE_KEY not in TeamRun.objects.get(pk=team_run.id).usage

    assert async_to_sync(port.admit_run)(run_input).admitted is True
    source_refs: list[str] = []
    previous_receipt_ref = None
    for role in (
        JourneyAgentRole.ACCOUNT_RESEARCHER,
        JourneyAgentRole.CONTENT_SPECIALIST,
    ):
        write = _artifact_write(
            run_input=run_input,
            role=role,
            source_refs=tuple(source_refs),
        )
        artifact = async_to_sync(port.persist_artifact)(write)
        source_refs.append(artifact.artifact_ref)
        _artifact_type, stage = _ROLE_CONTRACTS[role]
        receipt = async_to_sync(port.apply_stage)(
            _stage_request(
                run_input=run_input,
                artifact_ref=artifact.artifact_ref,
                artifact_hash=artifact.content_hash,
                stage=stage,
                previous_receipt_ref=previous_receipt_ref,
            )
        )
        previous_receipt_ref = receipt.receipt_ref

    reversed_sources = _artifact_write(
        run_input=run_input,
        role=JourneyAgentRole.EXPERIMENT_MANAGER,
        source_refs=tuple(reversed(source_refs)),
    )
    with pytest.raises(
        JourneyRuntimePersistenceConflict,
        match="JOURNEY_ARTIFACT_SOURCE_ORDER_MISMATCH",
    ):
        async_to_sync(port.persist_artifact)(reversed_sources)
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 2
