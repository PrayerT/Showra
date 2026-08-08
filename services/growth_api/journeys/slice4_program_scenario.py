"""Frozen second-batch runner for the Slice 4 GrowthProgram path.

This is intentionally separate from ``slice3_scenario``.  Temporal v1 history
keeps the original experiment fixture and business instants, while a Program
Campaign gets new accounts and instants strictly after graduation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from common.request_ids import bounded_request_id
from experiments.models import AutopilotCampaign
from providers.contracts import (
    EventPollRequest,
    ExecutionMode,
    ProviderEvent,
    canonical_sha256,
)
from providers.program_fixture_contract import (
    PROGRAM_PROVIDER_SCENARIO_REF_V1,
    assert_program_account_batch_frozen,
    build_program_account_fixtures,
    program_account_batch_document,
)
from providers.registry import ProviderRegistry
from providers.simulation import (
    DEFAULT_SIMULATION_SEED,
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
    SIMULATION_SEARCH_PROVIDER_ID,
    DeterministicSimulationClock,
    SimulationChannelProvider,
    SimulationEventProvider,
    SimulationFixtureBundle,
    SimulationSearchProvider,
    SimulationShowraPageProvider,
    build_default_simulation_fixture,
    simulation_clock_for,
    simulation_provider_scope_for,
)

from .delivery_services import prepare_delivery_attempt, submit_delivery_attempt
from .discovery_services import discover_and_screen_simulation_accounts
from .engagement_services import (
    FollowupDecision,
    execute_due_followup_decision,
    ingest_provider_event,
)
from .models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    HandoffType,
    ProspectJourney,
    SuppressionEntry,
    SuppressionStatus,
)
from .preparation_services import prepare_journey_for_delivery
from .slice3_scenario import (
    SINTERA_SLICE3_SENDER_IDENTITY,
    SINTERA_SLICE3_TEMPLATE_VERSION,
    Slice3DeliveryStageResult,
    Slice3DiscoveryStageResult,
    Slice3EngagementStageResult,
    Slice3FollowupScheduleStageResult,
    _approved_claim_refs,
    _page_module,
    _prepare_submit_finalize_followup,
    _provider_binding_version,
    _schedule_once,
)

SINTERA_SLICE4_PROGRAM_SCENARIO_ID = PROGRAM_PROVIDER_SCENARIO_REF_V1
SINTERA_SLICE4_PROGRAM_FIXTURE_VERSION = "sintera-slice4-program-batch-v1"
SINTERA_SLICE4_PROGRAM_TEMPLATE_VERSION = SINTERA_SLICE3_TEMPLATE_VERSION
SINTERA_SLICE4_PROGRAM_SEED = DEFAULT_SIMULATION_SEED
SINTERA_SLICE4_PROGRAM_START_OFFSET_SECONDS = 72 * 60 * 60
SINTERA_SLICE4_PROGRAM_SEND_ACCOUNT_KEYS = tuple(
    f"sim-account-{index:03d}" for index in range(9, 15)
)


class Slice4ProgramScenarioError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class Slice4ProgramProviderBundle:
    fixture: SimulationFixtureBundle
    clock: DeterministicSimulationClock
    registry: ProviderRegistry
    search: SimulationSearchProvider
    page: SimulationShowraPageProvider
    channel: SimulationChannelProvider
    event: SimulationEventProvider

    @property
    def external_side_effect_count(self) -> int:
        return self.page.external_side_effect_count + self.channel.external_side_effect_count


def _fail(reason_code: str, message: str) -> None:
    raise Slice4ProgramScenarioError(reason_code, message)


def _program_fixture() -> SimulationFixtureBundle:
    assert_program_account_batch_frozen()
    account_batch = program_account_batch_document()
    source = build_default_simulation_fixture(
        seed=account_batch["seed"],
        scenario_id=SINTERA_SLICE4_PROGRAM_SCENARIO_ID,
    )
    accounts = build_program_account_fixtures()
    account_key_map = {
        item.account.account_key: replacement.account.account_key
        for item, replacement in zip(source.accounts, accounts, strict=True)
    }

    events: list[ProviderEvent] = []
    for event in source.events:
        values = event.model_dump(mode="python", exclude={"content_hash"})
        account_key = account_key_map[event.account_key]
        suffix = account_key.removeprefix("sim-account-")
        business_offset_seconds = (
            SINTERA_SLICE4_PROGRAM_START_OFFSET_SECONDS + event.business_offset_seconds
        )
        values.update(
            {
                "event_id": f"sim-event-program-{event.event_id.removeprefix('sim-event-')}",
                "account_key": account_key,
                "journey_ref": f"sim-journey-{suffix}",
                "business_offset_seconds": business_offset_seconds,
                "occurred_at": source.origin + timedelta(seconds=business_offset_seconds),
            }
        )
        events.append(ProviderEvent(**values, content_hash=canonical_sha256(values)))
    return SimulationFixtureBundle(
        scenario_id=SINTERA_SLICE4_PROGRAM_SCENARIO_ID,
        seed=SINTERA_SLICE4_PROGRAM_SEED,
        origin=source.origin,
        accounts=accounts,
        events=tuple(events),
    )


def build_sintera_slice4_program_provider_bundle(
    *,
    organization_id: UUID | str | None = None,
    runtime_scenario_id: UUID | str | None = None,
) -> Slice4ProgramProviderBundle:
    fixture = _program_fixture()
    clock = simulation_clock_for(fixture)
    scope = simulation_provider_scope_for(
        fixture,
        organization_id=None if organization_id is None else str(organization_id),
        runtime_scenario_id=(None if runtime_scenario_id is None else str(runtime_scenario_id)),
    )
    search = SimulationSearchProvider(fixture, scope=scope)
    page = SimulationShowraPageProvider(
        fixture,
        clock,
        business_offset_seconds=SINTERA_SLICE4_PROGRAM_START_OFFSET_SECONDS + 60,
        scope=scope,
    )
    channel = SimulationChannelProvider(
        fixture,
        clock,
        validation_business_offset_seconds=(SINTERA_SLICE4_PROGRAM_START_OFFSET_SECONDS + 60),
        scope=scope,
    )
    event = SimulationEventProvider(fixture, scope=scope)
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)
    registry.register_search(search)
    registry.register_page(page)
    registry.register_channel(channel)
    registry.register_event(event)
    registry.seal()
    return Slice4ProgramProviderBundle(
        fixture=fixture,
        clock=clock,
        registry=registry,
        search=search,
        page=page,
        channel=channel,
        event=event,
    )


def _load_campaign(*, organization_id: UUID, campaign_id: UUID) -> AutopilotCampaign:
    try:
        return AutopilotCampaign.objects.select_related(
            "mandate",
            "product_snapshot",
            "scenario",
            "growth_program",
        ).get(id=campaign_id, organization_id=organization_id)
    except AutopilotCampaign.DoesNotExist:
        _fail("SLICE4_PROGRAM_CAMPAIGN_NOT_FOUND", "Program Campaign was not found")


def _assert_inputs(
    *,
    campaign: AutopilotCampaign,
    providers: Slice4ProgramProviderBundle,
) -> None:
    snapshot = providers.registry.snapshot()
    expected_start = providers.fixture.origin + timedelta(
        seconds=SINTERA_SLICE4_PROGRAM_START_OFFSET_SECONDS
    )
    if (
        providers.fixture.scenario_id != SINTERA_SLICE4_PROGRAM_SCENARIO_ID
        or providers.fixture.seed != SINTERA_SLICE4_PROGRAM_SEED
        or campaign.scenario is None
        or providers.fixture.origin != campaign.scenario.clock_origin
    ):
        _fail("SLICE4_PROGRAM_FIXTURE_MISMATCH", "provider fixture is not the frozen Program batch")
    if (
        providers.registry.execution_mode is not ExecutionMode.DRY_RUN
        or providers.registry.live_send_enabled
        or not snapshot.sealed
    ):
        _fail("SLICE4_PROGRAM_REGISTRY_INVALID", "registry is not sealed DRY_RUN")
    if (
        campaign.execution_mode != "DRY_RUN"
        or not campaign.simulation
        or campaign.growth_program_id is None
        or campaign.experiment_id is not None
        or campaign.started_at != expected_start
        or campaign.growth_program.started_at != expected_start
    ):
        _fail("SLICE4_PROGRAM_CAMPAIGN_SCOPE_MISMATCH", "Campaign is not the frozen Program run")
    if campaign.statistics.get("provider_scenario_ref") != SINTERA_SLICE4_PROGRAM_SCENARIO_ID:
        _fail("SLICE4_PROGRAM_PROVIDER_SCENARIO_UNPINNED", "Campaign did not pin its fixture")
    if campaign.target_count < 8 or campaign.mandate.max_followups < 1:
        _fail(
            "SLICE4_PROGRAM_LIMIT_INVALID",
            "Campaign must permit eight accounts and one follow-up",
        )
    if not campaign.mandate.allowed_claim_policy.get("approved_claims_only", False):
        _fail("SLICE4_PROGRAM_CLAIM_POLICY_INVALID", "approved Claims are required")


def _operation_id(campaign_id: UUID, account_key: str, operation: str) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"showra-growth-slice4-program:{campaign_id}:{account_key}:{operation}",
    )


def _prepare_initial(
    *,
    campaign: AutopilotCampaign,
    journey: ProspectJourney,
    providers: Slice4ProgramProviderBundle,
    claim_refs: tuple[str, ...],
) -> UUID:
    account_key = journey.normalized_account_key
    business_at = campaign.started_at + timedelta(minutes=1)
    preparation = prepare_journey_for_delivery(
        organization_id=campaign.organization_id,
        journey_id=journey.id,
        provider_registry=providers.registry,
        channel_provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        page_provider_id=SIMULATION_PAGE_PROVIDER_ID,
        provider_scenario_id=SINTERA_SLICE4_PROGRAM_SCENARIO_ID,
        template_version=SINTERA_SLICE4_PROGRAM_TEMPLATE_VERSION,
        approved_claim_refs=claim_refs,
        page_modules=(_page_module(journey),),
        message_type="INITIAL_OUTREACH",
        message_content_ref=(
            f"simulation://program-messages/{campaign.id}/{account_key}/initial-v1"
        ),
        message_subject="粉末冶金齿轮 DFM 与打样建议",
        message_body="可提供图纸评审、DFM 与小批量打样，具体适配建议结合图纸验证。",
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        logical_operation_id=_operation_id(campaign.id, account_key, "prepare-initial"),
        action_version=1,
        idempotency_key=f"slice4-program:{campaign.id}:{account_key}:prepare-initial:v1",
        request_id=bounded_request_id(
            f"slice4-program:{campaign.id}:{account_key}:prepare-initial"
        ),
        prepared_at=business_at,
    )
    if preparation.channel_endpoint_id is None or preparation.message_version_id is None:
        _fail("SLICE4_PROGRAM_PREPARATION_NOT_READY", "eligible Journey was not ready")
    operation_id = _operation_id(campaign.id, account_key, "deliver-initial")
    prepared = prepare_delivery_attempt(
        organization_id=campaign.organization_id,
        journey_id=journey.id,
        channel_endpoint_id=preparation.channel_endpoint_id,
        message_version_id=preparation.message_version_id,
        logical_operation_id=operation_id,
        action_version=1,
        idempotency_key=f"slice4-program:{campaign.id}:{account_key}:deliver-initial:v1",
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=_provider_binding_version(SIMULATION_CHANNEL_PROVIDER_ID),
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        provider_registry=providers.registry,
        policy_decision_id=preparation.policy_decision_id,
        prepared_at=business_at,
    )
    delivered = submit_delivery_attempt(
        organization_id=campaign.organization_id,
        attempt_id=prepared.attempt_id,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=_provider_binding_version(SIMULATION_CHANNEL_PROVIDER_ID),
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        provider_registry=providers.registry,
        submitted_at=business_at,
        request_id=bounded_request_id(
            f"slice4-program:{campaign.id}:{account_key}:deliver-initial"
        ),
    )
    if delivered.status != DeliveryAttemptStatus.DELIVERED:
        _fail("SLICE4_PROGRAM_INITIAL_DELIVERY_FAILED", "simulation delivery failed")
    return delivered.attempt_id


def discover_and_screen_sintera_slice4_program(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice4ProgramProviderBundle,
) -> Slice3DiscoveryStageResult:
    campaign = _load_campaign(organization_id=organization_id, campaign_id=campaign_id)
    _assert_inputs(campaign=campaign, providers=providers)
    discovery = discover_and_screen_simulation_accounts(
        organization_id=organization_id,
        campaign_id=campaign.id,
        registry=providers.registry,
        search_provider_id=SIMULATION_SEARCH_PROVIDER_ID,
        provider_scenario_id=SINTERA_SLICE4_PROGRAM_SCENARIO_ID,
        operation_key=f"slice4-program-discovery:{campaign.id}:v1",
    )
    journeys = ProspectJourney.objects.filter(id__in=discovery.journey_ids)
    gate_counts = tuple(
        journeys.filter(account_gate_status=outcome).count()
        for outcome in ("PASS", "FAIL", "UNKNOWN")
    )
    if len(discovery.journey_ids) != 8 or gate_counts != (6, 1, 1):
        _fail("SLICE4_PROGRAM_DISCOVERY_MISMATCH", "hard-gate branches are not 6/1/1")
    return Slice3DiscoveryStageResult(
        journey_ids=tuple(discovery.journey_ids),
        journey_count=journeys.count(),
        eligible_count=gate_counts[0],
        excluded_count=gate_counts[1],
        review_count=gate_counts[2],
    )


def prepare_and_deliver_sintera_slice4_program(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice4ProgramProviderBundle,
) -> Slice3DeliveryStageResult:
    campaign = _load_campaign(organization_id=organization_id, campaign_id=campaign_id)
    _assert_inputs(campaign=campaign, providers=providers)
    claim_refs = _approved_claim_refs(campaign)
    journeys = ProspectJourney.objects.filter(
        campaign=campaign,
        normalized_account_key__in=SINTERA_SLICE4_PROGRAM_SEND_ACCOUNT_KEYS,
    ).order_by("normalized_account_key")
    if journeys.count() != 6:
        _fail("SLICE4_PROGRAM_DELIVERY_INPUT_MISMATCH", "six eligible Journeys are required")
    attempt_ids = tuple(
        _prepare_initial(
            campaign=campaign,
            journey=journey,
            providers=providers,
            claim_refs=claim_refs,
        )
        for journey in journeys
    )
    delivered_count = DeliveryAttempt.objects.filter(
        id__in=attempt_ids,
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    if delivered_count != 6:
        _fail("SLICE4_PROGRAM_DELIVERY_COUNT_MISMATCH", "six deliveries are required")
    return Slice3DeliveryStageResult(
        initial_delivery_attempt_ids=attempt_ids,
        delivered_count=delivered_count,
    )


def schedule_sintera_slice4_program_followups(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice4ProgramProviderBundle,
) -> Slice3FollowupScheduleStageResult:
    campaign = _load_campaign(organization_id=organization_id, campaign_id=campaign_id)
    _assert_inputs(campaign=campaign, providers=providers)
    due_at = campaign.started_at + timedelta(hours=72)
    journeys = ProspectJourney.objects.filter(
        campaign=campaign,
        normalized_account_key__in=SINTERA_SLICE4_PROGRAM_SEND_ACCOUNT_KEYS,
    ).order_by("normalized_account_key")
    if journeys.count() != 6:
        _fail("SLICE4_PROGRAM_FOLLOWUP_INPUT_MISMATCH", "six sent Journeys are required")
    schedule_ids = tuple(
        _schedule_once(campaign=campaign, journey=journey, due_at=due_at) for journey in journeys
    )
    return Slice3FollowupScheduleStageResult(
        followup_schedule_ids=schedule_ids,
        scheduled_count=len(schedule_ids),
    )


def _ingest_events(
    *,
    campaign: AutopilotCampaign,
    providers: Slice4ProgramProviderBundle,
) -> tuple[UUID, ...]:
    page = providers.registry.event(SIMULATION_EVENT_PROVIDER_ID).poll(
        EventPollRequest(
            execution_mode=ExecutionMode.DRY_RUN,
            scenario_id=SINTERA_SLICE4_PROGRAM_SCENARIO_ID,
            through_business_offset_seconds=max(
                event.business_offset_seconds for event in providers.fixture.events
            ),
            limit=100,
        )
    )
    journeys = {
        journey.normalized_account_key: journey
        for journey in ProspectJourney.objects.filter(campaign=campaign)
    }
    event_binding = (
        f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}:{campaign.organization_id}"
    )
    persisted: list[UUID] = []
    for event in page.events:
        try:
            journey = journeys[event.account_key]
        except KeyError:
            _fail("SLICE4_PROGRAM_EVENT_ACCOUNT_UNKNOWN", "event account has no Journey")
        result = ingest_provider_event(
            organization_id=campaign.organization_id,
            journey_id=journey.id,
            provider_binding_version=event_binding,
            event=event,
            expected_provider_journey_ref=(
                f"sim-journey-{event.account_key.removeprefix('sim-account-')}"
            ),
            expected_provider_scenario_ref=SINTERA_SLICE4_PROGRAM_SCENARIO_ID,
            payload_ref=f"simulation://program-events/{event.event_id}",
            channel_scope="*",
            received_at=event.occurred_at,
            request_id=bounded_request_id(f"slice4-program:{campaign.id}:{event.event_id}"),
        )
        persisted.append(result.engagement_event_id)
    return tuple(persisted)


def apply_events_and_followup_sintera_slice4_program(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice4ProgramProviderBundle,
) -> Slice3EngagementStageResult:
    campaign = _load_campaign(organization_id=organization_id, campaign_id=campaign_id)
    _assert_inputs(campaign=campaign, providers=providers)
    claim_refs = _approved_claim_refs(campaign)
    due_at = campaign.started_at + timedelta(hours=72)
    event_ids = _ingest_events(campaign=campaign, providers=providers)
    decisions: list[tuple[str, str]] = []
    followup_attempt_id: UUID | None = None
    journeys = ProspectJourney.objects.filter(
        campaign=campaign,
        normalized_account_key__in=SINTERA_SLICE4_PROGRAM_SEND_ACCOUNT_KEYS,
    ).order_by("normalized_account_key")
    if journeys.count() != 6:
        _fail("SLICE4_PROGRAM_ENGAGEMENT_INPUT_MISMATCH", "six sent Journeys are required")
    for journey in journeys:
        schedule = FollowupSchedule.objects.get(journey=journey)
        decision = execute_due_followup_decision(
            organization_id=organization_id,
            schedule_id=schedule.id,
            decision_at=due_at,
        )
        if journey.normalized_account_key != "sim-account-009":
            decisions.append((journey.normalized_account_key, decision.decision.value))
            continue
        schedule.refresh_from_db()
        if decision.decision is FollowupDecision.SEND_FOLLOWUP:
            if (
                decision.logical_operation_id is None
                or decision.action_version is None
                or decision.idempotency_key is None
            ):
                _fail(
                    "SLICE4_PROGRAM_FOLLOWUP_REFERENCE_MISSING",
                    "account009 follow-up decision omitted its fence",
                )
            logical_operation_id = UUID(decision.logical_operation_id)
            action_version = decision.action_version
            idempotency_key = decision.idempotency_key
        elif (
            decision.decision is FollowupDecision.CLOSE
            and schedule.status == FollowupStatus.EXECUTED
            and schedule.completed_followups == 1
        ):
            # An Activity retry after domain commit reconstructs the original
            # immutable fence and replays the idempotent provider/application
            # chain.  It must not create a second delivery receipt.
            logical_operation_id = uuid5(
                NAMESPACE_URL,
                f"showra-growth-followup:{schedule.id}",
            )
            action_version = schedule.completed_followups
            idempotency_key = f"followup:{journey.id}:v{action_version}"
        else:
            _fail("SLICE4_PROGRAM_FOLLOWUP_DECISION_MISMATCH", "account009 was not due")
        decisions.append((journey.normalized_account_key, FollowupDecision.SEND_FOLLOWUP.value))
        journey.refresh_from_db()
        followup_attempt_id = _prepare_submit_finalize_followup(
            campaign=campaign,
            journey=journey,
            providers=providers,  # type: ignore[arg-type]
            claim_refs=claim_refs,
            schedule_id=schedule.id,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            idempotency_key=idempotency_key,
            submitted_at=due_at,
        )
    if followup_attempt_id is None:
        _fail("SLICE4_PROGRAM_FOLLOWUP_ATTEMPT_MISSING", "follow-up receipt is missing")
    handoff_count = Handoff.objects.filter(
        journey__campaign=campaign,
        handoff_type__in=[
            HandoffType.REPLY,
            HandoffType.INQUIRY,
            HandoffType.SAMPLE_REQUEST,
            HandoffType.SALES_OPPORTUNITY,
        ],
    ).count()
    suppression_count = SuppressionEntry.objects.filter(
        organization_id=organization_id,
        execution_mode="DRY_RUN",
        scenario_id=campaign.scenario_id,
        normalized_account_key__in=journeys.values("normalized_account_key"),
        status=SuppressionStatus.ACTIVE,
    ).count()
    return Slice3EngagementStageResult(
        engagement_event_ids=tuple(sorted(set(event_ids), key=str)),
        followup_delivery_attempt_id=followup_attempt_id,
        followup_decisions=tuple(decisions),
        followup_delivery_count=DeliveryAttempt.objects.filter(
            id=followup_attempt_id,
            status=DeliveryAttemptStatus.DELIVERED,
        ).count(),
        sales_handoff_count=handoff_count,
        suppression_count=suppression_count,
    )
