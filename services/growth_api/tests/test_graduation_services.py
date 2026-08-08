from __future__ import annotations

import copy
from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError

from experiments.graduation_policy import GraduationDecisionKind
from experiments.graduation_services import (
    GraduationServiceError,
    graduate_dry_run_experiment,
)
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GraduationDecisionActor,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperimentStatus,
)
from journeys.models import (
    BudgetReservation,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    FollowupSchedule,
    FollowupStatus,
    GateResult,
    Handoff,
    HandoffStatus,
    HandoffType,
    MessageVersion,
    PersonalizedPageVersion,
    ProspectJourney,
    ReservationStatus,
)
from journeys.slice3_scenario import run_sintera_slice3_scenario
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from providers.contracts import canonical_sha256
from team_runtime.models import RuntimeObservedState, TeamRuntimeBinding
from teams.models import GrowthMandate, MandateStatus
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db


def _completed_subject(slug: str):
    graph, campaign_id, providers = _subject(slug)
    scenario_result = run_sintera_slice3_scenario(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    assert scenario_result.accepted is True
    assert scenario_result.external_side_effect_count == 0

    experiment = AutopilotCampaign.objects.get(id=campaign_id).experiment
    mandate = GrowthMandate.objects.get(id=experiment.mandate_id)
    mandate.allow_auto_promote = True
    mandate.save(update_fields=["allow_auto_promote", "updated_at"])
    evaluation_at = providers.fixture.origin + timedelta(hours=72)
    return graph, providers, experiment, mandate, evaluation_at


def test_graduate_fixed_dry_run_experiment_promotes_with_immutable_lineage() -> None:
    graph, providers, experiment, mandate, evaluation_at = _completed_subject("graduation-promote")

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:promote:v1",
        evaluation_at=evaluation_at,
    )

    experiment.refresh_from_db()
    hypothesis = ProductMarketHypothesis.objects.get(id=experiment.hypothesis_id)
    campaign = AutopilotCampaign.objects.get(experiment=experiment)
    decision = GraduationDecision.objects.get(id=result.graduation_decision_id)

    assert result.created is True
    assert result.reason_codes == ("GRADUATION_GATES_PASSED",)
    assert result.decision is GraduationDecisionKind.PROMOTE
    assert result.review_handoff_id is None
    assert result.successor_hypothesis_id is None
    assert result.policy_input_hash.startswith("sha256:")
    assert result.policy_output_hash.startswith("sha256:")
    assert result.growth_program_id is not None
    program = GrowthProgram.objects.get(id=result.growth_program_id)

    assert experiment.status == MarketExperimentStatus.PROMOTED
    assert experiment.completed_at == evaluation_at
    assert hypothesis.status == ProductMarketHypothesisStatus.VALIDATED
    assert campaign.status == AutopilotCampaignStatus.COMPLETED
    assert campaign.completed_at == evaluation_at

    assert decision.decision == GraduationDecisionKind.PROMOTE
    assert decision.decided_by == GraduationDecisionActor.RULE
    assert decision.decision_version == 1
    assert decision.supersedes_id is None
    assert decision.experiment_id == experiment.id
    assert decision.mandate_id == mandate.id
    assert decision.mandate_version == mandate.version
    assert decision.hypothesis_id == hypothesis.id
    assert decision.organization_id == experiment.organization_id
    assert decision.execution_mode == experiment.execution_mode
    assert decision.simulation is True
    assert decision.scenario_id == experiment.scenario_id
    assert decision.correlation_id == experiment.correlation_id
    assert decision.decision_at == evaluation_at
    assert decision.policy_input_hash == result.policy_input_hash
    assert decision.policy_output_hash == result.policy_output_hash
    assert decision.evidence_summary["distinct_delivered_account_count"] == 6
    assert decision.evidence_summary["qualified_business_outcome_count"] == 2
    assert {item["outcome_type"] for item in decision.business_outcomes} == {
        "INQUIRY_SUBMITTED",
        "SAMPLE_REQUESTED",
    }

    binding = TeamRuntimeBinding.objects.get(id=experiment.runtime_binding_id)
    assert program.status == GrowthProgramStatus.RAMPING
    assert program.source_experiment_id == experiment.id
    assert program.organization_id == experiment.organization_id
    assert program.execution_mode == experiment.execution_mode
    assert program.simulation is True
    assert program.scenario_id == experiment.scenario_id
    assert program.correlation_id == experiment.correlation_id
    assert program.team_id == experiment.team_id
    assert program.mandate_id == mandate.id
    assert program.mandate_version == mandate.version
    assert program.hypothesis_id == hypothesis.id
    assert program.product_snapshot_id == experiment.product_snapshot_id
    assert program.runtime_binding_id == binding.id
    assert program.activation_epoch == binding.activation_epoch
    assert program.binding_generation == binding.generation
    assert program.started_at == evaluation_at
    assert program.last_validated_at == evaluation_at
    assert program.program_budget_cap <= mandate.program_budget_cap
    assert program.daily_delivery_limit <= mandate.daily_delivery_limit
    assert program.max_active_campaigns == 1
    assert program.validated_playbook["graduation_decision_ref"] == (
        f"graduation-decision:{decision.id}"
    )
    assert program.validated_playbook["content_hash"].startswith("sha256:")
    assert program.revalidation_rules["runtime_binding_ref"] == (
        f"team-runtime-binding:{binding.id}"
    )
    assert program.revalidation_rules["content_hash"].startswith("sha256:")
    assert providers.external_side_effect_count == 0
    attempts = list(DeliveryAttempt.objects.filter(journey__campaign=campaign))
    assert len(attempts) == 7
    assert all(
        attempt.status == DeliveryAttemptStatus.DELIVERED
        and bool(attempt.authorization_fence)
        and bool(attempt.provider_delivery_ref)
        and bool(attempt.provider_receipt_ref)
        for attempt in attempts
    )

    decision.reason_codes = ["MUTATED"]
    with pytest.raises(ValidationError, match="immutable"):
        decision.save(update_fields=["reason_codes", "updated_at"])

    original_binding_id = program.runtime_binding_id
    program.runtime_binding_id = None
    with pytest.raises(ValidationError):
        program.save(update_fields=["runtime_binding", "updated_at"])
    program.runtime_binding_id = original_binding_id


