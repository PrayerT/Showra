from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from experiments.models import MarketExperiment
from journeys.delivery_services import (
    AUTHORIZATION_FENCE_VERSION,
    DeliveryApplicationError,
    _validate_resend_authorization_fence,
    prepare_delivery_attempt,
    recover_delivery_attempt,
    submit_delivery_attempt,
)
from journeys.engagement_services import (
    FollowupDecision,
    execute_due_followup_decision,
    finalize_followup_delivery,
    schedule_initial_followup,
)
from journeys.models import (
    AutomationStopLatch,
    BudgetReservation,
    ChannelEndpoint,
    ContactKind,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    DeliveryReadiness,
    FollowupStatus,
    FrequencyReservation,
    JourneyStatus,
    MessageStatus,
    MessageVersion,
    PageStatus,
    PersonalizedPageVersion,
    PolicyDecision,
    PolicyDecisionRecord,
    PolicyRecordStatus,
    ProspectJourney,
    ReservationStatus,
    StopReason,
    SuppressionEntry,
    SuppressionPermanence,
    SuppressionStatus,
)
from journeys.preparation_services import (
    CLAIM_AUDIT_PASS_REASON_CODES,
    CLAIM_AUDIT_VERSION,
    prepare_followup_for_delivery,
)
from journeys.services import (
    create_prospect_journey_from_decision,
    transition_prospect_journey,
)
from providers.contracts import DeliveryResult, DeliveryStatusCode, ExecutionMode, canonical_sha256
from providers.registry import ProviderRegistry
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
    SimulationChannelProvider,
    build_default_simulation_fixture,
    simulation_clock_for,
)
from team_runtime.models import RuntimeDesiredState
from tests.test_journey_services import _account_and_decision, _campaign_graph

pytestmark = pytest.mark.django_db

HASH_B = "sha256:" + ("b" * 64)
HASH_C = "sha256:" + ("c" * 64)
SENDER_IDENTITY = "simulation-sender-v1"
CHANNEL_PROVIDER_BINDING = f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"


class FeeSimulationChannelProvider(SimulationChannelProvider):
    def capabilities(self):
        return super().capabilities().model_copy(update={"fee_micros_per_send": 100_000_000})


class RaiseAfterAcceptChannelProvider(SimulationChannelProvider):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.raise_once = True

    def send(self, prepared):
        result = super().send(prepared)
        if self.raise_once:
            self.raise_once = False
            raise TimeoutError("simulated crash after provider accepted the idempotency key")
        return result


class UnknownThenPollChannelProvider(SimulationChannelProvider):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.send_count = 0
        self.poll_count = 0

    def send(self, prepared):
        self.send_count += 1
        accepted = super().send(prepared)
        values = accepted.model_dump(mode="python", exclude={"content_hash"})
        values["status"] = DeliveryStatusCode.UNKNOWN
        return DeliveryResult(**values, content_hash=canonical_sha256(values))

    def poll(self, delivery_id):
        self.poll_count += 1
        return super().poll(delivery_id)


def _registry(provider: SimulationChannelProvider) -> ProviderRegistry:
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)
    registry.register_channel(provider)
    registry.seal()
    return registry


def _provider_for_graph(graph, *, provider_class=SimulationChannelProvider):
    fixture = build_default_simulation_fixture()
    provider = provider_class(fixture, simulation_clock_for(fixture))
    return fixture, provider, _registry(provider)


def _advance(journey, target: JourneyStatus, reason_code: str):
    journey = transition_prospect_journey(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        expected_version=journey.version,
        target_status=target,
        reason_code=reason_code,
    )
    journey.refresh_from_db()
    return journey


