"""Fail-closed, read-only acceptance for bounded LIVE research batches.

The module deliberately accepts generic mappings and has no Django, Temporal,
provider, or persistence dependency.  It validates evidence produced elsewhere;
it never starts research, qualifies an account, creates a Journey, or sends.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

LIVE_RESEARCH_BATCH_ACCEPTANCE_SCHEMA_V1 = "showra.growth.live-research-batch-acceptance.v1"
LIVE_RESEARCH_BATCH_ACCEPTANCE_REPORT_SCHEMA_V1 = (
    "showra.growth.live-research-batch-acceptance-report.v1"
)

MAX_RESEARCH_ROUNDS = 3
MAX_DOCUMENTS_PER_ROUND = 10
MAX_ISSUER_VERIFICATIONS_PER_ROUND = 5
MAX_DOCUMENTS_PER_BATCH = MAX_RESEARCH_ROUNDS * MAX_DOCUMENTS_PER_ROUND
MAX_ISSUER_VERIFICATIONS_PER_BATCH = MAX_RESEARCH_ROUNDS * MAX_ISSUER_VERIFICATIONS_PER_ROUND

_REFERENCE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$"
_ISSUER_KEY_PATTERN = r"^[a-z0-9][a-z0-9._:-]{0,255}$"

Reference = str
StrictZero = int


class _ClosedDTO(BaseModel):
    """Common immutable, closed input/output DTO configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class _ZeroDownstreamCountsV1(_ClosedDTO):
    """Negative evidence required at every batch aggregation boundary."""

    qualification_grant_count: StrictZero = Field(strict=True, ge=0, le=0)
    journey_write_count: StrictZero = Field(strict=True, ge=0, le=0)
    page_write_count: StrictZero = Field(strict=True, ge=0, le=0)
    channel_write_count: StrictZero = Field(strict=True, ge=0, le=0)
    provider_send_count: StrictZero = Field(strict=True, ge=0, le=0)
    customer_side_effect_count: StrictZero = Field(strict=True, ge=0, le=0)
    external_side_effect_count: StrictZero = Field(strict=True, ge=0, le=0)


class IssuerVerificationClosureV1(_ZeroDownstreamCountsV1):
    """One independently verified issuer and its exact terminal evidence closure."""

    schema_version: Literal["showra.growth.live-research-issuer-verification-closure.v1"]
    candidate_ref: Reference = Field(pattern=_REFERENCE_PATTERN)
    issuer_key: str = Field(pattern=_ISSUER_KEY_PATTERN)
    document_ref: Reference = Field(pattern=_REFERENCE_PATTERN)
    receipt_ref: Reference = Field(pattern=_REFERENCE_PATTERN)
    evidence_ref: Reference = Field(pattern=_REFERENCE_PATTERN)
    source_verifier_terminal_ref: Reference = Field(pattern=_REFERENCE_PATTERN)
    source_verifier_terminal_status: Literal["COMPLETED"]
    identity_status: Literal["UNVERIFIED"]
    region_status: Literal["UNKNOWN"]
    result_refs: tuple[Reference, ...] = Field(max_length=3)

    @field_validator("issuer_key")
    @classmethod
    def require_canonical_issuer_key(cls, value: str) -> str:
        """Prevent case variants from bypassing deterministic issuer de-duplication."""

        if value != value.casefold():
            raise ValueError("issuer_key must be canonical lowercase")
        return value

    def expected_result_refs(self) -> tuple[Reference, Reference, Reference]:
        return (
            self.receipt_ref,
            self.evidence_ref,
            self.source_verifier_terminal_ref,
        )


