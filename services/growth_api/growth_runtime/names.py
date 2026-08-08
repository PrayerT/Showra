"""Stable external identifiers.

Temporal persists these names in history. Renaming one is a contract migration,
not an ordinary code refactor.
"""

COMPANY_GROWTH_SUPERVISOR_WORKFLOW_V1 = "showra.growth.company_growth_supervisor.v1"
COMPANY_GROWTH_TEAM_RUN_WORKFLOW_V1 = "showra.growth.company_growth_team_run.v1"

SUPERVISOR_PAUSE_SIGNAL_V1 = "showra.growth.supervisor.pause.v1"
SUPERVISOR_RESUME_SIGNAL_V1 = "showra.growth.supervisor.resume.v1"
SUPERVISOR_STOP_SIGNAL_V1 = "showra.growth.supervisor.stop.v1"
SUPERVISOR_WAKE_SIGNAL_V1 = "showra.growth.supervisor.wake.v1"
SUPERVISOR_CANCEL_TEAM_RUN_SIGNAL_V1 = "showra.growth.supervisor.cancel_team_run.v1"
SUPERVISOR_SNAPSHOT_QUERY_V1 = "showra.growth.supervisor.snapshot.v1"
TEAM_RUN_SNAPSHOT_QUERY_V1 = "showra.growth.team_run.snapshot.v1"

RUNTIME_PROBE_AGENT_V1 = "showra_growth_runtime_probe_v1"
RUNTIME_PROBE_MODEL_ACTIVITY_V1 = f"agent__{RUNTIME_PROBE_AGENT_V1}__model_request"
RUNTIME_PROBE_STREAM_ACTIVITY_V1 = f"agent__{RUNTIME_PROBE_AGENT_V1}__model_request_stream"
MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1 = "showra.growth.runtime_probe.mark_started.v1"
PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1 = "showra.growth.runtime_probe.persist_result.v1"
FINALIZE_RUNTIME_PROBE_TERMINAL_ACTIVITY_V1 = "showra.growth.runtime_probe.finalize_terminal.v1"
RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1 = "showra.growth.runtime_probe.recovery_delay.v1"
RECORD_RUNTIME_PROBE_RECOVERY_ACTIVITY_V1 = "showra.growth.runtime_probe.record_recovery.v1"

SUPERVISOR_INITIAL_PATCH_V1 = "showra-growth-supervisor-initial-v1"
SUPERVISOR_CAUSAL_COMMANDS_PATCH_V1 = "showra-growth-supervisor-causal-commands-v1"
SUPERVISOR_SIGNAL_INITIALIZATION_BARRIER_PATCH_V1 = (
    "showra-growth-supervisor-signal-initialization-barrier-v1"
)
TEAM_RUN_TERMINAL_PATCH_V1 = "showra-growth-team-run-terminal-v1"
TEAM_RUN_RECOVERY_DELAY_PATCH_V1 = "showra-growth-team-run-recovery-delay-v1"
TEAM_RUN_RECOVERY_ACCOUNTING_PATCH_V1 = "showra-growth-team-run-recovery-accounting-v1"

DEFAULT_RUNTIME_PROBE_TASK_QUEUE = "showra-growth-runtime-probe-v1"
RUNTIME_PROBE_DEPLOYMENT_NAME = "showra-growth-agent-runtime-probe"
RUNTIME_PROBE_BUILD_ID = "slice1-runtime-probe-v1"

RUNTIME_PROBE_ARTIFACT_SCHEMA_V1 = "showra.growth.runtime-probe-artifact.v1"
TEAM_RUN_INPUT_SCHEMA_V1 = "showra.growth.team-run-input.v1"
TEAM_RUN_RESULT_SCHEMA_V1 = "showra.growth.team-run-result.v1"
TEAM_RUN_TERMINAL_SCHEMA_V1 = "showra.growth.team-run-terminal.v1"
TEAM_RUN_RECOVERY_SCHEMA_V1 = "showra.growth.team-run-recovery.v1"
SUPERVISOR_INPUT_SCHEMA_V1 = "showra.growth.supervisor-input.v1"
SUPERVISOR_RESULT_SCHEMA_V1 = "showra.growth.supervisor-result.v1"
SUPERVISOR_CHECKPOINT_SCHEMA_V1 = "showra.growth.supervisor-checkpoint.v1"
SUPERVISOR_SNAPSHOT_SCHEMA_V1 = "showra.growth.supervisor-snapshot.v1"
RUNTIME_CONTROL_COMMAND_SCHEMA_V1 = "showra.growth.runtime-control-command.v1"
RUNTIME_WAKE_COMMAND_SCHEMA_V1 = "showra.growth.runtime-wake-command.v1"
RUNTIME_CANCEL_COMMAND_SCHEMA_V1 = "showra.growth.runtime-cancel-command.v1"
