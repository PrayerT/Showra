from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, transaction

from experiments.clock_services import (
    SimulationClockError,
    project_event_checkpoint,
    reconstruct_legacy_simulation_delivery_receipt_hash,
    record_evaluation_deadline_clock_checkpoint,
)
from experiments.graduation_services import GraduationServiceError, graduate_dry_run_experiment
from experiments.models import SimulationClockCheckpoint, SimulationClockCheckpointKind
from journeys.models import DeliveryAttempt, DeliveryAttemptStatus, EngagementEvent
from portfolio.contracts import canonical_sha256
from portfolio.models import SimulationScenario
from teams.models import ExecutionMode
from tests.test_graduation_services import _completed_subject

pytestmark = pytest.mark.django_db


def test_slice3_sources_persist_immutable_traceable_clock_receipts() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "clock-receipts-traceable"
    )

    receipts = list(
        SimulationClockCheckpoint.objects.filter(experiment=experiment).order_by(
            "checkpoint_at", "source_ref"
        )
    )

    assert receipts
    latest = max(receipts, key=lambda receipt: receipt.checkpoint_at)
    assert latest.checkpoint_at == evaluation_at
    assert {receipt.checkpoint_kind for receipt in receipts} >= {
        SimulationClockCheckpointKind.DELIVERY,
        SimulationClockCheckpointKind.ENGAGEMENT_EVENT,
        SimulationClockCheckpointKind.FOLLOWUP_TIMER,
    }
    for receipt in receipts:
        assert receipt.execution_mode == "DRY_RUN"
        assert receipt.simulation is True
        assert receipt.scenario_id == experiment.scenario_id
        assert receipt.scenario_version == experiment.scenario.version
        assert receipt.scenario_content_hash == experiment.scenario.content_hash
        assert receipt.provider_fixture_versions == experiment.scenario.provider_fixture_versions
        assert receipt.timeline_ref == "fixture://journeys/sintera-slice3-journey-v1"
        assert receipt.timeline_content_hash.startswith("sha256:")
        assert receipt.source_receipt_ref
        assert receipt.content_hash == canonical_sha256(receipt.canonical_document())

    receipt = receipts[0]
    receipt.source_state = "MUTATED"
    with pytest.raises(ValidationError, match="immutable"):
        receipt.save(update_fields=["source_state", "updated_at"])
    assert providers.external_side_effect_count == 0


def test_legacy_simulation_receipt_hash_is_exact_and_never_accepts_live() -> None:
    _graph, providers, experiment, _mandate, _evaluation_at = _completed_subject(
        "clock-legacy-delivery-hash"
    )
    attempt = DeliveryAttempt.objects.filter(
        journey__campaign__experiment=experiment,
        status=DeliveryAttemptStatus.DELIVERED,
    ).first()
    assert attempt is not None and attempt.provider_receipt_hash
    legacy = copy.copy(attempt)
    expected_hash = legacy.provider_receipt_hash
    legacy.provider_receipt_hash = ""

    assert reconstruct_legacy_simulation_delivery_receipt_hash(legacy) == expected_hash

    legacy.execution_mode = ExecutionMode.LIVE
    legacy.simulation = False
    with pytest.raises(
        SimulationClockError,
        match="SIMULATION_CLOCK_LEGACY_DELIVERY_UNVERIFIABLE",
    ):
        reconstruct_legacy_simulation_delivery_receipt_hash(legacy)
    assert providers.external_side_effect_count == 0


def test_arbitrary_received_at_cannot_advance_or_rewrite_business_clock() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "clock-received-at-tamper"
    )
    event = EngagementEvent.objects.filter(journey__campaign__experiment=experiment).first()
    assert event is not None
    forged_received_at = evaluation_at + timedelta(days=30)
    EngagementEvent.objects.filter(id=event.id).update(received_at=forged_received_at)

    with pytest.raises(GraduationServiceError, match="GRADUATION_CLOCK_RECEIPT_MISSING"):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:clock-received-at-tamper:v1",
            evaluation_at=forged_received_at,
        )

    assert providers.external_side_effect_count == 0


