"""Pinned identifiers for the isolated LIVE Catalog product-truth lane."""

LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1 = "showra.growth.live_research_product_truth.live.v1"
LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1 = "showra-growth-live-research-product-truth-v1"
LIVE_RESEARCH_PRODUCT_TRUTH_DEPLOYMENT_NAME_V1 = "showra-growth-live-research-product-truth"
LIVE_RESEARCH_PRODUCT_TRUTH_BUILD_ID_FALLBACK_V1 = "live-research-product-truth-v1"

MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1 = (
    "showra.growth.live_research_product_truth.materialize.v1"
)


def live_research_product_truth_child_workflow_id_v1(
    *,
    team_id: str,
    activation_epoch: int,
    requesting_team_run_ref: str,
) -> str:
    """Derive one immutable preparation child per bounded research TeamRun."""

    normalized_team_id = team_id.removeprefix("company-growth-team:").strip()
    normalized_run_id = requesting_team_run_ref.removeprefix("team-run:").strip()
    if not normalized_team_id or not normalized_run_id or activation_epoch < 1:
        raise ValueError("LIVE product-truth child lineage is invalid")
    workflow_id = (
        "showra-growth-live-research-product-truth:"
        f"{normalized_team_id}:epoch-{activation_epoch}:"
        f"team-run-{normalized_run_id}:v1"
    )
    if len(workflow_id) > 256:
        raise ValueError("LIVE product-truth child workflow ID exceeds 256 characters")
    return workflow_id


__all__ = [
    "LIVE_RESEARCH_PRODUCT_TRUTH_BUILD_ID_FALLBACK_V1",
    "LIVE_RESEARCH_PRODUCT_TRUTH_DEPLOYMENT_NAME_V1",
    "LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1",
    "LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1",
    "MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1",
    "live_research_product_truth_child_workflow_id_v1",
]
