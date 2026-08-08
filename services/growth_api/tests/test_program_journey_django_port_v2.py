from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from asgiref.sync import async_to_sync
from django.db import close_old_connections, connection, connections
from django.utils import timezone

from experiments.models import AutopilotCampaign, GrowthProgramStatus
from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_contracts import (
    JourneyAgentProposalV1,
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyStage,
    canonical_payload_hash,
)
from growth_runtime.journey_contracts_v2 import (
    ProgramJourneyArtifactWriteV2,
    ProgramJourneyStageRequestV2,
)
from growth_runtime.journey_django_port import JourneyRuntimePersistenceConflict
from growth_runtime.journey_django_port_v2 import (
    PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2,
    PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2,
    DjangoProgramJourneyRuntimePortV2,
    build_program_journey_run_input,
)
from journeys.slice4_program_scenario import build_sintera_slice4_program_provider_bundle
from team_runtime.models import (
    AgentArtifact,
    ArtifactApplication,
    MemoryRecord,
    MemoryRecordStatus,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
)
from team_runtime.program_journey_services import (
    PROGRAM_JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER,
    prepare_program_journey_team_run,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_program_campaign_services import _command, _promoted_program

pytestmark = pytest.mark.django_db(transaction=True)


def _prepared_program_run(slug: str):
    graph, _source_providers, program = _promoted_program(slug)
    providers = build_sintera_slice4_program_provider_bundle()
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = program.runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    created = create_dry_run_growth_program_campaign(**_command(graph, program))
    prepared = prepare_program_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
    )
    run_input = build_program_journey_run_input(
        team_run_id=prepared.team_run_id,
        providers=providers,
    )
    return graph, providers, program, created, prepared, run_input


def _account_artifact(run_input) -> ProgramJourneyArtifactWriteV2:
    proposal = JourneyAgentProposalV1(
        role=JourneyAgentRole.ACCOUNT_RESEARCHER,
        artifact_type=JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
        artifact_payload_ref="program-journey-account-research:fixed-program-campaign:v2",
        artifact_payload_hash="5" * 64,
        proposed_action=JourneyStage.DISCOVER_AND_SCREEN,
        reason_codes=("PROGRAM_ACCOUNT_RESEARCH_PROPOSED",),
    )
    content_hash = canonical_payload_hash(proposal)
    digest = hashlib.sha256(
        (
            f"{run_input.team_run_id}:{run_input.parent_fingerprint}:"
            f"{run_input.campaign_fingerprint}:ACCOUNT_RESEARCHER:{content_hash}"
        ).encode()
    ).hexdigest()[:32]
    return ProgramJourneyArtifactWriteV2(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        team_run_id=run_input.team_run_id,
        scenario_id=run_input.scenario_id,
        campaign_ref=run_input.campaign_ref,
        parent_kind=run_input.parent_kind,
        parent_ref=run_input.parent_ref,
        parent_fingerprint=run_input.parent_fingerprint,
        campaign_fingerprint=run_input.campaign_fingerprint,
        work_item_ref=run_input.work_items.account_researcher,
        producer_role=JourneyAgentRole.ACCOUNT_RESEARCHER,
        artifact_type=JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
        structured_output=proposal,
        content_hash=content_hash,
        idempotency_key=f"program-journey-artifact:{digest}",
    )


def _discovery_request(run_input, artifact) -> ProgramJourneyStageRequestV2:
    digest = hashlib.sha256(
        (
            f"{run_input.team_run_id}:{run_input.parent_fingerprint}:"
            f"{run_input.campaign_fingerprint}:DISCOVER_AND_SCREEN:{artifact.content_hash}"
        ).encode()
    ).hexdigest()[:32]
    return ProgramJourneyStageRequestV2(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        scenario_id=run_input.scenario_id,
        campaign_ref=run_input.campaign_ref,
        parent_kind=run_input.parent_kind,
        parent_ref=run_input.parent_ref,
        parent_fingerprint=run_input.parent_fingerprint,
        campaign_fingerprint=run_input.campaign_fingerprint,
        stage=JourneyStage.DISCOVER_AND_SCREEN,
        artifact_ref=artifact.artifact_ref,
        artifact_content_hash=artifact.content_hash,
        idempotency_key=f"program-journey-stage:{digest}",
    )


def test_program_django_port_persists_v2_lineage_and_recovers_discovery_receipt() -> None:
    graph, providers, program, created, prepared, run_input = _prepared_program_run(
        "program-journey-port-v2"
    )
    port = DjangoProgramJourneyRuntimePortV2(providers)

    admission = async_to_sync(port.admit_run)(run_input)
    assert admission.admitted is True
    assert admission.parent_ref == f"growth-program:{program.id}:v{program.version}"
    assert admission.parent_fingerprint == created.parent_fingerprint
    assert admission.campaign_fingerprint == created.request_fingerprint
    assert admission.parent_ref == run_input.parent_ref
    assert run_input.program_memory_ref.startswith("memory-record:")
    assert run_input.program_memory_content_hash.startswith("sha256:")

    write = _account_artifact(run_input)
    artifact = async_to_sync(port.persist_artifact)(write)
    assert async_to_sync(port.persist_artifact)(write) == artifact
    request = _discovery_request(run_input, artifact)
    receipt = async_to_sync(port.apply_stage)(request)

    assert receipt.schema_version == "showra.growth.journey-stage-receipt.v2"
    assert receipt.parent_fingerprint == created.parent_fingerprint
    assert receipt.campaign_fingerprint == created.request_fingerprint
    assert (
        receipt.journey_count,
        receipt.eligible_count,
        receipt.excluded_count,
        receipt.review_count,
    ) == (8, 6, 1, 1)
    assert receipt.external_side_effect_count == 0
    assert providers.external_side_effect_count == 0

    # A fresh Worker process reconstructs the receipt from PostgreSQL only.
    recovered = async_to_sync(DjangoProgramJourneyRuntimePortV2().apply_stage)(request)
    assert recovered == receipt
    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    assert team_run.status == TeamRunStatus.RUNNING
    assert PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2 in team_run.usage
    assert len(team_run.usage[PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2]["entries"]) == 1
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 1
    assert ArtifactApplication.objects.filter(artifact__team_run=team_run).count() == 1
    assert AutopilotCampaign.objects.get(id=created.campaign_id).journeys.count() == 8


