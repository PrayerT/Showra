from __future__ import annotations

import asyncio
import json
from io import StringIO
from uuid import UUID, uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone

import tests.test_canonical_account_supplements as canonical_supplement_tests
from growth_runtime import tasks as growth_tasks
from growth_runtime.controlled_private_page_content_contracts import (
    ControlledPrivatePageProposalWriteV1,
    hydrate_controlled_private_page_proposal_v1,
)
from growth_runtime.controlled_private_page_content_dispatch_operation import (
    ControlledPrivatePageContentDispatchOperationError,
    execute_controlled_private_page_content_dispatch_v1,
    preflight_controlled_private_page_content_dispatch_v1,
)
from growth_runtime.controlled_private_page_content_dispatcher import (
    _record_first_run_id,
    prepare_and_dispatch_controlled_private_page_content_v1,
)
from growth_runtime.controlled_private_page_content_production import (
    DjangoControlledPrivatePageContentRuntimePortV1,
)
from growth_runtime.live_page_content_contracts import (
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_research_official_document_authority import (
    resolve_controlled_private_page_authority_v1,
)
from journeys.canonical_account_supplements import (
    build_canonical_research_review_source_bindings,
    materialize_canonical_account_supplement,
)
from journeys.controlled_private_page_content_services import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
    load_controlled_private_page_content_input,
    persist_controlled_private_page_content_plan,
    prepare_controlled_private_page_content_run,
)
from journeys.controlled_private_page_services import (
    materialize_controlled_private_page,
    prepare_controlled_private_page_case,
)
from journeys.models import ControlledPrivatePageCase, ControlledPrivatePagePreviewVersion
from market_research.models import LiveShadowStudy
from team_runtime.models import (
    AgentArtifact,
    ArtifactApplication,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItem,
)
from tests.test_canonical_account_supplements import (
    _committed_issuer_profile_for_decision,
    _committed_registry_for_decision,
    _completed_direct_only_graph,
)
from tests.test_controlled_private_page_services import _RecordingControlledPageProvider

pytestmark = pytest.mark.django_db


@pytest.fixture
def committed_profile_boundary(monkeypatch):
    boundary = canonical_supplement_tests._committed_issuer_profile_consumer_boundary.__wrapped__(
        monkeypatch
    )
    next(boundary)
    try:
        yield
    finally:
        with pytest.raises(StopIteration):
            next(boundary)


def _page_case(tmp_path, *, suffix: str) -> tuple[object, ControlledPrivatePageCase]:
    organization, run, _entity, decision = _completed_direct_only_graph(
        f"controlled-content-dispatch-{suffix}",
        tmp_path,
        controlled_private_page=True,
    )
    study = LiveShadowStudy.objects.select_related("mandate").get(id=run.study_id)
    authority = resolve_controlled_private_page_authority_v1(study.mandate.portfolio_scope)
    assert authority is not None
    profile = _committed_issuer_profile_for_decision(decision)
    registry = _committed_registry_for_decision(decision, profile=profile)
    bindings = build_canonical_research_review_source_bindings(
        organization_id=organization.id,
        decision_id=decision.id,
        registry_attempt_id=registry.registry_attempt_id,
        issuer_profile_attempt_id=profile.profile_attempt_id,
        issuer_profile_candidate_observation_id=profile.candidate_observation_id,
    )
    supplement = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=bindings,
    )
    result = prepare_controlled_private_page_case(
        organization_id=organization.id,
        supplement_id=supplement.id,
        expected_supplement_hash=supplement.supplement_hash,
        expected_authority_hash=authority.content_hash,
        admission_class="EVIDENCE_REVIEW",
    )
    return organization, ControlledPrivatePageCase.objects.get(id=result.case_id)


def _counts() -> tuple[int, ...]:
    return (
        TeamRun.objects.count(),
        TeamWorkItem.objects.count(),
        AgentArtifact.objects.count(),
        ArtifactApplication.objects.count(),
        ControlledPrivatePagePreviewVersion.objects.count(),
    )


class _ImmediateResult:
    def __init__(self, value: dict[str, object]) -> None:
        self.value = value

    def get(self) -> dict[str, object]:
        return self.value


class _RejectingTemporalClient:
    def __init__(self) -> None:
        self.start_calls = 0

    async def start_workflow(self, *_args, **_kwargs):
        self.start_calls += 1
        raise AssertionError("drifted graph reached Temporal")


