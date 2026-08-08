"""Explicit ProspectJourney and Handoff transition tables."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .models import HandoffType, JourneyStatus


class JourneyTransitionError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class HandoffResolutionAction(StrEnum):
    RESUME_SCREENING = "RESUME_SCREENING"
    EXCLUDE = "EXCLUDE"
    CONVERT = "CONVERT"
    CLOSE_NOT_CONVERTED = "CLOSE_NOT_CONVERTED"


@dataclass(frozen=True, slots=True)
class JourneyTransition:
    source: JourneyStatus
    target: JourneyStatus
    reason_code: str


_ALLOWED: dict[JourneyStatus, frozenset[JourneyStatus]] = {
    JourneyStatus.DISCOVERED: frozenset({JourneyStatus.ENRICHING}),
    JourneyStatus.ENRICHING: frozenset(
        {JourneyStatus.SCREENING, JourneyStatus.REVIEW, JourneyStatus.EXCLUDED}
    ),
    JourneyStatus.SCREENING: frozenset(
        {JourneyStatus.ELIGIBLE, JourneyStatus.REVIEW, JourneyStatus.EXCLUDED}
    ),
    JourneyStatus.ELIGIBLE: frozenset(
        {JourneyStatus.CHANNEL_READY, JourneyStatus.REVIEW, JourneyStatus.EXCLUDED}
    ),
    JourneyStatus.CHANNEL_READY: frozenset(
        {
            JourneyStatus.PAGE_READY,
            JourneyStatus.SUPPRESSED,
            JourneyStatus.DELIVERY_FAILED,
        }
    ),
    JourneyStatus.PAGE_READY: frozenset({JourneyStatus.DELIVERY_READY, JourneyStatus.SUPPRESSED}),
    JourneyStatus.DELIVERY_READY: frozenset(
        {
            JourneyStatus.SENT,
            JourneyStatus.SUPPRESSED,
            JourneyStatus.DELIVERY_FAILED,
        }
    ),
    JourneyStatus.SENT: frozenset(
        {
            JourneyStatus.ENGAGED,
            JourneyStatus.HANDOFF,
            JourneyStatus.DO_NOT_CONTACT,
            JourneyStatus.DELIVERY_FAILED,
            JourneyStatus.CLOSED_NO_RESPONSE,
        }
    ),
    JourneyStatus.ENGAGED: frozenset(
        {
            JourneyStatus.HANDOFF,
            JourneyStatus.DO_NOT_CONTACT,
            JourneyStatus.CLOSED_NO_RESPONSE,
        }
    ),
    JourneyStatus.HANDOFF: frozenset({JourneyStatus.CONVERTED, JourneyStatus.CLOSED_NOT_CONVERTED}),
    JourneyStatus.REVIEW: frozenset({JourneyStatus.SCREENING, JourneyStatus.EXCLUDED}),
    JourneyStatus.DELIVERY_FAILED: frozenset(
        {JourneyStatus.CHANNEL_READY, JourneyStatus.CLOSED_NO_RESPONSE}
    ),
}

_REVIEW_HANDOFF_TYPES = frozenset(
    {
        HandoffType.ACCOUNT_REVIEW,
        HandoffType.DATA_REVIEW,
        HandoffType.TECHNICAL_REVIEW,
        HandoffType.POLICY_REVIEW,
    }
)
_SALES_HANDOFF_TYPES = frozenset(
    {
        HandoffType.REPLY,
        HandoffType.INQUIRY,
        HandoffType.SAMPLE_REQUEST,
        HandoffType.SALES_OPPORTUNITY,
    }
)


def assert_journey_transition(
    source: JourneyStatus | str,
    target: JourneyStatus | str,
    *,
    reason_code: str,
) -> JourneyTransition:
    source_state = JourneyStatus(source)
    target_state = JourneyStatus(target)
    if target_state not in _ALLOWED.get(source_state, frozenset()):
        raise JourneyTransitionError(
            "JOURNEY_TRANSITION_INVALID",
            f"{source_state} cannot transition to {target_state}",
        )
    return JourneyTransition(source_state, target_state, reason_code)


def resolve_handoff_target(
    *,
    journey_status: JourneyStatus | str,
    handoff_type: HandoffType | str,
    action: HandoffResolutionAction | str,
) -> JourneyStatus:
    state = JourneyStatus(journey_status)
    kind = HandoffType(handoff_type)
    resolution = HandoffResolutionAction(action)

    if kind == HandoffType.GRADUATION_REVIEW:
        raise JourneyTransitionError(
            "GRADUATION_REVIEW_REQUIRES_SPECIALIZED_COMMAND",
            "graduation review must use the experiment graduation-review service",
        )
    if kind in _REVIEW_HANDOFF_TYPES:
        if state != JourneyStatus.REVIEW:
            raise JourneyTransitionError(
                "REVIEW_HANDOFF_STATE_INVALID",
                "review handoffs can only resolve a Journey in REVIEW",
            )
        targets = {
            HandoffResolutionAction.RESUME_SCREENING: JourneyStatus.SCREENING,
            HandoffResolutionAction.EXCLUDE: JourneyStatus.EXCLUDED,
        }
    elif kind in _SALES_HANDOFF_TYPES:
        if state != JourneyStatus.HANDOFF:
            raise JourneyTransitionError(
                "SALES_HANDOFF_STATE_INVALID",
                "sales handoffs can only resolve a Journey in HANDOFF",
            )
        targets = {
            HandoffResolutionAction.CONVERT: JourneyStatus.CONVERTED,
            HandoffResolutionAction.CLOSE_NOT_CONVERTED: JourneyStatus.CLOSED_NOT_CONVERTED,
        }
    else:  # pragma: no cover - TextChoices guards all current values
        raise JourneyTransitionError("HANDOFF_TYPE_UNSUPPORTED", f"unsupported handoff {kind}")
    try:
        target = targets[resolution]
    except KeyError as exc:
        raise JourneyTransitionError(
            "HANDOFF_RESOLUTION_ACTION_INVALID",
            f"{resolution} is not valid for {kind}",
        ) from exc
    assert_journey_transition(state, target, reason_code=f"HANDOFF_{resolution}")
    return target
