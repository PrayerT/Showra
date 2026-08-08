from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from audit.models import AuditEvent
from journeys.engagement_services import ingest_provider_event
from journeys.handoff_services import (
    HandoffApplicationError,
    accept_handoff,
    resolve_handoff,
)
from journeys.models import (
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
)
from journeys.services import transition_prospect_journey
from journeys.state_machines import HandoffResolutionAction
from organizations.models import Membership, OrganizationRole
from providers.contracts import ProviderEventType
from team_runtime.models import IdempotencyRecord

from .test_journey_engagement_services import _provider_event
from .test_journey_read_api import _read_graph

pytestmark = pytest.mark.django_db


def _member(context, *, suffix: str, role=OrganizationRole.OPERATOR):
    user = get_user_model().objects.create_user(
        username=f"handoff-{suffix}@example.com",
        email=f"handoff-{suffix}@example.com",
        password="test-password",
    )
    membership = Membership.objects.create(
        organization=context["graph"]["organization"],
        user=user,
        role=role,
    )
    return user, membership


def _scope(context):
    return {
        "organization_id": context["graph"]["organization"].id,
        "execution_mode": context["review_journey"].execution_mode,
        "scenario_id": context["graph"]["scenario"].id,
    }


def _sales_handoff(context, *, suffix: str):
    journey = context["eligible_journey"]
    for target in (
        JourneyStatus.CHANNEL_READY,
        JourneyStatus.PAGE_READY,
        JourneyStatus.DELIVERY_READY,
        JourneyStatus.SENT,
    ):
        journey = transition_prospect_journey(
            organization_id=journey.organization_id,
            journey_id=journey.id,
            expected_version=journey.version,
            target_status=target,
            reason_code=f"TEST_{target}",
        )
    occurred_at = journey.scenario.clock_origin
    event = _provider_event(
        journey,
        event_id=f"handoff-service-{suffix}",
        event_type=ProviderEventType.INQUIRY_SUBMITTED,
        occurred_at=occurred_at,
    )
    result = ingest_provider_event(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        provider_binding_version=f"simulation-event-v1@provider-contract-v1:{suffix}",
        event=event,
    )
    journey.refresh_from_db()
    return journey, Handoff.objects.get(id=result.handoff_id)


def test_review_handoff_accept_and_resolve_are_atomic_and_idempotent() -> None:
    context = _read_graph("handoff-review-service")
    user, _membership = _member(context, suffix="review")
    handoff = context["handoff"]

    accepted = accept_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key="handoff-review-accept",
        request_id="request-review-accept",
    )
    replayed_accept = accept_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key="handoff-review-accept",
        request_id="request-review-accept-replay",
    )

    handoff.refresh_from_db()
    assert accepted.replayed is False
    assert replayed_accept.replayed is True
    assert handoff.status == HandoffStatus.ACCEPTED
    assert handoff.assigned_to_id == user.id
    assert (
        IdempotencyRecord.objects.filter(
            organization=context["graph"]["organization"],
            idempotency_key="handoff-review-accept",
        ).count()
        == 1
    )
    assert (
        AuditEvent.objects.filter(
            organization=context["graph"]["organization"],
            action="handoff.accepted",
            entity_id=handoff.id,
        ).count()
        == 1
    )

    resolved = resolve_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key="handoff-review-resolve",
        resolution_action=HandoffResolutionAction.RESUME_SCREENING,
        request_id="request-review-resolve",
    )
    replayed_resolve = resolve_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key="handoff-review-resolve",
        resolution_action=HandoffResolutionAction.RESUME_SCREENING,
        request_id="request-review-resolve-replay",
    )

    handoff.refresh_from_db()
    context["review_journey"].refresh_from_db()
    assert resolved.replayed is False
    assert replayed_resolve.replayed is True
    assert handoff.status == HandoffStatus.RESOLVED
    assert handoff.resolution_code == HandoffResolutionAction.RESUME_SCREENING
    assert context["review_journey"].status == JourneyStatus.SCREENING
    assert (
        AuditEvent.objects.filter(
            organization=context["graph"]["organization"],
            action="handoff.resolved",
            entity_id=handoff.id,
        ).count()
        == 1
    )
    assert (
        AuditEvent.objects.filter(
            organization=context["graph"]["organization"],
            action="prospect_journey.transitioned",
            entity_id=context["review_journey"].id,
            after__handoff_id=str(handoff.id),
        ).count()
        == 1
    )


