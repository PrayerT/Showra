from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from audit.models import AuditEvent
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    LiveResearchAgentLineageV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_discovery_round_contracts import (
    DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundFinalizeRequestV2,
    LiveResearchDiscoveryRoundResultV2,
    LiveResearchDiscoveryRoundRunInputV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    LiveResearchDiscoveryRoundSourceVerifierPlanV2,
)
from growth_runtime.live_research_discovery_round_django_port import (
    LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
    DjangoPostgresLiveResearchDiscoveryRoundPortV2,
    LiveResearchDiscoveryRoundPortError,
    _assert_persisted_source_verifier_success_v2,
    _LockedRoundGraphV2,
    canonical_live_research_discovery_round_result_refs_v2,
)
from growth_runtime.live_research_discovery_source_verifier_port import (
    DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2,
    DjangoDiscoveryRoundSourceVerifierRuntimePortV3,
)
from growth_runtime.live_research_official_batch import (
    LiveResearchOfficialBatchExecutionRequestV2,
    LiveResearchOfficialIssuerFetchError,
    execute_live_research_official_batch_v2,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_research_official_cycle_scope_v1,
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.live_research_official_search import (
    LiveResearchOfficialSearchExecutionRequestV1,
    build_live_research_official_source_fetch_authority_v1,
)
from growth_runtime.live_research_round_planning import (
    LiveResearchCycleAuthorityFenceV2,
    LiveResearchCycleDecisionV2,
    LiveResearchCycleLineageV2,
    LiveResearchCyclePlanningRequestV2,
    LiveResearchCycleProgressV2,
    build_live_research_cycle_plan_v2,
    build_live_research_round_plan_v2,
    project_live_research_batch_round_snapshot_v2,
    reduce_live_research_cycle_v2,
)
from growth_runtime.live_research_round_scheduler import (
    LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2,
    LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2,
    LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2,
    LiveResearchRoundMaterializationStateV2,
    LiveResearchRoundSchedulingIntentV2,
    build_live_research_round_scheduling_intent_v2,
    deterministic_live_research_round_team_run_id_v2,
    materialize_live_research_round_intent_v2,
    reconcile_pending_live_research_round_intents_v2,
    record_live_research_round_scheduling_intent_v2,
)
from growth_runtime.live_research_round_strategy import LiveResearchRoundActionV1
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchBusinessDecisionV1,
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRunAdmissionV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTimelineV1,
)
from growth_runtime.live_research_team_django_port import (
    LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2,
    LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
    LIVE_RESEARCH_RESULT_USAGE_KEY_V1,
    LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2,
    canonical_live_research_initial_cycle_result_refs_v2,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierPredicateProposalV3,
    SourceVerifierProposalStatusV3,
    SourceVerifierRunInputV3,
    SourceVerifierRunResultV3,
)
from growth_runtime.source_verifier_django_port import (
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
    SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
    SourceVerifierDjangoPortError,
)
from organizations.models import Organization, OrganizationStatus, OrganizationType
from providers.contracts import canonical_sha256
from team_runtime import tasks
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    CommandActorType,
    EpistemicClassification,
    ExecutionProfile,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2
from tests.test_live_research_round_planning import _announcement, _provider

pytestmark = pytest.mark.django_db


@dataclass(frozen=True, slots=True)
class _SchedulerGraph:
    organization: Organization
    team: CompanyGrowthTeam
    mandate: GrowthMandate
    binding: TeamRuntimeBinding
    source_run: TeamRun
    next_input: LiveResearchDiscoveryRoundRunInputV2


class _NoEvidenceBatchExecutor:
    def __init__(
        self,
        run_input: LiveResearchDiscoveryRoundRunInputV2,
        *,
        announcements: tuple[dict[str, object], ...] = (),
    ) -> None:
        self._run_input = run_input
        self._announcements = announcements

    def execute(self, request, *, excluded_issuer_key_refs=()):
        round_input = self._run_input
        batch_request = LiveResearchOfficialBatchExecutionRequestV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            query_plan_ref=request.query_plan.plan_ref,
            query_plan_hash=request.query_plan_artifact_hash,
            query_plan_artifact_ref=request.query_plan_artifact_ref,
            query_plan_artifact_hash=request.query_plan_artifact_hash,
            variant_id=round_input.round_plan.variant_id,
            allowed_regions=request.allowed_regions,
            discovery_request=(round_input.round_plan.window_template.discovery_request),
            discovery_document_limit=10,
            max_issuer_verifications=5,
            max_source_fetches=5,
            source_fetch_authority_ref=request.source_fetch_authority.authority_ref,
            source_fetch_authority_hash=request.source_fetch_authority.authority_hash,
            official_research_cycle_authority=(request.official_research_cycle_authority),
            official_research_cycle_authority_ref=(
                request.official_research_cycle_authority.authority_ref
            ),
            official_research_cycle_authority_hash=(request.official_research_cycle_authority_hash),
            excluded_issuer_key_refs=excluded_issuer_key_refs,
        )

        def fail_fetch(_fetch_request):
            raise LiveResearchOfficialIssuerFetchError(
                "OFFICIAL_ISSUER_FETCH_FAILED",
                "deterministic continuation no-evidence terminal",
            )

        with _provider(list(self._announcements)) as provider:
            batch_result = execute_live_research_official_batch_v2(
                batch_request,
                lookup=provider.discover,
                verify_discovery_receipt=provider.verify_discovery_receipt,
                fetch=fail_fetch,
            )
        return SimpleNamespace(batch_result=batch_result)


def _query_plan(
    *,
    organization_id: str,
    source_run_ref: str,
    mandate_ref: str,
) -> AccountDiscoveryQueryPlanV2:
    lineage = LiveResearchAgentLineageV2(
        organization_id=organization_id,
        team_run_id=source_run_ref,
        work_item_ref=f"team-work-item:{uuid.uuid4()}",
        mandate_ref=mandate_ref,
        mandate_content_hash="a" * 64,
        subject_ref=f"product-market-hypothesis:{uuid.uuid4()}:v1",
        subject_content_hash="b" * 64,
        prompt_bundle_version="live-research-prompts-v2",
        model_bundle_version="approved-model:qwen-plus",
        toolset_version="official-disclosure-discovery-v1",
        policy_bundle_version="live-research-agent-application.v2",
    )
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
        lineage=lineage,
        plan_ref="account-query-plan:automatic-round-tests",
        selected_hypothesis_ref=lineage.subject_ref,
        selected_hypothesis_hash=lineage.subject_content_hash,
        product_snapshot_ref="growth-product-snapshot:automatic-round-tests",
        product_snapshot_hash="c" * 64,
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


