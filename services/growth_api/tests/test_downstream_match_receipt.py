"""Downstream match receipt persistence tests."""

from __future__ import annotations

import hashlib
from datetime import datetime

import pytest

from market_research.models import DownstreamMatchReceipt, DownstreamVerdict
from market_research.services import (
    MarketResearchQualificationError,
    MarketResearchScopeError,
    record_downstream_match,
)
from tests.test_market_research_ledger import _organization, _search_graph

pytestmark = pytest.mark.django_db


def _hash(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode()).hexdigest()


def _args(organization_id, candidate_observation_id, produced_at, verdict="DOWNSTREAM"):
    return dict(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        verdict=verdict,
        rationale="齿轮泵是典型会采购粉末冶金齿轮、转子等零部件的下游厂商。",
        model="qwen-plus",
        model_version="qwen-plus-2026-08",
        prompt_version="downstream-match.v1",
        input_refs=["b2b-dir:gongchang:industry:gear-pump"],
        produced_at=produced_at,
        receipt_hash=_hash("receipt-1"),
    )


def test_records_downstream_match_receipt() -> None:
    organization, _run, candidate, _evidence, _entity, now = _search_graph("ds-match")
    receipt = record_downstream_match(**_args(organization.id, candidate.id, now))
    assert receipt.verdict == DownstreamVerdict.DOWNSTREAM
    assert receipt.customer_side_effects is False
    assert DownstreamMatchReceipt.objects.count() == 1


def test_rejects_invalid_verdict_closed() -> None:
    organization, _run, candidate, _evidence, _entity, now = _search_graph("ds-match-invalid")
    with pytest.raises(ValueError, match="INVALID_DOWNSTREAM_VERDICT"):
        record_downstream_match(**_args(organization.id, candidate.id, now, verdict="BUYER"))


def test_cross_organization_fails_closed() -> None:
    organization, _run, candidate, _evidence, _entity, now = _search_graph("ds-match-scope")
    other = _organization("other-ds-match-org")
    with pytest.raises(MarketResearchScopeError):
        record_downstream_match(**_args(other.id, candidate.id, now))


def test_naive_time_is_rejected() -> None:
    organization, _run, candidate, _evidence, _entity, _now = _search_graph("ds-match-time")
    with pytest.raises(MarketResearchQualificationError):
        record_downstream_match(**_args(organization.id, candidate.id, datetime(2026, 8, 17)))