def test_review_handoff_can_resolve_to_excluded() -> None:
    context = _read_graph("handoff-review-excluded")
    user, _membership = _member(context, suffix="review-excluded")
    handoff = context["handoff"]

    accept_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key="handoff-review-excluded-accept",
    )
    result = resolve_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key="handoff-review-excluded-resolve",
        resolution_action=HandoffResolutionAction.EXCLUDE,
    )

    handoff.refresh_from_db()
    context["review_journey"].refresh_from_db()
    assert result.journey_status == JourneyStatus.EXCLUDED
    assert handoff.status == HandoffStatus.RESOLVED
    assert handoff.resolution_code == HandoffResolutionAction.EXCLUDE
    assert context["review_journey"].status == JourneyStatus.EXCLUDED


@pytest.mark.parametrize(
    ("action", "expected_status"),
    [
        (HandoffResolutionAction.CONVERT, JourneyStatus.CONVERTED),
        (
            HandoffResolutionAction.CLOSE_NOT_CONVERTED,
            JourneyStatus.CLOSED_NOT_CONVERTED,
        ),
    ],
)
def test_sales_handoff_only_resolves_to_sales_terminal_states_and_cancels_followup(
    action,
    expected_status,
) -> None:
    suffix = action.value.lower()
    context = _read_graph(f"handoff-sales-{suffix}")
    user, _membership = _member(context, suffix=suffix)
    journey, handoff = _sales_handoff(context, suffix=suffix)
    schedule = FollowupSchedule.objects.create(
        organization=journey.organization,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario=journey.scenario,
        journey=journey,
        policy_version="followup-policy-v1",
        due_at=journey.scenario.clock_origin + timedelta(hours=72),
        max_followups=1,
        status=FollowupStatus.SCHEDULED,
    )

    accept_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key=f"sales-accept-{suffix}",
    )
    result = resolve_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key=f"sales-resolve-{suffix}",
        resolution_action=action,
    )

    handoff.refresh_from_db()
    journey.refresh_from_db()
    schedule.refresh_from_db()
    assert result.journey_status == expected_status
    assert handoff.status == HandoffStatus.RESOLVED
    assert journey.status == expected_status
    assert journey.outcome == expected_status
    assert schedule.status == FollowupStatus.CANCELLED
    assert schedule.stop_reason == "HANDOFF_RESOLVED"


def test_cross_type_and_graduation_resolution_fail_closed_and_are_audited() -> None:
    context = _read_graph("handoff-invalid-resolution")
    user, _membership = _member(context, suffix="invalid-resolution")
    review_handoff = context["handoff"]
    accept_handoff(
        **_scope(context),
        handoff_id=review_handoff.id,
        actor=user,
        idempotency_key="invalid-review-accept",
    )

    with pytest.raises(
        HandoffApplicationError,
        match="HANDOFF_RESOLUTION_ACTION_INVALID",
    ):
        resolve_handoff(
            **_scope(context),
            handoff_id=review_handoff.id,
            actor=user,
            idempotency_key="invalid-review-resolve",
            resolution_action=HandoffResolutionAction.CONVERT,
            request_id="invalid-review-request",
        )
    review_handoff.refresh_from_db()
    context["review_journey"].refresh_from_db()
    assert review_handoff.status == HandoffStatus.ACCEPTED
    assert context["review_journey"].status == JourneyStatus.REVIEW

    experiment = context["experiment"]
    graduation = Handoff.objects.create(
        organization=experiment.organization,
        execution_mode=experiment.execution_mode,
        correlation_id=experiment.correlation_id,
        simulation=experiment.simulation,
        scenario=experiment.scenario,
        subject_type="MARKET_EXPERIMENT",
        subject_id=experiment.id,
        handoff_type=HandoffType.GRADUATION_REVIEW,
        reason_codes=["AUTO_PROMOTION_REQUIRES_REVIEW"],
        priority=90,
        status=HandoffStatus.OPEN,
        opened_at=timezone.now(),
    )
    accept_handoff(
        **_scope(context),
        handoff_id=graduation.id,
        actor=user,
        idempotency_key="graduation-accept",
    )
    with pytest.raises(
        HandoffApplicationError,
        match="GRADUATION_REVIEW_REQUIRES_SPECIALIZED_COMMAND",
    ):
        resolve_handoff(
            **_scope(context),
            handoff_id=graduation.id,
            actor=user,
            idempotency_key="graduation-resolve",
            resolution_action=HandoffResolutionAction.CONVERT,
            request_id="graduation-reject-request",
        )
    graduation.refresh_from_db()
    assert graduation.status == HandoffStatus.ACCEPTED
    assert (
        AuditEvent.objects.filter(
            organization=context["graph"]["organization"],
            action="handoff.resolve_rejected",
            entity_id__in=[review_handoff.id, graduation.id],
        ).count()
        == 2
    )


