from __future__ import annotations

import json
from datetime import UTC, date, datetime

import httpx
import pytest
from pydantic import ValidationError

from growth_runtime.live_research_official_batch import (
    LiveResearchOfficialBatchExecutionRequestV2,
    LiveResearchOfficialIssuerFetchError,
    execute_live_research_official_batch_v2,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_official_research_cycle_authority_v1,
    build_official_public_document_fetch_authority_v1,
)
from growth_runtime.live_research_round_planning import (
    LIVE_RESEARCH_CYCLE_MAX_DOCUMENTS_V2,
    LIVE_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V2,
    LIVE_RESEARCH_CYCLE_MAX_PDF_FETCH_CALLS_V2,
    LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2,
    LIVE_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V2,
    LIVE_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V2,
    LiveResearchCycleAuthorityFenceV2,
    LiveResearchCycleLineageV2,
    LiveResearchCyclePlanningRequestV2,
    LiveResearchCycleProgressV2,
    LiveResearchRoundSettlementStateV2,
    LiveResearchSourceVerifierTerminalV2,
    build_live_research_cycle_plan_v2,
    build_live_research_round_plan_v2,
    build_live_research_source_verifier_terminal_v2,
    build_live_research_unsettled_round_v2,
    project_live_research_batch_round_snapshot_v2,
    reduce_live_research_cycle_v2,
)
from growth_runtime.live_research_round_strategy import LiveResearchRoundActionV1
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureLookup,
)

NOW = datetime(2026, 8, 10, 10, 0, tzinfo=UTC)
RECEIPT_KEY = b"round-planning-official-receipt-key"


def _planning_request(
    *,
    date_from: date = date(2024, 1, 1),
    date_to: date = date(2026, 8, 10),
    max_rounds: int = 3,
    max_documents_total: int = 30,
) -> LiveResearchCyclePlanningRequestV2:
    document_authority = build_official_public_document_fetch_authority_v1(max_fetches_per_search=5)
    cycle_authority = build_live_official_research_cycle_authority_v1(
        max_rounds=max_rounds,
        max_documents_total=max_documents_total,
        max_official_pdf_fetches_total=max_rounds * 5,
        max_issuer_verifications_total=max_rounds * 5,
        max_source_verifier_model_requests_total=max_rounds * 5,
    )
    authority = LiveResearchCycleAuthorityFenceV2(
        official_document_fetch_authority=document_authority,
        official_document_fetch_authority_ref=(
            f"official-document-fetch-authority:{document_authority.content_hash[:32]}"
        ),
        official_document_fetch_authority_hash=document_authority.content_hash,
        source_fetch_authority_ref="official-source-fetch-authority:round-planning",
        source_fetch_authority_hash=f"sha256:{'3' * 64}",
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_ref=cycle_authority.authority_ref,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
        max_rounds_total=cycle_authority.max_rounds,
        max_search_calls_total=cycle_authority.max_search_calls_total,
        max_documents_total=cycle_authority.max_documents_total,
        max_issuer_verifications_total=(cycle_authority.max_issuer_verifications_total),
        max_official_pdf_fetches_total=(cycle_authority.max_official_pdf_fetches_total),
        max_source_verifier_model_requests_total=(
            cycle_authority.max_source_verifier_model_requests_total
        ),
    )
    lineage = LiveResearchCycleLineageV2(
        source_team_run_ref="team-run:accepted-agent-source",
        query_plan_ref="account-query-plan:accepted",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref="agent-artifact:account-query-plan",
        query_plan_artifact_hash="1" * 64,
        query_plan_application_ref="artifact-application:account-query-plan",
        query_plan_application_hash="2" * 64,
        risk_review_artifact_ref="agent-artifact:risk-review",
        risk_review_artifact_hash="4" * 64,
        risk_review_application_ref="artifact-application:risk-review",
        risk_review_application_hash="5" * 64,
    )
    return LiveResearchCyclePlanningRequestV2(
        organization_id="organization:round-planning",
        lineage=lineage,
        authority=authority,
        provider_binding_ref="provider-binding:cninfo-official",
        provider_binding_hash=f"sha256:{'6' * 64}",
        variant_id="query-variant:official-buyer",
        allowed_regions=("CN-JS",),
        original_discovery_request=OfficialDisclosureDiscoveryRequestV1(
            query_terms=("粉末冶金内外转子", "油泵"),
            date_from=date_from,
            date_to=date_to,
            max_results=10,
        ),
        max_rounds=max_rounds,
    )