def test_graduation_replay_returns_same_decision_and_program_without_duplication() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-idempotent-replay"
    )
    command = {
        "organization_id": graph["organization"].id,
        "experiment_id": experiment.id,
        "operation_key": "graduation:replay:v1",
        "evaluation_at": evaluation_at,
    }

    first = graduate_dry_run_experiment(**command)
    replay = graduate_dry_run_experiment(**command)

    assert first.created is True
    assert replay.created is False
    assert replay.experiment_id == first.experiment_id
    assert replay.graduation_decision_id == first.graduation_decision_id
    assert replay.growth_program_id == first.growth_program_id
    assert replay.decision == first.decision == GraduationDecisionKind.PROMOTE
    assert replay.reason_codes == first.reason_codes
    assert replay.policy_input_hash == first.policy_input_hash
    assert replay.policy_output_hash == first.policy_output_hash
    assert GraduationDecision.objects.filter(experiment=experiment).count() == 1
    assert GrowthProgram.objects.filter(source_experiment=experiment).count() == 1
    assert providers.external_side_effect_count == 0


def test_validated_playbook_excludes_unsubmitted_and_unaudited_attempt_content() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-playbook-delivered-only"
    )
    source = (
        DeliveryAttempt.objects.select_related(
            "journey",
            "message_version__page_version",
            "policy_decision",
            "channel_endpoint",
        )
        .filter(
            journey__campaign__experiment=experiment,
            status=DeliveryAttemptStatus.DELIVERED,
        )
        .first()
    )
    assert source is not None
    page = copy.copy(source.message_version.page_version)
    page.id = uuid4()
    page._state.adding = True
    page.version = PersonalizedPageVersion.objects.filter(journey=source.journey).count() + 1
    page.template_version = "unvalidated-template-v999"
    page.approved_claim_refs = ["claim:unapproved"]
    page.provider_page_version_ref = f"sim-page-unvalidated-{page.id}"
    page.content_ref = f"simulation://page/unvalidated/{page.id}"
    page.content_hash = f"sha256:{'b' * 64}"
    page.save(force_insert=True)

    message = copy.copy(source.message_version)
    message.id = uuid4()
    message._state.adding = True
    message.page_version = page
    message.version = MessageVersion.objects.filter(journey=source.journey).count() + 1
    message.content_ref = f"simulation://message/unvalidated/{message.id}"
    message.content_hash = f"sha256:{'c' * 64}"
    message.approved_claim_refs = ["claim:unapproved"]
    message.claim_audit_version = "claim-audit-unvalidated"
    message.audit_reason_codes = ["UNAPPROVED_CLAIM"]
    message.status = "BLOCKED"
    message.audited_at = None
    message.save(force_insert=True)

    prepared = copy.copy(source)
    prepared.id = uuid4()
    prepared._state.adding = True
    prepared.message_version = message
    prepared.logical_operation_id = uuid4()
    prepared.idempotency_key = f"graduation-playbook-unvalidated:{prepared.id}"
    prepared.authorization_fence = ""
    prepared.authorization_fence_version = 0
    prepared.authorization_fence_document = {}
    prepared.prepared_delivery_ref = f"simulation://prepared/unvalidated/{prepared.id}"
    prepared.provider_delivery_ref = ""
    prepared.provider_receipt_ref = ""
    prepared.status = DeliveryAttemptStatus.PREPARED
    prepared.attempt_count = 0
    prepared.error_code = ""
    prepared.submitted_at = None
    prepared.completed_at = None
    prepared.save(force_insert=True)

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:playbook-delivered-only:v1",
        evaluation_at=evaluation_at,
    )
    program = GrowthProgram.objects.get(id=result.growth_program_id)

    assert "unvalidated-template-v999" not in program.validated_playbook["page_template_versions"]
    assert "claim:unapproved" not in program.validated_playbook["approved_claim_refs"]
    assert providers.external_side_effect_count == 0


