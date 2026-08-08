"""Stable Temporal identifiers for the GrowthProgram Supervisor boundary.

These v2 names are intentionally separate from the runtime-probe Supervisor
v1 history.  Once released they are persisted API and must not be renamed.
"""

PROGRAM_GROWTH_SUPERVISOR_WORKFLOW_V2 = "showra.growth.program_supervisor.v2"

PLAN_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2 = "showra.growth.program_supervisor.plan_cycle.v2"
COMPLETE_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2 = "showra.growth.program_supervisor.complete_cycle.v2"

PROGRAM_SUPERVISOR_PAUSE_SIGNAL_V2 = "showra.growth.program_supervisor.pause.v2"
PROGRAM_SUPERVISOR_RESUME_SIGNAL_V2 = "showra.growth.program_supervisor.resume.v2"
PROGRAM_SUPERVISOR_STOP_SIGNAL_V2 = "showra.growth.program_supervisor.stop.v2"
PROGRAM_SUPERVISOR_WAKE_SIGNAL_V2 = "showra.growth.program_supervisor.wake.v2"
PROGRAM_SUPERVISOR_SNAPSHOT_QUERY_V2 = "showra.growth.program_supervisor.snapshot.v2"

PROGRAM_SUPERVISOR_INITIAL_PATCH_V2 = "showra-growth-program-supervisor-initial-v2"
PROGRAM_SUPERVISOR_SIGNAL_BARRIER_PATCH_V2 = "showra-growth-program-supervisor-signal-barrier-v2"
PROGRAM_SUPERVISOR_COMPLETION_RECONCILIATION_PATCH_V2 = (
    "showra-growth-program-supervisor-completion-reconciliation-v2"
)
