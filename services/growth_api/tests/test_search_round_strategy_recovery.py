"""P2-5: source-switch, exhaustion and ambiguity failure branches recover.

The bounded LIVE search round settles deterministically through
``finalize_production_search_round``: exhaustion (no net-new candidates)
settles INCONCLUSIVE, terminal or ambiguous network attempts settle STOP,
and a source switch is an explicit ITERATE decision that pins the next
query strategy hash and schedule.  Recovery means a later round may only
start under that exact pin (``SEARCH_STRATEGY_LINEAGE_MISMATCH``
otherwise), and the latest decision is readable through the read-only
web API but never writable from it.
"""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

import market_research.services as market_research_services
from market_research.models import SearchAttempt, SearchAttemptStatus
from market_research.services import (
    MarketResearchConflict,
    complete_search_run,
    finalize_production_search_round,
    record_live_shadow_strategy_decision,
    start_search_run,
)
from organizations.models import Membership, OrganizationRole
from tests.test_live_shadow_production_ledger import _admission, _reserve_production_search_attempt
from tests.test_market_research_ledger import (
    HASH_A,
    HASH_B,
    _binding,
    _organization,
    _query,
    _start_search,
    _study,
)

pytestmark = pytest.mark.django_db

HASH_C = f"sha256:{'c' * 64}"


@pytest.fixture(autouse=True)
def _frozen_ledger_clock(monkeypatch):
    """Make the round's clock deterministic on both backends.

    SQLite has no production triggers, so the private control-plane clock is
    frozen at a fixed, past second (keeping quota-window headroom and never
    admitting a study timestamp that is still in the future).  PostgreSQL's
    ``growth_enforce_search_attempt_production_v1`` trigger pins reservation
    timestamps to the wall clock (<=5s), so nothing is frozen there; instead
    the test waits for dispatch headroom so the minute quota window cannot
    make it timing-sensitive.
    """

    if connection.vendor != "postgresql":
        frozen = timezone.now().replace(second=15, microsecond=0)
        if frozen > timezone.now():
            frozen -= timedelta(minutes=1)
        monkeypatch.setattr(market_research_services, "_database_now", lambda: frozen)
        return frozen
    now = timezone.now()
    remaining_seconds = 60.0 - now.second - (now.microsecond / 1_000_000)
    if remaining_seconds < 20.0:
        threading.Event().wait(remaining_seconds + 0.1)
    return timezone.now()


def _round_graph(slug: str, *, now):
    organization = _organization(slug)
    binding = _binding(organization)
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    _admission(organization, binding)
    return organization, binding, study, run, now


def _failed_attempt(*, organization, run, now, status, reservation_key, attempt_ordinal=1):
    # The no-socket Slice 7A conformance port rejects the network begin activity, so
    # the settlement transition (status/completed_at/ledger_completed_at) is
    # written exactly as ``fail_production_search_attempt`` would after the
    # network worker reports the terminal outcome; this test targets the
    # deterministic round decision, not the activity chain.
    attempt, _grant = _reserve_production_search_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=attempt_ordinal,
        request_cursor=None,
    )
    SearchAttempt.objects.filter(id=attempt.id).update(
        status=status,
        network_started_at=now,
        completed_at=now,
        ledger_completed_at=now,
        charged_cost_micros=attempt.reserved_cost_micros,
        error_code="NO_NET_NEW_CANDIDATES"
        if status == SearchAttemptStatus.FAILED_RETRYABLE
        else "NETWORK_ATTEMPT_AMBIGUOUS",
    )
    return attempt


def _start_round(
    *,
    organization,
    binding,
    study,
    round_number,
    query_strategy_hash,
    scheduled_for,
    now,
):
    return start_search_run(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{organization.slug}-round-{round_number}",
        round_number=round_number,
        scheduled_for=scheduled_for,
        query_strategy_hash=query_strategy_hash,
        query_document=_query(study, source_id=binding.source_id, now=now),
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=scheduled_for,
    )


def _settle_exhausted(*, organization, run, now):
    _failed_attempt(
        organization=organization,
        run=run,
        now=now,
        status=SearchAttemptStatus.FAILED_RETRYABLE,
        reservation_key=f"{run.run_key}:exhausted-attempt",
    )
    return finalize_production_search_round(
        organization_id=organization.id,
        search_run_id=run.id,
        error_code="SEARCH_ATTEMPTS_EXHAUSTED",
    )


_NEEDS_BROKER_SESSION = pytest.mark.skipif(
    connection.vendor == "postgresql",
    reason=(
        "Production attempt settlement is executed by the dedicated "
        "live_shadow_broker session only (Slice 7B); the deterministic "
        "decision logic is covered on SQLite and the broker fence itself "
        "has its own exact-operation gate."
    ),
)


