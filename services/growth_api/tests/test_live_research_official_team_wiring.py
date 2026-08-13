from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.test.utils import CaptureQueriesContext

from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    QueryPlanRiskDecisionV2,
    QueryPlanRiskReviewV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_exact_search_contracts import (
    LiveResearchExactSearchPreparationLedgerEntryV1,
)
from growth_runtime.live_research_exact_search_preparation import (
    prepare_live_research_exact_search_v1,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_research_official_document_scope_v1,
    build_official_public_document_fetch_authority_v1,
    validate_live_research_official_document_scope_v1,
)
from growth_runtime.live_research_official_search import (
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_SCHEMA_V1,
    LiveResearchOfficialExecutionAdmissionV1,
    LiveResearchOfficialSearchExecutionRequestV1,
    LiveResearchOfficialSearchExecutionResultV1,
    _selected_official_variant,
    build_live_research_official_source_fetch_authority_v1,
)
from growth_runtime.live_research_product_truth_contracts import (
    LiveResearchCatalogCallCountsV1,
    LiveResearchProductTruthAssessmentReceiptV1,
    LiveResearchProductTruthExcludedCountsV1,
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthStatusCountsV1,
)
from growth_runtime.live_research_team_agents import (
    LiveResearchSearchStageRequestV2,
)
from growth_runtime.live_research_team_contracts import (
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTimelineV1,
)
from growth_runtime.live_research_team_django_port import (
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
    DjangoPostgresLiveResearchTeamRuntimePortV1,
    LiveResearchTeamPersistenceConflict,
    _deterministic_query_plan_gate,
    _PreparedOfficialSearchV1,
    _timeline_entries,
)
from growth_runtime.live_research_team_workflows import (
    LIVE_RESEARCH_SEARCH_ACTIVITY_RETRY_POLICY_V2,
)
from growth_runtime.pilot_account_discovery import (
    PilotOfficialDisclosureDiscoveryBatch,
    PilotOfficialEvidenceTarget,
)
from growth_runtime.pilot_official_evidence import (
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierAgentInputV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierProposalStatusV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierRunInputV3,
    SourceVerifierSemanticDecisionSetV3,
    SourceVerifierSemanticPredicateDecisionV3,
    materialize_source_verification_artifact_v3,
    source_verifier_agent_evidence_index_v3,
)
from growth_runtime.source_verifier_team_run_port import (
    DjangoTeamRunEvidenceSourceVerifierRuntimePortV3,
)
from growth_runtime.source_verifier_workflows import SOURCE_VERIFIER_ALLOWED_REASON_CODES_V3
from journeys.models import DeliveryAttempt, ProspectJourney
from market_research.models import SearchRun, ShadowQualificationDecision
from providers.contracts import canonical_sha256
from team_runtime.models import (
    AgentArtifact,
    ArtifactApplication,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
)
from tests.test_live_research_exact_search_django_persistence import (
    _ready_exact_search_graph,
    _search_request,
)
from tests.test_live_research_exact_search_preparation import _request as _exact_request
from tests.test_live_research_team_django_port import (
    _AdmissionPolicy,
    _disposition_request,
    _graph,
    _lineage_for,
    _role_key,
    _seed_completed_role,
    _SubjectResolver,
)
from tests.test_pilot_official_evidence import OFFICIAL_URL, _pdf, _provider

pytestmark = pytest.mark.django_db


def _official_query_plan(run_input) -> AccountDiscoveryQueryPlanV2:
    variant = AccountDiscoveryQueryVariantV2(
        variant_id="query-variant:official-buyer-evidence",
        intent_code="OFFICIAL_BUYER_EVIDENCE_DISCOVERY",
        product_terms=("inner and outer rotors",),
        application_terms=("oil pump",),
        direct_account_role_terms=("OEM",),
        negative_terms=("trading company",),
        regions=("CN-JS",),
        language="zh-CN",
        source_types=("REGULATORY_DISCLOSURE",),
        max_pages=1,
        max_calls=1,
        max_cost_micros=0,
        cursor_strategy="FIRST_PAGE_ONLY",
        evidence_goal_codes=("DIRECT_ACCOUNT_ROLE", "MAKE_OR_BUY"),
        stop_condition_codes=("REQUIRED_BUYER_EVIDENCE_FOUND",),
    )
    return AccountDiscoveryQueryPlanV2(
        lineage=_lineage_for(run_input, ordinal=4),
        plan_ref="account-query-plan:official-buyer-evidence",
        selected_hypothesis_ref=run_input.subject_ref,
        selected_hypothesis_hash=run_input.subject_content_hash,
        product_snapshot_ref="growth-product-snapshot:official-buyer-evidence",
        product_snapshot_hash="4" * 64,
        allowed_regions=("CN-JS",),
        allowed_account_types=("OEM",),
        variants=(variant,),
        total_max_pages=1,
        total_max_calls=1,
        total_max_cost_micros=0,
        deduplication_key_version="official-buyer-dedup-v1",
        expected_unknown_codes=(
            "LEGAL_ENTITY_IDENTITY_UNKNOWN",
            "CANDIDATE_REGION_SCOPE_UNKNOWN",
        ),
    )