def _ready_journey(
    *,
    graph,
    hypothesis,
    campaign_id,
    fixture,
    provider,
    account_index: int,
):
    account_key = f"sim-account-{account_index + 1:03d}"
    account, decision, evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key=account_key,
    )
    fixture_account = fixture.accounts[account_index].account
    account = account.model_copy(update={"legal_name": fixture_account.legal_name})
    created = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=account,
        decision=decision,
        evidence=evidence,
    )
    journey = ProspectJourney.objects.get(id=created.journey_id)

    provider_endpoint = fixture.accounts[account_index].endpoint
    validation = provider.validate(provider_endpoint)
    endpoint = ChannelEndpoint.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=True,
        scenario_id=journey.scenario_id,
        journey=journey,
        provider_binding_version=CHANNEL_PROVIDER_BINDING,
        provider_scenario_ref=fixture.scenario_id,
        provider_endpoint_ref=provider_endpoint.endpoint_id,
        endpoint_type=provider_endpoint.endpoint_type.value,
        normalized_endpoint=provider_endpoint.normalized_endpoint,
        source_ref=provider_endpoint.source_ref,
        authorization_basis=provider_endpoint.authorization_basis.value,
        validation_version="simulation-channel-validation-v1",
        status=validation.status.value,
        reason_codes=list(validation.reason_codes),
        validated_at=validation.validated_at,
        valid_until=validation.valid_until,
        content_hash=provider_endpoint.content_hash,
    )
    journey = _advance(journey, JourneyStatus.CHANNEL_READY, "SIMULATION_CHANNEL_VALID")

    claim_ref = journey.product_snapshot.approved_claims[0]["claim_id"]
    page = PersonalizedPageVersion.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=True,
        scenario_id=journey.scenario_id,
        journey=journey,
        campaign_id=journey.campaign_id,
        product_snapshot_id=journey.product_snapshot_id,
        version=1,
        provider_binding_version=(f"{SIMULATION_PAGE_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"),
        provider_page_version_ref=f"sim-page-{account_index + 1:03d}",
        template_version="sintera-pm-dfm-v1",
        approved_claim_refs=[claim_ref],
        content_ref=f"simulation://page/{account_key}",
        content_hash=HASH_B,
        public_access=False,
        token_digest=f"simulation-token-{account_index + 1:03d}",
        status=PageStatus.READY,
        ready_at=timezone.now(),
        expires_at=timezone.now() + timedelta(days=30),
    )
    journey.personalized_page_version = page
    journey.version += 1
    journey.save(update_fields=["personalized_page_version", "version", "updated_at"])
    journey = _advance(journey, JourneyStatus.PAGE_READY, "SIMULATION_PAGE_READY")

    message = MessageVersion.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=True,
        scenario_id=journey.scenario_id,
        journey=journey,
        page_version=page,
        version=1,
        message_type="INITIAL_OUTREACH",
        content_ref=f"simulation://message/{account_key}",
        content_hash=HASH_C,
        approved_claim_refs=[claim_ref],
        claim_audit_version=CLAIM_AUDIT_VERSION,
        audit_reason_codes=list(CLAIM_AUDIT_PASS_REASON_CODES),
        status=MessageStatus.READY,
        audited_at=timezone.now(),
    )
    policy = PolicyDecisionRecord.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=True,
        scenario_id=journey.scenario_id,
        journey=journey,
        decision=PolicyDecision.ALLOW,
        input_refs=[str(endpoint.id), str(page.id), str(message.id)],
        input_hash=canonical_sha256({"journey_id": str(journey.id), "message_id": str(message.id)}),
        rule_bundle_version="autopilot-policy-v1",
        reason_codes=["AUTOPILOT_POLICY_ALLOW"],
        status=PolicyRecordStatus.ACTIVE,
        valid_until=timezone.now() + timedelta(days=7),
    )
    journey.latest_policy_decision = policy
    journey.delivery_readiness = DeliveryReadiness.READY
    journey.version += 1
    journey.save(
        update_fields=["latest_policy_decision", "delivery_readiness", "version", "updated_at"]
    )
    journey = _advance(journey, JourneyStatus.DELIVERY_READY, "DELIVERY_POLICY_ALLOW")
    return journey, endpoint, message


