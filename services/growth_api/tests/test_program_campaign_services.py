from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.db import close_old_connections, connection, connections

from experiments.graduation_services import graduate_dry_run_experiment
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
    SimulationClockCheckpoint,
)
from experiments.program_campaign_services import (
    ProgramCampaignCreationError,
    create_dry_run_growth_program_campaign,
)
from portfolio.contracts import canonical_sha256
from tests.test_graduation_services import _completed_subject

pytestmark = pytest.mark.django_db


def _promoted_program(slug: str) -> tuple[dict, object, GrowthProgram]:
    graph, providers, experiment, _mandate, _evaluation_at = _completed_subject(slug)
    evaluation_at = (
        SimulationClockCheckpoint.objects.filter(experiment=experiment)
        .order_by("-checkpoint_at", "-checkpoint_version")
        .values_list("checkpoint_at", flat=True)
        .first()
    )
    assert evaluation_at is not None
    graduation = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key=f"graduation:{slug}:v1",
        evaluation_at=evaluation_at,
    )
    assert graduation.growth_program_id is not None
    return graph, providers, GrowthProgram.objects.get(id=graduation.growth_program_id)


def _command(graph: dict, program: GrowthProgram, **overrides):
    values = {
        "organization_id": graph["organization"].id,
        "team_id": graph["team"].id,
        "runtime_binding_id": program.runtime_binding_id,
        "growth_program_id": program.id,
        "operation_key": "program-campaign:batch-1:v1",
        "execution_plan": {
            "provider_profile": "OFFLINE_REPLAY",
            "channel": "CORPORATE_EMAIL",
        },
        "target_count": 10,
        "campaign_budget_cap": Decimal("20.00"),
        "decision_at": program.started_at,
    }
    values.update(overrides)
    return values


def _completed_evaluation_receipt(
    *,
    campaign: AutopilotCampaign,
    program: GrowthProgram,
) -> tuple[dict, object]:
    completed_at = program.started_at + timedelta(hours=1)
    receipt = {
        "schema_version": "program-campaign-evaluation.v1",
        "organization_id": str(campaign.organization_id),
        "execution_mode": campaign.execution_mode,
        "simulation": campaign.simulation,
        "scenario_id": str(campaign.scenario_id),
        "correlation_id": str(campaign.correlation_id),
        "growth_program_ref": f"growth-program:{program.id}:v{program.version}",
        "campaign_ref": f"autopilot-campaign:{campaign.id}:v{campaign.version}",
        "team_run_ref": "team-run:11111111-1111-4111-8111-111111111111",
        "parent_fingerprint": campaign.statistics["parent_fingerprint"],
        "campaign_fingerprint": campaign.request_fingerprint,
        "admission_hash": "sha256:" + "1" * 64,
        "artifact_receipts": [],
        "application_refs": [],
        "stage_receipts": [],
        "delivery_receipts": [],
        "followup_closure_refs": [],
        "metrics": {},
        "policy_input": {},
        "policy_result": {},
        "program_status_before": GrowthProgramStatus.RAMPING,
        "program_status_after": GrowthProgramStatus.RAMPING,
        "completed_at": completed_at.isoformat(),
        "external_side_effect_count": 0,
        "evidence_refs": [],
    }
    receipt["content_hash"] = canonical_sha256(receipt)
    return receipt, completed_at


