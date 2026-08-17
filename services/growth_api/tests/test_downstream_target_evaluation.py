from __future__ import annotations

import hashlib

import pytest

from market_research.downstream_target_qualification import (
    GateOutcome,
    TargetAccountDecision,
)
from market_research.services import evaluate_downstream_target_account
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db


def _hash(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode()).hexdigest()


def _args(
    organization_id,
    candidate_id,
    now,
    *,
    verdict="DOWNSTREAM",
    entity=GateOutcome.PASS,
    reachable=GateOutcome.PASS,
):
    return dict(
        organization_id=organization_id,
        candidate_observation_id=candidate_id,
        verdict=verdict,
        rationale="齿轮泵是典型会采购粉末冶金件的下游厂商。",
        model="qwen-plus",
        model_version="v1",
        prompt_version="downstream-match.v1",
        input_refs=["b2b-dir:gongchang:industry:gear-pump"],
        produced_at=now,
        receipt_hash=_hash("orch-1"),
        entity_outcome=entity,
        reachable_outcome=reachable,
    )


def test_qualified_when_all_three_pass():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-eval-ok")
    receipt, decision, reasons = evaluate_downstream_target_account(**_args(org.id, cand.id, now))
    assert decision is TargetAccountDecision.QUALIFIED
    assert reasons == ()


def test_peer_verdict_is_unqualified():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-eval-peer")
    _receipt, decision, reasons = evaluate_downstream_target_account(
        **_args(org.id, cand.id, now, verdict="PEER")
    )
    assert decision is TargetAccountDecision.UNQUALIFIED
    assert "NOT_DOWNSTREAM" in reasons


def test_entity_unknown_fails_closed_to_unknown():
    org, _run, cand, _evidence, _entity, now = _search_graph("ds-eval-unknown")
    _receipt, decision, reasons = evaluate_downstream_target_account(
        **_args(org.id, cand.id, now, entity=GateOutcome.UNKNOWN)
    )
    assert decision is TargetAccountDecision.UNKNOWN
    assert "ENTITY_UNVERIFIED" in reasons