def test_mutable_delivery_completion_cannot_advance_without_new_receipt() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "clock-delivery-time-tamper"
    )
    attempt = DeliveryAttempt.objects.filter(
        journey__campaign__experiment=experiment,
        status=DeliveryAttemptStatus.DELIVERED,
    ).first()
    assert attempt is not None
    forged_completed_at = evaluation_at + timedelta(days=1)
    DeliveryAttempt.objects.filter(id=attempt.id).update(completed_at=forged_completed_at)

    with pytest.raises(GraduationServiceError, match="GRADUATION_CLOCK_RECEIPT_MISSING"):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:clock-delivery-time-tamper:v1",
            evaluation_at=forged_completed_at,
        )

    assert providers.external_side_effect_count == 0


def test_delivery_provider_receipt_hash_is_immutable() -> None:
    # 0010 起 provider_receipt_hash 提交后不可变（DB 触发器拒绝替换）：
    # receipt 锚点不可能被篡改，graduation 的 clock receipt 校验永远基于
    # 可信的持久化 hash。PostgreSQL 下验证不可变门禁本身；sqlite（CI，
    # 无触发器）下保留服务层对伪造 receipt 的 GRADUATION_CLOCK_RECEIPT_MISSING
    # 纵深防御覆盖。
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "clock-delivery-receipt-hash-tamper"
    )
    attempt = DeliveryAttempt.objects.filter(
        journey__campaign__experiment=experiment,
        status=DeliveryAttemptStatus.DELIVERED,
    ).first()
    assert attempt is not None
    forged_hash = canonical_sha256({"forged": str(attempt.id)})

    if connection.vendor == "postgresql":
        with (
            pytest.raises(OperationalError, match="provider receipt hash is immutable"),
            transaction.atomic(),
        ):
            DeliveryAttempt.objects.filter(id=attempt.id).update(provider_receipt_hash=forged_hash)
    else:
        DeliveryAttempt.objects.filter(id=attempt.id).update(provider_receipt_hash=forged_hash)

        with pytest.raises(GraduationServiceError, match="GRADUATION_CLOCK_RECEIPT_MISSING"):
            graduate_dry_run_experiment(
                organization_id=graph["organization"].id,
                experiment_id=experiment.id,
                operation_key="graduation:clock-receipt-hash-tamper:v1",
                evaluation_at=evaluation_at,
            )

    assert providers.external_side_effect_count == 0


def test_deadline_requires_explicit_persisted_clock_advance_receipt() -> None:
    graph, providers, experiment, _mandate, _evaluation_at = _completed_subject(
        "clock-deadline-receipt"
    )
    deadline = experiment.evaluation_due_at

    with pytest.raises(GraduationServiceError, match="GRADUATION_CLOCK_RECEIPT_MISSING"):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:clock-deadline-receipt:v1",
            evaluation_at=deadline,
        )

    receipt = record_evaluation_deadline_clock_checkpoint(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
    )
    replay = record_evaluation_deadline_clock_checkpoint(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
    )
    assert receipt.created is True
    assert replay.created is False
    assert replay.checkpoint_id == receipt.checkpoint_id
    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:clock-deadline-receipt:v1",
        evaluation_at=deadline,
    )
    assert result.created is True
    assert providers.external_side_effect_count == 0


def test_unpinned_scenario_timeline_fails_closed() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "clock-unpinned-timeline"
    )
    SimulationScenario.objects.filter(id=experiment.scenario_id).update(
        event_timeline_ref="fixture://unapproved/timeline"
    )

    with pytest.raises(GraduationServiceError, match="SIMULATION_CLOCK_TIMELINE_UNPINNED"):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:clock-unpinned-timeline:v1",
            evaluation_at=evaluation_at,
        )

    assert providers.external_side_effect_count == 0


def test_arbitrary_event_provider_binding_cannot_advance_business_clock() -> None:
    _graph, providers, experiment, _mandate, _evaluation_at = _completed_subject(
        "clock-event-provider-fence"
    )
    event = EngagementEvent.objects.filter(journey__campaign__experiment=experiment).first()
    assert event is not None
    event.provider_binding_version = "untrusted-simulation-provider@v999"

    with pytest.raises(SimulationClockError, match="SIMULATION_CLOCK_PROVIDER_MISMATCH"):
        project_event_checkpoint(event)

    assert providers.external_side_effect_count == 0
