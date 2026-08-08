from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from audit.models import AuditEvent
from experiments.models import AutopilotCampaign, AutopilotCampaignStatus
from journeys.models import (
    ChannelEndpoint,
    DeliveryAttempt,
    DeliveryReadiness,
    Handoff,
    HandoffType,
    JourneyStatus,
    MessageStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecision,
    PolicyDecisionRecord,
    ProspectJourney,
)
from journeys.preparation_services import (
    CLAIM_AUDIT_VERSION,
    JourneyPreparationError,
    _audit_content,
    prepare_journey_for_delivery,
)
from journeys.services import create_prospect_journey_from_decision
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import PageModule
from providers.registry import ProviderRegistry
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SimulationChannelProvider,
    SimulationShowraPageProvider,
    build_default_simulation_fixture,
    simulation_clock_for,
)
from tests.test_journey_services import _account_and_decision, _campaign_graph

pytestmark = pytest.mark.django_db


def _prepared_subject(slug: str, *, account_index: int = 0):
    graph, hypothesis, campaign_id = _campaign_graph(slug)
    fixture = build_default_simulation_fixture()
    fixture_account = fixture.accounts[account_index].account
    account, decision, evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key=fixture_account.account_key,
    )
    account = account.model_copy(
        update={
            "legal_name": fixture_account.legal_name,
            "geographic_region": fixture_account.geographic_region,
            "account_type": fixture_account.account_type,
            "downstream_industry": fixture_account.downstream_industry,
            "website": fixture_account.website,
            "provider_result_ref": fixture_account.result_ref,
        }
    )
    created = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=account,
        decision=decision,
        evidence=evidence,
    )
    journey = ProspectJourney.objects.get(id=created.journey_id)
    mandate = journey.mandate
    mandate.allowed_channels = ["CORPORATE_EMAIL"]
    mandate.allowed_claim_policy = {"approved_claims_only": True}
    mandate.save(update_fields=["allowed_channels", "allowed_claim_policy", "updated_at"])

    clock = simulation_clock_for(fixture)
    page = SimulationShowraPageProvider(fixture, clock)
    channel = SimulationChannelProvider(fixture, clock)
    registry = ProviderRegistry(execution_mode=ProviderExecutionMode.DRY_RUN)
    registry.register_page(page)
    registry.register_channel(channel)
    registry.seal()
    claim_ref = journey.product_snapshot.approved_claims[0]["claim_id"]
    evidence_ref = evidence[0].evidence_ref
    module = PageModule(
        module_key="application-fit",
        heading="适配建议",
        body="该粉末冶金齿轮可能用于电动工具传动，建议验证图纸。",
        evidence_refs=(evidence_ref,),
    )
    return {
        "graph": graph,
        "journey": journey,
        "fixture": fixture,
        "page": page,
        "channel": channel,
        "registry": registry,
        "claim_ref": claim_ref,
        "module": module,
    }


def _arguments(subject, *, operation_id: UUID | None = None, **overrides):
    values = {
        "organization_id": subject["graph"]["organization"].id,
        "journey_id": subject["journey"].id,
        "provider_registry": subject["registry"],
        "channel_provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
        "page_provider_id": SIMULATION_PAGE_PROVIDER_ID,
        "provider_scenario_id": subject["fixture"].scenario_id,
        "template_version": subject["page"].capabilities().templates[0],
        "approved_claim_refs": (subject["claim_ref"],),
        "page_modules": (subject["module"],),
        "message_type": "INITIAL_OUTREACH",
        "message_content_ref": "simulation://messages/initial-v1",
        "message_subject": "粉末冶金齿轮 DFM 与打样建议",
        "message_body": "可提供图纸评审、DFM 与小批量打样，具体适配建议验证图纸。",
        "sender_identity_ref": "sender-identity-sintera-v1",
        "logical_operation_id": operation_id or uuid4(),
        "action_version": 1,
        "idempotency_key": "journey-preparation-1",
        "request_id": "request-preparation-1",
    }
    values.update(overrides)
    return values


def test_success_prepares_private_page_message_and_allow_decision_without_sending() -> None:
    subject = _prepared_subject("journey-preparation-success")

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
    assert endpoint.status == "VALID"
    assert endpoint.provider_scenario_ref == subject["fixture"].scenario_id
    assert endpoint.authorization_basis == "SIMULATION_FIXTURE"
    assert f"provider-scenario:{subject['fixture'].scenario_id}" in policy.input_refs
    assert f"claim-audit:{CLAIM_AUDIT_VERSION}" in policy.input_refs
    assert page.status == "READY"
    assert page.public_access is False
    assert page.content_ref.startswith("simulation://pages/")
    assert message.status == MessageStatus.READY
    assert message.approved_claim_refs == page.approved_claim_refs == [subject["claim_ref"]]
    assert journey.personalized_page_version_id == page.id
    assert journey.latest_policy_decision_id == policy.id
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0
    assert subject["page"].external_side_effect_count == 0
    assert subject["channel"].external_side_effect_count == 0