def test_create_first_program_campaign_pins_complete_lineage_and_is_idempotent() -> None:
    graph, providers, program = _promoted_program("program-campaign-create")
    command = _command(graph, program)

    first = create_dry_run_growth_program_campaign(**command)
    campaign = AutopilotCampaign.objects.get(id=first.campaign_id)

    assert first.created is True
    assert first.batch_ordinal == 1
    assert first.parent_fingerprint.startswith("sha256:")
    assert first.request_fingerprint.startswith("sha256:")
    assert campaign.experiment_id is None
    assert campaign.growth_program_id == program.id
    assert campaign.status == AutopilotCampaignStatus.RUNNING
    assert campaign.batch_ordinal == 1
    assert campaign.started_at == program.started_at
    assert campaign.request_fingerprint == first.request_fingerprint
    assert campaign.statistics["schema_version"] == ("growth-program-campaign-statistics.v1")
    assert campaign.statistics["parent_ref"] == (f"growth-program:{program.id}:v{program.version}")
    assert campaign.statistics["parent_fingerprint"] == first.parent_fingerprint
    assert campaign.statistics["program_memory_ref"].startswith("memory-record:")
    assert campaign.statistics["program_memory_content_hash"].startswith("sha256:")
    assert campaign.statistics["program_memory_version"] == 1
    assert campaign.statistics["program_memory_expires_at"]
    assert campaign.statistics["program_memory_authority"] == "CONTEXT_ONLY"
    assert campaign.statistics["provider_scenario_ref"] == "sintera-slice4-e2e-v1"
    assert campaign.statistics["account_batch_ref"] == ("account-batch-sintera-009-016-v1")
    assert campaign.statistics["account_batch_hash"] == (
        "sha256:2e468f7969d6ac157fb2d77ebdffb5cfba8f75e933c0c9bbfc00c83e9cbf24d5"
    )
    assert campaign.organization_id == program.organization_id
    assert campaign.execution_mode == program.execution_mode
    assert campaign.simulation is True
    assert campaign.scenario_id == program.scenario_id
    assert campaign.correlation_id == program.correlation_id
    assert campaign.team_id == program.team_id
    assert campaign.mandate_id == program.mandate_id
    assert campaign.mandate_version == program.mandate_version
    assert campaign.hypothesis_id == program.hypothesis_id
    assert campaign.product_snapshot_id == program.product_snapshot_id
    assert campaign.runtime_binding_id == program.runtime_binding_id
    assert campaign.activation_epoch == program.activation_epoch
    assert campaign.binding_generation == program.binding_generation
    assert AutopilotCampaign.objects.filter(team=program.team).count() == 2

    # Mutable operating facts do not rewrite the immutable parent identity.
    program.status = GrowthProgramStatus.PAUSED
    program.paused_from_status = GrowthProgramStatus.RAMPING
    program.last_validated_at += timedelta(minutes=1)
    program.statistics = {"mutable_observation": 1}
    program.save(
        update_fields=[
            "status",
            "paused_from_status",
            "last_validated_at",
            "statistics",
            "updated_at",
        ]
    )
    replay = create_dry_run_growth_program_campaign(**command)
    assert replay.created is False
    assert replay.campaign_id == first.campaign_id
    assert replay.parent_fingerprint == first.parent_fingerprint
    assert replay.request_fingerprint == first.request_fingerprint
    assert providers.external_side_effect_count == 0


def test_completed_program_campaign_replay_accepts_only_verified_settlement_receipt() -> None:
    graph, providers, program = _promoted_program("program-campaign-completed-replay")
    command = _command(graph, program)
    created = create_dry_run_growth_program_campaign(**command)
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    receipt, completed_at = _completed_evaluation_receipt(campaign=campaign, program=program)
    settled_statistics = {**campaign.statistics, "completion_evaluation": receipt}
    AutopilotCampaign.objects.filter(id=campaign.id).update(
        status=AutopilotCampaignStatus.COMPLETED,
        completed_at=completed_at,
        statistics=settled_statistics,
    )

    replay = create_dry_run_growth_program_campaign(**command)

    assert replay.created is False
    assert replay.campaign_id == campaign.id
    assert replay.parent_fingerprint == created.parent_fingerprint
    assert replay.request_fingerprint == created.request_fingerprint
    assert providers.external_side_effect_count == 0


def test_completed_program_campaign_replay_rejects_invalid_or_extended_receipt() -> None:
    graph, providers, program = _promoted_program("program-campaign-completed-conflict")
    command = _command(graph, program)
    created = create_dry_run_growth_program_campaign(**command)
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    receipt, completed_at = _completed_evaluation_receipt(campaign=campaign, program=program)
    settled_statistics = {**campaign.statistics, "completion_evaluation": receipt}
    AutopilotCampaign.objects.filter(id=campaign.id).update(
        status=AutopilotCampaignStatus.COMPLETED,
        completed_at=completed_at,
        statistics=settled_statistics,
    )

    bad_hash = {**receipt, "content_hash": "sha256:" + "0" * 64}
    AutopilotCampaign.objects.filter(id=campaign.id).update(
        statistics={**campaign.statistics, "completion_evaluation": bad_hash}
    )
    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_OPERATION_KEY_REUSED",
    ):
        create_dry_run_growth_program_campaign(**command)

    AutopilotCampaign.objects.filter(id=campaign.id).update(
        statistics={**settled_statistics, "unexpected_mutation": True}
    )
    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_OPERATION_KEY_REUSED",
    ):
        create_dry_run_growth_program_campaign(**command)

    assert providers.external_side_effect_count == 0