def _target(plan: AccountDiscoveryQueryPlanV2, artifact_ref: str) -> PilotOfficialEvidenceTarget:
    locator_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-locator.v1",
            "source_uri": OFFICIAL_URL,
        }
    )
    plan_hash = canonical_live_research_agent_hash(plan)
    return PilotOfficialEvidenceTarget(
        candidate_ref=f"cninfocandidate:{'a' * 64}",
        legal_name_hint=None,
        issuer_name_hint="Test Buyer Corporation",
        source_uri=OFFICIAL_URL,
        source_host="static.cninfo.com.cn",
        source_document_hash=f"sha256:{'4' * 64}",
        source_locator_hash=locator_hash,
        discovery_provider_id="cninfo-official-disclosure-lookup-v1",
        discovery_provider_kind="OFFICIAL_DISCLOSURE_SEARCH",
        discovery_provider_version="cninfo-query-first-official-pdf-fetch-v1",
        discovery_query_hash=f"sha256:{'6' * 64}",
        discovery_receipt_ref="cninfo-discovery-receipt:focused",
        discovery_receipt_hash=f"sha256:{'7' * 64}",
        discovery_result_set_hash=f"sha256:{'8' * 64}",
        discovery_prompt_hash=f"sha256:{'9' * 64}",
        discovery_query_plan_ref=plan.plan_ref,
        discovery_query_plan_hash=plan_hash,
        discovery_query_plan_artifact_ref=artifact_ref,
        discovery_query_plan_artifact_hash=plan_hash,
        discovery_variant_id=plan.variants[0].variant_id,
        discovery_source_ref="cninfo-discovery-target:focused",
    )


