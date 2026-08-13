"""Deterministic readiness gate for the official -> canonical evidence sink.

This module performs no ORM, network, model, Provider, qualification, Journey,
or customer-side operation.  In particular it never converts the bridge's
``ADAPTER_FETCH_AND_PROVENANCE_ONLY`` receipt into a canonical exact operation
after the fact.  Existing canonical refs are merely prepared for a later
database revalidation by the normal ``market_research.services`` boundaries.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import TypeAdapter

from .journey_contracts import canonical_payload_hash
from .live_research_discovery_round_contracts import (
    assert_live_research_discovery_source_verifier_settlement_v2,
)
from .live_research_official_batch import LiveResearchOfficialBatchClaimStateV2
from .live_research_official_canonical_sink_contracts import (
    OfficialCanonicalContractGapV1,
    OfficialCanonicalEvidenceSinkReceiptV1,
    OfficialCanonicalEvidenceSinkRequestV1,
    OfficialCanonicalObjectTypeV1,
    OfficialCanonicalPreIoGraphV1,
    OfficialCanonicalSinkStatusV1,
    OfficialCanonicalTargetPlanV1,
    OfficialCanonicalTargetStatusV1,
)


class OfficialCanonicalEvidenceSinkConflict(RuntimeError):
    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


def _hash(value: dict[str, object]) -> str:
    serialized = TypeAdapter(dict[str, object]).dump_python(value, mode="json")
    return canonical_payload_hash(serialized)


def _unique(values: Iterable[str], *, limit: int = 16) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
        if len(result) == limit:
            break
    return tuple(result)


def _missing_graph_gaps() -> tuple[OfficialCanonicalContractGapV1, ...]:
    return (
        OfficialCanonicalContractGapV1(
            target_contract=OfficialCanonicalObjectTypeV1.SEARCH_RUN,
            reason_code="CANONICAL_SEARCH_OPERATION_PRECLAIM_MISSING",
            required_fields=(
                "live_shadow_study_ref",
                "search_run_ref",
                "search_attempt_ref",
                "search_page_receipt_ref",
            ),
        ),
        OfficialCanonicalContractGapV1(
            target_contract=OfficialCanonicalObjectTypeV1.SEARCH_CANDIDATE_OBSERVATION,
            reason_code="CANONICAL_SEARCH_PAGE_RECEIPT_MISSING",
            required_fields=(
                "search_page_receipt_ref",
                "search_candidate_observation_ref",
            ),
        ),
        OfficialCanonicalContractGapV1(
            target_contract=OfficialCanonicalObjectTypeV1.SOURCE_FETCH_ATTEMPT,
            reason_code="CANONICAL_SOURCE_FETCH_OPERATION_PRECLAIM_MISSING",
            required_fields=(
                "official_fetch_operation_ref",
                "source_fetch_attempt_ref",
                "network_started_at",
            ),
        ),
        OfficialCanonicalContractGapV1(
            target_contract=OfficialCanonicalObjectTypeV1.SOURCE_EVIDENCE_SNAPSHOT,
            reason_code="CANONICAL_V1_SOURCE_SNAPSHOT_UNAVAILABLE",
            required_fields=(
                "source_fetch_attempt_ref",
                "staged_result_ref",
                "full_sanitized_content_hash",
                "provider_receipt_verifier_ref",
            ),
        ),
        OfficialCanonicalContractGapV1(
            target_contract=OfficialCanonicalObjectTypeV1.LEGAL_ENTITY_IDENTITY,
            reason_code="OFFICIAL_REGISTRY_EVIDENCE_MISSING",
            required_fields=(
                "official_registry_evidence_ref",
                "registration_identifier",
                "jurisdiction",
            ),
        ),
        OfficialCanonicalContractGapV1(
            target_contract=OfficialCanonicalObjectTypeV1.BUYER_SIGNAL_OBSERVATION,
            reason_code="ACTIVE_BUYER_SIGNAL_EVIDENCE_MISSING",
            required_fields=(
                "legal_entity_identity_ref",
                "active_buyer_signal_evidence_ref",
                "signal_freshness",
            ),
        ),
    )


def _identity_signal_gaps() -> tuple[OfficialCanonicalContractGapV1, ...]:
    return _missing_graph_gaps()[-2:]


def _graph_error_codes(
    request: OfficialCanonicalEvidenceSinkRequestV1,
    graph: OfficialCanonicalPreIoGraphV1,
) -> tuple[str, ...]:
    batch = request.batch_receipt
    result = batch.batch_result
    reasons: list[str] = []
    if graph.organization_id != batch.organization_id or graph.team_run_id != batch.team_run_id:
        reasons.append("CANONICAL_PRE_IO_GRAPH_TEAM_SCOPE_MISMATCH")

    by_issuer = {item.issuer_key_ref: item for item in graph.candidates}
    observed_issuers = {item.issuer_key.issuer_key_ref: item for item in result.issuer_groups}
    if set(by_issuer) != set(observed_issuers):
        reasons.append("CANONICAL_CANDIDATE_SET_MISMATCH")

    terminal_by_issuer = {
        item.issuer_key.issuer_key_ref: item for item in result.issuer_terminal_results
    }
    for issuer_key, item in by_issuer.items():
        terminal = terminal_by_issuer.get(issuer_key)
        if terminal is None:
            if item.fetch_state != "NOT_SELECTED":
                reasons.append("CANONICAL_UNSELECTED_ISSUER_FETCH_DRIFT")
            continue
        expected_state = terminal.terminal_fetch_claim.state.value
        if (
            item.official_fetch_operation_ref != terminal.terminal_fetch_claim.operation_ref
            or item.fetch_state != expected_state
        ):
            reasons.append("CANONICAL_SOURCE_FETCH_OPERATION_MAPPING_MISMATCH")
            continue
        evidence = terminal.official_evidence
        if expected_state == LiveResearchOfficialBatchClaimStateV2.SUCCEEDED.value:
            if (
                evidence is None
                or item.source_content_hash != evidence.source_content_hash.removeprefix("sha256:")
                or not item.fetch_receipt_verified
            ):
                reasons.append("CANONICAL_SOURCE_EVIDENCE_MAPPING_MISMATCH")
        elif evidence is not None:
            reasons.append("CANONICAL_FAILED_FETCH_HAS_EVIDENCE")
    return _unique(reasons)


def _blocked_target_plans() -> tuple[OfficialCanonicalTargetPlanV1, ...]:
    return (
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SEARCH_RUN,
            status=OfficialCanonicalTargetStatusV1.BLOCKED,
            reason_codes=("CANONICAL_SEARCH_OPERATION_PRECLAIM_MISSING",),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SEARCH_CANDIDATE_OBSERVATION,
            status=OfficialCanonicalTargetStatusV1.BLOCKED,
            reason_codes=("CANONICAL_SEARCH_PAGE_RECEIPT_MISSING",),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SOURCE_FETCH_ATTEMPT,
            status=OfficialCanonicalTargetStatusV1.BLOCKED,
            reason_codes=("CANONICAL_SOURCE_FETCH_OPERATION_PRECLAIM_MISSING",),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SOURCE_EVIDENCE_SNAPSHOT,
            status=OfficialCanonicalTargetStatusV1.BLOCKED,
            reason_codes=(
                "CANONICAL_V1_SOURCE_SNAPSHOT_UNAVAILABLE",
                "OFFICIAL_RECEIPT_PROVENANCE_ONLY",
            ),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.LEGAL_ENTITY_IDENTITY,
            status=OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN,
            reason_codes=(
                "OFFICIAL_ISSUER_IDENTITY_UNVERIFIED",
                "OFFICIAL_REGISTRY_EVIDENCE_MISSING",
            ),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.BUYER_SIGNAL_OBSERVATION,
            status=OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN,
            reason_codes=(
                "ACTIVE_BUYER_SIGNAL_EVIDENCE_MISSING",
                "LEGAL_ENTITY_UNRESOLVED",
            ),
        ),
    )


def _existing_target_plans(
    graph: OfficialCanonicalPreIoGraphV1,
) -> tuple[OfficialCanonicalTargetPlanV1, ...]:
    fetch_attempt_refs = tuple(
        item.source_fetch_attempt_ref
        for item in graph.candidates
        if item.source_fetch_attempt_ref is not None
    )
    evidence_snapshot_refs = tuple(
        item.source_evidence_snapshot_ref
        for item in graph.candidates
        if item.source_evidence_snapshot_ref is not None
    )
    return (
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SEARCH_RUN,
            status=OfficialCanonicalTargetStatusV1.EXISTING_DB_REVALIDATION_REQUIRED,
            existing_refs=(graph.search_run_ref,),
            reason_codes=("CANONICAL_DB_REVALIDATION_REQUIRED",),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SEARCH_CANDIDATE_OBSERVATION,
            status=OfficialCanonicalTargetStatusV1.EXISTING_DB_REVALIDATION_REQUIRED,
            existing_refs=tuple(item.search_candidate_observation_ref for item in graph.candidates),
            reason_codes=("CANONICAL_DB_REVALIDATION_REQUIRED",),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SOURCE_FETCH_ATTEMPT,
            status=(
                OfficialCanonicalTargetStatusV1.EXISTING_DB_REVALIDATION_REQUIRED
                if fetch_attempt_refs
                else OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
            ),
            existing_refs=fetch_attempt_refs,
            reason_codes=(
                ("CANONICAL_DB_REVALIDATION_REQUIRED",)
                if fetch_attempt_refs
                else ("NO_SELECTED_OFFICIAL_FETCH",)
            ),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.SOURCE_EVIDENCE_SNAPSHOT,
            status=(
                OfficialCanonicalTargetStatusV1.EXISTING_DB_REVALIDATION_REQUIRED
                if evidence_snapshot_refs
                else OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
            ),
            existing_refs=evidence_snapshot_refs,
            reason_codes=(
                (
                    "CANONICAL_DB_REVALIDATION_REQUIRED",
                    "OFFICIAL_RECEIPT_PROVENANCE_ONLY",
                )
                if evidence_snapshot_refs
                else (
                    "NO_SUCCESSFUL_OFFICIAL_FETCH",
                    "OFFICIAL_RECEIPT_PROVENANCE_ONLY",
                )
            ),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.LEGAL_ENTITY_IDENTITY,
            status=OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN,
            reason_codes=(
                "OFFICIAL_ISSUER_IDENTITY_UNVERIFIED",
                "OFFICIAL_REGISTRY_EVIDENCE_MISSING",
            ),
        ),
        OfficialCanonicalTargetPlanV1(
            object_type=OfficialCanonicalObjectTypeV1.BUYER_SIGNAL_OBSERVATION,
            status=OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN,
            reason_codes=(
                "ACTIVE_BUYER_SIGNAL_EVIDENCE_MISSING",
                "LEGAL_ENTITY_UNRESOLVED",
            ),
        ),
    )


def prepare_official_canonical_evidence_sink_v1(
    request: OfficialCanonicalEvidenceSinkRequestV1,
) -> OfficialCanonicalEvidenceSinkReceiptV1:
    """Prepare a zero-write receipt from one exact official batch settlement."""

    request = OfficialCanonicalEvidenceSinkRequestV1.model_validate_json(request.model_dump_json())
    request_hash = canonical_payload_hash(request)
    batch = request.batch_receipt
    result = batch.batch_result
    reasons: list[str] = [
        "OFFICIAL_RECEIPT_PROVENANCE_ONLY",
        "SOURCE_VERIFIER_PROPOSAL_NOT_FACT",
        "OFFICIAL_ISSUER_IDENTITY_UNVERIFIED",
        "OFFICIAL_ISSUER_REGION_UNKNOWN",
        "OFFICIAL_REGISTRY_EVIDENCE_MISSING",
        "ACTIVE_BUYER_SIGNAL_EVIDENCE_MISSING",
    ]
    settlement_valid = True
    try:
        assert_live_research_discovery_source_verifier_settlement_v2(
            batch=batch,
            claims=request.source_verifier_claims,
            terminals=request.source_verifier_terminals,
        )
    except ValueError:
        settlement_valid = False
        reasons.append("SOURCE_VERIFIER_SETTLEMENT_INVALID")

    evidence_complete_issuer_keys = tuple(
        sorted(
            item.issuer_key.issuer_key_ref
            for item in result.issuer_terminal_results
            if item.official_evidence is not None
            and {"DIRECT_ACCOUNT_ROLE", "MAKE_OR_BUY"}.issubset(
                {
                    predicate.predicate.value
                    for predicate in item.official_evidence.evidence_index.predicate_evidence
                    if any(evidence.official_excerpt is not None for evidence in predicate.evidence)
                }
            )
        )
    )
    if tuple(item.issuer_key_ref for item in batch.source_verifier_plans) != (
        evidence_complete_issuer_keys
    ):
        settlement_valid = False
        reasons.append("SOURCE_VERIFIER_PLAN_SET_INVALID")

    official_evidence = tuple(
        item.official_evidence
        for item in result.issuer_terminal_results
        if item.official_evidence is not None
    )
    if any(not item.receipt_durable for item in official_evidence):
        reasons.append("OFFICIAL_RECEIPT_KEY_NOT_DURABLE")

    graph = request.existing_canonical_graph
    graph_errors = () if graph is None else _graph_error_codes(request, graph)
    if graph is None:
        reasons.extend(
            (
                "CANONICAL_PRE_IO_GRAPH_MISSING",
                "RETROACTIVE_CANONICAL_OPERATION_MATERIALIZATION_FORBIDDEN",
            )
        )
    else:
        reasons.extend(graph_errors)

    prepared = graph is not None and settlement_valid and not graph_errors
    status = (
        OfficialCanonicalSinkStatusV1.PREPARED_FOR_DB_REVALIDATION
        if prepared
        else OfficialCanonicalSinkStatusV1.BLOCKED
    )
    gaps = _identity_signal_gaps() if prepared else _missing_graph_gaps()
    target_plans = _existing_target_plans(graph) if prepared else _blocked_target_plans()
    preparation_ref = f"official-canonical-sink:{request_hash[:32]}"
    body = {
        "schema_version": "showra.growth.official-canonical-evidence-sink-receipt.v1",
        "idempotency_key": request.idempotency_key,
        "request_hash": request_hash,
        "preparation_ref": preparation_ref,
        "status": status,
        "target_plans": target_plans,
        "contract_gaps": gaps,
        "reason_codes": _unique(reasons),
        "observed_document_count": result.raw_document_count,
        "observed_issuer_count": result.issuer_group_count,
        "official_fetch_terminal_count": len(result.issuer_terminal_results),
        "official_fetch_succeeded_count": result.successful_issuer_count,
        "source_verifier_terminal_count": len(request.source_verifier_terminals),
        "candidate_identity_status": "UNVERIFIED",
        "candidate_region_scope_status": "UNKNOWN",
        "proposal_only": True,
        "db_revalidation_required": True,
        "canonical_application_admitted": False,
        "retrospective_operation_materialization_count": 0,
        "search_run_write_count": 0,
        "search_candidate_observation_write_count": 0,
        "source_fetch_attempt_write_count": 0,
        "source_evidence_snapshot_write_count": 0,
        "legal_entity_identity_write_count": 0,
        "buyer_signal_observation_write_count": 0,
        "shadow_qualification_decision_write_count": 0,
        "journey_write_count": 0,
        "provider_call_count": 0,
        "model_request_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    return OfficialCanonicalEvidenceSinkReceiptV1(
        **body,
        receipt_hash=_hash(body),
    )


def reconcile_official_canonical_evidence_sink_v1(
    stored: OfficialCanonicalEvidenceSinkReceiptV1,
    request: OfficialCanonicalEvidenceSinkRequestV1,
) -> OfficialCanonicalEvidenceSinkReceiptV1:
    expected = prepare_official_canonical_evidence_sink_v1(request)
    if stored.idempotency_key != request.idempotency_key or stored.request_hash != (
        expected.request_hash
    ):
        raise OfficialCanonicalEvidenceSinkConflict("OFFICIAL_CANONICAL_SINK_IDEMPOTENCY_CONFLICT")
    if stored != expected:
        raise OfficialCanonicalEvidenceSinkConflict("OFFICIAL_CANONICAL_SINK_RECEIPT_DRIFT")
    return stored


__all__ = [
    "OfficialCanonicalEvidenceSinkConflict",
    "prepare_official_canonical_evidence_sink_v1",
    "reconcile_official_canonical_evidence_sink_v1",
]
