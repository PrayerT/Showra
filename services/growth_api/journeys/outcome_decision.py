"""Deterministic outcome-draft rules for one Journey's real result.

The sanitized outcome input carries enums, statuses and hashes only - never
enterprise names, URLs or raw payload bodies.  The deterministic fences
(BLOCK/REVIEW/DEFER) always win: the draft is forced to STOP and the fence
reason is kept, because an AI recommendation never overrides a deterministic
decision or becomes a send permit.  The draft is a visible, auditable proposal
until a human accepts it in-product; the schema carries no country, channel or
budget fields, so a recommendation can never expand scope by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class AiRecommendationAction(StrEnum):
    """Draft actions, value-aligned with ``journeys.models.AiRecommendationAction``.

    This module is a pure decision function loaded inside the Temporal
    workflow sandbox, so it must not import the Django ORM (``journeys.models``
    pulls the whole framework into a non-deterministic workflow import).
    """

    CONTINUE = "CONTINUE"
    ITERATE = "ITERATE"
    STOP = "STOP"
    PAUSE = "PAUSE"


OUTCOME_INPUT_SCHEMA_VERSION = "showra.growth.journey-outcome-input.v1"

_STOP_OUTCOME_EVENT_TYPES = frozenset(
    {
        # Values are EngagementEvent.event_type (see EngagementEventType), the
        # normalized mapping of ProviderEventType at the ingestion boundary.
        "REPLY_RECEIVED",
        "INQUIRY_SUBMITTED",
        "SAMPLE_REQUESTED",
        "UNSUBSCRIBED",
        "COMPLAINT_RECEIVED",
    }
)
_TERMINAL_OUTCOME_STATUSES = frozenset(
    {
        "HANDOFF",
        "CONVERTED",
        "SUPPRESSED",
        "DO_NOT_CONTACT",
        "EXCLUDED",
        "REVIEW",
        "CLOSED_NO_RESPONSE",
        "CLOSED_NOT_CONVERTED",
    }
)
_DETERMINISTIC_FENCES = frozenset({"BLOCK", "REVIEW", "DEFER"})


@dataclass(frozen=True, slots=True)
class OutcomeDraft:
    action: AiRecommendationAction
    reason_codes: tuple[str, ...]
    evidence_refs: tuple[str, ...]


def propose_outcome_draft(input_doc: dict[str, Any]) -> OutcomeDraft:
    """Map a sanitized real-outcome input to a draft recommendation."""
    fence = input_doc.get("deterministic_fence", "OK")
    if fence in _DETERMINISTIC_FENCES:
        return OutcomeDraft(
            AiRecommendationAction.STOP,
            ("DETERMINISTIC_FENCE_MUST_WIN", "AI_RECOMMENDATION_DOES_NOT_OVERRIDE"),
            tuple(input_doc.get("evidence_refs", ())),
        )
    if any(
        event_type in input_doc.get("recent_event_types", ())
        for event_type in _STOP_OUTCOME_EVENT_TYPES
    ):
        return OutcomeDraft(
            AiRecommendationAction.STOP,
            ("CUSTOMER_STOP_SIGNAL_RECEIVED",),
            tuple(input_doc.get("evidence_refs", ())),
        )
    if input_doc.get("journey_status") in _TERMINAL_OUTCOME_STATUSES:
        return OutcomeDraft(
            AiRecommendationAction.STOP,
            ("JOURNEY_IN_TERMINAL_OR_HANDOFF_STATE",),
            tuple(input_doc.get("evidence_refs", ())),
        )
    if input_doc.get("journey_status") == "ENGAGED":
        return OutcomeDraft(
            AiRecommendationAction.STOP,
            ("CUSTOMER_ENGAGED", "AUTOMATED_FLOW_STOPPED"),
            tuple(input_doc.get("evidence_refs", ())),
        )
    if input_doc.get("journey_status") == "DELIVERY_FAILED":
        return OutcomeDraft(
            AiRecommendationAction.ITERATE,
            ("DELIVERY_FAILED", "CHANNEL_OR_CONTENT_ITERATION_REQUIRED"),
            tuple(input_doc.get("evidence_refs", ())),
        )
    if input_doc.get("budget_state") in {"EXHAUSTED", "FREQUENCY_CAPPED"}:
        return OutcomeDraft(
            AiRecommendationAction.PAUSE,
            (f"{input_doc['budget_state']}_BUDGET_FENCE",),
            tuple(input_doc.get("evidence_refs", ())),
        )
    return OutcomeDraft(
        AiRecommendationAction.CONTINUE,
        ("NO_SAFETY_SIGNAL", "AUTOMATION_CONTINUES_AS_AUTHORIZED"),
        tuple(input_doc.get("evidence_refs", ())),
    )