def _announcement(
    rank: int,
    *,
    issuer_number: int,
    published_on: date,
) -> dict[str, object]:
    announcement_id = str(1230000000 + issuer_number)
    published_at = datetime(
        published_on.year,
        published_on.month,
        published_on.day,
        8,
        tzinfo=UTC,
    )
    return {
        "secCode": f"60{issuer_number:04d}",
        "secName": f"制造企业{issuer_number}",
        "orgId": f"880000{issuer_number:04d}",
        "announcementId": announcement_id,
        "shortTitle": "2025年年度报告",
        "announcementTime": int(published_at.timestamp() * 1000),
        "adjunctUrl": f"finalpage/{published_on.isoformat()}/{announcement_id}.PDF",
        "adjunctType": "PDF",
    }


def _provider(
    announcements: list[dict[str, object]],
) -> OfficialDisclosureLookup:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=json.dumps(
                {
                    "totalRecordNum": len(announcements),
                    "announcements": announcements,
                },
                ensure_ascii=False,
            ).encode(),
        )

    return OfficialDisclosureLookup(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="round-planning-receipt-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _execute_and_project(
    cycle_plan,
    *,
    round_number: int,
    issuer_numbers: tuple[int, ...],
    previous_rounds=(),
    fetch_calls: list[str] | None = None,
):
    previous = previous_rounds[-1] if previous_rounds else None
    excluded = tuple(
        sorted(
            {
                issuer_ref
                for snapshot in previous_rounds
                for issuer_ref in snapshot.observed_issuer_key_refs
            }
        )
    )
    round_plan = build_live_research_round_plan_v2(
        cycle_plan,
        round_number=round_number,
        previous_round_result_ref=(previous.batch_result_ref if previous else None),
        previous_round_result_hash=(previous.batch_result_hash if previous else None),
        excluded_issuer_key_refs=excluded,
    )
    authority = round_plan.authority
    request = LiveResearchOfficialBatchExecutionRequestV2(
        organization_id=round_plan.organization_id,
        team_run_id=f"team-run:round-{round_number}",
        query_plan_ref=round_plan.lineage.query_plan_ref,
        query_plan_hash=round_plan.lineage.query_plan_hash,
        query_plan_artifact_ref=round_plan.lineage.query_plan_artifact_ref,
        query_plan_artifact_hash=round_plan.lineage.query_plan_artifact_hash,
        variant_id=round_plan.variant_id,
        allowed_regions=round_plan.allowed_regions,
        discovery_request=round_plan.window_template.discovery_request,
        discovery_document_limit=10,
        max_issuer_verifications=5,
        max_source_fetches=5,
        source_fetch_authority_ref=authority.source_fetch_authority_ref,
        source_fetch_authority_hash=authority.source_fetch_authority_hash,
        official_research_cycle_authority=(authority.official_research_cycle_authority),
        official_research_cycle_authority_ref=(authority.official_research_cycle_authority_ref),
        official_research_cycle_authority_hash=(authority.official_research_cycle_authority_hash),
        excluded_issuer_key_refs=excluded,
    )

    def fetch(fetch_request):
        if fetch_calls is not None:
            fetch_calls.append(fetch_request.issuer_key.issuer_key_ref)
        raise LiveResearchOfficialIssuerFetchError(
            "OFFICIAL_ISSUER_FETCH_FAILED",
            "deterministic no-evidence terminal",
        )

    announcements = [
        _announcement(
            rank,
            issuer_number=issuer_number,
            published_on=round_plan.window_template.publication_window.date_to,
        )
        for rank, issuer_number in enumerate(issuer_numbers, start=1)
    ]
    with _provider(announcements) as provider:
        result = execute_live_research_official_batch_v2(
            request,
            lookup=provider.discover,
            verify_discovery_receipt=provider.verify_discovery_receipt,
            fetch=fetch,
        )
    snapshot = project_live_research_batch_round_snapshot_v2(
        cycle_plan,
        round_plan,
        result,
        batch_result_ref=f"official-batch-result:round-{round_number}",
        previous_rounds=previous_rounds,
    )
    return round_plan, result, snapshot


