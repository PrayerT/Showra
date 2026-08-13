from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone
from pydantic_ai import UsageLimits

from growth_runtime.live_page_content_agents import (
    live_page_content_specialist_agent_v1,
    materialize_landing_semantic_proposal_v1,
)
from growth_runtime.live_page_content_contracts import canonical_live_page_content_hash
from growth_runtime.live_page_content_dispatcher import (
    reconcile_pending_live_page_content_dispatches_v1,
)
from growth_runtime.live_page_content_django_port import (
    LivePageContentDjangoPortError,
    prepare_live_page_content_run,
)
from growth_runtime.live_page_content_production import (
    LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1,
    LIVE_PAGE_CONTENT_FINALIZE_USAGE_KEY_V1,
    LIVE_PAGE_CONTENT_RESULT_USAGE_KEY_V1,
    LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1,
    DjangoLivePageContentRuntimePortV1,
    reconcile_failed_live_page_content_runs_v1,
    reconcile_live_page_content_lifecycle_v1,
)
from growth_runtime.live_page_content_runtime_contracts import (
    LandingProposalWriteV1,
    LivePageContentFailureRequestV1,
    LivePageContentFailureStageV1,
    LivePageContentFinalizeRequestV1,
    LivePageContentMaterializationRequestV1,
    LivePageContentModelUsageV1,
    LivePageContentRunResultV1,
    canonical_live_page_content_runtime_hash,
)
from journeys.live_page_services import LivePageMaterializationError
from journeys.models import PersonalizedPageVersion
from providers.contracts import ExecutionMode as ProviderExecutionMode
from team_runtime.models import (
    IdempotencyRecord,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from tests.test_live_page_only_materialization import (
    _assert_zero_send_state,
    _provider,
    _real_eligible_subject,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _configured_showroom_origin(settings) -> None:
    settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN = "https://showroom.showra.cn"


def _proposal_and_request(subject: dict[str, object], *, port):
    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    research_input = async_to_sync(port.load_content_research_input)(preparation.run_input)
    agent_result = async_to_sync(live_page_content_specialist_agent_v1.run)(
        research_input.model_dump_json(),
        usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
    )
    proposal = materialize_landing_semantic_proposal_v1(
        research_input,
        agent_result.output,
    )
    usage = agent_result.usage
    model_usage = LivePageContentModelUsageV1(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        total_tokens=usage.input_tokens + usage.output_tokens,
    )
    proposal_hash = canonical_live_page_content_hash(proposal)
    write = LandingProposalWriteV1(
        run_input=preparation.run_input,
        proposal=proposal,
        proposal_hash=proposal_hash,
        model_usage=model_usage,
        idempotency_key=f"landing-proposal:{uuid4().hex}",
    )
    application = async_to_sync(port.persist_and_apply_landing_proposal)(write)
    request = LivePageContentMaterializationRequestV1(
        run_input=preparation.run_input,
        proposal_ref=proposal.proposal_ref,
        proposal_hash=proposal_hash,
        artifact_ref=application.artifact_ref,
        artifact_content_hash=application.artifact_content_hash,
        application_ref=application.application_ref,
        application_content_hash=application.application_content_hash,
        template_version=preparation.run_input.template_version,
        expires_at=subject["expires_at"],
        logical_operation_ref=f"live-page-content-operation:{uuid4().hex}",
        action_version=preparation.run_input.page_action_version,
        idempotency_key=f"private-page:{uuid4().hex}",
    )
    return preparation, model_usage, application, request


def test_production_port_materializes_finalizes_and_replays_exact_closure() -> None:
    subject = _real_eligible_subject("content-production-success")
    call_batches: list[list[object]] = []

    def factory(*, catalog_organization_id: str, execution_mode):
        expected_catalog_id = str(
            subject["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id
        )
        assert catalog_organization_id == expected_catalog_id
        assert execution_mode is ProviderExecutionMode.LIVE
        provider, calls, _page_id = _provider(subject)
        call_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, model_usage, application, request = _proposal_and_request(
        subject,
        port=port,
    )

    created = async_to_sync(port.materialize_live_page_content)(request)
    replay = async_to_sync(port.materialize_live_page_content)(request)

    assert created.created is True
    assert created.provider_call_count == 3
    assert created.external_write_count == 1
    assert replay.created is False
    assert replay.provider_call_count == 3
    assert replay.external_write_count == 1
    assert [len(batch) for batch in call_batches] == [3, 0]
    assert [item.url.path.rsplit("/", 1)[-1] for item in call_batches[0]] == [
        "growth-pages",
        "publish",
        "validate",
    ]

    result = LivePageContentRunResultV1(
        run_input=preparation.run_input,
        application_receipt=application,
        # Simulate a committed Activity response being lost: Temporal retries,
        # the port reads the existing READY page, and the final TeamRun must
        # still retain the original operation totals rather than 0/0.
        materialization_receipt=replay,
        model_usage=model_usage,
        provider_call_count=replay.provider_call_count,
        external_write_count=replay.external_write_count,
    )
    finalize_request = LivePageContentFinalizeRequestV1(
        result=result,
        result_hash=canonical_live_page_content_runtime_hash(result),
        idempotency_key=f"page-content-finalize:{uuid4().hex}",
    )
    finalized = async_to_sync(port.finalize_live_page_content_run)(finalize_request)
    finalize_replay = async_to_sync(port.finalize_live_page_content_run)(finalize_request)

    assert finalized.created is True
    assert finalize_replay.created is False
    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    assert team_run.status == TeamRunStatus.COMPLETED
    assert team_run.outcome == TeamRunOutcome.PROGRESSED
    assert team_run.error_code == ""
    assert team_run.result_refs == [
        application.artifact_ref,
        application.application_ref,
        created.page_ref,
        f"live-page-content-result:{finalize_request.result_hash}",
    ]
    assert team_run.usage[LIVE_PAGE_CONTENT_RESULT_USAGE_KEY_V1]["provider_call_count"] == 3
    assert team_run.usage[LIVE_PAGE_CONTENT_FINALIZE_USAGE_KEY_V1]["request_hash"]
    subject["journey"].refresh_from_db()
    assert subject["journey"].version == preparation.run_input.journey_version + 1
    assert subject["journey"].personalized_page_version_id is not None
    type(subject["journey"]).objects.filter(
        organization_id=subject["organization"].id,
        status="ELIGIBLE",
    ).exclude(id=subject["journey"].id).update(status="REVIEW")
    dispatch_scan = reconcile_pending_live_page_content_dispatches_v1(
        enqueue=lambda *args: pytest.fail(f"ready private page was redispatched: {args!r}"),
    )
    assert dispatch_scan["examined_journey_count"] == 0
    assert dispatch_scan["enqueued_dispatch_count"] == 0
    _assert_zero_send_state(subject["journey"])


def test_deadline_failure_wins_after_a_late_finalize_commit() -> None:
    subject = _real_eligible_subject("content-production-late-finalize-deadline")
    creation_batches: list[list[object]] = []

    def creation_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        creation_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=creation_factory)
    preparation, model_usage, application, request = _proposal_and_request(
        subject,
        port=port,
    )
    page_receipt = async_to_sync(port.materialize_live_page_content)(request)
    result = LivePageContentRunResultV1(
        run_input=preparation.run_input,
        application_receipt=application,
        materialization_receipt=page_receipt,
        model_usage=model_usage,
        provider_call_count=page_receipt.provider_call_count,
        external_write_count=page_receipt.external_write_count,
    )
    finalize_request = LivePageContentFinalizeRequestV1(
        result=result,
        result_hash=canonical_live_page_content_runtime_hash(result),
        idempotency_key=f"page-content-finalize:{uuid4().hex}",
    )
    async_to_sync(port.finalize_live_page_content_run)(finalize_request)

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.WORKFLOW_DEADLINE,
            "error_code": "LIVE_PAGE_CONTENT_DEADLINE_EXCEEDED",
        }
    )
    failure_request = LivePageContentFailureRequestV1(
        run_input=preparation.run_input,
        stage=LivePageContentFailureStageV1.WORKFLOW_DEADLINE,
        error_code="LIVE_PAGE_CONTENT_DEADLINE_EXCEEDED",
        failure_hash=failure_hash,
        idempotency_key=f"page-content-failure:{uuid4().hex}",
    )
    failure = async_to_sync(port.fail_live_page_content_run)(failure_request)

    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    work_item = TeamWorkItem.objects.get(
        id=preparation.run_input.work_item_ref.removeprefix("team-work-item:")
    )
    assert failure.provider_call_count == 3
    assert failure.external_write_count == 1
    assert team_run.status == TeamRunStatus.FAILED
    assert team_run.outcome == TeamRunOutcome.DEGRADED
    assert team_run.error_code == "LIVE_PAGE_CONTENT_DEADLINE_EXCEEDED"
    assert work_item.status == TeamWorkItemStatus.FAILED
    with pytest.raises(LivePageContentDjangoPortError):
        async_to_sync(port.finalize_live_page_content_run)(finalize_request)

    lifecycle_batches: list[list[object]] = []

    def lifecycle_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        lifecycle_batches.append(calls)
        return provider

    lifecycle = reconcile_live_page_content_lifecycle_v1(
        page_provider_factory=lifecycle_factory,
        limit=1,
    )
    assert lifecycle["disabled_page_count"] == 1
    assert lifecycle["provider_call_count"] == 1
    assert [item.url.path.rsplit("/", 1)[-1] for item in lifecycle_batches[0]] == ["disable"]
    assert [len(batch) for batch in creation_batches] == [3]
    _assert_zero_send_state(subject["journey"])