class _NoEvidenceOfficialExecutor:
    receipt_key_version = "v1"
    receipt_key_sha256 = f"sha256:{'a' * 64}"

    def __init__(self) -> None:
        self.call_count = 0

    def execute(
        self,
        request: LiveResearchOfficialSearchExecutionRequestV1,
    ) -> LiveResearchOfficialSearchExecutionResultV1:
        self.call_count += 1
        variant = _selected_official_variant(request.query_plan)
        assert variant is not None
        discovery = PilotOfficialDisclosureDiscoveryBatch(
            query_plan_ref=request.query_plan.plan_ref,
            query_plan_hash=canonical_live_research_agent_hash(request.query_plan),
            query_plan_artifact_ref=request.query_plan_artifact_ref,
            query_plan_artifact_hash=request.query_plan_artifact_hash,
            variant_id=variant.variant_id,
            query_terms=(variant.product_terms[0], variant.application_terms[0]),
            disclosure_result_hash=f"sha256:{'1' * 64}",
            disclosure_receipt_ref="cninfo-discovery-receipt:no-evidence",
            disclosure_receipt_hash=f"sha256:{'2' * 64}",
            upstream_total_record_count=0,
            returned_announcement_count=0,
            targets=(),
            official_document_target_count=0,
            unique_issuer_name_hint_count=0,
        )
        payload = {
            "schema_version": "showra.growth.live-research-official-search-result.v1",
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "execution_provider_version": "cninfo-query-first-official-pdf-fetch-v1",
            "query_plan_ref": request.query_plan.plan_ref,
            "query_plan_hash": canonical_live_research_agent_hash(request.query_plan),
            "query_plan_artifact_ref": request.query_plan_artifact_ref,
            "query_plan_artifact_hash": request.query_plan_artifact_hash,
            "mandate_official_document_fetch_authority_ref": (
                request.source_fetch_authority.mandate_authority_ref
            ),
            "mandate_official_document_fetch_authority_hash": (
                request.source_fetch_authority.mandate_authority_hash
            ),
            "mandate_official_research_cycle_authority_ref": (
                request.official_research_cycle_authority.authority_ref
                if request.official_research_cycle_authority is not None
                else None
            ),
            "mandate_official_research_cycle_authority_hash": (
                request.official_research_cycle_authority_hash
            ),
            "source_fetch_authority_ref": request.source_fetch_authority.authority_ref,
            "source_fetch_authority_hash": request.source_fetch_authority.authority_hash,
            "variant_id": variant.variant_id,
            "frozen_regions": request.allowed_regions,
            "candidate_region_scope_status": "UNKNOWN",
            "candidate_identity_status": "UNVERIFIED",
            "discovery": discovery,
            "selected_target": None,
            "official_evidence": None,
            "verified_evidence_bundles": (),
            "discovery_provider_call_count": 1,
            "source_fetch_attempt_count": 0,
            "source_fetch_verified_document_count": 0,
            "selected_target_rank": None,
            "attempted_target_count": 0,
            "target_failure_codes": (),
            "research_provider_call_count": 1,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
        return LiveResearchOfficialSearchExecutionResultV1(
            **payload,
            result_hash=canonical_sha256(payload).removeprefix("sha256:"),
        )


def _product_truth_receipt(run_input, *, authority, mandate_hash: str):
    return LiveResearchProductTruthReceiptV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        requesting_team_run_ref=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=mandate_hash,
        official_public_document_fetch_authority=authority,
        official_public_document_fetch_authority_hash=authority.content_hash,
        effective_operator_ref="user:official-team-wiring",
        operator_authorization="MANDATE_ACTIVATOR",
        materialization_team_run_ref="team-run:official-product-truth",
        portfolio_snapshot_ref="portfolio-snapshot:official-product-truth",
        portfolio_snapshot_hash=f"sha256:{'a' * 64}",
        assessments=(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref="product-promotion-assessment:official-product-truth",
                content_hash=f"sha256:{'b' * 64}",
                status="READY",
            ),
        ),
        status_counts=LiveResearchProductTruthStatusCountsV1(
            ready=1,
            not_ready=0,
            review_required=0,
        ),
        excluded_counts=LiveResearchProductTruthExcludedCountsV1(
            not_ready=0,
            review_required=0,
        ),
        ready_product_count=1,
        catalog_product_count=1,
        catalog_calls=LiveResearchCatalogCallCountsV1(
            fetch_portfolio_page=1,
            fetch_product_snapshot=1,
            fetch_product_evidence=0,
            fetch_product_event_page=0,
            total=2,
        ),
        portfolio_admitted=True,
        reason_codes=("LIVE_PRODUCT_TRUTH_READY",),
    )


def test_selected_official_variant_prefers_the_agent_owned_buyer_evidence_intent() -> None:
    _, _, _, subject, run_input = _graph(slug="official-variant-selection")
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(first_role_runs=True),
    )
    async_to_sync(port.admit_run)(run_input)
    plan = _official_query_plan(run_input)

    assert _selected_official_variant(plan) == plan.variants[0]
    mandate_authority = build_official_public_document_fetch_authority_v1()
    authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=mandate_authority,
        mandate_authority_hash=mandate_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{'a' * 64}",
    )
    request = LiveResearchOfficialSearchExecutionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan=plan,
        query_plan_artifact_ref="agent-artifact:query-plan",
        query_plan_artifact_hash=canonical_live_research_agent_hash(plan),
        date_from=datetime(2024, 8, 10, tzinfo=UTC).date(),
        date_to=datetime(2026, 8, 10, tzinfo=UTC).date(),
        allowed_regions=("CN-JS",),
        official_public_document_fetch_authority=mandate_authority,
        official_public_document_fetch_authority_hash=mandate_authority.content_hash,
        source_fetch_authority=authority,
    )
    assert request.source_fetch_authority.max_fetch_attempts == 6


