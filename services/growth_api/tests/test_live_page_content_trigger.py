from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.utils import timezone

from experiments.models import AutopilotCampaign
from experiments.services import create_live_shadow_campaign
from growth_runtime import tasks as runtime_tasks
from growth_runtime.live_page_content_dispatcher import LivePageContentDispatchReceiptV1
from growth_runtime.live_page_content_django_port import prepare_live_page_content_run
from journeys.models import AutomationStopLatch, GateOutcome, JourneyStatus, StopReason
from journeys.services import create_prospect_journey_from_decision
from team_runtime.models import IdempotencyRecord, TeamRun
from tests.test_journey_services import _account_and_decision, _campaign_graph
from tests.test_live_page_only_materialization import _real_eligible_subject
from tests.test_market_research_ledger import _binding, _organization, _study

pytestmark = pytest.mark.django_db


def _live_campaign(slug: str) -> tuple[object, AutopilotCampaign]:
    organization = _organization(slug)
    _binding(organization)
    study, _ = _study(organization, now=timezone.now())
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
    return organization, AutopilotCampaign.objects.get(id=created.campaign_id)


def test_new_live_eligible_journey_dispatches_once_and_only_after_commit(
    settings,
    monkeypatch,
    django_capture_on_commit_callbacks,
) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    organization, campaign = _live_campaign("page-content-trigger")
    account, decision, evidence = _account_and_decision(
        hypothesis=campaign.hypothesis,
        account_key="live-page-content-trigger",
    )
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        runtime_tasks,
        "dispatch_live_page_content_task",
        SimpleNamespace(
            delay=lambda organization_id, journey_id: calls.append((organization_id, journey_id))
        ),
    )

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        created = create_prospect_journey_from_decision(
            organization_id=organization.id,
            campaign_id=campaign.id,
            account=account,
            decision=decision,
            evidence=evidence,
        )
        assert calls == []

    assert len(callbacks) == 1
    callbacks[0]()
    assert calls == [(str(organization.id), str(created.journey_id))]

    with django_capture_on_commit_callbacks(execute=False) as replay_callbacks:
        replay = create_prospect_journey_from_decision(
            organization_id=organization.id,
            campaign_id=campaign.id,
            account=account,
            decision=decision,
            evidence=evidence,
        )

    assert replay.created is False
    assert replay.journey_id == created.journey_id
    assert replay_callbacks == []
    assert calls == [(str(organization.id), str(created.journey_id))]


def test_page_content_trigger_is_fail_closed_for_disabled_review_and_dry_run(
    settings,
    django_capture_on_commit_callbacks,
) -> None:
    organization, campaign = _live_campaign("page-content-trigger-disabled")
    account, decision, evidence = _account_and_decision(
        hypothesis=campaign.hypothesis,
        account_key="live-page-content-disabled",
    )
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = False
    with django_capture_on_commit_callbacks(execute=False) as disabled_callbacks:
        create_prospect_journey_from_decision(
            organization_id=organization.id,
            campaign_id=campaign.id,
            account=account,
            decision=decision,
            evidence=evidence,
        )
    assert disabled_callbacks == []

    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    review_account, review_decision, review_evidence = _account_and_decision(
        hypothesis=campaign.hypothesis,
        account_key="live-page-content-review",
        review=True,
    )
    with django_capture_on_commit_callbacks(execute=False) as review_callbacks:
        create_prospect_journey_from_decision(
            organization_id=organization.id,
            campaign_id=campaign.id,
            account=review_account,
            decision=review_decision,
            evidence=review_evidence,
        )
    assert review_callbacks == []

    dry_graph, dry_hypothesis, dry_campaign_id = _campaign_graph("page-content-trigger-dry")
    dry_account, dry_decision, dry_evidence = _account_and_decision(
        hypothesis=dry_hypothesis,
        account_key="dry-page-content-eligible",
    )
    with django_capture_on_commit_callbacks(execute=False) as dry_callbacks:
        create_prospect_journey_from_decision(
            organization_id=dry_graph["organization"].id,
            campaign_id=dry_campaign_id,
            account=dry_account,
            decision=dry_decision,
            evidence=dry_evidence,
        )
    assert dry_callbacks == []


