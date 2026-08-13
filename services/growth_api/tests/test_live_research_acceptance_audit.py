from __future__ import annotations

import json
from io import StringIO
from uuid import UUID

from growth_runtime import live_research_acceptance_audit as audit
from growth_runtime.live_research_supervisor_contracts import (
    LiveResearchSupervisorSnapshotV1,
    live_research_team_result_ref_v1,
)
from growth_runtime.management.commands import audit_live_research_team_run as command

ORGANIZATION_ID = UUID("c9a45e22-2ab0-4e34-9e14-687a225c5132")
BINDING_ID = UUID("95be6e5e-571c-40ec-a4c5-754b157fc00b")
TEAM_RUN_ID = UUID("d9cd65cf-1a83-4cab-aeba-cd14e7adc3da")
TEAM_ID = UUID("739a209b-ea59-45bf-9f26-2d8e211ef0da")
RESULT_HASH = "a" * 64


def _database(*, accepted: bool, team_run: bool = True) -> dict[str, object]:
    return {
        "state": "TERMINAL" if team_run else "PENDING",
        "organization_id": str(ORGANIZATION_ID),
        "runtime_binding_id": str(BINDING_ID),
        "team_run_id": str(TEAM_RUN_ID) if team_run else None,
        "checks": {"all_database_predicates": accepted} if team_run else {},
        "failures": [] if accepted else ["EXPECTED_DATABASE_FAILURE"],
        "binding": {
            "temporal_namespace": "showra-growth-live-shadow-v1",
            "task_queue": "showra-growth-live-research-supervisor-v1",
            "workflow_id": "root-workflow",
        }
        if team_run
        else None,
        "team_run": {"child_workflow_id": "child-workflow"} if team_run else None,
    }


def _temporal(*, accepted: bool) -> dict[str, object]:
    return {
        "state": "QUERIED",
        "checks": {"all_temporal_predicates": accepted},
        "failures": [] if accepted else ["EXPECTED_TEMPORAL_FAILURE"],
    }


def _supervisor_snapshot(
    *,
    failed_child_workflows: int = 13,
    last_team_run_id: str | None = None,
) -> LiveResearchSupervisorSnapshotV1:
    team_run_ref = last_team_run_id or f"team-run:{TEAM_RUN_ID}"
    return LiveResearchSupervisorSnapshotV1(
        organization_id=f"organization:{ORGANIZATION_ID}",
        team_id=f"company-growth-team:{TEAM_ID}",
        runtime_binding_id=f"runtime-binding:{BINDING_ID}",
        supervisor_workflow_id="root-workflow",
        activation_epoch=1,
        binding_generation=1,
        status="WAITING",
        workflow_run_id="root-workflow-run",
        continuation_count=0,
        completed_team_runs=1,
        failed_team_runs=failed_child_workflows,
        pending_wake_count=0,
        pause_requested=False,
        stop_requested=False,
        duplicate_command_count=0,
        rejected_command_count=0,
        last_applied_revision=1,
        last_team_run_id=team_run_ref,
        last_team_run_result_ref=live_research_team_result_ref_v1(team_run_ref),
        last_team_run_result_hash=RESULT_HASH,
        last_team_run_outcome="NOOP",
    )


def _temporal_database_report(*, persisted_failed_team_runs: int = 10) -> dict[str, object]:
    return {
        "organization_id": str(ORGANIZATION_ID),
        "runtime_binding_id": str(BINDING_ID),
        "team_run_id": str(TEAM_RUN_ID),
        "binding": {
            "activation_epoch": 1,
            "generation": 1,
            "team_id": str(TEAM_ID),
        },
        "team_run": {
            "canonical_result_hash": RESULT_HASH,
        },
        "counts": {
            "failed_team_runs": persisted_failed_team_runs,
        },
    }


def test_verified_official_result_refs_require_exact_source_verifier_lineage() -> None:
    verified_ref = "source-evidence-snapshot:verified"

    assert audit._verified_official_evidence_result_refs(
        citation_refs=(verified_ref, verified_ref),
        indexed_visible_refs=(verified_ref,),
        official_chain_valid=True,
        source_verifier_chain_valid=True,
    ) == (verified_ref,)
    assert (
        audit._verified_official_evidence_result_refs(
            citation_refs=(verified_ref, "source-evidence-snapshot:arbitrary"),
            indexed_visible_refs=(verified_ref,),
            official_chain_valid=True,
            source_verifier_chain_valid=True,
        )
        is None
    )
    exact_refs = [
        f"live-research-team-result:{TEAM_RUN_ID}",
        "agent-artifact:verified",
        "artifact-application:verified",
        verified_ref,
    ]
    exact_arguments = {
        "result_ref": exact_refs[0],
        "artifact_refs": (exact_refs[1],),
        "application_refs": (exact_refs[2],),
        "buyer_evidence_refs": (verified_ref,),
    }
    assert audit._final_result_refs_are_exact(
        actual_refs=exact_refs,
        **exact_arguments,
    )
    assert not audit._final_result_refs_are_exact(
        actual_refs=[*exact_refs, "source-evidence-snapshot:arbitrary"],
        **exact_arguments,
    )
    assert (
        audit._verified_official_evidence_result_refs(
            citation_refs=(verified_ref,),
            indexed_visible_refs=(verified_ref,),
            official_chain_valid=True,
            source_verifier_chain_valid=False,
        )
        is None
    )


