"""Replay-stable names for automatic continuation discovery TeamRuns."""

from __future__ import annotations

import hashlib

LIVE_RESEARCH_DISCOVERY_ROUND_WORKFLOW_V2 = "showra.growth.live_research_discovery_round.v2"
EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2 = (
    "showra.growth.live_research_discovery_round.execute.v2"
)
CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2 = (
    "showra.growth.live_research_discovery_round.claim_source_verifier.v2"
)
RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2 = (
    "showra.growth.live_research_discovery_round.record_source_verifier_terminal.v2"
)
FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2 = (
    "showra.growth.live_research_discovery_round.finalize.v2"
)
TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2 = (
    "showra.growth.live_research_discovery_round.terminalize.v2"
)


def live_research_discovery_round_child_workflow_id_v2(
    *,
    team_id: str,
    activation_epoch: int,
    team_run_id: str,
) -> str:
    if not team_id.strip() or not team_run_id.strip() or activation_epoch < 1:
        raise ValueError("continuation discovery Workflow lineage is invalid")
    normalized_team_id = team_id.removeprefix("company-growth-team:")
    normalized_team_run_id = team_run_id.removeprefix("team-run:")
    digest = hashlib.sha256(
        f"{normalized_team_id}:{activation_epoch}:{normalized_team_run_id}".encode()
    ).hexdigest()[:32]
    return f"showra-growth-live-research-discovery-round:{digest}:v2"


def live_research_round_source_verifier_child_workflow_id_v2(
    *,
    team_run_id: str,
    issuer_key_ref: str,
    evidence_index_hash: str,
) -> str:
    if not team_run_id.strip() or not issuer_key_ref.strip() or not evidence_index_hash.strip():
        raise ValueError("continuation SourceVerifier Workflow lineage is invalid")
    digest = hashlib.sha256(
        f"{team_run_id}:{issuer_key_ref}:{evidence_index_hash}".encode()
    ).hexdigest()[:32]
    return f"source-verifier-round-child:{digest}"


def live_research_initial_source_verifier_child_workflow_id_v2(
    *,
    plan_ref: str,
    plan_hash: str,
) -> str:
    if not plan_ref.strip() or not plan_hash.strip():
        raise ValueError("initial SourceVerifier Workflow lineage is invalid")
    digest = hashlib.sha256(f"{plan_ref}:{plan_hash}".encode()).hexdigest()[:32]
    return f"source-verifier-initial-child:{digest}"


__all__ = [
    "CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2",
    "EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2",
    "FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2",
    "LIVE_RESEARCH_DISCOVERY_ROUND_WORKFLOW_V2",
    "RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2",
    "TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2",
    "live_research_discovery_round_child_workflow_id_v2",
    "live_research_initial_source_verifier_child_workflow_id_v2",
    "live_research_round_source_verifier_child_workflow_id_v2",
]
