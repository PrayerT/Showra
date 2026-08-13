from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pydantic import TypeAdapter

from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
)
from growth_runtime.live_research_official_batch import (
    LiveResearchOfficialBatchExecutionRequestV2,
    LiveResearchOfficialIssuerFetchError,
    LiveResearchOfficialIssuerFetchRequestV2,
    execute_live_research_official_batch_v2,
)
from growth_runtime.live_research_official_canonical_sink import (
    OfficialCanonicalEvidenceSinkConflict,
    prepare_official_canonical_evidence_sink_v1,
    reconcile_official_canonical_evidence_sink_v1,
)
from growth_runtime.live_research_official_canonical_sink_contracts import (
    OfficialCanonicalCandidateGraphV1,
    OfficialCanonicalEvidenceSinkRequestV1,
    OfficialCanonicalObjectTypeV1,
    OfficialCanonicalPreIoGraphV1,
    OfficialCanonicalSinkStatusV1,
    OfficialCanonicalTargetStatusV1,
)
from growth_runtime.live_research_official_canonical_sink_django_port import (
    OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1,
    OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1,
    reconcile_pending_official_canonical_evidence_sink_readiness_v1,
    record_official_canonical_evidence_sink_readiness_v1,
)
from growth_runtime.pilot_official_evidence import PilotOfficialEvidenceBundleV1
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierPredicateEvidenceIndexV3,
    source_verifier_evidence_index_hash_v3,
)
from organizations.models import Organization, OrganizationStatus, OrganizationType
from providers.contracts import canonical_sha256
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureLookup,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

NOW = datetime(2026, 8, 11, 8, 0, tzinfo=UTC)
RECEIPT_KEY = b"official-canonical-sink-test-key"


def _hash(value: dict[str, object]) -> str:
    serialized = TypeAdapter(dict[str, object]).dump_python(value, mode="json")
    return canonical_payload_hash(serialized)


def _empty_evidence_index(
    fetch_request: LiveResearchOfficialIssuerFetchRequestV2,
) -> SourceVerifierEvidenceIndexV3:
    candidate_uuid = uuid5(
        NAMESPACE_URL,
        f"showra:canonical-sink:candidate:{fetch_request.selected_target.candidate_ref}",
    )
    search_uuid = uuid5(
        NAMESPACE_URL,
        f"showra:canonical-sink:search:{fetch_request.selected_target.candidate_ref}",
    )
    candidate_ref = f"search-candidate-observation:{candidate_uuid}"
    search_run_ref = f"search-run:{search_uuid}"
    evidence_index_ref = f"source-verifier-evidence-index:{candidate_uuid}"
    source_policy_set_ref = "source-policy-set:official-canonical-sink-test"
    source_policy_set_hash = "4" * 64
    predicate_evidence = tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=SourceVerifierEvidenceStatusV3.UNKNOWN,
            evidence=(),
            reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    reason_codes = ("EVIDENCE_INDEX_READY",)
    evidence_index_hash = source_verifier_evidence_index_hash_v3(
        organization_id=fetch_request.organization_id,
        candidate_observation_ref=candidate_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )
    return SourceVerifierEvidenceIndexV3(
        organization_id=fetch_request.organization_id,
        candidate_observation_ref=candidate_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=evidence_index_hash,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )


def _evidence_bundle(
    fetch_request: LiveResearchOfficialIssuerFetchRequestV2,
) -> PilotOfficialEvidenceBundleV1:
    target = fetch_request.selected_target
    suffix = canonical_sha256(target.candidate_ref)[7:]
    return PilotOfficialEvidenceBundleV1(
        discovery_candidate_ref=target.candidate_ref,
        candidate_name_hint=target.issuer_name_hint,
        candidate_name_hint_kind="ISSUER_NAME_HINT",
        exact_source_uri=target.official_pdf_url,
        provider_id="official-public-document-v2",
        provider_version="v2",
        provider_config_hash=f"sha256:{suffix}",
        authorization_policy_fingerprint=f"sha256:{'5' * 64}",
        provider_receipt_payload_hash=f"sha256:{'6' * 64}",
        provider_receipt_hmac=f"hmac-sha256:{'7' * 64}",
        receipt_scope="ADAPTER_FETCH_AND_PROVENANCE_ONLY",
        receipt_key_id="official-canonical-sink-test-key",
        receipt_key_version="v1",
        receipt_key_scope="CONFIGURED_DURABLE",
        receipt_durable=True,
        source_snapshot_hash=f"sha256:{'8' * 64}",
        source_content_hash=f"sha256:{'9' * 64}",
        captured_at=NOW.isoformat(),
        receipt_verified_at=NOW.isoformat(),
        response_bytes=128,
        page_count=1,
        projected_page_count=1,
        projection_parser_version="official-canonical-sink-test-parser-v1",
        projection_truncated=False,
        evidence_index=_empty_evidence_index(fetch_request),
        citations=(),
    )