def test_graduation_without_auto_promote_enters_one_idempotent_review_handoff() -> None:
    graph, providers, experiment, mandate, evaluation_at = _completed_subject("graduation-review")
    mandate.allow_auto_promote = False
    mandate.save(update_fields=["allow_auto_promote", "updated_at"])
    command = {
        "organization_id": graph["organization"].id,
        "experiment_id": experiment.id,
        "operation_key": "graduation:review:v1",
        "evaluation_at": evaluation_at,
    }

    first = graduate_dry_run_experiment(**command)
    replay = graduate_dry_run_experiment(**command)

    experiment.refresh_from_db()
    campaign = AutopilotCampaign.objects.get(experiment=experiment)
    hypothesis = ProductMarketHypothesis.objects.get(id=experiment.hypothesis_id)
    decision = GraduationDecision.objects.get(id=first.graduation_decision_id)
    handoff = Handoff.objects.get(
        organization=experiment.organization,
        subject_type="MARKET_EXPERIMENT",
        subject_id=experiment.id,
        handoff_type=HandoffType.GRADUATION_REVIEW,
    )

    assert first.created is True
    assert replay.created is False
    assert first.decision == replay.decision == GraduationDecisionKind.REVIEW
    assert first.reason_codes == replay.reason_codes == ("PROMOTION_AUTHORIZATION_REQUIRED",)
    assert first.graduation_decision_id == replay.graduation_decision_id == decision.id
    assert first.review_handoff_id == replay.review_handoff_id == handoff.id
    assert first.growth_program_id is None
    assert replay.growth_program_id is None
    assert first.successor_hypothesis_id is None
    assert replay.successor_hypothesis_id is None

    assert experiment.status == MarketExperimentStatus.REVIEW
    assert experiment.completed_at is None
    assert campaign.status == AutopilotCampaignStatus.PAUSED
    assert campaign.completed_at is None
    assert hypothesis.status == ProductMarketHypothesisStatus.TESTING
    assert decision.decision == GraduationDecisionKind.REVIEW
    assert decision.decided_by == GraduationDecisionActor.RULE
    assert decision.reason_codes == ["PROMOTION_AUTHORIZATION_REQUIRED"]
    assert handoff.status == HandoffStatus.OPEN
    assert handoff.journey_id is None
    assert handoff.reason_codes == ["PROMOTION_AUTHORIZATION_REQUIRED"]
    assert handoff.execution_mode == experiment.execution_mode
    assert handoff.simulation is True
    assert handoff.scenario_id == experiment.scenario_id
    assert handoff.correlation_id == experiment.correlation_id
    assert GraduationDecision.objects.filter(experiment=experiment).count() == 1
    assert (
        Handoff.objects.filter(
            organization=experiment.organization,
            subject_type="MARKET_EXPERIMENT",
            subject_id=experiment.id,
            handoff_type=HandoffType.GRADUATION_REVIEW,
        ).count()
        == 1
    )
    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()
    assert not FollowupSchedule.objects.filter(
        journey__campaign=campaign,
        status__in=[FollowupStatus.SCHEDULED, FollowupStatus.DUE],
    ).exists()
    assert providers.external_side_effect_count == 0


