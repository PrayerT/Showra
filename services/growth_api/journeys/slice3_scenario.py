"""Application-service runner for the frozen SINTERA Slice 3 scenario.

This runner intentionally contains no ORM writes.  Every domain transition is
owned by the discovery, preparation, delivery, or engagement application
service.  Provider interactions go through one sealed DRY_RUN registry.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from common.request_ids import bounded_request_id
from experiments.models import AutopilotCampaign
from providers.contracts import EventPollRequest, ExecutionMode, PageModule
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
    finalize_followup_delivery,
    ingest_provider_event,
    schedule_initial_followup,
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
)
from .preparation_services import prepare_followup_for_delivery, prepare_journey_for_delivery

SINTERA_SLICE3_SCENARIO_ID = "sintera-slice3-journey-v1"
SINTERA_SLICE3_TEMPLATE_VERSION = "sintera-pm-dfm-v1"
SINTERA_SLICE3_SENDER_IDENTITY = "sender-identity-sintera-v1"
SINTERA_SLICE3_POLICY_VERSION = "followup-policy-v1"
SINTERA_SLICE3_SEND_ACCOUNT_KEYS = tuple(f"sim-account-{index:03d}" for index in range(1, 7))


class Slice3ScenarioError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class Slice3ProviderBundle:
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


@dataclass(frozen=True, slots=True)
class Slice3ScenarioResult:
    campaign_id: UUID
    accepted: bool
    blocker_code: str
    journey_ids: tuple[UUID, ...]
    initial_delivery_attempt_ids: tuple[UUID, ...]
    followup_delivery_attempt_id: UUID | None
    engagement_event_ids: tuple[UUID, ...]
    branch_statuses: tuple[tuple[str, str], ...]
    followup_decisions: tuple[tuple[str, str], ...]
    journey_count: int
    initial_delivery_count: int
    followup_delivery_count: int
    sales_handoff_count: int
    suppression_count: int
    provider_receipt_count: int
    external_side_effect_count: int


@dataclass(frozen=True, slots=True)
class Slice3DiscoveryStageResult:
    journey_ids: tuple[UUID, ...]
    journey_count: int
    eligible_count: int
    excluded_count: int
    review_count: int


@dataclass(frozen=True, slots=True)
class Slice3DeliveryStageResult:
    initial_delivery_attempt_ids: tuple[UUID, ...]
    delivered_count: int


@dataclass(frozen=True, slots=True)
class Slice3FollowupScheduleStageResult:
    followup_schedule_ids: tuple[UUID, ...]
    scheduled_count: int


@dataclass(frozen=True, slots=True)
class Slice3EngagementStageResult:
    engagement_event_ids: tuple[UUID, ...]
    followup_delivery_attempt_id: UUID
    followup_decisions: tuple[tuple[str, str], ...]
    followup_delivery_count: int
    sales_handoff_count: int
    suppression_count: int


def _fail(reason_code: str, message: str) -> None:
    raise Slice3ScenarioError(reason_code, message)


def build_sintera_slice3_provider_bundle(
    *,
    organization_id: UUID | str | None = None,
    runtime_scenario_id: UUID | str | None = None,
) -> Slice3ProviderBundle:
    fixture = build_default_simulation_fixture(
        seed=DEFAULT_SIMULATION_SEED,
        scenario_id=SINTERA_SLICE3_SCENARIO_ID,
    )
    clock = simulation_clock_for(fixture)
    scope = simulation_provider_scope_for(
        fixture,
        organization_id=None if organization_id is None else str(organization_id),
        runtime_scenario_id=(None if runtime_scenario_id is None else str(runtime_scenario_id)),
    )
    search = SimulationSearchProvider(fixture, scope=scope)
    page = SimulationShowraPageProvider(fixture, clock, scope=scope)
    channel = SimulationChannelProvider(fixture, clock, scope=scope)
    event = SimulationEventProvider(fixture, scope=scope)
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)
    registry.register_search(search)
    registry.register_page(page)
    registry.register_channel(channel)
    registry.register_event(event)
    registry.seal()
    return Slice3ProviderBundle(
        fixture=fixture,
        clock=clock,
        registry=registry,
        search=search,
        page=page,
        channel=channel,
        event=event,
    )


def _operation_id(campaign_id: UUID, account_key: str, operation: str) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"showra-growth-slice3:{campaign_id}:{account_key}:{operation}",
    )


def _provider_binding_version(provider_id: str) -> str:
    return f"{provider_id}@{SIMULATION_PROVIDER_VERSION}"


def _approved_claim_refs(campaign: AutopilotCampaign) -> tuple[str, ...]:
    refs = tuple(
        sorted(
            {
                str(item["claim_id"])
                for item in campaign.product_snapshot.approved_claims
                if isinstance(item, dict)
                and item.get("approval_scope") == "OUTBOUND"
                and item.get("claim_id")
            }
        )
    )
    if not refs:
        _fail("PRODUCT_HAS_NO_OUTBOUND_CLAIMS", "campaign product has no outbound Claim")
    return refs


def _assert_scenario_inputs(
    *, campaign: AutopilotCampaign, providers: Slice3ProviderBundle
) -> None:
    snapshot = providers.registry.snapshot()
    if (
        providers.fixture.scenario_id != SINTERA_SLICE3_SCENARIO_ID
        or providers.fixture.seed != DEFAULT_SIMULATION_SEED
    ):
        _fail("SLICE3_PROVIDER_FIXTURE_MISMATCH", "provider fixture is not frozen Slice 3")
    if (
        providers.registry.execution_mode is not ExecutionMode.DRY_RUN
        or providers.registry.live_send_enabled
        or not snapshot.sealed
    ):
        _fail("SLICE3_PROVIDER_REGISTRY_INVALID", "registry is not sealed DRY_RUN")
    if campaign.execution_mode != "DRY_RUN" or not campaign.simulation:
        _fail("SLICE3_CAMPAIGN_MODE_MISMATCH", "campaign must be DRY_RUN simulation")
    if campaign.scenario.clock_origin != providers.fixture.origin:
        _fail(
            "SLICE3_PROVIDER_CLOCK_MISMATCH",
            "provider fixture clock must match the persisted Scenario clock",
        )
    if campaign.target_count < 8:
        _fail("SLICE3_CAMPAIGN_TARGET_TOO_SMALL", "campaign must permit eight Journeys")
    if campaign.mandate.max_followups < 1:
        _fail("SLICE3_FOLLOWUP_NOT_AUTHORIZED", "Mandate must authorize one follow-up")
    if not campaign.mandate.allowed_claim_policy.get("approved_claims_only", False):
        _fail("SLICE3_CLAIM_POLICY_INVALID", "Mandate must require approved Claims")


def _load_sintera_campaign(*, organization_id: UUID, campaign_id: UUID) -> AutopilotCampaign:
    try:
        return AutopilotCampaign.objects.select_related(
            "mandate",
            "product_snapshot",
        ).get(id=campaign_id, organization_id=organization_id)
    except AutopilotCampaign.DoesNotExist:
        _fail("SLICE3_CAMPAIGN_NOT_FOUND", "campaign was not found")


def _page_module(journey: ProspectJourney) -> PageModule:
    evidence_ref = (
        journey.evidence_objects.order_by("created_at", "id")
        .values_list("evidence_ref", flat=True)
        .first()
    )
    if not evidence_ref:
        _fail("SLICE3_JOURNEY_EVIDENCE_MISSING", "Journey has no page evidence")
    return PageModule(
        module_key="application-fit",
        heading="电动工具传动件适配建议",
        body="该粉末冶金齿轮可能用于电动工具传动，建议结合图纸验证规格与边界。",
        evidence_refs=(evidence_ref,),
    )


def _prepare_and_deliver_initial(
    *,
    campaign: AutopilotCampaign,
    journey: ProspectJourney,
    providers: Slice3ProviderBundle,
    claim_refs: tuple[str, ...],
) -> UUID:
    account_key = journey.normalized_account_key
    preparation = prepare_journey_for_delivery(
        organization_id=campaign.organization_id,
        journey_id=journey.id,
        provider_registry=providers.registry,
        channel_provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        page_provider_id=SIMULATION_PAGE_PROVIDER_ID,
        provider_scenario_id=SINTERA_SLICE3_SCENARIO_ID,
        template_version=SINTERA_SLICE3_TEMPLATE_VERSION,
        approved_claim_refs=claim_refs,
        page_modules=(_page_module(journey),),
        message_type="INITIAL_OUTREACH",
        message_content_ref=f"simulation://messages/{campaign.id}/{account_key}/initial-v1",
        message_subject="粉末冶金齿轮 DFM 与打样建议",
        message_body="可提供图纸评审、DFM 与小批量打样，具体适配建议结合图纸验证。",
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        logical_operation_id=_operation_id(campaign.id, account_key, "prepare-initial"),
        action_version=1,
        idempotency_key=f"slice3:{campaign.id}:{account_key}:prepare-initial:v1",
        request_id=bounded_request_id(f"slice3:{campaign.id}:{account_key}:prepare-initial"),
    )
    if preparation.channel_endpoint_id is None or preparation.message_version_id is None:
        _fail("SLICE3_PREPARATION_NOT_READY", "eligible Journey did not become ready")
    delivery_operation = _operation_id(campaign.id, account_key, "deliver-initial")
    prepared = prepare_delivery_attempt(
        organization_id=campaign.organization_id,
        journey_id=journey.id,
        channel_endpoint_id=preparation.channel_endpoint_id,
        message_version_id=preparation.message_version_id,
        logical_operation_id=delivery_operation,
        action_version=1,
        idempotency_key=f"slice3:{campaign.id}:{account_key}:deliver-initial:v1",
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=_provider_binding_version(SIMULATION_CHANNEL_PROVIDER_ID),
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        provider_registry=providers.registry,
        policy_decision_id=preparation.policy_decision_id,
        prepared_at=providers.fixture.origin + timedelta(minutes=1),
    )
    delivered = submit_delivery_attempt(
        organization_id=campaign.organization_id,
        attempt_id=prepared.attempt_id,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=_provider_binding_version(SIMULATION_CHANNEL_PROVIDER_ID),
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        provider_registry=providers.registry,
        submitted_at=providers.fixture.origin + timedelta(minutes=1),
        request_id=bounded_request_id(f"slice3:{campaign.id}:{account_key}:deliver-initial"),
    )
    if delivered.status != DeliveryAttemptStatus.DELIVERED:
        _fail("SLICE3_INITIAL_DELIVERY_FAILED", "simulation delivery was not delivered")
    return delivered.attempt_id


def _schedule_once(*, campaign: AutopilotCampaign, journey: ProspectJourney, due_at) -> UUID:
    existing = FollowupSchedule.objects.filter(journey=journey).order_by("created_at", "id").first()
    if existing is not None:
        return existing.id
    return schedule_initial_followup(
        organization_id=campaign.organization_id,
        journey_id=journey.id,
        due_at=due_at,
        policy_version=SINTERA_SLICE3_POLICY_VERSION,
        max_followups=1,
    ).schedule_id


def _ingest_frozen_events(
    *, campaign: AutopilotCampaign, providers: Slice3ProviderBundle
) -> tuple[UUID, ...]:
    event_provider = providers.registry.event(SIMULATION_EVENT_PROVIDER_ID)
    event_page = event_provider.poll(
        EventPollRequest(
            execution_mode=ExecutionMode.DRY_RUN,
            scenario_id=SINTERA_SLICE3_SCENARIO_ID,
            through_business_offset_seconds=max(
                event.business_offset_seconds for event in providers.fixture.events
            ),
            limit=100,
        )
    )
    journeys = {
        item.normalized_account_key: item
        for item in ProspectJourney.objects.filter(campaign=campaign)
    }
    persisted: list[UUID] = []
    event_binding = (
        f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}:{campaign.organization_id}"
    )
    for event in event_page.events:
        try:
            journey = journeys[event.account_key]
        except KeyError:
            _fail("SLICE3_EVENT_ACCOUNT_UNKNOWN", "event account has no Journey")
        expected_ref = f"sim-journey-{event.account_key.removeprefix('sim-account-')}"
        result = ingest_provider_event(
            organization_id=campaign.organization_id,
            journey_id=journey.id,
            provider_binding_version=event_binding,
            event=event,
            expected_provider_journey_ref=expected_ref,
            expected_provider_scenario_ref=SINTERA_SLICE3_SCENARIO_ID,
            payload_ref=f"simulation://events/{event.event_id}",
            channel_scope="*",
            received_at=event.occurred_at,
            request_id=bounded_request_id(f"slice3:{campaign.id}:{event.event_id}"),
        )
        persisted.append(result.engagement_event_id)
    return tuple(persisted)


def _prepare_submit_finalize_followup(
    *,
    campaign: AutopilotCampaign,
    journey: ProspectJourney,
    providers: Slice3ProviderBundle,
    claim_refs: tuple[str, ...],
    schedule_id: UUID,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    submitted_at,
) -> UUID:
    endpoint = journey.channel_endpoints.order_by("created_at", "id").first()
    if endpoint is None:
        _fail("SLICE3_FOLLOWUP_CHANNEL_MISSING", "follow-up Journey has no channel endpoint")

    followup = prepare_followup_for_delivery(
        organization_id=campaign.organization_id,
        journey_id=journey.id,
        schedule_id=schedule_id,
        channel_endpoint_id=endpoint.id,
        provider_registry=providers.registry,
        channel_provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        approved_claim_refs=claim_refs,
        message_type="FOLLOWUP_VALUE_POINT",
        message_content_ref=(
            f"simulation://messages/{campaign.id}/{journey.normalized_account_key}/followup-v1"
        ),
        message_subject="补充一份齿轮 DFM 检查清单",
        message_body="可通过原页面查看公差与材料边界，欢迎提供图纸供工程师确认。",
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        prepared_at=submitted_at,
        request_id=bounded_request_id(
            f"slice3:{campaign.id}:{journey.normalized_account_key}:prepare-followup"
        ),
    )
    if followup.delivery_readiness != "READY" or followup.policy_decision != "ALLOW":
        _fail("SLICE3_FOLLOWUP_PREPARATION_BLOCKED", "follow-up did not receive an ALLOW policy")

    provider_binding = _provider_binding_version(SIMULATION_CHANNEL_PROVIDER_ID)
    prepared = prepare_delivery_attempt(
        organization_id=campaign.organization_id,
        journey_id=journey.id,
        channel_endpoint_id=followup.channel_endpoint_id,
        message_version_id=followup.message_version_id,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=provider_binding,
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        provider_registry=providers.registry,
        policy_decision_id=followup.policy_decision_id,
        prepared_at=submitted_at,
    )
    delivered = submit_delivery_attempt(
        organization_id=campaign.organization_id,
        attempt_id=prepared.attempt_id,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=provider_binding,
        sender_identity_ref=SINTERA_SLICE3_SENDER_IDENTITY,
        provider_registry=providers.registry,
        submitted_at=submitted_at,
        request_id=bounded_request_id(
            f"slice3:{campaign.id}:{journey.normalized_account_key}:deliver-followup"
        ),
    )
    if delivered.status != DeliveryAttemptStatus.DELIVERED:
        _fail("SLICE3_FOLLOWUP_DELIVERY_FAILED", "simulation follow-up was not delivered")
    finalized = finalize_followup_delivery(
        organization_id=campaign.organization_id,
        schedule_id=schedule_id,
        logical_operation_id=str(logical_operation_id),
        action_version=action_version,
        idempotency_key=idempotency_key,
        delivered=True,
    )
    if finalized.status != FollowupStatus.EXECUTED:
        _fail("SLICE3_FOLLOWUP_FINALIZATION_FAILED", "follow-up schedule was not executed")
    return delivered.attempt_id


def discover_and_screen_sintera_slice3(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice3ProviderBundle,
) -> Slice3DiscoveryStageResult:
    campaign = _load_sintera_campaign(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    _assert_scenario_inputs(campaign=campaign, providers=providers)
    discovery = discover_and_screen_simulation_accounts(
        organization_id=organization_id,
        campaign_id=campaign.id,
        registry=providers.registry,
        search_provider_id=SIMULATION_SEARCH_PROVIDER_ID,
        provider_scenario_id=SINTERA_SLICE3_SCENARIO_ID,
        operation_key=f"slice3-discovery:{campaign.id}:v1",
    )
    discovered = ProspectJourney.objects.filter(id__in=discovery.journey_ids)
    gate_counts = tuple(
        discovered.filter(account_gate_status=outcome).count()
        for outcome in ("PASS", "FAIL", "UNKNOWN")
    )
    if len(discovery.journey_ids) != 8 or gate_counts != (6, 1, 1):
        _fail("SLICE3_DISCOVERY_BRANCH_MISMATCH", "hard-gate branches are not 6/1/1")
    return Slice3DiscoveryStageResult(
        journey_ids=tuple(discovery.journey_ids),
        journey_count=discovered.count(),
        eligible_count=gate_counts[0],
        excluded_count=gate_counts[1],
        review_count=gate_counts[2],
    )


def prepare_and_deliver_sintera_slice3(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice3ProviderBundle,
) -> Slice3DeliveryStageResult:
    campaign = _load_sintera_campaign(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    _assert_scenario_inputs(campaign=campaign, providers=providers)
    claim_refs = _approved_claim_refs(campaign)
    initial_attempt_ids: list[UUID] = []
    eligible = ProspectJourney.objects.filter(
        campaign=campaign,
        normalized_account_key__in=SINTERA_SLICE3_SEND_ACCOUNT_KEYS,
    ).order_by("normalized_account_key")
    if eligible.count() != 6:
        _fail("SLICE3_DELIVERY_INPUT_MISMATCH", "delivery stage requires six screened Journeys")
    for journey in eligible:
        initial_attempt_ids.append(
            _prepare_and_deliver_initial(
                campaign=campaign,
                journey=journey,
                providers=providers,
                claim_refs=claim_refs,
            )
        )
    delivered_count = DeliveryAttempt.objects.filter(
        id__in=initial_attempt_ids,
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    if delivered_count != 6:
        _fail("SLICE3_INITIAL_DELIVERY_COUNT_MISMATCH", "six initial deliveries are required")
    return Slice3DeliveryStageResult(
        initial_delivery_attempt_ids=tuple(initial_attempt_ids),
        delivered_count=delivered_count,
    )


def schedule_sintera_slice3_followups(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice3ProviderBundle,
) -> Slice3FollowupScheduleStageResult:
    campaign = _load_sintera_campaign(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    _assert_scenario_inputs(campaign=campaign, providers=providers)
    due_at = providers.fixture.origin + timedelta(hours=72)
    journeys = ProspectJourney.objects.filter(
        campaign=campaign,
        normalized_account_key__in=SINTERA_SLICE3_SEND_ACCOUNT_KEYS,
    ).order_by("normalized_account_key")
    if journeys.count() != 6:
        _fail("SLICE3_FOLLOWUP_INPUT_MISMATCH", "follow-up stage requires six sent Journeys")
    schedule_ids: list[UUID] = []
    for journey in journeys:
        schedule_ids.append(_schedule_once(campaign=campaign, journey=journey, due_at=due_at))
    return Slice3FollowupScheduleStageResult(
        followup_schedule_ids=tuple(schedule_ids),
        scheduled_count=len(schedule_ids),
    )


def apply_events_and_followup_sintera_slice3(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice3ProviderBundle,
) -> Slice3EngagementStageResult:
    campaign = _load_sintera_campaign(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    _assert_scenario_inputs(campaign=campaign, providers=providers)
    claim_refs = _approved_claim_refs(campaign)
    due_at = providers.fixture.origin + timedelta(hours=72)
    event_ids = _ingest_frozen_events(campaign=campaign, providers=providers)
    decisions: list[tuple[str, str]] = []
    followup_attempt_id = None
    journeys = ProspectJourney.objects.filter(
        campaign=campaign,
        normalized_account_key__in=SINTERA_SLICE3_SEND_ACCOUNT_KEYS,
    ).order_by("normalized_account_key")
    if journeys.count() != 6:
        _fail("SLICE3_ENGAGEMENT_INPUT_MISMATCH", "engagement stage requires six Journeys")
    for journey in journeys:
        schedule = FollowupSchedule.objects.get(journey=journey)
        decision = execute_due_followup_decision(
            organization_id=organization_id,
            schedule_id=schedule.id,
            decision_at=due_at,
        )
        if journey.normalized_account_key != "sim-account-001":
            decisions.append((journey.normalized_account_key, decision.decision.value))
            continue
        schedule.refresh_from_db()
        if decision.decision is FollowupDecision.SEND_FOLLOWUP:
            if (
                decision.logical_operation_id is None
                or decision.action_version is None
                or decision.idempotency_key is None
            ):
                _fail("SLICE3_FOLLOWUP_REFERENCE_MISSING", "follow-up decision omitted its fence")
            logical_operation_id = UUID(decision.logical_operation_id)
            action_version = decision.action_version
            idempotency_key = decision.idempotency_key
        elif (
            decision.decision is FollowupDecision.CLOSE
            and schedule.status == FollowupStatus.EXECUTED
            and schedule.completed_followups == 1
        ):
            # A full scenario replay observes the already finalized schedule.
            # Reconstruct the same deterministic fence and replay every
            # application service without producing another provider receipt.
            logical_operation_id = uuid5(
                NAMESPACE_URL,
                f"showra-growth-followup:{schedule.id}",
            )
            action_version = schedule.completed_followups
            idempotency_key = f"followup:{journey.id}:v{action_version}"
        else:
            _fail("SLICE3_FOLLOWUP_DECISION_MISMATCH", "account001 did not request follow-up")
        decisions.append((journey.normalized_account_key, FollowupDecision.SEND_FOLLOWUP.value))
        journey.refresh_from_db()
        followup_attempt_id = _prepare_submit_finalize_followup(
            campaign=campaign,
            journey=journey,
            providers=providers,
            claim_refs=claim_refs,
            schedule_id=schedule.id,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            idempotency_key=idempotency_key,
            submitted_at=due_at,
        )
    if followup_attempt_id is None:
        _fail("SLICE3_FOLLOWUP_ATTEMPT_MISSING", "account001 follow-up was not persisted")
    followup_delivery_count = DeliveryAttempt.objects.filter(
        id=followup_attempt_id,
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    sales_handoff_count = Handoff.objects.filter(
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
        status="ACTIVE",
    ).count()
    return Slice3EngagementStageResult(
        engagement_event_ids=tuple(sorted(set(event_ids), key=str)),
        followup_delivery_attempt_id=followup_attempt_id,
        followup_decisions=tuple(decisions),
        followup_delivery_count=followup_delivery_count,
        sales_handoff_count=sales_handoff_count,
        suppression_count=suppression_count,
    )


def run_sintera_slice3_scenario(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    providers: Slice3ProviderBundle | None = None,
) -> Slice3ScenarioResult:
    providers = providers or build_sintera_slice3_provider_bundle()
    campaign = _load_sintera_campaign(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    discovery = discover_and_screen_sintera_slice3(
        organization_id=organization_id,
        campaign_id=campaign_id,
        providers=providers,
    )
    delivery = prepare_and_deliver_sintera_slice3(
        organization_id=organization_id,
        campaign_id=campaign_id,
        providers=providers,
    )
    scheduling = schedule_sintera_slice3_followups(
        organization_id=organization_id,
        campaign_id=campaign_id,
        providers=providers,
    )
    engagement = apply_events_and_followup_sintera_slice3(
        organization_id=organization_id,
        campaign_id=campaign_id,
        providers=providers,
    )

    journeys = ProspectJourney.objects.filter(campaign=campaign).order_by("normalized_account_key")
    branch_statuses = tuple(journeys.values_list("normalized_account_key", "status"))
    attempt_query = DeliveryAttempt.objects.filter(journey__campaign=campaign)
    initial_delivery_count = attempt_query.filter(
        id__in=delivery.initial_delivery_attempt_ids,
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    receipt_count = attempt_query.exclude(provider_receipt_ref="").count()
    expected_branches = {
        "sim-account-001": "SENT",
        "sim-account-002": "HANDOFF",
        "sim-account-003": "ENGAGED",
        "sim-account-004": "DO_NOT_CONTACT",
        "sim-account-005": "ENGAGED",
        "sim-account-006": "HANDOFF",
        "sim-account-007": "EXCLUDED",
        "sim-account-008": "REVIEW",
    }
    expected_decisions = {
        "sim-account-001": "SEND_FOLLOWUP",
        "sim-account-002": "CANCEL",
        "sim-account-003": "WAIT",
        "sim-account-004": "CANCEL",
        "sim-account-005": "WAIT",
        "sim-account-006": "CANCEL",
    }
    accepted = (
        discovery.journey_count == 8
        and scheduling.scheduled_count == 6
        and initial_delivery_count == 6
        and engagement.followup_delivery_count == 1
        and engagement.sales_handoff_count == 2
        and engagement.suppression_count == 1
        and receipt_count == 7
        and dict(branch_statuses) == expected_branches
        and dict(engagement.followup_decisions) == expected_decisions
        and providers.external_side_effect_count == 0
    )
    return Slice3ScenarioResult(
        campaign_id=campaign.id,
        accepted=accepted,
        blocker_code="",
        journey_ids=tuple(journeys.values_list("id", flat=True)),
        initial_delivery_attempt_ids=delivery.initial_delivery_attempt_ids,
        followup_delivery_attempt_id=engagement.followup_delivery_attempt_id,
        engagement_event_ids=engagement.engagement_event_ids,
        branch_statuses=branch_statuses,
        followup_decisions=engagement.followup_decisions,
        journey_count=journeys.count(),
        initial_delivery_count=initial_delivery_count,
        followup_delivery_count=engagement.followup_delivery_count,
        sales_handoff_count=engagement.sales_handoff_count,
        suppression_count=engagement.suppression_count,
        provider_receipt_count=receipt_count,
        external_side_effect_count=providers.external_side_effect_count,
    )
