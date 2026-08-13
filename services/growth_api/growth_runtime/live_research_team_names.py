"""Replay-stable identifiers for the integrated LIVE research team lane.

This lane is deliberately separate from the accepted OFFLINE_REPLAY portfolio
and journey histories.  It coordinates the nine-role company team without
granting customer-side write capabilities.
"""

LIVE_RESEARCH_TEAM_WORKFLOW_V1 = "showra.growth.live_research_team_run.v1"
LIVE_RESEARCH_TEAM_WORKFLOW_V2 = "showra.growth.live_research_team_run.v2"
LIVE_RESEARCH_TEAM_TASK_QUEUE_V1 = "showra-growth-live-research-team-v1"
LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V1 = "showra-growth-live-research-team"
LIVE_RESEARCH_TEAM_BUILD_ID_FALLBACK_V1 = "live-research-team-v1"
LIVE_RESEARCH_TEAM_TASK_QUEUE_V2 = "showra-growth-live-research-team-v2"
LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2 = "showra-growth-live-research-team-v2"
LIVE_RESEARCH_TEAM_BUILD_ID_FALLBACK_V2 = "live-research-team-v2"

ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1 = "showra.growth.live_research_team_run.admit.v1"
EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1 = "showra.growth.live_research_team_run.execute_role.v1"
RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1 = (
    "showra.growth.live_research_team_run.record_role_disposition.v1"
)
FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1 = "showra.growth.live_research_team_run.finalize.v1"

# V2 proposal handoff Activities are additive.  The V1 coordinator Activity
# names above stay frozen so existing histories continue to replay.
LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.load_role_input.v2"
)
PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.persist_role_artifact.v2"
)
APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.apply_role_stage.v2"
)
EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.execute_search_stage.v2"
)
TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.terminalize.v2"
)
RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3 = (
    "showra.growth.live_research_team_run.resolve_execution_lane.v3"
)
COMPLETE_LIVE_RESEARCH_EXACT_PREPARATION_ACTIVITY_V3 = (
    "showra.growth.live_research_team_run.complete_exact_preparation.v3"
)
LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.load_initial_round_batch.v2"
)
CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.claim_initial_round_source_verifier.v2"
)
RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.record_initial_round_source_verifier_terminal.v2"
)
RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2 = (
    "showra.growth.live_research_team_run.record_initial_round_source_verifier_summary.v2"
)