def test_three_inclusive_windows_are_gapless_non_overlapping_and_newest_first() -> None:
    request = _planning_request()
    first = build_live_research_cycle_plan_v2(request)
    replayed = build_live_research_cycle_plan_v2(request)

    assert first == replayed
    assert first.planned_round_count == 3
    windows = tuple(item.publication_window for item in first.window_templates)
    assert windows[0].date_to == request.original_discovery_request.date_to
    assert windows[-1].date_from == request.original_discovery_request.date_from
    assert (
        sum(item.inclusive_day_count for item in windows)
        == (
            request.original_discovery_request.date_to
            - request.original_discovery_request.date_from
        ).days
        + 1
    )
    assert all(
        newer.date_from.toordinal() - 1 == older.date_to.toordinal()
        for newer, older in zip(windows[:-1], windows[1:], strict=True)
    )
    assert len({item.window_hash for item in windows}) == 3
    assert len({item.query_hash for item in first.window_templates}) == 3
    assert all(
        item.discovery_request.query_terms == request.original_discovery_request.query_terms
        for item in first.window_templates
    )
    assert request.allowed_regions == ("CN-JS",)
    assert request.source_type == "REGULATORY_DISCLOSURE"


def test_short_original_window_uses_only_available_inclusive_days() -> None:
    plan = build_live_research_cycle_plan_v2(
        _planning_request(
            date_from=date(2026, 8, 9),
            date_to=date(2026, 8, 10),
            max_rounds=3,
        )
    )

    assert plan.planned_round_count == 2
    assert tuple(
        (item.publication_window.date_from, item.publication_window.date_to)
        for item in plan.window_templates
    ) == (
        (date(2026, 8, 10), date(2026, 8, 10)),
        (date(2026, 8, 9), date(2026, 8, 9)),
    )


def test_cycle_builder_revalidates_construct_bypassed_request() -> None:
    request = _planning_request()
    values = {field_name: getattr(request, field_name) for field_name in type(request).model_fields}
    values["max_rounds"] = 4
    bypassed = LiveResearchCyclePlanningRequestV2.model_construct(
        **values,
    )

    with pytest.raises(ValidationError):
        build_live_research_cycle_plan_v2(bypassed)


def test_cycle_authority_is_mandatory_hash_bound_and_capped() -> None:
    request = _planning_request()
    payload = request.model_dump(mode="python")
    payload.pop("authority")
    with pytest.raises(ValidationError):
        LiveResearchCyclePlanningRequestV2.model_validate(payload)

    assert request.authority.max_rounds_total == LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2
    assert request.authority.max_search_calls_total == LIVE_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V2
    assert request.authority.max_documents_total == LIVE_RESEARCH_CYCLE_MAX_DOCUMENTS_V2
    assert (
        request.authority.max_issuer_verifications_total
        == LIVE_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V2
    )
    assert (
        request.authority.max_official_pdf_fetches_total
        == LIVE_RESEARCH_CYCLE_MAX_PDF_FETCH_CALLS_V2
    )
    assert (
        request.authority.max_source_verifier_model_requests_total
        == LIVE_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V2
    )
    tampered = request.authority.model_dump(mode="python")
    tampered["official_research_cycle_authority_hash"] = "f" * 64
    with pytest.raises(ValidationError, match="authorities or copied totals"):
        LiveResearchCycleAuthorityFenceV2.model_validate(tampered)