def test_celery_task_delegates_to_prepare_and_temporal_start_only(
    settings,
    monkeypatch,
) -> None:
    from growth_runtime import live_page_content_dispatcher as dispatcher_module
    from growth_runtime import live_page_content_runtime as runtime_module

    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    monkeypatch.setenv("GROWTH_TEMPORAL_ADDRESS", "127.0.0.1:7233")
    monkeypatch.setenv("GROWTH_TEMPORAL_NAMESPACE", "ignored-by-content-task")
    monkeypatch.setenv("GROWTH_TEMPORAL_TASK_QUEUE", "ignored-by-content-task")
    organization_id = uuid4()
    journey_id = uuid4()
    client = object()
    calls: list[tuple[object, object, object]] = []

    async def fake_connect(*, address: str, namespace: str):
        calls.append(("connect", address, namespace))
        return client

    async def fake_prepare_and_dispatch(*, client, organization_id, journey_id):
        calls.append((client, organization_id, journey_id))
        return LivePageContentDispatchReceiptV1(
            organization_id=f"organization:{organization_id}",
            journey_ref=f"prospect-journey:{journey_id}",
            team_run_id=f"team-run:{uuid4()}",
            workflow_id=f"live-page-content:{organization_id}:{journey_id}:v4",
            first_execution_run_id=str(uuid4()),
            prepared_run_created=True,
        )

    monkeypatch.setattr(
        runtime_module,
        "connect_live_page_content_runtime_client_v1",
        fake_connect,
    )
    monkeypatch.setattr(
        dispatcher_module,
        "prepare_and_dispatch_live_page_content_v1",
        fake_prepare_and_dispatch,
    )

    result = runtime_tasks.dispatch_live_page_content_task.run(
        str(organization_id),
        str(journey_id),
    )

    assert calls[0][0] == "connect"
    assert calls[1] == (client, organization_id, journey_id)
    assert result["temporal_command"] == "START_OR_FOLLOW"
    assert result["agent_executed_in_dispatcher"] is False
    assert result["provider_call_count"] == 0
    assert result["provider_send_count"] == 0
    assert result["customer_side_effect_count"] == 0


def test_dispatch_reconciliation_repeats_until_temporal_receipt_then_stops(
    settings,
    monkeypatch,
) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    subject = _real_eligible_subject("page-content-reconcile-dispatch")
    organization = subject["organization"]
    journey = subject["journey"]
    type(journey).objects.filter(
        organization_id=organization.id,
        status=JourneyStatus.ELIGIBLE,
    ).exclude(id=journey.id).update(status=JourneyStatus.REVIEW)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        runtime_tasks.dispatch_live_page_content_task,
        "delay",
        lambda organization_id, journey_id: calls.append((organization_id, journey_id)),
    )

    missing = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run()
    preparation = prepare_live_page_content_run(organization.id, journey.id)
    backed_off = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run()

    lease_now = timezone.now()
    IdempotencyRecord.objects.filter(
        logical_operation_id=f"live-page-dispatch:{journey.id}"
    ).update(
        started_at=lease_now - timedelta(seconds=3),
        expires_at=lease_now - timedelta(seconds=2),
        updated_at=lease_now - timedelta(seconds=2),
    )
    prepared = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run()

    expected = (str(organization.id), str(journey.id))
    assert calls == [expected, expected]
    assert missing["missing_team_run_count"] == 1
    assert missing["enqueued_dispatch_count"] == 1
    assert backed_off["examined_journey_count"] == 0
    assert backed_off["enqueued_dispatch_count"] == 0
    assert prepared["prepared_without_receipt_count"] == 1
    assert prepared["enqueued_dispatch_count"] == 1

    TeamRun.objects.filter(id=preparation.run_input.team_run_id.removeprefix("team-run:")).update(
        child_workflow_run_id=str(uuid4())
    )
    dispatched = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run()

    assert calls == [expected, expected]
    assert dispatched["already_dispatched_count"] == 0
    assert dispatched["examined_journey_count"] == 0
    assert dispatched["enqueued_dispatch_count"] == 0
    assert dispatched["agent_execution_count"] == 0
    assert dispatched["provider_call_count"] == 0


def test_dispatch_reconciliation_is_disabled_before_query_or_enqueue(
    settings,
    monkeypatch,
) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = False
    monkeypatch.setattr(
        runtime_tasks.dispatch_live_page_content_task,
        "delay",
        lambda *args: pytest.fail(f"disabled reconciliation enqueued {args!r}"),
    )

    result = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run()

    assert result["examined_journey_count"] == 0
    assert result["enqueued_dispatch_count"] == 0
    assert result["agent_execution_count"] == 0