def _install_recording_dispatch(monkeypatch, calls: list[tuple[str, str]]) -> None:
    def apply(*, args, throw):
        assert throw is True
        organization_id, case_id = args
        calls.append((organization_id, case_id))
        preparation = prepare_controlled_private_page_content_run(
            organization_id=UUID(organization_id),
            case_id=UUID(case_id),
        )
        first_run_id = f"temporal-first-{len(calls)}"
        _record_first_run_id(
            preparation.run_input.team_run_id,
            preparation.run_input.workflow_id,
            first_run_id,
        )
        return _ImmediateResult(
            {
                "organization_id": preparation.run_input.organization_id,
                "page_case_ref": preparation.run_input.page_case_ref,
                "team_run_id": preparation.run_input.team_run_id,
                "workflow_id": preparation.run_input.workflow_id,
                "first_execution_run_id": first_run_id,
                "prepared_run_created": preparation.created,
                "temporal_dispatch_call_count": 1,
                "agent_executed_in_dispatcher": False,
                "provider_call_count": 0,
                "provider_send_count": 0,
                "customer_side_effect_count": 0,
            }
        )

    monkeypatch.setattr(growth_tasks.dispatch_controlled_private_page_content_task, "apply", apply)


def test_check_only_is_ref_bound_read_only_and_cross_org_fails(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    organization, page_case = _page_case(tmp_path, suffix="check")
    before = _counts()
    output = StringIO()
    call_command(
        "dispatch_controlled_private_page_content",
        organization_id=str(organization.id),
        case_id=str(page_case.id),
        check_only=True,
        stdout=output,
    )
    document = json.loads(output.getvalue())
    assert document["mode"] == "CHECK_ONLY"
    assert document["preflight"]["state"] == "READY"
    assert document["preflight"]["reason_code"] == "CONTENT_RUN_NOT_PREPARED"
    assert document["temporal_dispatch_call_count"] == 0
    assert document["page_provider_call_count_in_dispatcher"] == 0
    assert document["provider_send_count"] == 0
    assert document["customer_side_effect_count"] == 0
    assert _counts() == before

    with pytest.raises(CommandError, match="DISPATCH_CASE_NOT_FOUND"):
        call_command(
            "dispatch_controlled_private_page_content",
            organization_id=str(uuid4()),
            case_id=str(page_case.id),
            check_only=True,
        )
    assert _counts() == before
    monkeypatch.setattr(
        growth_tasks.dispatch_controlled_private_page_content_task,
        "apply",
        lambda **_kwargs: pytest.fail("disabled lane must not dispatch"),
    )
    with (
        override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=False),
        pytest.raises(
            ControlledPrivatePageContentDispatchOperationError,
            match="DISPATCH_DISABLED",
        ),
    ):
        execute_controlled_private_page_content_dispatch_v1(
            organization_id=organization.id,
            case_id=page_case.id,
        )
    assert _counts() == before


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_execute_dispatches_once_then_already_is_zero_call(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    organization, page_case = _page_case(tmp_path, suffix="execute")
    calls: list[tuple[str, str]] = []
    _install_recording_dispatch(monkeypatch, calls)

    output = StringIO()
    call_command(
        "dispatch_controlled_private_page_content",
        organization_id=str(organization.id),
        case_id=str(page_case.id),
        execute_approved_content=True,
        stdout=output,
    )
    first = json.loads(output.getvalue())["execution"]
    assert first["state"] == "DISPATCHED"
    assert first["dispatch_task_call_count"] == 1
    assert first["temporal_dispatch_call_count"] == 1
    assert first["preflight"]["state"] == "READY"
    assert first["final_preflight"]["state"] == "ALREADY"
    assert first["final_preflight"]["reason_code"] == ("CONTENT_WORKFLOW_ALREADY_DISPATCHED")
    assert calls == [(str(organization.id), str(page_case.id))]
    page_case.refresh_from_db()
    assert page_case.case_content_hash == first["preflight"]["page_case_content_hash"]
    assert not AgentArtifact.objects.filter(
        artifact_type=CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1
    ).exists()
    assert not ArtifactApplication.objects.filter(
        application_type=CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1
    ).exists()
    assert ControlledPrivatePagePreviewVersion.objects.count() == 0

    with override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=False):
        second = execute_controlled_private_page_content_dispatch_v1(
            organization_id=organization.id,
            case_id=page_case.id,
        )
    assert second.state == "ALREADY"
    assert second.dispatch_task_call_count == 0
    assert second.temporal_dispatch_call_count == 0
    assert second.first_execution_run_id == first["first_execution_run_id"]
    assert calls == [(str(organization.id), str(page_case.id))]

    from growth_runtime import live_page_content_runtime

    async def reject_temporal_connect(**_kwargs):
        pytest.fail("ALREADY task must not connect to Temporal")

    monkeypatch.setattr(
        live_page_content_runtime,
        "connect_live_page_content_runtime_client_v1",
        reject_temporal_connect,
    )
    duplicate = growth_tasks.dispatch_controlled_private_page_content_task.run(
        str(organization.id),
        str(page_case.id),
    )
    assert duplicate["temporal_dispatch_call_count"] == 0
    assert duplicate["first_execution_run_id"] == first["first_execution_run_id"]
    assert calls == [(str(organization.id), str(page_case.id))]


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_prepared_without_receipt_retries_but_lineage_drift_never_dispatches(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    organization, page_case = _page_case(tmp_path, suffix="retry")
    preparation = prepare_controlled_private_page_content_run(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    retry = preflight_controlled_private_page_content_dispatch_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert retry.state == "READY"
    assert retry.reason_code == "CONTENT_RUN_PREPARED_NOT_DISPATCHED"
    load_controlled_private_page_content_input(preparation.run_input)
    lost_receipt = preflight_controlled_private_page_content_dispatch_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert lost_receipt.state == "READY"
    assert lost_receipt.reason_code == "CONTENT_DISPATCH_RECEIPT_RETRY_REQUIRED"

    work_item_id = preparation.run_input.work_item_ref.split(":", 1)[1]
    TeamWorkItem.objects.filter(id=work_item_id).update(input_refs=[])
    monkeypatch.setattr(
        growth_tasks.dispatch_controlled_private_page_content_task,
        "apply",
        lambda **_kwargs: pytest.fail("drifted lineage must not dispatch"),
    )
    with pytest.raises(
        ControlledPrivatePageContentDispatchOperationError,
        match="DISPATCH_WORK_ITEM_DRIFT",
    ):
        execute_controlled_private_page_content_dispatch_v1(
            organization_id=organization.id,
            case_id=page_case.id,
        )
    TeamWorkItem.objects.filter(id=work_item_id).update(
        input_refs=[
            preparation.run_input.mandate_ref,
            preparation.run_input.page_case_ref,
            preparation.run_input.qualification_projection_ref,
            preparation.run_input.product_snapshot_ref,
            preparation.run_input.model_bundle_version,
        ]
    )
    calls: list[tuple[str, str]] = []
    _install_recording_dispatch(monkeypatch, calls)
    reconciled = execute_controlled_private_page_content_dispatch_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert reconciled.state == "DISPATCHED"
    assert reconciled.prepared_run_created is False
    assert reconciled.preflight.reason_code == ("CONTENT_DISPATCH_RECEIPT_RETRY_REQUIRED")
    assert calls == [(str(organization.id), str(page_case.id))]


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_generic_task_noop_is_not_accepted_as_dispatch_success(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    organization, page_case = _page_case(tmp_path, suffix="generic-noop")
    calls: list[tuple[str, str]] = []

    def generic_noop(*, args, throw):
        assert throw is True
        calls.append(tuple(args))
        return _ImmediateResult({"status": "noop"})

    monkeypatch.setattr(
        growth_tasks.dispatch_controlled_private_page_content_task,
        "apply",
        generic_noop,
    )
    with pytest.raises(
        ControlledPrivatePageContentDispatchOperationError,
        match="DISPATCH_RECEIPT_INVALID",
    ):
        execute_controlled_private_page_content_dispatch_v1(
            organization_id=organization.id,
            case_id=page_case.id,
        )
    assert calls == [(str(organization.id), str(page_case.id))]
    assert not TeamRun.objects.filter(
        input_cursor=f"controlled-private-page-case:{page_case.id}"
    ).exists()


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_task_inner_revalidation_blocks_post_preflight_drift_before_temporal(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    organization, page_case = _page_case(tmp_path, suffix="task-toctou")
    client = _RejectingTemporalClient()

    def drift_then_run_task(*, args, throw):
        assert throw is True
        organization_id, case_id = args
        preparation = prepare_controlled_private_page_content_run(
            organization_id=UUID(organization_id),
            case_id=UUID(case_id),
        )
        work_item_id = preparation.run_input.work_item_ref.split(":", 1)[1]
        TeamWorkItem.objects.filter(id=work_item_id).update(required_artifact_schema={})
        asyncio.run(
            prepare_and_dispatch_controlled_private_page_content_v1(
                client=client,  # type: ignore[arg-type]
                organization_id=UUID(organization_id),
                case_id=UUID(case_id),
            )
        )
        pytest.fail("inner exact revalidation unexpectedly returned")

    monkeypatch.setattr(
        growth_tasks.dispatch_controlled_private_page_content_task,
        "apply",
        drift_then_run_task,
    )
    with pytest.raises(
        ControlledPrivatePageContentDispatchOperationError,
        match="DISPATCH_FAILED",
    ):
        execute_controlled_private_page_content_dispatch_v1(
            organization_id=organization.id,
            case_id=page_case.id,
        )
    assert client.start_calls == 0


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_completed_exact_content_and_preview_are_already_without_dispatch(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    organization, page_case = _page_case(tmp_path, suffix="complete")
    preparation = prepare_controlled_private_page_content_run(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    _record_first_run_id(
        preparation.run_input.team_run_id,
        preparation.run_input.workflow_id,
        "temporal-first-completed",
    )
    content_input = load_controlled_private_page_content_input(preparation.run_input)
    proposal = hydrate_controlled_private_page_proposal_v1(
        content_input,
        LandingSemanticDecisionV1(
            selected_claim_ordinals=(1,),
            page_emphasis=PageEmphasisV1.EVIDENCE_TRACEABILITY,
            cta_intent=LandingCTAIntentV1.DRAWING_REVIEW,
            unknown_disclosure=UnknownDisclosureV1.EXPLICIT_BOTH,
        ),
    )
    persist_controlled_private_page_content_plan(
        ControlledPrivatePageProposalWriteV1(
            run_input=preparation.run_input,
            proposal=proposal,
            proposal_hash=canonical_live_page_content_hash(proposal),
        )
    )
    provider = _RecordingControlledPageProvider()
    with override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN="https://preview.showra.example.cn"):
        materialized = materialize_controlled_private_page(
            organization_id=organization.id,
            case_id=page_case.id,
            page_provider=provider,
            controlled_preview_origin="https://preview.showra.example.cn",
        )
    preview = ControlledPrivatePagePreviewVersion.objects.get(id=materialized.preview_version_id)
    run_id = preparation.run_input.team_run_id.split(":", 1)[1]
    assert DjangoControlledPrivatePageContentRuntimePortV1._complete_run(
        run_id=run_id,
        preview=preview,
    )
    monkeypatch.setattr(
        growth_tasks.dispatch_controlled_private_page_content_task,
        "apply",
        lambda **_kwargs: pytest.fail("completed page must not dispatch"),
    )

    result = execute_controlled_private_page_content_dispatch_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert result.state == "ALREADY"
    assert result.reason_code == "CONTENT_PAGE_ALREADY_MATERIALIZED"
    assert result.temporal_dispatch_call_count == 0
    assert result.final_preflight.artifact_ref
    assert result.final_preflight.application_ref
    assert result.final_preflight.preview_ref == (f"controlled-private-page-preview:{preview.id}")
    assert result.final_preflight.preview_status == "READY"
    assert provider.calls == ["CREATE", "CONTROLLED_PUBLISH", "VALIDATE"]

    TeamRun.objects.filter(id=run_id).update(child_workflow_run_id="")
    response_loss = preflight_controlled_private_page_content_dispatch_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert response_loss.state == "READY"
    assert response_loss.reason_code == "CONTENT_DISPATCH_RECEIPT_RETRY_REQUIRED"
    calls: list[tuple[str, str]] = []
    _install_recording_dispatch(monkeypatch, calls)
    reconciled = execute_controlled_private_page_content_dispatch_v1(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    assert reconciled.state == "DISPATCHED"
    assert reconciled.prepared_run_created is False
    assert reconciled.final_preflight.reason_code == ("CONTENT_PAGE_ALREADY_MATERIALIZED")
    assert calls == [(str(organization.id), str(page_case.id))]


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_terminal_run_is_not_restarted(
    tmp_path,
    committed_profile_boundary,
    monkeypatch,
) -> None:
    organization, page_case = _page_case(tmp_path, suffix="terminal")
    preparation = prepare_controlled_private_page_content_run(
        organization_id=organization.id,
        case_id=page_case.id,
    )
    run_id = preparation.run_input.team_run_id.split(":", 1)[1]
    TeamRun.objects.filter(id=run_id).update(
        status=TeamRunStatus.FAILED,
        outcome=TeamRunOutcome.DEGRADED,
        error_code="CONTROLLED_PAGE_CONTENT_MODEL_FAILED",
        completed_at=timezone.now(),
    )
    monkeypatch.setattr(
        growth_tasks.dispatch_controlled_private_page_content_task,
        "apply",
        lambda **_kwargs: pytest.fail("terminal run must not dispatch"),
    )
    with pytest.raises(
        ControlledPrivatePageContentDispatchOperationError,
        match="DISPATCH_RUN_TERMINAL",
    ):
        execute_controlled_private_page_content_dispatch_v1(
            organization_id=organization.id,
            case_id=page_case.id,
        )
