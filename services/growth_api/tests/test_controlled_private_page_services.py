from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

import tests.test_canonical_account_supplements as canonical_supplement_tests
from experiments.models import AutopilotCampaign, MarketExperiment
from growth_runtime import tasks as growth_tasks
from growth_runtime.controlled_private_page_content_contracts import (
    ControlledPrivatePageProposalWriteV1,
    hydrate_controlled_private_page_proposal_v1,
)
from growth_runtime.controlled_private_page_content_production import (
    DjangoControlledPrivatePageContentRuntimePortV1,
)
from growth_runtime.controlled_private_page_receipt_operations import (
    ControlledPrivatePageReceiptOperationError,
    execute_controlled_private_page_disable_v1,
    inspect_controlled_private_page_v1,
    preflight_controlled_private_page_disable_v1,
)
from growth_runtime.live_page_content_contracts import (
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_research_official_document_authority import (
    CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
    CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1,
    CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1,
    resolve_controlled_private_page_authority_v1,
)
from journeys.canonical_account_supplements import (
    CanonicalAccountSupplementError,
    CanonicalSupplementFactStateV1,
    build_canonical_research_review_source_bindings,
    materialize_canonical_account_supplement,
)
from journeys.controlled_private_page_content_services import (
    ControlledPrivatePageContentError,
    load_accepted_controlled_private_page_content_plan,
    load_controlled_private_page_content_input,
    persist_controlled_private_page_content_plan,
    prepare_controlled_private_page_content_run,
)
from journeys.controlled_private_page_services import (
    ControlledPrivatePageError,
    drain_controlled_private_page_disable_outbox,
    materialize_controlled_private_page,
    prepare_controlled_private_page_case,
)
from journeys.models import (
    CampaignDeliveryAuthorization,
    ChannelEndpoint,
    ControlledPrivatePageCase,
    ControlledPrivatePageDisableOutbox,
    ControlledPrivatePageDisableStatus,
    ControlledPrivatePagePreviewVersion,
    DeliveryAttempt,
    MessageVersion,
    ProspectJourney,
)
from market_research.models import LiveShadowStudy
from providers.contracts import (
    ControlledPrivatePageVersionResultV1,
    PageCapabilities,
    PageValidationResult,
    ProviderDescriptor,
    ProviderKind,
    PublishedPage,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import PageStatus as ProviderPageStatus
from team_runtime.models import TeamRun, TeamRunOutcome, TeamRunStatus, TeamWorkItem
from tests.test_canonical_account_supplements import (
    _committed_issuer_profile_for_decision,
    _committed_registry_for_decision,
    _completed_direct_only_graph,
    _source_bindings,
)

pytestmark = pytest.mark.django_db


class _RecordingControlledPageProvider:
    def __init__(self) -> None:
        self.requests = []
        self.calls: list[str] = []
        self.page_version_id = str(uuid4())
        self.preview_ref = f"/s/{'A' * 24}"
        self.content_hash = f"sha256:{'9' * 64}"
        self.created_at = None

    def capabilities(self) -> PageCapabilities:
        return PageCapabilities(
            descriptor=ProviderDescriptor(
                provider_id=CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
                provider_version=CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1,
                provider_kind=ProviderKind.SHOWRA_PAGE,
                supported_modes=(ProviderExecutionMode.LIVE,),
                simulation=False,
                network_access=True,
                customer_side_effects=False,
            ),
            supports_webhook=False,
            supports_public_publish=False,
            supports_controlled_preview=True,
            templates=(CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1,),
        )

    def create_controlled_private_page(self, request):
        self.calls.append("CREATE")
        self.requests.append(request)
        self.created_at = timezone.now()
        return ControlledPrivatePageVersionResultV1(
            page_version_id=self.page_version_id,
            provider_id=CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
            subject_id=request.subject_id,
            subject_version=request.subject_version,
            subject_content_hash=request.subject_content_hash,
            authority_hash=request.authority_hash,
            study_research_scope_hash=request.study_research_scope_hash,
            qualification_supplement_hash=request.qualification_supplement_hash,
            content_plan_artifact_ref=request.content_plan_artifact_ref,
            content_plan_artifact_hash=request.content_plan_artifact_hash,
            content_plan_application_ref=request.content_plan_application_ref,
            content_plan_application_hash=request.content_plan_application_hash,
            admission_class=request.admission_class,
            unknown_gate_codes=request.unknown_gate_codes,
            review_intent=request.review_intent,
            application_fit_gate_outcome=request.application_fit_gate_outcome,
            status=ProviderPageStatus.GENERATED,
            template_version=request.template_version,
            content_hash=self.content_hash,
            controlled_preview_ref=self.preview_ref,
            created_at=self.created_at,
        )

    def publish(self, page_version_id: str) -> PublishedPage:
        assert page_version_id == self.page_version_id
        self.calls.append("CONTROLLED_PUBLISH")
        return PublishedPage(
            page_version_id=page_version_id,
            provider_id=CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
            status=ProviderPageStatus.VALIDATING,
            controlled_preview_ref=self.preview_ref,
            published_at=self.created_at,
            simulation=False,
            content_hash=self.content_hash,
        )

    def validate(self, page_version_id: str) -> PageValidationResult:
        assert page_version_id == self.page_version_id
        self.calls.append("VALIDATE")
        return PageValidationResult(
            page_version_id=page_version_id,
            provider_id=CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
            status=ProviderPageStatus.READY,
            reachable=True,
            reason_codes=("CONTROLLED_PRIVATE_PREVIEW_READY",),
            validated_at=self.created_at,
            content_hash=self.content_hash,
        )

    def disable(self, page_version_id: str, reason: str) -> None:
        self.calls.append(f"DISABLE:{page_version_id}:{reason}")


@pytest.fixture
def committed_profile_boundary(monkeypatch):
    """Reuse the exact-op consumer stub; this is not LIVE runtime evidence."""

    boundary = canonical_supplement_tests._committed_issuer_profile_consumer_boundary.__wrapped__(
        monkeypatch
    )
    next(boundary)
    try:
        yield
    finally:
        with pytest.raises(StopIteration):
            next(boundary)


def _configure_page_authority(study: LiveShadowStudy):
    study = LiveShadowStudy.objects.select_related(
        "mandate",
        "product_market_hypothesis",
    ).get(id=study.id)
    authority = resolve_controlled_private_page_authority_v1(study.mandate.portfolio_scope)
    assert authority is not None
    assert authority.allowed_regions == (study.product_market_hypothesis.geographic_region,)
    assert authority.allowed_account_types == (study.product_market_hypothesis.target_account_type,)
    assert study.mandate.allowed_channels == []
    assert study.mandate.daily_delivery_limit == 0
    assert study.mandate.total_budget == 0
    assert study.budget_limit_micros == 0
    assert study.reserved_cost_micros == 0
    assert study.charged_cost_micros == 0
    return authority


def test_current_deterministic_profile_keeps_three_unknowns_and_blocks_page_case(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    """The exact partial ledger blocks strict admission but permits evidence review."""

    organization, run, _entity, decision = _completed_direct_only_graph(
        "private-page-current-safe-block",
        tmp_path,
        controlled_private_page=True,
    )
    study = LiveShadowStudy.objects.select_related("product_market_hypothesis").get(id=run.study_id)
    authority = _configure_page_authority(study)
    committed_profile = _committed_issuer_profile_for_decision(decision)
    committed_registry = _committed_registry_for_decision(
        decision,
        profile=committed_profile,
    )
    bindings = build_canonical_research_review_source_bindings(
        organization_id=organization.id,
        decision_id=decision.id,
        registry_attempt_id=committed_registry.registry_attempt_id,
        issuer_profile_attempt_id=committed_profile.profile_attempt_id,
        issuer_profile_candidate_observation_id=(committed_profile.candidate_observation_id),
    )
    assert {
        code
        for code, fact in bindings.facts.items()
        if fact.state == CanonicalSupplementFactStateV1.UNKNOWN
    } == {"ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"}
    supplement = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=bindings,
    )

    with pytest.raises(ControlledPrivatePageError) as captured:
        prepare_controlled_private_page_case(
            organization_id=organization.id,
            supplement_id=supplement.id,
            expected_supplement_hash=supplement.supplement_hash,
            expected_authority_hash=authority.content_hash,
        )

    assert captured.value.reason_code == "CONTROLLED_PRIVATE_PAGE_RESEARCH_REVIEW_INVALID"
    evidence_case = prepare_controlled_private_page_case(
        organization_id=organization.id,
        supplement_id=supplement.id,
        expected_supplement_hash=supplement.supplement_hash,
        expected_authority_hash=authority.content_hash,
        admission_class="EVIDENCE_REVIEW",
    )
    page_case = ControlledPrivatePageCase.objects.get(id=evidence_case.case_id)
    assert page_case.admission_class == "EVIDENCE_REVIEW"
    assert page_case.account_type == "UNKNOWN"
    assert page_case.recipient_label == ""
    assert page_case.case_document["unknown_gate_codes"] == [
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    ]
    assert page_case.case_document["qualification_grant"] is False
    assert page_case.case_document["interaction_authorization"] == "NONE"
    assert evidence_case.six_gate_outcome == "REVIEW"
    with pytest.raises(
        ControlledPrivatePageContentError,
        match="ACCEPTED_PLAN_REQUIRED",
    ):
        load_accepted_controlled_private_page_content_plan(case=page_case)

    prepared = prepare_controlled_private_page_content_run(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    work_item = TeamWorkItem.objects.get(id=prepared.run_input.work_item_ref.split(":", 1)[1])
    assert work_item.model_snapshot == prepared.run_input.model_bundle_version
    assert prepared.run_input.model_bundle_version == (
        f"llm-model-manifest:{prepared.run_input.model_manifest_hash}"
    )
    content_input = load_controlled_private_page_content_input(prepared.run_input)
    assert content_input.admission_class == "EVIDENCE_REVIEW"
    assert content_input.unknown_codes == (
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    )
    proposal = hydrate_controlled_private_page_proposal_v1(
        content_input,
        LandingSemanticDecisionV1(
            selected_claim_ordinals=(1,),
            page_emphasis=PageEmphasisV1.EVIDENCE_TRACEABILITY,
            cta_intent=LandingCTAIntentV1.DRAWING_REVIEW,
            unknown_disclosure=UnknownDisclosureV1.EXPLICIT_BOTH,
        ),
    )
    plan_receipt = persist_controlled_private_page_content_plan(
        ControlledPrivatePageProposalWriteV1(
            run_input=prepared.run_input,
            proposal=proposal,
            proposal_hash=canonical_live_page_content_hash(proposal),
        )
    )
    accepted = load_accepted_controlled_private_page_content_plan(case=page_case)
    assert plan_receipt.target_entity_type == "ControlledPrivatePageCase"
    assert plan_receipt.page_provider_call_count == 0
    assert plan_receipt.provider_send_count == 0
    assert accepted.artifact.status == "ACCEPTED"
    assert accepted.artifact.model_snapshot == prepared.run_input.model_bundle_version
    assert str(accepted.application.target_entity_id) == str(page_case.id)
    provider = _RecordingControlledPageProvider()
    with override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN="https://preview.showra.example.cn"):
        materialized = materialize_controlled_private_page(
            organization_id=organization.id,
            case_id=page_case.id,
            page_provider=provider,
            controlled_preview_origin="https://preview.showra.example.cn",
        )
    assert materialized.status == "READY"
    assert materialized.public_access is False
    assert materialized.delivery_authorization == "NONE"
    assert materialized.buyer_label_authorization == "NONE"
    assert materialized.customer_side_effects is False
    assert provider.calls == ["CREATE", "CONTROLLED_PUBLISH", "VALIDATE"]
    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert request.admission_class == "EVIDENCE_REVIEW"
    assert request.unknown_gate_codes == (
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    )
    assert request.recipient_label == ""
    assert request.interaction_authorization == "NONE"
    assert "账户类型、应用技术适配与排除项均尚未核实" in request.modules[0].body
    preview = ControlledPrivatePagePreviewVersion.objects.get(id=materialized.preview_version_id)
    assert DjangoControlledPrivatePageContentRuntimePortV1._complete_run(
        run_id=prepared.run_input.team_run_id.split(":", 1)[1],
        preview=preview,
    )
    ready_inspection = inspect_controlled_private_page_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert ready_inspection.preview_version_id == str(materialized.preview_version_id)
    assert ready_inspection.preview_url == (
        "https://preview.showra.example.cn" + provider.preview_ref
    )

    def assert_page_inspection_rejects_tamper(update) -> None:
        """An immutable-row guard or the receipt inspector must fail closed."""

        with transaction.atomic():
            try:
                update()
            except DatabaseError:
                transaction.set_rollback(True)
                return
            with pytest.raises(ControlledPrivatePageReceiptOperationError):
                inspect_controlled_private_page_v1(
                    organization_id=organization.id,
                    case_id=page_case.id,
                )
            transaction.set_rollback(True)

    content_run_id = prepared.run_input.team_run_id.split(":", 1)[1]
    assert_page_inspection_rejects_tamper(
        lambda: TeamRun.objects.filter(id=content_run_id).update(
            status=TeamRunStatus.RUNNING,
            outcome=TeamRunOutcome.BLOCKED,
            completed_at=None,
        )
    )
    assert_page_inspection_rejects_tamper(
        lambda: TeamRun.objects.filter(id=content_run_id).update(
            status=TeamRunStatus.FAILED,
            outcome=TeamRunOutcome.DEGRADED,
        )
    )
    # provider_binding_version is not in the receipt's hand-written subset;
    # this proves the full model revalidation is part of the inspection fence.
    assert_page_inspection_rejects_tamper(
        lambda: ControlledPrivatePagePreviewVersion.objects.filter(id=preview.id).update(
            provider_binding_version="forged-provider-binding",
        )
    )
    with CaptureQueriesContext(connection) as captured:
        preflight = preflight_controlled_private_page_disable_v1(
            organization_id=organization.id,
            case_id=page_case.id,
            preview_version_id=materialized.preview_version_id,
            reason_code="OPERATOR_DISABLED",
        )
    assert not any(
        query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        for query in captured.captured_queries
    )
    assert preflight.state == "READY"
    with patch(
        "growth_runtime.controlled_private_page_receipt_operations._inspection_checked_at",
        return_value=page_case.expires_at + timedelta(seconds=1),
    ):
        expired_inspection = inspect_controlled_private_page_v1(
            organization_id=organization.id,
            case_id=page_case.id,
        )
    assert expired_inspection.preview_url is None
    assert expired_inspection.preview_accessible is False
    execution = execute_controlled_private_page_disable_v1(
        organization_id=organization.id,
        case_id=page_case.id,
        preview_version_id=materialized.preview_version_id,
        reason_code="OPERATOR_DISABLED",
    )
    assert execution.local_disable_written is True
    assert execution.final_inspection.preview_status == "BLOCKED"
    assert execution.final_inspection.preview_url is None
    with pytest.raises(
        ControlledPrivatePageReceiptOperationError,
        match="CONTROLLED_PAGE_DISABLE_REASON_MISMATCH",
    ):
        preflight_controlled_private_page_disable_v1(
            organization_id=organization.id,
            case_id=page_case.id,
            preview_version_id=materialized.preview_version_id,
            reason_code="MANDATE_PAUSED",
        )
    replay = execute_controlled_private_page_disable_v1(
        organization_id=organization.id,
        case_id=page_case.id,
        preview_version_id=materialized.preview_version_id,
        reason_code="OPERATOR_DISABLED",
    )
    assert replay.local_disable_written is False
    assert replay.final_inspection.preview_status == "BLOCKED"
    assert execution.final_inspection.disable_outbox_id is not None
    ControlledPrivatePageDisableOutbox.objects.filter(
        id=execution.final_inspection.disable_outbox_id
    ).update(
        status=ControlledPrivatePageDisableStatus.IN_PROGRESS,
        claimed_at=timezone.now() - timedelta(minutes=11),
    )
    enqueued: list[str] = []
    monkeypatch.setattr(
        growth_tasks.drain_controlled_private_page_disable_outbox_task,
        "delay",
        enqueued.append,
    )
    reconcile = growth_tasks.reconcile_controlled_private_page_disable_outboxes_task(limit=10)
    assert reconcile["enqueued_disable_count"] == 1
    assert enqueued == [str(execution.final_inspection.disable_outbox_id)]
    disabled = drain_controlled_private_page_disable_outbox(
        outbox_id=execution.final_inspection.disable_outbox_id,
        page_provider=provider,
    )
    assert disabled.local_status == "DISABLED"
    assert disabled.provider_disabled is True
    assert provider.calls[-1] == (f"DISABLE:{provider.page_version_id}:OPERATOR_DISABLED")
    disabled_inspection = inspect_controlled_private_page_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert disabled_inspection.preview_status == "DISABLED"
    assert disabled_inspection.preview_url is None
    assert not MarketExperiment.objects.filter(organization=organization).exists()
    assert not AutopilotCampaign.objects.filter(organization=organization).exists()
    assert not ProspectJourney.objects.filter(organization=organization).exists()
    assert not CampaignDeliveryAuthorization.objects.filter(organization=organization).exists()
    assert not ChannelEndpoint.objects.filter(organization=organization).exists()
    assert not MessageVersion.objects.filter(organization=organization).exists()
    assert not DeliveryAttempt.objects.filter(organization=organization).exists()


def test_caller_cannot_overclaim_account_type_or_exclusion_to_unlock_page(
    tmp_path,
    committed_profile_boundary,
) -> None:
    organization, run, _entity, decision = _completed_direct_only_graph(
        "private-page-caller-overclaim-block",
        tmp_path,
        controlled_private_page=True,
    )
    _configure_page_authority(run.study)
    caller_overclaim = _source_bindings(
        decision=decision,
        state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
        application_state=CanonicalSupplementFactStateV1.UNKNOWN,
    )

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=caller_overclaim,
        )

    assert captured.value.reason_code == ("CANONICAL_SUPPLEMENT_ACCOUNT_FACTS_NOT_DETERMINISTIC")
    assert not ControlledPrivatePageCase.objects.filter(organization=organization).exists()