@_NEEDS_BROKER_SESSION
def test_exhaustion_finalizes_inconclusive_and_blocks_unscheduled_retry(
    tmp_path, _frozen_ledger_clock
) -> None:
    now = _frozen_ledger_clock
    organization, binding, study, run, _ = _round_graph("strategy-exhaust-stop", now=now)
    settled_run, decision = _settle_exhausted(organization=organization, run=run, now=now)
    assert settled_run.status in ("COMPLETED", "FAILED")
    assert decision.action == "INCONCLUSIVE"
    assert decision.reason_codes == ["SEARCH_ATTEMPTS_EXHAUSTED"]
    assert decision.next_query_strategy_hash is None

    # INCONCLUSIVE 冻结策略线: no ITERATE pin, so round 2 must fail closed.
    with pytest.raises(MarketResearchConflict, match="SEARCH_STRATEGY_LINEAGE_MISMATCH"):
        _start_round(
            organization=organization,
            binding=binding,
            study=study,
            round_number=2,
            query_strategy_hash=HASH_B,
            scheduled_for=now + timedelta(days=1),
            now=now + timedelta(days=1),
        )


def test_source_switch_pins_strategy_and_recovers_next_round(
    tmp_path, _frozen_ledger_clock
) -> None:
    now = _frozen_ledger_clock
    organization, binding, study, run, _ = _round_graph("strategy-switch-recover", now=now)
    settled_run = complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
        error_code="SEARCH_ATTEMPTS_EXHAUSTED",
    )
    assert settled_run.status == "FAILED"

    # 换源: an explicit ITERATE pins the next strategy hash and schedule.
    next_run_at = now + timedelta(days=1)
    switch = record_live_shadow_strategy_decision(
        organization_id=organization.id,
        search_run_id=run.id,
        action="ITERATE",
        reason_codes=["SOURCE_POLICY_CHANGED"],
        decision_input_document={
            "active_buyer_signal_count": 0,
            "duplicate_candidate_count": 0,
            "evidence_gap_count": 0,
            "new_candidate_count": 0,
            "provider_has_more": True,
            "query_strategy_hash": HASH_A,
            "verified_direct_account_count": 0,
        },
        next_query_strategy_hash=HASH_B,
        next_scheduled_for=next_run_at,
        evaluated_at=now,
    )
    assert switch.action == "ITERATE"

    # A wrong strategy hash must fail closed before touching the network.
    with pytest.raises(MarketResearchConflict, match="SEARCH_STRATEGY_LINEAGE_MISMATCH"):
        _start_round(
            organization=organization,
            binding=binding,
            study=study,
            round_number=2,
            query_strategy_hash=HASH_C,
            scheduled_for=next_run_at,
            now=next_run_at,
        )

    # Recovery: round 2 starts under the pinned strategy and schedule.
    second_run = _start_round(
        organization=organization,
        binding=binding,
        study=study,
        round_number=2,
        query_strategy_hash=HASH_B,
        scheduled_for=next_run_at,
        now=next_run_at,
    )
    assert second_run.round_number == 2
    assert second_run.query_strategy_hash == HASH_B
    assert second_run.status == "RUNNING"


@_NEEDS_BROKER_SESSION
def test_ambiguity_settles_stop_and_blocks_blind_retry(tmp_path, _frozen_ledger_clock) -> None:
    now = _frozen_ledger_clock
    organization, binding, study, run, _ = _round_graph("strategy-ambiguity-stop", now=now)
    _failed_attempt(
        organization=organization,
        run=run,
        now=now,
        status=SearchAttemptStatus.AMBIGUOUS,
        reservation_key=f"{run.run_key}:ambiguous-attempt",
    )
    settled_run, decision = finalize_production_search_round(
        organization_id=organization.id,
        search_run_id=run.id,
        error_code="LIVE_NETWORK_ATTEMPT_TERMINAL_OR_AMBIGUOUS",
    )
    assert settled_run.status == "FAILED"
    assert decision.action == "STOP"
    assert decision.reason_codes == ["LIVE_NETWORK_ATTEMPT_TERMINAL_OR_AMBIGUOUS"]
    assert decision.next_query_strategy_hash is None

    # No blind retry: the next round needs an ITERATE pin that never comes.
    with pytest.raises(MarketResearchConflict, match="SEARCH_STRATEGY_LINEAGE_MISMATCH"):
        _start_round(
            organization=organization,
            binding=binding,
            study=study,
            round_number=2,
            query_strategy_hash=HASH_B,
            scheduled_for=now + timedelta(days=1),
            now=now + timedelta(days=1),
        )
    # Skipping a round is impossible too: round 2 never started, so there is
    # no prior decision to pin round 3 against.
    with pytest.raises(MarketResearchConflict, match="PRIOR_STRATEGY_DECISION_REQUIRED"):
        start_search_run(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key=f"{organization.slug}-round-3",
            round_number=3,
            scheduled_for=now + timedelta(days=2),
            query_strategy_hash=HASH_B,
            query_document=_query(study, source_id=binding.source_id, now=now + timedelta(days=2)),
            query_contract_version="live-search-contract-v1",
            initial_cursor=None,
            started_at=now + timedelta(days=2),
        )