def test_growth_program_persistence_failure_rolls_back_entire_graduation_command(
    monkeypatch,
) -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-program-save-failure"
    )
    campaign = AutopilotCampaign.objects.get(experiment=experiment)
    hypothesis = ProductMarketHypothesis.objects.get(id=experiment.hypothesis_id)
    original_followups = {
        schedule.id: (schedule.status, schedule.stop_reason, schedule.completed_followups)
        for schedule in FollowupSchedule.objects.filter(journey__campaign=campaign)
    }

    def fail_program_save(_program, *args, **kwargs):
        raise RuntimeError("injected GrowthProgram persistence failure")

    monkeypatch.setattr(GrowthProgram, "save", fail_program_save)

    with pytest.raises(RuntimeError, match="injected GrowthProgram persistence failure"):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:program-save-failure:v1",
            evaluation_at=evaluation_at,
        )

    experiment.refresh_from_db()
    campaign.refresh_from_db()
    hypothesis.refresh_from_db()
    persisted_followups = {
        schedule.id: (schedule.status, schedule.stop_reason, schedule.completed_followups)
        for schedule in FollowupSchedule.objects.filter(journey__campaign=campaign)
    }
    assert campaign.status == AutopilotCampaignStatus.RUNNING
    assert campaign.completed_at is None
    assert experiment.status == MarketExperimentStatus.RUNNING
    assert experiment.completed_at is None
    assert "graduation_evaluation" not in experiment.statistics
    assert "graduation_decision" not in experiment.statistics
    assert hypothesis.status == ProductMarketHypothesisStatus.TESTING
    assert persisted_followups == original_followups
    assert not GraduationDecision.objects.filter(experiment=experiment).exists()
    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()
    assert not Handoff.objects.filter(
        subject_type="MARKET_EXPERIMENT",
        subject_id=experiment.id,
        handoff_type=HandoffType.GRADUATION_REVIEW,
    ).exists()
    assert providers.external_side_effect_count == 0


def test_graduation_rejects_a_different_operation_key_after_evaluation_freeze() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-operation-key-conflict"
    )
    graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:original:v1",
        evaluation_at=evaluation_at,
    )

    with pytest.raises(
        GraduationServiceError,
        match="GRADUATION_OPERATION_KEY_REUSED",
    ):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:conflict:v1",
            evaluation_at=evaluation_at,
        )

    assert GraduationDecision.objects.filter(experiment=experiment).count() == 1
    assert GrowthProgram.objects.filter(source_experiment=experiment).count() == 1
    assert providers.external_side_effect_count == 0