def _single_ready(slug: str, *, provider_class=SimulationChannelProvider):
    graph, hypothesis, campaign_id = _campaign_graph(slug)
    fixture, provider, registry = _provider_for_graph(graph, provider_class=provider_class)
    journey, endpoint, message = _ready_journey(
        graph=graph,
        hypothesis=hypothesis,
        campaign_id=campaign_id,
        fixture=fixture,
        provider=provider,
        account_index=0,
    )
    return graph, provider, registry, journey, endpoint, message


def _prepare(registry, journey, endpoint, message, *, operation_id=None, key="delivery-001"):
    return prepare_delivery_attempt(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        channel_endpoint_id=endpoint.id,
        message_version_id=message.id,
        logical_operation_id=operation_id or uuid4(),
        action_version=1,
        idempotency_key=key,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=CHANNEL_PROVIDER_BINDING,
        sender_identity_ref=SENDER_IDENTITY,
        provider_registry=registry,
        prepared_at=journey.scenario.clock_origin,
    )


def _submit(registry, journey, attempt_id):
    return submit_delivery_attempt(
        organization_id=journey.organization_id,
        attempt_id=attempt_id,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=CHANNEL_PROVIDER_BINDING,
        sender_identity_ref=SENDER_IDENTITY,
        provider_registry=registry,
        submitted_at=journey.scenario.clock_origin,
    )


def test_prepare_submit_and_replay_have_one_logical_provider_delivery() -> None:
    _graph, provider, registry, journey, endpoint, message = _single_ready("delivery-happy")
    operation_id = uuid4()
    prepared = _prepare(
        registry,
        journey,
        endpoint,
        message,
        operation_id=operation_id,
    )
    replayed_prepare = _prepare(
        registry,
        journey,
        endpoint,
        message,
        operation_id=operation_id,
    )
    submitted = _submit(registry, journey, prepared.attempt_id)
    replayed_submit = _submit(registry, journey, prepared.attempt_id)
    replayed_prepare_after_completion = _prepare(
        registry,
        journey,
        endpoint,
        message,
        operation_id=operation_id,
    )

    assert prepared.created is True
    assert replayed_prepare.created is False
    assert replayed_prepare.attempt_id == prepared.attempt_id
    assert submitted.status == DeliveryAttemptStatus.DELIVERED
    assert replayed_submit.status == DeliveryAttemptStatus.DELIVERED
    assert replayed_prepare_after_completion.attempt_id == prepared.attempt_id
    assert replayed_prepare_after_completion.created is False
    assert submitted.authorization_fence.startswith("sha256:")
    assert len(provider.delivery_ledger()) == 1
    assert provider.external_side_effect_count == 0
    budget = BudgetReservation.objects.get(logical_operation_id=operation_id)
    frequency = FrequencyReservation.objects.get(logical_operation_id=operation_id)
    assert budget.status == ReservationStatus.COMMITTED
    assert frequency.status == ReservationStatus.COMMITTED
    assert budget.delivery_attempt_id == prepared.attempt_id
    assert frequency.delivery_attempt_id == prepared.attempt_id
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    assert attempt.authorization_fence_version == 2
    assert attempt.authorization_fence_document["schema_version"] == (
        "showra.growth.delivery-authorization-fence.v2"
    )
    assert attempt.authorization_fence_document["attempt_id"] == str(attempt.id)
    assert attempt.authorization_fence_document["current_product_snapshot"]["reason_code"] == (
        "DRY_RUN_FROZEN_SNAPSHOT"
    )
    assert canonical_sha256(attempt.authorization_fence_document) == attempt.authorization_fence
    provider_receipt = provider.delivery_ledger()[0]
    assert attempt.provider_receipt_hash == provider_receipt.content_hash
    assert attempt.completed_at == provider_receipt.accepted_at
    assert attempt.budget_reservation.id == budget.id
    assert attempt.frequency_reservation.id == frequency.id
    journey.refresh_from_db()
    assert journey.status == JourneyStatus.SENT
    assert journey.latest_delivery_attempt_id == prepared.attempt_id


