"""Shared, read-only Slice 3 ledger assertions for PostgreSQL and deny-egress gates."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from uuid import UUID

from experiments.models import AutopilotCampaign
from journeys.models import (
    AutomationStopLatch,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    Handoff,
    HandoffType,
    ProspectJourney,
    SuppressionEntry,
    SuppressionStatus,
)
from team_runtime.models import TeamRun
from teams.models import ExecutionMode

SALES_HANDOFF_TYPES = (
    HandoffType.REPLY,
    HandoffType.INQUIRY,
    HandoffType.SAMPLE_REQUEST,
    HandoffType.SALES_OPPORTUNITY,
)


class Slice3AcceptanceAssertionError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class Slice3LedgerEvidence:
    campaign_id: UUID
    target_count: int
    journey_count: int
    initial_delivery_count: int
    followup_count: int
    delivery_attempt_count: int
    provider_receipt_count: int
    sales_handoff_count: int
    review_handoff_count: int
    all_handoff_count: int
    suppression_count: int
    external_side_effect_count: int

    def as_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["campaign_id"] = str(self.campaign_id)
        return result


def _fail(reason_code: str, message: str) -> None:
    raise Slice3AcceptanceAssertionError(reason_code, message)


def assert_slice3_ledger(
    *,
    campaign_id: UUID,
    journey_summary: Mapping[str, object],
) -> Slice3LedgerEvidence:
    """Read and validate the complete fixed Scenario ledger without mutating it."""

    try:
        campaign = AutopilotCampaign.objects.get(id=campaign_id)
        team_run = TeamRun.objects.get(id=journey_summary["team_run_id"])
    except (AutopilotCampaign.DoesNotExist, TeamRun.DoesNotExist, KeyError) as exc:
        raise Slice3AcceptanceAssertionError(
            "SLICE3_LEDGER_SCOPE_MISSING",
            "campaign or Journey TeamRun is missing",
        ) from exc
    journeys = ProspectJourney.objects.filter(campaign=campaign)
    attempts = DeliveryAttempt.objects.filter(journey__campaign=campaign)
    handoffs = Handoff.objects.filter(journey__campaign=campaign)
    initial_delivery_count = attempts.filter(
        message_version__message_type="INITIAL_OUTREACH",
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    followup_count = attempts.filter(
        message_version__message_type="FOLLOWUP_VALUE_POINT",
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    delivery_attempt_count = attempts.count()
    provider_receipt_count = attempts.exclude(provider_receipt_ref="").count()
    provider_delivery_ref_count = attempts.exclude(provider_delivery_ref="").count()
    sales_handoff_count = handoffs.filter(handoff_type__in=SALES_HANDOFF_TYPES).count()
    review_handoff_count = handoffs.filter(handoff_type=HandoffType.ACCOUNT_REVIEW).count()
    all_handoff_count = handoffs.count()
    suppression_count = SuppressionEntry.objects.filter(
        organization_id=campaign.organization_id,
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id=campaign.scenario_id,
        source_event_id__in=AutomationStopLatch.objects.filter(
            journey__campaign=campaign,
        ).values("source_event_id"),
        status=SuppressionStatus.ACTIVE,
    ).count()
    journey_count = journeys.count()
    external_side_effect_count = int(team_run.usage.get("external_side_effect_count", -1))

    if campaign.target_count != 10:
        _fail("SLICE3_TARGET_COUNT_MISMATCH", "fixed Campaign target_count must be 10")
    if journey_count != 8 or journeys.values("normalized_account_key").distinct().count() != 8:
        _fail("SLICE3_JOURNEY_COUNT_MISMATCH", "expected 8 unique Journeys")
    if initial_delivery_count != 6 or followup_count != 1:
        _fail(
            "SLICE3_DELIVERY_BREAKDOWN_MISMATCH",
            "expected 6 initial deliveries and 1 follow-up",
        )
    if (
        delivery_attempt_count != 7
        or attempts.filter(status=DeliveryAttemptStatus.DELIVERED).count() != 7
        or provider_receipt_count != 7
        or provider_delivery_ref_count != 7
    ):
        _fail(
            "SLICE3_DELIVERY_LEDGER_MISMATCH",
            "expected 7 delivered attempts with complete Provider refs and receipts",
        )
    if sales_handoff_count != 2 or review_handoff_count != 1 or all_handoff_count != 3:
        _fail(
            "SLICE3_HANDOFF_COUNT_MISMATCH",
            "expected 2 sales Handoffs and 1 account-review Handoff",
        )
    if suppression_count != 1:
        _fail("SLICE3_SUPPRESSION_COUNT_MISMATCH", "expected 1 active suppression")
    if (
        journey_summary.get("journey_count") != 8
        or journey_summary.get("initial_delivery_count") != 6
        or journey_summary.get("followup_count") != 1
        or journey_summary.get("handoff_count") != 2
        or journey_summary.get("suppression_count") != 1
        or journey_summary.get("external_side_effect_count") != 0
        or external_side_effect_count != 0
    ):
        _fail(
            "SLICE3_TEMPORAL_RESULT_MISMATCH",
            "Temporal result and persisted ledger counters disagree",
        )

    return Slice3LedgerEvidence(
        campaign_id=campaign.id,
        target_count=campaign.target_count,
        journey_count=journey_count,
        initial_delivery_count=initial_delivery_count,
        followup_count=followup_count,
        delivery_attempt_count=delivery_attempt_count,
        provider_receipt_count=provider_receipt_count,
        sales_handoff_count=sales_handoff_count,
        review_handoff_count=review_handoff_count,
        all_handoff_count=all_handoff_count,
        suppression_count=suppression_count,
        external_side_effect_count=external_side_effect_count,
    )
