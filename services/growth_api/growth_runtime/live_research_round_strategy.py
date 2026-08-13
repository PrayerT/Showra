"""Pure, additive strategy contract for bounded Agent-led LIVE research rounds.

The existing TeamRun and Supervisor contracts intentionally remain unchanged.
This module only validates an already-persisted sequence of immutable round
snapshots and deterministically decides whether a caller may materialize one
more round.  It performs no database, Temporal, Provider, model, Journey, or
delivery operation.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1 = 3
LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1 = 3
LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1 = 15
LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1 = 15
LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1 = 10
LIVE_RESEARCH_ROUND_MAX_PDF_FETCHES_PER_ROUND_V1 = 5
LIVE_RESEARCH_ROUND_MAX_VERIFICATION_TERMINALS_PER_ROUND_V1 = 5

Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ContentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
IssuerKey = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ReasonCode = Annotated[
    str,
    Field(min_length=1, max_length=120, pattern=r"^[A-Z][A-Z0-9_]*$"),
]


class _StrictRoundStrategyDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def canonical_live_research_round_strategy_hash_v1(
    value: BaseModel | dict[str, object],
) -> str:
    """Return the replay-stable hash used by the pure decision contract."""

    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _assert_canonical_unique(values: tuple[str, ...], *, field_name: str) -> None:
    if values != tuple(sorted(set(values))):
        raise ValueError(f"{field_name} must be sorted and unique")


class LiveResearchRoundActionV1(StrEnum):
    ITERATE = "ITERATE"
    STOP = "STOP"
    INCONCLUSIVE = "INCONCLUSIVE"


class LiveResearchRoundSnapshotV1(_StrictRoundStrategyDTO):
    """Immutable facts and counters for one completed official research round.

    Issuer keys are explicitly unverified deduplication identities.  They do
    not grant company identity, account qualification, channel eligibility, or
    permission to contact anyone.
    """

    schema_version: Literal["showra.growth.live-research-round-snapshot.v1"] = (
        "showra.growth.live-research-round-snapshot.v1"
    )
    round_number: int = Field(ge=1, le=LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1)
    team_run_ref: Reference
    query_ref: Reference
    query_hash: ContentHash
    provider_ref: Reference
    provider_hash: ContentHash
    cursor_ref: Reference | None = None
    cursor_hash: ContentHash | None = None
    result_ref: Reference
    result_hash: ContentHash
    raw_document_count: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1,
    )
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    unverified_issuer_keys: tuple[IssuerKey, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1,
    )
    new_issuer_keys: tuple[IssuerKey, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1,
    )
    duplicate_issuer_keys: tuple[IssuerKey, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1,
    )
    verification_subject_issuer_keys: tuple[IssuerKey, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_ROUND_MAX_VERIFICATION_TERMINALS_PER_ROUND_V1,
    )
    verification_terminal_refs: tuple[Reference, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_ROUND_MAX_VERIFICATION_TERMINALS_PER_ROUND_V1,
    )
    cninfo_search_call_count: Literal[1] = 1
    pdf_fetch_call_count: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_PDF_FETCHES_PER_ROUND_V1,
    )
    model_request_count: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1,
    )
    provider_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_round_facts_reconcile(self) -> Self:
        if (self.cursor_ref is None) != (self.cursor_hash is None):
            raise ValueError("cursor ref and hash must appear together")
        for field_name, values in (
            ("unverified_issuer_keys", self.unverified_issuer_keys),
            ("new_issuer_keys", self.new_issuer_keys),
            ("duplicate_issuer_keys", self.duplicate_issuer_keys),
            ("verification_subject_issuer_keys", self.verification_subject_issuer_keys),
            ("verification_terminal_refs", self.verification_terminal_refs),
        ):
            _assert_canonical_unique(values, field_name=field_name)

        observed = set(self.unverified_issuer_keys)
        new = set(self.new_issuer_keys)
        duplicate = set(self.duplicate_issuer_keys)
        if new & duplicate or new | duplicate != observed:
            raise ValueError("new and duplicate issuer keys must partition observed issuer keys")
        if len(observed) > self.raw_document_count:
            raise ValueError("issuer-key count cannot exceed raw document count")

        verification_subjects = set(self.verification_subject_issuer_keys)
        expected_subject_count = min(
            len(new),
            LIVE_RESEARCH_ROUND_MAX_VERIFICATION_TERMINALS_PER_ROUND_V1,
        )
        if not verification_subjects.issubset(new):
            raise ValueError("verification subjects must be net-new unverified issuer keys")
        if len(verification_subjects) != expected_subject_count:
            raise ValueError(
                "each round must select up to five net-new issuer keys for verification"
            )
        if len(self.verification_terminal_refs) > len(verification_subjects):
            raise ValueError("verification terminal count exceeds selected verification subjects")
        if len(self.verification_terminal_refs) > self.pdf_fetch_call_count:
            raise ValueError("verification terminal count exceeds bounded PDF fetch attempts")
        if self.model_request_count > len(self.verification_terminal_refs):
            raise ValueError("model request count exceeds terminal verification subjects")
        if self.pdf_fetch_call_count > self.raw_document_count:
            raise ValueError("PDF fetch attempts cannot exceed raw documents")
        return self

    @property
    def verification_is_terminal(self) -> bool:
        return len(self.verification_terminal_refs) == len(self.verification_subject_issuer_keys)


class LiveResearchNextRoundPlanV1(_StrictRoundStrategyDTO):
    """A frozen, side-effect-free plan that may become a later TeamRun."""

    schema_version: Literal["showra.growth.live-research-next-round-plan.v1"] = (
        "showra.growth.live-research-next-round-plan.v1"
    )
    round_number: int = Field(ge=2, le=LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1)
    query_ref: Reference
    query_hash: ContentHash
    provider_ref: Reference
    provider_hash: ContentHash
    cursor_ref: Reference | None = None
    cursor_hash: ContentHash | None = None
    provider_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def cursor_is_one_frozen_pair(self) -> Self:
        if (self.cursor_ref is None) != (self.cursor_hash is None):
            raise ValueError("cursor ref and hash must appear together")
        return self


def _operation_key(
    value: LiveResearchRoundSnapshotV1 | LiveResearchNextRoundPlanV1,
) -> tuple[str, str, str | None]:
    return value.query_hash, value.provider_hash, value.cursor_hash


class LiveResearchRoundStrategyInputV1(_StrictRoundStrategyDTO):
    """One binding- and Mandate-rooted research cycle projected for reduction."""

    schema_version: Literal["showra.growth.live-research-round-strategy-input.v1"] = (
        "showra.growth.live-research-round-strategy-input.v1"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    runtime_binding_ref: Reference
    runtime_binding_hash: ContentHash
    mandate_ref: Reference
    mandate_hash: ContentHash
    execution_mode: Literal["LIVE"] = "LIVE"
    simulation: Literal[False] = False
    provider_lane: Literal["CNINFO_OFFICIAL_ZERO_COST_V1"] = "CNINFO_OFFICIAL_ZERO_COST_V1"
    rounds: tuple[LiveResearchRoundSnapshotV1, ...] = Field(
        min_length=1,
        max_length=LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1,
    )
    next_round_plan: LiveResearchNextRoundPlanV1 | None = None

    @model_validator(mode="after")
    def cycle_is_contiguous_deduplicated_and_bounded(self) -> Self:
        if tuple(round_.round_number for round_ in self.rounds) != tuple(
            range(1, len(self.rounds) + 1)
        ):
            raise ValueError("research rounds must be contiguous and start at round one")

        team_run_refs = tuple(round_.team_run_ref for round_ in self.rounds)
        result_refs = tuple(round_.result_ref for round_ in self.rounds)
        result_hashes = tuple(round_.result_hash for round_ in self.rounds)
        operations = tuple(_operation_key(round_) for round_ in self.rounds)
        if self.next_round_plan is not None:
            operations = (*operations, _operation_key(self.next_round_plan))
        if len(set(team_run_refs)) != len(team_run_refs):
            raise ValueError("each research round requires a distinct TeamRun")
        if len(set(result_refs)) != len(result_refs) or len(set(result_hashes)) != len(
            result_hashes
        ):
            raise ValueError("each research round requires a distinct immutable result")
        if len(set(operations)) != len(operations):
            raise ValueError(
                "a Provider query/cursor operation cannot repeat across rounds or its next plan"
            )

        provider_pairs = {(round_.provider_ref, round_.provider_hash) for round_ in self.rounds}
        if len(provider_pairs) != 1:
            raise ValueError("one research cycle must stay on its frozen official Provider")

        seen: set[str] = set()
        for index, round_ in enumerate(self.rounds):
            observed = set(round_.unverified_issuer_keys)
            expected_new = observed - seen
            expected_duplicate = observed & seen
            if tuple(sorted(expected_new)) != round_.new_issuer_keys:
                raise ValueError("new issuer keys do not reconcile across research rounds")
            if tuple(sorted(expected_duplicate)) != round_.duplicate_issuer_keys:
                raise ValueError("duplicate issuer keys do not reconcile across research rounds")
            if index < len(self.rounds) - 1 and not round_.verification_is_terminal:
                raise ValueError("an inconclusive verification cannot have a later round")
            if index < len(self.rounds) - 1 and not round_.new_issuer_keys:
                raise ValueError("a no-net-new STOP decision cannot have a later round")
            seen.update(observed)

        if sum(round_.cninfo_search_call_count for round_ in self.rounds) > (
            LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1
        ):
            raise ValueError("research cycle exceeds the CNInfo call ceiling")
        if sum(round_.pdf_fetch_call_count for round_ in self.rounds) > (
            LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1
        ):
            raise ValueError("research cycle exceeds the PDF-fetch ceiling")
        if sum(round_.model_request_count for round_ in self.rounds) > (
            LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1
        ):
            raise ValueError("research cycle exceeds the model-request ceiling")

        latest = self.rounds[-1]
        iteration_eligible = (
            latest.verification_is_terminal
            and bool(latest.new_issuer_keys)
            and latest.round_number < LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1
        )
        if iteration_eligible != (self.next_round_plan is not None):
            raise ValueError("only an iteration-eligible round requires one next-round plan")
        if self.next_round_plan is not None:
            plan = self.next_round_plan
            if plan.round_number != latest.round_number + 1:
                raise ValueError("next-round plan number must follow the completed round")
            if (plan.provider_ref, plan.provider_hash) != (
                latest.provider_ref,
                latest.provider_hash,
            ):
                raise ValueError("next-round plan crossed the frozen official Provider")
        return self


class LiveResearchNextRoundDirectiveV1(_StrictRoundStrategyDTO):
    """Pure instruction for a later materializer; this creates no durable row."""

    schema_version: Literal["showra.growth.live-research-next-round-directive.v1"] = (
        "showra.growth.live-research-next-round-directive.v1"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    runtime_binding_ref: Reference
    runtime_binding_hash: ContentHash
    mandate_ref: Reference
    mandate_hash: ContentHash
    previous_team_run_ref: Reference
    previous_result_ref: Reference
    previous_result_hash: ContentHash
    next_round_plan: LiveResearchNextRoundPlanV1
    seen_unverified_issuer_keys: tuple[IssuerKey, ...] = Field(
        max_length=(
            LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1 * LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1
        )
    )
    remaining_cninfo_search_calls: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1,
    )
    remaining_pdf_fetch_calls: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1,
    )
    remaining_model_requests: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1,
    )
    provider_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def seen_keys_are_canonical(self) -> Self:
        _assert_canonical_unique(
            self.seen_unverified_issuer_keys,
            field_name="seen_unverified_issuer_keys",
        )
        return self


class LiveResearchRoundStrategyDecisionV1(_StrictRoundStrategyDTO):
    schema_version: Literal["showra.growth.live-research-round-strategy-decision.v1"] = (
        "showra.growth.live-research-round-strategy-decision.v1"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    runtime_binding_ref: Reference
    runtime_binding_hash: ContentHash
    mandate_ref: Reference
    mandate_hash: ContentHash
    completed_round_number: int = Field(
        ge=1,
        le=LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1,
    )
    action: LiveResearchRoundActionV1
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)
    latest_result_ref: Reference
    latest_result_hash: ContentHash
    seen_unverified_issuer_keys: tuple[IssuerKey, ...] = Field(
        max_length=(
            LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1 * LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1
        )
    )
    cumulative_new_issuer_count: int = Field(ge=0, le=30)
    cumulative_duplicate_issuer_count: int = Field(ge=0, le=30)
    cninfo_search_call_count: int = Field(
        ge=1,
        le=LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1,
    )
    pdf_fetch_call_count: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1,
    )
    model_request_count: int = Field(
        ge=0,
        le=LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1,
    )
    next_round_directive: LiveResearchNextRoundDirectiveV1 | None = None
    provider_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    decision_hash: ContentHash

    @model_validator(mode="after")
    def action_and_hash_reconcile(self) -> Self:
        if (self.action == LiveResearchRoundActionV1.ITERATE) != (
            self.next_round_directive is not None
        ):
            raise ValueError("only ITERATE may carry one next-round directive")
        _assert_canonical_unique(
            self.seen_unverified_issuer_keys,
            field_name="seen_unverified_issuer_keys",
        )
        expected_hash = canonical_live_research_round_strategy_hash_v1(
            self.model_dump(mode="json", exclude={"decision_hash"})
        )
        if self.decision_hash != expected_hash:
            raise ValueError("round-strategy decision hash is invalid")
        return self


def reduce_live_research_round_strategy_v1(
    strategy_input: LiveResearchRoundStrategyInputV1,
) -> LiveResearchRoundStrategyDecisionV1:
    """Reduce immutable round history without invoking any external system."""

    # Re-validate serialized input so construct/model_copy callers cannot skip
    # the immutable cycle, deduplication, or hard-ceiling validators.
    strategy_input = LiveResearchRoundStrategyInputV1.model_validate(
        strategy_input.model_dump(mode="json")
    )
    latest = strategy_input.rounds[-1]
    seen_keys = tuple(
        sorted(
            {
                issuer_key
                for round_ in strategy_input.rounds
                for issuer_key in round_.unverified_issuer_keys
            }
        )
    )
    cninfo_calls = sum(round_.cninfo_search_call_count for round_ in strategy_input.rounds)
    pdf_fetch_calls = sum(round_.pdf_fetch_call_count for round_ in strategy_input.rounds)
    model_requests = sum(round_.model_request_count for round_ in strategy_input.rounds)

    directive: LiveResearchNextRoundDirectiveV1 | None = None
    if not latest.verification_is_terminal:
        action = LiveResearchRoundActionV1.INCONCLUSIVE
        reason_codes = ("VERIFICATION_NOT_TERMINAL",)
    elif not latest.new_issuer_keys:
        action = LiveResearchRoundActionV1.STOP
        reason_codes = ("NO_NET_NEW_ISSUERS",)
    elif latest.round_number >= LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1:
        action = LiveResearchRoundActionV1.STOP
        reason_codes = ("MAX_ROUNDS_REACHED",)
    else:
        action = LiveResearchRoundActionV1.ITERATE
        reason_codes = ("NET_NEW_ISSUERS_FOUND",)
        assert strategy_input.next_round_plan is not None
        directive = LiveResearchNextRoundDirectiveV1(
            organization_id=strategy_input.organization_id,
            research_cycle_ref=strategy_input.research_cycle_ref,
            runtime_binding_ref=strategy_input.runtime_binding_ref,
            runtime_binding_hash=strategy_input.runtime_binding_hash,
            mandate_ref=strategy_input.mandate_ref,
            mandate_hash=strategy_input.mandate_hash,
            previous_team_run_ref=latest.team_run_ref,
            previous_result_ref=latest.result_ref,
            previous_result_hash=latest.result_hash,
            next_round_plan=strategy_input.next_round_plan,
            seen_unverified_issuer_keys=seen_keys,
            remaining_cninfo_search_calls=(
                LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1 - cninfo_calls
            ),
            remaining_pdf_fetch_calls=(
                LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1 - pdf_fetch_calls
            ),
            remaining_model_requests=(LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1 - model_requests),
        )

    decision_payload: dict[str, object] = {
        "schema_version": "showra.growth.live-research-round-strategy-decision.v1",
        "organization_id": strategy_input.organization_id,
        "research_cycle_ref": strategy_input.research_cycle_ref,
        "runtime_binding_ref": strategy_input.runtime_binding_ref,
        "runtime_binding_hash": strategy_input.runtime_binding_hash,
        "mandate_ref": strategy_input.mandate_ref,
        "mandate_hash": strategy_input.mandate_hash,
        "completed_round_number": latest.round_number,
        "action": action,
        "reason_codes": reason_codes,
        "latest_result_ref": latest.result_ref,
        "latest_result_hash": latest.result_hash,
        "seen_unverified_issuer_keys": seen_keys,
        "cumulative_new_issuer_count": sum(
            len(round_.new_issuer_keys) for round_ in strategy_input.rounds
        ),
        "cumulative_duplicate_issuer_count": sum(
            len(round_.duplicate_issuer_keys) for round_ in strategy_input.rounds
        ),
        "cninfo_search_call_count": cninfo_calls,
        "pdf_fetch_call_count": pdf_fetch_calls,
        "model_request_count": model_requests,
        "next_round_directive": (
            directive.model_dump(mode="json") if directive is not None else None
        ),
        "provider_cost_micros": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    return LiveResearchRoundStrategyDecisionV1(
        **decision_payload,
        decision_hash=canonical_live_research_round_strategy_hash_v1(decision_payload),
    )


__all__ = [
    "LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1",
    "LIVE_RESEARCH_ROUND_MAX_DOCUMENTS_PER_ROUND_V1",
    "LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1",
    "LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1",
    "LIVE_RESEARCH_ROUND_MAX_PDF_FETCHES_PER_ROUND_V1",
    "LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1",
    "LIVE_RESEARCH_ROUND_MAX_VERIFICATION_TERMINALS_PER_ROUND_V1",
    "LiveResearchNextRoundDirectiveV1",
    "LiveResearchNextRoundPlanV1",
    "LiveResearchRoundActionV1",
    "LiveResearchRoundSnapshotV1",
    "LiveResearchRoundStrategyDecisionV1",
    "LiveResearchRoundStrategyInputV1",
    "canonical_live_research_round_strategy_hash_v1",
    "reduce_live_research_round_strategy_v1",
]
