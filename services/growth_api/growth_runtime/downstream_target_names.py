"""Stable names for the downstream-target discovery lane."""

DOWNSTREAM_TARGET_WORKFLOW_V1 = "showra.growth.downstream-target-workflow.v1"
DOWNSTREAM_TARGET_TASK_QUEUE_V1 = "showra-growth-downstream-target-v1"
DOWNSTREAM_TARGET_DEPLOYMENT_NAME_V1 = "showra-growth-downstream-target"
DOWNSTREAM_TARGET_BUILD_ID_FALLBACK_V1 = "downstream-target-v1-local"

FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1 = "showra.growth.fetch-downstream-target.v1"
EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1 = "showra.growth.evaluate-downstream-target.v1"

__all__ = [
    "DOWNSTREAM_TARGET_BUILD_ID_FALLBACK_V1",
    "DOWNSTREAM_TARGET_DEPLOYMENT_NAME_V1",
    "DOWNSTREAM_TARGET_TASK_QUEUE_V1",
    "DOWNSTREAM_TARGET_WORKFLOW_V1",
    "EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1",
    "FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1",
]
