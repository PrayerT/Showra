from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.utils import timezone

import growth_runtime.live_research_team_django_port as team_port_module
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    GrowthLeadDecisionV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    MarketResearchReviewV2,
    QueryPlanRiskReviewV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_exact_search_contracts import (
    ExactSearchPreparationStatusV1,
    LiveResearchExactSearchPreparationLedgerEntryV1,
    LiveResearchExactSearchPreparationRequestV1,
)
from growth_runtime.live_research_product_truth_activities import (
    DjangoCatalogLiveResearchProductTruthPortV1,
)
from growth_runtime.live_research_team_agents import (
    LiveResearchAgentProposalWriteV2,
    LiveResearchAgentStageApplyRequestV2,
    LiveResearchSearchStageRequestV2,
)
from growth_runtime.live_research_team_contracts import (
    LiveResearchExactPreparationCompletionRequestV3,
    LiveResearchExecutionLaneRequestV3,
    LiveResearchExecutionLaneV3,
    LiveResearchRoleDispositionV1,
)
from growth_runtime.live_research_team_django_port import (
    LIVE_RESEARCH_EXACT_PREPARATION_COMPLETION_USAGE_KEY_V3,
    LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
    LIVE_RESEARCH_EXECUTION_LANE_USAGE_KEY_V3,
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
    LiveResearchTeamPersistenceConflict,
    _execution_lane_idempotency_key,
    _timeline_entries,
)
from growth_runtime.live_research_team_production import (
    build_django_live_research_team_port_v2,
)
from growth_runtime.live_research_team_projection import (
    build_live_research_agent_input_projection_service_v2,
)
from market_research.models import LiveShadowStudy, SearchRun, SourceFetchAttempt
from market_research.services import issue_search_provider_admission
from team_runtime.models import (
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.live_research_team_services import build_live_research_team_run_input
from tests.test_live_research_product_truth_django_port import (
    _live_graph_with_ready_count,
)
from tests.test_live_research_product_truth_django_port import (
    _run_input as _product_truth_run_input,
)
from tests.test_live_research_team_django_port import (
    _load_typed_stage_input,
    _role_key,
)
from tests.test_market_research_ledger import _binding as _provider_binding

pytestmark = pytest.mark.django_db(transaction=True)


def _persist_stage(
    port,
    run_input,
    *,
    ordinal: int,
    proposal,
    predecessor_artifact_refs: tuple[str, ...],
    predecessor_application_refs: tuple[str, ...],
) -> tuple[str, str]:
    role_ref = run_input.role_work_items[ordinal - 1]
    base_key = _role_key(run_input, ordinal=ordinal, action="run")
    proposal_hash = canonical_live_research_agent_hash(proposal)
    artifact = async_to_sync(port.persist_agent_proposal)(
        LiveResearchAgentProposalWriteV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            role=role_ref.role,
            work_item_ref=role_ref.work_item_ref,
            role_ordinal=ordinal,
            proposal=proposal,
            proposal_hash=proposal_hash,
            predecessor_artifact_refs=predecessor_artifact_refs,
            predecessor_application_refs=predecessor_application_refs,
            idempotency_key=f"{base_key}:persist-artifact",
        )
    )
    application = async_to_sync(port.apply_agent_stage)(
        LiveResearchAgentStageApplyRequestV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            role=role_ref.role,
            work_item_ref=role_ref.work_item_ref,
            role_ordinal=ordinal,
            artifact_ref=artifact.artifact_ref,
            proposal_hash=proposal_hash,
            proposal=proposal,
            idempotency_key=f"{base_key}:apply-stage",
        )
    )
    return artifact.artifact_ref, application.application_ref