def test_prepared_attempt_rehydrates_endpoint_validation_on_a_fresh_worker() -> None:
    graph, _provider, registry, journey, endpoint, message = _single_ready(
        "delivery-fresh-worker-rehydration"
    )
    prepared = _prepare(registry, journey, endpoint, message)

    _fixture, fresh_provider, fresh_registry = _provider_for_graph(graph)
    delivered = _submit(fresh_registry, journey, prepared.attempt_id)

    assert delivered.status == DeliveryAttemptStatus.DELIVERED
    assert len(fresh_provider.delivery_ledger()) == 1
    assert fresh_provider.external_side_effect_count == 0


def test_operation_and_idempotency_key_conflicts_fail_closed() -> None:
    _graph, _provider, registry, journey, endpoint, message = _single_ready("delivery-key")
    operation_id = uuid4()
    _prepare(registry, journey, endpoint, message, operation_id=operation_id, key="stable-key")

    with pytest.raises(DeliveryApplicationError, match="DELIVERY_OPERATION_KEY_REUSED"):
        _prepare(registry, journey, endpoint, message, operation_id=operation_id, key="other-key")
    with pytest.raises(DeliveryApplicationError, match="DELIVERY_IDEMPOTENCY_KEY_REUSED"):
        _prepare(registry, journey, endpoint, message, operation_id=uuid4(), key="stable-key")

    assert DeliveryAttempt.objects.count() == 1


def test_stale_runtime_fence_blocks_before_reservation_or_provider_send() -> None:
    graph, provider, registry, journey, endpoint, message = _single_ready("delivery-stale")
    prepared = _prepare(registry, journey, endpoint, message)
    graph["team_run"].runtime_binding.__class__.objects.filter(
        id=journey.runtime_binding_id
    ).update(generation=2)

    with pytest.raises(DeliveryApplicationError, match="RUNTIME_BINDING_FENCE_MISMATCH"):
        _submit(registry, journey, prepared.attempt_id)

    assert not BudgetReservation.objects.exists()
    assert not FrequencyReservation.objects.exists()
    assert provider.delivery_ledger() == ()
    assert DeliveryAttempt.objects.get(id=prepared.attempt_id).status == (
        DeliveryAttemptStatus.PREPARED
    )


@pytest.mark.parametrize("safety_gate", ["suppression", "stop_latch"])
def test_suppression_and_stop_latch_win_at_the_submission_linearization_point(
    safety_gate: str,
) -> None:
    _graph, provider, registry, journey, endpoint, message = _single_ready(
        f"delivery-{safety_gate}"
    )
    prepared = _prepare(registry, journey, endpoint, message)
    event_id = uuid4()
    if safety_gate == "suppression":
        SuppressionEntry.objects.create(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=True,
            scenario_id=journey.scenario_id,
            normalized_account_key=journey.normalized_account_key,
            channel_scope=endpoint.endpoint_type,
            source_event_id=event_id,
            reason_code="SIMULATION_UNSUBSCRIBE",
            permanence=SuppressionPermanence.PERMANENT,
            status=SuppressionStatus.ACTIVE,
        )
        expected = "SUPPRESSION_ACTIVE"
    else:
        AutomationStopLatch.objects.create(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=True,
            scenario_id=journey.scenario_id,
            journey=journey,
            normalized_account_key=journey.normalized_account_key,
            source_event_id=event_id,
            reason=StopReason.UNSUBSCRIBE,
            latched_at=timezone.now(),
        )
        expected = "AUTOMATION_STOP_LATCH_ACTIVE"

    with pytest.raises(DeliveryApplicationError, match=expected):
        _submit(registry, journey, prepared.attempt_id)

    assert provider.delivery_ledger() == ()
    assert not BudgetReservation.objects.exists()
    assert not FrequencyReservation.objects.filter(
        logical_operation_id=prepared.logical_operation_id
    ).exists()