def _source_team_result(
    *,
    organization_ref: str,
    source_run_ref: str,
) -> LiveResearchTeamRunResultV1:
    work_item_refs = tuple(
        f"team-work-item:{uuid.uuid5(uuid.NAMESPACE_URL, source_run_ref + role.value)}"
        for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    )
    directives = tuple(
        LiveResearchRoleDirectiveV1(
            role=role,
            work_item_ref=work_item_ref,
            disposition=LiveResearchRoleDispositionV1.DEFER,
            reason_codes=("AUTOMATIC_ROUND_TEST_DEFERRED",),
            wake_event_type="UPSTREAM_REQUIREMENTS_CHANGED",
        )
        for role, work_item_ref in zip(
            LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
            work_item_refs,
            strict=True,
        )
    )
    admission = LiveResearchTeamRunAdmissionV1(
        organization_id=organization_ref,
        team_run_id=source_run_ref,
        admitted=True,
        reason_codes=("TEAM_RUN_ADMITTED",),
        role_directives=directives,
    )
    entries = tuple(
        LiveResearchRoleTimelineEntryV1(
            role=role,
            work_item_ref=work_item_ref,
            disposition=LiveResearchRoleDispositionV1.DEFER,
            started_ordinal=ordinal * 2 - 1,
            completed_ordinal=ordinal * 2,
            business_decision=LiveResearchBusinessDecisionV1.DEFER,
            reason_codes=("AUTOMATIC_ROUND_TEST_DEFERRED",),
            wake_event_type="UPSTREAM_REQUIREMENTS_CHANGED",
            model_request_count=0,
        )
        for ordinal, (role, work_item_ref) in enumerate(
            zip(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1, work_item_refs, strict=True),
            start=1,
        )
    )
    return LiveResearchTeamRunResultV1(
        organization_id=organization_ref,
        team_run_id=source_run_ref,
        admission=admission,
        timeline=LiveResearchTeamTimelineV1(
            entries=entries,
            model_request_count=0,
            research_provider_call_count=0,
        ),
        outcome=LiveResearchTeamOutcomeV1.NOOP,
        reason_codes=("AUTOMATIC_ROUND_TEST_NOOP",),
    )