def _ready_exact_search_graph(
    slug: str,
    *,
    official_executor_enabled: bool = False,
    controlled_private_page: bool = False,
):
    organization, actor, gateway, mandate, binding = _live_graph_with_ready_count(
        slug=slug,
        ready=True,
        agent_led=True,
        controlled_private_page=controlled_private_page,
    )
    if not controlled_private_page:
        mandate.__class__.objects.filter(id=mandate.id).update(total_budget="100.00")
        mandate.refresh_from_db()
    team_run_id = uuid4()
    truth = async_to_sync(
        DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway).materialize
    )(
        _product_truth_run_input(
            organization=organization,
            mandate=mandate,
            binding=binding,
            run_id=team_run_id,
            operator=actor,
        )
    )
    TeamRuntimeBinding.objects.filter(id=binding.id).update(
        observed_state=RuntimeObservedState.RUNNING,
        started_at=timezone.now(),
    )
    binding.refresh_from_db()
    run_input = build_live_research_team_run_input(
        mandate=mandate,
        runtime_binding=binding,
        team_run_id=team_run_id,
    ).model_copy(update={"product_truth_receipt": truth})
    port = build_django_live_research_team_port_v2(
        agent_input_projection_service=build_live_research_agent_input_projection_service_v2()
    )
    if not official_executor_enabled:
        # These exact-preparation regressions prove the legacy fail-closed
        # boundary and must never cross into the public-network bridge.
        port._official_search_executor = None
    async_to_sync(port.admit_run)(run_input)

    artifacts: dict[int, str] = {}
    applications: dict[int, str] = {}

    portfolio_input, _ = _load_typed_stage_input(
        port,
        run_input,
        ordinal=1,
        predecessor_artifact_refs=(),
        predecessor_application_refs=(),
    )
    portfolio = portfolio_input.portfolio_strategist_input
    assert portfolio is not None
    candidate = portfolio.candidate_projections[0]
    proposal = LiveHypothesisProposalV2(
        lineage=portfolio.lineage,
        proposal_ref=f"hypothesis-proposal:{team_run_id}",
        catalog_product_ref=candidate.catalog_product_ref,
        product_snapshot_ref=candidate.product_snapshot_ref,
        product_snapshot_hash=candidate.product_snapshot_hash,
        promotion_assessment_ref=candidate.promotion_assessment_ref,
        promotion_assessment_hash=candidate.promotion_assessment_hash,
        application_scenario=(
            candidate.verified_application_facts or candidate.supported_application_inferences
        )[0],
        downstream_industry="Industrial equipment",
        target_account_type=portfolio.allowed_target_account_types[0],
        geographic_regions=portfolio.allowed_regions,
        value_chain_position="Downstream manufacturer",
        value_proposition="Reliable component supply",
        conversion_action="Validate public buyer evidence",
        supporting_evidence_refs=(
            candidate.promotion_assessment_ref,
            *candidate.evidence_refs,
            *candidate.approved_claim_refs,
        ),
        assumption_codes=("APPLICATION_FIT_REQUIRES_VALIDATION",),
        unknown_codes=portfolio.mandate_unknown_codes,
        risk_codes=portfolio.safety_risk_codes,
        exclusion_terms=portfolio.required_exclusion_terms,
    )
    artifacts[1], applications[1] = _persist_stage(
        port,
        run_input,
        ordinal=1,
        proposal=proposal,
        predecessor_artifact_refs=(),
        predecessor_application_refs=(),
    )

    market_input, _ = _load_typed_stage_input(
        port,
        run_input,
        ordinal=2,
        predecessor_artifact_refs=(artifacts[1],),
        predecessor_application_refs=(applications[1],),
    )
    market = market_input.market_researcher_input
    assert market is not None
    market_review = MarketResearchReviewV2(
        lineage=market.lineage,
        hypothesis_proposal_ref=market.hypothesis_proposal.proposal_ref,
        hypothesis_proposal_hash=market.hypothesis_proposal_hash,
        research_fit=market.research_policy_ceiling,
        reviewed_application_scenario=proposal.application_scenario,
        reviewed_downstream_industry=proposal.downstream_industry,
        recommended_target_account_type=proposal.target_account_type,
        reviewed_value_chain_position=proposal.value_chain_position,
        reviewed_exclusion_terms=proposal.exclusion_terms,
        evidence_refs=market.catalog_application_evidence_refs,
        reason_codes=(*market.policy_reason_codes, "RESEARCH_POLICY_CEILING_PRESERVED"),
        unknown_codes=market.market_unknown_codes,
    )
    artifacts[2], applications[2] = _persist_stage(
        port,
        run_input,
        ordinal=2,
        proposal=market_review,
        predecessor_artifact_refs=(artifacts[1],),
        predecessor_application_refs=(applications[1],),
    )

    growth_input, _ = _load_typed_stage_input(
        port,
        run_input,
        ordinal=3,
        predecessor_artifact_refs=(artifacts[1], artifacts[2]),
        predecessor_application_refs=(applications[1], applications[2]),
    )
    growth = growth_input.growth_lead_input
    assert growth is not None
    selection = GrowthLeadSelectionV2(
        lineage=growth.lineage,
        decision=GrowthLeadDecisionV2.SELECT,
        selected_hypothesis_proposal_ref=proposal.proposal_ref,
        selected_hypothesis_proposal_hash=canonical_live_research_agent_hash(proposal),
        source_artifact_refs=(artifacts[1], artifacts[2]),
        reason_codes=(*growth.deterministic_reason_codes, "SELECTION_GATE_PRESERVED"),
    )
    artifacts[3], applications[3] = _persist_stage(
        port,
        run_input,
        ordinal=3,
        proposal=selection,
        predecessor_artifact_refs=(artifacts[1], artifacts[2]),
        predecessor_application_refs=(applications[1], applications[2]),
    )

    account_input, _ = _load_typed_stage_input(
        port,
        run_input,
        ordinal=4,
        predecessor_artifact_refs=(artifacts[3],),
        predecessor_application_refs=(applications[3],),
    )
    account = account_input.account_researcher_input
    assert account is not None
    variants = tuple(
        AccountDiscoveryQueryVariantV2(
            variant_id=f"query-variant:{team_run_id}:{index}",
            intent_code=intent_code,
            product_terms=account.product_terms[:1],
            application_terms=account.application_terms[:1],
            direct_account_role_terms=account.direct_account_role_terms,
            negative_terms=account.negative_terms,
            regions=account.allowed_regions,
            language=account.language,
            source_types=account.allowed_source_types,
            max_pages=1,
            max_calls=1,
            max_cost_micros=account.max_cost_micros_per_variant,
            cursor_strategy=account.cursor_strategy,
            evidence_goal_codes=account.evidence_goal_codes,
            stop_condition_codes=account.stop_condition_codes,
        )
        for index, intent_code in enumerate(account.query_intent_codes)
    )
    query_plan = AccountDiscoveryQueryPlanV2(
        lineage=account.lineage,
        plan_ref=f"account-discovery-query-plan:{team_run_id}",
        selected_hypothesis_ref=account.selected_hypothesis_ref,
        selected_hypothesis_hash=account.selected_hypothesis_hash,
        product_snapshot_ref=account.product_snapshot_ref,
        product_snapshot_hash=account.product_snapshot_hash,
        allowed_regions=account.allowed_regions,
        allowed_account_types=account.allowed_account_types,
        variants=variants,
        total_max_pages=sum(value.max_pages for value in variants),
        total_max_calls=sum(value.max_calls for value in variants),
        total_max_cost_micros=sum(value.max_cost_micros for value in variants),
        deduplication_key_version=account.deduplication_key_version,
        expected_unknown_codes=account.expected_unknown_codes,
    )
    artifacts[4], applications[4] = _persist_stage(
        port,
        run_input,
        ordinal=4,
        proposal=query_plan,
        predecessor_artifact_refs=(artifacts[3],),
        predecessor_application_refs=(applications[3],),
    )

    risk_input, _ = _load_typed_stage_input(
        port,
        run_input,
        ordinal=5,
        predecessor_artifact_refs=(artifacts[4],),
        predecessor_application_refs=(applications[4],),
    )
    risk = risk_input.risk_reviewer_input
    assert risk is not None
    risk_review = QueryPlanRiskReviewV2(
        lineage=risk.lineage,
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(query_plan),
        decision=risk.deterministic_gate_decision,
        reviewed_variant_ids=tuple(value.variant_id for value in variants),
        blocked_variant_ids=risk.deterministic_blocked_variant_ids,
        reason_codes=(*risk.deterministic_reason_codes, "QUERY_GATE_PRESERVED"),
    )
    artifacts[5], applications[5] = _persist_stage(
        port,
        run_input,
        ordinal=5,
        proposal=risk_review,
        predecessor_artifact_refs=(artifacts[4],),
        predecessor_application_refs=(applications[4],),
    )
    return organization, port, run_input, query_plan, risk_review, artifacts