def test_failed_dispatch_attempt_backs_off_without_starving_next_journey(
    settings,
    monkeypatch,
) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    poison = _real_eligible_subject("page-content-reconcile-poison")
    healthy = _real_eligible_subject("page-content-reconcile-healthy")
    for subject in (poison, healthy):
        journey = subject["journey"]
        type(journey).objects.filter(
            organization_id=subject["organization"].id,
            status=JourneyStatus.ELIGIBLE,
        ).exclude(id=journey.id).update(status=JourneyStatus.REVIEW)

    successful: list[tuple[str, str]] = []

    def enqueue(organization_id: str, journey_id: str) -> None:
        if journey_id == str(poison["journey"].id):
            raise RuntimeError("broker unavailable for first tenant")
        successful.append((organization_id, journey_id))

    monkeypatch.setattr(runtime_tasks.dispatch_live_page_content_task, "delay", enqueue)

    first = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run(limit=1)
    # Even after the poison tenant becomes retryable, its durable attempt
    # timestamp must place the never-attempted tenant ahead of it.
    lease_now = timezone.now()
    IdempotencyRecord.objects.filter(
        logical_operation_id=f"live-page-dispatch:{poison['journey'].id}"
    ).update(
        started_at=lease_now - timedelta(seconds=3),
        expires_at=lease_now - timedelta(seconds=2),
        updated_at=lease_now - timedelta(seconds=1),
    )
    second = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run(limit=1)

    assert first["enqueue_failure_count"] == 1
    assert first["enqueued_dispatch_count"] == 0
    assert second["enqueue_failure_count"] == 0
    assert second["enqueued_dispatch_count"] == 1
    assert successful == [(str(healthy["organization"].id), str(healthy["journey"].id))]


def test_dispatch_reconciliation_ignores_noneligible_live_journey(
    settings,
    monkeypatch,
) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    organization, campaign = _live_campaign("page-content-reconcile-review")
    account, decision, evidence = _account_and_decision(
        hypothesis=campaign.hypothesis,
        account_key="page-content-reconcile-review",
        review=True,
    )
    create_prospect_journey_from_decision(
        organization_id=organization.id,
        campaign_id=campaign.id,
        account=account,
        decision=decision,
        evidence=evidence,
    )
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        runtime_tasks.dispatch_live_page_content_task,
        "delay",
        lambda organization_id, journey_id: calls.append((organization_id, journey_id)),
    )

    result = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run()

    assert calls == []
    assert result["examined_journey_count"] == 0
    assert result["enqueued_dispatch_count"] == 0


def test_dispatch_reconciliation_ignores_nonpassing_or_stopped_eligible_rows(
    settings,
    monkeypatch,
) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    nonpassing = _real_eligible_subject("page-content-reconcile-nonpassing")
    stopped = _real_eligible_subject("page-content-reconcile-stopped")
    for subject in (nonpassing, stopped):
        type(subject["journey"]).objects.filter(
            organization_id=subject["organization"].id,
            status=JourneyStatus.ELIGIBLE,
        ).exclude(id=subject["journey"].id).update(status=JourneyStatus.REVIEW)
    type(nonpassing["journey"]).objects.filter(id=nonpassing["journey"].id).update(
        account_gate_status=GateOutcome.FAIL
    )
    stopped_journey = stopped["journey"]
    AutomationStopLatch.objects.create(
        organization_id=stopped_journey.organization_id,
        execution_mode=stopped_journey.execution_mode,
        correlation_id=stopped_journey.correlation_id,
        simulation=False,
        scenario_id=None,
        journey=stopped_journey,
        normalized_account_key=stopped_journey.normalized_account_key,
        source_event_id=uuid4(),
        reason=StopReason.REPLY,
        latched_at=timezone.now(),
    )
    monkeypatch.setattr(
        runtime_tasks.dispatch_live_page_content_task,
        "delay",
        lambda *args: pytest.fail(f"unsafe Journey was dispatched: {args!r}"),
    )

    result = runtime_tasks.reconcile_pending_live_page_content_dispatches_task.run()

    assert result["examined_journey_count"] == 0
    assert result["enqueued_dispatch_count"] == 0