def test_provider_failure_closes_run_with_four_calls_and_retry_never_recreates() -> None:
    subject = _real_eligible_subject("content-production-failure")
    call_batches: list[list[object]] = []

    def factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(
            subject,
            validate_hash=f"sha256:{'d' * 64}",
        )
        call_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )

    with pytest.raises(LivePageMaterializationError):
        async_to_sync(port.materialize_live_page_content)(request)

    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    work_item = TeamWorkItem.objects.get(
        id=preparation.run_input.work_item_ref.removeprefix("team-work-item:")
    )
    failure = team_run.usage[LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1]
    assert team_run.status == TeamRunStatus.FAILED
    assert team_run.outcome == TeamRunOutcome.DEGRADED
    assert work_item.status == "FAILED"
    assert failure["provider_call_count"] == 4
    assert failure["provider_create_call_count"] == 1
    assert failure["provider_publish_call_count"] == 1
    assert failure["provider_validate_call_count"] == 1
    assert failure["provider_disable_call_count"] == 1
    assert len(call_batches) == 1
    assert len(call_batches[0]) == 4

    with pytest.raises(LivePageContentDjangoPortError):
        async_to_sync(port.materialize_live_page_content)(request)
    assert len(call_batches) == 1
    assert sum(item.url.path.endswith("/catalog/growth-pages") for item in call_batches[0]) == 1

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal_request = LivePageContentFailureRequestV1(
        run_input=preparation.run_input,
        stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
        error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        failure_hash=failure_hash,
        idempotency_key=f"page-content-failure:{uuid4().hex}",
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(terminal_request)
    terminal_replay = async_to_sync(port.fail_live_page_content_run)(terminal_request)
    assert terminal.created is True
    assert terminal_replay.created is False
    assert terminal.provider_call_count == 4
    assert terminal.external_write_count == 1
    team_run.refresh_from_db()
    assert team_run.usage[LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1]["request_hash"]
    _assert_zero_send_state(subject["journey"])


def test_load_stage_failure_terminalizes_queued_run_without_page_io() -> None:
    subject = _real_eligible_subject("content-production-load-failure")
    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.LOAD_RESEARCH_INPUT,
            "error_code": "LIVE_PAGE_CONTENT_LOAD_FAILED",
        }
    )
    request = LivePageContentFailureRequestV1(
        run_input=preparation.run_input,
        stage=LivePageContentFailureStageV1.LOAD_RESEARCH_INPUT,
        error_code="LIVE_PAGE_CONTENT_LOAD_FAILED",
        failure_hash=failure_hash,
        idempotency_key=f"page-content-failure:{uuid4().hex}",
    )
    port = DjangoLivePageContentRuntimePortV1(
        page_provider_factory=lambda **_kwargs: pytest.fail("page Provider must not load")
    )

    receipt = async_to_sync(port.fail_live_page_content_run)(request)
    replay = async_to_sync(port.fail_live_page_content_run)(request)

    assert receipt.created is True
    assert replay.created is False
    assert receipt.provider_call_count == 0
    assert receipt.external_write_count == 0
    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    work_item = TeamWorkItem.objects.get(
        id=preparation.run_input.work_item_ref.removeprefix("team-work-item:")
    )
    assert team_run.status == TeamRunStatus.FAILED
    assert team_run.outcome == TeamRunOutcome.DEGRADED
    assert team_run.error_code == "LIVE_PAGE_CONTENT_LOAD_FAILED"
    assert work_item.status == TeamWorkItemStatus.FAILED
    assert not subject["journey"].page_versions.exists()
    _assert_zero_send_state(subject["journey"])


