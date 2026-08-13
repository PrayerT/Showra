"""Automatic canonical qualification admission stays exact-six and side-effect free."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.conf import settings
from django.test import override_settings
from django.utils import timezone

from audit.models import AuditEvent
from growth_runtime.tasks import reconcile_official_canonical_sink_readiness_task
from journeys.account_decisions import AccountDecisionStatus
from journeys.canonical_qualification_bridge import (
    CanonicalQualificationBridgeError,
    apply_canonical_qualification_to_standard_journey,
    preview_canonical_qualification_standard_decision,
)
from journeys.canonical_qualification_coordinator import (
    CanonicalQualificationCoordinationStatus,
    coordinate_canonical_qualification_journey,
    reconcile_canonical_qualification_journeys,
)
from journeys.models import Handoff, JourneyStatus, ProspectJourney
from journeys.services import JourneyCreationResult
from journeys.tasks import (
    apply_canonical_qualification_task,
    reconcile_canonical_qualifications_task,
)
from market_research.services import (
    _schedule_canonical_qualification_journey_after_commit,
    complete_search_run,
)
from tests.test_qualification_gate_admission import (
    _derive,
    _live_campaign,
    _qualification_graph,
    _qualify,
)

pytestmark = pytest.mark.django_db


def _committed_canary(slug: str, tmp_path):
    organization, _binding, study, run, entity, now = _qualification_graph(slug, tmp_path)
    team = study.runtime_binding.team
    team.active_runtime_binding = study.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    decision = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    campaign = _live_campaign(organization=organization, study=study)
    return organization, run, entity, decision, campaign


def test_review_preview_is_not_materialized_or_replayed(tmp_path, monkeypatch) -> None:
    organization, _run, _entity, decision, campaign = _committed_canary(
        "canonical-trigger-review",
        tmp_path,
    )

    def forbidden_apply(**_kwargs):
        raise AssertionError("REVIEW preview must never call the Journey writer")

    monkeypatch.setattr(
        "journeys.canonical_qualification_bridge.apply_canonical_qualification_to_standard_journey",
        forbidden_apply,
    )
    first = coordinate_canonical_qualification_journey(
        organization_id=organization.id,
        decision_id=decision.id,
    )
    second = coordinate_canonical_qualification_journey(
        organization_id=organization.id,
        decision_id=decision.id,
    )

    assert first.status == CanonicalQualificationCoordinationStatus.NOT_READY
    assert first.reason_code == "STANDARD_SIX_GATE_REVIEW"
    assert first.campaign_id == campaign.campaign_id
    assert second == first
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert Handoff.objects.filter(organization=organization).count() == 0
    assert first.provider_call_count == 0
    assert first.provider_send_count == 0
    assert first.customer_side_effect_count == 0


def test_missing_and_ambiguous_campaigns_fail_closed(tmp_path, monkeypatch) -> None:
    organization, _binding, _study, run, entity, now = _qualification_graph(
        "canonical-trigger-campaign-fence",
        tmp_path,
    )
    decision = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    missing = coordinate_canonical_qualification_journey(
        organization_id=organization.id,
        decision_id=decision.id,
    )
    assert missing.status == CanonicalQualificationCoordinationStatus.NOT_READY
    assert missing.reason_code == "CANONICAL_QUALIFICATION_CAMPAIGN_NOT_READY"

    marker = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(
        "journeys.canonical_qualification_coordinator._exact_runnable_campaigns",
        lambda **_kwargs: [marker, marker],
    )
    ambiguous = coordinate_canonical_qualification_journey(
        organization_id=organization.id,
        decision_id=decision.id,
    )
    assert ambiguous.status == CanonicalQualificationCoordinationStatus.BLOCKED
    assert ambiguous.reason_code == "CANONICAL_QUALIFICATION_CAMPAIGN_AMBIGUOUS"
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert Handoff.objects.filter(organization=organization).count() == 0


def test_exact_six_eligible_preview_calls_idempotent_bridge(tmp_path, monkeypatch) -> None:
    organization, _run, _entity, decision, campaign = _committed_canary(
        "canonical-trigger-eligible",
        tmp_path,
    )
    journey_id = uuid4()
    created_values = iter((True, False))
    apply_calls: list[dict[str, object]] = []

    monkeypatch.setattr(
        "journeys.canonical_qualification_bridge.preview_canonical_qualification_standard_decision",
        lambda **_kwargs: SimpleNamespace(
            status=AccountDecisionStatus.ELIGIBLE,
            supplement_id=uuid4(),
            supplement_hash=f"sha256:{'f' * 64}",
            projection=SimpleNamespace(
                qualification_decision_ref=f"shadow-qualification-decision:{decision.id}",
                qualification_decision_hash=decision.decision_hash,
            ),
        ),
    )

    def apply(**kwargs):
        apply_calls.append(kwargs)
        return JourneyCreationResult(
            journey_id=journey_id,
            status=JourneyStatus.ELIGIBLE,
            created=next(created_values),
            evidence_count=8,
            gate_count=6,
            score_component_count=5,
            handoff_id=None,
        )

    monkeypatch.setattr(
        "journeys.canonical_qualification_bridge.apply_canonical_qualification_to_standard_journey",
        apply,
    )
    first = coordinate_canonical_qualification_journey(
        organization_id=organization.id,
        decision_id=decision.id,
        request_id="canonical-trigger:first",
    )
    replay = coordinate_canonical_qualification_journey(
        organization_id=organization.id,
        decision_id=decision.id,
        request_id="canonical-trigger:replay",
    )

    assert first.status == CanonicalQualificationCoordinationStatus.APPLIED
    assert first.journey_created is True
    assert replay.status == CanonicalQualificationCoordinationStatus.ALREADY_APPLIED
    assert replay.journey_created is False
    assert first.campaign_id == campaign.campaign_id
    assert first.journey_id == replay.journey_id == journey_id
    assert len(apply_calls) == 2
    assert {item["campaign_id"] for item in apply_calls} == {campaign.campaign_id}


def test_expected_decision_fence_rejects_newer_committed_decision(tmp_path) -> None:
    organization, run, entity, first, campaign = _committed_canary(
        "canonical-trigger-decision-fence",
        tmp_path,
    )
    second = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=first.evaluated_at,
        rule_version="shadow-qualification-v2",
    )
    assert second.decision_version == first.decision_version + 1

    with pytest.raises(CanonicalQualificationBridgeError) as preview_error:
        preview_canonical_qualification_standard_decision(
            organization_id=organization.id,
            campaign_id=campaign.campaign_id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            expected_decision_id=first.id,
            expected_decision_hash=first.decision_hash,
        )
    assert preview_error.value.reason_code == "CANONICAL_EXPECTED_DECISION_MISMATCH"

    with pytest.raises(CanonicalQualificationBridgeError) as apply_error:
        apply_canonical_qualification_to_standard_journey(
            organization_id=organization.id,
            campaign_id=campaign.campaign_id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            expected_decision_id=first.id,
            expected_decision_hash=first.decision_hash,
        )
    assert apply_error.value.reason_code == "CANONICAL_EXPECTED_DECISION_MISMATCH"
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert Handoff.objects.filter(organization=organization).count() == 0


def test_reconciliation_is_bounded_and_keeps_review_at_zero_journeys(tmp_path) -> None:
    organization, _run, _entity, _decision, _campaign = _committed_canary(
        "canonical-trigger-reconcile",
        tmp_path,
    )
    result = reconcile_canonical_qualification_journeys(limit=1)

    assert result.examined_decision_count == 1
    assert result.not_ready_count == 1
    assert result.applied_count == 0
    assert result.already_applied_count == 0
    assert result.blocked_count == 0
    assert result.journey_created_count == 0
    assert result.provider_call_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert Handoff.objects.filter(organization=organization).count() == 0


def test_reconciliation_backoff_prevents_limit_plus_one_starvation(tmp_path) -> None:
    first_org, *_first = _committed_canary(
        "canonical-trigger-poison-first",
        tmp_path / "first",
    )
    second_org, *_second = _committed_canary(
        "canonical-trigger-poison-second",
        tmp_path / "second",
    )

    first_batch = reconcile_canonical_qualification_journeys(limit=1)
    second_batch = reconcile_canonical_qualification_journeys(limit=1)

    assert first_batch.examined_decision_count == 1
    assert second_batch.examined_decision_count == 1
    attempted_organizations = set(
        AuditEvent.objects.filter(
            action="prospect_journey.canonical_qualification.not_ready",
            entity_type="ShadowQualificationDecision",
        ).values_list("organization_id", flat=True)
    )
    assert attempted_organizations == {first_org.id, second_org.id}
    assert ProspectJourney.objects.count() == 0
    assert Handoff.objects.count() == 0


def test_reconciliation_prioritizes_never_attempted_tail_after_poison_backoff(
    tmp_path,
) -> None:
    first_org, _run, _entity, first_decision, _campaign = _committed_canary(
        "canonical-trigger-expired-poison",
        tmp_path / "first",
    )
    second_org, *_second = _committed_canary(
        "canonical-trigger-never-attempted-tail",
        tmp_path / "second",
    )
    first = coordinate_canonical_qualification_journey(
        organization_id=first_org.id,
        decision_id=first_decision.id,
    )
    assert first.status == CanonicalQualificationCoordinationStatus.NOT_READY
    AuditEvent.objects.filter(
        organization_id=first_org.id,
        entity_type="ShadowQualificationDecision",
        entity_id=first_decision.id,
        action="prospect_journey.canonical_qualification.not_ready",
    ).update(created_at=timezone.now() - timedelta(minutes=6))

    batch = reconcile_canonical_qualification_journeys(limit=1)

    assert batch.examined_decision_count == 1
    attempted_organizations = set(
        AuditEvent.objects.filter(
            action="prospect_journey.canonical_qualification.not_ready",
            created_at__gt=timezone.now() - timedelta(minutes=1),
        ).values_list("organization_id", flat=True)
    )
    assert second_org.id in attempted_organizations
    assert first_org.id not in attempted_organizations


def test_feature_disabled_has_zero_enqueue_and_zero_application(
    tmp_path,
    monkeypatch,
    django_capture_on_commit_callbacks,
) -> None:
    organization, _run, _entity, decision, _campaign = _committed_canary(
        "canonical-trigger-disabled",
        tmp_path,
    )
    queued: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "journeys.tasks.apply_canonical_qualification_task.delay",
        lambda *args: queued.append(args),
    )

    with django_capture_on_commit_callbacks(execute=True):
        _schedule_canonical_qualification_journey_after_commit(decision=decision)

    disabled_apply = apply_canonical_qualification_task.run(
        str(organization.id),
        str(decision.id),
    )
    disabled_reconcile = reconcile_canonical_qualifications_task.run(limit=1)
    disabled_sink = reconcile_official_canonical_sink_readiness_task.run(limit=1)
    assert settings.GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED is False
    assert settings.GROWTH_OFFICIAL_CANONICAL_SINK_READINESS_ENABLED is False
    assert queued == []
    assert disabled_apply["status"] == "DISABLED"
    assert disabled_apply["journey_created"] is False
    assert disabled_reconcile["examined_decision_count"] == 0
    assert disabled_reconcile["journey_created_count"] == 0
    assert disabled_sink["candidate_count"] == 0
    assert disabled_sink["canonical_write_count"] == 0
    assert disabled_sink["journey_write_count"] == 0
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert Handoff.objects.filter(organization=organization).count() == 0


@override_settings(
    GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED=True,
    GROWTH_CANONICAL_QUALIFICATION_COMMIT_BATCH_SIZE=1,
)
def test_enabled_post_commit_enqueues_stable_decision_only_once(
    tmp_path,
    monkeypatch,
    django_capture_on_commit_callbacks,
) -> None:
    organization, _binding, study, run, entity, now = _qualification_graph(
        "canonical-trigger-enabled",
        tmp_path,
    )
    team = study.runtime_binding.team
    team.active_runtime_binding = study.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    first_decision = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    decision = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
        rule_version="shadow-qualification-post-commit-v2",
    )
    assert decision.decision_version == first_decision.decision_version + 1
    _live_campaign(organization=organization, study=study)
    queued: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "journeys.tasks.apply_canonical_qualification_task.delay",
        lambda *args: queued.append(args),
    )

    with django_capture_on_commit_callbacks(execute=True):
        complete_search_run(
            organization_id=organization.id,
            search_run_id=run.id,
            completed_at=now,
        )

    assert len(queued) == 1
    assert queued[0][:2] == (str(organization.id), str(decision.id))
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert Handoff.objects.filter(organization=organization).count() == 0


@override_settings(
    GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED=True,
    GROWTH_CANONICAL_QUALIFICATION_COMMIT_BATCH_SIZE=1,
)
def test_completed_run_does_not_enqueue_an_old_canary_behind_a_newer_review(
    tmp_path,
    monkeypatch,
    django_capture_on_commit_callbacks,
) -> None:
    organization, _binding, study, run, entity, now = _qualification_graph(
        "canonical-trigger-latest-review",
        tmp_path,
    )
    team = study.runtime_binding.team
    team.active_runtime_binding = study.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    canary = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    review = _derive(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
        rule_version="shadow-qualification-post-commit-review-v2",
    )
    assert canary.recommendation == "CANARY_CANDIDATE"
    assert review.decision_version == canary.decision_version + 1
    assert review.recommendation == "REVIEW"
    _live_campaign(organization=organization, study=study)
    queued: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "journeys.tasks.apply_canonical_qualification_task.delay",
        lambda *args: queued.append(args),
    )

    with django_capture_on_commit_callbacks(execute=True):
        complete_search_run(
            organization_id=organization.id,
            search_run_id=run.id,
            completed_at=now,
        )

    assert queued == []
    assert ProspectJourney.objects.filter(organization=organization).count() == 0


def test_periodic_tasks_are_registered_with_distinct_names() -> None:
    qualification = settings.CELERY_BEAT_SCHEDULE[
        "growth-journeys-reconcile-canonical-qualifications"
    ]
    sink = settings.CELERY_BEAT_SCHEDULE[
        "growth-runtime-reconcile-official-canonical-sink-readiness"
    ]
    assert qualification["task"] == "growth.journeys.reconcile_canonical_qualifications"
    assert sink["task"] == "growth.runtime.reconcile_official_canonical_sink_readiness"
    assert qualification["schedule"] == 60.0
    assert sink["schedule"] == 60.0