def _search_request(run_input, query_plan, risk_review, artifacts):
    return LiveResearchSearchStageRequestV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan_artifact_ref=artifacts[4],
        query_plan_hash=canonical_live_research_agent_hash(query_plan),
        risk_review_artifact_ref=artifacts[5],
        risk_review_hash=canonical_live_research_agent_hash(risk_review),
        risk_decision=risk_review.decision,
        idempotency_key=f"{_role_key(run_input, ordinal=5, action='run')}:search-stage",
    )


def test_exact_preparation_is_durable_multi_variant_and_post_commit_replay_is_stable() -> None:
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "exact-search-durable"
    )
    binding = _provider_binding(organization, supports_fetch=False)
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"exact-search:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=1_000_000,
    )
    request = _search_request(run_input, query_plan, risk_review, artifacts)

    first = async_to_sync(port.execute_search_stage)(request)
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    records = run.usage[LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1]
    durable = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(records[0]["receipt"])
    frozen_request = LiveResearchExactSearchPreparationRequestV1.model_validate(
        records[0]["request"]
    )

    assert first.admitted is False
    assert first.research_provider_call_count == 0
    assert first.exact_search_preparation_ref == durable.preparation_ref
    assert first.exact_search_preparation_hash == durable.preparation_receipt_hash
    assert durable.preparation_receipt.status is ExactSearchPreparationStatusV1.PREPARED
    assert len(durable.preparation_receipt.variant_plans) == 1
    assert durable.preparation_receipt.provider_call_count == 0
    assert durable.request_hash == canonical_payload_hash(frozen_request)
    assert frozen_request.authority.activation_epoch == run_input.activation_epoch
    assert frozen_request.authority.binding_generation == run_input.binding_generation
    assert frozen_request.authority.mandate_content_hash == run_input.mandate_content_hash
    assert frozen_request.provider_snapshot.provider_admission_ref.endswith(str(admission.id))
    assert frozen_request.provider_snapshot.expires_at == min(
        binding.expires_at,
        admission.expires_at,
    )
    drifted_expiry = frozen_request.provider_snapshot.model_copy(
        update={"expires_at": frozen_request.provider_snapshot.expires_at + timedelta(seconds=1)}
    )
    assert (
        canonical_payload_hash(
            frozen_request.model_copy(
                update={
                    "provider_snapshot": drifted_expiry,
                    "provider_snapshot_hash": canonical_payload_hash(drifted_expiry),
                }
            )
        )
        != durable.request_hash
    )
    assert {gap.reason_code for gap in durable.preparation_receipt.contract_gaps} >= {
        "PROVIDER_BINDING_LACKS_EXACT_ACCOUNT_SOURCE_TYPES",
        "PROVIDER_BINDING_LACKS_RECEIPT_KEY_DIGEST",
        "QUERY_PLAN_V2_LACKS_PUBLICATION_WINDOW",
    }
    assert not LiveShadowStudy.objects.filter(organization=organization).exists()
    assert not SearchRun.objects.filter(organization=organization).exists()

    # Post-commit retry returns the immutable Search-stage/preparation receipt;
    # it does not re-project a now-drifted Provider into a second preparation.
    admission.__class__.objects.filter(id=admission.id).update(
        expires_at=admission.issued_at + timedelta(seconds=1)
    )
    assert async_to_sync(port.execute_search_stage)(request) == first
    run.refresh_from_db()
    assert len(run.usage[LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1]) == 1

    changed = request.model_copy(update={"query_plan_hash": "f" * 64})
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_V2_IDEMPOTENCY_CONFLICT",
    ):
        async_to_sync(port.execute_search_stage)(changed)