def test_provider_factory_failure_closes_run_with_zero_calls() -> None:
    subject = _real_eligible_subject("content-production-provider-binding-failure")

    def factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        raise RuntimeError("provider binding unavailable")

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )

    with pytest.raises(RuntimeError, match="provider binding unavailable"):
        async_to_sync(port.materialize_live_page_content)(request)

    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    work_item = TeamWorkItem.objects.get(
        id=preparation.run_input.work_item_ref.removeprefix("team-work-item:")
    )
    failure = team_run.usage[LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1]
    assert team_run.status == TeamRunStatus.FAILED
    assert work_item.status == "FAILED"
    assert failure["provider_call_count"] == 0
    assert failure["provider_create_call_count"] == 0
    assert failure["provider_disable_call_count"] == 0
    assert failure["provider_send_count"] == 0
    _assert_zero_send_state(subject["journey"])


def test_failed_cleanup_is_periodically_reconciled_without_create_replay() -> None:
    subject = _real_eligible_subject("content-production-reconcile")
    failing_batches: list[list[object]] = []

    def failing_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(
            subject,
            validate_hash=f"sha256:{'d' * 64}",
            disable_status=503,
        )
        failing_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=failing_factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    with pytest.raises(LivePageMaterializationError):
        async_to_sync(port.materialize_live_page_content)(request)
    assert len(failing_batches[0]) == 4

    reconciliation_batches: list[list[object]] = []

    def reconciliation_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        reconciliation_batches.append(calls)
        return provider

    first = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=reconciliation_factory,
    )
    second = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=reconciliation_factory,
    )

    assert first["disabled_orphan_count"] == 1
    assert first["provider_call_count"] == 1
    assert first["provider_create_call_count"] == 0
    assert second["disabled_orphan_count"] == 0
    assert second["provider_call_count"] == 0
    assert [len(batch) for batch in reconciliation_batches] == [1]
    assert reconciliation_batches[0][0].url.path.endswith("/disable")
    operation = IdempotencyRecord.objects.get(idempotency_key=request.idempotency_key)
    assert operation.error_code == "PAGE_IO_4_DISABLE"
    assert not any(
        item.url.path.endswith("/catalog/growth-pages")
        for batch in (*failing_batches, *reconciliation_batches)
        for item in batch[1:]
    )

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(
        LivePageContentFailureRequestV1(
            run_input=preparation.run_input,
            stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
            failure_hash=failure_hash,
            idempotency_key=f"page-content-failure:{uuid4().hex}",
        )
    )
    assert terminal.provider_call_count == 4
    assert terminal.provider_call_count_exact is False
    assert terminal.external_write_count == 1
    _assert_zero_send_state(subject["journey"])