def test_supervisor_current_success_is_exact_but_failed_children_are_a_lower_bound() -> None:
    database = _temporal_database_report(persisted_failed_team_runs=10)
    snapshot = _supervisor_snapshot(failed_child_workflows=13)

    assert audit._supervisor_current_success_matches_database(
        snapshot,
        database,
        root_workflow_id="root-workflow",
    )
    assert audit._supervisor_failure_history_is_consistent(
        failed_child_workflows=snapshot.failed_team_runs,
        persisted_failed_team_runs=10,
    )
    assert not audit._supervisor_failure_history_is_consistent(
        failed_child_workflows=9,
        persisted_failed_team_runs=10,
    )

    drifted = _supervisor_snapshot(last_team_run_id="team-run:wrong-current-child")
    assert not audit._supervisor_current_success_matches_database(
        drifted,
        database,
        root_workflow_id="root-workflow",
    )


def test_orchestrator_does_not_query_temporal_without_team_run(monkeypatch) -> None:
    monkeypatch.setattr(
        audit,
        "collect_live_research_database_audit_v1",
        lambda **_kwargs: _database(accepted=False, team_run=False),
    )

    async def forbidden(_report):
        raise AssertionError("Temporal must not be queried before a TeamRun exists")

    monkeypatch.setattr(audit, "collect_live_research_temporal_audit_v1", forbidden)

    report = audit.run_live_research_acceptance_audit_v1(
        organization_id=ORGANIZATION_ID,
        runtime_binding_id=BINDING_ID,
    )

    assert report["accepted"] is False
    assert report["commands_dispatched"] == 0
    assert report["provider_calls"] == 0
    assert report["model_requests"] == 0
    assert report["temporal"]["state"] == "NOT_QUERIED"


def test_acceptance_requires_both_database_and_temporal_predicates(monkeypatch) -> None:
    monkeypatch.setattr(
        audit,
        "collect_live_research_database_audit_v1",
        lambda **_kwargs: _database(accepted=True),
    )

    async def accepted_temporal(_report):
        return _temporal(accepted=True)

    monkeypatch.setattr(
        audit,
        "collect_live_research_temporal_audit_v1",
        accepted_temporal,
    )
    accepted = audit.run_live_research_acceptance_audit_v1(
        organization_id=ORGANIZATION_ID,
        runtime_binding_id=BINDING_ID,
        team_run_id=TEAM_RUN_ID,
    )
    database_only = audit.run_live_research_acceptance_audit_v1(
        organization_id=ORGANIZATION_ID,
        runtime_binding_id=BINDING_ID,
        team_run_id=TEAM_RUN_ID,
        query_temporal=False,
    )

    assert accepted["accepted"] is True
    assert accepted["audit_mode"] == "READ_ONLY"
    assert database_only["accepted"] is False
    assert database_only["network_scope"] == "DATABASE_ONLY"


def test_temporal_transport_failure_is_redacted_into_one_reason(monkeypatch) -> None:
    monkeypatch.setattr(
        audit,
        "collect_live_research_database_audit_v1",
        lambda **_kwargs: _database(accepted=True),
    )

    async def unavailable(_report):
        raise RuntimeError("secret endpoint diagnostics")

    monkeypatch.setattr(
        audit,
        "collect_live_research_temporal_audit_v1",
        unavailable,
    )

    report = audit.run_live_research_acceptance_audit_v1(
        organization_id=ORGANIZATION_ID,
        runtime_binding_id=BINDING_ID,
        team_run_id=TEAM_RUN_ID,
    )

    assert report["accepted"] is False
    assert report["temporal"] == {
        "state": "QUERY_FAILED",
        "checks": {},
        "failures": ["TEMPORAL_READ_ONLY_QUERY_FAILED"],
    }
    assert "secret" not in json.dumps(report)


def test_command_emits_exactly_one_json_line(monkeypatch) -> None:
    expected = {
        "schema_version": audit.LIVE_RESEARCH_ACCEPTANCE_AUDIT_SCHEMA_V1,
        "accepted": False,
        "audit_mode": "READ_ONLY",
    }
    monkeypatch.setattr(
        command,
        "run_live_research_acceptance_audit_v1",
        lambda **_kwargs: expected,
    )
    stdout = StringIO()
    instance = command.Command(stdout=stdout)

    instance.handle(
        organization_id=str(ORGANIZATION_ID),
        runtime_binding_id=str(BINDING_ID),
        team_run_id=str(TEAM_RUN_ID),
        database_only=True,
    )

    lines = stdout.getvalue().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == expected