def test_exact_preparation_requires_one_current_active_provider_admission() -> None:
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "exact-search-no-admission"
    )
    request = _search_request(run_input, query_plan, risk_review, artifacts)

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_MISSING",
    ):
        async_to_sync(port.execute_search_stage)(request)
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1 not in run.usage
    assert not LiveShadowStudy.objects.filter(organization=organization).exists()
    assert not SearchRun.objects.filter(organization=organization).exists()
    if connection.vendor == "postgresql":
        # PostgreSQL correctly enforces immutable ProviderBinding/Admission
        # rows.  The legacy direct-tamper assertions below remain a SQLite
        # model-level check; the PG authority-boundary case has its own test.
        return
    binding = _provider_binding(organization, supports_fetch=False)
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"exact-search:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=1_000_000,
    )
    original_capability_hash = binding.capability_hash
    binding.__class__.objects.filter(id=binding.id).update(capability_hash=f"sha256:{'f' * 64}")
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_AUTHORITY_DRIFT",
    ):
        async_to_sync(port.execute_search_stage)(request)

    binding.__class__.objects.filter(id=binding.id).update(capability_hash=original_capability_hash)
    admission.__class__.objects.filter(id=admission.id).update(
        expires_at=admission.issued_at + timedelta(microseconds=1)
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_MISSING",
    ):
        async_to_sync(port.execute_search_stage)(request)
    run.refresh_from_db()
    assert LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1 not in run.usage