def test_terminal_only_materialization_failure_is_reconciled_without_starvation() -> None:
    subject = _real_eligible_subject("content-production-terminal-only-reconcile")
    failing_batches: list[list[object]] = []

    def failing_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(
            subject,
            publish_crash=True,
        )
        failing_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=failing_factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    with pytest.raises(KeyboardInterrupt, match="simulated process crash"):
        async_to_sync(port.materialize_live_page_content)(request)

    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    assert team_run.status == TeamRunStatus.RUNNING
    assert LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1 not in team_run.usage
    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal_request = LivePageContentFailureRequestV1(
        run_input=preparation.run_input,
        stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
        error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        failure_hash=failure_hash,
        idempotency_key=f"page-content-failure:{uuid4().hex}",
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(terminal_request)
    assert terminal.created is True
    assert terminal.provider_call_count == 2
    assert terminal.provider_call_count_exact is False
    assert terminal.external_write_count == 1
    assert terminal.external_write_outcome_unknown is False

    team_run.refresh_from_db()
    assert LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1 not in team_run.usage
    assert LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1 in team_run.usage
    # The Activity is now gone; advance only its durable lease so the orphan
    # reconciler, rather than failure-finalize, owns IN_PROGRESS→UNKNOWN.
    lease_now = timezone.now()
    IdempotencyRecord.objects.filter(idempotency_key=request.idempotency_key).update(
        started_at=lease_now - timedelta(seconds=2),
        expires_at=lease_now - timedelta(seconds=1),
        updated_at=lease_now - timedelta(seconds=1),
    )

    # Newer failures from unrelated workflow families must not consume the
    # bounded reconciliation window ahead of this ContentSpecialist run.
    TeamRun.objects.bulk_create(
        [
            TeamRun(
                organization=team_run.organization,
                execution_mode=team_run.execution_mode,
                simulation=False,
                scenario_id=None,
                team=team_run.team,
                runtime_binding=team_run.runtime_binding,
                trigger_type=team_run.trigger_type,
                mandate=team_run.mandate,
                mandate_version=team_run.mandate_version,
                limits={},
                status=TeamRunStatus.FAILED,
                outcome=TeamRunOutcome.DEGRADED,
                child_workflow_id=f"unrelated-failed-workflow:{uuid4()}",
                usage={"schema_version": "unrelated.failed-run.v1"},
                error_code="UNRELATED_FAILURE",
                deadline_at=timezone.now() + timedelta(minutes=5),
                completed_at=timezone.now() + timedelta(minutes=5),
            )
            for _ in range(6)
        ]
    )

    reconciliation_batches: list[list[object]] = []

    def reconciliation_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        reconciliation_batches.append(calls)
        return provider

    result = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=reconciliation_factory,
        limit=1,
    )

    assert result["examined_run_count"] == 1
    assert result["disabled_orphan_count"] == 1
    assert result["provider_call_count"] == 1
    assert [request.url.path.rsplit("/", 1)[-1] for request in reconciliation_batches[0]] == [
        "disable"
    ]
    assert len(failing_batches[0]) == 2
    _assert_zero_send_state(subject["journey"])


def test_create_response_loss_records_unknown_external_write_truth() -> None:
    subject = _real_eligible_subject("content-production-create-response-loss")

    def crash_after_create_request() -> None:
        raise KeyboardInterrupt("simulated create response loss")

    def factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, _calls, _page_id = _provider(
            subject,
            create_hook=crash_after_create_request,
        )
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    with pytest.raises(KeyboardInterrupt, match="create response loss"):
        async_to_sync(port.materialize_live_page_content)(request)

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    receipt = async_to_sync(port.fail_live_page_content_run)(
        LivePageContentFailureRequestV1(
            run_input=preparation.run_input,
            stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
            failure_hash=failure_hash,
            idempotency_key=f"page-content-failure:{uuid4().hex}",
        )
    )

    assert receipt.provider_call_count == 1
    assert receipt.provider_call_count_exact is False
    assert receipt.external_write_count == 0
    assert receipt.external_write_outcome_unknown is True
    assert not subject["journey"].page_versions.exists()
    lease_now = timezone.now()
    IdempotencyRecord.objects.filter(idempotency_key=request.idempotency_key).update(
        started_at=lease_now - timedelta(seconds=2),
        expires_at=lease_now - timedelta(seconds=1),
        updated_at=lease_now - timedelta(seconds=1),
    )
    reconciled = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=lambda **_kwargs: pytest.fail(
            "unknown create without a signed target must not call Catalog"
        ),
        limit=1,
    )
    operation = IdempotencyRecord.objects.get(idempotency_key=request.idempotency_key)
    assert operation.status == "UNKNOWN"
    assert reconciled["unresolved_operation_count"] == 1
    assert reconciled["provider_call_count"] == 0
    _assert_zero_send_state(subject["journey"])