def test_completed_program_campaign_replay_requires_settlement_receipt() -> None:
    graph, providers, program = _promoted_program("program-campaign-completed-no-receipt")
    command = _command(graph, program)
    created = create_dry_run_growth_program_campaign(**command)
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    AutopilotCampaign.objects.filter(id=campaign.id).update(
        status=AutopilotCampaignStatus.COMPLETED,
        completed_at=program.started_at + timedelta(hours=1),
    )

    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_OPERATION_KEY_REUSED",
    ):
        create_dry_run_growth_program_campaign(**command)

    assert providers.external_side_effect_count == 0


def test_program_campaign_rejects_operation_reuse_and_second_batch_without_timer() -> None:
    graph, providers, program = _promoted_program("program-campaign-conflict")
    command = _command(graph, program)
    create_dry_run_growth_program_campaign(**command)

    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_OPERATION_KEY_REUSED",
    ):
        create_dry_run_growth_program_campaign(**{**command, "target_count": 9})

    campaign = AutopilotCampaign.objects.get(growth_program=program)
    drifted_statistics = dict(campaign.statistics)
    drifted_statistics["program_memory_content_hash"] = "sha256:" + "0" * 64
    AutopilotCampaign.objects.filter(id=campaign.id).update(statistics=drifted_statistics)
    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_OPERATION_KEY_REUSED",
    ):
        create_dry_run_growth_program_campaign(**command)

    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_CAPACITY_EXHAUSTED",
    ):
        create_dry_run_growth_program_campaign(
            **{**command, "operation_key": "program-campaign:batch-2-without-timer:v1"}
        )

    assert AutopilotCampaign.objects.filter(growth_program=program).count() == 1
    assert providers.external_side_effect_count == 0


@pytest.mark.parametrize(
    ("overrides", "reason_code"),
    [
        (
            {
                "execution_plan": {
                    "provider_profile": "OFFLINE_REPLAY",
                    "channel": "CORPORATE_EMAIL",
                    "account_ref": "forbidden-account-ref",
                }
            },
            "PROGRAM_CAMPAIGN_PLAN_OUTSIDE_PLAYBOOK",
        ),
        ({"target_count": 11}, "PROGRAM_CAMPAIGN_LIMIT_EXCEEDED"),
        (
            {"campaign_budget_cap": Decimal("500.00")},
            "PROGRAM_CAMPAIGN_PROGRAM_BUDGET_EXCEEDED",
        ),
    ],
)
def test_program_campaign_fails_closed_on_scope_expansion(
    overrides: dict, reason_code: str
) -> None:
    graph, providers, program = _promoted_program(f"program-campaign-{reason_code.lower()}")

    with pytest.raises(ProgramCampaignCreationError, match=reason_code):
        create_dry_run_growth_program_campaign(**_command(graph, program, **overrides))

    assert not AutopilotCampaign.objects.filter(growth_program=program).exists()
    assert providers.external_side_effect_count == 0


def test_program_campaign_requires_exact_graduation_checkpoint_and_fresh_hashes() -> None:
    graph, providers, program = _promoted_program("program-campaign-clock-hash")
    command = _command(graph, program)

    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_CLOCK_MISMATCH",
    ):
        create_dry_run_growth_program_campaign(
            **{**command, "decision_at": program.started_at + timedelta(seconds=1)}
        )

    tampered = dict(program.validated_playbook)
    tampered["geographic_region"] = "OUTSIDE-MANDATE"
    # Even a recomputed hash cannot turn a changed frozen playbook into the source lineage.
    tampered_without_hash = dict(tampered)
    tampered_without_hash.pop("content_hash")
    tampered["content_hash"] = canonical_sha256(tampered_without_hash)
    GrowthProgram.objects.filter(id=program.id).update(validated_playbook=tampered)

    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_PLAYBOOK_DRIFT",
    ):
        create_dry_run_growth_program_campaign(**command)

    assert not AutopilotCampaign.objects.filter(growth_program=program).exists()
    assert providers.external_side_effect_count == 0


