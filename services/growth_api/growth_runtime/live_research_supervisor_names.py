"""Stable Temporal names for the Agent-led LIVE research root Supervisor.

These names are deliberately distinct from both the legacy LIVE Shadow root
and the bounded nine-role TeamRun coordinator.  They create new Temporal
histories and must not be renamed after release.
"""

from __future__ import annotations

LIVE_RESEARCH_SUPERVISOR_WORKFLOW_V1 = "showra.growth.live_research_supervisor.v1"
LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1 = "showra-growth-live-research-supervisor-v1"
LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1 = "showra-growth-live-research-supervisor"
LIVE_RESEARCH_SUPERVISOR_BUILD_ID_FALLBACK_V1 = "live-research-supervisor-v1"

LIVE_RESEARCH_SUPERVISOR_PAUSE_SIGNAL_V1 = "showra.growth.live_research_supervisor.pause.v1"
LIVE_RESEARCH_SUPERVISOR_RESUME_SIGNAL_V1 = "showra.growth.live_research_supervisor.resume.v1"
LIVE_RESEARCH_SUPERVISOR_STOP_SIGNAL_V1 = "showra.growth.live_research_supervisor.stop.v1"
LIVE_RESEARCH_SUPERVISOR_WAKE_SIGNAL_V1 = "showra.growth.live_research_supervisor.wake.v1"
LIVE_RESEARCH_SUPERVISOR_SNAPSHOT_QUERY_V1 = "showra.growth.live_research_supervisor.snapshot.v1"


def live_research_supervisor_workflow_id_v1(
    *,
    team_id: str,
    activation_epoch: int,
) -> str:
    """Derive the new root history ID from the immutable activation fence."""

    normalized_team_id = _reference_body(
        team_id,
        prefixes=("company-growth-team:", "team:"),
    )
    if not normalized_team_id or activation_epoch < 1:
        raise ValueError("LIVE research Supervisor workflow lineage is invalid")
    workflow_id = (
        f"showra-growth-live-research-supervisor:{normalized_team_id}:epoch-{activation_epoch}:v1"
    )
    if len(workflow_id) > 256:
        raise ValueError("LIVE research Supervisor workflow ID exceeds 256 characters")
    return workflow_id


def live_research_team_child_workflow_id_v2(
    *,
    team_id: str,
    activation_epoch: int,
    team_run_id: str,
) -> str:
    """Derive the bounded child ID without reusing a root workflow history."""

    normalized_team_id = _reference_body(
        team_id,
        prefixes=("company-growth-team:", "team:"),
    )
    normalized_team_run_id = _reference_body(
        team_run_id,
        prefixes=("team-run:",),
    )
    if not normalized_team_id or not normalized_team_run_id or activation_epoch < 1:
        raise ValueError("LIVE research TeamRun workflow lineage is invalid")
    workflow_id = (
        "showra-growth-live-research-team:"
        f"{normalized_team_id}:epoch-{activation_epoch}:"
        f"team-run-{normalized_team_run_id}:v2"
    )
    if len(workflow_id) > 256:
        raise ValueError("LIVE research TeamRun workflow ID exceeds 256 characters")
    return workflow_id


def _reference_body(value: str, *, prefixes: tuple[str, ...]) -> str:
    normalized = value.strip()
    for prefix in prefixes:
        if normalized.startswith(prefix):
            return normalized[len(prefix) :]
    return normalized


__all__ = [
    "LIVE_RESEARCH_SUPERVISOR_BUILD_ID_FALLBACK_V1",
    "LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1",
    "LIVE_RESEARCH_SUPERVISOR_PAUSE_SIGNAL_V1",
    "LIVE_RESEARCH_SUPERVISOR_RESUME_SIGNAL_V1",
    "LIVE_RESEARCH_SUPERVISOR_SNAPSHOT_QUERY_V1",
    "LIVE_RESEARCH_SUPERVISOR_STOP_SIGNAL_V1",
    "LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1",
    "LIVE_RESEARCH_SUPERVISOR_WAKE_SIGNAL_V1",
    "LIVE_RESEARCH_SUPERVISOR_WORKFLOW_V1",
    "live_research_supervisor_workflow_id_v1",
    "live_research_team_child_workflow_id_v2",
]