def test_budget_is_checked_before_any_reservation_or_provider_send() -> None:
    _graph, provider, registry, journey, endpoint, message = _single_ready(
        "delivery-budget",
        provider_class=FeeSimulationChannelProvider,
    )
    prepared = _prepare(registry, journey, endpoint, message)
    with pytest.raises(DeliveryApplicationError, match="CAMPAIGN_BUDGET_EXHAUSTED"):
        _submit(registry, journey, prepared.attempt_id)
    assert not BudgetReservation.objects.exists()
    assert provider.delivery_ledger() == ()


def test_account_channel_frequency_is_checked_before_atomic_reservations() -> None:
    graph, provider, registry, journey, endpoint, message = _single_ready("delivery-frequency")
    prepared = _prepare(registry, journey, endpoint, message)
    prepared_attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    blocker_attempt = DeliveryAttempt.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        journey=journey,
        runtime_binding_id=prepared_attempt.runtime_binding_id,
        activation_epoch=prepared_attempt.activation_epoch,
        binding_generation=prepared_attempt.binding_generation,
        channel_endpoint=endpoint,
        message_version=message,
        policy_decision_id=prepared_attempt.policy_decision_id,
        provider_binding_version=prepared_attempt.provider_binding_version,
        logical_operation_id=uuid4(),
        action_version=1,
        idempotency_key="existing-frequency-reservation",
        prepared_delivery_ref="simulation://prepared/existing-frequency-reservation",
        status=DeliveryAttemptStatus.PREPARED,
        prepared_at=timezone.now(),
    )
    FrequencyReservation.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=True,
        scenario_id=journey.scenario_id,
        delivery_attempt=blocker_attempt,
        campaign_id=journey.campaign_id,
        journey=journey,
        logical_operation_id=blocker_attempt.logical_operation_id,
        normalized_account_key=journey.normalized_account_key,
        channel_scope=endpoint.endpoint_type,
        contact_kind=ContactKind.INITIAL,
        bucket_date=timezone.localdate(),
        status=ReservationStatus.COMMITTED,
        reserved_at=timezone.now(),
        committed_at=timezone.now(),
    )
    with pytest.raises(DeliveryApplicationError, match="ACCOUNT_ALREADY_CONTACTED"):
        _submit(registry, journey, prepared.attempt_id)
    assert not BudgetReservation.objects.filter(
        logical_operation_id=prepared.logical_operation_id
    ).exists()
    assert provider.delivery_ledger() == ()


def test_reservation_models_reject_attempt_operation_mismatch() -> None:
    _graph, _provider, registry, journey, endpoint, message = _single_ready(
        "delivery-reservation-lineage"
    )
    prepared = _prepare(registry, journey, endpoint, message)
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)

    budget = BudgetReservation(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        delivery_attempt=attempt,
        mandate_id=journey.mandate_id,
        campaign_id=journey.campaign_id,
        journey=journey,
        logical_operation_id=uuid4(),
        amount=0,
        currency="CNY",
        reserved_at=timezone.now(),
    )
    with pytest.raises(ValidationError, match="must match its DeliveryAttempt"):
        budget.full_clean()

    frequency = FrequencyReservation(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        delivery_attempt=attempt,
        campaign_id=journey.campaign_id,
        journey=journey,
        logical_operation_id=uuid4(),
        normalized_account_key=journey.normalized_account_key,
        channel_scope=endpoint.endpoint_type,
        contact_kind=ContactKind.INITIAL,
        bucket_date=timezone.localdate(),
        reserved_at=timezone.now(),
    )
    with pytest.raises(ValidationError, match="must match its DeliveryAttempt"):
        frequency.full_clean()