def _batch_result(
    *,
    organization_ref: str = "organization:official-canonical-sink-test",
    team_run_ref: str = "team-run:official-canonical-sink-test",
    fetch_state: str = "SUCCEEDED",
    excluded_issuer_key_refs: tuple[str, ...] = (),
):
    request = OfficialDisclosureDiscoveryRequestV1(
        query_terms=("园艺工具", "采购原材料"),
        date_from=date(2025, 1, 1),
        date_to=NOW.date(),
        max_results=10,
    )
    batch_request = LiveResearchOfficialBatchExecutionRequestV2(
        organization_id=organization_ref,
        team_run_id=team_run_ref,
        query_plan_ref="account-query-plan:official-canonical-sink-test",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref="agent-artifact:official-canonical-sink-test",
        query_plan_artifact_hash="2" * 64,
        variant_id="query-variant:official-canonical-sink-test",
        allowed_regions=("CN",),
        discovery_request=request,
        discovery_document_limit=10,
        max_issuer_verifications=5,
        max_source_fetches=5,
        source_fetch_authority_ref="official-source-fetch-authority:canonical-sink-test",
        source_fetch_authority_hash=f"sha256:{'3' * 64}",
        excluded_issuer_key_refs=excluded_issuer_key_refs,
    )
    announcement_id = "1225000001"
    payload = {
        "totalRecordNum": 1,
        "announcements": [
            {
                "secCode": "600001",
                "secName": "园艺制造一号",
                "orgId": "9900000001",
                "announcementId": announcement_id,
                "shortTitle": "2025年年度报告",
                "announcementTime": int(NOW.timestamp() * 1000),
                "adjunctUrl": f"finalpage/2026-08-11/{announcement_id}.PDF",
                "adjunctType": "PDF",
            }
        ],
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=json.dumps(payload, ensure_ascii=False).encode(),
        )

    provider = OfficialDisclosureLookup(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="official-canonical-sink-test-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )

    def fetch(fetch_request: LiveResearchOfficialIssuerFetchRequestV2):
        if fetch_state == "FAILED":
            raise LiveResearchOfficialIssuerFetchError(
                "OFFICIAL_ISSUER_FETCH_FAILED",
                "deterministic test failure",
            )
        return _evidence_bundle(fetch_request)

    with provider:
        return execute_live_research_official_batch_v2(
            batch_request,
            lookup=provider.discover,
            verify_discovery_receipt=provider.verify_discovery_receipt,
            fetch=fetch,
        )


def _batch_receipt(result) -> LiveResearchDiscoveryRoundBatchReceiptV2:
    body = {
        "schema_version": "showra.growth.live-research-discovery-round-batch-receipt.v2",
        "organization_id": result.request.organization_id,
        "team_run_id": result.request.team_run_id,
        "research_cycle_ref": "official-research-cycle:canonical-sink-test",
        "round_number": 1,
        "batch_result_ref": f"official-batch-result:{result.result_hash[7:39]}",
        "batch_result_hash": result.result_hash,
        "batch_result": result,
        "source_verifier_plans": (),
        "search_provider_call_count": 1,
        "proposal_model_request_count": 0,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }
    digest = canonical_sha256(body)
    return LiveResearchDiscoveryRoundBatchReceiptV2(
        **body,
        receipt_ref=f"discovery-round-batch-receipt:{digest[7:39]}",
        receipt_hash=digest,
    )


def _sink_request(
    batch: LiveResearchDiscoveryRoundBatchReceiptV2,
    *,
    graph: OfficialCanonicalPreIoGraphV1 | None = None,
) -> OfficialCanonicalEvidenceSinkRequestV1:
    return OfficialCanonicalEvidenceSinkRequestV1(
        idempotency_key=f"canonical-sink-test:{batch.batch_result_hash[7:23]}",
        batch_receipt=batch,
        existing_canonical_graph=graph,
    )


def _canonical_graph(
    batch: LiveResearchDiscoveryRoundBatchReceiptV2,
) -> OfficialCanonicalPreIoGraphV1:
    result = batch.batch_result
    terminal_by_issuer = {
        item.issuer_key.issuer_key_ref: item for item in result.issuer_terminal_results
    }
    candidates: list[OfficialCanonicalCandidateGraphV1] = []
    for index, issuer in enumerate(result.issuer_groups, start=1):
        terminal = terminal_by_issuer.get(issuer.issuer_key.issuer_key_ref)
        if terminal is None:
            candidates.append(
                OfficialCanonicalCandidateGraphV1(
                    issuer_key_ref=issuer.issuer_key.issuer_key_ref,
                    search_candidate_observation_ref=(
                        f"search-candidate-observation:{uuid5(NAMESPACE_URL, f'candidate:{index}')}"
                    ),
                    fetch_state="NOT_SELECTED",
                )
            )
            continue
        succeeded = terminal.official_evidence is not None
        candidates.append(
            OfficialCanonicalCandidateGraphV1(
                issuer_key_ref=issuer.issuer_key.issuer_key_ref,
                search_candidate_observation_ref=(
                    f"search-candidate-observation:{uuid5(NAMESPACE_URL, f'candidate:{index}')}"
                ),
                official_fetch_operation_ref=terminal.terminal_fetch_claim.operation_ref,
                source_fetch_attempt_ref=(
                    f"source-fetch-attempt:{uuid5(NAMESPACE_URL, f'fetch:{index}')}"
                ),
                source_evidence_snapshot_ref=(
                    f"source-evidence-snapshot:{uuid5(NAMESPACE_URL, f'evidence:{index}')}"
                    if succeeded
                    else None
                ),
                source_content_hash=(
                    terminal.official_evidence.source_content_hash.removeprefix("sha256:")
                    if succeeded and terminal.official_evidence is not None
                    else None
                ),
                fetch_state=terminal.terminal_fetch_claim.state.value,
                fetch_receipt_verified=succeeded,
            )
        )
    body = {
        "schema_version": "showra.growth.official-canonical-pre-io-graph.v1",
        "organization_id": batch.organization_id,
        "team_run_id": batch.team_run_id,
        "projection_source": "GROWTH_POSTGRESQL_CANONICAL_LEDGER",
        "operations_claimed_before_io": True,
        "live_shadow_study_ref": f"live-shadow-study:{uuid4()}",
        "search_run_ref": f"search-run:{uuid4()}",
        "search_attempt_ref": f"search-attempt:{uuid4()}",
        "search_page_receipt_ref": f"search-page-receipt:{uuid4()}",
        "candidates": tuple(candidates),
    }
    digest = _hash(body)
    return OfficialCanonicalPreIoGraphV1(
        **body,
        graph_ref=f"official-canonical-pre-io-graph:{digest[:32]}",
        graph_hash=digest,
    )


def test_missing_pre_io_graph_is_hash_bound_blocked_and_zero_write() -> None:
    batch = _batch_receipt(_batch_result())
    request = _sink_request(batch)

    receipt = prepare_official_canonical_evidence_sink_v1(request)

    assert receipt.status is OfficialCanonicalSinkStatusV1.BLOCKED
    assert {
        "CANONICAL_PRE_IO_GRAPH_MISSING",
        "RETROACTIVE_CANONICAL_OPERATION_MATERIALIZATION_FORBIDDEN",
        "OFFICIAL_RECEIPT_PROVENANCE_ONLY",
        "OFFICIAL_ISSUER_IDENTITY_UNVERIFIED",
        "OFFICIAL_ISSUER_REGION_UNKNOWN",
    }.issubset(receipt.reason_codes)
    assert tuple(item.object_type for item in receipt.target_plans) == tuple(
        OfficialCanonicalObjectTypeV1
    )
    assert receipt.target_plans[4].status is OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
    assert receipt.target_plans[5].status is OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
    assert (
        receipt.retrospective_operation_materialization_count,
        receipt.search_run_write_count,
        receipt.search_candidate_observation_write_count,
        receipt.source_fetch_attempt_write_count,
        receipt.source_evidence_snapshot_write_count,
        receipt.legal_entity_identity_write_count,
        receipt.buyer_signal_observation_write_count,
        receipt.shadow_qualification_decision_write_count,
        receipt.journey_write_count,
        receipt.provider_call_count,
        receipt.model_request_count,
        receipt.provider_send_count,
        receipt.customer_side_effect_count,
        receipt.external_write_count,
    ) == (0,) * 14
    assert prepare_official_canonical_evidence_sink_v1(request) == receipt
    assert reconcile_official_canonical_evidence_sink_v1(receipt, request) is receipt


def test_existing_graph_with_only_not_selected_fetches_prepares_without_empty_existing_refs() -> (
    None
):
    first = _batch_result()
    issuer_key = first.issuer_groups[0].issuer_key.issuer_key_ref
    batch = _batch_receipt(_batch_result(excluded_issuer_key_refs=(issuer_key,)))
    graph = _canonical_graph(batch)

    receipt = prepare_official_canonical_evidence_sink_v1(_sink_request(batch, graph=graph))

    assert receipt.status is OfficialCanonicalSinkStatusV1.PREPARED_FOR_DB_REVALIDATION
    fetch_plan = receipt.target_plans[2]
    snapshot_plan = receipt.target_plans[3]
    assert fetch_plan.status is OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
    assert fetch_plan.existing_refs == ()
    assert fetch_plan.reason_codes == ("NO_SELECTED_OFFICIAL_FETCH",)
    assert snapshot_plan.status is OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
    assert snapshot_plan.existing_refs == ()
    assert "NO_SUCCESSFUL_OFFICIAL_FETCH" in snapshot_plan.reason_codes
    assert receipt.legal_entity_identity_write_count == 0
    assert receipt.buyer_signal_observation_write_count == 0


def test_existing_graph_with_failed_fetch_has_attempt_but_no_snapshot_or_identity() -> None:
    batch = _batch_receipt(_batch_result(fetch_state="FAILED"))
    graph = _canonical_graph(batch)

    receipt = prepare_official_canonical_evidence_sink_v1(_sink_request(batch, graph=graph))

    assert receipt.status is OfficialCanonicalSinkStatusV1.PREPARED_FOR_DB_REVALIDATION
    assert (
        receipt.target_plans[2].status
        is OfficialCanonicalTargetStatusV1.EXISTING_DB_REVALIDATION_REQUIRED
    )
    assert len(receipt.target_plans[2].existing_refs) == 1
    assert receipt.target_plans[3].status is OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
    assert receipt.target_plans[3].existing_refs == ()
    assert receipt.target_plans[4].status is OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN
    assert receipt.target_plans[5].status is OfficialCanonicalTargetStatusV1.SKIPPED_UNKNOWN


def test_reconcile_rejects_idempotency_key_reuse_with_new_batch() -> None:
    first = _sink_request(_batch_receipt(_batch_result()))
    stored = prepare_official_canonical_evidence_sink_v1(first)
    second_batch = _batch_receipt(_batch_result(fetch_state="FAILED"))
    changed = OfficialCanonicalEvidenceSinkRequestV1(
        idempotency_key=first.idempotency_key,
        batch_receipt=second_batch,
    )

    with pytest.raises(
        OfficialCanonicalEvidenceSinkConflict,
        match="OFFICIAL_CANONICAL_SINK_IDEMPOTENCY_CONFLICT",
    ):
        reconcile_official_canonical_evidence_sink_v1(stored, changed)


def _team_run_with_usage(
    batch: LiveResearchDiscoveryRoundBatchReceiptV2,
    *,
    slug: str,
    poison: bool = False,
) -> TeamRun:
    organization_id = UUID(batch.organization_id.removeprefix("organization:"))
    team_run_id = UUID(batch.team_run_id.removeprefix("team-run:"))
    organization = Organization.objects.create(
        id=organization_id,
        name=slug,
        slug=slug,
        type=OrganizationType.SUPPLIER,
        status=OrganizationStatus.ACTIVE,
    )
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.ACTIVE,
        agent_roster_version=COMPANY_GROWTH_ROSTER_VERSION_V2,
    )
    now = timezone.now()
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.LIVE,
        portfolio_scope={"research_only": True, "customer_side_effects": False},
        allowed_product_ids=[str(uuid4())],
        excluded_product_ids=[],
        allowed_regions=["CN-JS"],
        blocked_regions=[],
        blocked_industries=[],
        allowed_account_types=["OEM"],
        allowed_channels=[],
        daily_delivery_limit=0,
        total_budget="100.00",
        budget_period="RESEARCH_ONLY",
        max_followups=0,
        allowed_claim_policy={"outbound_claims": False},
        handoff_rules={"customer_contact": "BLOCK"},
        allow_auto_create_experiment=False,
        allow_auto_promote=False,
        max_active_experiments=0,
        max_active_programs=0,
        experiment_budget_cap="0.00",
        program_budget_cap="0.00",
        effective_from=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=7),
        status=MandateStatus.ACTIVE,
        version=1,
    )
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        activation_epoch=1,
        scenario_version=None,
        scenario_content_hash="",
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-live-shadow-v1",
        task_queue="showra-growth-live-research-team-v2",
        workflow_id=f"live-research-supervisor:{team.id}:epoch:1",
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.RUNNING,
    )
    usage = {
        "live_research_initial_round_batch_v2": (
            {"schema_version": "poison"} if poison else batch.model_dump(mode="json")
        )
    }
    return TeamRun.objects.create(
        id=team_run_id,
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=mandate,
        mandate_version=mandate.version,
        status=TeamRunStatus.RUNNING,
        child_workflow_id=f"live-research-team:{team_run_id}",
        usage=usage,
        deadline_at=now + timedelta(minutes=10),
        started_at=now,
    )