def test_graduation_fails_closed_when_runtime_binding_is_not_running() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-binding-fence"
    )
    TeamRuntimeBinding.objects.filter(id=experiment.runtime_binding_id).update(
        observed_state=RuntimeObservedState.STOPPED
    )

    with pytest.raises(
        GraduationServiceError,
        match="GRADUATION_RUNTIME_FENCE_MISMATCH",
    ):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:binding-fence:v1",
            evaluation_at=evaluation_at,
        )

    experiment.refresh_from_db()
    assert experiment.status == MarketExperimentStatus.RUNNING
    assert not GraduationDecision.objects.filter(experiment=experiment).exists()
    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()
    assert providers.external_side_effect_count == 0


def test_graduation_fails_closed_when_mandate_is_paused() -> None:
    graph, providers, experiment, mandate, evaluation_at = _completed_subject(
        "graduation-mandate-fence"
    )
    mandate.status = MandateStatus.PAUSED
    mandate.save(update_fields=["status", "updated_at"])

    with pytest.raises(
        GraduationServiceError,
        match="GRADUATION_MANDATE_FENCE_MISMATCH",
    ):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:mandate-fence:v1",
            evaluation_at=evaluation_at,
        )

    experiment.refresh_from_db()
    assert experiment.status == MarketExperimentStatus.RUNNING
    assert not GraduationDecision.objects.filter(experiment=experiment).exists()
    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()
    assert providers.external_side_effect_count == 0


def test_fresh_graduation_requires_an_explicit_persisted_logical_checkpoint() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-clock-required"
    )

    with pytest.raises(
        GraduationServiceError,
        match="GRADUATION_EVALUATION_CLOCK_REQUIRED",
    ):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:clock-required:v1",
        )
    with pytest.raises(
        GraduationServiceError,
        match="GRADUATION_EVALUATION_TIME_UNREACHABLE",
    ):
        graduate_dry_run_experiment(
            organization_id=graph["organization"].id,
            experiment_id=experiment.id,
            operation_key="graduation:clock-future:v1",
            evaluation_at=evaluation_at + timedelta(hours=1),
        )

    experiment.refresh_from_db()
    assert experiment.status == MarketExperimentStatus.RUNNING
    assert "graduation_evaluation" not in experiment.statistics
    assert not GraduationDecision.objects.filter(experiment=experiment).exists()
    assert providers.external_side_effect_count == 0


def test_missing_mandatory_account_gate_routes_graduation_to_review() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-missing-account-gate"
    )
    delivered_journey_id = (
        DeliveryAttempt.objects.filter(
            journey__campaign__experiment=experiment,
            status=DeliveryAttemptStatus.DELIVERED,
        )
        .values_list("journey_id", flat=True)
        .first()
    )
    GateResult.objects.filter(
        journey_id=delivered_journey_id,
        gate_code="APPLICATION_TECHNICAL_FIT",
    ).delete()

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:missing-account-gate:v1",
        evaluation_at=evaluation_at,
    )

    assert result.decision is GraduationDecisionKind.REVIEW
    assert "TECHNICAL_GATE_UNKNOWN" in result.reason_codes
    assert result.growth_program_id is None
    assert providers.external_side_effect_count == 0


def test_missing_delivery_budget_receipt_cannot_promote() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-missing-budget-receipt"
    )
    attempt = DeliveryAttempt.objects.filter(
        journey__campaign__experiment=experiment,
        status=DeliveryAttemptStatus.DELIVERED,
    ).first()
    BudgetReservation.objects.filter(delivery_attempt=attempt).delete()

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:missing-budget-receipt:v1",
        evaluation_at=evaluation_at,
    )

    assert result.decision is GraduationDecisionKind.REVIEW
    assert "UNIT_ECONOMICS_UNKNOWN" in result.reason_codes
    assert result.growth_program_id is None
    assert providers.external_side_effect_count == 0