def test_create_exception_does_not_upgrade_an_ambiguous_write_to_known() -> None:
    subject = _real_eligible_subject("content-production-create-ambiguous")

    def fail_after_create_request() -> None:
        raise RuntimeError("create response unavailable")

    def factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, _calls, _page_id = _provider(
            subject,
            create_hook=fail_after_create_request,
        )
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )

    with pytest.raises(LivePageMaterializationError):
        async_to_sync(port.materialize_live_page_content)(request)

    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    failure = team_run.usage[LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1]
    assert failure["provider_call_count"] == 1
    assert failure["provider_call_count_exact"] is True
    assert failure["external_write_count"] == 0
    assert failure["external_write_outcome_unknown"] is True

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(
        LivePageContentFailureRequestV1(
            run_input=preparation.run_input,
            stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
            failure_hash=failure_hash,
            idempotency_key=f"page-content-failure:{uuid4().hex}",
        )
    )
    assert terminal.provider_call_count == 1
    assert terminal.provider_call_count_exact is True
    assert terminal.external_write_count == 0
    assert terminal.external_write_outcome_unknown is True
    _assert_zero_send_state(subject["journey"])


def test_invalid_created_page_id_never_records_a_phantom_disable_attempt() -> None:
    subject = _real_eligible_subject("content-production-invalid-created-page-id")
    call_batches: list[list[object]] = []

    class _InvalidCreatedPageProvider:
        def __init__(self, delegate) -> None:
            self._delegate = delegate

        def capabilities(self):
            return self._delegate.capabilities()

        def create(self, request):
            created = self._delegate.create(request)
            return created.model_copy(update={"page_version_id": "not-a-uuid"})

        def publish(self, page_version_id: str):
            return self._delegate.publish(page_version_id)

        def validate(self, page_version_id: str):
            return self._delegate.validate(page_version_id)

        def disable(self, page_version_id: str, reason: str) -> None:
            self._delegate.disable(page_version_id, reason)

        def handle_webhook(self, payload):
            return self._delegate.handle_webhook(payload)

        def close(self) -> None:
            self._delegate.close()

    def factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        call_batches.append(calls)
        return _InvalidCreatedPageProvider(provider)

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )

    with pytest.raises(LivePageMaterializationError) as caught:
        async_to_sync(port.materialize_live_page_content)(request)

    assert caught.value.reason_code == "LIVE_PAGE_RESULT_DRIFT"
    assert [item.url.path.rsplit("/", 1)[-1] for item in call_batches[0]] == ["growth-pages"]
    operation = IdempotencyRecord.objects.get(idempotency_key=request.idempotency_key)
    assert operation.status == "UNKNOWN"
    assert operation.target_entity_id is None
    assert operation.error_code.startswith("PAGE_IO_1:")

    team_run = TeamRun.objects.get(id=preparation.run_input.team_run_id.removeprefix("team-run:"))
    failure = team_run.usage[LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1]
    assert failure["provider_call_count"] == 1
    assert failure["provider_call_count_exact"] is True
    assert failure["provider_disable_call_count"] == 0
    assert failure["external_write_count"] == 0
    assert failure["external_write_outcome_unknown"] is True

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(
        LivePageContentFailureRequestV1(
            run_input=preparation.run_input,
            stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
            failure_hash=failure_hash,
            idempotency_key=f"page-content-failure:{uuid4().hex}",
        )
    )
    assert terminal.provider_call_count == 1
    assert terminal.provider_call_count_exact is True
    assert terminal.external_write_count == 0
    assert terminal.external_write_outcome_unknown is True
    _assert_zero_send_state(subject["journey"])