@pytest.mark.django_db
def test_django_port_persists_idempotent_blocked_readiness_without_canonical_writes() -> None:
    organization_id = uuid4()
    team_run_id = uuid4()
    batch = _batch_receipt(
        _batch_result(
            organization_ref=f"organization:{organization_id}",
            team_run_ref=f"team-run:{team_run_id}",
        )
    )
    team_run = _team_run_with_usage(batch, slug="canonical-sink-persist")

    first = record_official_canonical_evidence_sink_readiness_v1(
        organization_id=organization_id,
        team_run_id=team_run_id,
    )
    second = record_official_canonical_evidence_sink_readiness_v1(
        organization_id=organization_id,
        team_run_id=team_run_id,
    )

    assert second == first
    assert first.preparation_receipt.status is OfficialCanonicalSinkStatusV1.BLOCKED
    team_run.refresh_from_db()
    assert OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1 in team_run.usage
    assert (
        TeamRun.objects.get(id=team_run_id).usage[OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1][
            "canonical_write_count"
        ]
        == 0
    )


@pytest.mark.django_db
def test_reconciler_poison_does_not_starve_limit_plus_one_valid_run() -> None:
    poison_org = uuid4()
    poison_run = uuid4()
    poison_batch = _batch_receipt(
        _batch_result(
            organization_ref=f"organization:{poison_org}",
            team_run_ref=f"team-run:{poison_run}",
        )
    )
    poison = _team_run_with_usage(poison_batch, slug="canonical-sink-poison", poison=True)
    valid_org = uuid4()
    valid_run = uuid4()
    valid_batch = _batch_receipt(
        _batch_result(
            organization_ref=f"organization:{valid_org}",
            team_run_ref=f"team-run:{valid_run}",
        )
    )
    valid = _team_run_with_usage(valid_batch, slug="canonical-sink-valid")
    TeamRun.objects.filter(id=poison.id).update(created_at=timezone.now() - timedelta(days=1))

    result = reconcile_pending_official_canonical_evidence_sink_readiness_v1(limit=1)

    poison.refresh_from_db()
    valid.refresh_from_db()
    assert result["failed_count"] == 1
    assert result["recorded_count"] == 1
    assert OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1 in poison.usage
    assert poison.usage[OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1]["attempt_count"] == 1
    assert OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1 in valid.usage
    assert result["canonical_write_count"] == 0
    assert result["qualification_grant_count"] == 0
    assert result["journey_write_count"] == 0