def test_exact_preparation_rejects_admission_after_database_boundary(monkeypatch) -> None:
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "exact-search-admission-after-boundary"
    )
    binding = _provider_binding(organization, supports_fetch=False)
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"exact-search-boundary:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=1_000_000,
    )
    monkeypatch.setattr(
        team_port_module,
        "_database_now",
        lambda: admission.issued_at - timedelta(microseconds=1),
    )

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_MISSING",
    ):
        async_to_sync(port.execute_search_stage)(
            _search_request(run_input, query_plan, risk_review, artifacts)
        )

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1 not in run.usage


class _ForbiddenOfficialExecutor:
    receipt_key_version = "v1"
    receipt_key_sha256 = f"sha256:{'a' * 64}"

    def __init__(self) -> None:
        self.call_count = 0

    def execute(self, *_args, **_kwargs):
        self.call_count += 1
        raise AssertionError("preparation-only lane must not invoke official Search/SourceFetch")


def test_controlled_private_page_lane_persists_exact_preparation_and_completes_noop() -> None:
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "exact-preparation-only-production-port",
        official_executor_enabled=True,
        controlled_private_page=True,
    )
    binding = _provider_binding(organization, supports_fetch=False)
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"exact-preparation-only:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=1_000_000,
    )
    forbidden_search = _ForbiddenOfficialExecutor()
    forbidden_batch = _ForbiddenOfficialExecutor()
    port._official_search_executor = forbidden_search
    port._official_batch_executor = forbidden_batch

    lane_key = _execution_lane_idempotency_key(run_input)
    lane_request = LiveResearchExecutionLaneRequestV3(
        run_input=run_input,
        idempotency_key=lane_key,
    )
    lane = async_to_sync(port.resolve_execution_lane)(lane_request)
    assert async_to_sync(port.resolve_execution_lane)(lane_request) == lane
    assert lane.execution_lane is LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY

    search_receipt = async_to_sync(port.execute_search_stage)(
        _search_request(run_input, query_plan, risk_review, artifacts)
    )
    assert search_receipt.admitted is False
    assert search_receipt.exact_search_preparation_ref is not None
    assert search_receipt.exact_search_preparation_hash is not None
    assert search_receipt.reason_codes == (
        "EXACT_SEARCH_PREPARATION_ONLY_PREPARED",
        "OFFICIAL_SEARCH_PROVIDER_NOT_INVOKED",
        "SOURCE_FETCH_PROVIDER_NOT_INVOKED",
    )
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    prefix = _timeline_entries(run)
    request = LiveResearchExactPreparationCompletionRequestV3(
        run_input=run_input,
        lane_receipt_ref=lane.lane_receipt_ref,
        lane_receipt_hash=lane.lane_receipt_hash,
        search_stage_receipt_ref=search_receipt.search_stage_receipt_ref,
        exact_search_preparation_ref=search_receipt.exact_search_preparation_ref,
        exact_search_preparation_hash=search_receipt.exact_search_preparation_hash,
        completed_prefix=prefix,
        idempotency_key=f"{lane_key}:complete-exact-preparation",
    )
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION AUTHORIZATION showra_growth_live")
    try:
        result = async_to_sync(port.complete_exact_preparation)(request)
        replay = async_to_sync(port.complete_exact_preparation)(request)
    finally:
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("RESET SESSION AUTHORIZATION")

    assert replay == result
    assert result.reason_codes == ("EXACT_SEARCH_PREPARATION_ONLY_COMPLETED",)
    assert result.timeline.model_request_count == 5
    assert result.timeline.research_provider_call_count == 0
    assert tuple(entry.disposition for entry in result.timeline.entries) == (
        *(LiveResearchRoleDispositionV1.RUN for _ in range(5)),
        *(LiveResearchRoleDispositionV1.DEFER for _ in range(4)),
    )
    run.refresh_from_db()
    assert run.status == TeamRunStatus.COMPLETED
    assert run.outcome == TeamRunOutcome.NOOP
    assert len(run.usage[LIVE_RESEARCH_EXECUTION_LANE_USAGE_KEY_V3]) == 1
    assert len(run.usage[LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1]) == 1
    assert len(run.usage[LIVE_RESEARCH_EXACT_PREPARATION_COMPLETION_USAGE_KEY_V3]) == 1
    assert not any(
        run.usage.get(key)
        for key in (
            LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
            LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
        )
    )
    assert (
        TeamWorkItem.objects.filter(
            team_run=run,
            status=TeamWorkItemStatus.SUCCEEDED,
            attempt_count=1,
        ).count()
        == 5
    )
    assert (
        TeamWorkItem.objects.filter(
            team_run=run,
            status=TeamWorkItemStatus.SKIPPED,
            attempt_count=0,
        ).count()
        == 4
    )
    assert not SearchRun.objects.filter(organization=organization).exists()
    assert not SourceFetchAttempt.objects.filter(organization=organization).exists()
    assert forbidden_search.call_count == forbidden_batch.call_count == 0