def test_source_verifier_terminal_is_self_hashed_and_state_closed() -> None:
    terminal = build_live_research_source_verifier_terminal_v2(
        issuer_key_ref=f"cninfo-unverified-issuer:{'a' * 32}",
        run_input_ref="source-verifier-run-input:one",
        run_input_hash="1" * 64,
        evidence_index_ref="source-verifier-evidence-index:one",
        evidence_index_hash="2" * 64,
        source_verifier_result_ref="source-verifier-result:one",
        source_verifier_result_hash="3" * 64,
        state="SUCCEEDED",
        model_request_count=1,
        artifact_ref="agent-artifact:source-verifier-one",
        artifact_hash="4" * 64,
        application_ref="artifact-application:source-verifier-one",
        application_hash="5" * 64,
        application_status="PROPOSAL_RECORDED",
    )

    assert terminal.terminal_ref.endswith(terminal.terminal_hash[7:39])
    tampered = terminal.model_dump(mode="python")
    tampered["failure_code"] = "MODEL_FAILED"
    with pytest.raises(ValidationError, match="successful SourceVerifier terminal"):
        LiveResearchSourceVerifierTerminalV2.model_validate(tampered)
    tampered = terminal.model_dump(mode="python")
    tampered["source_verifier_result_hash"] = "9" * 64
    with pytest.raises(ValidationError, match="ref/hash drifted"):
        LiveResearchSourceVerifierTerminalV2.model_validate(tampered)


def test_first_completed_round_with_net_new_issuers_emits_next_round_plan() -> None:
    cycle = build_live_research_cycle_plan_v2(_planning_request())
    round_plan, result, snapshot = _execute_and_project(
        cycle,
        round_number=1,
        issuer_numbers=tuple(range(1, 11)),
    )

    decision = reduce_live_research_cycle_v2(
        LiveResearchCycleProgressV2(cycle_plan=cycle, completed_rounds=(snapshot,))
    )
    assert result.raw_document_count == 10
    assert snapshot.net_new_issuer_key_refs == snapshot.observed_issuer_key_refs
    assert snapshot.duplicate_issuer_key_refs == ()
    assert snapshot.issuer_verification_count == 5
    assert snapshot.source_verifier_planned_issuer_key_refs == ()
    assert decision.action is LiveResearchRoundActionV1.ITERATE
    assert decision.next_round_directive is not None
    next_plan = decision.next_round_directive.next_round_plan
    assert next_plan.round_number == 2
    assert next_plan.previous_round_result_ref == snapshot.batch_result_ref
    assert next_plan.previous_round_result_hash == snapshot.batch_result_hash
    assert next_plan.excluded_issuer_key_refs == snapshot.observed_issuer_key_refs
    assert next_plan.lineage == round_plan.lineage
    assert next_plan.proposal_agent_reexecution_count == 0


def test_all_prior_observed_issuers_are_excluded_before_pdf_fetch_and_no_new_stops() -> None:
    cycle = build_live_research_cycle_plan_v2(_planning_request())
    _, _, first = _execute_and_project(
        cycle,
        round_number=1,
        issuer_numbers=tuple(range(1, 11)),
    )
    fetch_calls: list[str] = []
    second_plan, second_result, second = _execute_and_project(
        cycle,
        round_number=2,
        issuer_numbers=tuple(range(1, 11)),
        previous_rounds=(first,),
        fetch_calls=fetch_calls,
    )

    decision = reduce_live_research_cycle_v2(
        LiveResearchCycleProgressV2(
            cycle_plan=cycle,
            completed_rounds=(first, second),
        )
    )
    assert second_plan.excluded_issuer_key_refs == first.observed_issuer_key_refs
    assert second_result.excluded_issuer_count == 10
    assert second_result.selected_issuer_count == 0
    assert second_result.source_fetch_provider_call_count == 0
    assert fetch_calls == []
    assert second.net_new_issuer_key_refs == ()
    assert second.duplicate_issuer_key_refs == first.observed_issuer_key_refs
    assert decision.action is LiveResearchRoundActionV1.STOP
    assert decision.reason_codes == ("NO_NET_NEW_ISSUERS",)
    assert decision.next_round_directive is None


