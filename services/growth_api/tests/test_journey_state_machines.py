import pytest

from journeys.models import HandoffType, JourneyStatus
from journeys.state_machines import (
    HandoffResolutionAction,
    JourneyTransitionError,
    assert_journey_transition,
    resolve_handoff_target,
)


def test_happy_path_and_review_recovery_are_explicit() -> None:
    assert (
        assert_journey_transition(
            JourneyStatus.DISCOVERED,
            JourneyStatus.ENRICHING,
            reason_code="START_ENRICHMENT",
        ).target
        == JourneyStatus.ENRICHING
    )
    assert (
        assert_journey_transition(
            JourneyStatus.REVIEW,
            JourneyStatus.SCREENING,
            reason_code="REVIEW_RESOLVED",
        ).target
        == JourneyStatus.SCREENING
    )


def test_review_handoff_never_closes_as_sales_outcome() -> None:
    assert (
        resolve_handoff_target(
            journey_status=JourneyStatus.REVIEW,
            handoff_type=HandoffType.TECHNICAL_REVIEW,
            action=HandoffResolutionAction.RESUME_SCREENING,
        )
        == JourneyStatus.SCREENING
    )
    with pytest.raises(JourneyTransitionError) as exc:
        resolve_handoff_target(
            journey_status=JourneyStatus.REVIEW,
            handoff_type=HandoffType.TECHNICAL_REVIEW,
            action=HandoffResolutionAction.CONVERT,
        )
    assert exc.value.reason_code == "HANDOFF_RESOLUTION_ACTION_INVALID"


def test_sales_handoff_closes_only_as_sales_outcome() -> None:
    assert (
        resolve_handoff_target(
            journey_status=JourneyStatus.HANDOFF,
            handoff_type=HandoffType.INQUIRY,
            action=HandoffResolutionAction.CLOSE_NOT_CONVERTED,
        )
        == JourneyStatus.CLOSED_NOT_CONVERTED
    )
    with pytest.raises(JourneyTransitionError) as exc:
        resolve_handoff_target(
            journey_status=JourneyStatus.HANDOFF,
            handoff_type=HandoffType.INQUIRY,
            action=HandoffResolutionAction.RESUME_SCREENING,
        )
    assert exc.value.reason_code == "HANDOFF_RESOLUTION_ACTION_INVALID"


def test_graduation_review_is_rejected_by_generic_handoff_resolver() -> None:
    with pytest.raises(JourneyTransitionError) as exc:
        resolve_handoff_target(
            journey_status=JourneyStatus.REVIEW,
            handoff_type=HandoffType.GRADUATION_REVIEW,
            action=HandoffResolutionAction.RESUME_SCREENING,
        )
    assert exc.value.reason_code == "GRADUATION_REVIEW_REQUIRES_SPECIALIZED_COMMAND"


def test_invalid_direct_state_jump_is_rejected() -> None:
    with pytest.raises(JourneyTransitionError) as exc:
        assert_journey_transition(
            JourneyStatus.DISCOVERED,
            JourneyStatus.SENT,
            reason_code="SKIP_GATES",
        )
    assert exc.value.reason_code == "JOURNEY_TRANSITION_INVALID"
