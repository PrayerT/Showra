"""Stable identifiers for the Slice 3 Journey OFFLINE_REPLAY runtime."""

JOURNEY_OFFLINE_REPLAY_WORKFLOW_V1 = "showra.growth.journey_team_run.offline_replay.v1"

ADMIT_JOURNEY_RUN_ACTIVITY_V1 = "showra.growth.journey_run.admit.v1"
PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1 = "showra.growth.journey_run.persist_artifact.v1"
APPLY_JOURNEY_STAGE_ACTIVITY_V1 = "showra.growth.journey_run.apply_stage.v1"

ACCOUNT_RESEARCHER_AGENT_V1 = "showra_growth_account_researcher_v1"
CONTENT_SPECIALIST_AGENT_V1 = "showra_growth_content_specialist_v1"
EXPERIMENT_MANAGER_AGENT_V1 = "showra_growth_experiment_manager_v1"
ENGAGEMENT_AGENT_V1 = "showra_growth_engagement_agent_v1"

ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V1 = f"agent__{ACCOUNT_RESEARCHER_AGENT_V1}__model_request"
CONTENT_SPECIALIST_MODEL_ACTIVITY_V1 = f"agent__{CONTENT_SPECIALIST_AGENT_V1}__model_request"
EXPERIMENT_MANAGER_MODEL_ACTIVITY_V1 = f"agent__{EXPERIMENT_MANAGER_AGENT_V1}__model_request"
ENGAGEMENT_MODEL_ACTIVITY_V1 = f"agent__{ENGAGEMENT_AGENT_V1}__model_request"

JOURNEY_OFFLINE_REPLAY_TASK_QUEUE_V1 = "showra-growth-journey-offline-replay-v1"
JOURNEY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1 = "showra-growth-journey-offline-replay"
JOURNEY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1 = "slice3-journey-offline-replay-v1"

# Slice 4 GrowthProgram-owned Journey boundary.  The v1 identifiers above are
# persisted Temporal API and intentionally remain unchanged.
PROGRAM_JOURNEY_OFFLINE_REPLAY_WORKFLOW_V2 = (
    "showra.growth.program_journey_team_run.offline_replay.v2"
)

ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2 = "showra.growth.program_journey_run.admit.v2"
PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2 = (
    "showra.growth.program_journey_run.persist_artifact.v2"
)
APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2 = "showra.growth.program_journey_run.apply_stage.v2"

PROGRAM_JOURNEY_OFFLINE_REPLAY_TASK_QUEUE_V2 = "showra-growth-program-journey-offline-replay-v2"
PROGRAM_JOURNEY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V2 = "showra-growth-program-journey-offline-replay"
PROGRAM_JOURNEY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V2 = "slice4-program-journey-offline-replay-v2"

PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2 = "showra_growth_program_account_researcher_v2"
PROGRAM_CONTENT_SPECIALIST_AGENT_V2 = "showra_growth_program_content_specialist_v2"
PROGRAM_EXPERIMENT_MANAGER_AGENT_V2 = "showra_growth_program_experiment_manager_v2"
PROGRAM_ENGAGEMENT_AGENT_V2 = "showra_growth_program_engagement_agent_v2"

PROGRAM_ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V2 = (
    f"agent__{PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2}__model_request"
)
PROGRAM_CONTENT_SPECIALIST_MODEL_ACTIVITY_V2 = (
    f"agent__{PROGRAM_CONTENT_SPECIALIST_AGENT_V2}__model_request"
)
PROGRAM_EXPERIMENT_MANAGER_MODEL_ACTIVITY_V2 = (
    f"agent__{PROGRAM_EXPERIMENT_MANAGER_AGENT_V2}__model_request"
)
PROGRAM_ENGAGEMENT_MODEL_ACTIVITY_V2 = f"agent__{PROGRAM_ENGAGEMENT_AGENT_V2}__model_request"

# Outcome recommendation agent: one Journey's real outcome (events, follow-up,
# deterministic fence state) becomes a CONTINUE | ITERATE | STOP | PAUSE draft.
PROGRAM_OUTCOME_AGENT_V2 = "showra_growth_program_outcome_agent_v2"
PROGRAM_OUTCOME_MODEL_ACTIVITY_V2 = f"agent__{PROGRAM_OUTCOME_AGENT_V2}__model_request"