def test_three_distinct_rounds_reach_exact_aggregate_ceilings_then_stop() -> None:
    cycle = build_live_research_cycle_plan_v2(_planning_request())
    snapshots = ()
    for round_number, start in enumerate((1, 11, 21), start=1):
        _, _, snapshot = _execute_and_project(
            cycle,
            round_number=round_number,
            issuer_numbers=tuple(range(start, start + 10)),
            previous_rounds=snapshots,
        )
        snapshots = (*snapshots, snapshot)
        decision = reduce_live_research_cycle_v2(
            LiveResearchCycleProgressV2(
                cycle_plan=cycle,
                completed_rounds=snapshots,
            )
        )

    assert len(snapshots[2].excluded_issuer_key_refs) == 20
    assert decision.action is LiveResearchRoundActionV1.STOP
    assert decision.reason_codes == ("MAX_ROUNDS_REACHED",)
    assert decision.search_call_count == 3
    assert decision.document_count == 30
    assert decision.issuer_verification_count == 15
    assert decision.official_pdf_fetch_count == 15
    assert decision.source_verifier_model_request_count == 0
    assert len(decision.seen_issuer_key_refs) == 30


def test_unsettled_round_is_inconclusive_and_never_emits_a_directive() -> None:
    cycle = build_live_research_cycle_plan_v2(_planning_request())
    round_plan = build_live_research_round_plan_v2(cycle, round_number=1)
    unsettled = build_live_research_unsettled_round_v2(
        round_plan,
        team_run_ref="team-run:round-1",
        claim_ref="official-round-claim:round-1",
        claim_hash=f"sha256:{'7' * 64}",
        settlement_state=LiveResearchRoundSettlementStateV2.UNKNOWN,
        reason_codes=("PROVIDER_OUTCOME_UNKNOWN",),
    )

    decision = reduce_live_research_cycle_v2(
        LiveResearchCycleProgressV2(
            cycle_plan=cycle,
            unsettled_round=unsettled,
        )
    )

    assert decision.action is LiveResearchRoundActionV1.INCONCLUSIVE
    assert decision.reason_codes == ("ROUND_NOT_TERMINAL", "ROUND_UNKNOWN")
    assert decision.next_round_directive is None


def test_next_round_is_not_released_without_full_worst_case_remaining_budget() -> None:
    cycle = build_live_research_cycle_plan_v2(_planning_request(max_documents_total=20))
    snapshots = ()
    for round_number, start in enumerate((1, 11), start=1):
        _, _, snapshot = _execute_and_project(
            cycle,
            round_number=round_number,
            issuer_numbers=tuple(range(start, start + 10)),
            previous_rounds=snapshots,
        )
        snapshots = (*snapshots, snapshot)

    decision = reduce_live_research_cycle_v2(
        LiveResearchCycleProgressV2(
            cycle_plan=cycle,
            completed_rounds=snapshots,
        )
    )
    assert decision.action is LiveResearchRoundActionV1.STOP
    assert decision.reason_codes == ("CYCLE_BUDGET_EXHAUSTED",)
    assert decision.next_round_directive is None


def test_round_plan_and_decision_hashes_reject_tampering() -> None:
    cycle = build_live_research_cycle_plan_v2(_planning_request())
    _, _, snapshot = _execute_and_project(
        cycle,
        round_number=1,
        issuer_numbers=tuple(range(1, 11)),
    )
    decision = reduce_live_research_cycle_v2(
        LiveResearchCycleProgressV2(cycle_plan=cycle, completed_rounds=(snapshot,))
    )
    payload = decision.model_dump(mode="python")
    payload["document_count"] = 9
    with pytest.raises(ValidationError, match="decision hash drifted"):
        decision.__class__.model_validate(payload)