def test_official_network_activity_and_pre_io_claim_are_one_shot() -> None:
    _, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "official-network-one-shot",
        official_executor_enabled=True,
    )
    executor = _NoEvidenceOfficialExecutor()
    port._official_search_executor = executor
    request = _search_request(run_input, query_plan, risk_review, artifacts)

    first = async_to_sync(port.execute_search_stage)(request)
    second = async_to_sync(port.execute_search_stage)(request)

    assert first == second
    assert first.admitted is True
    assert executor.call_count == 1
    assert LIVE_RESEARCH_SEARCH_ACTIVITY_RETRY_POLICY_V2.maximum_attempts == 1
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    attempts = run.usage[LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1]
    assert len(attempts) == 1
    assert attempts[0]["receipt"]["state"] == "BEGUN"


def test_post_io_pre_commit_failure_cannot_repeat_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "official-network-ambiguous-commit",
        official_executor_enabled=True,
    )
    executor = _NoEvidenceOfficialExecutor()
    port._official_search_executor = executor
    request = _search_request(run_input, query_plan, risk_review, artifacts)

    def _lose_result(*_args, **_kwargs):
        raise RuntimeError("simulated post-I/O pre-commit worker loss")

    monkeypatch.setattr(port, "_commit_official_search_stage", _lose_result)
    with pytest.raises(RuntimeError, match="post-I/O pre-commit"):
        async_to_sync(port.execute_search_stage)(request)
    assert executor.call_count == 1

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_ALREADY_BEGUN",
    ):
        async_to_sync(port.execute_search_stage)(request)
    assert executor.call_count == 1