class LiveResearchRoundEvidenceV1(_ZeroDownstreamCountsV1):
    """Closed evidence for one bounded discovery/verification round."""

    schema_version: Literal["showra.growth.live-research-round-evidence.v1"]
    round_ref: Reference = Field(pattern=_REFERENCE_PATTERN)
    round_number: int = Field(strict=True, ge=1, le=MAX_RESEARCH_ROUNDS)
    document_count: int = Field(strict=True, ge=0, le=MAX_DOCUMENTS_PER_ROUND)
    issuer_verification_count: int = Field(
        strict=True,
        ge=0,
        le=MAX_ISSUER_VERIFICATIONS_PER_ROUND,
    )
    document_refs: tuple[Reference, ...] = Field(max_length=MAX_DOCUMENTS_PER_ROUND)
    issuer_verifications: tuple[IssuerVerificationClosureV1, ...] = Field(
        max_length=MAX_ISSUER_VERIFICATIONS_PER_ROUND
    )
    result_refs: tuple[Reference, ...] = Field(max_length=MAX_ISSUER_VERIFICATIONS_PER_ROUND * 3)

    def expected_result_refs(self) -> tuple[Reference, ...]:
        return tuple(
            reference
            for verification in self.issuer_verifications
            for reference in verification.expected_result_refs()
        )


class LiveResearchBatchEvidenceV1(_ZeroDownstreamCountsV1):
    """Closed evidence envelope for at most three bounded research rounds."""

    schema_version: Literal["showra.growth.live-research-batch-acceptance.v1"]
    batch_ref: Reference = Field(pattern=_REFERENCE_PATTERN)
    round_count: int = Field(strict=True, ge=1, le=MAX_RESEARCH_ROUNDS)
    document_count: int = Field(strict=True, ge=0, le=MAX_DOCUMENTS_PER_BATCH)
    issuer_verification_count: int = Field(
        strict=True,
        ge=0,
        le=MAX_ISSUER_VERIFICATIONS_PER_BATCH,
    )
    rounds: tuple[LiveResearchRoundEvidenceV1, ...] = Field(
        min_length=1,
        max_length=MAX_RESEARCH_ROUNDS,
    )
    result_refs: tuple[Reference, ...] = Field(max_length=MAX_ISSUER_VERIFICATIONS_PER_BATCH * 3)

    def expected_result_refs(self) -> tuple[Reference, ...]:
        return tuple(
            reference
            for round_evidence in self.rounds
            for reference in round_evidence.expected_result_refs()
        )


class LiveResearchBatchAcceptanceChecksV1(_ClosedDTO):
    schema_valid: bool
    round_limits_valid: bool
    round_order_valid: bool
    declared_counts_valid: bool
    document_refs_unique: bool
    issuer_keys_unique: bool
    candidate_refs_unique: bool
    candidate_documents_in_round: bool
    candidate_terminal_closures_exact: bool
    round_terminal_closures_exact: bool
    batch_terminal_closure_exact: bool
    terminal_refs_unique: bool
    identity_and_region_unpromoted: bool
    downstream_effects_zero: bool
    cumulative_limits_valid: bool


class LiveResearchBatchAcceptanceReportV1(_ClosedDTO):
    """Deterministic reducer output; it contains no executable authorization."""

    schema_version: Literal["showra.growth.live-research-batch-acceptance-report.v1"] = (
        LIVE_RESEARCH_BATCH_ACCEPTANCE_REPORT_SCHEMA_V1
    )
    decision: Literal["ACCEPT", "REJECT"]
    accepted: bool
    audit_mode: Literal["READ_ONLY"] = "READ_ONLY"
    failure_codes: tuple[str, ...]
    validation_error_count: int = Field(strict=True, ge=0)
    observed_round_count: int = Field(strict=True, ge=0)
    observed_document_count: int = Field(strict=True, ge=0)
    observed_issuer_verification_count: int = Field(strict=True, ge=0)
    checks: LiveResearchBatchAcceptanceChecksV1


_ZERO_COUNT_FIELDS = (
    "qualification_grant_count",
    "journey_write_count",
    "page_write_count",
    "channel_write_count",
    "provider_send_count",
    "customer_side_effect_count",
    "external_side_effect_count",
)


def _all_unique(values: Sequence[str]) -> bool:
    return len(values) == len(set(values))


def _zero_downstream_counts(value: _ZeroDownstreamCountsV1) -> bool:
    return all(getattr(value, field_name) == 0 for field_name in _ZERO_COUNT_FIELDS)