def test_program_django_port_reloads_and_rejects_parent_or_dynamic_fence_drift() -> None:
    _graph, providers, program, _created, _prepared, run_input = _prepared_program_run(
        "program-journey-port-fences-v2"
    )
    port = DjangoProgramJourneyRuntimePortV2(providers)

    drifted = run_input.model_copy(update={"parent_fingerprint": f"sha256:{'9' * 64}"})
    denied = async_to_sync(port.admit_run)(drifted)
    assert denied.admitted is False
    assert denied.reason_codes == ("PROGRAM_JOURNEY_RUN_INPUT_MISMATCH",)

    assert async_to_sync(port.admit_run)(run_input).admitted is True
    program.status = GrowthProgramStatus.PAUSED
    program.paused_from_status = GrowthProgramStatus.RAMPING
    program.save(update_fields=["status", "paused_from_status", "updated_at"])
    with pytest.raises(
        JourneyRuntimePersistenceConflict,
        match="GROWTH_PROGRAM_FENCE_MISMATCH",
    ):
        async_to_sync(port.persist_artifact)(_account_artifact(run_input))


def test_program_django_port_reloads_pinned_memory_and_fails_closed() -> None:
    _graph, providers, program, _created, _prepared, run_input = _prepared_program_run(
        "program-journey-memory-fence-v2"
    )
    port = DjangoProgramJourneyRuntimePortV2(providers)
    assert async_to_sync(port.admit_run)(run_input).admitted is True

    memory = MemoryRecord.objects.get(scope_type="GROWTH_PROGRAM", scope_id=program.id)
    MemoryRecord.objects.filter(id=memory.id).update(status=MemoryRecordStatus.INVALIDATED)
    with pytest.raises(
        JourneyRuntimePersistenceConflict,
        match="PROGRAM_JOURNEY_MEMORY_FENCE_MISMATCH",
    ):
        async_to_sync(port.persist_artifact)(_account_artifact(run_input))


def test_program_team_run_preparation_is_idempotent_and_keeps_v1_separate() -> None:
    graph, _providers, program, created, prepared, run_input = _prepared_program_run(
        "program-journey-team-run-v2"
    )
    replay = prepare_program_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
    )
    assert replay.team_run_id == prepared.team_run_id
    assert replay.growth_program_id == program.id
    assert replay.workflow_id.endswith(":v2")
    assert run_input.schema_version == "showra.growth.journey-run-input.v2"
    assert run_input.provider_scenario_ref == "sintera-slice4-e2e-v1"
    assert TeamRun.objects.filter(id=prepared.team_run_id).count() == 1


def test_program_team_run_renews_only_a_validated_committed_prefix() -> None:
    graph, providers, _program, created, prepared, run_input = _prepared_program_run(
        "program-journey-recovery-v2"
    )
    port = DjangoProgramJourneyRuntimePortV2(providers)
    assert async_to_sync(port.admit_run)(run_input).admitted is True
    artifact = async_to_sync(port.persist_artifact)(_account_artifact(run_input))
    async_to_sync(port.apply_stage)(_discovery_request(run_input, artifact))

    expired_at = timezone.now() - timedelta(minutes=1)
    not_before = expired_at - timedelta(minutes=1)
    TeamRun.objects.filter(id=prepared.team_run_id).update(deadline_at=expired_at)
    TeamWorkItem.objects.filter(team_run_id=prepared.team_run_id).update(
        not_before=not_before,
        deadline_at=expired_at,
    )

    recovered = prepare_program_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
    )
    assert recovered.team_run_id == prepared.team_run_id
    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    assert team_run.recovery_count == 1
    assert team_run.error_code == PROGRAM_JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER
    assert team_run.deadline_at > timezone.now()
    assert all(
        item.deadline_at == team_run.deadline_at
        for item in TeamWorkItem.objects.filter(team_run=team_run)
    )


def test_program_admission_serializes_on_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock concurrency contract")
    _graph, providers, _program, _created, prepared, run_input = _prepared_program_run(
        "program-journey-admission-postgres-v2"
    )
    barrier = Barrier(2)

    def contend():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return async_to_sync(DjangoProgramJourneyRuntimePortV2(providers).admit_run)(run_input)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [
            future.result(timeout=30) for future in [executor.submit(contend) for _ in range(2)]
        ]
    assert all(result.admitted for result in results)
    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    assert PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2 in team_run.usage
