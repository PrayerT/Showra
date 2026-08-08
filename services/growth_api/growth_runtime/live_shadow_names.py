"""Persisted Temporal names for the send-disabled LIVE Shadow runtime."""

LIVE_SHADOW_NAMESPACE_V1 = "showra-growth-live-shadow-v1"
LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1 = "showra-growth-live-shadow-workflow-v1"
LIVE_SHADOW_LEDGER_TASK_QUEUE_V1 = "showra-growth-live-shadow-ledger-v1"
LIVE_SHADOW_NETWORK_TASK_QUEUE_V1 = "showra-growth-live-shadow-network-v1"
LIVE_SHADOW_TASK_QUEUE_V1 = LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1

LIVE_SHADOW_WORKFLOW_DEPLOYMENT_NAME_V1 = "showra-growth-live-shadow-workflow"
LIVE_SHADOW_LEDGER_DEPLOYMENT_NAME_V1 = "showra-growth-live-shadow-ledger"
LIVE_SHADOW_NETWORK_DEPLOYMENT_NAME_V1 = "showra-growth-live-shadow-network"
LIVE_SHADOW_DEPLOYMENT_NAME_V1 = LIVE_SHADOW_WORKFLOW_DEPLOYMENT_NAME_V1
LIVE_SHADOW_BUILD_ID_FALLBACK_V1 = "live-shadow-v1-local"

LIVE_SHADOW_SUPERVISOR_WORKFLOW_V1 = "showra.growth.live_shadow.supervisor.v1"
LIVE_SHADOW_ROUND_WORKFLOW_V1 = "showra.growth.live_shadow.round.v1"

RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1 = "showra.growth.live_shadow.reconcile_round.v1"
PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1 = "showra.growth.live_shadow.plan_round.v1"
RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1 = (
    "showra.growth.live_shadow.reserve_search_attempt.v1"
)
BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1 = "showra.growth.live_shadow.begin_search_attempt.v1"
EXECUTE_LIVE_SHADOW_SEARCH_ACTIVITY_V1 = "showra.growth.live_shadow.execute_search.v1"
COMMIT_LIVE_SHADOW_SEARCH_ACTIVITY_V1 = "showra.growth.live_shadow.commit_search.v1"
FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1 = "showra.growth.live_shadow.fail_search_attempt.v1"
PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1 = "showra.growth.live_shadow.plan_source_fetches.v1"
RESERVE_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1 = (
    "showra.growth.live_shadow.reserve_source_fetch_attempt.v1"
)
BEGIN_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1 = (
    "showra.growth.live_shadow.begin_source_fetch_attempt.v1"
)
FETCH_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1 = "showra.growth.live_shadow.fetch_source.v1"
COMMIT_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1 = "showra.growth.live_shadow.commit_source_fetch.v1"
FAIL_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1 = (
    "showra.growth.live_shadow.fail_source_fetch_attempt.v1"
)
FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1 = "showra.growth.live_shadow.finalize_round.v1"

LIVE_SHADOW_PAUSE_SIGNAL_V1 = "showra.growth.live_shadow.pause.v1"
LIVE_SHADOW_RESUME_SIGNAL_V1 = "showra.growth.live_shadow.resume.v1"
LIVE_SHADOW_STOP_SIGNAL_V1 = "showra.growth.live_shadow.stop.v1"
LIVE_SHADOW_SNAPSHOT_QUERY_V1 = "showra.growth.live_shadow.snapshot.v1"

LIVE_SHADOW_SUPERVISOR_INITIAL_PATCH_V1 = "showra-growth-live-shadow-supervisor-v1"
LIVE_SHADOW_ROUND_INITIAL_PATCH_V1 = "showra-growth-live-shadow-round-v1"