def _create_graph(slug: str) -> _SchedulerGraph:
    now = timezone.now()
    organization = Organization.objects.create(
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
    scope = build_live_research_official_cycle_scope_v1()
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.LIVE,
        portfolio_scope=scope,
        allowed_product_ids=[str(uuid.uuid4())],
        excluded_product_ids=[],
        allowed_regions=["CN-JS"],
        blocked_regions=[],
        blocked_industries=[],
        allowed_account_types=["OEM"],
        allowed_channels=[],
        daily_delivery_limit=0,
        total_budget="0.00",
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
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-live-shadow-v1",
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        workflow_id=f"showra-growth-live-research-supervisor:{team.id}:epoch:1",
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.RUNNING,
        last_domain_revision=7,
    )
    team.active_runtime_binding = binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    source_run = TeamRun.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=mandate,
        mandate_version=mandate.version,
        limits={"deadline_seconds": 600},
        status=TeamRunStatus.COMPLETED,
        outcome=TeamRunOutcome.NOOP,
        child_workflow_id=f"initial-live-research-team:{uuid.uuid4()}:v2",
        usage={},
        deadline_at=now + timedelta(minutes=10),
        started_at=now - timedelta(minutes=2),
        completed_at=now - timedelta(minutes=1),
    )
    organization_ref = f"organization:{organization.id}"
    source_run_ref = f"team-run:{source_run.id}"
    mandate_ref = f"growth-mandate:{mandate.id}:v{mandate.version}"
    query_plan = _query_plan(
        organization_id=organization_ref,
        source_run_ref=source_run_ref,
        mandate_ref=mandate_ref,
    )
    query_hash = canonical_live_research_agent_hash(query_plan)
    document_authority, cycle_authority = resolve_live_research_official_authorities_v1(scope)
    assert cycle_authority is not None
    source_fetch_authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=document_authority,
        mandate_authority_hash=document_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{'d' * 64}",
    )
    authority = LiveResearchCycleAuthorityFenceV2(
        official_document_fetch_authority=document_authority,
        official_document_fetch_authority_ref=(
            f"official-document-fetch-authority:{document_authority.content_hash[:32]}"
        ),
        official_document_fetch_authority_hash=document_authority.content_hash,
        source_fetch_authority_ref=source_fetch_authority.authority_ref,
        source_fetch_authority_hash=source_fetch_authority.authority_hash,
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_ref=cycle_authority.authority_ref,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
        max_rounds_total=cycle_authority.max_rounds,
        max_search_calls_total=cycle_authority.max_search_calls_total,
        max_documents_total=cycle_authority.max_documents_total,
        max_issuer_verifications_total=cycle_authority.max_issuer_verifications_total,
        max_official_pdf_fetches_total=cycle_authority.max_official_pdf_fetches_total,
        max_source_verifier_model_requests_total=(
            cycle_authority.max_source_verifier_model_requests_total
        ),
    )
    planning_lineage = LiveResearchCycleLineageV2(
        source_team_run_ref=source_run_ref,
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=query_hash,
        query_plan_artifact_ref="agent-artifact:automatic-round-query",
        query_plan_artifact_hash=query_hash,
        query_plan_application_ref="artifact-application:automatic-round-query",
        query_plan_application_hash="e" * 64,
        risk_review_artifact_ref="agent-artifact:automatic-round-risk",
        risk_review_artifact_hash="f" * 64,
        risk_review_application_ref="artifact-application:automatic-round-risk",
        risk_review_application_hash="1" * 64,
    )
    planning_request = LiveResearchCyclePlanningRequestV2(
        organization_id=organization_ref,
        lineage=planning_lineage,
        authority=authority,
        provider_binding_ref="provider-binding:cninfo-official",
        provider_binding_hash=f"sha256:{'2' * 64}",
        variant_id=query_plan.variants[0].variant_id,
        allowed_regions=("CN-JS",),
        original_discovery_request={
            "query_terms": ("inner and outer rotors", "oil pump"),
            "date_from": date(2024, 1, 1),
            "date_to": date(2026, 8, 10),
            "max_results": 10,
        },
        max_rounds=3,
    )
    cycle_plan = build_live_research_cycle_plan_v2(planning_request)
    first_plan = build_live_research_round_plan_v2(cycle_plan, round_number=1)
    batch_request = LiveResearchOfficialBatchExecutionRequestV2(
        organization_id=organization_ref,
        team_run_id=source_run_ref,
        query_plan_ref=planning_lineage.query_plan_ref,
        query_plan_hash=planning_lineage.query_plan_hash,
        query_plan_artifact_ref=planning_lineage.query_plan_artifact_ref,
        query_plan_artifact_hash=planning_lineage.query_plan_artifact_hash,
        variant_id=planning_request.variant_id,
        allowed_regions=planning_request.allowed_regions,
        discovery_request=first_plan.window_template.discovery_request,
        discovery_document_limit=10,
        max_issuer_verifications=5,
        max_source_fetches=5,
        source_fetch_authority_ref=authority.source_fetch_authority_ref,
        source_fetch_authority_hash=authority.source_fetch_authority_hash,
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_ref=cycle_authority.authority_ref,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
    )

    def fail_fetch(_request):
        raise LiveResearchOfficialIssuerFetchError(
            "OFFICIAL_ISSUER_FETCH_FAILED",
            "deterministic no-evidence terminal",
        )

    announcements = [
        _announcement(
            rank,
            issuer_number=rank,
            published_on=first_plan.window_template.publication_window.date_to,
        )
        for rank in range(1, 11)
    ]
    with _provider(announcements) as provider:
        batch_result = execute_live_research_official_batch_v2(
            batch_request,
            lookup=provider.discover,
            verify_discovery_receipt=provider.verify_discovery_receipt,
            fetch=fail_fetch,
        )
    batch_result_ref = f"official-batch-result:{batch_result.result_hash[7:39]}"
    batch_body = {
        "schema_version": "showra.growth.live-research-discovery-round-batch-receipt.v2",
        "organization_id": organization_ref,
        "team_run_id": source_run_ref,
        "research_cycle_ref": cycle_plan.research_cycle_ref,
        "round_number": 1,
        "batch_result_ref": batch_result_ref,
        "batch_result_hash": batch_result.result_hash,
        "batch_result": batch_result,
        "source_verifier_plans": (),
        "search_provider_call_count": 1,
        "proposal_model_request_count": 0,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }
    batch_receipt_hash = canonical_sha256(
        {
            **batch_body,
            "batch_result": batch_result.model_dump(mode="json"),
            "source_verifier_plans": [],
        }
    )
    batch_receipt = LiveResearchDiscoveryRoundBatchReceiptV2(
        **batch_body,
        receipt_ref=(f"discovery-round-batch-receipt:{batch_receipt_hash[7:39]}"),
        receipt_hash=batch_receipt_hash,
    )
    first_snapshot = project_live_research_batch_round_snapshot_v2(
        cycle_plan,
        first_plan,
        batch_result,
        batch_result_ref=batch_result_ref,
    )
    decision = reduce_live_research_cycle_v2(
        LiveResearchCycleProgressV2(
            cycle_plan=cycle_plan,
            completed_rounds=(first_snapshot,),
        )
    )
    assert decision.action is LiveResearchRoundActionV1.ITERATE
    directive = decision.next_round_directive
    assert directive is not None
    source_request = LiveResearchOfficialSearchExecutionRequestV1(
        organization_id=organization_ref,
        team_run_id=source_run_ref,
        query_plan=query_plan,
        query_plan_artifact_ref=planning_lineage.query_plan_artifact_ref,
        query_plan_artifact_hash=query_hash,
        date_from=planning_request.original_discovery_request.date_from,
        date_to=planning_request.original_discovery_request.date_to,
        allowed_regions=planning_request.allowed_regions,
        official_public_document_fetch_authority=document_authority,
        official_public_document_fetch_authority_hash=document_authority.content_hash,
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
        source_fetch_authority=source_fetch_authority,
        max_target_fetches=5,
    )
    TeamWorkItem.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=source_run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=source_run,
        assigned_role=AgentRole.SOURCE_VERIFIER,
        work_type="LIVE_RESEARCH_SOURCE_VERIFIER",
        subject_type="GROWTH_MANDATE",
        subject_id=mandate.id,
        input_refs=[source_run_ref],
        required_artifact_schema={"type": "object"},
        idempotency_key=f"automatic-round-source-parent:{source_run.id}",
        priority=6,
        status="SUCCEEDED",
        attempt_count=1,
        max_attempts=1,
        not_before=now - timedelta(minutes=2),
        deadline_at=source_run.deadline_at,
        agent_definition_version="source-verifier-live-v3",
        prompt_version="source-verifier-prompts-v3",
        model_snapshot="live-research-team-model-bundle-v1",
        toolset_version="verified-evidence-no-tools-v3",
        output_artifact_ids=[],
    )
    next_run_id = deterministic_live_research_round_team_run_id_v2(
        research_cycle_ref=cycle_plan.research_cycle_ref,
        round_number=2,
    )
    team_result = _source_team_result(
        organization_ref=organization_ref,
        source_run_ref=source_run_ref,
    )
    next_input = LiveResearchDiscoveryRoundRunInputV2(
        organization_id=organization_ref,
        team_id=f"company-growth-team:{team.id}",
        runtime_binding_id=f"runtime-binding:{binding.id}",
        team_run_id=f"team-run:{next_run_id}",
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        mandate_ref=mandate_ref,
        mandate_version=mandate.version,
        mandate_content_hash=mandate_content_hash(mandate),
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
        research_cycle_plan=cycle_plan,
        completed_round_snapshots=(first_snapshot,),
        round_plan=directive.next_round_plan,
        source_team_run_ref=source_run_ref,
        source_team_run_result_ref=f"live-research-team-result:{source_run.id}",
        source_team_run_result_hash=canonical_payload_hash(team_result),
        source_query_plan_artifact_ref=planning_lineage.query_plan_artifact_ref,
        source_query_plan_artifact_hash=planning_lineage.query_plan_artifact_hash,
        source_risk_review_artifact_ref=planning_lineage.risk_review_artifact_ref,
        source_risk_review_artifact_hash=planning_lineage.risk_review_artifact_hash,
        source_execution_request=source_request,
        excluded_issuer_key_refs=directive.excluded_issuer_key_refs,
    )
    intent = build_live_research_round_scheduling_intent_v2(
        decision=decision,
        next_run_input=next_input,
        source_domain_revision=binding.last_domain_revision,
    )
    source_run.usage = {
        LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2: cycle_plan.model_dump(mode="json"),
        LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2: first_plan.model_dump(mode="json"),
        LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2: batch_receipt.model_dump(mode="json"),
        LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2: {},
        LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2: {},
        LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2: first_snapshot.model_dump(mode="json"),
        LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2: decision.model_dump(mode="json"),
        LIVE_RESEARCH_RESULT_USAGE_KEY_V1: team_result.model_dump(mode="json"),
        LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1: [
            {"request": source_request.model_dump(mode="json")}
        ],
    }
    source_run.result_refs = canonical_live_research_initial_cycle_result_refs_v2(
        team_run_id=source_run.id,
        result=team_result,
        batch=batch_receipt,
        snapshot=first_snapshot,
        decision=decision,
        terminals=(),
        scheduling_intent=intent,
    )
    source_run.save(update_fields=["usage", "result_refs", "updated_at"])
    record_live_research_round_scheduling_intent_v2(source_run, intent)
    return _SchedulerGraph(
        organization=organization,
        team=team,
        mandate=mandate,
        binding=binding,
        source_run=source_run,
        next_input=next_input,
    )


