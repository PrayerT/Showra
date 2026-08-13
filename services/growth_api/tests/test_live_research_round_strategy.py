from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from growth_runtime.live_research_round_strategy import (
    LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1,
    LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1,
    LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1,
    LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1,
    LiveResearchNextRoundPlanV1,
    LiveResearchRoundActionV1,
    LiveResearchRoundSnapshotV1,
    LiveResearchRoundStrategyInputV1,
    reduce_live_research_round_strategy_v1,
)


def _hash(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def _round(
    round_number: int,
    *,
    observed: tuple[str, ...],
    new: tuple[str, ...],
    duplicate: tuple[str, ...] = (),
    terminal_count: int | None = None,
    pdf_fetch_call_count: int | None = None,
    model_request_count: int | None = None,
    query_round: int | None = None,
    cursor_round: int | None = None,
) -> LiveResearchRoundSnapshotV1:
    observed = tuple(sorted(observed))
    new = tuple(sorted(new))
    duplicate = tuple(sorted(duplicate))
    subjects = new[:5]
    if terminal_count is None:
        terminal_count = len(subjects)
    if pdf_fetch_call_count is None:
        pdf_fetch_call_count = terminal_count
    if model_request_count is None:
        model_request_count = terminal_count
    query_round = round_number if query_round is None else query_round
    cursor_ref = None if cursor_round is None else f"provider-cursor:round-{cursor_round}"
    cursor_hash = None if cursor_round is None else _hash(f"cursor-{cursor_round}")
    return LiveResearchRoundSnapshotV1(
        round_number=round_number,
        team_run_ref=f"team-run:round-{round_number}",
        query_ref=f"query:round-{query_round}",
        query_hash=_hash(f"query-{query_round}"),
        provider_ref="provider-binding:cninfo-official",
        provider_hash=_hash("provider-cninfo-official"),
        cursor_ref=cursor_ref,
        cursor_hash=cursor_hash,
        result_ref=f"official-search-result:round-{round_number}",
        result_hash=_hash(f"result-{round_number}"),
        raw_document_count=max(len(observed), pdf_fetch_call_count),
        unverified_issuer_keys=observed,
        new_issuer_keys=new,
        duplicate_issuer_keys=duplicate,
        verification_subject_issuer_keys=subjects,
        verification_terminal_refs=tuple(
            f"verification-terminal:round-{round_number}:{index}" for index in range(terminal_count)
        ),
        pdf_fetch_call_count=pdf_fetch_call_count,
        model_request_count=model_request_count,
    )


def _next_plan(
    round_number: int,
    *,
    query_round: int | None = None,
    cursor_round: int | None = None,
) -> LiveResearchNextRoundPlanV1:
    query_round = round_number if query_round is None else query_round
    return LiveResearchNextRoundPlanV1(
        round_number=round_number,
        query_ref=f"query:round-{query_round}",
        query_hash=_hash(f"query-{query_round}"),
        provider_ref="provider-binding:cninfo-official",
        provider_hash=_hash("provider-cninfo-official"),
        cursor_ref=(None if cursor_round is None else f"provider-cursor:round-{cursor_round}"),
        cursor_hash=None if cursor_round is None else _hash(f"cursor-{cursor_round}"),
    )


def _strategy_input(
    rounds: tuple[LiveResearchRoundSnapshotV1, ...],
    *,
    next_round_plan: LiveResearchNextRoundPlanV1 | None,
) -> LiveResearchRoundStrategyInputV1:
    return LiveResearchRoundStrategyInputV1(
        organization_id="organization:round-strategy-tests",
        research_cycle_ref="research-cycle:round-strategy-tests",
        runtime_binding_ref="runtime-binding:round-strategy-tests",
        runtime_binding_hash=_hash("runtime-binding"),
        mandate_ref="growth-mandate:round-strategy-tests",
        mandate_hash=_hash("growth-mandate"),
        rounds=rounds,
        next_round_plan=next_round_plan,
    )


def test_net_new_terminal_round_emits_deterministic_next_round_directive() -> None:
    round_one = _round(
        1,
        observed=("issuer-key:alpha", "issuer-key:beta"),
        new=("issuer-key:alpha", "issuer-key:beta"),
    )
    strategy_input = _strategy_input(
        (round_one,),
        next_round_plan=_next_plan(2),
    )

    first = reduce_live_research_round_strategy_v1(strategy_input)
    replayed = reduce_live_research_round_strategy_v1(strategy_input)

    assert first == replayed
    assert first.action == LiveResearchRoundActionV1.ITERATE
    assert first.reason_codes == ("NET_NEW_ISSUERS_FOUND",)
    assert first.decision_hash == replayed.decision_hash
    assert first.seen_unverified_issuer_keys == (
        "issuer-key:alpha",
        "issuer-key:beta",
    )
    assert first.next_round_directive is not None
    assert first.next_round_directive.next_round_plan.round_number == 2
    assert first.next_round_directive.previous_team_run_ref == "team-run:round-1"
    assert (
        first.next_round_directive.remaining_cninfo_search_calls
        == LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1 - 1
    )
    assert (
        first.next_round_directive.remaining_pdf_fetch_calls
        == LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1 - 2
    )
    assert (
        first.next_round_directive.remaining_model_requests
        == LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1 - 2
    )
    assert first.provider_cost_micros == 0
    assert first.qualification_grant_count == 0
    assert first.journey_write_count == 0
    assert first.provider_send_count == 0
    assert first.customer_side_effect_count == 0


def test_second_round_deduplicates_issuer_keys_across_team_runs() -> None:
    round_one = _round(
        1,
        observed=("issuer-key:alpha", "issuer-key:beta"),
        new=("issuer-key:alpha", "issuer-key:beta"),
    )
    round_two = _round(
        2,
        observed=("issuer-key:beta", "issuer-key:gamma"),
        new=("issuer-key:gamma",),
        duplicate=("issuer-key:beta",),
    )

    decision = reduce_live_research_round_strategy_v1(
        _strategy_input(
            (round_one, round_two),
            next_round_plan=_next_plan(3),
        )
    )

    assert decision.action == LiveResearchRoundActionV1.ITERATE
    assert decision.cumulative_new_issuer_count == 3
    assert decision.cumulative_duplicate_issuer_count == 1
    assert decision.seen_unverified_issuer_keys == (
        "issuer-key:alpha",
        "issuer-key:beta",
        "issuer-key:gamma",
    )


def test_no_net_new_issuer_stops_without_a_directive() -> None:
    round_one = _round(
        1,
        observed=("issuer-key:alpha", "issuer-key:beta"),
        new=("issuer-key:alpha", "issuer-key:beta"),
    )
    round_two = _round(
        2,
        observed=("issuer-key:alpha", "issuer-key:beta"),
        new=(),
        duplicate=("issuer-key:alpha", "issuer-key:beta"),
        pdf_fetch_call_count=0,
    )

    decision = reduce_live_research_round_strategy_v1(
        _strategy_input((round_one, round_two), next_round_plan=None)
    )

    assert decision.action == LiveResearchRoundActionV1.STOP
    assert decision.reason_codes == ("NO_NET_NEW_ISSUERS",)
    assert decision.next_round_directive is None


def test_unfinished_verification_is_inconclusive_even_with_net_new_issuers() -> None:
    round_one = _round(
        1,
        observed=("issuer-key:alpha", "issuer-key:beta"),
        new=("issuer-key:alpha", "issuer-key:beta"),
        terminal_count=1,
        pdf_fetch_call_count=1,
    )

    decision = reduce_live_research_round_strategy_v1(
        _strategy_input((round_one,), next_round_plan=None)
    )

    assert decision.action == LiveResearchRoundActionV1.INCONCLUSIVE
    assert decision.reason_codes == ("VERIFICATION_NOT_TERMINAL",)
    assert decision.next_round_directive is None


def test_third_round_stops_at_hard_round_ceiling_even_with_net_new_issuers() -> None:
    rounds = (
        _round(1, observed=("issuer-key:alpha",), new=("issuer-key:alpha",)),
        _round(2, observed=("issuer-key:beta",), new=("issuer-key:beta",)),
        _round(3, observed=("issuer-key:gamma",), new=("issuer-key:gamma",)),
    )

    decision = reduce_live_research_round_strategy_v1(_strategy_input(rounds, next_round_plan=None))

    assert decision.action == LiveResearchRoundActionV1.STOP
    assert decision.reason_codes == ("MAX_ROUNDS_REACHED",)
    assert decision.completed_round_number == LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1
    assert decision.cninfo_search_call_count == 3
    assert decision.pdf_fetch_call_count == 3
    assert decision.model_request_count == 3


def test_round_snapshot_selects_at_most_five_verification_subjects() -> None:
    keys = tuple(f"issuer-key:{letter}" for letter in "abcdef")
    snapshot = _round(
        1,
        observed=keys,
        new=keys,
        terminal_count=5,
        pdf_fetch_call_count=5,
    )

    assert len(snapshot.verification_subject_issuer_keys) == 5
    assert len(snapshot.verification_terminal_refs) == 5


def test_cross_round_deduplication_claims_are_recomputed_not_trusted() -> None:
    round_one = _round(1, observed=("issuer-key:alpha",), new=("issuer-key:alpha",))
    dishonest_round_two = _round(
        2,
        observed=("issuer-key:alpha", "issuer-key:beta"),
        new=("issuer-key:alpha", "issuer-key:beta"),
    )

    with pytest.raises(ValidationError, match="new issuer keys do not reconcile"):
        _strategy_input(
            (round_one, dishonest_round_two),
            next_round_plan=_next_plan(3),
        )


def test_provider_query_cursor_operation_cannot_repeat_across_rounds() -> None:
    round_one = _round(1, observed=("issuer-key:alpha",), new=("issuer-key:alpha",))
    repeated_operation = _round(
        2,
        observed=("issuer-key:beta",),
        new=("issuer-key:beta",),
        query_round=1,
    )

    with pytest.raises(ValidationError, match="operation cannot repeat"):
        _strategy_input(
            (round_one, repeated_operation),
            next_round_plan=_next_plan(3),
        )


def test_next_plan_must_be_new_and_exist_only_for_an_eligible_iteration() -> None:
    round_one = _round(1, observed=("issuer-key:alpha",), new=("issuer-key:alpha",))

    with pytest.raises(ValidationError, match="requires one next-round plan"):
        _strategy_input((round_one,), next_round_plan=None)
    with pytest.raises(ValidationError, match="operation cannot repeat"):
        _strategy_input(
            (round_one,),
            next_round_plan=_next_plan(2, query_round=1),
        )


def test_cycle_rejects_model_budget_overflow_and_any_forbidden_side_effect() -> None:
    with pytest.raises(ValidationError, match="terminal verification subjects"):
        _round(
            1,
            observed=("issuer-key:alpha",),
            new=("issuer-key:alpha",),
            model_request_count=2,
        )

    valid_payload = _round(
        1,
        observed=("issuer-key:alpha",),
        new=("issuer-key:alpha",),
    ).model_dump(mode="json")
    for field_name in (
        "provider_cost_micros",
        "qualification_grant_count",
        "journey_write_count",
        "provider_send_count",
        "customer_side_effect_count",
    ):
        with pytest.raises(ValidationError):
            LiveResearchRoundSnapshotV1.model_validate({**valid_payload, field_name: 1})


def test_cursor_ref_and_hash_are_atomic_and_decision_hash_rejects_tampering() -> None:
    with pytest.raises(ValidationError, match="cursor ref and hash must appear together"):
        LiveResearchNextRoundPlanV1(
            round_number=2,
            query_ref="query:round-2",
            query_hash=_hash("query-2"),
            provider_ref="provider-binding:cninfo-official",
            provider_hash=_hash("provider-cninfo-official"),
            cursor_ref="provider-cursor:round-2",
        )

    round_one = _round(1, observed=("issuer-key:alpha",), new=("issuer-key:alpha",))
    decision = reduce_live_research_round_strategy_v1(
        _strategy_input((round_one,), next_round_plan=_next_plan(2))
    )
    payload = decision.model_dump(mode="json")
    with pytest.raises(ValidationError, match="decision hash is invalid"):
        decision.__class__.model_validate({**payload, "reason_codes": ("TAMPERED",)})


def test_contract_is_additive_strict_and_supports_exactly_three_rounds() -> None:
    assert LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1 == 3
    round_one = _round(1, observed=("issuer-key:alpha",), new=("issuer-key:alpha",))
    payload = round_one.model_dump(mode="json")

    with pytest.raises(ValidationError, match="Extra inputs"):
        LiveResearchRoundSnapshotV1.model_validate({**payload, "journey_ref": "journey:bad"})
    with pytest.raises(ValidationError):
        LiveResearchRoundSnapshotV1.model_validate({**payload, "round_number": 4})