def test_cross_organization_scope_and_unauthorized_membership_fail_closed_with_audit() -> None:
    primary = _read_graph("handoff-scope-primary")
    foreign = _read_graph("handoff-scope-foreign")
    user, membership = _member(primary, suffix="scope")

    with pytest.raises(HandoffApplicationError, match="HANDOFF_NOT_FOUND"):
        accept_handoff(
            **_scope(primary),
            handoff_id=foreign["handoff"].id,
            actor=user,
            idempotency_key="cross-org-accept",
            request_id="cross-org-request",
        )
    foreign["handoff"].refresh_from_db()
    assert foreign["handoff"].status == HandoffStatus.OPEN

    with pytest.raises(HandoffApplicationError, match="HANDOFF_NOT_FOUND"):
        accept_handoff(
            organization_id=primary["graph"]["organization"].id,
            handoff_id=primary["handoff"].id,
            execution_mode=primary["handoff"].execution_mode,
            scenario_id=foreign["graph"]["scenario"].id,
            actor=user,
            idempotency_key="wrong-scenario-accept",
            request_id="wrong-scenario-request",
        )

    membership.is_active = False
    membership.save(update_fields=["is_active", "updated_at"])
    with pytest.raises(HandoffApplicationError, match="HANDOFF_MEMBERSHIP_REQUIRED"):
        accept_handoff(
            **_scope(primary),
            handoff_id=primary["handoff"].id,
            actor=user,
            idempotency_key="inactive-member-accept",
            request_id="inactive-member-request",
        )

    membership.is_active = True
    membership.role = OrganizationRole.VIEWER
    membership.save(update_fields=["is_active", "role", "updated_at"])
    with pytest.raises(HandoffApplicationError, match="HANDOFF_MEMBERSHIP_REQUIRED"):
        accept_handoff(
            **_scope(primary),
            handoff_id=primary["handoff"].id,
            actor=user,
            idempotency_key="viewer-member-accept",
            request_id="viewer-member-request",
        )

    assert (
        AuditEvent.objects.filter(
            organization=primary["graph"]["organization"],
            action="handoff.accept_rejected",
            entity_id__in=[foreign["handoff"].id, primary["handoff"].id],
        ).count()
        == 4
    )


def test_conflicting_state_assignee_and_idempotency_key_reuse_fail_closed() -> None:
    context = _read_graph("handoff-command-conflicts")
    user, _membership = _member(context, suffix="owner")
    other, _other_membership = _member(context, suffix="other")
    handoff = context["handoff"]

    with pytest.raises(HandoffApplicationError, match="HANDOFF_RESOLVE_STATE_INVALID"):
        resolve_handoff(
            **_scope(context),
            handoff_id=handoff.id,
            actor=user,
            idempotency_key="resolve-before-accept",
            resolution_action=HandoffResolutionAction.EXCLUDE,
        )

    accept_handoff(
        **_scope(context),
        handoff_id=handoff.id,
        actor=user,
        idempotency_key="shared-handoff-key",
    )
    with pytest.raises(HandoffApplicationError, match="IDEMPOTENCY_KEY_REUSED"):
        resolve_handoff(
            **_scope(context),
            handoff_id=handoff.id,
            actor=user,
            idempotency_key="shared-handoff-key",
            resolution_action=HandoffResolutionAction.EXCLUDE,
        )
    with pytest.raises(HandoffApplicationError, match="HANDOFF_ALREADY_ASSIGNED"):
        accept_handoff(
            **_scope(context),
            handoff_id=handoff.id,
            actor=other,
            idempotency_key="other-assignee-key",
        )

    handoff.refresh_from_db()
    context["review_journey"].refresh_from_db()
    assert handoff.status == HandoffStatus.ACCEPTED
    assert handoff.assigned_to_id == user.id
    assert context["review_journey"].status == JourneyStatus.REVIEW
    assert (
        AuditEvent.objects.filter(
            organization=context["graph"]["organization"],
            action__in=["handoff.accept_rejected", "handoff.resolve_rejected"],
            entity_id=handoff.id,
        ).count()
        == 3
    )
