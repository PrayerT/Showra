"""Pinned Temporal names for the canonical direct-review verifier lane."""

CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_AGENT_V1 = (
    "showra_growth_canonical_direct_review_source_verifier_v1"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_MODEL_ACTIVITY_V1 = (
    f"agent__{CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_AGENT_V1}__model_request"
)

CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1 = (
    "showra-growth-canonical-direct-review-source-verifier-v1"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1 = (
    "showra-growth-canonical-direct-review-source-verifier-v1"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_DEPLOYMENT_NAME_V1 = (
    "showra-growth-canonical-direct-review-source-verifier-worker-v1"
)
LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1 = (
    "showra-growth-load-canonical-direct-review-agent-input-v1"
)
PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1 = (
    "showra-growth-persist-canonical-direct-review-proposal-v1"
)
FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1 = (
    "showra-growth-finalize-canonical-direct-review-run-v1"
)
FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1 = "showra-growth-fail-canonical-direct-review-run-v1"

__all__ = [
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_AGENT_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_DEPLOYMENT_NAME_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_MODEL_ACTIVITY_V1",
    "FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1",
    "FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1",
    "LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1",
    "PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1",
]
