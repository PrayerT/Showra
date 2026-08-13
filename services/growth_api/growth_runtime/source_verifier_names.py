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


# LIVE V3 is a separate, pinned lane.  The V2 OFFLINE_REPLAY identifiers above
# remain frozen for replay compatibility.
SOURCE_VERIFIER_AGENT_V3 = "showra_growth_source_verifier_live_v3"
SOURCE_VERIFIER_MODEL_ACTIVITY_V3 = f"agent__{SOURCE_VERIFIER_AGENT_V3}__model_request"

SOURCE_VERIFIER_WORKFLOW_V3 = "showra.growth.source_verifier_team_run.live.v3"
SOURCE_VERIFIER_TASK_QUEUE_V3 = "showra-growth-source-verifier-live-v3"
SOURCE_VERIFIER_DEPLOYMENT_NAME_V3 = "showra-growth-source-verifier-live"
SOURCE_VERIFIER_BUILD_ID_FALLBACK_V3 = "source-verifier-live-v3"

ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3 = "showra.growth.source_verifier_run.admit.v3"
LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3 = (
    "showra.growth.source_verifier_run.load_verified_evidence_index.v3"
)
PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3 = (
    "showra.growth.source_verifier_run.persist_artifact.v3"
)
APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3 = "showra.growth.source_verifier_run.apply_stage.v3"