def test_unapproved_claim_is_blocked_before_provider_materialization_even_with_high_score() -> None:
    subject = _prepared_subject("journey-preparation-unapproved")
    journey = subject["journey"]
    journey.account_match_score = 99
    journey.priority_band = "A"
    journey.save(update_fields=["account_match_score", "priority_band", "updated_at"])

    result = prepare_journey_for_delivery(
        **_arguments(subject, approved_claim_refs=("claim-not-approved",))
    )

    journey.refresh_from_db()
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    assert result.policy_decision == PolicyDecision.BLOCK
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.delivery_readiness == DeliveryReadiness.NOT_READY
    assert "UNAPPROVED_CLAIM" in policy.reason_codes
    assert "PROVIDER_MODE_MISMATCH" not in policy.reason_codes
    assert ChannelEndpoint.objects.filter(journey=journey).count() == 0
    assert PersonalizedPageVersion.objects.filter(journey=journey).count() == 0
    assert MessageVersion.objects.filter(journey=journey).count() == 0
    assert subject["page"].external_side_effect_count == 0
    assert subject["channel"].external_side_effect_count == 0


def test_restricted_commitment_requires_policy_handoff_and_never_becomes_delivery_ready() -> None:
    subject = _prepared_subject("journey-preparation-restricted")

    result = prepare_journey_for_delivery(
        **_arguments(subject, message_body="我们保证交期，并建议随后验证图纸。")
    )

    journey = ProspectJourney.objects.get(id=result.journey_id)
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    message = MessageVersion.objects.get(id=result.message_version_id)
    handoff = Handoff.objects.get(id=result.handoff_id)
    assert policy.decision == PolicyDecision.REVIEW
    assert "DELIVERY_COMMITMENT_REQUIRES_HANDOFF" in policy.reason_codes
    assert journey.status == JourneyStatus.REVIEW
    assert journey.delivery_readiness == DeliveryReadiness.REVIEW_REQUIRED
    assert message.status == MessageStatus.READY
    assert handoff.handoff_type == HandoffType.POLICY_REVIEW
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0


@pytest.mark.parametrize(
    ("message_body", "policy_reason", "audit_reason"),
    [
        (
            "单价1.20元/件，具体适配仍建议验证图纸。",
            "PRICE_REQUIRES_HANDOFF",
            "PRICE_CLAIM_REQUIRES_HANDOFF",
        ),
        (
            "Unit price is $1.20/unit; technical fit still requires drawing review.",
            "PRICE_REQUIRES_HANDOFF",
            "PRICE_CLAIM_REQUIRES_HANDOFF",
        ),
        (
            "15天交货，具体规格仍建议验证图纸。",
            "DELIVERY_COMMITMENT_REQUIRES_HANDOFF",
            "DELIVERY_COMMITMENT_REQUIRES_HANDOFF",
        ),
        (
            "Delivery in 15 days; technical fit still requires drawing review.",
            "DELIVERY_COMMITMENT_REQUIRES_HANDOFF",
            "DELIVERY_COMMITMENT_REQUIRES_HANDOFF",
        ),
        (
            "该产品已通过ISO9001认证，具体适配仍建议验证图纸。",
            "CERTIFICATION_REQUIRES_HANDOFF",
            "CERTIFICATION_CLAIM_REQUIRES_HANDOFF",
        ),
        (
            "ISO 9001 certified; technical fit still requires drawing review.",
            "CERTIFICATION_REQUIRES_HANDOFF",
            "CERTIFICATION_CLAIM_REQUIRES_HANDOFF",
        ),
        (
            "该齿轮可直接替代现有零件。",
            "TECHNICAL_COMMITMENT_REQUIRES_HANDOFF",
            "TECHNICAL_COMPATIBILITY_CLAIM_REQUIRES_HANDOFF",
        ),
        (
            "This gear is a direct replacement for the current part.",
            "TECHNICAL_COMMITMENT_REQUIRES_HANDOFF",
            "TECHNICAL_COMPATIBILITY_CLAIM_REQUIRES_HANDOFF",
        ),
    ],
)
def test_restricted_claim_variants_are_explainably_routed_to_handoff(
    message_body: str,
    policy_reason: str,
    audit_reason: str,
) -> None:
    subject = _prepared_subject(f"journey-restricted-variant-{uuid4().hex}")

    result = prepare_journey_for_delivery(**_arguments(subject, message_body=message_body))

    journey = ProspectJourney.objects.get(id=result.journey_id)
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    message = MessageVersion.objects.get(id=result.message_version_id)
    audit_event = AuditEvent.objects.get(
        entity_id=journey.id,
        action="prospect_journey.delivery_prepared",
    )
    findings = audit_event.after["content_audit_offending_evidence"]
    assert result.policy_decision == PolicyDecision.REVIEW
    assert journey.status == JourneyStatus.REVIEW
    assert journey.delivery_readiness == DeliveryReadiness.REVIEW_REQUIRED
    assert policy_reason in policy.reason_codes
    assert audit_reason in policy.reason_codes
    assert message.status == MessageStatus.READY
    assert message.claim_audit_version == CLAIM_AUDIT_VERSION
    assert audit_reason in message.audit_reason_codes
    assert any(
        item["reason_code"] == audit_reason
        and item["source"] == "message_body"
        and item["matched_text"]
        for item in findings
    )
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0


