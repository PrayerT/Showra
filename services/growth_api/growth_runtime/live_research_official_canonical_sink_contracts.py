"""Typed, fail-closed plan for the official bridge -> canonical ledger cutover.

The official TeamRun bridge has a real pre-I/O claim and signed Provider
receipts, but those claims are not the canonical ``market_research`` exact
operation ledger.  These contracts make that distinction explicit.  A
receipt can only become ready for a read-only database revalidation when the
canonical Search/SearchPage/SourceFetch graph already existed before the
external calls.  The plan never authorizes retroactive ledger creation.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, model_validator

from .journey_contracts import (
    ContentHash,
    ReasonCode,
    Reference,
    StrictJourneyRuntimeDTO,
    canonical_payload_hash,
)
from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
)
from .live_research_round_planning import LiveResearchSourceVerifierTerminalV2


class OfficialCanonicalSinkStatusV1(StrEnum):
    BLOCKED = "BLOCKED"
    PREPARED_FOR_DB_REVALIDATION = "PREPARED_FOR_DB_REVALIDATION"


class OfficialCanonicalTargetStatusV1(StrEnum):
    BLOCKED = "BLOCKED"
    EXISTING_DB_REVALIDATION_REQUIRED = "EXISTING_DB_REVALIDATION_REQUIRED"
    SKIPPED_UNKNOWN = "SKIPPED_UNKNOWN"


class OfficialCanonicalObjectTypeV1(StrEnum):
    SEARCH_RUN = "SearchRun"
    SEARCH_CANDIDATE_OBSERVATION = "SearchCandidateObservation"
    SOURCE_FETCH_ATTEMPT = "SourceFetchAttempt"
    SOURCE_EVIDENCE_SNAPSHOT = "SourceEvidenceSnapshot"
    LEGAL_ENTITY_IDENTITY = "LegalEntityIdentity"
    BUYER_SIGNAL_OBSERVATION = "BuyerSignalObservation"


class OfficialCanonicalCandidateGraphV1(StrictJourneyRuntimeDTO):
    """Server-projected refs for an already existing canonical candidate graph.

    This DTO is not proof by itself.  A production caller must derive it from
    the Growth PostgreSQL ledger and re-read every row under the normal tenant
    and runtime fences before using the preparation receipt.
    """

    schema_version: Literal["showra.growth.official-canonical-candidate-graph.v1"] = (
        "showra.growth.official-canonical-candidate-graph.v1"
    )
    issuer_key_ref: Reference
    search_candidate_observation_ref: Reference
    official_fetch_operation_ref: Reference | None = None
    source_fetch_attempt_ref: Reference | None = None
    source_evidence_snapshot_ref: Reference | None = None
    source_content_hash: ContentHash | None = None
    fetch_state: Literal["NOT_SELECTED", "SUCCEEDED", "FAILED", "UNKNOWN"]
    fetch_receipt_verified: bool = False
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"

    @model_validator(mode="after")
    def graph_shape_matches_fetch_state(self) -> Self:
        attempt_values = (
            self.official_fetch_operation_ref,
            self.source_fetch_attempt_ref,
        )
        evidence_values = (
            self.source_evidence_snapshot_ref,
            self.source_content_hash,
        )
        if self.fetch_state == "NOT_SELECTED":
            if any(value is not None for value in (*attempt_values, *evidence_values)):
                raise ValueError("an unselected issuer cannot carry fetch ledger refs")
            if self.fetch_receipt_verified:
                raise ValueError("an unselected issuer cannot have a verified fetch receipt")
        elif any(value is None for value in attempt_values):
            raise ValueError("a selected issuer requires both official and canonical attempt refs")
        elif self.fetch_state == "SUCCEEDED":
            if any(value is None for value in evidence_values) or not self.fetch_receipt_verified:
                raise ValueError("a successful fetch requires canonical verified evidence")
        elif any(value is not None for value in evidence_values) or self.fetch_receipt_verified:
            raise ValueError("failed or unknown fetches cannot carry canonical evidence")
        return self


class OfficialCanonicalPreIoGraphV1(StrictJourneyRuntimeDTO):
    """Read-only projection of canonical rows that predated Provider I/O."""

    schema_version: Literal["showra.growth.official-canonical-pre-io-graph.v1"] = (
        "showra.growth.official-canonical-pre-io-graph.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    projection_source: Literal["GROWTH_POSTGRESQL_CANONICAL_LEDGER"] = (
        "GROWTH_POSTGRESQL_CANONICAL_LEDGER"
    )
    operations_claimed_before_io: Literal[True] = True
    live_shadow_study_ref: Reference
    search_run_ref: Reference
    search_attempt_ref: Reference
    search_page_receipt_ref: Reference
    candidates: tuple[OfficialCanonicalCandidateGraphV1, ...] = Field(
        min_length=1,
        max_length=10,
    )
    graph_ref: Reference
    graph_hash: ContentHash

    @model_validator(mode="after")
    def graph_is_unique_and_hash_bound(self) -> Self:
        issuer_keys = tuple(item.issuer_key_ref for item in self.candidates)
        if len(issuer_keys) != len(set(issuer_keys)):
            raise ValueError("canonical candidate graph issuer keys must be unique")
        expected = canonical_payload_hash(
            self.model_dump(mode="json", exclude={"graph_ref", "graph_hash"})
        )
        if self.graph_hash != expected or self.graph_ref != (
            f"official-canonical-pre-io-graph:{expected[:32]}"
        ):
            raise ValueError("canonical pre-I/O graph hash drifted")
        return self


class OfficialCanonicalEvidenceSinkRequestV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.official-canonical-evidence-sink-request.v1"] = (
        "showra.growth.official-canonical-evidence-sink-request.v1"
    )
    idempotency_key: Reference
    batch_receipt: LiveResearchDiscoveryRoundBatchReceiptV2
    source_verifier_claims: tuple[LiveResearchDiscoveryRoundSourceVerifierClaimV2, ...] = Field(
        default=(), max_length=5
    )
    source_verifier_terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...] = Field(
        default=(),
        max_length=5,
    )
    existing_canonical_graph: OfficialCanonicalPreIoGraphV1 | None = None
    retrospective_operation_materialization_allowed: Literal[False] = False
    qualification_requested: Literal[False] = False
    journey_requested: Literal[False] = False
    customer_side_effects_requested: Literal[False] = False


class OfficialCanonicalContractGapV1(StrictJourneyRuntimeDTO):
    target_contract: OfficialCanonicalObjectTypeV1
    reason_code: ReasonCode
    required_fields: tuple[str, ...] = Field(min_length=1, max_length=12)


class OfficialCanonicalTargetPlanV1(StrictJourneyRuntimeDTO):
    object_type: OfficialCanonicalObjectTypeV1
    status: OfficialCanonicalTargetStatusV1
    existing_refs: tuple[Reference, ...] = Field(default=(), max_length=16)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def refs_exist_only_for_existing_graph(self) -> Self:
        has_refs = bool(self.existing_refs)
        if (
            self.status is OfficialCanonicalTargetStatusV1.EXISTING_DB_REVALIDATION_REQUIRED
        ) != has_refs:
            raise ValueError("only existing canonical targets may carry ledger refs")
        return self


class OfficialCanonicalEvidenceSinkReceiptV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.official-canonical-evidence-sink-receipt.v1"] = (
        "showra.growth.official-canonical-evidence-sink-receipt.v1"
    )
    idempotency_key: Reference
    request_hash: ContentHash
    preparation_ref: Reference
    status: OfficialCanonicalSinkStatusV1
    target_plans: tuple[OfficialCanonicalTargetPlanV1, ...] = Field(
        min_length=6,
        max_length=6,
    )
    contract_gaps: tuple[OfficialCanonicalContractGapV1, ...] = Field(
        default=(),
        max_length=12,
    )
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=16)
    observed_document_count: int = Field(ge=0, le=10)
    observed_issuer_count: int = Field(ge=0, le=10)
    official_fetch_terminal_count: int = Field(ge=0, le=5)
    official_fetch_succeeded_count: int = Field(ge=0, le=5)
    source_verifier_terminal_count: int = Field(ge=0, le=5)
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    candidate_region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    proposal_only: Literal[True] = True
    db_revalidation_required: Literal[True] = True
    canonical_application_admitted: Literal[False] = False
    retrospective_operation_materialization_count: Literal[0] = 0
    search_run_write_count: Literal[0] = 0
    search_candidate_observation_write_count: Literal[0] = 0
    source_fetch_attempt_write_count: Literal[0] = 0
    source_evidence_snapshot_write_count: Literal[0] = 0
    legal_entity_identity_write_count: Literal[0] = 0
    buyer_signal_observation_write_count: Literal[0] = 0
    shadow_qualification_decision_write_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    model_request_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0
    receipt_hash: ContentHash

    @model_validator(mode="after")
    def receipt_is_complete_zero_write_and_hash_bound(self) -> Self:
        expected_objects = tuple(OfficialCanonicalObjectTypeV1)
        actual_objects = tuple(item.object_type for item in self.target_plans)
        if actual_objects != expected_objects:
            raise ValueError("canonical target plans must contain the ordered complete set")
        if self.status is OfficialCanonicalSinkStatusV1.BLOCKED:
            if not self.contract_gaps or any(
                item.status is OfficialCanonicalTargetStatusV1.EXISTING_DB_REVALIDATION_REQUIRED
                for item in self.target_plans
            ):
                raise ValueError("a blocked sink cannot expose existing canonical targets")
        elif any(
            item.status is OfficialCanonicalTargetStatusV1.BLOCKED for item in self.target_plans
        ):
            raise ValueError("a prepared sink cannot retain blocked target plans")
        expected = canonical_payload_hash(self.model_dump(mode="json", exclude={"receipt_hash"}))
        if self.receipt_hash != expected:
            raise ValueError("official canonical sink receipt hash drifted")
        return self


class OfficialCanonicalEvidenceSinkLedgerEntryV1(StrictJourneyRuntimeDTO):
    """Idempotent TeamRun usage entry for one zero-write readiness receipt."""

    schema_version: Literal["showra.growth.official-canonical-evidence-sink-ledger.v1"] = (
        "showra.growth.official-canonical-evidence-sink-ledger.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    idempotency_key: Reference
    request_hash: ContentHash
    preparation_ref: Reference
    preparation_receipt_hash: ContentHash
    preparation_receipt: OfficialCanonicalEvidenceSinkReceiptV1
    durable_preparation_recorded: Literal[True] = True
    canonical_application_admitted: Literal[False] = False
    retrospective_operation_materialization_count: Literal[0] = 0
    canonical_write_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    model_request_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0

    @model_validator(mode="after")
    def ledger_identity_matches_receipt(self) -> Self:
        receipt = self.preparation_receipt
        if (
            self.idempotency_key != receipt.idempotency_key
            or self.request_hash != receipt.request_hash
            or self.preparation_ref != receipt.preparation_ref
            or self.preparation_receipt_hash != receipt.receipt_hash
        ):
            raise ValueError("canonical sink ledger identity drifted")
        return self


__all__ = [
    "OfficialCanonicalCandidateGraphV1",
    "OfficialCanonicalContractGapV1",
    "OfficialCanonicalEvidenceSinkLedgerEntryV1",
    "OfficialCanonicalEvidenceSinkReceiptV1",
    "OfficialCanonicalEvidenceSinkRequestV1",
    "OfficialCanonicalObjectTypeV1",
    "OfficialCanonicalPreIoGraphV1",
    "OfficialCanonicalSinkStatusV1",
    "OfficialCanonicalTargetPlanV1",
    "OfficialCanonicalTargetStatusV1",
]
