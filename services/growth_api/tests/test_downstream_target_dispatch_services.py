from __future__ import annotations

from datetime import timedelta

import pytest

from market_research.downstream_target_dispatch_services import (
    DownstreamTargetDispatchConflict,
    DownstreamTargetDispatchError,
    mark_downstream_target_dispatch_dispatched,
    mark_downstream_target_dispatch_failed,
    select_due_downstream_target_dispatch_ids,
    stage_downstream_target_dispatch,
)
from market_research.models import (
    DownstreamTargetDispatchIntent,
    DownstreamTargetDispatchStatus,
)
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db


def _run_input(org_id, cand_id, **overrides):
    base = {
        "schema_version": "showra.downstream-target-runtime.v1",
        "organization_id": f"organization:{org_id}",
        "candidate_observation_id": f"candidate:{cand_id}",
        "platform": "GONGCHANG",
        "company_name": "济南元懿液压设备有限公司",
        "profile_url": "https://qiye.gongchang.com/jinanyy/",
        "page_text": "主营产品：液压泵",
        "verdict": "DOWNSTREAM",
        "rationale": "齿轮泵是粉末冶金件的典型下游应用。",
        "model": "qwen-plus",
        "prompt_version": "downstream-match.v1",
        "produced_at": "2026-08-17T00:00:00Z",
    }
    base.update(overrides)
    return base


def _workflow_id(org_id, cand_id):
    return f"downstream-target:organization:{org_id}:candidate:{cand_id}"


def test_stage_and_restage_are_idempotent():
    org, _run, cand, _evidence, _entity, now = _search_graph("dispatch-stage")
    run_input = _run_input(org.id, cand.id)
    workflow_id = _workflow_id(org.id, cand.id)

    first = stage_downstream_target_dispatch(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        workflow_id=workflow_id,
        run_input=run_input,
        produced_at=now,
    )
    second = stage_downstream_target_dispatch(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        workflow_id=workflow_id,
        run_input=run_input,
        produced_at=now,
    )

    assert first.id == second.id
    assert DownstreamTargetDispatchIntent.objects.count() == 1
    assert first.status == DownstreamTargetDispatchStatus.PENDING
    assert first.attempt_count == 0
    assert first.run_input["company_name"] == "济南元懿液压设备有限公司"


def test_stage_conflicts_on_differing_payload():
    org, _run, cand, _evidence, _entity, now = _search_graph("dispatch-conflict")
    workflow_id = _workflow_id(org.id, cand.id)
    run_input = _run_input(org.id, cand.id)
    stage_downstream_target_dispatch(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        workflow_id=workflow_id,
        run_input=run_input,
        produced_at=now,
    )

    changed = dict(run_input, company_name="另一家液压设备有限公司")
    with pytest.raises(DownstreamTargetDispatchConflict):
        stage_downstream_target_dispatch(
            organization_id=org.id,
            candidate_observation_id=cand.id,
            workflow_id=workflow_id,
            run_input=changed,
            produced_at=now,
        )


def test_stage_rejects_foreign_candidate():
    org, _run, cand, _evidence, _entity, now = _search_graph("dispatch-foreign")
    other_org, _orun, _ocand, _oev, _oentity, _onow = _search_graph("dispatch-foreign-2")
    with pytest.raises(DownstreamTargetDispatchError):
        stage_downstream_target_dispatch(
            organization_id=other_org.id,
            candidate_observation_id=cand.id,
            workflow_id=_workflow_id(other_org.id, cand.id),
            run_input=_run_input(other_org.id, cand.id),
            produced_at=now,
        )


def test_mark_dispatched_is_terminal():
    org, _run, cand, _evidence, _entity, now = _search_graph("dispatch-dispatched")
    intent = stage_downstream_target_dispatch(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        workflow_id=_workflow_id(org.id, cand.id),
        run_input=_run_input(org.id, cand.id),
        produced_at=now,
    )

    updated = mark_downstream_target_dispatch_dispatched(
        intent_id=intent.id,
        first_execution_run_id="run-123",
    )

    assert updated.status == DownstreamTargetDispatchStatus.DISPATCHED
    assert updated.first_execution_run_id == "run-123"
    assert updated.dispatched_at is not None
    assert updated.last_error_code == ""


def test_mark_failed_backs_off_then_selects_due():
    org, _run, cand, _evidence, _entity, now = _search_graph("dispatch-backoff")
    intent = stage_downstream_target_dispatch(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        workflow_id=_workflow_id(org.id, cand.id),
        run_input=_run_input(org.id, cand.id),
        produced_at=now,
    )

    failed = mark_downstream_target_dispatch_failed(
        intent_id=intent.id,
        error_code="TEMPORAL_UNAVAILABLE",
        now=now,
    )
    assert failed.status == DownstreamTargetDispatchStatus.PENDING
    assert failed.attempt_count == 1
    assert failed.last_error_code == "TEMPORAL_UNAVAILABLE"
    assert failed.next_attempt_at >= now + timedelta(seconds=30)

    # Not due at the failure time (backoff window has not elapsed).
    assert select_due_downstream_target_dispatch_ids(limit=10, now=now) == ()
    # Due once the backoff elapses.
    due = select_due_downstream_target_dispatch_ids(
        limit=10,
        now=now + timedelta(seconds=31),
    )
    assert due == (intent.id,)


def test_dispatched_intent_is_never_reselected():
    org, _run, cand, _evidence, _entity, now = _search_graph("dispatch-terminal")
    intent = stage_downstream_target_dispatch(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        workflow_id=_workflow_id(org.id, cand.id),
        run_input=_run_input(org.id, cand.id),
        produced_at=now,
    )
    mark_downstream_target_dispatch_dispatched(
        intent_id=intent.id,
        first_execution_run_id="run-456",
    )

    assert select_due_downstream_target_dispatch_ids(limit=10, now=now) == ()
