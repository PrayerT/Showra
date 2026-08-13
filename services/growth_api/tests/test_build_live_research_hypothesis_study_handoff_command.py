from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from pydantic import ValidationError

from growth_runtime.live_research_hypothesis_study_preparation import (
    LiveResearchHypothesisStudyHandoffBuildRequestV1,
)


def test_builder_command_accepts_small_explicit_graph_request_and_emits_handoff(
    monkeypatch,
) -> None:
    organization_id = uuid4()
    team_run_id = uuid4()
    predecessor_id = uuid4()
    stop_id = uuid4()
    observed = {}
    expected = {
        "schema_version": "showra.growth.live-research-hypothesis-study-handoff.v1",
        "organization_id": str(organization_id),
        "actor_id": 4,
        "research_team_run_ref": f"team-run:{team_run_id}",
        "handoff_hash": "sha256:" + "1" * 64,
    }

    def fake_build(*, request):
        observed["request"] = request
        return SimpleNamespace(model_dump=lambda **_kwargs: expected)

    monkeypatch.setattr(
        "growth_runtime.management.commands."
        "build_live_research_hypothesis_study_handoff."
        "build_live_research_hypothesis_study_handoff_v1",
        fake_build,
    )
    stdout = StringIO()
    call_command(
        "build_live_research_hypothesis_study_handoff",
        organization_id=str(organization_id),
        actor_id=4,
        research_team_run_id=str(team_run_id),
        predecessor_hypothesis_id=str(predecessor_id),
        stop_command_id=[str(stop_id)],
        request_id="v8-build",
        stdout=stdout,
    )

    assert json.loads(stdout.getvalue()) == expected
    request = observed["request"]
    assert request.organization_id == organization_id
    assert request.actor_id == 4
    assert request.research_team_run_id == team_run_id
    assert request.predecessor_hypothesis_id == predecessor_id
    assert request.stop_command_ids == (stop_id,)
    assert request.exact_preparation_receipt_hash is None
    assert request.study_plan_ref is None


def test_builder_command_rejects_partial_study_selector_before_database_read() -> None:
    with pytest.raises(CommandError, match="BUILD_INPUT_INVALID"):
        call_command(
            "build_live_research_hypothesis_study_handoff",
            organization_id=str(uuid4()),
            actor_id=4,
            research_team_run_id=str(uuid4()),
            predecessor_hypothesis_id=str(uuid4()),
            stop_command_id=[str(uuid4())],
            study_plan_ref="live-study-plan:" + "1" * 32,
        )


def test_builder_command_dispatches_explicit_v3_with_two_rounds(monkeypatch) -> None:
    observed = {}
    expected = {
        "schema_version": "showra.growth.live-research-hypothesis-study-handoff.v3",
        "handoff_hash": "sha256:" + "3" * 64,
    }

    def fake_build(*, request):
        observed["request"] = request
        return SimpleNamespace(model_dump=lambda **_kwargs: expected)

    monkeypatch.setattr(
        "growth_runtime.management.commands."
        "build_live_research_hypothesis_study_handoff."
        "build_live_research_hypothesis_study_handoff_v3",
        fake_build,
    )
    scheduled = datetime(2026, 8, 12, 2, 0, tzinfo=UTC)
    stdout = StringIO()
    call_command(
        "build_live_research_hypothesis_study_handoff",
        organization_id=str(uuid4()),
        actor_id=4,
        research_team_run_id=str(uuid4()),
        predecessor_hypothesis_id=str(uuid4()),
        stop_command_id=[str(uuid4())],
        handoff_version="v3",
        scheduled_round=[
            scheduled.isoformat(),
            (scheduled + timedelta(minutes=5)).isoformat(),
        ],
        stdout=stdout,
    )

    assert json.loads(stdout.getvalue()) == expected
    assert observed["request"].schema_version.endswith("build.v3")
    assert observed["request"].scheduled_rounds == (
        scheduled,
        scheduled + timedelta(minutes=5),
    )


def test_builder_contract_requires_real_integer_user_primary_key() -> None:
    with pytest.raises(ValidationError, match="actor_id"):
        LiveResearchHypothesisStudyHandoffBuildRequestV1.model_validate(
            {
                "organization_id": str(uuid4()),
                "actor_id": "4",
                "research_team_run_id": str(uuid4()),
                "predecessor_hypothesis_id": str(uuid4()),
                "stop_command_ids": [str(uuid4())],
            }
        )