def test_expired_pre_call_marker_remains_an_inexact_provider_count(monkeypatch) -> None:
    subject = _real_eligible_subject("content-production-pre-call-marker")
    from journeys import live_page_services as page_services

    original_fence = page_services._fence_and_record_provider_attempt

    def crash_after_marker(**kwargs) -> None:
        original_fence(**kwargs)
        if kwargs["operation"] == "CREATE":
            raise KeyboardInterrupt("crash after durable pre-call marker")

    monkeypatch.setattr(
        page_services,
        "_fence_and_record_provider_attempt",
        crash_after_marker,
    )
    call_batches: list[list[object]] = []

    def factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        call_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    with pytest.raises(KeyboardInterrupt, match="pre-call marker"):
        async_to_sync(port.materialize_live_page_content)(request)

    lease_now = timezone.now()
    IdempotencyRecord.objects.filter(idempotency_key=request.idempotency_key).update(
        started_at=lease_now - timedelta(seconds=2),
        expires_at=lease_now - timedelta(seconds=1),
        updated_at=lease_now - timedelta(seconds=1),
    )
    reconciled = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=lambda **_kwargs: pytest.fail(
            "pre-call marker without a target must not call Catalog"
        ),
        limit=1,
    )
    assert reconciled["unresolved_operation_count"] == 1

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(
        LivePageContentFailureRequestV1(
            run_input=preparation.run_input,
            stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
            failure_hash=failure_hash,
            idempotency_key=f"page-content-failure:{uuid4().hex}",
        )
    )
    assert terminal.provider_call_count == 1
    assert terminal.provider_call_count_exact is False
    assert terminal.external_write_count == 0
    assert terminal.external_write_outcome_unknown is True
    assert call_batches == [[]]


def test_orphan_disable_retains_an_ambiguous_validate_attempt_upper_bound(monkeypatch) -> None:
    subject = _real_eligible_subject("content-production-validate-orphan-count")
    from journeys import live_page_services as page_services

    original_fence = page_services._fence_and_record_provider_attempt

    def crash_after_validate_marker(**kwargs) -> None:
        original_fence(**kwargs)
        if kwargs["operation"] == "VALIDATE":
            raise KeyboardInterrupt("crash after validate pre-call marker")

    monkeypatch.setattr(
        page_services,
        "_fence_and_record_provider_attempt",
        crash_after_validate_marker,
    )
    creation_batches: list[list[object]] = []

    def creation_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        creation_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=creation_factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    with pytest.raises(KeyboardInterrupt, match="validate pre-call marker"):
        async_to_sync(port.materialize_live_page_content)(request)
    assert [item.url.path.rsplit("/", 1)[-1] for item in creation_batches[0]] == [
        "growth-pages",
        "publish",
    ]

    operation = IdempotencyRecord.objects.get(idempotency_key=request.idempotency_key)
    lease_now = timezone.now()
    IdempotencyRecord.objects.filter(id=operation.id).update(
        started_at=lease_now - timedelta(seconds=2),
        expires_at=lease_now - timedelta(seconds=1),
        updated_at=lease_now - timedelta(seconds=1),
    )
    reconciliation_batches: list[list[object]] = []

    def reconciliation_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        reconciliation_batches.append(calls)
        return provider

    reconciled = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=reconciliation_factory,
        limit=1,
    )
    operation.refresh_from_db()
    assert reconciled["disabled_orphan_count"] == 1
    assert reconciled["provider_call_count"] == 1
    assert operation.error_code == "PAGE_IO_4_DISABLE"
    assert [item.url.path.rsplit("/", 1)[-1] for item in reconciliation_batches[0]] == ["disable"]

    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(
        LivePageContentFailureRequestV1(
            run_input=preparation.run_input,
            stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
            failure_hash=failure_hash,
            idempotency_key=f"page-content-failure:{uuid4().hex}",
        )
    )
    assert terminal.provider_call_count == 4
    assert terminal.provider_call_count_exact is False
    assert terminal.external_write_count == 1
    assert terminal.external_write_outcome_unknown is False
    _assert_zero_send_state(subject["journey"])


def test_inflight_create_after_terminal_failure_is_durably_disabled() -> None:
    subject = _real_eligible_subject("content-production-inflight-terminal")
    call_batches: list[list[object]] = []
    terminal_request: LivePageContentFailureRequestV1 | None = None
    terminal_receipts = []
    port: DjangoLivePageContentRuntimePortV1

    class _TerminalizingProvider:
        def __init__(self, delegate) -> None:
            self._delegate = delegate

        def capabilities(self):
            return self._delegate.capabilities()

        def create(self, request):
            created = self._delegate.create(request)
            assert terminal_request is not None
            terminal_receipts.append(
                async_to_sync(port.fail_live_page_content_run)(terminal_request)
            )
            operation = IdempotencyRecord.objects.get(
                idempotency_key=materialization_request.idempotency_key,
            )
            expired_at = timezone.now() - timedelta(microseconds=1)
            assert expired_at > operation.started_at
            IdempotencyRecord.objects.filter(id=operation.id).update(
                expires_at=expired_at,
                updated_at=expired_at,
            )
            reconciled = reconcile_failed_live_page_content_runs_v1(
                page_provider_factory=lambda **_kwargs: pytest.fail(
                    "target is not available until create returns"
                ),
                limit=1,
            )
            assert reconciled["unresolved_operation_count"] == 1
            operation.refresh_from_db()
            assert operation.status == "UNKNOWN"
            return created

        def publish(self, page_version_id: str):
            return self._delegate.publish(page_version_id)

        def validate(self, page_version_id: str):
            return self._delegate.validate(page_version_id)

        def disable(self, page_version_id: str, reason: str) -> None:
            self._delegate.disable(page_version_id, reason)

        def handle_webhook(self, payload):
            return self._delegate.handle_webhook(payload)

        def close(self) -> None:
            self._delegate.close()

    def factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, provider_calls, _page_id = _provider(subject)
        call_batches.append(provider_calls)
        return _TerminalizingProvider(provider)

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    materialization_request = request
    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
            "error_code": "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        }
    )
    terminal_request = LivePageContentFailureRequestV1(
        run_input=preparation.run_input,
        stage=LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
        error_code="LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED",
        failure_hash=failure_hash,
        idempotency_key=f"page-content-failure:{uuid4().hex}",
    )

    with pytest.raises(LivePageMaterializationError):
        async_to_sync(port.materialize_live_page_content)(request)

    operation = IdempotencyRecord.objects.get(idempotency_key=request.idempotency_key)
    assert operation.status == "FAILED"
    assert operation.result_ref.startswith("catalog-page-version-disabled:")
    assert terminal_receipts[0].provider_call_count == 1
    assert terminal_receipts[0].provider_call_count_exact is False
    assert terminal_receipts[0].external_write_outcome_unknown is True
    # The provider target returned after terminalization is still captured and
    # compensated exactly once; no create/publish path is re-entered.
    assert operation.error_code.startswith("PAGE_IO_2:")
    assert [item.url.path.rsplit("/", 1)[-1] for item in call_batches[0]] == [
        "growth-pages",
        "disable",
    ]
    _assert_zero_send_state(subject["journey"])