def test_send_exception_becomes_unknown_and_exact_recovery_does_not_duplicate_provider_ledger():
    _graph, provider, registry, journey, endpoint, message = _single_ready(
        "delivery-recovery",
        provider_class=RaiseAfterAcceptChannelProvider,
    )
    prepared = _prepare(registry, journey, endpoint, message)
    unknown = _submit(registry, journey, prepared.attempt_id)
    assert unknown.status == DeliveryAttemptStatus.UNKNOWN
    assert unknown.provider_delivery_ref == ""
    assert len(provider.delivery_ledger()) == 1
    assert (
        BudgetReservation.objects.get(logical_operation_id=prepared.logical_operation_id).status
        == ReservationStatus.RESERVED
    )

    recovered = recover_delivery_attempt(
        organization_id=journey.organization_id,
        attempt_id=prepared.attempt_id,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=CHANNEL_PROVIDER_BINDING,
        sender_identity_ref=SENDER_IDENTITY,
        provider_registry=registry,
        recovered_at=journey.scenario.clock_origin,
    )
    assert recovered.status == DeliveryAttemptStatus.DELIVERED
    assert recovered.attempt_count == 2
    assert len(provider.delivery_ledger()) == 1
    assert provider.external_side_effect_count == 0
    assert BudgetReservation.objects.get(delivery_attempt_id=prepared.attempt_id).status == (
        ReservationStatus.COMMITTED
    )
    assert (
        FrequencyReservation.objects.get(delivery_attempt_id=prepared.attempt_id).status
        == ReservationStatus.COMMITTED
    )
    assert BudgetReservation.objects.count() == 1
    assert FrequencyReservation.objects.count() == 1


def test_known_provider_reference_recovery_is_poll_only() -> None:
    _graph, provider, registry, journey, endpoint, message = _single_ready(
        "delivery-poll-only",
        provider_class=UnknownThenPollChannelProvider,
    )
    prepared = _prepare(registry, journey, endpoint, message)
    unknown = _submit(registry, journey, prepared.attempt_id)
    assert unknown.status == DeliveryAttemptStatus.UNKNOWN
    assert unknown.provider_delivery_ref
    assert provider.send_count == 1

    recovered = recover_delivery_attempt(
        organization_id=journey.organization_id,
        attempt_id=prepared.attempt_id,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=CHANNEL_PROVIDER_BINDING,
        sender_identity_ref=SENDER_IDENTITY,
        provider_registry=registry,
        recovered_at=journey.scenario.clock_origin,
    )
    assert recovered.status == DeliveryAttemptStatus.DELIVERED
    assert provider.send_count == 1
    assert provider.poll_count == 1
    assert len(provider.delivery_ledger()) == 1
    recovered_attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    poll_receipt = provider.poll(recovered.provider_delivery_ref)
    assert recovered_attempt.provider_receipt_hash == poll_receipt.content_hash
    assert recovered_attempt.completed_at == poll_receipt.checked_at


def test_legacy_submitted_attempt_without_fence_document_cannot_be_resent() -> None:
    # 0013 起 authorization fence 提交后不可变（DB 触发器拒绝任何 fence 字段
    # UPDATE），"已提交但无 fence 文档" 的 legacy 行在 PostgreSQL 上无法
    # 持久化。legacy 防御是服务层纵深：正常提交必须持有完整 fence v2，
    # 且校验函数对无 fence 文档的 legacy 实例必须拒绝 resend。
    _graph, provider, registry, journey, endpoint, message = _single_ready(
        "delivery-legacy-no-resend",
        provider_class=RaiseAfterAcceptChannelProvider,
    )
    prepared = _prepare(registry, journey, endpoint, message)
    unknown = _submit(registry, journey, prepared.attempt_id)
    assert unknown.status == DeliveryAttemptStatus.UNKNOWN
    assert unknown.provider_delivery_ref == ""
    submitted = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    assert submitted.authorization_fence_version == AUTHORIZATION_FENCE_VERSION
    assert submitted.authorization_fence_document.get("schema_version").startswith(
        "showra.growth.delivery-authorization-fence."
    )

    legacy_attempt = DeliveryAttempt(
        id=prepared.attempt_id,
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        authorization_fence_version=0,
        authorization_fence_document={},
    )
    with pytest.raises(
        DeliveryApplicationError,
        match="DELIVERY_AUTHORIZATION_FENCE_LEGACY_NOT_RESENDABLE",
    ):
        _validate_resend_authorization_fence(legacy_attempt)

    assert len(provider.delivery_ledger()) == 1