@pytest.mark.parametrize(
    "message_body",
    [
        "该齿轮硬度为62 HRC，具体适配仍建议验证图纸。",
        "Gear hardness is 62 HRC; technical fit still requires drawing review.",
        "该齿轮密度为7.1 g/cm³，具体适配仍建议验证图纸。",
        "Gear density is 7.1 g/cm3; technical fit still requires drawing review.",
        "该齿轮齿数为20，具体适配仍建议验证图纸。",
        "This gear has a tooth count of 20; technical fit still requires drawing review.",
    ],
)
def test_unapproved_numeric_performance_values_block_before_provider_materialization(
    message_body: str,
) -> None:
    subject = _prepared_subject(f"journey-unapproved-numeric-{uuid4().hex}")

    result = prepare_journey_for_delivery(**_arguments(subject, message_body=message_body))

    journey = ProspectJourney.objects.get(id=result.journey_id)
    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    audit_event = AuditEvent.objects.get(
        entity_id=journey.id,
        action="prospect_journey.delivery_prepared",
    )
    findings = audit_event.after["content_audit_offending_evidence"]
    assert result.policy_decision == PolicyDecision.BLOCK
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.delivery_readiness == DeliveryReadiness.NOT_READY
    assert "UNAPPROVED_NUMERIC_PRODUCT_CLAIM" in policy.reason_codes
    assert "CONTENT_AUDIT_FAILED" in policy.reason_codes
    assert any(
        item["reason_code"] == "UNAPPROVED_NUMERIC_PRODUCT_CLAIM"
        and item["source"] == "message_body"
        and item["matched_text"]
        for item in findings
    )
    assert ChannelEndpoint.objects.filter(journey=journey).count() == 0
    assert PersonalizedPageVersion.objects.filter(journey=journey).count() == 0
    assert MessageVersion.objects.filter(journey=journey).count() == 0
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0
    assert subject["page"].external_side_effect_count == 0
    assert subject["channel"].external_side_effect_count == 0


def test_unapproved_numeric_value_in_page_module_is_blocked_with_module_evidence() -> None:
    subject = _prepared_subject("journey-unapproved-page-numeric")
    poisoned_module = subject["module"].model_copy(
        update={"body": "该齿轮可能用于电动工具传动；硬度为62 HRC，建议验证图纸。"}
    )

    result = prepare_journey_for_delivery(**_arguments(subject, page_modules=(poisoned_module,)))

    policy = PolicyDecisionRecord.objects.get(id=result.policy_decision_id)
    audit_event = AuditEvent.objects.get(
        entity_id=subject["journey"].id,
        action="prospect_journey.delivery_prepared",
    )
    findings = audit_event.after["content_audit_offending_evidence"]
    assert result.policy_decision == PolicyDecision.BLOCK
    assert "UNAPPROVED_NUMERIC_PRODUCT_CLAIM" in policy.reason_codes
    assert any(
        item["reason_code"] == "UNAPPROVED_NUMERIC_PRODUCT_CLAIM"
        and item["source"] == "page_module:application-fit:body"
        for item in findings
    )
    assert PersonalizedPageVersion.objects.filter(journey=subject["journey"]).count() == 0