def test_expired_ready_page_is_disabled_and_never_auto_regenerated() -> None:
    subject = _real_eligible_subject("content-production-expired-lifecycle")
    creation_batches: list[list[object]] = []

    def creation_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        creation_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=creation_factory)
    _preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    created = async_to_sync(port.materialize_live_page_content)(request)
    page = PersonalizedPageVersion.objects.get(
        id=created.page_ref.removeprefix("personalized-page-version:")
    )
    # Advance the persisted clock boundary without weakening the model's
    # immutable lineage guard: production code must create a new page version
    # instead of mutating ``expires_at`` through ``save()``.
    PersonalizedPageVersion.objects.filter(id=page.id).update(
        expires_at=timezone.now() - timedelta(seconds=1),
        updated_at=timezone.now(),
    )

    lifecycle_batches: list[list[object]] = []

    def lifecycle_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        lifecycle_batches.append(calls)
        return provider

    result = reconcile_live_page_content_lifecycle_v1(
        page_provider_factory=lifecycle_factory,
        limit=1,
    )

    page.refresh_from_db()
    subject["journey"].refresh_from_db()
    assert result["examined_page_count"] == 1
    assert result["disabled_page_count"] == 1
    assert result["provider_call_count"] == 1
    assert result["provider_create_call_count"] == 0
    assert page.status == "DISABLED"
    assert subject["journey"].personalized_page_version_id is None
    assert [item.url.path.rsplit("/", 1)[-1] for item in lifecycle_batches[0]] == ["disable"]
    pending_dispatches: list[tuple[str, str]] = []
    dispatch_scan = reconcile_pending_live_page_content_dispatches_v1(
        enqueue=lambda organization_id, journey_id: pending_dispatches.append(
            (organization_id, journey_id)
        ),
    )
    # The fixture also contains the earlier preparation Journey. It may still
    # be a legitimate pending candidate; only the Journey with page history
    # must be excluded from automatic regeneration.
    assert dispatch_scan["enqueued_dispatch_count"] == len(pending_dispatches)
    assert str(subject["journey"].id) not in {
        journey_id for _organization_id, journey_id in pending_dispatches
    }
    assert subject["journey"].page_versions.count() == 1
    assert [len(batch) for batch in creation_batches] == [3]
    _assert_zero_send_state(subject["journey"])


def test_finalize_failure_disables_ready_page_without_new_page_io() -> None:
    subject = _real_eligible_subject("content-production-finalize-lifecycle")
    creation_batches: list[list[object]] = []

    def creation_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        creation_batches.append(calls)
        return provider

    port = DjangoLivePageContentRuntimePortV1(page_provider_factory=creation_factory)
    preparation, _model_usage, _application, request = _proposal_and_request(
        subject,
        port=port,
    )
    created = async_to_sync(port.materialize_live_page_content)(request)
    failure_hash = canonical_live_page_content_runtime_hash(
        {
            "run_input": preparation.run_input.model_dump(mode="json"),
            "stage": LivePageContentFailureStageV1.FINALIZE_RUN,
            "error_code": "LIVE_PAGE_CONTENT_FINALIZATION_FAILED",
        }
    )
    failure = LivePageContentFailureRequestV1(
        run_input=preparation.run_input,
        stage=LivePageContentFailureStageV1.FINALIZE_RUN,
        error_code="LIVE_PAGE_CONTENT_FINALIZATION_FAILED",
        failure_hash=failure_hash,
        idempotency_key=f"page-content-failure:{uuid4().hex}",
    )
    terminal = async_to_sync(port.fail_live_page_content_run)(failure)
    assert terminal.provider_call_count == 3
    assert terminal.external_write_count == 1

    lifecycle_batches: list[list[object]] = []

    def lifecycle_factory(*, catalog_organization_id: str, execution_mode):
        del catalog_organization_id, execution_mode
        provider, calls, _page_id = _provider(subject)
        lifecycle_batches.append(calls)
        return provider

    result = reconcile_live_page_content_lifecycle_v1(
        page_provider_factory=lifecycle_factory,
        limit=1,
    )

    page = PersonalizedPageVersion.objects.get(
        id=created.page_ref.removeprefix("personalized-page-version:")
    )
    assert result["disabled_page_count"] == 1
    assert result["provider_call_count"] == 1
    assert result["provider_create_call_count"] == 0
    assert page.status == "DISABLED"
    assert [request.url.path.rsplit("/", 1)[-1] for request in lifecycle_batches[0]] == ["disable"]
    assert [len(batch) for batch in creation_batches] == [3]
    _assert_zero_send_state(subject["journey"])