def test_frozen_six_initial_accounts_produce_exactly_six_logical_operations() -> None:
    graph, hypothesis, campaign_id = _campaign_graph("delivery-six")
    MarketExperiment.objects.filter(campaigns__id=campaign_id).update(daily_delivery_limit=10)
    fixture, provider, registry = _provider_for_graph(graph)
    operation_ids = []
    for account_index in range(6):
        journey, endpoint, message = _ready_journey(
            graph=graph,
            hypothesis=hypothesis,
            campaign_id=campaign_id,
            fixture=fixture,
            provider=provider,
            account_index=account_index,
        )
        operation_id = uuid4()
        operation_ids.append(operation_id)
        prepared = _prepare(
            registry,
            journey,
            endpoint,
            message,
            operation_id=operation_id,
            key=f"initial-delivery-{account_index + 1:03d}",
        )
        assert _submit(registry, journey, prepared.attempt_id).status == (
            DeliveryAttemptStatus.DELIVERED
        )

    assert DeliveryAttempt.objects.filter(logical_operation_id__in=operation_ids).count() == 6
    assert len(set(operation_ids)) == 6
    assert len(provider.delivery_ledger()) == 6
    assert provider.external_side_effect_count == 0


def test_live_registry_is_rejected_before_provider_preparation() -> None:
    _graph, _provider, _registry_dry, journey, endpoint, message = _single_ready(
        "delivery-live-failclosed"
    )
    live_registry = ProviderRegistry(execution_mode=ExecutionMode.LIVE)
    with pytest.raises(DeliveryApplicationError, match="DELIVERY_PROVIDER_MODE_MISMATCH"):
        _prepare(live_registry, journey, endpoint, message)

    assert not DeliveryAttempt.objects.exists()


@pytest.mark.parametrize(
    ("audit_version", "audit_reason_codes"),
    [
        ("claim-audit-v1", list(CLAIM_AUDIT_PASS_REASON_CODES)),
        (CLAIM_AUDIT_VERSION, ["ALL_REFERENCED_CLAIMS_APPROVED"]),
        (
            CLAIM_AUDIT_VERSION,
            [
                "ALL_REFERENCED_CLAIMS_APPROVED",
                "UNAPPROVED_NUMERIC_PRODUCT_CLAIM",
                "CONTENT_AUDIT_PASSED",
            ],
        ),
    ],
)
def test_delivery_linearization_rejects_stale_or_incomplete_claim_audit(
    audit_version: str,
    audit_reason_codes: list[str],
) -> None:
    _graph, _provider, registry, journey, endpoint, message = _single_ready(
        f"delivery-claim-audit-{uuid4().hex}"
    )
    MessageVersion.objects.filter(id=message.id).update(
        claim_audit_version=audit_version,
        audit_reason_codes=audit_reason_codes,
    )
    message.refresh_from_db()

    with pytest.raises(DeliveryApplicationError, match="CLAIM_AUDIT_NOT_CURRENT"):
        _prepare(registry, journey, endpoint, message)

    assert DeliveryAttempt.objects.count() == 0


def test_paused_binding_after_prepare_is_not_a_submitted_operation() -> None:
    graph, provider, registry, journey, endpoint, message = _single_ready("delivery-paused")
    prepared = _prepare(registry, journey, endpoint, message)
    binding = graph["team_run"].runtime_binding
    binding.desired_state = RuntimeDesiredState.PAUSED
    binding.save(update_fields=["desired_state", "updated_at"])

    with pytest.raises(DeliveryApplicationError, match="RUNTIME_BINDING_FENCE_MISMATCH"):
        _submit(registry, journey, prepared.attempt_id)
    assert provider.delivery_ledger() == ()
    assert not BudgetReservation.objects.exists()


