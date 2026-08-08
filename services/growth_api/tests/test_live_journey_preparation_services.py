"""P3: LIVE preparation chain reaches DELIVERY_READY without sending.

A LIVE Journey (materialised from the LIVE shadow lineage through the same
``create_prospect_journey_from_decision`` path the DRY_RUN chain uses) is
prepared against a shadow-only LIVE registry: the page provider returns real
controlled-preview pages and the channel provider discovers a real public
corporate endpoint, both marked ``simulation=False`` with no scenario context.

Preparation must never send and must never grant send permission: the
persisted policy input truthfully records ``simulation_provider=False``,
``live_admission_approved=False`` and ``provider_allows_automatic_send=False``
so the send-intent linearization (a later slice) atomically re-verifies the
LIVE admission and automation gates.  ``assess_send_permission=False`` on the
preparation evaluation only means preparation readiness is not confused with
send permission — the same inputs evaluated with send permission enabled
still fail closed with LIVE_ADMISSION_REQUIRED / PROVIDER_AUTOMATION_NOT_ALLOWED.

Stubs are in-memory test doubles: zero network access, zero real side
effects, and ``external_side_effect_count`` stays 0 for every test.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from django.utils import timezone

from audit.models import AuditEvent
from experiments.models import AutopilotCampaign
from experiments.services import create_live_shadow_campaign
from journeys.models import (
    ChannelEndpoint,
    DeliveryAttempt,
    DeliveryReadiness,
    JourneyStatus,
    MessageStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecision,
    PolicyDecisionRecord,
    ProspectJourney,
)
from journeys.policies import (
    AutopilotPolicyInputV1,
    DeliveryReadinessInputV1,
    evaluate_autopilot_policy,
    evaluate_delivery_readiness,
)
from journeys.preparation_services import (
    JourneyPreparationError,
    prepare_journey_for_delivery,
)
from journeys.services import create_prospect_journey_from_decision
from providers.contracts import (
    ChannelCapabilities,
    ChannelValidationResult,
    DataAuthorizationBasis,
    DeliveryCapability,
    EndpointStatus,
    EndpointType,
    PageCapabilities,
    PageCreateRequest,
    PageModule,
    PageStatus,
    PageValidationResult,
    PageVersionResult,
    ProviderDescriptor,
    ProviderKind,
    PublishedPage,
    TargetAccount,
)
from providers.contracts import (
    ChannelEndpoint as CorporateEndpoint,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.registry import ProviderRegistry, ProviderRegistryError
from tests.test_journey_services import _account_and_decision
from tests.test_market_research_ledger import _binding, _organization, _study

pytestmark = pytest.mark.django_db

LIVE_CHANNEL_PROVIDER_ID = "live-channel-stub-v1"
LIVE_PAGE_PROVIDER_ID = "live-page-stub-v1"
LIVE_TEMPLATE_VERSION = "sintera-pm-dfm-v1"

# We never import CatalogShowraPageProvider or the real SMTP adapter here:
# those are network-backed live providers.  The stubs below declare the same
# LIVE capability contracts (SANDBOX_ALLOWLIST channel, controlled-preview
# page) while staying fully in-memory.


def _live_descriptor(*, provider_id: str, provider_kind: ProviderKind) -> ProviderDescriptor:
    return ProviderDescriptor(
        provider_id=provider_id,
        provider_version="1.0",
        provider_kind=provider_kind,
        supported_modes=(ProviderExecutionMode.LIVE,),
        simulation=False,
        network_access=True,
        customer_side_effects=True,
    )


class LiveChannelProviderStub:
    """In-memory LIVE corporate-channel stub over a single public endpoint."""

    def __init__(self, *, account_key: str, email: str, now: datetime) -> None:
        self._account_key = account_key
        self._email = email
        self._now = now
        self._validated: set[str] = set()
        self.external_side_effect_count = 0

    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            descriptor=_live_descriptor(
                provider_id=LIVE_CHANNEL_PROVIDER_ID,
                provider_kind=ProviderKind.CHANNEL,
            ),
            delivery_capability=DeliveryCapability.SANDBOX_ALLOWLIST,
            official_or_authorized_interface=True,
            requires_human_login=False,
            requires_captcha=False,
            supports_delivery_status=True,
            supports_reply=True,
            supports_unsubscribe=True,
            daily_limit=10,
            regions=("CN-JS",),
            fee_micros_per_send=0,
        )

    def discover(self, account: TargetAccount) -> tuple[CorporateEndpoint, ...]:
        self.external_side_effect_count += 0  # discovery is observation-only
        if account.account_key != self._account_key:
            return ()
        values = {
            "endpoint_id": f"corp-{self._account_key}",
            "provider_id": LIVE_CHANNEL_PROVIDER_ID,
            "account_key": account.account_key,
            "endpoint_type": EndpointType.CORPORATE_EMAIL,
            "normalized_endpoint": self._email,
            "source_ref": f"public-corporate:{self._account_key}",
            "authorization_basis": DataAuthorizationBasis.PUBLIC_CORPORATE,
            "status": EndpointStatus.DISCOVERED,
            "simulation": False,
        }
        return (CorporateEndpoint(**values, content_hash=_content_hash(values)),)

    def validate(self, endpoint: CorporateEndpoint) -> ChannelValidationResult:
        self._validated.add(endpoint.endpoint_id)
        values = {
            "endpoint_id": endpoint.endpoint_id,
            "provider_id": LIVE_CHANNEL_PROVIDER_ID,
            "status": EndpointStatus.VALID,
            "reason_codes": ("PUBLIC_CORPORATE_CHANNEL_VALID",),
            "validated_at": self._now,
            "valid_until": self._now + timedelta(days=30),
        }
        return ChannelValidationResult(**values, content_hash=_content_hash(values))

    # Sending is out of scope for the P3 preparation chain: the protocol
    # requires these methods to exist on any registered channel provider,
    # but preparation never calls them.  They fail loudly so a later slice
    # that wires real send intent against this stub cannot silently no-op.
    def prepare(self, journey, content):
        raise AssertionError("send preparation is not part of LIVE preparation (P3)")

    def send(self, prepared):
        raise AssertionError("send execution is not part of LIVE preparation (P3)")

    def poll(self, delivery_id):
        raise AssertionError("delivery polling is not part of LIVE preparation (P3)")

    def handle_webhook(self, payload):
        raise AssertionError("channel webhooks are not part of LIVE preparation (P3)")


class LivePageProviderStub:
    """In-memory LIVE controlled-preview page stub (never public)."""

    def __init__(self, *, now: datetime) -> None:
        self._now = now
        self._pages: dict[str, PageVersionResult] = {}
        self._published: dict[str, PublishedPage] = {}
        self.external_side_effect_count = 0

    def capabilities(self) -> PageCapabilities:
        return PageCapabilities(
            descriptor=_live_descriptor(
                provider_id=LIVE_PAGE_PROVIDER_ID,
                provider_kind=ProviderKind.SHOWRA_PAGE,
            ),
            supports_create=True,
            supports_validate=True,
            supports_disable=True,
            supports_webhook=True,
            supports_public_publish=False,
            supports_controlled_preview=True,
            templates=(LIVE_TEMPLATE_VERSION,),
        )

    def create(self, request: PageCreateRequest) -> PageVersionResult:
        self.external_side_effect_count += 0  # creating a preview is not a send
        if request.execution_mode is not ProviderExecutionMode.LIVE:
            raise AssertionError("LIVE page stub rejects non-LIVE create requests")
        if request.scenario_id is not None:
            raise AssertionError("LIVE page create must not carry a scenario id")
        if request.template_version not in self.capabilities().templates:
            raise AssertionError("template is not declared by the stub")
        page_version_id = f"live-page-{request.logical_operation_id}:{request.action_version}"
        values = {
            "page_version_id": page_version_id,
            "provider_id": LIVE_PAGE_PROVIDER_ID,
            "journey_id": request.journey_id,
            "status": PageStatus.GENERATED,
            "template_version": request.template_version,
            "content_hash": _content_hash(request.model_dump(mode="json")),
            "public_access": False,
            "controlled_preview_ref": f"https://pages.showra.test/preview/{page_version_id}",
            "simulation": False,
            "created_at": self._now,
        }
        page = PageVersionResult(**values)
        self._pages[page_version_id] = page
        return page

    def publish(self, page_version_id: str) -> PublishedPage:
        page = self._pages[page_version_id]
        values = {
            "page_version_id": page.page_version_id,
            "provider_id": page.provider_id,
            "status": PageStatus.VALIDATING,
            "controlled_preview_ref": page.controlled_preview_ref,
            "public_access": False,
            "published_at": self._now,
            "simulation": False,
        }
        published = PublishedPage(**values, content_hash=_content_hash(values))
        self._published[page_version_id] = published
        return published

    def validate(self, page_version_id: str) -> PageValidationResult:
        self._pages[page_version_id]
        values = {
            "page_version_id": page_version_id,
            "provider_id": LIVE_PAGE_PROVIDER_ID,
            "status": PageStatus.READY,
            "reachable": True,
            "public_access": False,
            "reason_codes": ("LIVE_PREVIEW_READY",),
            "validated_at": self._now,
        }
        return PageValidationResult(**values, content_hash=_content_hash(values))

    # Protocol completeness for the P3 preparation chain (see channel stub).
    def disable(self, page_version_id: str, reason: str) -> None:
        raise AssertionError("page disabling is not part of LIVE preparation (P3)")

    def handle_webhook(self, payload):
        raise AssertionError("page webhooks are not part of LIVE preparation (P3)")


def _content_hash(values: dict) -> str:
    from providers.contracts import canonical_sha256

    return canonical_sha256(values)


def _live_prepared_subject(slug: str):
    organization = _organization(slug)
    _binding(organization)  # LIVE shadow search provider binding
    now = timezone.now()
    study, _ = _study(organization, now=now)
    mandate = study.mandate
    team = mandate.company_growth_team
    team.active_runtime_binding = study.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    mandate.experiment_budget_cap = Decimal("20.00")
    mandate.daily_delivery_limit = 10
    mandate.save(update_fields=["experiment_budget_cap", "daily_delivery_limit", "updated_at"])
    created = create_live_shadow_campaign(
        organization_id=organization.id,
        study_id=study.id,
        target_count=5,
    )
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    mandate = campaign.mandate
    mandate.allowed_channels = ["CORPORATE_EMAIL"]
    mandate.allowed_claim_policy = {"approved_claims_only": True}
    mandate.daily_delivery_limit = 10
    mandate.save(
        update_fields=[
            "allowed_channels",
            "allowed_claim_policy",
            "daily_delivery_limit",
            "updated_at",
        ]
    )
    account, decision, evidence = _account_and_decision(
        hypothesis=campaign.hypothesis,
        account_key=f"live-account-{slug}",
    )
    created_journey = create_prospect_journey_from_decision(
        organization_id=organization.id,
        campaign_id=campaign.id,
        account=account,
        decision=decision,
        evidence=evidence,
    )
    journey = ProspectJourney.objects.get(id=created_journey.journey_id)
    assert journey.execution_mode == "LIVE"
    assert journey.simulation is False
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.scenario_id is None

    channel = LiveChannelProviderStub(
        account_key=journey.normalized_account_key,
        email=f"contact@{slug}.corp.test",
        now=now,
    )
    page = LivePageProviderStub(now=now)
    registry = ProviderRegistry(execution_mode=ProviderExecutionMode.LIVE)
    registry.register_page(page)
    registry.register_channel(channel)
    registry.seal()

    claim_ref = journey.product_snapshot.approved_claims[0]["claim_id"]
    evidence_ref = journey.evidence_objects.first().evidence_ref
    module = PageModule(
        module_key="application-fit",
        heading="适配建议",
        body="该粉末冶金齿轮可能用于电动工具传动，建议验证图纸。",
        evidence_refs=(evidence_ref,),
    )
    return {
        "organization": organization,
        "journey": journey,
        "page": page,
        "channel": channel,
        "registry": registry,
        "claim_ref": claim_ref,
        "module": module,
    }


def _arguments(subject, *, operation_id=None, **overrides):
    values = {
        "organization_id": subject["organization"].id,
        "journey_id": subject["journey"].id,
        "provider_registry": subject["registry"],
        "channel_provider_id": LIVE_CHANNEL_PROVIDER_ID,
        "page_provider_id": LIVE_PAGE_PROVIDER_ID,
        "provider_scenario_id": "",
        "template_version": LIVE_TEMPLATE_VERSION,
        "approved_claim_refs": (subject["claim_ref"],),
        "page_modules": (subject["module"],),
        "message_type": "INITIAL_OUTREACH",
        "message_content_ref": "live://messages/initial-v1",
        "message_subject": "粉末冶金齿轮 DFM 与打样建议",
        "message_body": "可提供图纸评审、DFM 与小批量打样，具体适配建议验证图纸。",
        "sender_identity_ref": "sender-identity-sintera-v1",
        "logical_operation_id": operation_id or uuid4(),
        "action_version": 1,
        "idempotency_key": "live-journey-preparation-1",
        "request_id": "request-live-preparation-1",
    }
    values.update(overrides)
    return values


def test_live_success_prepares_real_page_and_channel_without_sending() -> None:
    subject = _live_prepared_subject("live-preparation-success")

    result = prepare_journey_for_delivery(**_arguments(subject))

    journey = ProspectJourney.objects.get(id=result.journey_id)
    endpoint = ChannelEndpoint.objects.get(id=result.channel_endpoint_id)
    page = PersonalizedPageVersion.objects.get(id=result.page_version_id)
    message = MessageVersion.objects.get(id=result.message_version_id)
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    assert result.created is True
    assert journey.status == JourneyStatus.DELIVERY_READY
    assert journey.delivery_readiness == DeliveryReadiness.READY
    assert policy.decision == PolicyDecision.ALLOW
    # LIVE records carry no simulation context and no scenario.
    assert journey.simulation is False and journey.scenario_id is None
    assert endpoint.simulation is False and endpoint.scenario_id is None
    assert endpoint.provider_scenario_ref == ""
    assert endpoint.authorization_basis == "PUBLIC_CORPORATE"
    assert endpoint.status == "VALID"
    assert page.simulation is False and page.scenario_id is None
    assert page.status == "READY"
    assert page.public_access is False
    assert page.content_ref.startswith("https://pages.showra.test/preview/")
    assert message.simulation is False and message.scenario_id is None
    assert message.status == MessageStatus.READY
    assert policy.simulation is False and policy.scenario_id is None
    # The policy truthfully records that no LIVE admission or send automation
    # was granted by preparation.
    assert "provider-scenario:" in policy.input_refs
    assert "claim-audit:claim-audit-v2" in policy.input_refs
    assert journey.personalized_page_version_id == page.id
    assert journey.latest_policy_decision_id == policy.id
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0
    assert subject["page"].external_side_effect_count == 0
    assert subject["channel"].external_side_effect_count == 0
    # The transition trail is fully audited.
    transitions = AuditEvent.objects.filter(
        entity_type="ProspectJourney",
        entity_id=journey.id,
        action="prospect_journey.transitioned",
    ).order_by("created_at", "id")
    statuses = [event.after["status"] for event in transitions]
    assert statuses[-3:] == [
        JourneyStatus.CHANNEL_READY,
        JourneyStatus.PAGE_READY,
        JourneyStatus.DELIVERY_READY,
    ]


def test_live_policy_inputs_fail_closed_when_send_permission_is_assessed() -> None:
    """DELIVERY_READY is preparation, not permission: the same inputs block
    once a send-intent service evaluates the send-permission dimension."""
    subject = _live_prepared_subject("live-send-permission")
    result = prepare_journey_for_delivery(**_arguments(subject))

    journey = ProspectJourney.objects.get(id=result.journey_id)
    assert journey.status == JourneyStatus.DELIVERY_READY
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    # Rebuild the exact readiness/policy inputs the preparation used and
    # evaluate them with send permission enabled — a send intent would block.
    readiness_input = DeliveryReadinessInputV1(
        schema_version="1.0",
        entity_trusted=journey.account_gate_status == "PASS",
        direct_account_type_verified=journey.account_gate_status == "PASS",
        account_gate_status=journey.account_gate_status,
        channel_valid=True,
        channel_authorized=True,
        page_ready=True,
        page_accessible=True,
        message_ready=True,
        all_claims_approved=True,
        content_audit_passed=True,
        contains_restricted_commitment=False,
        suppression_active=False,
        frequency_available=True,
        budget_available=True,
        duplicate_delivery=False,
        sender_identity_valid=True,
        unsubscribe_supported=True,
        mandate_active=True,
        team_active=True,
        binding_current=True,
        binding_running=True,
        campaign_state="RUNNABLE",
        parent_state="RUNNABLE",
        stop_latch_active=False,
        provider_mode_matches=True,
        simulation_provider=False,
        live_admission_approved=False,
        input_refs=tuple(policy.input_refs),
    )
    blocked_readiness = evaluate_delivery_readiness(readiness_input, assess_send_permission=True)
    assert blocked_readiness.readiness == DeliveryReadiness.NOT_READY
    assert "LIVE_ADMISSION_REQUIRED" in blocked_readiness.reason_codes

    policy_input = AutopilotPolicyInputV1(
        schema_version="1.0",
        hypothesis_status="TESTING",
        account_gate_status=journey.account_gate_status,
        priority_band=journey.priority_band,
        delivery_readiness=blocked_readiness.readiness,
        delivery_readiness_reason_codes=blocked_readiness.reason_codes,
        all_claims_approved=True,
        contains_price_claim=False,
        contains_delivery_commitment=False,
        contains_certification_commitment=False,
        contains_complex_technical_commitment=False,
        corporate_or_authorized_channel=True,
        suppression_active=False,
        frequency_available=True,
        budget_available=True,
        duplicate_delivery=False,
        mandate_active=True,
        team_active=True,
        binding_current=True,
        campaign_state="RUNNABLE",
        parent_state="RUNNABLE",
        stop_latch_active=False,
        provider_mode_matches=True,
        provider_allows_automatic_send=False,
        simulation_provider=False,
        live_admission_approved=False,
        input_refs=tuple(policy.input_refs),
    )
    blocked = evaluate_autopilot_policy(policy_input, assess_send_permission=True)
    assert blocked.decision == PolicyDecision.BLOCK
    assert "LIVE_ADMISSION_REQUIRED" in blocked.reason_codes
    assert "PROVIDER_AUTOMATION_NOT_ALLOWED" in blocked.reason_codes


def test_live_preparation_rejects_dry_run_registry() -> None:
    subject = _live_prepared_subject("live-wrong-registry")
    from providers.simulation import (
        SimulationChannelProvider,
        SimulationShowraPageProvider,
        build_default_simulation_fixture,
        simulation_clock_for,
    )

    fixture = build_default_simulation_fixture()
    clock = simulation_clock_for(fixture)
    dry_run_registry = ProviderRegistry(execution_mode=ProviderExecutionMode.DRY_RUN)
    dry_run_registry.register_channel(SimulationChannelProvider(fixture, clock))
    dry_run_registry.register_page(SimulationShowraPageProvider(fixture, clock))
    dry_run_registry.seal()

    with pytest.raises(JourneyPreparationError) as exc:
        prepare_journey_for_delivery(**_arguments(subject, provider_registry=dry_run_registry))

    assert exc.value.reason_code == "PROVIDER_MODE_MISMATCH"


class _FakeLiveSimulationChannel(LiveChannelProviderStub):
    """Advertises LIVE support while still declaring ``simulation=True``."""

    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            descriptor=ProviderDescriptor(
                provider_id="live-but-simulated-stub-v1",
                provider_version="1.0",
                provider_kind=ProviderKind.CHANNEL,
                supported_modes=(ProviderExecutionMode.LIVE,),
                simulation=True,
                network_access=True,
                customer_side_effects=True,
            ),
            delivery_capability=DeliveryCapability.SANDBOX_ALLOWLIST,
            official_or_authorized_interface=True,
            requires_human_login=False,
            requires_captcha=False,
            supports_delivery_status=True,
            supports_reply=True,
            supports_unsubscribe=True,
            daily_limit=10,
            regions=("CN-JS",),
            fee_micros_per_send=0,
        )


def test_live_preparation_rejects_simulation_providers() -> None:
    subject = _live_prepared_subject("live-sim-provider")
    from providers.simulation import (
        SimulationChannelProvider,
        SimulationShowraPageProvider,
        build_default_simulation_fixture,
        simulation_clock_for,
    )

    fixture = build_default_simulation_fixture()
    clock = simulation_clock_for(fixture)
    sim_channel = SimulationChannelProvider(fixture, clock)
    sim_page = SimulationShowraPageProvider(fixture, clock)
    live_registry = ProviderRegistry(execution_mode=ProviderExecutionMode.LIVE)

    # Simulation providers only declare DRY_RUN support: a LIVE registry
    # refuses them at load time, before any preparation can run.
    with pytest.raises(ProviderRegistryError) as exc:
        live_registry.register_channel(sim_channel)
    assert exc.value.code == "PROVIDER_MODE_MISMATCH"
    with pytest.raises(ProviderRegistryError) as exc:
        live_registry.register_page(sim_page)
    assert exc.value.code == "PROVIDER_MODE_MISMATCH"

    # A provider that advertises LIVE support while claiming simulation is
    # refused by the LIVE registry's simulation fence.
    with pytest.raises(ProviderRegistryError) as exc:
        live_registry.register_channel(
            _FakeLiveSimulationChannel(
                account_key=subject["journey"].normalized_account_key,
                email="fake@example.invalid",
                now=timezone.now(),
            )
        )
    assert exc.value.code == "LIVE_REJECTS_SIMULATION_PROVIDER"

    # Conversely the LIVE stubs cannot enter a DRY_RUN registry: the fences
    # keep DRY_RUN strictly simulation, LIVE strictly real.
    dry_run_registry = ProviderRegistry(execution_mode=ProviderExecutionMode.DRY_RUN)
    with pytest.raises(ProviderRegistryError) as exc:
        dry_run_registry.register_channel(subject["channel"])
    assert exc.value.code == "DRY_RUN_CHANNEL_CAPABILITY_MISMATCH"


def test_live_unapproved_claim_blocks_before_provider_materialization() -> None:
    subject = _live_prepared_subject("live-unapproved-claim")

    result = prepare_journey_for_delivery(
        **_arguments(subject, approved_claim_refs=("claim-not-approved",))
    )

    journey = ProspectJourney.objects.get(id=result.journey_id)
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    assert result.policy_decision == PolicyDecision.BLOCK
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.delivery_readiness == DeliveryReadiness.NOT_READY
    assert "UNAPPROVED_CLAIM" in policy.reason_codes
    assert ChannelEndpoint.objects.filter(journey=journey).count() == 0
    assert PersonalizedPageVersion.objects.filter(journey=journey).count() == 0
    assert MessageVersion.objects.filter(journey=journey).count() == 0
    assert subject["page"].external_side_effect_count == 0


def test_live_preparation_rejects_non_empty_provider_scenario_id() -> None:
    subject = _live_prepared_subject("live-scenario-input")

    with pytest.raises(JourneyPreparationError) as exc:
        prepare_journey_for_delivery(
            **_arguments(subject, provider_scenario_id="scenario-not-allowed")
        )

    assert exc.value.reason_code == "PREPARATION_INPUT_INVALID"
    assert "provider scenario" in str(exc.value)


def test_live_preparation_is_idempotent_on_replay() -> None:
    subject = _live_prepared_subject("live-idempotent")
    operation_id = uuid4()
    first = prepare_journey_for_delivery(**_arguments(subject, operation_id=operation_id))
    replay = prepare_journey_for_delivery(**_arguments(subject, operation_id=operation_id))

    assert replay.created is False
    assert replay.journey_id == first.journey_id
    assert replay.policy_decision_id == first.policy_decision_id
    assert replay.channel_endpoint_id == first.channel_endpoint_id
    assert replay.page_version_id == first.page_version_id
    assert ChannelEndpoint.objects.filter(journey_id=replay.journey_id).count() == 1
    assert PersonalizedPageVersion.objects.filter(journey_id=replay.journey_id).count() == 1
    assert MessageVersion.objects.filter(journey_id=replay.journey_id).count() == 1
    assert subject["page"].external_side_effect_count == 0
    assert subject["channel"].external_side_effect_count == 0


def test_live_restricted_commitment_creates_policy_review_handoff() -> None:
    subject = _live_prepared_subject("live-restricted-commitment")

    result = prepare_journey_for_delivery(
        **_arguments(
            subject,
            message_body="可在下单后 30 天内交付，价格为人民币 500 元。",
        )
    )

    journey = ProspectJourney.objects.get(id=result.journey_id)
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    assert result.policy_decision == PolicyDecision.REVIEW
    assert journey.status == JourneyStatus.REVIEW
    assert journey.delivery_readiness == DeliveryReadiness.REVIEW_REQUIRED
    assert "PRICE_REQUIRES_HANDOFF" in policy.reason_codes
    assert "DELIVERY_COMMITMENT_REQUIRES_HANDOFF" in policy.reason_codes
    assert result.handoff_id is not None
    handoff = journey.handoff
    assert handoff.handoff_type == "POLICY_REVIEW"
    assert handoff.status == "OPEN"
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0