@pytest.mark.django_db
def test_reconciler_database_bounds_multitenant_long_queue_and_rotates_poison() -> None:
    poison_runs: list[TeamRun] = []
    valid_runs: list[TeamRun] = []
    for index in range(10):
        organization_id = uuid4()
        team_run_id = uuid4()
        batch = _batch_receipt(
            _batch_result(
                organization_ref=f"organization:{organization_id}",
                team_run_ref=f"team-run:{team_run_id}",
            )
        )
        is_poison = index < 4
        team_run = _team_run_with_usage(
            batch,
            slug=f"canonical-sink-bounded-{index}",
            poison=is_poison,
        )
        (poison_runs if is_poison else valid_runs).append(team_run)
    TeamRun.objects.filter(id__in=[item.id for item in poison_runs]).update(
        created_at=timezone.now() - timedelta(days=1)
    )

    with CaptureQueriesContext(connection) as captured:
        first = reconcile_pending_official_canonical_evidence_sink_readiness_v1(limit=1)

    candidate_queries = [
        item["sql"]
        for item in captured.captured_queries
        if "canonical_sink_attempt_count" in item["sql"] and "ORDER BY" in item["sql"]
    ]
    assert first["candidate_count"] == 4
    assert first["recorded_count"] == 0
    assert first["failed_count"] == 4
    assert len(candidate_queries) == 1
    assert "LIMIT 4" in candidate_queries[0]
    assert OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1 not in {
        key
        for team_run in TeamRun.objects.filter(id__in=[item.id for item in valid_runs])
        for key in team_run.usage
    }

    second = reconcile_pending_official_canonical_evidence_sink_readiness_v1(limit=1)

    assert second["candidate_count"] == 4
    assert second["recorded_count"] == 1
    assert second["failed_count"] == 0
    assert (
        TeamRun.objects.filter(
            id__in=[item.id for item in valid_runs],
            usage__has_key=OFFICIAL_CANONICAL_SINK_LEDGER_USAGE_KEY_V1,
        ).count()
        == 1
    )
    for poison in TeamRun.objects.filter(id__in=[item.id for item in poison_runs]):
        assert poison.usage[OFFICIAL_CANONICAL_SINK_ATTEMPT_USAGE_KEY_V1]["attempt_count"] == 1