def test_mismatched_delivery_budget_receipt_stops_graduation() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-bad-budget-receipt"
    )
    attempt = DeliveryAttempt.objects.filter(
        journey__campaign__experiment=experiment,
        status=DeliveryAttemptStatus.DELIVERED,
    ).first()
    BudgetReservation.objects.filter(delivery_attempt=attempt).update(
        status=ReservationStatus.RELEASED
    )

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:bad-budget-receipt:v1",
        evaluation_at=evaluation_at,
    )

    assert result.decision is GraduationDecisionKind.STOP
    assert "UNIT_ECONOMICS_INVALID" in result.reason_codes
    assert result.growth_program_id is None
    assert providers.external_side_effect_count == 0


def test_historical_page_and_message_lifecycle_changes_do_not_rewrite_send_audit() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-historical-lifecycle"
    )
    PersonalizedPageVersion.objects.filter(journey__campaign__experiment=experiment).update(
        status="DISABLED",
        disabled_at=evaluation_at + timedelta(seconds=1),
    )
    MessageVersion.objects.filter(journey__campaign__experiment=experiment).update(
        status="SUPERSEDED"
    )

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:historical-lifecycle:v1",
        evaluation_at=evaluation_at,
    )

    assert result.decision is GraduationDecisionKind.PROMOTE
    assert result.reason_codes == ("GRADUATION_GATES_PASSED",)
    assert providers.external_side_effect_count == 0


def test_review_replay_uses_immutable_result_ref_after_handoff_resolution() -> None:
    graph, providers, experiment, mandate, evaluation_at = _completed_subject(
        "graduation-resolved-review-replay"
    )
    mandate.allow_auto_promote = False
    mandate.save(update_fields=["allow_auto_promote", "updated_at"])
    command = {
        "organization_id": graph["organization"].id,
        "experiment_id": experiment.id,
        "operation_key": "graduation:resolved-review-replay:v1",
        "evaluation_at": evaluation_at,
    }
    first = graduate_dry_run_experiment(**command)
    Handoff.objects.filter(id=first.review_handoff_id).update(
        status=HandoffStatus.RESOLVED,
        resolved_at=evaluation_at + timedelta(minutes=1),
    )

    replay = graduate_dry_run_experiment(**command)

    assert replay.created is False
    assert replay.graduation_decision_id == first.graduation_decision_id
    assert replay.review_handoff_id == first.review_handoff_id
    assert replay.decision is GraduationDecisionKind.REVIEW
    assert providers.external_side_effect_count == 0