def test_ordinary_live_research_never_enters_exact_preparation_only_lane() -> None:
    _, port, run_input, _, _, _ = _ready_exact_search_graph("ordinary-official-execution-lane")
    lane_key = _execution_lane_idempotency_key(run_input)
    lane = async_to_sync(port.resolve_execution_lane)(
        LiveResearchExecutionLaneRequestV3(
            run_input=run_input,
            idempotency_key=lane_key,
        )
    )

    assert lane.execution_lane is LiveResearchExecutionLaneV3.OFFICIAL_RESEARCH_EXECUTION
    assert lane.controlled_private_page_authority_ref is None
    assert lane.controlled_private_page_authority_hash is None


@pytest.mark.parametrize("occupied_graph", ["experiment", "program"])
def test_controlled_private_page_lane_rejects_any_existing_business_graph(
    monkeypatch: pytest.MonkeyPatch,
    occupied_graph: str,
) -> None:
    _, port, run_input, _, _, _ = _ready_exact_search_graph(
        f"exact-preparation-occupied-{occupied_graph}",
        controlled_private_page=True,
    )

    class _Query:
        @staticmethod
        def exists() -> bool:
            return True

    manager = (
        team_port_module.MarketExperiment.objects
        if occupied_graph == "experiment"
        else team_port_module.GrowthProgram.objects
    )
    monkeypatch.setattr(manager, "filter", lambda **_kwargs: _Query())
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_EXACT_PREPARATION_BUSINESS_GRAPH_NOT_EMPTY",
    ):
        async_to_sync(port.resolve_execution_lane)(
            LiveResearchExecutionLaneRequestV3(
                run_input=run_input,
                idempotency_key=_execution_lane_idempotency_key(run_input),
            )
        )