def _replace_initial_intent(
    graph: _SchedulerGraph,
    next_input: LiveResearchDiscoveryRoundRunInputV2,
) -> None:
    source_run = TeamRun.objects.get(pk=graph.source_run.id)
    decision = LiveResearchCycleDecisionV2.model_validate_json(
        json.dumps(
            source_run.usage[LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    intent = build_live_research_round_scheduling_intent_v2(
        decision=decision,
        next_run_input=next_input,
        source_domain_revision=graph.binding.last_domain_revision,
    )
    batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
        json.dumps(
            source_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    snapshot = project_live_research_batch_round_snapshot_v2(
        next_input.research_cycle_plan,
        build_live_research_round_plan_v2(
            next_input.research_cycle_plan,
            round_number=1,
        ),
        batch.batch_result,
        batch_result_ref=batch.batch_result_ref,
    )
    team_result = LiveResearchTeamRunResultV1.model_validate_json(
        json.dumps(
            source_run.usage[LIVE_RESEARCH_RESULT_USAGE_KEY_V1],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    usage = dict(source_run.usage)
    usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2] = intent.model_dump(mode="json")
    source_run.usage = usage
    source_run.result_refs = canonical_live_research_initial_cycle_result_refs_v2(
        team_run_id=source_run.id,
        result=team_result,
        batch=batch,
        snapshot=snapshot,
        decision=decision,
        terminals=(),
        scheduling_intent=intent,
    )
    source_run.save(update_fields=["usage", "result_refs", "updated_at"])


def test_materializer_atomically_creates_one_system_wake_and_dispatch_input(settings) -> None:
    settings.GROWTH_RUNTIME_AUTODISPATCH = False
    graph = _create_graph("automatic-round-materialization")

    first = materialize_live_research_round_intent_v2(graph.source_run.id)
    replay = materialize_live_research_round_intent_v2(graph.source_run.id)

    assert first is not None and replay == first
    assert first.state is LiveResearchRoundMaterializationStateV2.MATERIALIZED
    assert TeamRun.objects.filter(runtime_binding=graph.binding).count() == 2
    next_run = TeamRun.objects.get(pk=graph.next_input.team_run_id.removeprefix("team-run:"))
    assert next_run.usage[LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2] == (
        graph.next_input.model_dump(mode="json")
    )
    command = RuntimeCommand.objects.get(team_run=next_run)
    assert command.actor_type == CommandActorType.SYSTEM
    assert command.command_type == RuntimeCommandType.WAKE
    assert command.payload["runtime_lane"] == "AGENT_LED_LIVE_RESEARCH_V2"
    assert (
        command.payload["live_research_child_lane"] == LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2
    )
    assert RuntimeCommand.objects.filter(team_run=next_run).count() == 1
    outbox = RuntimeOutboxMessage.objects.get(command=command)
    assert RuntimeOutboxMessage.objects.filter(command=command).count() == 1

    prepared = tasks._claim_and_prepare(outbox.id)

    assert prepared is not None
    assert prepared.live_research_wake_command is not None
    assert prepared.live_research_wake_command.run_input == graph.next_input


def test_materializer_closes_when_source_reducer_ledger_is_missing() -> None:
    graph = _create_graph("automatic-round-missing-source-ledger")
    source_run = TeamRun.objects.get(pk=graph.source_run.id)
    usage = dict(source_run.usage)
    usage.pop(LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2)
    source_run.usage = usage
    source_run.save(update_fields=["usage", "updated_at"])

    receipt = materialize_live_research_round_intent_v2(source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_SOURCE_DECISION_LEDGER_INVALID"
    assert not RuntimeCommand.objects.filter(runtime_binding=graph.binding).exists()


def test_hash_valid_forged_iterate_intent_cannot_override_source_reducer() -> None:
    graph = _create_graph("automatic-round-forged-source-decision")
    source_run = TeamRun.objects.get(pk=graph.source_run.id)
    raw_decision = source_run.usage[LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2]
    original = LiveResearchCycleDecisionV2.model_validate_json(
        json.dumps(raw_decision, ensure_ascii=False, sort_keys=True)
    )
    decision_body = original.model_dump(
        mode="json",
        exclude={"decision_ref", "decision_hash"},
    )
    decision_body["reason_codes"] = ["FORGED_ITERATE_SOURCE_MISMATCH"]
    forged_hash = canonical_sha256(decision_body)
    forged = LiveResearchCycleDecisionV2.model_validate_json(
        json.dumps(
            {
                **decision_body,
                "decision_ref": f"official-cycle-decision:{forged_hash[7:39]}",
                "decision_hash": forged_hash,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    forged_intent = build_live_research_round_scheduling_intent_v2(
        decision=forged,
        next_run_input=graph.next_input,
        source_domain_revision=graph.binding.last_domain_revision,
    )
    team_result = LiveResearchTeamRunResultV1.model_validate_json(
        json.dumps(
            source_run.usage[LIVE_RESEARCH_RESULT_USAGE_KEY_V1],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
        json.dumps(
            source_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2],
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    snapshot = project_live_research_batch_round_snapshot_v2(
        graph.next_input.research_cycle_plan,
        build_live_research_round_plan_v2(
            graph.next_input.research_cycle_plan,
            round_number=1,
        ),
        batch.batch_result,
        batch_result_ref=batch.batch_result_ref,
    )
    usage = dict(source_run.usage)
    usage[LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2] = forged.model_dump(mode="json")
    usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2] = forged_intent.model_dump(
        mode="json"
    )
    source_run.usage = usage
    source_run.result_refs = canonical_live_research_initial_cycle_result_refs_v2(
        team_run_id=source_run.id,
        result=team_result,
        batch=batch,
        snapshot=snapshot,
        decision=forged,
        terminals=(),
        scheduling_intent=forged_intent,
    )
    source_run.save(update_fields=["usage", "result_refs", "updated_at"])

    receipt = materialize_live_research_round_intent_v2(source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_SOURCE_DECISION_LEDGER_INVALID"
    assert not RuntimeCommand.objects.filter(runtime_binding=graph.binding).exists()


@pytest.mark.parametrize("tamper", ["model", "source-request-budget"])
def test_materializer_rebuilds_full_initial_next_input_before_wake(tamper: str) -> None:
    graph = _create_graph(f"automatic-round-initial-input-drift-{tamper}")
    if tamper == "model":
        changed = graph.next_input.model_copy(
            update={"source_verifier_model_bundle_version": "approved-model:drifted"}
        )
    else:
        source_request = graph.next_input.source_execution_request.model_copy(
            update={
                "date_from": (
                    graph.next_input.source_execution_request.date_from + timedelta(days=1)
                )
            }
        )
        changed = graph.next_input.model_copy(update={"source_execution_request": source_request})
    changed = LiveResearchDiscoveryRoundRunInputV2.model_validate_json(changed.model_dump_json())
    _replace_initial_intent(graph, changed)

    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_SOURCE_DECISION_LEDGER_INVALID"
    assert not RuntimeCommand.objects.filter(runtime_binding=graph.binding).exists()


def test_cycle_source_database_outcome_must_remain_noop() -> None:
    graph = _create_graph("automatic-round-source-outcome-drift")
    TeamRun.objects.filter(pk=graph.source_run.id).update(outcome=TeamRunOutcome.PROGRESSED)

    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_SOURCE_RUN_NOT_COMPLETED"
    assert not RuntimeCommand.objects.filter(runtime_binding=graph.binding).exists()


@pytest.mark.parametrize(
    ("close_fence", "expected_reason"),
    (
        (
            lambda graph: TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
                desired_state=RuntimeDesiredState.PAUSED
            ),
            "AUTO_ROUND_BINDING_FENCE_CLOSED",
        ),
        (
            lambda graph: TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
                desired_state=RuntimeDesiredState.STOPPED
            ),
            "AUTO_ROUND_BINDING_FENCE_CLOSED",
        ),
        (
            lambda graph: GrowthMandate.objects.filter(pk=graph.mandate.id).update(
                status=MandateStatus.REVOKED
            ),
            "AUTO_ROUND_MANDATE_FENCE_CLOSED",
        ),
    ),
)
def test_pause_stop_or_revoke_committed_first_closes_without_wake(
    close_fence,
    expected_reason: str,
) -> None:
    graph = _create_graph(f"automatic-round-fence-{expected_reason.lower()}")
    close_fence(graph)

    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == expected_reason
    assert (
        RuntimeCommand.objects.filter(
            runtime_binding=graph.binding,
            command_type=RuntimeCommandType.WAKE,
        ).count()
        == 0
    )


def test_manual_unsettled_wake_committed_first_closes_auto_intent() -> None:
    graph = _create_graph("automatic-round-manual-wake-race")
    RuntimeCommand.objects.create(
        organization=graph.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=graph.binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=graph.team,
        runtime_binding=graph.binding,
        command_type=RuntimeCommandType.WAKE,
        idempotency_key="manual-wake-wins",
        request_hash="4" * 64,
        payload={"runtime_lane": "AGENT_LED_LIVE_RESEARCH_V2"},
        target_generation=graph.binding.generation,
        expected_state="WAKE_ACCEPTED",
        status=RuntimeCommandStatus.APPLIED,
        domain_revision=graph.binding.last_domain_revision,
        actor_type=CommandActorType.USER,
        actor_id="test-user",
    )

    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_CONFLICTING_WAKE_EXISTS"
    assert (
        RuntimeCommand.objects.filter(
            runtime_binding=graph.binding,
            command_type=RuntimeCommandType.WAKE,
        ).count()
        == 1
    )


def test_preexisting_deterministic_team_run_never_receives_an_automatic_wake() -> None:
    graph = _create_graph("automatic-round-preexisting-run")
    TeamRun.objects.create(
        id=graph.next_input.team_run_id.removeprefix("team-run:"),
        organization=graph.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=graph.binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=graph.team,
        runtime_binding=graph.binding,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=graph.mandate,
        mandate_version=graph.mandate.version,
        status=TeamRunStatus.COMPLETED,
        outcome=TeamRunOutcome.NOOP,
        child_workflow_id=f"tampered-preexisting:{uuid.uuid4()}",
        usage={},
        result_refs=[],
        deadline_at=timezone.now() + timedelta(minutes=5),
        completed_at=timezone.now(),
    )

    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_TEAM_RUN_PREEXISTS"
    assert not RuntimeCommand.objects.filter(
        runtime_binding=graph.binding,
        command_type=RuntimeCommandType.WAKE,
    ).exists()


def test_open_team_run_backpressure_closes_without_automatic_wake() -> None:
    graph = _create_graph("automatic-round-open-run-backpressure")
    TeamRun.objects.create(
        organization=graph.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=graph.binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=graph.team,
        runtime_binding=graph.binding,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=graph.mandate,
        mandate_version=graph.mandate.version,
        status=TeamRunStatus.RUNNING,
        outcome="",
        child_workflow_id=f"already-open-team-run:{uuid.uuid4()}",
        usage={},
        result_refs=[],
        deadline_at=timezone.now() + timedelta(minutes=5),
        started_at=timezone.now(),
    )

    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_BACKPRESSURE"
    assert not RuntimeCommand.objects.filter(
        runtime_binding=graph.binding,
        command_type=RuntimeCommandType.WAKE,
    ).exists()


def test_network_begun_claim_survives_commit_loss_without_second_provider_call() -> None:
    graph = _create_graph("automatic-round-network-begun-crash")
    receipt = materialize_live_research_round_intent_v2(graph.source_run.id)
    assert receipt is not None

    class _CrashAfterIoExecutor:
        calls = 0

        def execute(self, _request, *, excluded_issuer_key_refs=()):
            self.calls += 1
            assert excluded_issuer_key_refs == graph.next_input.excluded_issuer_key_refs
            raise RuntimeError("simulated activity completion loss after provider I/O")

    executor = _CrashAfterIoExecutor()
    port = DjangoPostgresLiveResearchDiscoveryRoundPortV2(official_batch_executor=executor)

    with pytest.raises(RuntimeError, match="completion loss"):
        async_to_sync(port.execute_round_batch)(graph.next_input)
    with pytest.raises(
        LiveResearchDiscoveryRoundPortError,
        match="DISCOVERY_ROUND_BATCH_ALREADY_BEGUN",
    ):
        async_to_sync(port.execute_round_batch)(graph.next_input)

    assert executor.calls == 1


def test_tampered_verifier_claim_fails_before_admission_or_model_side_effects() -> None:
    graph = _create_graph("automatic-round-verifier-claim-tamper")
    materialized = materialize_live_research_round_intent_v2(graph.source_run.id)
    assert materialized is not None
    round_port = DjangoPostgresLiveResearchDiscoveryRoundPortV2(
        official_batch_executor=_NoEvidenceBatchExecutor(graph.next_input)
    )
    batch = async_to_sync(round_port.execute_round_batch)(graph.next_input)
    account_work_item = TeamWorkItem.objects.get(
        team_run_id=graph.next_input.team_run_id.removeprefix("team-run:"),
        assigned_role=AgentRole.ACCOUNT_RESEARCHER,
    )
    verifier_work_item_id = uuid.uuid4()
    run_input = SourceVerifierRunInputV3(
        organization_id=graph.next_input.organization_id,
        team_id=graph.next_input.team_id,
        runtime_binding_id=graph.next_input.runtime_binding_id,
        team_run_id=graph.next_input.team_run_id,
        activation_epoch=graph.next_input.activation_epoch,
        binding_generation=graph.next_input.binding_generation,
        mandate_ref=graph.next_input.mandate_ref,
        mandate_version=graph.next_input.mandate_version,
        mandate_content_hash=graph.next_input.mandate_content_hash,
        study_ref=(
            f"official-round-verification:{graph.next_input.round_plan.round_plan_hash[7:39]}"
        ),
        candidate_observation_ref=f"search-candidate-observation:{uuid.uuid4()}",
        search_run_ref=f"search-run:{uuid.uuid4()}",
        account_researcher_work_item_ref=f"team-work-item:{account_work_item.id}",
        source_verifier_work_item_ref=f"team-work-item:{verifier_work_item_id}",
        evidence_index_ref="source-verifier-evidence-index:claim-tamper",
        evidence_index_hash="4" * 64,
        source_policy_set_ref="source-policy-set:official-public-documents-v1",
        source_policy_set_hash="5" * 64,
        model_bundle_version="approved-model:qwen-plus",
    )
    run_input_hash = canonical_payload_hash(run_input)
    plan_body = {
        "schema_version": "showra.growth.live-research-round-source-verifier-plan.v2",
        "issuer_key_ref": "cninfo-unverified-issuer:claim-tamper",
        "issuer_terminal_result_ref": "official-issuer-terminal:claim-tamper",
        "issuer_terminal_result_hash": f"sha256:{'6' * 64}",
        "evidence_index_ref": run_input.evidence_index_ref,
        "evidence_index_hash": run_input.evidence_index_hash,
        "run_input": run_input.model_dump(mode="json"),
        "run_input_ref": f"source-verifier-run-input:{run_input_hash[:32]}",
        "run_input_hash": run_input_hash,
    }
    plan_hash = canonical_sha256(plan_body)
    plan = LiveResearchDiscoveryRoundSourceVerifierPlanV2.model_validate_json(
        json.dumps(
            {
                **plan_body,
                "plan_ref": f"round-source-verifier-plan:{plan_hash[7:39]}",
                "plan_hash": plan_hash,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    receipt_body = batch.model_dump(
        mode="json",
        exclude={"receipt_ref", "receipt_hash"},
    )
    receipt_body["source_verifier_plans"] = [plan.model_dump(mode="json")]
    receipt_hash = canonical_sha256(receipt_body)
    injected_batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
        json.dumps(
            {
                **receipt_body,
                "receipt_ref": (f"discovery-round-batch-receipt:{receipt_hash[7:39]}"),
                "receipt_hash": receipt_hash,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    bad_claim_body = {
        "schema_version": "showra.growth.live-research-round-source-verifier-claim.v2",
        "organization_id": run_input.organization_id,
        "team_run_id": run_input.team_run_id,
        "issuer_key_ref": plan.issuer_key_ref,
        "plan_ref": "round-source-verifier-plan:different-valid-claim",
        "plan_hash": f"sha256:{'7' * 64}",
        "state": "BEGUN",
        "model_request_limit": 1,
    }
    bad_claim_hash = canonical_sha256(bad_claim_body)
    bad_claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2(
        **bad_claim_body,
        claim_ref=f"round-source-verifier-claim:{bad_claim_hash[7:39]}",
        claim_hash=bad_claim_hash,
    )
    team_run = TeamRun.objects.get(pk=graph.next_input.team_run_id.removeprefix("team-run:"))
    usage = dict(team_run.usage)
    usage[LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2] = injected_batch.model_dump(
        mode="json"
    )
    usage[LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2] = {
        plan.issuer_key_ref: bad_claim.model_dump(mode="json")
    }
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])

    with pytest.raises(
        SourceVerifierDjangoPortError,
        match="DISCOVERY_SOURCE_VERIFIER_CLAIM_INVALID",
    ):
        DjangoDiscoveryRoundSourceVerifierRuntimePortV3()._admit_run(run_input)

    team_run.refresh_from_db()
    assert DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2 not in team_run.usage
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 0
    assert ArtifactApplication.objects.filter(artifact__team_run=team_run).count() == 0


@pytest.mark.parametrize("tamper", ["artifact", "application"])
def test_successful_verifier_terminal_requires_exact_postgres_closure(
    tamper: str,
) -> None:
    graph = _create_graph(f"automatic-round-verifier-db-closure-{tamper}")
    materialized = materialize_live_research_round_intent_v2(graph.source_run.id)
    assert materialized is not None
    team_run = TeamRun.objects.get(pk=graph.next_input.team_run_id.removeprefix("team-run:"))
    candidate_id = uuid.uuid4()
    issuer_ref = f"cninfo-unverified-issuer:{'7' * 32}"
    evidence_index_ref = f"source-verifier-evidence-index:{uuid.uuid4()}"
    work_item = TeamWorkItem.objects.create(
        organization=graph.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=team_run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        assigned_role=AgentRole.SOURCE_VERIFIER,
        work_type="LIVE_RESEARCH_ROUND_SOURCE_VERIFIER",
        subject_type="GROWTH_MANDATE",
        subject_id=graph.mandate.id,
        input_refs=[issuer_ref, evidence_index_ref],
        required_artifact_schema={"schema_version": SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3},
        idempotency_key=f"verifier-db-closure:{team_run.id}:{tamper}",
        priority=11,
        status=TeamWorkItemStatus.SUCCEEDED,
        attempt_count=1,
        max_attempts=1,
        not_before=timezone.now() - timedelta(minutes=1),
        deadline_at=team_run.deadline_at,
        agent_definition_version="source-verifier-live-v3",
        prompt_version="source-verifier-prompts-v3",
        model_snapshot="approved-model:qwen-plus",
        toolset_version="verified-evidence-no-tools-v3",
        output_artifact_ids=[],
    )
    candidate_ref = f"search-candidate-observation:{candidate_id}"
    child_input = SourceVerifierRunInputV3.model_construct(
        organization_id=f"organization:{graph.organization.id}",
        team_id=f"company-growth-team:{graph.team.id}",
        team_run_id=f"team-run:{team_run.id}",
        study_ref="official-round-verification:focused-db-closure",
        source_verifier_work_item_ref=f"team-work-item:{work_item.id}",
        candidate_observation_ref=candidate_ref,
        search_run_ref=f"search-run:{uuid.uuid4()}",
        account_researcher_work_item_ref=f"team-work-item:{uuid.uuid4()}",
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash="3" * 64,
        prompt_bundle_version=work_item.prompt_version,
        model_bundle_version=work_item.model_snapshot,
    )
    payload = SourceVerificationArtifactV3(
        organization_id=child_input.organization_id,
        team_run_id=child_input.team_run_id,
        source_verifier_work_item_ref=child_input.source_verifier_work_item_ref,
        candidate_observation_ref=child_input.candidate_observation_ref,
        search_run_ref=child_input.search_run_ref,
        evidence_index_ref=child_input.evidence_index_ref,
        evidence_index_hash=child_input.evidence_index_hash,
        prompt_bundle_version=child_input.prompt_bundle_version,
        model_bundle_version=child_input.model_bundle_version,
        source_fetch_attempt_refs=(),
        evidence_snapshot_refs=(),
        evidence_content_hashes=(),
        predicate_proposals=tuple(
            SourceVerifierPredicateProposalV3(
                predicate=predicate,
                status=SourceVerifierProposalStatusV3.UNKNOWN,
                reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
            )
            for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        ),
        reason_codes=(
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
        ),
    )
    artifact_hash = canonical_payload_hash(payload)
    artifact = AgentArtifact.objects.create(
        organization=graph.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=team_run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        work_item=work_item,
        producer_role=AgentRole.SOURCE_VERIFIER,
        artifact_type="SOURCE_VERIFICATION",
        schema_version=SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
        structured_payload=payload.model_dump(mode="json"),
        source_refs=[
            child_input.search_run_ref,
            child_input.candidate_observation_ref,
            child_input.account_researcher_work_item_ref,
            child_input.source_verifier_work_item_ref,
            child_input.evidence_index_ref,
        ],
        evidence_refs=[],
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot=work_item.model_snapshot,
        prompt_version=work_item.prompt_version,
        toolset_version=work_item.toolset_version,
        policy_version=SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
        status=AgentArtifactStatus.ACCEPTED,
        reason_codes=list(payload.reason_codes),
        content_hash=artifact_hash,
    )
    application = ArtifactApplication.objects.create(
        organization=graph.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=team_run.correlation_id,
        simulation=False,
        scenario_id=None,
        artifact=artifact,
        application_type=SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
        target_entity_type=SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
        target_entity_id=candidate_id,
        target_version=1,
        application_service_version=SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
        policy_version=SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
    )
    work_item.output_artifact_ids = [str(artifact.id)]
    work_item.save(update_fields=["output_artifact_ids", "updated_at"])
    artifact_receipt = SourceVerificationArtifactRefV3(
        organization_id=child_input.organization_id,
        team_run_id=child_input.team_run_id,
        source_verifier_work_item_ref=child_input.source_verifier_work_item_ref,
        candidate_observation_ref=child_input.candidate_observation_ref,
        artifact_ref=f"agent-artifact:{artifact.id}",
        content_hash=artifact.content_hash,
    )
    application_receipt = SourceVerifierApplicationReceiptV3(
        organization_id=child_input.organization_id,
        team_run_id=child_input.team_run_id,
        candidate_observation_ref=child_input.candidate_observation_ref,
        artifact_ref=artifact_receipt.artifact_ref,
        artifact_content_hash=artifact_receipt.content_hash,
        application_ref=f"artifact-application:{application.id}",
        status=SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED,
        proposal_application_recorded=True,
        reason_codes=("FETCH_VERIFIED_PROPOSAL_RECORDED",),
    )
    artifact_key_hash = hashlib.sha256(
        f"{child_input.team_run_id}:{artifact_hash}".encode()
    ).hexdigest()[:32]
    artifact_write = SourceVerificationArtifactWriteV3(
        organization_id=child_input.organization_id,
        team_id=child_input.team_id,
        team_run_id=child_input.team_run_id,
        source_verifier_work_item_ref=child_input.source_verifier_work_item_ref,
        candidate_observation_ref=child_input.candidate_observation_ref,
        structured_output=payload,
        content_hash=artifact_hash,
        idempotency_key=f"source-verifier-artifact:{artifact_key_hash}",
    )
    application_key_hash = hashlib.sha256(
        (f"{child_input.team_run_id}:{artifact_receipt.artifact_ref}:{artifact_hash}").encode()
    ).hexdigest()[:32]
    application_request = SourceVerifierApplicationRequestV3(
        organization_id=child_input.organization_id,
        team_run_id=child_input.team_run_id,
        candidate_observation_ref=child_input.candidate_observation_ref,
        artifact_ref=artifact_receipt.artifact_ref,
        artifact_content_hash=artifact_hash,
        idempotency_key=f"source-verifier-application:{application_key_hash}",
    )
    usage = dict(team_run.usage)
    usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2] = {
        artifact_write.idempotency_key: {
            "request_hash": canonical_payload_hash(artifact_write),
            "receipt": artifact_receipt.model_dump(mode="json"),
        }
    }
    usage[DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2] = {
        application_request.idempotency_key: {
            "request_hash": canonical_payload_hash(application_request),
            "receipt": application_receipt.model_dump(mode="json"),
        }
    }
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])
    plan = LiveResearchDiscoveryRoundSourceVerifierPlanV2.model_construct(
        issuer_key_ref=issuer_ref,
        run_input=child_input,
    )
    result = SourceVerifierRunResultV3.model_construct(
        artifact_ref=artifact_receipt,
        application_receipt=application_receipt,
    )
    locked = _LockedRoundGraphV2(
        organization=graph.organization,
        team_run=team_run,
        binding=graph.binding,
        mandate=graph.mandate,
        run_input=graph.next_input,
    )
    _assert_persisted_source_verifier_success_v2(
        graph=locked,
        plan=plan,
        result=result,
    )
    if tamper == "artifact":
        AgentArtifact.objects.filter(pk=artifact.id).update(status=AgentArtifactStatus.REJECTED)
    else:
        ArtifactApplication.objects.filter(pk=application.id).update(
            policy_version="source-verifier-proposal-policy-drifted"
        )

    with pytest.raises(
        LiveResearchDiscoveryRoundPortError,
        match="DISCOVERY_ROUND_VERIFIER_PERSISTED_CLOSURE_DRIFTED",
    ):
        _assert_persisted_source_verifier_success_v2(
            graph=locked,
            plan=plan,
            result=result,
        )


def test_finalize_commit_loss_replays_closed_result_and_exact_intent_closure() -> None:
    graph = _create_graph("automatic-round-finalize-commit-loss")
    materialized = materialize_live_research_round_intent_v2(graph.source_run.id)
    assert materialized is not None
    publication_date = graph.next_input.round_plan.window_template.publication_window.date_to
    announcements = tuple(
        _announcement(
            rank,
            issuer_number=100 + rank,
            published_on=publication_date,
        )
        for rank in range(1, 11)
    )
    port = DjangoPostgresLiveResearchDiscoveryRoundPortV2(
        official_batch_executor=_NoEvidenceBatchExecutor(
            graph.next_input,
            announcements=announcements,
        )
    )
    batch = async_to_sync(port.execute_round_batch)(graph.next_input)
    assert batch.source_verifier_plans == ()
    finalize_request = LiveResearchDiscoveryRoundFinalizeRequestV2(
        run_input=graph.next_input,
        batch_receipt=batch,
        source_verifier_terminals=(),
    )

    first = port._finalize_round(finalize_request)
    assert first.cycle_decision.action is LiveResearchRoundActionV1.ITERATE
    team_run = TeamRun.objects.get(pk=graph.next_input.team_run_id.removeprefix("team-run:"))
    raw_intent = team_run.usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2]
    intent_ref = raw_intent["intent_ref"]
    assert team_run.result_refs == canonical_live_research_discovery_round_result_refs_v2(
        result=first,
        batch=batch,
        scheduling_intent=(
            build_live_research_round_scheduling_intent_v2(
                decision=first.cycle_decision,
                next_run_input=(
                    LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
                        json.dumps(
                            raw_intent["next_run_input"],
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    )
                ),
                source_domain_revision=raw_intent["source_domain_revision"],
            )
        ),
    )
    assert graph.next_input.research_cycle_plan.research_cycle_ref in team_run.result_refs
    assert graph.next_input.round_plan.round_plan_ref in team_run.result_refs
    assert intent_ref in team_run.result_refs

    TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
        desired_state=RuntimeDesiredState.STOPPED,
        observed_state=RuntimeObservedState.DEGRADED,
    )
    replay = port._finalize_round(finalize_request)
    assert replay == first

    team_run.result_refs = list(reversed(team_run.result_refs))
    team_run.save(update_fields=["result_refs", "updated_at"])
    with pytest.raises(
        LiveResearchDiscoveryRoundPortError,
        match="DISCOVERY_ROUND_RESULT_CLOSURE_DRIFTED",
    ):
        port._finalize_round(finalize_request)


def _finalized_second_round(
    slug: str,
) -> tuple[
    _SchedulerGraph,
    TeamRun,
    LiveResearchDiscoveryRoundBatchReceiptV2,
]:
    graph = _create_graph(slug)
    first_receipt = materialize_live_research_round_intent_v2(graph.source_run.id)
    assert first_receipt is not None
    RuntimeCommand.objects.filter(
        team_run_id=graph.next_input.team_run_id.removeprefix("team-run:")
    ).update(status=RuntimeCommandStatus.APPLIED)
    publication_date = graph.next_input.round_plan.window_template.publication_window.date_to
    announcements = tuple(
        _announcement(
            rank,
            issuer_number=200 + rank,
            published_on=publication_date,
        )
        for rank in range(1, 11)
    )
    port = DjangoPostgresLiveResearchDiscoveryRoundPortV2(
        official_batch_executor=_NoEvidenceBatchExecutor(
            graph.next_input,
            announcements=announcements,
        )
    )
    batch = async_to_sync(port.execute_round_batch)(graph.next_input)
    result = port._finalize_round(
        LiveResearchDiscoveryRoundFinalizeRequestV2(
            run_input=graph.next_input,
            batch_receipt=batch,
            source_verifier_terminals=(),
        )
    )
    assert result.cycle_decision.action is LiveResearchRoundActionV1.ITERATE
    source_run = TeamRun.objects.get(pk=graph.next_input.team_run_id.removeprefix("team-run:"))
    return graph, source_run, batch


def test_valid_continuation_reducer_closure_materializes_round_three() -> None:
    graph, source_run, _batch = _finalized_second_round("automatic-round-valid-continuation-source")

    receipt = materialize_live_research_round_intent_v2(source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.MATERIALIZED
    assert TeamRun.objects.filter(runtime_binding=graph.binding).count() == 3
    assert RuntimeCommand.objects.filter(runtime_binding=graph.binding).count() == 2


@pytest.mark.parametrize(
    "tamper",
    ["extra-claim", "result-refs-order", "next-input-model"],
)
def test_continuation_source_settlement_drift_closes_without_round_three(
    tamper: str,
) -> None:
    graph, source_run, _batch = _finalized_second_round(
        f"automatic-round-continuation-drift-{tamper}"
    )
    if tamper == "extra-claim":
        usage = dict(source_run.usage)
        usage[LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2] = {
            "cninfo-unverified-issuer:unexpected": {"forged": True}
        }
        source_run.usage = usage
        source_run.save(update_fields=["usage", "updated_at"])
    elif tamper == "result-refs-order":
        source_run.result_refs = list(reversed(source_run.result_refs))
        source_run.save(update_fields=["result_refs", "updated_at"])
    else:
        raw_intent = source_run.usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2]
        original = LiveResearchRoundSchedulingIntentV2.model_validate_json(
            json.dumps(raw_intent, ensure_ascii=False, sort_keys=True)
        )
        changed_input = LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
            original.next_run_input.model_copy(
                update={"source_verifier_model_bundle_version": "approved-model:drifted"}
            ).model_dump_json()
        )
        changed_intent = build_live_research_round_scheduling_intent_v2(
            decision=original.decision,
            next_run_input=changed_input,
            source_domain_revision=original.source_domain_revision,
        )
        typed_result = LiveResearchDiscoveryRoundResultV2.model_validate_json(
            json.dumps(
                source_run.usage["live_research_discovery_round_result_v2"],
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        usage = dict(source_run.usage)
        usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2] = changed_intent.model_dump(
            mode="json"
        )
        source_run.usage = usage
        source_run.result_refs = canonical_live_research_discovery_round_result_refs_v2(
            result=typed_result,
            batch=_batch,
            scheduling_intent=changed_intent,
        )
        source_run.save(update_fields=["usage", "result_refs", "updated_at"])

    receipt = materialize_live_research_round_intent_v2(source_run.id)

    assert receipt is not None
    assert receipt.state is LiveResearchRoundMaterializationStateV2.CLOSED
    assert receipt.reason_code == "AUTO_ROUND_SOURCE_DECISION_LEDGER_INVALID"
    assert TeamRun.objects.filter(runtime_binding=graph.binding).count() == 2
    assert RuntimeCommand.objects.filter(runtime_binding=graph.binding).count() == 1


def test_reconciler_filters_history_and_closes_one_malformed_intent_only_once() -> None:
    graph = _create_graph("automatic-round-reconcile-good")
    for index in range(3):
        TeamRun.objects.create(
            organization=graph.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=graph.binding.correlation_id,
            simulation=False,
            scenario_id=None,
            team=graph.team,
            runtime_binding=graph.binding,
            trigger_type=TeamRunTriggerType.SCHEDULED,
            mandate=graph.mandate,
            mandate_version=graph.mandate.version,
            status=TeamRunStatus.COMPLETED,
            outcome=TeamRunOutcome.NOOP,
            child_workflow_id=f"historical-no-intent:{uuid.uuid4()}:{index}",
            usage={},
            deadline_at=timezone.now() + timedelta(minutes=5),
            completed_at=timezone.now() - timedelta(minutes=10 + index),
        )
    malformed = TeamRun.objects.create(
        organization=graph.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=graph.binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=graph.team,
        runtime_binding=graph.binding,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=graph.mandate,
        mandate_version=graph.mandate.version,
        status=TeamRunStatus.COMPLETED,
        outcome=TeamRunOutcome.NOOP,
        child_workflow_id=f"malformed-round-intent:{uuid.uuid4()}",
        usage={LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2: {"bad": True}},
        deadline_at=timezone.now() + timedelta(minutes=5),
        completed_at=timezone.now() - timedelta(minutes=20),
    )

    first_count = reconcile_pending_live_research_round_intents_v2(batch_size=2)
    second_count = reconcile_pending_live_research_round_intents_v2(batch_size=2)

    malformed.refresh_from_db()
    assert first_count == 2
    assert second_count == 0
    assert LIVE_RESEARCH_ROUND_MATERIALIZATION_USAGE_KEY_V2 in malformed.usage
    assert (
        AuditEvent.objects.filter(
            organization=graph.organization,
            action="growth_team.automatic_research_round.intent_rejected",
            entity_id=malformed.id,
        ).count()
        == 1
    )
    assert (
        RuntimeCommand.objects.filter(
            runtime_binding=graph.binding,
            command_type=RuntimeCommandType.WAKE,
        ).count()
        == 1
    )