def test_unsubscribe_audit_detects_post_event_submission_in_another_campaign() -> None:
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-cross-journey-unsubscribe"
    )
    source_campaign = AutopilotCampaign.objects.get(experiment=experiment)
    source_journey = ProspectJourney.objects.get(
        campaign=source_campaign,
        normalized_account_key="sim-account-004",
    )
    source_attempt = DeliveryAttempt.objects.filter(
        journey=source_journey,
        status=DeliveryAttemptStatus.DELIVERED,
    ).first()
    assert source_attempt is not None

    second_campaign = copy.copy(source_campaign)
    second_campaign.id = uuid4()
    second_campaign._state.adding = True
    second_campaign.operation_key = "graduation-cross-journey:campaign-2:v1"
    second_campaign.request_fingerprint = f"sha256:{'d' * 64}"
    second_campaign.batch_ordinal = 2
    second_campaign.statistics = {}
    second_campaign.save(force_insert=True)

    second_journey = copy.copy(source_journey)
    second_journey.id = uuid4()
    second_journey._state.adding = True
    second_journey.campaign = second_campaign
    second_journey.personalized_page_version = None
    second_journey.latest_policy_decision = None
    second_journey.latest_delivery_attempt = None
    second_journey.latest_engagement_event = None
    second_journey.followup_schedule = None
    second_journey.handoff = None
    second_journey.version = 1
    second_journey.save(force_insert=True)

    source_endpoint = source_attempt.channel_endpoint
    endpoint = copy.copy(source_endpoint)
    endpoint.id = uuid4()
    endpoint._state.adding = True
    endpoint.journey = second_journey
    endpoint.save(force_insert=True)

    source_page = source_attempt.message_version.page_version
    page = copy.copy(source_page)
    page.id = uuid4()
    page._state.adding = True
    page.journey = second_journey
    page.campaign = second_campaign
    page.save(force_insert=True)

    source_message = source_attempt.message_version
    message = copy.copy(source_message)
    message.id = uuid4()
    message._state.adding = True
    message.journey = second_journey
    message.page_version = page
    message.save(force_insert=True)

    source_policy = source_attempt.policy_decision
    policy = copy.copy(source_policy)
    policy.id = uuid4()
    policy._state.adding = True
    policy.journey = second_journey
    policy.save(force_insert=True)

    post_unsubscribe_attempt = copy.copy(source_attempt)
    post_unsubscribe_attempt.id = uuid4()
    post_unsubscribe_attempt._state.adding = True
    post_unsubscribe_attempt.journey = second_journey
    post_unsubscribe_attempt.channel_endpoint = endpoint
    post_unsubscribe_attempt.message_version = message
    post_unsubscribe_attempt.policy_decision = policy
    post_unsubscribe_attempt.logical_operation_id = uuid4()
    post_unsubscribe_attempt.idempotency_key = "graduation-cross-journey:post-unsubscribe-submit:v1"
    post_unsubscribe_attempt.authorization_fence = ""
    post_unsubscribe_attempt.authorization_fence_version = 0
    post_unsubscribe_attempt.authorization_fence_document = {}
    post_unsubscribe_attempt.provider_delivery_ref = ""
    post_unsubscribe_attempt.provider_receipt_ref = ""
    post_unsubscribe_attempt.status = DeliveryAttemptStatus.PREPARED
    post_unsubscribe_attempt.submitted_at = None
    post_unsubscribe_attempt.completed_at = None
    post_unsubscribe_attempt.error_code = ""
    post_unsubscribe_attempt.save(force_insert=True)
    fence_document = {
        "schema_version": "showra.growth.delivery-authorization-fence.v2",
        "attempt_id": str(post_unsubscribe_attempt.id),
        "organization_id": str(post_unsubscribe_attempt.organization_id),
        "execution_mode": post_unsubscribe_attempt.execution_mode,
        "test_fixture": "post-unsubscribe-audit-case",
    }
    post_unsubscribe_attempt.authorization_fence_document = fence_document
    post_unsubscribe_attempt.authorization_fence_version = 2
    post_unsubscribe_attempt.authorization_fence = canonical_sha256(fence_document)
    post_unsubscribe_attempt.status = DeliveryAttemptStatus.SUBMITTED
    post_unsubscribe_attempt.submitted_at = providers.fixture.origin + timedelta(hours=5)
    post_unsubscribe_attempt.save(
        update_fields=[
            "authorization_fence",
            "authorization_fence_version",
            "authorization_fence_document",
            "status",
            "submitted_at",
            "updated_at",
        ]
    )
    post_unsubscribe_attempt.status = DeliveryAttemptStatus.FAILED
    post_unsubscribe_attempt.completed_at = providers.fixture.origin + timedelta(hours=5)
    post_unsubscribe_attempt.error_code = "INJECTED_POST_UNSUBSCRIBE_AUDIT_CASE"
    post_unsubscribe_attempt.save(
        update_fields=["status", "completed_at", "error_code", "updated_at"]
    )

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:cross-journey-unsubscribe:v1",
        evaluation_at=evaluation_at,
    )
    decision = GraduationDecision.objects.get(id=result.graduation_decision_id)

    assert result.decision is GraduationDecisionKind.STOP
    assert "UNHANDLED_UNSUBSCRIBE" in result.reason_codes
    assert decision.risk_metrics["unhandled_unsubscribe_count"] == 1
    assert providers.external_side_effect_count == 0