def test_failed_orphan_does_not_starve_later_tenant_and_counts_500_call() -> None:
    poison = _real_eligible_subject("content-production-orphan-poison")
    healthy = _real_eligible_subject("content-production-orphan-healthy")
    subjects = (poison, healthy)
    by_catalog_id = {
        str(
            subject["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id
        ): subject
        for subject in subjects
    }

    for subject in subjects:

        def failing_factory(*, catalog_organization_id: str, execution_mode, _subject=subject):
            del catalog_organization_id, execution_mode
            provider, _calls, _page_id = _provider(
                _subject,
                validate_hash=f"sha256:{'d' * 64}",
                disable_status=503,
            )
            return provider

        port = DjangoLivePageContentRuntimePortV1(page_provider_factory=failing_factory)
        _preparation, _usage, _application, request = _proposal_and_request(
            subject,
            port=port,
        )
        with pytest.raises(LivePageMaterializationError):
            async_to_sync(port.materialize_live_page_content)(request)

    attempts: list[str] = []

    def reconciliation_factory(*, catalog_organization_id: str, execution_mode):
        del execution_mode
        attempts.append(catalog_organization_id)
        subject = by_catalog_id[catalog_organization_id]
        provider, _calls, _page_id = _provider(
            subject,
            disable_status=(503 if subject is poison else 204),
        )
        return provider

    first = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=reconciliation_factory,
        limit=1,
    )
    second = reconcile_failed_live_page_content_runs_v1(
        page_provider_factory=reconciliation_factory,
        limit=1,
    )

    assert first["disabled_orphan_count"] == 0
    assert first["unresolved_operation_count"] == 1
    assert first["provider_call_count"] == 1
    assert second["disabled_orphan_count"] == 1
    assert second["provider_call_count"] == 1
    assert attempts == [
        str(poison["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id),
        str(
            healthy["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id
        ),
    ]


def test_failed_lifecycle_disable_does_not_starve_later_tenant() -> None:
    poison = _real_eligible_subject("content-production-lifecycle-poison")
    healthy = _real_eligible_subject("content-production-lifecycle-healthy")
    subjects = (poison, healthy)
    by_catalog_id = {
        str(
            subject["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id
        ): subject
        for subject in subjects
    }

    for subject in subjects:

        def creation_factory(*, catalog_organization_id: str, execution_mode, _subject=subject):
            del catalog_organization_id, execution_mode
            provider, _calls, _page_id = _provider(_subject)
            return provider

        port = DjangoLivePageContentRuntimePortV1(page_provider_factory=creation_factory)
        _preparation, _usage, _application, request = _proposal_and_request(
            subject,
            port=port,
        )
        async_to_sync(port.materialize_live_page_content)(request)
        type(subject["campaign"]).objects.filter(id=subject["campaign"].id).update(status="PAUSED")

    attempts: list[str] = []

    def lifecycle_factory(*, catalog_organization_id: str, execution_mode):
        del execution_mode
        attempts.append(catalog_organization_id)
        subject = by_catalog_id[catalog_organization_id]
        provider, _calls, _page_id = _provider(
            subject,
            disable_status=(503 if subject is poison else 204),
        )
        return provider

    first = reconcile_live_page_content_lifecycle_v1(
        page_provider_factory=lifecycle_factory,
        limit=1,
    )
    second = reconcile_live_page_content_lifecycle_v1(
        page_provider_factory=lifecycle_factory,
        limit=1,
    )

    poison_page = PersonalizedPageVersion.objects.get(journey=poison["journey"])
    healthy_page = PersonalizedPageVersion.objects.get(journey=healthy["journey"])
    assert first["unresolved_page_count"] == 1
    assert first["provider_call_count"] == 1
    assert second["disabled_page_count"] == 1
    assert second["provider_call_count"] == 1
    assert poison_page.status == "READY"
    assert healthy_page.status == "DISABLED"
    assert attempts == [
        str(poison["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id),
        str(
            healthy["product"].portfolio_snapshot.catalog_organization_link.catalog_organization_id
        ),
    ]