def test_due_followup_requires_fresh_policy_and_uses_the_same_delivery_linearization() -> None:
    _graph, provider, registry, journey, endpoint, message = _single_ready("delivery-followup")
    journey.mandate.__class__.objects.filter(id=journey.mandate_id).update(
        max_followups=1,
        allowed_channels=["CORPORATE_EMAIL"],
        allowed_claim_policy={"approved_claims_only": True},
    )
    initial = _prepare(
        registry,
        journey,
        endpoint,
        message,
        operation_id=uuid4(),
        key="initial-followup-account",
    )
    assert _submit(registry, journey, initial.attempt_id).status == (
        DeliveryAttemptStatus.DELIVERED
    )

    decision_at = journey.scenario.clock_origin + timedelta(hours=72)
    scheduled = schedule_initial_followup(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        due_at=decision_at,
        policy_version="followup-policy-v1",
    )
    decision = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=decision_at,
    )
    assert decision.decision == FollowupDecision.SEND_FOLLOWUP
    assert decision.logical_operation_id
    assert decision.action_version == 1
    assert decision.idempotency_key

    provider_binding_version = (
        f"{SIMULATION_CHANNEL_PROVIDER_ID}@{provider.capabilities().descriptor.provider_version}"
    )
    ChannelEndpoint.objects.filter(id=endpoint.id).update(
        provider_binding_version=provider_binding_version
    )
    endpoint.refresh_from_db()
    claim_ref = journey.product_snapshot.approved_claims[0]["claim_id"]
    followup = prepare_followup_for_delivery(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        schedule_id=scheduled.schedule_id,
        channel_endpoint_id=endpoint.id,
        provider_registry=registry,
        channel_provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        approved_claim_refs=(claim_ref,),
        message_type="FOLLOWUP_VALUE_POINT",
        message_content_ref="simulation://message/followup-account-001",
        message_subject="补充一份齿轮 DFM 检查清单",
        message_body="可通过原页面查看公差与材料边界，欢迎提供图纸供工程师确认。",
        sender_identity_ref=SENDER_IDENTITY,
        logical_operation_id=UUID(decision.logical_operation_id),
        action_version=decision.action_version,
        idempotency_key=decision.idempotency_key,
        prepared_at=decision_at,
    )
    assert followup.policy_decision == PolicyDecision.ALLOW
    assert followup.delivery_readiness == DeliveryReadiness.READY

    prepared = prepare_delivery_attempt(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        channel_endpoint_id=endpoint.id,
        message_version_id=followup.message_version_id,
        logical_operation_id=UUID(decision.logical_operation_id),
        action_version=decision.action_version,
        idempotency_key=decision.idempotency_key,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=provider_binding_version,
        sender_identity_ref=SENDER_IDENTITY,
        provider_registry=registry,
        policy_decision_id=followup.policy_decision_id,
        prepared_at=decision_at,
    )
    delivered = submit_delivery_attempt(
        organization_id=journey.organization_id,
        attempt_id=prepared.attempt_id,
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        provider_binding_version=provider_binding_version,
        sender_identity_ref=SENDER_IDENTITY,
        provider_registry=registry,
        submitted_at=decision_at,
    )
    finalized = finalize_followup_delivery(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        logical_operation_id=decision.logical_operation_id,
        action_version=decision.action_version,
        idempotency_key=decision.idempotency_key,
        delivered=delivered.status in {DeliveryAttemptStatus.SENT, DeliveryAttemptStatus.DELIVERED},
    )
    assert finalized.finalized is True
    assert finalized.status == FollowupStatus.EXECUTED
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 2
    assert len(provider.delivery_ledger()) == 2
    assert provider.external_side_effect_count == 0
