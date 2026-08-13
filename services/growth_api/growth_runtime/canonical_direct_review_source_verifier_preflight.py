"""Read-only frozen preflight for the exact direct-review START boundary."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass

from django.db import transaction

from growth_runtime.canonical_direct_review_source_verifier_django_port import (
    _load_exact_graph,
    _run_input,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewSourceVerifierRunInputV1,
)
from growth_runtime.journey_contracts import canonical_payload_hash
from team_runtime.models import TeamRun, TeamRunStatus


class CanonicalDirectReviewPreflightError(ValueError):
    """Sanitized error at the read-only direct-review START boundary."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


_INPUT_KEYS = {
    "organization_id": "organization_id",
    "search_run_id": "target_run_id",
    "candidate_observation_id": "target_candidate_id",
    "registry_attempt_id": "registry_attempt_id",
    "issuer_profile_attempt_id": "profile_attempt_id",
    "identity_bundle_id": "identity_bundle_id",
    "registry_evidence_snapshot_id": "registry_snapshot_id",
    "legal_entity_id": "entity_id",
    "source_search_run_id": "source_run_id",
    "source_candidate_observation_id": "source_candidate_id",
    "source_fetch_attempt_id": "source_fetch_attempt_id",
    "source_fetch_authority_pin_id": "source_fetch_pin_id",
    "source_evidence_snapshot_id": "source_snapshot_id",
    "related_entity_observation_id": "related_observation_id",
    "related_target_discovery_attempt_id": "target_discovery_id",
}


@dataclass(frozen=True, slots=True)
class CanonicalDirectReviewPreflightV1:
    organization_id: str
    team_run_id: str
    workflow_id: str
    frozen_preflight_hash: str
    state: str
    model_manifest_hash: str
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0
    temporal_start_count: int = 0
    model_request_count: int = 0
    tool_call_count: int = 0

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": "showra.canonical-direct-review-start-preflight.v1",
            "organization_id": self.organization_id,
            "team_run_id": self.team_run_id,
            "workflow_id": self.workflow_id,
            "frozen_preflight_hash": self.frozen_preflight_hash,
            "state": self.state,
            "model_manifest_hash": self.model_manifest_hash,
            "provider_call_count": self.provider_call_count,
            "provider_send_count": self.provider_send_count,
            "customer_side_effect_count": self.customer_side_effect_count,
            "temporal_start_count": self.temporal_start_count,
            "model_request_count": self.model_request_count,
            "tool_call_count": self.tool_call_count,
        }


def _uuid(value: object) -> uuid.UUID:
    try:
        parsed = uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewPreflightError("DIRECT_REVIEW_START_RECEIPT_ID_INVALID") from exc
    if str(parsed) != value:
        raise CanonicalDirectReviewPreflightError("DIRECT_REVIEW_START_RECEIPT_ID_INVALID")
    return parsed


def _values(receipt_ids: Mapping[str, str]) -> dict[str, uuid.UUID]:
    if frozenset(receipt_ids) != frozenset(_INPUT_KEYS):
        raise CanonicalDirectReviewPreflightError("DIRECT_REVIEW_START_RECEIPT_KEYSET_INVALID")
    return {
        graph_key: _uuid(receipt_ids[input_key]) for input_key, graph_key in _INPUT_KEYS.items()
    }


def _expected_run_input(
    *, values: dict[str, uuid.UUID]
) -> CanonicalDirectReviewSourceVerifierRunInputV1:
    graph = _load_exact_graph(**values)
    operation_suffix = str(values["target_discovery_id"])
    workflow_id = f"canonical-direct-review:{values['organization_id']}:{operation_suffix}"
    team_run_id = uuid.uuid5(uuid.NAMESPACE_URL, workflow_id)
    account_item_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:account-application")
    source_item_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{workflow_id}:source-verifier")
    return _run_input(
        graph=graph,
        team_run_id=team_run_id,
        account_item_id=account_item_id,
        source_item_id=source_item_id,
        workflow_id=workflow_id,
    )


@transaction.atomic
def preflight_canonical_direct_review_start_v1(
    *, receipt_ids: Mapping[str, str]
) -> CanonicalDirectReviewPreflightV1:
    """Rebuild one exact graph without creating a TeamRun, Event, or WorkItem."""

    values = _values(receipt_ids)
    run_input = _expected_run_input(values=values)
    team_run_id = uuid.UUID(run_input.team_run_id.removeprefix("team-run:"))
    existing = (
        TeamRun.objects.filter(id=team_run_id, organization_id=values["organization_id"])
        .only("status", "usage", "child_workflow_id")
        .first()
    )
    if existing is None:
        state = "READY_TO_PREPARE"
    elif existing.child_workflow_id != run_input.workflow_id or existing.usage.get(
        "run_input"
    ) != run_input.model_dump(mode="json"):
        raise CanonicalDirectReviewPreflightError("DIRECT_REVIEW_START_EXISTING_RUN_DRIFT")
    elif existing.status == TeamRunStatus.COMPLETED:
        state = "ALREADY_COMPLETED"
    elif existing.status in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        state = "READY_TO_START_OR_FOLLOW"
    else:
        raise CanonicalDirectReviewPreflightError("DIRECT_REVIEW_START_EXISTING_RUN_TERMINAL")
    document = {
        "receipt_ids": {key: str(receipt_ids[key]) for key in sorted(_INPUT_KEYS)},
        "run_input": run_input.model_dump(mode="json"),
        "model_manifest": run_input.model_manifest.model_dump(mode="json"),
    }
    return CanonicalDirectReviewPreflightV1(
        organization_id=str(values["organization_id"]),
        team_run_id=str(team_run_id),
        workflow_id=run_input.workflow_id,
        frozen_preflight_hash=f"sha256:{canonical_payload_hash(document)}",
        state=state,
        model_manifest_hash=f"sha256:{canonical_payload_hash(run_input.model_manifest)}",
        run_input=run_input,
    )


__all__ = [
    "CanonicalDirectReviewPreflightError",
    "CanonicalDirectReviewPreflightV1",
    "preflight_canonical_direct_review_start_v1",
]
