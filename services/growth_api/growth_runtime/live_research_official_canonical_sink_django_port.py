"""Django persistence port for official canonical-sink readiness receipts.

The port records only the deterministic readiness receipt in ``TeamRun.usage``.
It never inserts or updates a canonical market-research row.  A future exact
operation worker may persist a pre-I/O graph under the dedicated usage key;
until then this port durably records ``BLOCKED`` and the precise missing
contract fields without fabricating historical Search/SourceFetch attempts.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Cast

from team_runtime.models import TeamRun
from teams.models import ExecutionMode

from .journey_contracts import canonical_payload_hash
from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
)
from .live_research_official_canonical_sink import (
    prepare_official_canonical_evidence_sink_v1,
)
from .live_research_official_canonical_sink_contracts import (
    OfficialCanonicalEvidenceSinkLedgerEntryV1,
    OfficialCanonicalEvidenceSinkRequestV1,
    OfficialCanonicalPreIoGraphV1,
)
from .live_research_round_planning import LiveResearchSourceVerifierTerminalV2

OFFICIAL_CANONICAL_PRE_IO_GRAPH_USAGE_KEY_V1 = "live_research_official_canonical_pre_io_graph_v1"
OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1 = "live_research_official_canonical_sink_ledger_v1"
OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1 = "live_research_official_canonical_sink_attempt_v1"

_INITIAL_BATCH_KEY = "live_research_initial_round_batch_v2"
_INITIAL_CLAIMS_KEY = "live_research_initial_round_source_verifier_claims_v2"
_INITIAL_TERMINALS_KEY = "live_research_initial_round_source_verifier_terminals_v2"
_CONTINUATION_BATCH_KEY = "live_research_discovery_round_batch_receipt_v2"
_CONTINUATION_CLAIMS_KEY = "live_research_discovery_round_source_verifier_claims_v2"
_CONTINUATION_TERMINALS_KEY = "live_research_discovery_round_source_verifier_terminals_v2"


class OfficialCanonicalEvidenceSinkPersistenceConflict(RuntimeError):
    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


def _json_model(model_type, value: Any, *, reason_code: str):
    try:
        return model_type.model_validate_json(
            json.dumps(
                value,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError) as error:
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(reason_code) from error


def _source_usage_keys(usage: dict[str, Any]) -> tuple[str, str, str]:
    initial = _INITIAL_BATCH_KEY in usage
    continuation = _CONTINUATION_BATCH_KEY in usage
    if initial == continuation:
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_BATCH_CARDINALITY_INVALID"
        )
    if initial:
        return _INITIAL_BATCH_KEY, _INITIAL_CLAIMS_KEY, _INITIAL_TERMINALS_KEY
    return _CONTINUATION_BATCH_KEY, _CONTINUATION_CLAIMS_KEY, _CONTINUATION_TERMINALS_KEY


def _source_receipts(
    usage: dict[str, Any],
) -> tuple[
    LiveResearchDiscoveryRoundBatchReceiptV2,
    tuple[LiveResearchDiscoveryRoundSourceVerifierClaimV2, ...],
    tuple[LiveResearchSourceVerifierTerminalV2, ...],
]:
    batch_key, claims_key, terminals_key = _source_usage_keys(usage)
    batch = _json_model(
        LiveResearchDiscoveryRoundBatchReceiptV2,
        usage[batch_key],
        reason_code="OFFICIAL_CANONICAL_SINK_BATCH_RECEIPT_INVALID",
    )
    raw_claims = usage.get(claims_key, {})
    raw_terminals = usage.get(terminals_key, {})
    if not isinstance(raw_claims, dict) or not isinstance(raw_terminals, dict):
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_SOURCE_VERIFIER_LEDGER_INVALID"
        )
    try:
        claims = tuple(
            _json_model(
                LiveResearchDiscoveryRoundSourceVerifierClaimV2,
                raw_claims[plan.issuer_key_ref],
                reason_code="OFFICIAL_CANONICAL_SINK_SOURCE_VERIFIER_CLAIM_INVALID",
            )
            for plan in batch.source_verifier_plans
        )
        terminals = tuple(
            _json_model(
                LiveResearchSourceVerifierTerminalV2,
                raw_terminals[plan.issuer_key_ref],
                reason_code="OFFICIAL_CANONICAL_SINK_SOURCE_VERIFIER_TERMINAL_INVALID",
            )
            for plan in batch.source_verifier_plans
        )
    except KeyError as error:
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_SOURCE_VERIFIER_SETTLEMENT_INCOMPLETE"
        ) from error
    if set(raw_claims) != {item.issuer_key_ref for item in claims} or set(raw_terminals) != {
        item.issuer_key_ref for item in terminals
    }:
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_SOURCE_VERIFIER_LEDGER_HAS_EXTRA_ROWS"
        )
    return batch, claims, terminals


def _existing_graph(usage: dict[str, Any]) -> OfficialCanonicalPreIoGraphV1 | None:
    raw = usage.get(OFFICIAL_CANONICAL_PRE_IO_GRAPH_USAGE_KEY_V1)
    if raw is None:
        return None
    return _json_model(
        OfficialCanonicalPreIoGraphV1,
        raw,
        reason_code="OFFICIAL_CANONICAL_PRE_IO_GRAPH_INVALID",
    )


def _expected_organization_ref(organization_id: UUID) -> str:
    return f"organization:{organization_id}"


def _expected_team_run_ref(team_run_id: UUID) -> str:
    return f"team-run:{team_run_id}"


@transaction.atomic
def record_official_canonical_evidence_sink_readiness_v1(
    *,
    organization_id: UUID | str,
    team_run_id: UUID | str,
) -> OfficialCanonicalEvidenceSinkLedgerEntryV1:
    """Persist one idempotent zero-write readiness result for a formal TeamRun."""

    try:
        organization_uuid = UUID(str(organization_id))
        team_run_uuid = UUID(str(team_run_id))
    except (TypeError, ValueError) as error:
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_SCOPE_INVALID"
        ) from error
    try:
        team_run = TeamRun.objects.select_for_update(of=("self",)).get(
            id=team_run_uuid,
            organization_id=organization_uuid,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except TeamRun.DoesNotExist as error:
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_TEAM_RUN_NOT_FOUND"
        ) from error
    usage = dict(team_run.usage)
    batch, claims, terminals = _source_receipts(usage)
    if batch.organization_id != _expected_organization_ref(
        organization_uuid
    ) or batch.team_run_id != _expected_team_run_ref(team_run_uuid):
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_TEAM_RUN_SCOPE_MISMATCH"
        )
    graph = _existing_graph(usage)
    idempotency_key = f"official-canonical-sink:{team_run_uuid}:{batch.batch_result_hash[7:23]}"
    request = OfficialCanonicalEvidenceSinkRequestV1(
        idempotency_key=idempotency_key,
        batch_receipt=batch,
        source_verifier_claims=claims,
        source_verifier_terminals=terminals,
        existing_canonical_graph=graph,
    )
    receipt = prepare_official_canonical_evidence_sink_v1(request)
    ledger = OfficialCanonicalEvidenceSinkLedgerEntryV1(
        organization_id=batch.organization_id,
        team_run_id=batch.team_run_id,
        idempotency_key=receipt.idempotency_key,
        request_hash=receipt.request_hash,
        preparation_ref=receipt.preparation_ref,
        preparation_receipt_hash=receipt.receipt_hash,
        preparation_receipt=receipt,
    )
    stored = usage.get(OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1)
    if stored is not None:
        existing = _json_model(
            OfficialCanonicalEvidenceSinkLedgerEntryV1,
            stored,
            reason_code="OFFICIAL_CANONICAL_SINK_LEDGER_INVALID",
        )
        if existing == ledger:
            return existing
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_LEDGER_CONFLICT"
        )
    usage[OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1] = ledger.model_dump(mode="json")
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])
    return ledger


def reconcile_pending_official_canonical_evidence_sink_readiness_v1(
    *,
    limit: int = 25,
) -> dict[str, int]:
    """Persist bounded readiness receipts without touching canonical evidence rows."""

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise OfficialCanonicalEvidenceSinkPersistenceConflict(
            "OFFICIAL_CANONICAL_SINK_RECONCILE_LIMIT_INVALID"
        )
    scan_limit = min(max(limit * 4, limit + 1), 400)
    initial_batch_only = Q(usage__has_key=_INITIAL_BATCH_KEY) & ~Q(
        usage__has_key=_CONTINUATION_BATCH_KEY
    )
    continuation_batch_only = Q(usage__has_key=_CONTINUATION_BATCH_KEY) & ~Q(
        usage__has_key=_INITIAL_BATCH_KEY
    )
    attempt_count_text = KeyTextTransform(
        "attempt_count",
        KeyTransform(OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1, "usage"),
    )
    safe_attempt_count_lookup = (
        f"usage__{OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1}__attempt_count__regex"
    )
    candidates = list(
        TeamRun.objects.filter(
            Q(initial_batch_only | continuation_batch_only),
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        .exclude(usage__has_key=OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1)
        .annotate(
            canonical_sink_attempt_count=Case(
                When(
                    **{safe_attempt_count_lookup: r"^[0-9]{1,9}$"},
                    then=Cast(attempt_count_text, IntegerField()),
                ),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by("canonical_sink_attempt_count", "created_at", "id")
        .values_list(
            "canonical_sink_attempt_count",
            "created_at",
            "organization_id",
            "id",
        )[:scan_limit]
    )
    recorded = 0
    blocked = 0
    failed = 0
    for _attempt_count, _created_at, organization_id, team_run_id in candidates:
        if recorded == limit:
            break
        try:
            ledger = record_official_canonical_evidence_sink_readiness_v1(
                organization_id=organization_id,
                team_run_id=team_run_id,
            )
        except OfficialCanonicalEvidenceSinkPersistenceConflict as error:
            failed += 1
            _record_official_canonical_sink_failure_attempt_v1(
                organization_id=organization_id,
                team_run_id=team_run_id,
                reason_code=error.reason_code,
            )
            continue
        recorded += 1
        if ledger.preparation_receipt.status.value == "BLOCKED":
            blocked += 1
    return {
        "candidate_count": len(candidates),
        "recorded_count": recorded,
        "blocked_count": blocked,
        "failed_count": failed,
        "canonical_write_count": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_call_count": 0,
        "model_request_count": 0,
        "customer_side_effect_count": 0,
    }


@transaction.atomic
def _record_official_canonical_sink_failure_attempt_v1(
    *,
    organization_id: UUID,
    team_run_id: UUID,
    reason_code: str,
) -> None:
    try:
        team_run = TeamRun.objects.select_for_update(of=("self",)).get(
            id=team_run_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except TeamRun.DoesNotExist:
        return
    usage = dict(team_run.usage)
    stored = usage.get(OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1, {})
    prior_count = stored.get("attempt_count", 0) if isinstance(stored, dict) else 0
    if not isinstance(prior_count, int) or isinstance(prior_count, bool) or prior_count < 0:
        prior_count = 0
    body = {
        "schema_version": "showra.growth.official-canonical-evidence-sink-attempt.v1",
        "status": "FAILED",
        "attempt_count": prior_count + 1,
        "reason_code": reason_code,
        "canonical_write_count": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_call_count": 0,
        "model_request_count": 0,
        "customer_side_effect_count": 0,
    }
    body["attempt_hash"] = canonical_payload_hash(body)
    usage[OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1] = body
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])


__all__ = [
    "OFFICIAL_CANONICAL_PRE_IO_GRAPH_USAGE_KEY_V1",
    "OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1",
    "OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1",
    "OfficialCanonicalEvidenceSinkPersistenceConflict",
    "record_official_canonical_evidence_sink_readiness_v1",
    "reconcile_pending_official_canonical_evidence_sink_readiness_v1",
]