def test_official_team_ledger_runs_source_verifier_proposal_and_stays_noop_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization, mandate, binding, subject, run_input = _graph(slug="official-team-ledger-v3")
    binding.observed_state = "STARTING"
    binding.save(update_fields=["observed_state", "updated_at"])
    mandate.total_budget = "0.00"
    mandate.portfolio_scope = build_live_research_official_document_scope_v1()
    mandate.save(update_fields=["total_budget", "portfolio_scope", "updated_at"])
    mandate_authority = validate_live_research_official_document_scope_v1(mandate.portfolio_scope)
    current_mandate_hash = mandate_content_hash(mandate)
    product_truth = _product_truth_receipt(
        run_input,
        authority=mandate_authority,
        mandate_hash=current_mandate_hash,
    )
    run_input = run_input.model_copy(
        update={
            "mandate_content_hash": current_mandate_hash,
            "official_public_document_fetch_authority": mandate_authority,
            "official_public_document_fetch_authority_hash": (mandate_authority.content_hash),
            "product_truth_receipt": product_truth,
        }
    )
    # ProductTruth persistence itself is covered by the production-prepare
    # tests above; this focused downstream bridge uses a typed frozen receipt.
    monkeypatch.setattr(
        "growth_runtime.live_research_team_django_port._assert_persisted_product_truth_receipt",
        lambda **_kwargs: None,
    )
    parent_port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(
            run_roles=set(
                (
                    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                    LiveResearchTeamRoleV1.MARKET_RESEARCHER,
                    LiveResearchTeamRoleV1.GROWTH_LEAD,
                    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                    LiveResearchTeamRoleV1.RISK_REVIEWER,
                    LiveResearchTeamRoleV1.SOURCE_VERIFIER,
                )
            )
        ),
    )
    team_admission = async_to_sync(parent_port.admit_run)(run_input)
    for ordinal in range(1, 4):
        _seed_completed_role(
            run_input,
            subject,
            ordinal=ordinal,
            payload={"schema_version": f"focused.role-{ordinal}.v1", "value": "safe"},
        )
    plan = _official_query_plan(run_input)
    query_artifact_ref, _ = _seed_completed_role(
        run_input,
        subject,
        ordinal=4,
        payload=plan,
        artifact_type="ACCOUNT_DISCOVERY_QUERY_PLAN",
    )
    risk = QueryPlanRiskReviewV2(
        lineage=_lineage_for(run_input, ordinal=5),
        query_plan_ref=plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(plan),
        decision=QueryPlanRiskDecisionV2.ALLOW,
        reviewed_variant_ids=(plan.variants[0].variant_id,),
        reason_codes=("QUERY_PLAN_DETERMINISTIC_GATE_ALLOW",),
    )
    risk_artifact_ref, _ = _seed_completed_role(
        run_input,
        subject,
        ordinal=5,
        payload=risk,
        artifact_type="QUERY_PLAN_RISK_REVIEW",
    )
    assert (
        _deterministic_query_plan_gate(
            plan=plan,
            mandate=mandate,
            run_input=run_input,
        ).decision
        == QueryPlanRiskDecisionV2.ALLOW
    )
    paid_variant = plan.variants[0].model_copy(update={"max_cost_micros": 1})
    paid_plan = plan.model_copy(update={"variants": (paid_variant,), "total_max_cost_micros": 1})
    paid_plan = AccountDiscoveryQueryPlanV2.model_validate(paid_plan.model_dump(mode="json"))
    assert (
        _deterministic_query_plan_gate(
            plan=paid_plan,
            mandate=mandate,
            run_input=run_input,
        ).decision
        == QueryPlanRiskDecisionV2.BLOCK
    )

    target = _target(plan, query_artifact_ref)
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=plan.variants[0].product_terms,
        application_terms=plan.variants[0].application_terms,
    )
    queries = tuple(
        item.model_copy(update={"term_groups": (("purchases",), ("inner and outer rotors",))})
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
        else item
        for item in queries
    )
    with _provider(
        _pdf(
            "Company mass produces oil pump products.",
            "The company purchases major raw materials including inner and outer rotors.",
        )
    ) as provider:
        bundle = fetch_pilot_official_evidence_v1(
            target,
            provider=provider,
            queries=queries,
            organization_id=run_input.organization_id,
            verified_at=datetime(2026, 8, 10, 9, 0, tzinfo=UTC),
        )
    populated = {
        item.predicate for item in bundle.evidence_index.predicate_evidence if item.evidence
    }
    assert {
        SourceVerifierQualificationPredicateV3.DIRECT_ACCOUNT_ROLE,
        SourceVerifierQualificationPredicateV3.MAKE_OR_BUY,
    }.issubset(populated)
    discovery = PilotOfficialDisclosureDiscoveryBatch(
        query_plan_ref=plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(plan),
        query_plan_artifact_ref=query_artifact_ref,
        query_plan_artifact_hash=canonical_live_research_agent_hash(plan),
        variant_id=plan.variants[0].variant_id,
        query_terms=("inner and outer rotors", "oil pump"),
        disclosure_result_hash=f"sha256:{'1' * 64}",
        disclosure_receipt_ref="cninfo-discovery-receipt:focused",
        disclosure_receipt_hash=f"sha256:{'2' * 64}",
        upstream_total_record_count=6,
        returned_announcement_count=6,
        targets=(target,),
        official_document_target_count=1,
        unique_issuer_name_hint_count=1,
    )
    fetch_authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=mandate_authority,
        mandate_authority_hash=mandate_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{'a' * 64}",
    )
    result_payload = {
        "organization_id": run_input.organization_id,
        "team_run_id": run_input.team_run_id,
        "query_plan_ref": plan.plan_ref,
        "query_plan_hash": canonical_live_research_agent_hash(plan),
        "query_plan_artifact_ref": query_artifact_ref,
        "query_plan_artifact_hash": canonical_live_research_agent_hash(plan),
        "mandate_official_document_fetch_authority_ref": (fetch_authority.mandate_authority_ref),
        "mandate_official_document_fetch_authority_hash": (mandate_authority.content_hash),
        "source_fetch_authority_ref": fetch_authority.authority_ref,
        "source_fetch_authority_hash": fetch_authority.authority_hash,
        "variant_id": plan.variants[0].variant_id,
        "frozen_regions": ("CN-JS",),
        "discovery": discovery,
        "selected_target": target,
        "official_evidence": bundle,
        "verified_evidence_bundles": (bundle,),
        "discovery_provider_call_count": 1,
        "source_fetch_attempt_count": 1,
        "source_fetch_verified_document_count": 1,
        "selected_target_rank": 1,
        "attempted_target_count": 1,
        "target_failure_codes": (),
        "research_provider_call_count": 2,
    }
    result = LiveResearchOfficialSearchExecutionResultV1(
        **result_payload,
        result_hash=canonical_sha256(
            {
                "schema_version": "showra.growth.live-research-official-search-result.v1",
                "execution_provider_version": "cninfo-query-first-official-pdf-fetch-v1",
                "candidate_region_scope_status": "UNKNOWN",
                "candidate_identity_status": "UNVERIFIED",
                "qualification_grant_count": 0,
                "journey_write_count": 0,
                "provider_send_count": 0,
                "customer_side_effect_count": 0,
                **result_payload,
            }
        ).removeprefix("sha256:"),
    )
    generic_preparation_request = _exact_request()
    generic_preparation_receipt = prepare_live_research_exact_search_v1(generic_preparation_request)
    exact_ref = generic_preparation_receipt.preparation_ref
    exact_hash = generic_preparation_receipt.receipt_hash
    admission_payload = {
        "schema_version": LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_SCHEMA_V1,
        "organization_id": run_input.organization_id,
        "team_run_id": run_input.team_run_id,
        "exact_search_preparation_ref": exact_ref,
        "exact_search_preparation_hash": exact_hash,
        "generic_preparation_execution_disposition": "BLOCKED_CONTRACT_GAP",
        "generic_preparation_execution_admitted": False,
        "query_plan_ref": plan.plan_ref,
        "query_plan_hash": canonical_live_research_agent_hash(plan),
        "query_plan_artifact_ref": query_artifact_ref,
        "query_plan_artifact_hash": canonical_live_research_agent_hash(plan),
        "variant_id": plan.variants[0].variant_id,
        "frozen_regions": ("CN-JS",),
        "search_provider_binding_ref": "official-provider-binding:focused",
        "search_provider_binding_fingerprint": f"sha256:{'b' * 64}",
        "search_provider_admission_ref": "official-provider-admission:focused",
        "search_provider_admission_hash": f"sha256:{'c' * 64}",
        "search_provider_operation_scope": "SEARCH_ONLY",
        "search_provider_call_limit": 1,
        "mandate_official_document_fetch_authority_ref": (fetch_authority.mandate_authority_ref),
        "mandate_official_document_fetch_authority_hash": (mandate_authority.content_hash),
        "source_fetch_authority_ref": fetch_authority.authority_ref,
        "source_fetch_authority_hash": fetch_authority.authority_hash,
        "source_fetch_attempt_limit": 6,
        "authorized_network_operations": (
            "CNINFO_OFFICIAL_DISCLOSURE_SEARCH_GET",
            "CNINFO_OFFICIAL_PDF_FETCH_GET",
        ),
        "monetary_cost_limit_micros": 0,
        "legacy_hypothesis_write_count": 0,
        "legacy_study_write_count": 0,
        "legacy_search_run_write_count": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "admitted": True,
        "reason_codes": (
            "TEAM_RUN_OFFICIAL_PUBLIC_DISCLOSURE_BRIDGE_ADMITTED",
            "GENERIC_LEGACY_MATERIALIZATION_REMAINS_BLOCKED",
            "SEARCH_AND_SOURCE_FETCH_AUTHORITIES_FROZEN_SEPARATELY",
            "ZERO_COST_READ_ONLY_NETWORK_SCOPE",
        ),
    }
    admission_hash = canonical_sha256(admission_payload)
    execution_admission = LiveResearchOfficialExecutionAdmissionV1(
        **admission_payload,
        admission_ref=f"official-execution-admission:{admission_hash[7:39]}",
        admission_hash=admission_hash,
    )
    execution_request = LiveResearchOfficialSearchExecutionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan=plan,
        query_plan_artifact_ref=query_artifact_ref,
        query_plan_artifact_hash=canonical_live_research_agent_hash(plan),
        date_from=datetime(2024, 8, 10, tzinfo=UTC).date(),
        date_to=datetime(2026, 8, 10, tzinfo=UTC).date(),
        allowed_regions=("CN-JS",),
        official_public_document_fetch_authority=mandate_authority,
        official_public_document_fetch_authority_hash=mandate_authority.content_hash,
        source_fetch_authority=fetch_authority,
    )
    search_request = LiveResearchSearchStageRequestV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan_artifact_ref=query_artifact_ref,
        query_plan_hash=canonical_live_research_agent_hash(plan),
        risk_review_artifact_ref=risk_artifact_ref,
        risk_review_hash=canonical_live_research_agent_hash(risk),
        risk_decision=QueryPlanRiskDecisionV2.ALLOW,
        idempotency_key=(f"{_role_key(run_input, ordinal=5, action='run')}:search-stage"),
    )
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    run.status = TeamRunStatus.RUNNING
    usage = dict(run.usage)
    durable_preparation = LiveResearchExactSearchPreparationLedgerEntryV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        idempotency_key=generic_preparation_receipt.idempotency_key,
        request_hash=generic_preparation_receipt.request_hash,
        preparation_ref=generic_preparation_receipt.preparation_ref,
        preparation_receipt_hash=generic_preparation_receipt.receipt_hash,
        preparation_receipt=generic_preparation_receipt,
    )
    usage["live_research_exact_search_preparations_v1"] = [
        {
            "idempotency_key": f"{search_request.idempotency_key}:exact-preparation",
            "request_hash": canonical_payload_hash(generic_preparation_request),
            "request": generic_preparation_request.model_dump(mode="json"),
            "receipt": durable_preparation.model_dump(mode="json"),
        }
    ]
    usage["live_research_official_execution_admissions_v1"] = [
        {
            "idempotency_key": (f"{search_request.idempotency_key}:official-execution-admission"),
            "request_hash": "7" * 64,
            "request": {"focused": True},
            "receipt": execution_admission.model_dump(mode="json"),
        }
    ]
    run.usage = usage
    run.save(update_fields=["status", "usage", "updated_at"])
    execution_attempt = parent_port._claim_official_execution_attempt(
        run,
        request=search_request,
        execution_request=execution_request,
        execution_admission=execution_admission,
    )
    prepared = _PreparedOfficialSearchV1(
        request=search_request,
        request_hash=canonical_payload_hash(search_request),
        execution_request=execution_request,
        execution_admission=execution_admission,
        execution_attempt=execution_attempt,
        exact_search_preparation_ref=exact_ref,
        exact_search_preparation_hash=exact_hash,
    )

    class _StaticOfficialExecutor:
        receipt_key_version = "v1"
        receipt_key_sha256 = f"sha256:{'a' * 64}"

        @staticmethod
        def execute(
            request: LiveResearchOfficialSearchExecutionRequestV1,
        ) -> LiveResearchOfficialSearchExecutionResultV1:
            assert request == execution_request
            return result

    parent_port._official_search_executor = _StaticOfficialExecutor()
    monkeypatch.setattr(
        parent_port,
        "_prepare_search_stage",
        lambda request: prepared,
    )
    search_receipt = async_to_sync(parent_port.execute_search_stage)(search_request)
    assert search_receipt.research_provider_call_count == 2
    run.refresh_from_db()
    assert (
        run.usage["live_research_team_timeline_v1"]["entries"][4]["entry"][
            "research_provider_call_count"
        ]
        == 2
    )
    source_item = TeamWorkItem.objects.get(
        id=run_input.role_work_items[5].work_item_ref.removeprefix("team-work-item:")
    )
    source_input = SourceVerifierRunInputV3(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        study_ref=exact_ref,
        candidate_observation_ref=bundle.evidence_index.candidate_observation_ref,
        search_run_ref=bundle.evidence_index.search_run_ref,
        account_researcher_work_item_ref=run_input.role_work_items[3].work_item_ref,
        source_verifier_work_item_ref=run_input.role_work_items[5].work_item_ref,
        evidence_index_ref=bundle.evidence_index.evidence_index_ref,
        evidence_index_hash=bundle.evidence_index.evidence_index_hash,
        source_policy_set_ref=bundle.evidence_index.source_policy_set_ref,
        source_policy_set_hash=bundle.evidence_index.source_policy_set_hash,
        prompt_bundle_version=source_item.prompt_version,
        model_bundle_version=source_item.model_snapshot,
    )
    verifier_port = DjangoTeamRunEvidenceSourceVerifierRuntimePortV3()
    admission = async_to_sync(verifier_port.admit_run)(source_input)
    assert admission.admitted is True
    assert async_to_sync(verifier_port.load_verified_evidence_index)(source_input) == (
        bundle.evidence_index
    )
    semantic = SourceVerifierSemanticDecisionSetV3(
        decisions=tuple(
            SourceVerifierSemanticPredicateDecisionV3(
                predicate=predicate,
                status=(
                    SourceVerifierProposalStatusV3.SUPPORTED
                    if next(
                        item
                        for item in bundle.evidence_index.predicate_evidence
                        if item.predicate == predicate
                    ).evidence
                    else SourceVerifierProposalStatusV3.UNKNOWN
                ),
                evidence_ordinals=(0,)
                if next(
                    item
                    for item in bundle.evidence_index.predicate_evidence
                    if item.predicate == predicate
                ).evidence
                else (),
            )
            for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        )
    )
    agent_input = SourceVerifierAgentInputV3(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        source_verifier_work_item_ref=source_input.source_verifier_work_item_ref,
        candidate_observation_ref=source_input.candidate_observation_ref,
        search_run_ref=source_input.search_run_ref,
        prompt_bundle_version=source_input.prompt_bundle_version,
        model_bundle_version=source_input.model_bundle_version,
        evidence_index=source_verifier_agent_evidence_index_v3(bundle.evidence_index),
        allowed_reason_codes=SOURCE_VERIFIER_ALLOWED_REASON_CODES_V3,
    )
    artifact = materialize_source_verification_artifact_v3(
        agent_input=agent_input,
        semantic_decisions=semantic,
    )
    artifact_write = SourceVerificationArtifactWriteV3(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        team_run_id=run_input.team_run_id,
        source_verifier_work_item_ref=source_input.source_verifier_work_item_ref,
        candidate_observation_ref=source_input.candidate_observation_ref,
        structured_output=artifact,
        content_hash=canonical_payload_hash(artifact),
        idempotency_key="source-verifier-artifact:focused-official",
    )
    artifact_ref = async_to_sync(verifier_port.persist_artifact)(artifact_write)
    application_request = SourceVerifierApplicationRequestV3(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        candidate_observation_ref=source_input.candidate_observation_ref,
        artifact_ref=artifact_ref.artifact_ref,
        artifact_content_hash=artifact_ref.content_hash,
        idempotency_key="source-verifier-application:focused-official",
    )
    with CaptureQueriesContext(connection) as application_queries:
        application = async_to_sync(verifier_port.apply_stage)(application_request)
        assert async_to_sync(verifier_port.apply_stage)(application_request) == application
    assert not any(
        'UPDATE "team_runtime_artifactapplication"' in query["sql"]
        for query in application_queries.captured_queries
    )
    assert application.status == SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
    assert application.qualification_grant_count == 0
    for ordinal in range(7, 10):
        async_to_sync(parent_port.record_role_disposition)(
            _disposition_request(run_input, ordinal=ordinal)
        )
    run.refresh_from_db()
    entries = _timeline_entries(run)
    timeline = LiveResearchTeamTimelineV1(
        entries=entries,
        model_request_count=sum(item.model_request_count for item in entries),
        research_provider_call_count=sum(item.research_provider_call_count for item in entries),
    )
    assert timeline.research_provider_call_count == 2
    final_result = LiveResearchTeamRunResultV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        admission=team_admission,
        timeline=timeline,
        outcome=LiveResearchTeamOutcomeV1.NOOP,
        reason_codes=("BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED",),
    )
    with patch(
        "growth_runtime.live_research_team_django_port.BuyerSignalObservation.objects.filter",
        side_effect=AssertionError("official finalize must not query canonical BuyerSignal rows"),
    ):
        assert async_to_sync(parent_port.finalize_run)(final_result) == final_result
    run.refresh_from_db()
    assert {item.evidence_snapshot_ref for item in bundle.citations}.issubset(set(run.result_refs))
    assert not any(value.startswith("buyer-signal-observation:") for value in run.result_refs)
    assert (
        run.usage["live_research_team_timeline_v1"]["entries"][5]["entry"]["business_decision"]
        == "PROCEED"
    )
    assert search_receipt.candidate_region_scope_status == "UNKNOWN"
    assert SearchRun.objects.filter(organization=organization).count() == 0
    assert ShadowQualificationDecision.objects.filter(organization=organization).count() == 0
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert DeliveryAttempt.objects.filter(organization=organization).count() == 0
    assert (
        AgentArtifact.objects.filter(
            organization=organization,
            producer_role=LiveResearchTeamRoleV1.SOURCE_VERIFIER.value,
        ).count()
        == 1
    )
    assert (
        ArtifactApplication.objects.filter(
            organization=organization,
            application_type="SOURCE_VERIFICATION_PROPOSAL",
        ).count()
        == 1
    )