def _invalid_schema_report(error_count: int) -> LiveResearchBatchAcceptanceReportV1:
    failed_checks = LiveResearchBatchAcceptanceChecksV1(
        schema_valid=False,
        round_limits_valid=False,
        round_order_valid=False,
        declared_counts_valid=False,
        document_refs_unique=False,
        issuer_keys_unique=False,
        candidate_refs_unique=False,
        candidate_documents_in_round=False,
        candidate_terminal_closures_exact=False,
        round_terminal_closures_exact=False,
        batch_terminal_closure_exact=False,
        terminal_refs_unique=False,
        identity_and_region_unpromoted=False,
        downstream_effects_zero=False,
        cumulative_limits_valid=False,
    )
    return LiveResearchBatchAcceptanceReportV1(
        decision="REJECT",
        accepted=False,
        failure_codes=("BATCH_SCHEMA_INVALID",),
        validation_error_count=error_count,
        observed_round_count=0,
        observed_document_count=0,
        observed_issuer_verification_count=0,
        checks=failed_checks,
    )


def reduce_live_research_batch_acceptance_v1(
    raw_batch: Mapping[str, Any],
) -> LiveResearchBatchAcceptanceReportV1:
    """Validate and reduce a generic mapping without causing external side effects.

    Validation is intentionally fail closed.  Closed DTO parsing rejects missing
    and extra fields.  The reducer then requires exact ordering and membership at
    candidate, round, and batch levels, and rejects duplicate issuer identities or
    evidence references across the whole batch.
    """

    if not isinstance(raw_batch, Mapping):
        return _invalid_schema_report(error_count=1)

    try:
        batch = LiveResearchBatchEvidenceV1.model_validate(raw_batch)
    except ValidationError as exc:
        return _invalid_schema_report(error_count=exc.error_count())

    rounds = batch.rounds
    verifications = tuple(
        verification
        for round_evidence in rounds
        for verification in round_evidence.issuer_verifications
    )
    document_refs = tuple(
        document_ref for round_evidence in rounds for document_ref in round_evidence.document_refs
    )

    round_limits_valid = all(
        len(round_evidence.document_refs) <= MAX_DOCUMENTS_PER_ROUND
        and len(round_evidence.issuer_verifications) <= MAX_ISSUER_VERIFICATIONS_PER_ROUND
        for round_evidence in rounds
    )
    round_order_valid = tuple(item.round_number for item in rounds) == tuple(
        range(1, len(rounds) + 1)
    )

    observed_document_count = len(document_refs)
    observed_verification_count = len(verifications)
    declared_counts_valid = (
        batch.round_count == len(rounds)
        and batch.document_count == observed_document_count
        and batch.issuer_verification_count == observed_verification_count
        and all(
            round_evidence.document_count == len(round_evidence.document_refs)
            and round_evidence.issuer_verification_count == len(round_evidence.issuer_verifications)
            for round_evidence in rounds
        )
    )

    documents_unique_within_round = all(
        _all_unique(round_evidence.document_refs) for round_evidence in rounds
    )
    document_refs_unique = documents_unique_within_round and _all_unique(document_refs)

    issuer_keys_unique_within_round = all(
        _all_unique(tuple(item.issuer_key for item in round_evidence.issuer_verifications))
        for round_evidence in rounds
    )
    issuer_keys = tuple(item.issuer_key for item in verifications)
    issuer_keys_unique = issuer_keys_unique_within_round and _all_unique(issuer_keys)

    candidate_refs = tuple(item.candidate_ref for item in verifications)
    candidate_refs_unique = _all_unique(candidate_refs)
    candidate_documents_in_round = all(
        verification.document_ref in round_evidence.document_refs
        for round_evidence in rounds
        for verification in round_evidence.issuer_verifications
    )

    candidate_terminal_closures_exact = all(
        verification.result_refs == verification.expected_result_refs()
        and _all_unique(verification.result_refs)
        for verification in verifications
    )
    round_terminal_closures_exact = all(
        round_evidence.result_refs == round_evidence.expected_result_refs()
        for round_evidence in rounds
    )
    batch_terminal_closure_exact = batch.result_refs == batch.expected_result_refs()

    leaf_terminal_refs = tuple(
        reference
        for verification in verifications
        for reference in verification.expected_result_refs()
    )
    terminal_refs_unique = _all_unique(leaf_terminal_refs)

    identity_and_region_unpromoted = all(
        item.identity_status == "UNVERIFIED" and item.region_status == "UNKNOWN"
        for item in verifications
    )
    downstream_effects_zero = (
        _zero_downstream_counts(batch)
        and all(_zero_downstream_counts(round_evidence) for round_evidence in rounds)
        and all(_zero_downstream_counts(item) for item in verifications)
    )
    cumulative_limits_valid = (
        len(rounds) <= MAX_RESEARCH_ROUNDS
        and observed_document_count <= MAX_DOCUMENTS_PER_BATCH
        and observed_verification_count <= MAX_ISSUER_VERIFICATIONS_PER_BATCH
    )

    checks = LiveResearchBatchAcceptanceChecksV1(
        schema_valid=True,
        round_limits_valid=round_limits_valid,
        round_order_valid=round_order_valid,
        declared_counts_valid=declared_counts_valid,
        document_refs_unique=document_refs_unique,
        issuer_keys_unique=issuer_keys_unique,
        candidate_refs_unique=candidate_refs_unique,
        candidate_documents_in_round=candidate_documents_in_round,
        candidate_terminal_closures_exact=candidate_terminal_closures_exact,
        round_terminal_closures_exact=round_terminal_closures_exact,
        batch_terminal_closure_exact=batch_terminal_closure_exact,
        terminal_refs_unique=terminal_refs_unique,
        identity_and_region_unpromoted=identity_and_region_unpromoted,
        downstream_effects_zero=downstream_effects_zero,
        cumulative_limits_valid=cumulative_limits_valid,
    )

    failures: list[str] = []
    failure_checks = (
        ("ROUND_LIMIT_EXCEEDED", round_limits_valid),
        ("ROUND_ORDER_INVALID", round_order_valid),
        ("DECLARED_COUNTS_MISMATCH", declared_counts_valid),
        ("DOCUMENT_REF_DUPLICATE", document_refs_unique),
        ("ISSUER_KEY_DUPLICATE", issuer_keys_unique),
        ("CANDIDATE_REF_DUPLICATE", candidate_refs_unique),
        ("CANDIDATE_DOCUMENT_NOT_IN_ROUND", candidate_documents_in_round),
        ("CANDIDATE_TERMINAL_CLOSURE_INVALID", candidate_terminal_closures_exact),
        ("ROUND_TERMINAL_CLOSURE_INVALID", round_terminal_closures_exact),
        ("BATCH_TERMINAL_CLOSURE_INVALID", batch_terminal_closure_exact),
        ("TERMINAL_REF_DUPLICATE", terminal_refs_unique),
        ("IDENTITY_OR_REGION_PROMOTED", identity_and_region_unpromoted),
        ("DOWNSTREAM_EFFECT_DETECTED", downstream_effects_zero),
        ("CUMULATIVE_LIMIT_EXCEEDED", cumulative_limits_valid),
    )
    for failure_code, passed in failure_checks:
        if not passed:
            failures.append(failure_code)

    accepted = not failures
    return LiveResearchBatchAcceptanceReportV1(
        decision="ACCEPT" if accepted else "REJECT",
        accepted=accepted,
        failure_codes=tuple(failures),
        validation_error_count=0,
        observed_round_count=len(rounds),
        observed_document_count=observed_document_count,
        observed_issuer_verification_count=observed_verification_count,
        checks=checks,
    )


__all__ = [
    "IssuerVerificationClosureV1",
    "LIVE_RESEARCH_BATCH_ACCEPTANCE_REPORT_SCHEMA_V1",
    "LIVE_RESEARCH_BATCH_ACCEPTANCE_SCHEMA_V1",
    "LiveResearchBatchAcceptanceChecksV1",
    "LiveResearchBatchAcceptanceReportV1",
    "LiveResearchBatchEvidenceV1",
    "LiveResearchRoundEvidenceV1",
    "MAX_DOCUMENTS_PER_BATCH",
    "MAX_DOCUMENTS_PER_ROUND",
    "MAX_ISSUER_VERIFICATIONS_PER_BATCH",
    "MAX_ISSUER_VERIFICATIONS_PER_ROUND",
    "MAX_RESEARCH_ROUNDS",
    "reduce_live_research_batch_acceptance_v1",
]