def test_program_campaign_revalidates_mandate_budget_and_program_status() -> None:
    graph, providers, program = _promoted_program("program-campaign-dynamic-admission")
    mandate = program.mandate
    mandate.total_budget = Decimal("10.00")
    mandate.save(update_fields=["total_budget", "updated_at"])

    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_MANDATE_BUDGET_EXCEEDED",
    ):
        create_dry_run_growth_program_campaign(**_command(graph, program))

    mandate.total_budget = Decimal("500.00")
    mandate.save(update_fields=["total_budget", "updated_at"])
    program.status = GrowthProgramStatus.PAUSED
    program.paused_from_status = GrowthProgramStatus.RAMPING
    program.save(update_fields=["status", "paused_from_status", "updated_at"])
    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_PROGRAM_NOT_RUNNABLE",
    ):
        create_dry_run_growth_program_campaign(**_command(graph, program))

    assert not AutopilotCampaign.objects.filter(growth_program=program).exists()
    assert providers.external_side_effect_count == 0


def test_program_campaign_rejects_corrupt_frozen_clock_receipt(monkeypatch) -> None:
    graph, providers, program = _promoted_program("program-campaign-clock-receipt")
    checkpoint = SimulationClockCheckpoint.objects.filter(
        experiment=program.source_experiment,
        checkpoint_at=program.started_at,
    ).first()
    assert checkpoint is not None
    canonical_document = SimulationClockCheckpoint.canonical_document

    def corrupt_selected_receipt(instance):
        document = canonical_document(instance)
        if instance.id == checkpoint.id:
            document["source_state"] = "CORRUPTED-BY-TEST"
        return document

    monkeypatch.setattr(
        SimulationClockCheckpoint,
        "canonical_document",
        corrupt_selected_receipt,
    )

    with pytest.raises(
        ProgramCampaignCreationError,
        match="PROGRAM_CAMPAIGN_CLOCK_RECEIPT_INVALID",
    ):
        create_dry_run_growth_program_campaign(**_command(graph, program))

    assert not AutopilotCampaign.objects.filter(growth_program=program).exists()
    assert providers.external_side_effect_count == 0


def test_program_campaign_atomic_rollback_on_campaign_persistence_failure(
    monkeypatch,
) -> None:
    graph, providers, program = _promoted_program("program-campaign-rollback")

    def fail_campaign_save(_campaign, *args, **kwargs):
        raise RuntimeError("injected Program Campaign persistence failure")

    monkeypatch.setattr(AutopilotCampaign, "save", fail_campaign_save)
    with pytest.raises(RuntimeError, match="injected Program Campaign persistence failure"):
        create_dry_run_growth_program_campaign(**_command(graph, program))

    program.refresh_from_db()
    assert program.status == GrowthProgramStatus.RAMPING
    assert not AutopilotCampaign.objects.filter(growth_program=program).exists()
    assert providers.external_side_effect_count == 0


@pytest.mark.django_db(transaction=True)
def test_same_program_campaign_operation_serializes_to_one_receipt_on_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock concurrency contract")
    graph, providers, program = _promoted_program("program-campaign-postgres-concurrent")
    command = _command(graph, program)
    barrier = Barrier(2)

    def contend():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return create_dry_run_growth_program_campaign(**command)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [
            future.result(timeout=30) for future in [executor.submit(contend) for _ in range(2)]
        ]

    assert sorted(result.created for result in results) == [False, True]
    assert len({result.campaign_id for result in results}) == 1
    assert len({result.request_fingerprint for result in results}) == 1
    assert AutopilotCampaign.objects.filter(growth_program=program).count() == 1
    assert providers.external_side_effect_count == 0
