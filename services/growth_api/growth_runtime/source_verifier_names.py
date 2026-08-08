"""Stable identifiers for the roster v2 SourceVerifier lane."""

SOURCE_VERIFIER_AGENT_V2 = "showra_growth_source_verifier_v2"
SOURCE_VERIFIER_MODEL_ACTIVITY_V2 = f"agent__{SOURCE_VERIFIER_AGENT_V2}__model_request"

SOURCE_VERIFIER_WORKFLOW_V2 = "showra.growth.source_verifier_team_run.offline_replay.v2"
SOURCE_VERIFIER_TASK_QUEUE_V2 = "showra-growth-source-verifier-offline-replay-v2"
SOURCE_VERIFIER_DEPLOYMENT_NAME_V2 = "showra-growth-source-verifier"
SOURCE_VERIFIER_BUILD_ID_FALLBACK_V2 = "source-verifier-offline-replay-v2"

ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V2 = "showra.growth.source_verifier_run.admit.v2"
PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V2 = (
    "showra.growth.source_verifier_run.persist_artifact.v2"
)
APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V2 = "showra.growth.source_verifier_run.apply_stage.v2"