def test_numeric_value_must_match_the_referenced_claim_value_unit_and_concept() -> None:
    product_snapshot = SimpleNamespace(
        approved_claims=[
            {
                "claim_id": "claim-density-v1",
                "key": "density",
                "text": "密度为 6.8 g/cm³。",
                "evidence_ids": ["evidence-density-v1"],
                "approval_scope": "OUTBOUND",
            }
        ]
    )

    approved = _audit_content(
        product_snapshot=product_snapshot,
        approved_claim_refs=("claim-density-v1",),
        page_modules=(),
        message_subject="产品参数",
        message_body="该产品密度为 6.8 g/cm3。",
    )
    wrong_concept = _audit_content(
        product_snapshot=product_snapshot,
        approved_claim_refs=("claim-density-v1",),
        page_modules=(),
        message_subject="产品参数",
        message_body="该产品硬度为 6.8 g/cm3。",
    )

    assert approved.content_audit_passed is True
    assert "UNAPPROVED_NUMERIC_PRODUCT_CLAIM" not in approved.reason_codes
    assert wrong_concept.content_audit_passed is False
    assert "UNAPPROVED_NUMERIC_PRODUCT_CLAIM" in wrong_concept.reason_codes


@pytest.mark.parametrize(
    ("registry_mode", "scenario_id", "expected_code"),
    [
        (ProviderExecutionMode.SANDBOX, None, "PROVIDER_MODE_MISMATCH"),
        (ProviderExecutionMode.DRY_RUN, "wrong-scenario", "SIMULATION_CHANNEL_SCOPE_MISMATCH"),
    ],
)
def test_provider_mode_or_scenario_mismatch_fails_without_persisting_preparation(
    registry_mode: ProviderExecutionMode,
    scenario_id: str | None,
    expected_code: str,
) -> None:
    subject = _prepared_subject(f"journey-preparation-scope-{registry_mode.value.lower()}")
    registry = subject["registry"]
    if registry_mode is ProviderExecutionMode.SANDBOX:
        registry = ProviderRegistry(execution_mode=ProviderExecutionMode.SANDBOX)
    arguments = _arguments(subject, provider_registry=registry)
    if scenario_id is not None:
        arguments["provider_scenario_id"] = scenario_id

    with pytest.raises(JourneyPreparationError) as caught:
        prepare_journey_for_delivery(**arguments)

    assert caught.value.reason_code == expected_code
    assert PolicyDecisionRecord.objects.filter(journey=subject["journey"]).count() == 0
    assert PersonalizedPageVersion.objects.filter(journey=subject["journey"]).count() == 0
    assert DeliveryAttempt.objects.filter(journey=subject["journey"]).count() == 0


def test_operation_replay_is_idempotent_and_changed_input_is_a_conflict() -> None:
    subject = _prepared_subject("journey-preparation-replay")
    operation_id = uuid4()
    arguments = _arguments(subject, operation_id=operation_id)

    created = prepare_journey_for_delivery(**arguments)
    replay = prepare_journey_for_delivery(**arguments)

    assert created.created is True
    assert replay.created is False
    assert replay.policy_decision_id == created.policy_decision_id
    assert replay.channel_endpoint_id == created.channel_endpoint_id
    assert replay.page_version_id == created.page_version_id
    assert replay.message_version_id == created.message_version_id
    endpoint = ChannelEndpoint.objects.get(journey=subject["journey"])
    assert endpoint.provider_scenario_ref == subject["fixture"].scenario_id
    assert PersonalizedPageVersion.objects.filter(journey=subject["journey"]).count() == 1
    assert MessageVersion.objects.filter(journey=subject["journey"]).count() == 1
    assert PolicyDecisionRecord.objects.filter(journey=subject["journey"]).count() == 1

    with pytest.raises(JourneyPreparationError) as caught:
        prepare_journey_for_delivery(
            **{**arguments, "message_subject": "复用相同 operation 的不同内容"}
        )
    assert caught.value.reason_code == "PREPARATION_IDEMPOTENCY_CONFLICT"
    assert PersonalizedPageVersion.objects.filter(journey=subject["journey"]).count() == 1
    assert PolicyDecisionRecord.objects.filter(journey=subject["journey"]).count() == 1


def test_runtime_fences_are_rechecked_after_provider_calls(monkeypatch) -> None:
    subject = _prepared_subject("journey-preparation-fence-recheck")
    original_create = subject["page"].create

    def create_after_campaign_pause(request):
        AutopilotCampaign.objects.filter(id=subject["journey"].campaign_id).update(
            status=AutopilotCampaignStatus.PAUSED
        )
        return original_create(request)

    monkeypatch.setattr(subject["page"], "create", create_after_campaign_pause)

    with pytest.raises(JourneyPreparationError) as caught:
        prepare_journey_for_delivery(**_arguments(subject))

    assert caught.value.reason_code == "CAMPAIGN_NOT_RUNNABLE"
    assert PolicyDecisionRecord.objects.filter(journey=subject["journey"]).count() == 0
    assert ChannelEndpoint.objects.filter(journey=subject["journey"]).count() == 0
    assert PersonalizedPageVersion.objects.filter(journey=subject["journey"]).count() == 0
    assert DeliveryAttempt.objects.filter(journey=subject["journey"]).count() == 0
