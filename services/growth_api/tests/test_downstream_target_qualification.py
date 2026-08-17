"""Deterministic downstream-target qualification tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from market_research.downstream_target_qualification import (
    DownstreamVerdict,
    GateOutcome,
    TargetAccountDecision,
    derive_target_decision,
    downstream_outcome_from_verdict,
    parse_downstream_verdict,
)


class TestDeriveTargetDecision:
    def test_all_pass_is_qualified(self) -> None:
        decision, reasons = derive_target_decision(
            entity=GateOutcome.PASS,
            downstream=GateOutcome.PASS,
            reachable=GateOutcome.PASS,
        )
        assert decision is TargetAccountDecision.QUALIFIED
        assert reasons == ()

    def test_any_fail_is_unqualified(self) -> None:
        decision, reasons = derive_target_decision(
            entity=GateOutcome.FAIL,
            downstream=GateOutcome.PASS,
            reachable=GateOutcome.PASS,
        )
        assert decision is TargetAccountDecision.UNQUALIFIED
        assert "ENTITY_NOT_VERIFIED" in reasons
        assert "NOT_DOWNSTREAM" not in reasons

    def test_peer_is_unqualified_via_downstream_fail(self) -> None:
        decision, reasons = derive_target_decision(
            entity=GateOutcome.PASS,
            downstream=GateOutcome.FAIL,  # PEER / UPSTREAM / UNRELATED
            reachable=GateOutcome.PASS,
        )
        assert decision is TargetAccountDecision.UNQUALIFIED
        assert "NOT_DOWNSTREAM" in reasons

    def test_unknown_without_fail_is_unknown(self) -> None:
        decision, reasons = derive_target_decision(
            entity=GateOutcome.UNKNOWN,
            downstream=GateOutcome.PASS,
            reachable=GateOutcome.PASS,
        )
        assert decision is TargetAccountDecision.UNKNOWN
        assert "ENTITY_UNVERIFIED" in reasons

    def test_unknown_never_advances(self) -> None:
        # 有 UNKNOWN 且无 FAIL 时，绝不产出 QUALIFIED。
        for entity in (GateOutcome.PASS, GateOutcome.UNKNOWN):
            for downstream in (GateOutcome.PASS, GateOutcome.UNKNOWN):
                for reachable in (GateOutcome.PASS, GateOutcome.UNKNOWN):
                    decision, _ = derive_target_decision(
                        entity=entity,
                        downstream=downstream,
                        reachable=reachable,
                    )
                    if any(
                        o is GateOutcome.UNKNOWN
                        for o in (entity, downstream, reachable)
                    ):
                        assert decision is not TargetAccountDecision.QUALIFIED


class TestParseDownstreamVerdict:
    def test_accepts_downstream(self) -> None:
        assert parse_downstream_verdict("DOWNSTREAM") is DownstreamVerdict.DOWNSTREAM

    def test_is_case_and_whitespace_insensitive(self) -> None:
        assert parse_downstream_verdict("  downstream  ") is DownstreamVerdict.DOWNSTREAM

    def test_rejects_unknown_code(self) -> None:
        with pytest.raises(ValueError, match="INVALID_DOWNSTREAM_VERDICT"):
            parse_downstream_verdict("BUYER")

    def test_rejects_empty(self) -> None:
        with pytest.raises(ValueError, match="INVALID_DOWNSTREAM_VERDICT"):
            parse_downstream_verdict("")


class TestDownstreamOutcomeFromVerdict:
    def test_downstream_is_pass(self) -> None:
        assert downstream_outcome_from_verdict(DownstreamVerdict.DOWNSTREAM) is GateOutcome.PASS

    def test_unknown_is_unknown(self) -> None:
        assert downstream_outcome_from_verdict(DownstreamVerdict.UNKNOWN) is GateOutcome.UNKNOWN

    @pytest.mark.parametrize(
        "verdict",
        [DownstreamVerdict.UPSTREAM, DownstreamVerdict.PEER, DownstreamVerdict.UNRELATED],
    )
    def test_non_downstream_is_fail(self, verdict: DownstreamVerdict) -> None:
        assert downstream_outcome_from_verdict(verdict) is GateOutcome.FAIL


class TestReceiptShape:
    def test_receipt_rejects_non_downstream_verdict_enum(self) -> None:
        from market_research.downstream_target_qualification import (
            DownstreamMatchReceiptV1,
        )

        with pytest.raises(ValidationError):
            DownstreamMatchReceiptV1(
                candidate_ref="search-candidate-observation:abc",
                candidate_hash="sha256:" + "a" * 64,
                input_refs=(),
                verdict="BUYER",  # 非枚举值
                rationale="依据",
                model="qwen-plus",
                prompt_version="downstream-match.v1",
                produced_at=datetime(2026, 8, 17, tzinfo=UTC),
                receipt_hash="sha256:" + "b" * 64,
            )