@_NEEDS_BROKER_SESSION
def test_terminal_attempt_settles_stop_without_a_second_decision(
    tmp_path, _frozen_ledger_clock
) -> None:
    now = _frozen_ledger_clock
    organization, binding, study, run, _ = _round_graph("strategy-terminal-stop", now=now)
    _failed_attempt(
        organization=organization,
        run=run,
        now=now,
        status=SearchAttemptStatus.FAILED_TERMINAL,
        reservation_key=f"{run.run_key}:terminal-attempt",
    )
    _failed_attempt(
        organization=organization,
        run=run,
        now=now,
        status=SearchAttemptStatus.FAILED_RETRYABLE,
        reservation_key=f"{run.run_key}:second-attempt",
        attempt_ordinal=2,
    )
    _, decision = finalize_production_search_round(
        organization_id=organization.id,
        search_run_id=run.id,
        error_code="LIVE_NETWORK_ATTEMPT_TERMINAL_OR_AMBIGUOUS",
    )
    # One terminal attempt dominates; the round settles once, STOP wins.
    assert decision.action == "STOP"
    # The round cannot settle a second time with different inputs.
    with pytest.raises(MarketResearchConflict, match="STRATEGY_DECISION_CONFLICT"):
        record_live_shadow_strategy_decision(
            organization_id=organization.id,
            search_run_id=run.id,
            action="INCONCLUSIVE",
            reason_codes=["SEARCH_ATTEMPTS_EXHAUSTED"],
            decision_input_document={
                "active_buyer_signal_count": 0,
                "duplicate_candidate_count": 0,
                "evidence_gap_count": 0,
                "new_candidate_count": 0,
                "provider_has_more": False,
                "query_strategy_hash": HASH_A,
                "verified_direct_account_count": 0,
            },
            evaluated_at=now + timedelta(seconds=1),
        )


def test_latest_strategy_api_is_read_only_and_live_scoped(tmp_path, _frozen_ledger_clock) -> None:
    now = _frozen_ledger_clock
    organization, binding, study, run, _ = _round_graph("strategy-api-read", now=now)
    # The API only needs a terminal round with a decision; settle the run
    # without network attempts so the test runs on both backends.
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
        error_code="SEARCH_ATTEMPTS_EXHAUSTED",
    )
    record_live_shadow_strategy_decision(
        organization_id=organization.id,
        search_run_id=run.id,
        action="INCONCLUSIVE",
        reason_codes=["SEARCH_ATTEMPTS_EXHAUSTED"],
        decision_input_document={
            "active_buyer_signal_count": 0,
            "duplicate_candidate_count": 0,
            "evidence_gap_count": 0,
            "new_candidate_count": 0,
            "provider_has_more": False,
            "query_strategy_hash": HASH_A,
            "verified_direct_account_count": 0,
        },
        evaluated_at=now,
    )
    user = get_user_model().objects.create_user(
        username="strategy-api@example.com",
        email="strategy-api@example.com",
        password="test-password",
    )
    Membership.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}

    response = client.get(
        reverse("growth-search-round-latest-strategy"),
        {"execution_mode": "LIVE"},
        **headers,
    )
    assert response.status_code == 200, response.json()
    latest = response.json()["latest"]
    assert latest is not None
    assert latest["search_run_id"] == str(run.id)
    assert latest["round_number"] == 1
    assert latest["action"] == "INCONCLUSIVE"
    assert latest["reason_codes"] == ["SEARCH_ATTEMPTS_EXHAUSTED"]
    assert latest["run_status"] == "FAILED"

    # Non-LIVE scopes never see strategy decisions.
    dry_run = client.get(
        reverse("growth-search-round-latest-strategy"),
        {"execution_mode": "DRY_RUN", "scenario_id": "00000000-0000-4000-8000-000000000000"},
        **headers,
    )
    assert dry_run.status_code == 200, dry_run.json()
    assert dry_run.json()["latest"] is None
