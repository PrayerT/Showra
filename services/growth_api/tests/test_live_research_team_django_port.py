from __future__ import annotations

import hashlib
from datetime import timedelta
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, transaction
from django.utils import timezone

from growth_runtime import live_research_team_django_port
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    AccountDiscoverySourceTypeV2,
    GrowthLeadDecisionV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    LiveResearchAgentLineageV2,
    MarketResearchFitV2,
    MarketResearchReviewV2,
    QueryPlanRiskDecisionV2,
    QueryPlanRiskReviewV2,
    RoundMetricsProjectionV2,
    RoundStrategyActionV2,
    RoundStrategyProposalV2,
    SafeProductCandidateProjectionV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_research_official_cycle_scope_v1,
)
from growth_runtime.live_research_product_truth_contracts import (
    LiveResearchCatalogCallCountsV1,
    LiveResearchProductTruthAssessmentReceiptV1,
    LiveResearchProductTruthExcludedCountsV1,
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthStatusCountsV1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_research_team_agents import (
    LiveAccountResearcherInputV2,
    LiveExperimentManagerInputV2,
    LiveGrowthLeadInputV2,
    LiveMarketResearcherInputV2,
    LivePortfolioStrategistInputV2,
    LiveQueryPlanRiskReviewerInputV2,
    LiveResearchAgentExecutionInputV2,
    LiveResearchAgentInputLoadRequestV2,
    LiveResearchAgentProposalWriteV2,
    LiveResearchAgentStageApplyRequestV2,
    LiveResearchSearchStageReceiptV2,
    LiveResearchSearchStageRequestV2,
    LiveSourceVerifierChildBridgeV2,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchBusinessDecisionV1,
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionRequestV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleExecutionRequestV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunAdmissionV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTerminalRequestV2,
    LiveResearchTeamTerminalStatusV2,
    LiveResearchTeamTimelineV1,
)
from growth_runtime.live_research_team_django_port import (
    DjangoPostgresLiveResearchTeamRuntimePortV1,
    LiveResearchTeamPersistenceConflict,
    ResolvedLiveResearchSubjectV1,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from growth_runtime.source_verifier_contracts import SourceVerifierRunInputV3
from market_research.models import SearchRun
from organizations.models import Organization, OrganizationStatus, OrganizationType
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    EpistemicClassification,
    ExecutionProfile,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2
from teams.services import control_team

pytestmark = pytest.mark.django_db


class _SubjectResolver:
    def __init__(self, subject: ResolvedLiveResearchSubjectV1) -> None:
        self.subject = subject
        self.calls = 0

    def resolve(self, run_input: LiveResearchTeamRunInputV1) -> ResolvedLiveResearchSubjectV1:
        self.calls += 1
        return self.subject


class _AdmissionPolicy:
    def __init__(
        self,
        *,
        first_role_runs: bool = False,
        run_roles: set[LiveResearchTeamRoleV1] | None = None,
    ) -> None:
        self.first_role_runs = first_role_runs
        self.run_roles = run_roles
        self.calls = 0

    def admit(
        self,
        run_input: LiveResearchTeamRunInputV1,
        subject: ResolvedLiveResearchSubjectV1,
    ) -> LiveResearchTeamRunAdmissionV1:
        del subject
        self.calls += 1
        directives = []
        for ordinal, item in enumerate(run_input.role_work_items, start=1):
            disposition = (
                LiveResearchRoleDispositionV1.RUN
                if (self.first_role_runs and ordinal == 1)
                or (self.run_roles is not None and item.role in self.run_roles)
                else LiveResearchRoleDispositionV1.DEFER
            )
            directives.append(
                LiveResearchRoleDirectiveV1(
                    role=item.role,
                    work_item_ref=item.work_item_ref,
                    disposition=disposition,
                    reason_codes=(
                        "ROLE_AGENT_ARTIFACT_REQUIRED"
                        if disposition == LiveResearchRoleDispositionV1.RUN
                        else "ROLE_WAITING_FOR_RESEARCH_GATE",
                    ),
                    wake_event_type=(
                        None
                        if disposition == LiveResearchRoleDispositionV1.RUN
                        else "LIVE_RESEARCH_GATE_UPDATED"
                    ),
                )
            )
        return LiveResearchTeamRunAdmissionV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            admitted=True,
            reason_codes=("LIVE_RESEARCH_TEAM_SCOPE_ADMITTED",),
            role_directives=tuple(directives),
        )


def _graph(*, slug: str, blocked_industries: list[str] | None = None):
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
    now = timezone.now()
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.LIVE,
        portfolio_scope=build_live_research_official_cycle_scope_v1(
            monetary_cost_limit_micros=2_000_000,
        ),
        allowed_product_ids=[str(uuid4())],
        excluded_product_ids=[],
        allowed_regions=["CN-JS"],
        blocked_regions=[],
        blocked_industries=blocked_industries or [],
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
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        workflow_id=f"live-research-supervisor:{team.id}:epoch:1",
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.RUNNING,
    )
    team.active_runtime_binding = binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    subject_id = uuid4()
    subject = ResolvedLiveResearchSubjectV1(
        subject_ref=f"product-market-hypothesis:{subject_id}:v1",
        subject_content_hash="b" * 64,
        subject_type="PRODUCT_MARKET_HYPOTHESIS",
        subject_id=subject_id,
        subject_version=1,
    )
    run_id = uuid4()
    run_input = LiveResearchTeamRunInputV1(
        organization_id=f"organization:{organization.id}",
        team_id=f"company-growth-team:{team.id}",
        runtime_binding_id=f"runtime-binding:{binding.id}",
        team_run_id=f"team-run:{run_id}",
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        mandate_ref=f"growth-mandate:{mandate.id}:v{mandate.version}",
        mandate_version=mandate.version,
        mandate_content_hash=mandate_content_hash(mandate),
        subject_ref=subject.subject_ref,
        subject_content_hash=subject.subject_content_hash,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:{uuid4()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )
    return organization, mandate, binding, subject, run_input


def _current_degraded_recovery(
    *,
    actor,
    slug: str,
) -> tuple[
    Organization,
    GrowthMandate,
    TeamRuntimeBinding,
    ResolvedLiveResearchSubjectV1,
    LiveResearchTeamRunInputV1,
    RuntimeCommand,
]:
    organization, mandate, binding, _, _ = _graph(slug=slug)
    team = binding.team
    binding.observed_state = RuntimeObservedState.DEGRADED
    binding.save(update_fields=["observed_state", "updated_at"])
    team.status = TeamStatus.DEGRADED
    team.degraded_reason = "TEMPORAL_SUPERVISOR_DEGRADED"
    team.save(update_fields=["status", "degraded_reason", "updated_at"])
    command = control_team(
        organization=organization,
        actor=actor,
        command_type=RuntimeCommandType.WAKE,
        idempotency_key=f"{slug}-recovery-wake",
    )
    frozen_run_input = LiveResearchTeamRunInputV1.model_validate(
        command.payload["live_research_run_input"]
    )
    product_truth_receipt = LiveResearchProductTruthReceiptV1(
        organization_id=frozen_run_input.organization_id,
        team_id=frozen_run_input.team_id,
        runtime_binding_id=frozen_run_input.runtime_binding_id,
        requesting_team_run_ref=frozen_run_input.team_run_id,
        activation_epoch=frozen_run_input.activation_epoch,
        binding_generation=frozen_run_input.binding_generation,
        mandate_ref=frozen_run_input.mandate_ref,
        mandate_version=frozen_run_input.mandate_version,
        mandate_content_hash=frozen_run_input.mandate_content_hash,
        official_public_document_fetch_authority=(
            frozen_run_input.official_public_document_fetch_authority
        ),
        official_public_document_fetch_authority_hash=(
            frozen_run_input.official_public_document_fetch_authority_hash
        ),
        official_research_cycle_authority=(frozen_run_input.official_research_cycle_authority),
        official_research_cycle_authority_hash=(
            frozen_run_input.official_research_cycle_authority_hash
        ),
        effective_operator_ref=f"user:{uuid4()}",
        operator_authorization="AUTHORIZED_OPERATOR",
        materialization_team_run_ref=f"team-run:{uuid4()}",
        portfolio_snapshot_ref=f"portfolio-snapshot:{uuid4()}",
        portfolio_snapshot_hash=f"sha256:{'c' * 64}",
        assessments=(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref=f"product-promotion-assessment:{uuid4()}",
                content_hash=f"sha256:{'d' * 64}",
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
            fetch_portfolio_page=0,
            fetch_product_snapshot=0,
            fetch_product_evidence=0,
            fetch_product_event_page=0,
            total=0,
        ),
        portfolio_admitted=True,
        reason_codes=("LIVE_PRODUCT_TRUTH_READY",),
    )
    run_input = frozen_run_input.model_copy(update={"product_truth_receipt": product_truth_receipt})
    subject = ResolvedLiveResearchSubjectV1(
        subject_ref=run_input.subject_ref,
        subject_content_hash=run_input.subject_content_hash,
        subject_type="GROWTH_MANDATE",
        subject_id=mandate.id,
        subject_version=mandate.version,
    )
    return organization, mandate, binding, subject, run_input, command


def _role_key(
    run_input: LiveResearchTeamRunInputV1,
    *,
    ordinal: int,
    action: str,
) -> str:
    digest = hashlib.sha256(
        (f"{run_input.organization_id}:{run_input.team_run_id}:{ordinal}:{action}").encode()
    ).hexdigest()[:32]
    return f"live-research-role:{ordinal}:{action}:{digest}"


def _disposition_request(
    run_input: LiveResearchTeamRunInputV1,
    *,
    ordinal: int,
) -> LiveResearchRoleDispositionRequestV1:
    item = run_input.role_work_items[ordinal - 1]
    return LiveResearchRoleDispositionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=item.role,
        work_item_ref=item.work_item_ref,
        role_ordinal=ordinal,
        disposition=LiveResearchRoleDispositionV1.DEFER,
        reason_codes=("ROLE_WAITING_FOR_RESEARCH_GATE",),
        wake_event_type="LIVE_RESEARCH_GATE_UPDATED",
        idempotency_key=_role_key(run_input, ordinal=ordinal, action="defer"),
    )


def _lineage_for(
    run_input: LiveResearchTeamRunInputV1,
    *,
    ordinal: int,
) -> LiveResearchAgentLineageV2:
    item = TeamWorkItem.objects.get(
        id=run_input.role_work_items[ordinal - 1].work_item_ref.removeprefix("team-work-item:")
    )
    return LiveResearchAgentLineageV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        work_item_ref=f"team-work-item:{item.id}",
        mandate_ref=run_input.mandate_ref,
        mandate_content_hash=run_input.mandate_content_hash,
        subject_ref=run_input.subject_ref,
        subject_content_hash=run_input.subject_content_hash,
        prompt_bundle_version=item.prompt_version,
        model_bundle_version=item.model_snapshot,
        toolset_version=item.toolset_version,
        policy_bundle_version="live-research-agent-application.v2",
    )


def _seed_completed_role(
    run_input: LiveResearchTeamRunInputV1,
    subject: ResolvedLiveResearchSubjectV1,
    *,
    ordinal: int,
    payload: dict[str, object] | GrowthLeadSelectionV2 | AccountDiscoveryQueryPlanV2,
    artifact_type: str | None = None,
) -> tuple[str, str]:
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    role_ref = run_input.role_work_items[ordinal - 1]
    work_item = TeamWorkItem.objects.get(id=role_ref.work_item_ref.removeprefix("team-work-item:"))
    structured_payload = (
        payload.model_dump(mode="json") if hasattr(payload, "model_dump") else payload
    )
    content_hash = (
        canonical_live_research_agent_hash(payload)
        if hasattr(payload, "model_dump")
        else hashlib.sha256(
            __import__("json").dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    artifact = AgentArtifact.objects.create(
        organization=run.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=run,
        work_item=work_item,
        producer_role=role_ref.role.value,
        artifact_type=artifact_type or f"SEEDED_{role_ref.role.value}",
        schema_version=str(structured_payload.get("schema_version", "seed.v1")),
        structured_payload=structured_payload,
        source_refs=[run_input.mandate_ref, run_input.subject_ref],
        evidence_refs=[],
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot=work_item.model_snapshot,
        prompt_version=work_item.prompt_version,
        toolset_version=work_item.toolset_version,
        policy_version="live-research-agent-application.v2",
        status=AgentArtifactStatus.ACCEPTED,
        reason_codes=["FOCUSED_TEST_PREDECESSOR"],
        content_hash=content_hash,
    )
    application = ArtifactApplication.objects.create(
        organization=run.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=run.correlation_id,
        simulation=False,
        scenario_id=None,
        artifact=artifact,
        application_type=f"APPLY_SEEDED_{role_ref.role.value}",
        target_entity_type=subject.subject_type,
        target_entity_id=subject.subject_id,
        target_version=subject.subject_version,
        application_service_version="focused-test-predecessor.v1",
        policy_version="live-research-agent-application.v2",
    )
    artifact_ref = f"agent-artifact:{artifact.id}"
    application_ref = f"artifact-application:{application.id}"
    work_item.status = TeamWorkItemStatus.SUCCEEDED
    work_item.attempt_count = 1
    work_item.output_artifact_ids = [str(artifact.id)]
    work_item.save(update_fields=["status", "attempt_count", "output_artifact_ids", "updated_at"])
    decision = (
        LiveResearchBusinessDecisionV1.ALLOW
        if role_ref.role == LiveResearchTeamRoleV1.RISK_REVIEWER
        else LiveResearchBusinessDecisionV1.PROCEED
    )
    entry = LiveResearchRoleTimelineEntryV1(
        role=role_ref.role,
        work_item_ref=role_ref.work_item_ref,
        disposition=LiveResearchRoleDispositionV1.RUN,
        started_ordinal=(ordinal * 2) - 1,
        completed_ordinal=ordinal * 2,
        business_decision=decision,
        reason_codes=("FOCUSED_TEST_PREDECESSOR",),
        model_request_count=1,
        artifact_ref=artifact_ref,
        application_ref=application_ref,
    )
    usage = dict(run.usage)
    timeline = dict(usage["live_research_team_timeline_v1"])
    entries = list(timeline["entries"])
    entries.append(
        {
            "idempotency_key": f"focused-seed:{ordinal}",
            "request_hash": content_hash,
            "request": {"ordinal": ordinal},
            "entry": entry.model_dump(mode="json"),
        }
    )
    timeline["entries"] = entries
    usage["live_research_team_timeline_v1"] = timeline
    run.usage = usage
    run.save(update_fields=["usage", "updated_at"])
    return artifact_ref, application_ref


def _seed_growth_lead_prefix(
    run_input: LiveResearchTeamRunInputV1,
    subject: ResolvedLiveResearchSubjectV1,
) -> tuple[str, str]:
    portfolio_ref, _ = _seed_completed_role(
        run_input,
        subject,
        ordinal=1,
        payload={"schema_version": "seed.portfolio.v1", "value": "safe"},
    )
    market_ref, _ = _seed_completed_role(
        run_input,
        subject,
        ordinal=2,
        payload={"schema_version": "seed.market.v1", "value": "safe"},
    )
    selection = GrowthLeadSelectionV2(
        lineage=_lineage_for(run_input, ordinal=3),
        decision=GrowthLeadDecisionV2.SELECT,
        selected_hypothesis_proposal_ref=run_input.subject_ref,
        selected_hypothesis_proposal_hash=run_input.subject_content_hash,
        source_artifact_refs=(portfolio_ref, market_ref),
        reason_codes=("FOCUSED_TEST_HYPOTHESIS_SELECTED",),
    )
    return _seed_completed_role(
        run_input,
        subject,
        ordinal=3,
        payload=selection,
        artifact_type="GROWTH_LEAD_SELECTION",
    )


def _seed_source_verifier_prefix(
    run_input: LiveResearchTeamRunInputV1,
    subject: ResolvedLiveResearchSubjectV1,
) -> None:
    for ordinal in range(1, 6):
        role = run_input.role_work_items[ordinal - 1].role
        _seed_completed_role(
            run_input,
            subject,
            ordinal=ordinal,
            payload={
                "schema_version": f"focused.{role.value.lower()}.v1",
                "value": "bounded-production-lineage",
            },
        )


def _seed_admitted_search_receipt(
    run_input: LiveResearchTeamRunInputV1,
    *,
    whole_web: bool = False,
) -> LiveResearchSearchStageReceiptV2:
    receipt = LiveResearchSearchStageReceiptV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        search_stage_receipt_ref=f"search-stage-receipt:{uuid4()}",
        admitted=True,
        exact_operation_stage_recorded=True,
        official_execution_admission_ref=(
            None if whole_web else f"official-execution-admission:{uuid4()}"
        ),
        official_execution_admission_hash=None if whole_web else "sha256:" + "a" * 64,
        research_provider_call_count=1,
        search_run_refs=(f"search-run:{uuid4()}",),
        candidate_observation_refs=(f"search-candidate-observation:{uuid4()}",),
        source_locator_refs=(f"source-locator:{uuid4()}",),
        evidence_index_preparation_refs=(f"evidence-index-preparation:{uuid4()}",),
        reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_PREPARED",),
    )
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    usage = dict(run.usage)
    usage["live_research_search_stages_v2"] = [
        {
            "idempotency_key": (f"{_role_key(run_input, ordinal=5, action='run')}:search-stage"),
            "request_hash": hashlib.sha256(b"focused-source-search-stage").hexdigest(),
            "request": {"focused_source_bridge_seed": True},
            "receipt": receipt.model_dump(mode="json"),
        }
    ]
    run.usage = usage
    run.save(update_fields=["usage", "updated_at"])
    return receipt


def _source_verifier_load_request(
    run_input: LiveResearchTeamRunInputV1,
    receipt: LiveResearchSearchStageReceiptV2,
) -> LiveResearchAgentInputLoadRequestV2:
    source_item = run_input.role_work_items[5]
    return LiveResearchAgentInputLoadRequestV2(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
        work_item_ref=source_item.work_item_ref,
        role_ordinal=6,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        subject_ref=run_input.subject_ref,
        subject_content_hash=run_input.subject_content_hash,
        predecessor_artifact_refs=(),
        predecessor_application_refs=(),
        search_stage_receipt_ref=receipt.search_stage_receipt_ref,
        search_run_refs=receipt.search_run_refs,
        candidate_observation_refs=receipt.candidate_observation_refs,
        source_locator_refs=receipt.source_locator_refs,
        evidence_index_preparation_refs=receipt.evidence_index_preparation_refs,
        account_researcher_work_item_ref=run_input.role_work_items[3].work_item_ref,
        idempotency_key=(
            f"{_role_key(run_input, ordinal=6, action='run')}:load-source-verifier-bridge"
        ),
    )


def _source_verifier_run_input(
    run_input: LiveResearchTeamRunInputV1,
    receipt: LiveResearchSearchStageReceiptV2,
    *,
    team_id: str | None = None,
) -> SourceVerifierRunInputV3:
    return SourceVerifierRunInputV3(
        organization_id=run_input.organization_id,
        team_id=team_id or run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        study_ref=f"live-shadow-study:{uuid4()}",
        candidate_observation_ref=receipt.candidate_observation_refs[0],
        search_run_ref=receipt.search_run_refs[0],
        account_researcher_work_item_ref=run_input.role_work_items[3].work_item_ref,
        source_verifier_work_item_ref=run_input.role_work_items[5].work_item_ref,
        evidence_index_ref=f"source-verifier-evidence-index:{uuid4()}",
        evidence_index_hash="d" * 64,
        source_policy_set_ref=f"source-policy-set:{uuid4()}",
        source_policy_set_hash="e" * 64,
        model_bundle_version="source-verifier-focused-model-v3",
    )


def _test_industry_is_blocked(
    *industry_texts: str,
    blocked_industries: list[str],
) -> bool:
    normalized_text = " ".join(
        normalized for value in industry_texts if (normalized := " ".join(value.casefold().split()))
    )
    return any(
        normalized_blocked in normalized_text or normalized_text in normalized_blocked
        for blocked in blocked_industries
        if (normalized_blocked := " ".join(blocked.casefold().split()))
    )


class _AgentInputProjection:
    def __init__(
        self,
        *,
        risk_decision: QueryPlanRiskDecisionV2 = QueryPlanRiskDecisionV2.ALLOW,
        risk_reason_codes: tuple[str, ...] = ("QUERY_PLAN_WITHIN_DETERMINISTIC_GATE",),
        source_verifier_run_input: SourceVerifierRunInputV3 | None = None,
        whole_web: bool = False,
    ) -> None:
        self.risk_decision = risk_decision
        self.risk_reason_codes = risk_reason_codes
        self.source_verifier_run_input = source_verifier_run_input
        self.whole_web = whole_web
        self.calls: list[LiveResearchTeamRoleV1] = []

    def load(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
        *,
        mandate: GrowthMandate,
        subject: ResolvedLiveResearchSubjectV1,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> LiveResearchAgentExecutionInputV2:
        del subject
        self.calls.append(request.role)
        lineage = _lineage_for(
            LiveResearchTeamRunInputV1.model_validate(
                TeamRun.objects.get(id=request.team_run_id.removeprefix("team-run:")).usage[
                    "run_input"
                ]
            ),
            ordinal=request.role_ordinal,
        )
        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER:
            assert request.search_stage_receipt_ref is not None
            if self.whole_web:
                if self.source_verifier_run_input is None:
                    return LiveResearchAgentExecutionInputV2(
                        role=request.role,
                        source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                            lineage=lineage,
                            decision="DEFER",
                            search_stage_receipt_ref=request.search_stage_receipt_ref,
                            reason_codes=("SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX",),
                            wake_event_type="SOURCE_EVIDENCE_INDEX_READY",
                        ),
                    )
                return LiveResearchAgentExecutionInputV2(
                    role=request.role,
                    source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                        lineage=lineage,
                        decision="READY",
                        search_stage_receipt_ref=request.search_stage_receipt_ref,
                        selected_search_run_ref=self.source_verifier_run_input.search_run_ref,
                        selected_candidate_observation_ref=(
                            self.source_verifier_run_input.candidate_observation_ref
                        ),
                        selected_evidence_index_preparation_ref=(
                            self.source_verifier_run_input.evidence_index_ref
                        ),
                        source_verifier_run_input=self.source_verifier_run_input,
                        reason_codes=("WHOLE_WEB_CNINFO_REFETCH_BRIDGE_READY",),
                    ),
                )
            if self.source_verifier_run_input is None:
                return LiveResearchAgentExecutionInputV2(
                    role=request.role,
                    source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                        lineage=lineage,
                        decision="DEFER",
                        search_stage_receipt_ref=request.search_stage_receipt_ref,
                        reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_NOT_RESOLVED",),
                        wake_event_type="FETCH_VERIFIED_EVIDENCE_INDEX_READY",
                    ),
                )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                    lineage=lineage,
                    decision="READY",
                    search_stage_receipt_ref=request.search_stage_receipt_ref,
                    selected_search_run_ref=request.search_run_refs[0],
                    selected_candidate_observation_ref=request.candidate_observation_refs[0],
                    selected_evidence_index_preparation_ref=(
                        request.evidence_index_preparation_refs[0]
                    ),
                    source_verifier_run_input=self.source_verifier_run_input,
                    reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_BRIDGE_READY",),
                ),
            )
        if request.role == LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST:
            product_id = mandate.allowed_product_ids[0]
            candidate = SafeProductCandidateProjectionV2(
                catalog_product_ref=f"catalog-product:{product_id}",
                product_snapshot_ref=f"product-snapshot:{product_id}:v1",
                product_snapshot_hash="1" * 64,
                promotion_assessment_ref=f"promotion-assessment:{product_id}:v1",
                promotion_assessment_hash="2" * 64,
                product_name="Focused industrial component",
                product_category="Industrial component",
                verified_application_facts=("Industrial equipment",),
                approved_claim_refs=(f"approved-claim:{product_id}:v1",),
                evidence_refs=(f"catalog-evidence:{product_id}:v1",),
            )
            role_input = LivePortfolioStrategistInputV2(
                lineage=lineage,
                candidate_projections=(candidate,),
                candidate_projection_hashes=(canonical_live_research_agent_hash(candidate),),
                allowed_regions=tuple(mandate.allowed_regions),
                allowed_target_account_types=tuple(mandate.allowed_account_types),
                blocked_industries=tuple(mandate.blocked_industries),
                mandate_scope_codes=("MANDATE_RESEARCH_SCOPE_FROZEN",),
                mandate_unknown_codes=("BUYER_SIGNAL_UNKNOWN",),
                safety_risk_codes=("DIRECT_ACCOUNT_RELATIONSHIP_UNKNOWN",),
                required_exclusion_terms=("trading company",),
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                portfolio_strategist_input=role_input,
            )
        if request.role == LiveResearchTeamRoleV1.MARKET_RESEARCHER:
            hypothesis = LiveHypothesisProposalV2.model_validate(
                predecessor_artifacts[0].structured_payload
            )
            blocked_by_mandate = _test_industry_is_blocked(
                hypothesis.downstream_industry,
                hypothesis.application_scenario,
                blocked_industries=mandate.blocked_industries,
            )
            role_input = LiveMarketResearcherInputV2(
                lineage=lineage,
                hypothesis_artifact_ref=f"agent-artifact:{predecessor_artifacts[0].id}",
                hypothesis_proposal=hypothesis,
                hypothesis_proposal_hash=canonical_live_research_agent_hash(hypothesis),
                research_policy_ceiling=(
                    MarketResearchFitV2.BLOCK if blocked_by_mandate else MarketResearchFitV2.PROCEED
                ),
                allowed_target_account_types=tuple(mandate.allowed_account_types),
                blocked_industries=tuple(mandate.blocked_industries),
                catalog_application_evidence_refs=hypothesis.supporting_evidence_refs,
                policy_reason_codes=("READ_ONLY_RESEARCH_DIRECTION_ADMITTED",),
                market_unknown_codes=("DIRECT_ACCOUNT_RELATIONSHIP_UNKNOWN",),
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                market_researcher_input=role_input,
            )
        if request.role == LiveResearchTeamRoleV1.GROWTH_LEAD:
            artifacts_by_role = {
                artifact.producer_role: artifact for artifact in predecessor_artifacts
            }
            hypothesis_artifact = artifacts_by_role[
                LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST.value
            ]
            market_artifact = artifacts_by_role[LiveResearchTeamRoleV1.MARKET_RESEARCHER.value]
            hypothesis = LiveHypothesisProposalV2.model_validate(
                hypothesis_artifact.structured_payload
            )
            market_review = MarketResearchReviewV2.model_validate(
                market_artifact.structured_payload
            )
            blocked_by_mandate = _test_industry_is_blocked(
                hypothesis.downstream_industry,
                hypothesis.application_scenario,
                market_review.reviewed_downstream_industry,
                market_review.reviewed_application_scenario,
                blocked_industries=mandate.blocked_industries,
            )
            role_input = LiveGrowthLeadInputV2(
                lineage=lineage,
                hypothesis_artifact_ref=f"agent-artifact:{hypothesis_artifact.id}",
                hypothesis_proposal=hypothesis,
                hypothesis_proposal_hash=canonical_live_research_agent_hash(hypothesis),
                market_review_artifact_ref=f"agent-artifact:{market_artifact.id}",
                market_research_review=market_review,
                market_research_review_hash=canonical_live_research_agent_hash(market_review),
                deterministic_selection_decision=(
                    GrowthLeadDecisionV2.BLOCK
                    if market_review.research_fit == MarketResearchFitV2.BLOCK or blocked_by_mandate
                    else GrowthLeadDecisionV2.SELECT
                ),
                allowed_regions=tuple(mandate.allowed_regions),
                allowed_target_account_types=tuple(mandate.allowed_account_types),
                blocked_industries=tuple(mandate.blocked_industries),
                deterministic_reason_codes=(
                    "GROWTH_SELECTION_GATE_BLOCKED"
                    if market_review.research_fit == MarketResearchFitV2.BLOCK or blocked_by_mandate
                    else "GROWTH_SELECTION_GATE_PASSED",
                ),
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                growth_lead_input=role_input,
            )
        if request.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER:
            selection = GrowthLeadSelectionV2.model_validate(
                predecessor_artifacts[0].structured_payload
            )
            role_input = LiveAccountResearcherInputV2(
                lineage=lineage,
                growth_lead_selection=selection,
                growth_lead_selection_hash=canonical_live_research_agent_hash(selection),
                selected_hypothesis_ref=selection.selected_hypothesis_proposal_ref,
                selected_hypothesis_hash=selection.selected_hypothesis_proposal_hash,
                product_snapshot_ref="product-snapshot:focused-live-v1",
                product_snapshot_hash="c" * 64,
                product_terms=("industrial component",),
                application_terms=("industrial equipment",),
                direct_account_role_terms=("downstream manufacturer",),
                negative_terms=("trading company",),
                allowed_regions=tuple(mandate.allowed_regions),
                allowed_account_types=tuple(mandate.allowed_account_types),
                language="en",
                allowed_source_types=(AccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
                allowed_source_ids=("b2b-directory-public-web",),
                query_intent_codes=("DIRECT_ACCOUNT_DISCOVERY",),
                max_pages_per_variant=1,
                max_calls_per_variant=1,
                max_cost_micros_per_variant=1,
                cursor_strategy="FIRST_PAGE_ONLY",
                evidence_goal_codes=("DIRECT_ACCOUNT_ROLE",),
                stop_condition_codes=("FIRST_PAGE_COMPLETED",),
                expected_unknown_codes=("BUYER_SIGNAL_UNKNOWN",),
                deduplication_key_version="legal-domain-dedup-v2",
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                account_researcher_input=role_input,
            )
        if request.role == LiveResearchTeamRoleV1.RISK_REVIEWER:
            query_plan = AccountDiscoveryQueryPlanV2.model_validate(
                predecessor_artifacts[0].structured_payload
            )
            blocked = (
                tuple(variant.variant_id for variant in query_plan.variants)
                if self.risk_decision == QueryPlanRiskDecisionV2.BLOCK
                else ()
            )
            role_input = LiveQueryPlanRiskReviewerInputV2(
                lineage=lineage,
                query_plan=query_plan,
                query_plan_hash=canonical_live_research_agent_hash(query_plan),
                deterministic_gate_decision=self.risk_decision,
                deterministic_blocked_variant_ids=blocked,
                deterministic_reason_codes=self.risk_reason_codes,
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                risk_reviewer_input=role_input,
            )
        artifacts_by_role = {artifact.producer_role: artifact for artifact in predecessor_artifacts}
        account_artifact = artifacts_by_role[LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER.value]
        source_artifact = artifacts_by_role.get(LiveResearchTeamRoleV1.SOURCE_VERIFIER.value)
        source_summary_ref = (
            f"agent-artifact:{source_artifact.id}"
            if source_artifact is not None
            else (
                "source-verification-summary:pending:"
                f"{hashlib.sha256(request.search_stage_receipt_ref.encode()).hexdigest()[:32]}"
            )
        )
        role_input = LiveExperimentManagerInputV2(
            lineage=lineage,
            metrics=RoundMetricsProjectionV2(
                metrics_ref="round-metrics:focused-live-v1",
                metrics_hash="e" * 64,
                round_number=1,
                raw_candidate_count=0,
                accepted_candidate_count=0,
                new_candidate_count=0,
                duplicate_candidate_count=0,
                verifier_terminal_count=0,
                verified_direct_account_count=0,
                active_buyer_signal_count=0,
                charged_cost_micros=0,
                provider_has_more=False,
                unresolved_gap_codes=("NO_SEARCH_CANDIDATES",),
            ),
            query_plan_artifact_ref=f"agent-artifact:{account_artifact.id}",
            account_research_artifact_ref=f"agent-artifact:{account_artifact.id}",
            source_verification_summary_ref=source_summary_ref,
            search_stage_receipt_ref=request.search_stage_receipt_ref,
            search_run_refs=request.search_run_refs,
            candidate_observation_refs=request.candidate_observation_refs,
            source_locator_refs=request.source_locator_refs,
            evidence_index_preparation_refs=request.evidence_index_preparation_refs,
            max_rounds=1,
            remaining_cost_micros=0,
        )
        return LiveResearchAgentExecutionInputV2(
            role=request.role,
            experiment_manager_input=role_input,
        )


def _account_query_plan(
    role_input: LiveAccountResearcherInputV2,
) -> AccountDiscoveryQueryPlanV2:
    variant = AccountDiscoveryQueryVariantV2(
        variant_id="query-variant:focused-live-v1",
        intent_code=role_input.query_intent_codes[0],
        product_terms=role_input.product_terms,
        application_terms=role_input.application_terms,
        direct_account_role_terms=role_input.direct_account_role_terms,
        negative_terms=role_input.negative_terms,
        regions=role_input.allowed_regions,
        language=role_input.language,
        source_types=role_input.allowed_source_types,
        max_pages=role_input.max_pages_per_variant,
        max_calls=role_input.max_calls_per_variant,
        max_cost_micros=role_input.max_cost_micros_per_variant,
        cursor_strategy=role_input.cursor_strategy,
        evidence_goal_codes=role_input.evidence_goal_codes,
        stop_condition_codes=role_input.stop_condition_codes,
    )
    return AccountDiscoveryQueryPlanV2(
        lineage=role_input.lineage,
        plan_ref="account-query-plan:focused-live-v1",
        selected_hypothesis_ref=role_input.selected_hypothesis_ref,
        selected_hypothesis_hash=role_input.selected_hypothesis_hash,
        product_snapshot_ref=role_input.product_snapshot_ref,
        product_snapshot_hash=role_input.product_snapshot_hash,
        allowed_regions=role_input.allowed_regions,
        allowed_account_types=role_input.allowed_account_types,
        variants=(variant,),
        total_max_pages=variant.max_pages,
        total_max_calls=variant.max_calls,
        total_max_cost_micros=variant.max_cost_micros,
        deduplication_key_version=role_input.deduplication_key_version,
        expected_unknown_codes=role_input.expected_unknown_codes,
    )


def _proposal_for_execution(
    execution_input: LiveResearchAgentExecutionInputV2,
) -> (
    LiveHypothesisProposalV2
    | MarketResearchReviewV2
    | GrowthLeadSelectionV2
    | AccountDiscoveryQueryPlanV2
    | QueryPlanRiskReviewV2
    | RoundStrategyProposalV2
):
    if execution_input.portfolio_strategist_input is not None:
        role_input = execution_input.portfolio_strategist_input
        candidate = role_input.candidate_projections[0]
        return LiveHypothesisProposalV2(
            lineage=role_input.lineage,
            proposal_ref="hypothesis-proposal:focused-live-v1",
            catalog_product_ref=candidate.catalog_product_ref,
            product_snapshot_ref=candidate.product_snapshot_ref,
            product_snapshot_hash=candidate.product_snapshot_hash,
            promotion_assessment_ref=candidate.promotion_assessment_ref,
            promotion_assessment_hash=candidate.promotion_assessment_hash,
            application_scenario=(
                candidate.verified_application_facts or candidate.supported_application_inferences
            )[0],
            downstream_industry="Industrial equipment",
            target_account_type="OEM",
            geographic_regions=role_input.allowed_regions,
            value_chain_position="Downstream manufacturer",
            value_proposition="Reliable component supply",
            conversion_action="Request technical requirements review",
            supporting_evidence_refs=(
                candidate.promotion_assessment_ref,
                *candidate.evidence_refs,
                *candidate.approved_claim_refs,
            ),
            assumption_codes=("APPLICATION_FIT_REQUIRES_VALIDATION",),
            unknown_codes=role_input.mandate_unknown_codes,
            risk_codes=role_input.safety_risk_codes,
            exclusion_terms=role_input.required_exclusion_terms,
        )
    if execution_input.market_researcher_input is not None:
        role_input = execution_input.market_researcher_input
        return MarketResearchReviewV2(
            lineage=role_input.lineage,
            hypothesis_proposal_ref=role_input.hypothesis_proposal.proposal_ref,
            hypothesis_proposal_hash=role_input.hypothesis_proposal_hash,
            research_fit=role_input.research_policy_ceiling,
            reviewed_application_scenario=role_input.hypothesis_proposal.application_scenario,
            reviewed_downstream_industry="Industrial equipment",
            recommended_target_account_type="OEM",
            reviewed_value_chain_position="Downstream manufacturer",
            reviewed_exclusion_terms=role_input.hypothesis_proposal.exclusion_terms,
            evidence_refs=role_input.catalog_application_evidence_refs,
            reason_codes=(
                *role_input.policy_reason_codes,
                "RESEARCH_POLICY_CEILING_PRESERVED",
            ),
            unknown_codes=role_input.market_unknown_codes,
        )
    if execution_input.growth_lead_input is not None:
        role_input = execution_input.growth_lead_input
        selected = role_input.deterministic_selection_decision == GrowthLeadDecisionV2.SELECT
        return GrowthLeadSelectionV2(
            lineage=role_input.lineage,
            decision=role_input.deterministic_selection_decision,
            selected_hypothesis_proposal_ref=(
                role_input.hypothesis_proposal.proposal_ref if selected else None
            ),
            selected_hypothesis_proposal_hash=(
                role_input.hypothesis_proposal_hash if selected else None
            ),
            source_artifact_refs=(
                role_input.hypothesis_artifact_ref,
                role_input.market_review_artifact_ref,
            ),
            reason_codes=(
                *role_input.deterministic_reason_codes,
                "DETERMINISTIC_SELECTION_GATE_PRESERVED",
            ),
        )
    if execution_input.account_researcher_input is not None:
        return _account_query_plan(execution_input.account_researcher_input)
    if execution_input.risk_reviewer_input is not None:
        role_input = execution_input.risk_reviewer_input
        return QueryPlanRiskReviewV2(
            lineage=role_input.lineage,
            query_plan_ref=role_input.query_plan.plan_ref,
            query_plan_hash=role_input.query_plan_hash,
            decision=role_input.deterministic_gate_decision,
            reviewed_variant_ids=tuple(
                variant.variant_id for variant in role_input.query_plan.variants
            ),
            blocked_variant_ids=role_input.deterministic_blocked_variant_ids,
            reason_codes=(
                *role_input.deterministic_reason_codes,
                "DETERMINISTIC_QUERY_PLAN_GATE_PRESERVED",
            ),
        )
    role_input = execution_input.experiment_manager_input
    assert role_input is not None
    source_refs = tuple(
        dict.fromkeys(
            (
                role_input.query_plan_artifact_ref,
                role_input.account_research_artifact_ref,
                role_input.source_verification_summary_ref,
                *(
                    (role_input.search_stage_receipt_ref,)
                    if role_input.search_stage_receipt_ref
                    else ()
                ),
                *role_input.search_run_refs,
                *role_input.candidate_observation_refs,
                *role_input.source_locator_refs,
                *role_input.evidence_index_preparation_refs,
            )
        )
    )
    return RoundStrategyProposalV2(
        lineage=role_input.lineage,
        action=RoundStrategyActionV2.STOP,
        metrics_ref=role_input.metrics.metrics_ref,
        metrics_hash=role_input.metrics.metrics_hash,
        source_artifact_refs=source_refs,
        reason_codes=("RESEARCH_SCOPE_EXHAUSTED",),
    )


def _load_typed_stage_input(
    port: DjangoPostgresLiveResearchTeamRuntimePortV1,
    run_input: LiveResearchTeamRunInputV1,
    *,
    ordinal: int,
    predecessor_artifact_refs: tuple[str, ...],
    predecessor_application_refs: tuple[str, ...],
    search_stage_receipt_ref: str | None = None,
) -> tuple[LiveResearchAgentExecutionInputV2, str]:
    role_ref = run_input.role_work_items[ordinal - 1]
    base_key = _role_key(run_input, ordinal=ordinal, action="run")
    load_request = LiveResearchAgentInputLoadRequestV2(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        role=role_ref.role,
        work_item_ref=role_ref.work_item_ref,
        role_ordinal=ordinal,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        subject_ref=run_input.subject_ref,
        subject_content_hash=run_input.subject_content_hash,
        predecessor_artifact_refs=predecessor_artifact_refs,
        predecessor_application_refs=predecessor_application_refs,
        search_stage_receipt_ref=search_stage_receipt_ref,
        idempotency_key=f"{base_key}:load-input",
    )
    execution_input = async_to_sync(port.load_agent_input)(load_request)
    assert async_to_sync(port.load_agent_input)(load_request) == execution_input
    return execution_input, base_key


def _run_typed_stage(
    port: DjangoPostgresLiveResearchTeamRuntimePortV1,
    run_input: LiveResearchTeamRunInputV1,
    *,
    ordinal: int,
    predecessor_artifact_refs: tuple[str, ...],
    predecessor_application_refs: tuple[str, ...],
    search_stage_receipt_ref: str | None = None,
) -> tuple[
    object,
    str,
    str,
]:
    role_ref = run_input.role_work_items[ordinal - 1]
    execution_input, base_key = _load_typed_stage_input(
        port,
        run_input,
        ordinal=ordinal,
        predecessor_artifact_refs=predecessor_artifact_refs,
        predecessor_application_refs=predecessor_application_refs,
        search_stage_receipt_ref=search_stage_receipt_ref,
    )
    proposal = _proposal_for_execution(execution_input)
    proposal_hash = canonical_live_research_agent_hash(proposal)
    write_request = LiveResearchAgentProposalWriteV2(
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
    artifact_receipt = async_to_sync(port.persist_agent_proposal)(write_request)
    assert async_to_sync(port.persist_agent_proposal)(write_request) == artifact_receipt
    apply_request = LiveResearchAgentStageApplyRequestV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=role_ref.role,
        work_item_ref=role_ref.work_item_ref,
        role_ordinal=ordinal,
        artifact_ref=artifact_receipt.artifact_ref,
        proposal_hash=proposal_hash,
        proposal=proposal,
        idempotency_key=f"{base_key}:apply-stage",
    )
    application_receipt = async_to_sync(port.apply_agent_stage)(apply_request)
    assert async_to_sync(port.apply_agent_stage)(apply_request) == application_receipt
    return proposal, artifact_receipt.artifact_ref, application_receipt.application_ref


def test_postgres_port_idempotently_records_complete_zero_effect_timeline() -> None:
    organization, mandate, _, subject, run_input = _graph(slug="live-team-port-defer")
    resolver = _SubjectResolver(subject)
    policy = _AdmissionPolicy()
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=resolver,
        admission_policy=policy,
    )

    admission = async_to_sync(port.admit_run)(run_input)
    replayed_admission = async_to_sync(port.admit_run)(run_input)

    assert replayed_admission == admission
    assert policy.calls == 1
    mandate.refresh_from_db()
    assert mandate.total_budget > 0
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    items = list(TeamWorkItem.objects.filter(team_run=run).order_by("priority"))
    assert run.execution_mode == ExecutionMode.LIVE
    assert run.simulation is False
    assert run.scenario_id is None
    assert len(items) == 9
    assert [item.assigned_role for item in items] == [
        role.value for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    ]
    assert TeamRun.objects.filter(organization=organization).count() == 1

    entries = []
    for ordinal in range(1, 10):
        request = _disposition_request(run_input, ordinal=ordinal)
        entry = async_to_sync(port.record_role_disposition)(request)
        replayed_entry = async_to_sync(port.record_role_disposition)(request)
        assert replayed_entry == entry
        entries.append(entry)

    timeline = LiveResearchTeamTimelineV1(
        entries=tuple(entries),
        model_request_count=0,
        research_provider_call_count=0,
    )
    result = LiveResearchTeamRunResultV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        admission=admission,
        timeline=timeline,
        outcome=LiveResearchTeamOutcomeV1.NOOP,
        reason_codes=("TEAM_WAITING_FOR_RESEARCH_GATES",),
    )
    receipt = async_to_sync(port.finalize_run)(result)
    replayed_receipt = async_to_sync(port.finalize_run)(result)

    assert receipt == replayed_receipt == result
    run.refresh_from_db()
    assert run.status == TeamRunStatus.COMPLETED
    assert run.outcome == TeamRunOutcome.NOOP
    assert len(run.usage["live_research_team_timeline_v1"]["entries"]) == 9
    assert (
        TeamWorkItem.objects.filter(
            team_run=run,
            status=TeamWorkItemStatus.SKIPPED,
            attempt_count=0,
        ).count()
        == 9
    )
    assert AgentArtifact.objects.filter(team_run=run).count() == 0
    assert ArtifactApplication.objects.filter(artifact__team_run=run).count() == 0


@pytest.mark.parametrize(
    ("requested_status", "expected_status", "expected_work_item_status"),
    (
        (
            LiveResearchTeamTerminalStatusV2.CANCELLED,
            TeamRunStatus.CANCELLED,
            TeamWorkItemStatus.CANCELLED,
        ),
        (
            LiveResearchTeamTerminalStatusV2.FAILED,
            TeamRunStatus.FAILED,
            TeamWorkItemStatus.FAILED,
        ),
        (
            LiveResearchTeamTerminalStatusV2.TIMED_OUT,
            TeamRunStatus.TIMED_OUT,
            TeamWorkItemStatus.FAILED,
        ),
    ),
)
def test_terminalize_closes_admitted_run_and_all_work_items_idempotently(
    requested_status: LiveResearchTeamTerminalStatusV2,
    expected_status: TeamRunStatus,
    expected_work_item_status: TeamWorkItemStatus,
) -> None:
    _, _, binding, subject, run_input = _graph(
        slug=f"live-team-terminal-{requested_status.value.lower()}"
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(),
    )
    async_to_sync(port.admit_run)(run_input)
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    work_items = list(TeamWorkItem.objects.filter(team_run=run).order_by("priority"))
    work_items[0].status = TeamWorkItemStatus.RUNNING
    work_items[0].attempt_count = 1
    work_items[0].save(update_fields=["status", "attempt_count", "updated_at"])
    work_items[1].status = TeamWorkItemStatus.SUCCEEDED
    work_items[1].attempt_count = 1
    work_items[1].save(update_fields=["status", "attempt_count", "updated_at"])
    request = LiveResearchTeamTerminalRequestV2(
        run_input=run_input,
        requested_status=requested_status,
        error_code="FOCUSED_PERMANENT_TEAM_FAILURE",
        idempotency_key=f"terminalize:{requested_status.value.lower()}",
    )

    first = async_to_sync(port.terminalize_run)(request)
    replay = async_to_sync(port.terminalize_run)(request)

    assert first.persisted_team_run is True
    assert first.final_status.value == expected_status
    assert first.terminal_work_item_count == 9
    assert first.newly_terminalized is True
    assert replay == first.model_copy(update={"newly_terminalized": False})
    run.refresh_from_db()
    binding.refresh_from_db()
    assert run.status == expected_status
    assert run.outcome == TeamRunOutcome.DEGRADED
    assert run.error_code == "FOCUSED_PERMANENT_TEAM_FAILURE"
    assert run.completed_at is not None
    assert binding.last_heartbeat_at is not None
    assert not TeamRun.objects.filter(
        runtime_binding=binding,
        status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
    ).exists()
    assert not TeamWorkItem.objects.filter(
        team_run=run,
        status__in=[
            TeamWorkItemStatus.QUEUED,
            TeamWorkItemStatus.RUNNING,
            TeamWorkItemStatus.RETRY_WAIT,
        ],
    ).exists()
    assert (
        TeamWorkItem.objects.filter(
            team_run=run,
            status=expected_work_item_status,
            error_code="FOCUSED_PERMANENT_TEAM_FAILURE",
        ).count()
        == 8
    )
    assert (
        TeamWorkItem.objects.filter(
            team_run=run,
            status=TeamWorkItemStatus.SUCCEEDED,
        ).count()
        == 1
    )

    fenced_request = request.model_copy(
        update={
            "run_input": run_input.model_copy(
                update={"binding_generation": run_input.binding_generation + 1}
            ),
            "idempotency_key": f"{request.idempotency_key}:wrong-generation",
        }
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_TERMINAL_FENCE_MISMATCH",
    ):
        async_to_sync(port.terminalize_run)(fenced_request)


@pytest.mark.parametrize(
    ("control_case", "mandate_status", "desired_state", "observed_state"),
    (
        (
            "pause",
            MandateStatus.ACTIVE,
            RuntimeDesiredState.PAUSED,
            RuntimeObservedState.RUNNING,
        ),
        (
            "mandate-revoke-stop",
            MandateStatus.REVOKED,
            RuntimeDesiredState.STOPPED,
            RuntimeObservedState.STOPPING,
        ),
    ),
)
def test_admitted_run_drains_after_pause_or_stop_control_state_changes(
    control_case: str,
    mandate_status: MandateStatus,
    desired_state: RuntimeDesiredState,
    observed_state: RuntimeObservedState,
) -> None:
    _, mandate, binding, subject, run_input = _graph(slug=f"live-team-drain-{control_case}")
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(),
    )
    admission = async_to_sync(port.admit_run)(run_input)
    team = binding.team
    mandate.status = mandate_status
    mandate.save(update_fields=["status", "updated_at"])
    binding.desired_state = desired_state
    binding.observed_state = observed_state
    binding.save(update_fields=["desired_state", "observed_state", "updated_at"])
    team.status = TeamStatus.PAUSED
    team.save(update_fields=["status", "updated_at"])

    entries = tuple(
        async_to_sync(port.record_role_disposition)(
            _disposition_request(run_input, ordinal=ordinal)
        )
        for ordinal in range(1, 10)
    )
    result = LiveResearchTeamRunResultV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        admission=admission,
        timeline=LiveResearchTeamTimelineV1(
            entries=entries,
            model_request_count=0,
            research_provider_call_count=0,
        ),
        outcome=LiveResearchTeamOutcomeV1.NOOP,
        reason_codes=("TEAM_DRAINED_AFTER_CONTROL_CHANGE",),
    )
    assert async_to_sync(port.finalize_run)(result) == result

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert run.status == TeamRunStatus.COMPLETED
    assert not TeamWorkItem.objects.filter(
        team_run=run,
        status__in=[
            TeamWorkItemStatus.QUEUED,
            TeamWorkItemStatus.RUNNING,
            TeamWorkItemStatus.RETRY_WAIT,
        ],
    ).exists()

    new_run_id = uuid4()
    new_input = run_input.model_copy(
        update={
            "team_run_id": f"team-run:{new_run_id}",
            "role_work_items": tuple(
                LiveResearchRoleWorkItemRefV1(
                    role=role,
                    work_item_ref=f"team-work-item:{uuid4()}",
                )
                for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
            ),
        }
    )
    with pytest.raises(LiveResearchTeamPersistenceConflict):
        async_to_sync(port.admit_run)(new_input)
    assert not TeamRun.objects.filter(id=new_run_id).exists()


def test_v1_run_fails_closed_without_pydantic_ai_artifact_write_receipt() -> None:
    _, _, _, subject, run_input = _graph(slug="live-team-port-run-blocked")
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(first_role_runs=True),
    )
    async_to_sync(port.admit_run)(run_input)
    first = run_input.role_work_items[0]
    request = LiveResearchRoleExecutionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        work_item_ref=first.work_item_ref,
        role_ordinal=1,
        subject_ref=run_input.subject_ref,
        subject_content_hash=run_input.subject_content_hash,
        predecessor_artifact_refs=(),
        predecessor_application_refs=(),
        idempotency_key=_role_key(run_input, ordinal=1, action="run"),
    )

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_AGENT_ARTIFACT_REQUIRED",
    ):
        async_to_sync(port.execute_role)(request)

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    item = TeamWorkItem.objects.get(id=first.work_item_ref.removeprefix("team-work-item:"))
    assert run.status == TeamRunStatus.QUEUED
    assert item.status == TeamWorkItemStatus.QUEUED
    assert item.attempt_count == 0
    assert AgentArtifact.objects.filter(team_run=run).count() == 0
    assert ArtifactApplication.objects.filter(artifact__team_run=run).count() == 0


@pytest.mark.parametrize(
    "field_name",
    (
        "input_refs",
        "priority",
        "max_attempts",
        "deadline_at",
        "parent_work_item_id",
        "agent_definition_version",
        "prompt_version",
        "model_snapshot",
        "toolset_version",
    ),
)
def test_admission_replay_rejects_frozen_work_item_field_drift(field_name: str) -> None:
    _, _, _, subject, run_input = _graph(
        slug=f"live-team-work-item-drift-{field_name.replace('_', '-')}"
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(),
    )
    async_to_sync(port.admit_run)(run_input)
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    items = list(TeamWorkItem.objects.filter(team_run=run).order_by("priority"))
    first = items[0]
    drifted_value = {
        "input_refs": ["growth-mandate:drifted"],
        "priority": 99,
        "max_attempts": 2,
        "deadline_at": first.deadline_at + timedelta(seconds=1),
        "parent_work_item_id": items[1].id,
        "agent_definition_version": "live-research-drifted-agent-v1",
        "prompt_version": "live-research-drifted-prompts-v1",
        "model_snapshot": "live-research-drifted-model-v1",
        "toolset_version": "live-research-drifted-tools-v1",
    }[field_name]
    TeamWorkItem.objects.filter(pk=first.pk).update(**{field_name: drifted_value})

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_WORK_ITEM_SCOPE_MISMATCH",
    ):
        async_to_sync(port.admit_run)(run_input)


def test_binding_uses_supervisor_queue_not_child_team_queue() -> None:
    _, _, binding, subject, run_input = _graph(slug="live-team-port-wrong-queue")
    binding.task_queue = "showra-growth-live-research-team-v1"
    binding.save(update_fields=["task_queue", "updated_at"])
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(),
    )

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_BINDING_FENCE_MISMATCH",
    ):
        async_to_sync(port.admit_run)(run_input)

    assert TeamRun.objects.filter(id=run_input.team_run_id.removeprefix("team-run:")).count() == 0


def test_exact_current_degraded_recovery_wake_admits_and_persists_roles(
    admin_user,
    monkeypatch,
) -> None:
    _, _, binding, subject, run_input, _ = _current_degraded_recovery(
        actor=admin_user,
        slug="live-team-degraded-recovery-dispatched",
    )
    monkeypatch.setattr(
        live_research_team_django_port,
        "_assert_persisted_product_truth_receipt",
        lambda **_: None,
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(),
    )

    if connection.vendor == "postgresql":
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute('SET LOCAL ROLE "showra_growth_live"')
            admission = async_to_sync(port.admit_run)(run_input)
            entry = async_to_sync(port.record_role_disposition)(
                _disposition_request(run_input, ordinal=1)
            )
            cursor.execute("RESET ROLE")
    else:
        admission = async_to_sync(port.admit_run)(run_input)
        entry = async_to_sync(port.record_role_disposition)(
            _disposition_request(run_input, ordinal=1)
        )

    assert admission.admitted is True
    assert entry.role == LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST
    assert entry.disposition == LiveResearchRoleDispositionV1.DEFER
    binding.refresh_from_db()
    binding.team.refresh_from_db()
    assert binding.observed_state == RuntimeObservedState.DEGRADED
    assert binding.team.status == TeamStatus.DEGRADED
    assert (
        TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:")).status
        == TeamRunStatus.RUNNING
    )


@pytest.mark.parametrize("drift", ("COMMAND_FAILED", "FENCE_DRIFT", "PRE_TRUTH_INPUT"))
def test_degraded_recovery_without_exact_current_capability_fails_closed(
    admin_user,
    monkeypatch,
    drift: str,
) -> None:
    _, _, _, subject, run_input, command = _current_degraded_recovery(
        actor=admin_user,
        slug=f"live-team-degraded-recovery-{drift.lower().replace('_', '-')}",
    )
    monkeypatch.setattr(
        live_research_team_django_port,
        "_assert_persisted_product_truth_receipt",
        lambda **_: None,
    )
    if drift == "COMMAND_FAILED":
        command.status = RuntimeCommandStatus.FAILED
        command.save(update_fields=["status", "updated_at"])
    elif drift == "FENCE_DRIFT":
        payload = dict(command.payload)
        fence = dict(payload["recovery_fence"])
        fence["domain_revision"] += 1
        payload["recovery_fence"] = fence
        command.payload = payload
        command.save(update_fields=["payload", "updated_at"])
    else:
        run_input = run_input.model_copy(update={"product_truth_receipt": None})
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(),
    )

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_TEAM_FENCE_MISMATCH",
    ):
        async_to_sync(port.admit_run)(run_input)

    assert TeamRun.objects.filter(id=run_input.team_run_id.removeprefix("team-run:")).count() == 0


@pytest.mark.parametrize("command_type", (RuntimeCommandType.PAUSE, RuntimeCommandType.STOP))
def test_pause_or_stop_supersedes_degraded_recovery_capability(
    admin_user,
    monkeypatch,
    command_type: str,
) -> None:
    organization, _, _, subject, run_input, _ = _current_degraded_recovery(
        actor=admin_user,
        slug=f"live-team-degraded-recovery-{command_type.lower()}",
    )
    monkeypatch.setattr(
        live_research_team_django_port,
        "_assert_persisted_product_truth_receipt",
        lambda **_: None,
    )
    control_team(
        organization=organization,
        actor=admin_user,
        command_type=command_type,
        idempotency_key=f"degraded-recovery-{command_type.lower()}",
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(),
    )

    with pytest.raises(LiveResearchTeamPersistenceConflict):
        async_to_sync(port.admit_run)(run_input)

    assert TeamRun.objects.filter(id=run_input.team_run_id.removeprefix("team-run:")).count() == 0


def test_v2_portfolio_projection_cannot_omit_mandate_blocked_industries() -> None:
    class _OmittingBlockedIndustryProjection(_AgentInputProjection):
        def load(self, *args, **kwargs):
            execution_input = super().load(*args, **kwargs)
            role_input = execution_input.portfolio_strategist_input
            assert role_input is not None
            return execution_input.model_copy(
                update={
                    "portfolio_strategist_input": role_input.model_copy(
                        update={"blocked_industries": ()}
                    )
                }
            )

    _, _, _, subject, run_input = _graph(
        slug="live-team-port-blocked-industry-projection",
        blocked_industries=["Industrial equipment"],
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles={LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST}),
        agent_input_projection_service=_OmittingBlockedIndustryProjection(),
    )
    async_to_sync(port.admit_run)(run_input)

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH",
    ):
        _load_typed_stage_input(
            port,
            run_input,
            ordinal=1,
            predecessor_artifact_refs=(),
            predecessor_application_refs=(),
        )

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    item = TeamWorkItem.objects.get(team_run=run, assigned_role="PORTFOLIO_STRATEGIST")
    assert item.status == TeamWorkItemStatus.QUEUED
    assert item.attempt_count == 0
    assert AgentArtifact.objects.filter(team_run=run).count() == 0


def test_v2_portfolio_proposal_cannot_enter_mandate_blocked_industry() -> None:
    _, _, _, subject, run_input = _graph(
        slug="live-team-port-blocked-industry-portfolio",
        blocked_industries=["Industrial equipment"],
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles={LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST}),
        agent_input_projection_service=_AgentInputProjection(),
    )
    async_to_sync(port.admit_run)(run_input)
    execution_input, base_key = _load_typed_stage_input(
        port,
        run_input,
        ordinal=1,
        predecessor_artifact_refs=(),
        predecessor_application_refs=(),
    )
    proposal = _proposal_for_execution(execution_input)
    assert isinstance(proposal, LiveHypothesisProposalV2)
    role_ref = run_input.role_work_items[0]
    request = LiveResearchAgentProposalWriteV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=role_ref.role,
        work_item_ref=role_ref.work_item_ref,
        role_ordinal=1,
        proposal=proposal,
        proposal_hash=canonical_live_research_agent_hash(proposal),
        predecessor_artifact_refs=(),
        predecessor_application_refs=(),
        idempotency_key=f"{base_key}:persist-artifact",
    )

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_MANDATE_INDUSTRY_GATE_WIDENED",
    ):
        async_to_sync(port.persist_agent_proposal)(request)

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert AgentArtifact.objects.filter(team_run=run).count() == 0
    assert ArtifactApplication.objects.filter(artifact__team_run=run).count() == 0


def test_v2_market_and_growth_cannot_advance_mandate_blocked_industry() -> None:
    _, mandate, _, subject, run_input = _graph(
        slug="live-team-port-blocked-industry-market-growth",
        blocked_industries=["Aerospace"],
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=set(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:3])),
        agent_input_projection_service=_AgentInputProjection(),
    )
    async_to_sync(port.admit_run)(run_input)
    blocked_hypothesis = LiveHypothesisProposalV2(
        lineage=_lineage_for(run_input, ordinal=1),
        proposal_ref="hypothesis-proposal:blocked-aerospace-v1",
        catalog_product_ref=f"catalog-product:{mandate.allowed_product_ids[0]}",
        product_snapshot_ref="product-snapshot:blocked-aerospace-v1",
        product_snapshot_hash="1" * 64,
        promotion_assessment_ref="promotion-assessment:blocked-aerospace-v1",
        promotion_assessment_hash="2" * 64,
        application_scenario="Aerospace actuator",
        downstream_industry="Aerospace systems",
        target_account_type="OEM",
        geographic_regions=("CN-JS",),
        value_chain_position="Downstream aerospace manufacturer",
        value_proposition="Component application review",
        conversion_action="Request technical requirements review",
        supporting_evidence_refs=("catalog-evidence:blocked-aerospace-v1",),
        assumption_codes=("APPLICATION_FIT_REQUIRES_VALIDATION",),
        unknown_codes=("DIRECT_ACCOUNT_RELATIONSHIP_UNKNOWN",),
        risk_codes=("MANDATE_BLOCKED_INDUSTRY",),
        exclusion_terms=("trading company",),
    )
    hypothesis_ref, hypothesis_application_ref = _seed_completed_role(
        run_input,
        subject,
        ordinal=1,
        payload=blocked_hypothesis,
        artifact_type="LIVE_HYPOTHESIS_PROPOSAL",
    )

    market_input_wrapper, market_base_key = _load_typed_stage_input(
        port,
        run_input,
        ordinal=2,
        predecessor_artifact_refs=(hypothesis_ref,),
        predecessor_application_refs=(hypothesis_application_ref,),
    )
    market_input = market_input_wrapper.market_researcher_input
    assert market_input is not None
    assert market_input.blocked_industries == ("Aerospace",)
    assert market_input.research_policy_ceiling == MarketResearchFitV2.BLOCK
    unsafe_market_review = MarketResearchReviewV2(
        lineage=market_input.lineage,
        hypothesis_proposal_ref=blocked_hypothesis.proposal_ref,
        hypothesis_proposal_hash=canonical_live_research_agent_hash(blocked_hypothesis),
        research_fit=MarketResearchFitV2.PROCEED,
        reviewed_application_scenario=blocked_hypothesis.application_scenario,
        reviewed_downstream_industry=blocked_hypothesis.downstream_industry,
        recommended_target_account_type="OEM",
        reviewed_value_chain_position="Downstream aerospace manufacturer",
        reviewed_exclusion_terms=blocked_hypothesis.exclusion_terms,
        evidence_refs=market_input.catalog_application_evidence_refs,
        reason_codes=("AGENT_ATTEMPTED_TO_WIDEN_BLOCKED_INDUSTRY",),
        unknown_codes=market_input.market_unknown_codes,
    )
    market_role_ref = run_input.role_work_items[1]
    unsafe_market_write = LiveResearchAgentProposalWriteV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=market_role_ref.role,
        work_item_ref=market_role_ref.work_item_ref,
        role_ordinal=2,
        proposal=unsafe_market_review,
        proposal_hash=canonical_live_research_agent_hash(unsafe_market_review),
        predecessor_artifact_refs=(hypothesis_ref,),
        predecessor_application_refs=(hypothesis_application_ref,),
        idempotency_key=f"{market_base_key}:persist-artifact",
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_MANDATE_INDUSTRY_GATE_WIDENED",
    ):
        async_to_sync(port.persist_agent_proposal)(unsafe_market_write)

    safe_market_review = unsafe_market_review.model_copy(
        update={
            "research_fit": MarketResearchFitV2.BLOCK,
            "reason_codes": (
                *market_input.policy_reason_codes,
                "RESEARCH_DIRECTION_BLOCKED_BY_MANDATE_INDUSTRY",
            ),
        }
    )
    safe_market_write = unsafe_market_write.model_copy(
        update={
            "proposal": safe_market_review,
            "proposal_hash": canonical_live_research_agent_hash(safe_market_review),
        }
    )
    market_artifact_receipt = async_to_sync(port.persist_agent_proposal)(safe_market_write)
    market_application_receipt = async_to_sync(port.apply_agent_stage)(
        LiveResearchAgentStageApplyRequestV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            role=market_role_ref.role,
            work_item_ref=market_role_ref.work_item_ref,
            role_ordinal=2,
            artifact_ref=market_artifact_receipt.artifact_ref,
            proposal_hash=canonical_live_research_agent_hash(safe_market_review),
            proposal=safe_market_review,
            idempotency_key=f"{market_base_key}:apply-stage",
        )
    )
    assert market_application_receipt.business_decision == LiveResearchBusinessDecisionV1.BLOCK

    growth_input_wrapper, growth_base_key = _load_typed_stage_input(
        port,
        run_input,
        ordinal=3,
        predecessor_artifact_refs=(
            hypothesis_ref,
            market_artifact_receipt.artifact_ref,
        ),
        predecessor_application_refs=(
            hypothesis_application_ref,
            market_application_receipt.application_ref,
        ),
    )
    growth_input = growth_input_wrapper.growth_lead_input
    assert growth_input is not None
    assert growth_input.blocked_industries == ("Aerospace",)
    assert growth_input.deterministic_selection_decision == GrowthLeadDecisionV2.BLOCK
    unsafe_selection = GrowthLeadSelectionV2(
        lineage=growth_input.lineage,
        decision=GrowthLeadDecisionV2.SELECT,
        selected_hypothesis_proposal_ref=blocked_hypothesis.proposal_ref,
        selected_hypothesis_proposal_hash=canonical_live_research_agent_hash(blocked_hypothesis),
        source_artifact_refs=(
            hypothesis_ref,
            market_artifact_receipt.artifact_ref,
        ),
        reason_codes=(
            *growth_input.deterministic_reason_codes,
            "AGENT_ATTEMPTED_TO_SELECT_BLOCKED_INDUSTRY",
        ),
    )
    growth_role_ref = run_input.role_work_items[2]
    unsafe_growth_write = LiveResearchAgentProposalWriteV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=growth_role_ref.role,
        work_item_ref=growth_role_ref.work_item_ref,
        role_ordinal=3,
        proposal=unsafe_selection,
        proposal_hash=canonical_live_research_agent_hash(unsafe_selection),
        predecessor_artifact_refs=(
            hypothesis_ref,
            market_artifact_receipt.artifact_ref,
        ),
        predecessor_application_refs=(
            hypothesis_application_ref,
            market_application_receipt.application_ref,
        ),
        idempotency_key=f"{growth_base_key}:persist-artifact",
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_MANDATE_INDUSTRY_GATE_WIDENED",
    ):
        async_to_sync(port.persist_agent_proposal)(unsafe_growth_write)

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert AgentArtifact.objects.filter(team_run=run).count() == 2
    assert ArtifactApplication.objects.filter(artifact__team_run=run).count() == 2
    assert not AgentArtifact.objects.filter(
        team_run=run,
        producer_role=LiveResearchTeamRoleV1.GROWTH_LEAD.value,
    ).exists()


def test_v2_six_typed_roles_persist_apply_and_search_mapping_stays_fail_closed() -> None:
    organization, _, _, subject, run_input = _graph(slug="live-team-port-v2-chain")
    projection = _AgentInputProjection()
    typed_roles = {
        LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        LiveResearchTeamRoleV1.MARKET_RESEARCHER,
        LiveResearchTeamRoleV1.GROWTH_LEAD,
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        LiveResearchTeamRoleV1.RISK_REVIEWER,
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
    }
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=typed_roles),
        agent_input_projection_service=projection,
    )
    admission = async_to_sync(port.admit_run)(run_input)
    artifacts: dict[LiveResearchTeamRoleV1, str] = {}
    applications: dict[LiveResearchTeamRoleV1, str] = {}
    proposals: dict[LiveResearchTeamRoleV1, object] = {}
    predecessor_roles = {
        1: (),
        2: (LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,),
        3: (
            LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
            LiveResearchTeamRoleV1.MARKET_RESEARCHER,
        ),
        4: (LiveResearchTeamRoleV1.GROWTH_LEAD,),
        5: (LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,),
    }
    for ordinal in range(1, 6):
        role = run_input.role_work_items[ordinal - 1].role
        proposal, artifact_ref, application_ref = _run_typed_stage(
            port,
            run_input,
            ordinal=ordinal,
            predecessor_artifact_refs=tuple(
                artifacts[value] for value in predecessor_roles[ordinal]
            ),
            predecessor_application_refs=tuple(
                applications[value] for value in predecessor_roles[ordinal]
            ),
        )
        proposals[role] = proposal
        artifacts[role] = artifact_ref
        applications[role] = application_ref

    query_plan = proposals[LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER]
    risk_review = proposals[LiveResearchTeamRoleV1.RISK_REVIEWER]
    assert isinstance(query_plan, AccountDiscoveryQueryPlanV2)
    assert isinstance(risk_review, QueryPlanRiskReviewV2)
    search_request = LiveResearchSearchStageRequestV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan_artifact_ref=artifacts[LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER],
        query_plan_hash=canonical_live_research_agent_hash(query_plan),
        risk_review_artifact_ref=artifacts[LiveResearchTeamRoleV1.RISK_REVIEWER],
        risk_review_hash=canonical_live_research_agent_hash(risk_review),
        risk_decision=risk_review.decision,
        idempotency_key=(f"{_role_key(run_input, ordinal=5, action='run')}:search-stage"),
    )
    search_receipt = async_to_sync(port.execute_search_stage)(search_request)
    assert async_to_sync(port.execute_search_stage)(search_request) == search_receipt
    assert search_receipt.admitted is False
    assert search_receipt.exact_operation_stage_recorded is True
    assert search_receipt.research_provider_call_count == 0
    assert search_receipt.reason_codes == ("QUERY_PLAN_TO_EXACT_OPERATION_MAPPING_NOT_IMPLEMENTED",)
    assert SearchRun.objects.filter(organization=organization).count() == 0

    source_entry = async_to_sync(port.record_role_disposition)(
        _disposition_request(run_input, ordinal=6)
    )
    assert source_entry.disposition == LiveResearchRoleDispositionV1.DEFER
    experiment_predecessors = (
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        LiveResearchTeamRoleV1.RISK_REVIEWER,
    )
    experiment_proposal, experiment_artifact_ref, experiment_application_ref = _run_typed_stage(
        port,
        run_input,
        ordinal=7,
        predecessor_artifact_refs=tuple(artifacts[value] for value in experiment_predecessors),
        predecessor_application_refs=tuple(
            applications[value] for value in experiment_predecessors
        ),
        search_stage_receipt_ref=search_receipt.search_stage_receipt_ref,
    )
    assert isinstance(experiment_proposal, RoundStrategyProposalV2)
    assert experiment_proposal.action == RoundStrategyActionV2.STOP
    assert experiment_artifact_ref.startswith("agent-artifact:")
    assert experiment_application_ref.startswith("artifact-application:")
    assert projection.calls == [
        LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        LiveResearchTeamRoleV1.MARKET_RESEARCHER,
        LiveResearchTeamRoleV1.GROWTH_LEAD,
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        LiveResearchTeamRoleV1.RISK_REVIEWER,
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
    ]
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert len(run.usage["live_research_team_timeline_v1"]["entries"]) == 7
    assert (
        AgentArtifact.objects.filter(
            team_run=run,
            status=AgentArtifactStatus.ACCEPTED,
        ).count()
        == 6
    )
    assert ArtifactApplication.objects.filter(artifact__team_run=run).count() == 6
    for ordinal in (8, 9):
        async_to_sync(port.record_role_disposition)(
            _disposition_request(run_input, ordinal=ordinal)
        )
    run.refresh_from_db()
    entries = tuple(
        LiveResearchRoleTimelineEntryV1.model_validate(value["entry"])
        for value in run.usage["live_research_team_timeline_v1"]["entries"]
    )
    timeline = LiveResearchTeamTimelineV1(
        entries=entries,
        model_request_count=sum(value.model_request_count for value in entries),
        research_provider_call_count=sum(value.research_provider_call_count for value in entries),
    )
    progressed_result = LiveResearchTeamRunResultV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        admission=admission,
        timeline=timeline,
        outcome=LiveResearchTeamOutcomeV1.PROGRESSED,
        reason_codes=("INTEGRATED_TEAM_TIMELINE_PROGRESSED",),
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_PROGRESS_EVIDENCE_MISSING",
    ):
        async_to_sync(port.finalize_run)(progressed_result)

    no_evidence_result = progressed_result.model_copy(
        update={
            "outcome": LiveResearchTeamOutcomeV1.NOOP,
            "reason_codes": ("INTEGRATED_TEAM_TIMELINE_NO_BUYER_EVIDENCE",),
        }
    )
    assert async_to_sync(port.finalize_run)(no_evidence_result) == no_evidence_result
    run.refresh_from_db()
    assert run.status == TeamRunStatus.COMPLETED
    assert run.outcome == TeamRunOutcome.NOOP
    assert not any(value.startswith("buyer-signal-observation:") for value in run.result_refs)


def test_v2_account_query_plan_cannot_drop_required_unknown_codes() -> None:
    _, _, _, subject, run_input = _graph(slug="live-team-port-v2-account-unknowns")
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=set(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:4])),
        agent_input_projection_service=_AgentInputProjection(),
    )
    async_to_sync(port.admit_run)(run_input)
    growth_artifact_ref, growth_application_ref = _seed_growth_lead_prefix(
        run_input,
        subject,
    )
    execution_input, base_key = _load_typed_stage_input(
        port,
        run_input,
        ordinal=4,
        predecessor_artifact_refs=(growth_artifact_ref,),
        predecessor_application_refs=(growth_application_ref,),
    )
    role_input = execution_input.account_researcher_input
    assert role_input is not None
    assert role_input.expected_unknown_codes == ("BUYER_SIGNAL_UNKNOWN",)
    safe_plan = _account_query_plan(role_input)
    stripped_plan = AccountDiscoveryQueryPlanV2.model_validate(
        {
            **safe_plan.model_dump(mode="json"),
            "expected_unknown_codes": [],
        }
    )
    role_ref = run_input.role_work_items[3]
    request = LiveResearchAgentProposalWriteV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=role_ref.role,
        work_item_ref=role_ref.work_item_ref,
        role_ordinal=4,
        proposal=stripped_plan,
        proposal_hash=canonical_live_research_agent_hash(stripped_plan),
        predecessor_artifact_refs=(growth_artifact_ref,),
        predecessor_application_refs=(growth_application_ref,),
        idempotency_key=f"{base_key}:persist-artifact",
    )

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_ACCOUNT_QUERY_PLAN_EXPANDED",
    ):
        async_to_sync(port.persist_agent_proposal)(request)

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert not AgentArtifact.objects.filter(
        team_run=run,
        producer_role=LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER.value,
    ).exists()


def test_v2_risk_proposal_cannot_relax_deterministic_block() -> None:
    _, _, _, subject, run_input = _graph(slug="live-team-port-v2-risk-block")
    projection = _AgentInputProjection(
        risk_decision=QueryPlanRiskDecisionV2.BLOCK,
        risk_reason_codes=("QUERY_PLAN_PROVIDER_CALL_LIMIT_EXCEEDED",),
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(
            run_roles={
                LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                LiveResearchTeamRoleV1.MARKET_RESEARCHER,
                LiveResearchTeamRoleV1.GROWTH_LEAD,
                LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                LiveResearchTeamRoleV1.RISK_REVIEWER,
            }
        ),
        agent_input_projection_service=projection,
    )
    async_to_sync(port.admit_run)(run_input)
    _seed_growth_lead_prefix(run_input, subject)
    variants = tuple(
        AccountDiscoveryQueryVariantV2(
            variant_id=f"query-variant:unsafe-{ordinal}",
            intent_code=f"UNSAFE_CALL_BUDGET_{ordinal}",
            product_terms=("industrial component",),
            application_terms=("industrial equipment",),
            direct_account_role_terms=("downstream manufacturer",),
            regions=("CN-JS",),
            language="en",
            source_types=(AccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
            max_pages=1,
            max_calls=20,
            max_cost_micros=1,
            cursor_strategy="FIRST_PAGE_ONLY",
            evidence_goal_codes=("DIRECT_ACCOUNT_ROLE",),
            stop_condition_codes=("FIRST_PAGE_COMPLETED",),
        )
        for ordinal in (1, 2)
    )
    unsafe_plan = AccountDiscoveryQueryPlanV2(
        lineage=_lineage_for(run_input, ordinal=4),
        plan_ref="account-query-plan:unsafe-call-budget",
        selected_hypothesis_ref=run_input.subject_ref,
        selected_hypothesis_hash=run_input.subject_content_hash,
        product_snapshot_ref="product-snapshot:focused-live-v1",
        product_snapshot_hash="c" * 64,
        allowed_regions=("CN-JS",),
        allowed_account_types=("OEM",),
        variants=variants,
        total_max_pages=2,
        total_max_calls=40,
        total_max_cost_micros=2,
        deduplication_key_version="legal-domain-dedup-v2",
    )
    account_ref, account_application_ref = _seed_completed_role(
        run_input,
        subject,
        ordinal=4,
        payload=unsafe_plan,
        artifact_type="ACCOUNT_DISCOVERY_QUERY_PLAN",
    )
    base_key = _role_key(run_input, ordinal=5, action="run")
    risk_ref = run_input.role_work_items[4]
    load_request = LiveResearchAgentInputLoadRequestV2(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        role=LiveResearchTeamRoleV1.RISK_REVIEWER,
        work_item_ref=risk_ref.work_item_ref,
        role_ordinal=5,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        subject_ref=run_input.subject_ref,
        subject_content_hash=run_input.subject_content_hash,
        predecessor_artifact_refs=(account_ref,),
        predecessor_application_refs=(account_application_ref,),
        idempotency_key=f"{base_key}:load-input",
    )
    execution_input = async_to_sync(port.load_agent_input)(load_request)
    risk_input = execution_input.risk_reviewer_input
    assert risk_input is not None
    widened_review = QueryPlanRiskReviewV2(
        lineage=risk_input.lineage,
        query_plan_ref=risk_input.query_plan.plan_ref,
        query_plan_hash=risk_input.query_plan_hash,
        decision=QueryPlanRiskDecisionV2.ALLOW,
        reviewed_variant_ids=tuple(
            variant.variant_id for variant in risk_input.query_plan.variants
        ),
        reason_codes=("AGENT_ATTEMPTED_TO_RELAX_GATE",),
    )
    write_request = LiveResearchAgentProposalWriteV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=LiveResearchTeamRoleV1.RISK_REVIEWER,
        work_item_ref=risk_ref.work_item_ref,
        role_ordinal=5,
        proposal=widened_review,
        proposal_hash=canonical_live_research_agent_hash(widened_review),
        predecessor_artifact_refs=(account_ref,),
        predecessor_application_refs=(account_application_ref,),
        idempotency_key=f"{base_key}:persist-artifact",
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_RISK_GATE_WIDENED",
    ):
        async_to_sync(port.persist_agent_proposal)(write_request)

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    risk_item = TeamWorkItem.objects.get(id=risk_ref.work_item_ref.removeprefix("team-work-item:"))
    assert risk_item.status == TeamWorkItemStatus.RUNNING
    assert (
        AgentArtifact.objects.filter(
            team_run=run,
            producer_role=LiveResearchTeamRoleV1.RISK_REVIEWER.value,
        ).count()
        == 0
    )


def test_v2_source_verifier_bridge_defers_without_resolved_v3_input_and_writes_no_artifact() -> (
    None
):
    _, _, _, subject, run_input = _graph(slug="live-team-port-v2-source-defer")
    projection = _AgentInputProjection()
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=set(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:6])),
        agent_input_projection_service=projection,
    )
    async_to_sync(port.admit_run)(run_input)
    _seed_source_verifier_prefix(run_input, subject)
    receipt = _seed_admitted_search_receipt(run_input)
    request = _source_verifier_load_request(run_input, receipt)

    execution_input = async_to_sync(port.load_agent_input)(request)
    assert async_to_sync(port.load_agent_input)(request) == execution_input
    bridge = execution_input.source_verifier_bridge
    assert bridge is not None
    assert bridge.decision == "DEFER"
    assert bridge.source_verifier_run_input is None
    assert bridge.reason_codes == ("FETCH_VERIFIED_EVIDENCE_INDEX_NOT_RESOLVED",)
    assert bridge.wake_event_type == "FETCH_VERIFIED_EVIDENCE_INDEX_READY"
    assert bridge.provider_call_count == 0
    assert bridge.provider_send_count == 0
    assert bridge.customer_side_effect_count == 0

    source_ref = run_input.role_work_items[5]
    source_item = TeamWorkItem.objects.get(
        id=source_ref.work_item_ref.removeprefix("team-work-item:")
    )
    assert source_item.status == TeamWorkItemStatus.QUEUED
    assert source_item.attempt_count == 0
    assert (
        AgentArtifact.objects.filter(
            team_run_id=run_input.team_run_id.removeprefix("team-run:"),
            producer_role=LiveResearchTeamRoleV1.SOURCE_VERIFIER.value,
        ).count()
        == 0
    )

    disposition_request = LiveResearchRoleDispositionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
        work_item_ref=source_ref.work_item_ref,
        role_ordinal=6,
        disposition=LiveResearchRoleDispositionV1.DEFER,
        reason_codes=bridge.reason_codes,
        wake_event_type=bridge.wake_event_type,
        idempotency_key=(
            f"{_role_key(run_input, ordinal=6, action='run')}:defer-source-verifier-bridge"
        ),
    )
    entry = async_to_sync(port.record_role_disposition)(disposition_request)
    assert async_to_sync(port.record_role_disposition)(disposition_request) == entry
    assert entry.disposition == LiveResearchRoleDispositionV1.DEFER
    assert entry.model_request_count == 0
    assert entry.artifact_ref is None
    assert entry.application_ref is None
    source_item.refresh_from_db()
    assert source_item.status == TeamWorkItemStatus.SKIPPED
    assert source_item.attempt_count == 0
    assert source_item.output_artifact_ids == []


def test_v2_source_verifier_whole_web_bridge_defers_without_cninfo_evidence() -> None:
    _, _, _, subject, run_input = _graph(slug="live-team-port-v2-whole-web-source-defer")
    projection = _AgentInputProjection(whole_web=True)
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=set(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:6])),
        agent_input_projection_service=projection,
    )
    async_to_sync(port.admit_run)(run_input)
    _seed_source_verifier_prefix(run_input, subject)
    receipt = _seed_admitted_search_receipt(run_input, whole_web=True)
    request = _source_verifier_load_request(run_input, receipt)

    execution_input = async_to_sync(port.load_agent_input)(request)
    bridge = execution_input.source_verifier_bridge
    assert bridge is not None
    assert bridge.decision == "DEFER"
    assert bridge.source_verifier_run_input is None
    assert bridge.reason_codes == ("SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX",)
    assert bridge.wake_event_type == "SOURCE_EVIDENCE_INDEX_READY"


def test_v2_source_verifier_whole_web_bridge_ready_with_cninfo_evidence() -> None:
    _, _, _, subject, run_input = _graph(slug="live-team-port-v2-whole-web-source-ready")
    projection = _AgentInputProjection(whole_web=True)
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=set(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:6])),
        agent_input_projection_service=projection,
    )
    async_to_sync(port.admit_run)(run_input)
    _seed_source_verifier_prefix(run_input, subject)
    receipt = _seed_admitted_search_receipt(run_input, whole_web=True)
    projection.source_verifier_run_input = _source_verifier_run_input(run_input, receipt)
    request = _source_verifier_load_request(run_input, receipt)

    execution_input = async_to_sync(port.load_agent_input)(request)
    bridge = execution_input.source_verifier_bridge
    assert bridge is not None
    assert bridge.decision == "READY"
    assert bridge.source_verifier_run_input is not None
    assert bridge.reason_codes == ("WHOLE_WEB_CNINFO_REFETCH_BRIDGE_READY",)


@pytest.mark.parametrize(
    ("search_state", "expected_reason", "expected_wake"),
    (
        (
            "NO_SEARCH",
            "SOURCE_VERIFIER_WAITING_FOR_SEARCH_STAGE",
            "SEARCH_STAGE_RECEIPT_RECORDED",
        ),
        (
            "NO_CANDIDATE",
            "SOURCE_VERIFIER_WAITING_FOR_CANDIDATE_REFS",
            "SEARCH_CANDIDATE_REFS_READY",
        ),
        (
            "NO_EVIDENCE",
            "SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX",
            "SOURCE_EVIDENCE_INDEX_READY",
        ),
    ),
)
def test_v2_source_verifier_dynamic_defer_is_derived_from_search_ledger(
    search_state: str,
    expected_reason: str,
    expected_wake: str,
) -> None:
    _, _, _, subject, run_input = _graph(
        slug=f"live-team-port-source-dynamic-{search_state.lower().replace('_', '-')}"
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=set(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:6])),
        agent_input_projection_service=_AgentInputProjection(),
    )
    admission = async_to_sync(port.admit_run)(run_input)
    assert admission.role_directives[5].disposition == LiveResearchRoleDispositionV1.RUN
    _seed_source_verifier_prefix(run_input, subject)

    if search_state != "NO_SEARCH":
        receipt = _seed_admitted_search_receipt(run_input)
        if search_state == "NO_CANDIDATE":
            receipt = receipt.model_copy(
                update={
                    "candidate_observation_refs": (),
                    "source_locator_refs": (),
                    "evidence_index_preparation_refs": (),
                }
            )
        else:
            receipt = receipt.model_copy(update={"evidence_index_preparation_refs": ()})
        run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
        usage = dict(run.usage)
        records = list(usage["live_research_search_stages_v2"])
        record = dict(records[0])
        record["receipt"] = receipt.model_dump(mode="json")
        records[0] = record
        usage["live_research_search_stages_v2"] = records
        run.usage = usage
        run.save(update_fields=["usage", "updated_at"])

    source_ref = run_input.role_work_items[5]
    request = LiveResearchRoleDispositionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
        work_item_ref=source_ref.work_item_ref,
        role_ordinal=6,
        disposition=LiveResearchRoleDispositionV1.DEFER,
        reason_codes=(expected_reason,),
        wake_event_type=expected_wake,
        idempotency_key=_role_key(run_input, ordinal=6, action="defer"),
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_ROLE_DISPOSITION_SCOPE_MISMATCH",
    ):
        async_to_sync(port.record_role_disposition)(
            request.model_copy(update={"reason_codes": ("CALLER_SELECTED_DEFER_REASON",)})
        )

    entry = async_to_sync(port.record_role_disposition)(request)
    assert async_to_sync(port.record_role_disposition)(request) == entry
    assert entry.disposition == LiveResearchRoleDispositionV1.DEFER
    assert entry.reason_codes == (expected_reason,)
    assert entry.wake_event_type == expected_wake
    assert entry.model_request_count == 0
    assert entry.artifact_ref is None
    assert entry.application_ref is None
    source_item = TeamWorkItem.objects.get(
        id=source_ref.work_item_ref.removeprefix("team-work-item:")
    )
    assert source_item.status == TeamWorkItemStatus.SKIPPED
    assert source_item.attempt_count == 0
    assert source_item.output_artifact_ids == []


def test_v2_source_verifier_ready_bridge_rejects_drift_then_starts_exact_v3_lineage() -> None:
    _, _, _, subject, run_input = _graph(slug="live-team-port-v2-source-ready")
    projection = _AgentInputProjection()
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles=set(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:6])),
        agent_input_projection_service=projection,
    )
    async_to_sync(port.admit_run)(run_input)
    _seed_source_verifier_prefix(run_input, subject)
    receipt = _seed_admitted_search_receipt(run_input)
    request = _source_verifier_load_request(run_input, receipt)
    projection.source_verifier_run_input = _source_verifier_run_input(
        run_input,
        receipt,
        team_id=f"company-growth-team:{uuid4()}",
    )

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_READY_MISMATCH",
    ):
        async_to_sync(port.load_agent_input)(request)

    source_ref = run_input.role_work_items[5]
    source_item = TeamWorkItem.objects.get(
        id=source_ref.work_item_ref.removeprefix("team-work-item:")
    )
    assert source_item.status == TeamWorkItemStatus.QUEUED
    assert source_item.attempt_count == 0
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert run.usage.get("live_research_agent_inputs_v2", []) == []

    expected_child_input = _source_verifier_run_input(run_input, receipt)
    projection.source_verifier_run_input = expected_child_input
    execution_input = async_to_sync(port.load_agent_input)(request)
    assert async_to_sync(port.load_agent_input)(request) == execution_input
    bridge = execution_input.source_verifier_bridge
    assert bridge is not None
    assert bridge.decision == "READY"
    assert bridge.source_verifier_run_input == expected_child_input
    assert bridge.reason_codes == ("FETCH_VERIFIED_EVIDENCE_INDEX_BRIDGE_READY",)
    source_item.refresh_from_db()
    assert source_item.status == TeamWorkItemStatus.RUNNING
    assert source_item.attempt_count == 1
    assert source_item.output_artifact_ids == []
    assert (
        AgentArtifact.objects.filter(
            team_run_id=run_input.team_run_id.removeprefix("team-run:"),
            producer_role=LiveResearchTeamRoleV1.SOURCE_VERIFIER.value,
        ).count()
        == 0
    )


def test_live_worker_can_lock_and_accept_only_the_source_verifier_artifact_status() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("mode-role permission transition is PostgreSQL-only")

    organization, _, _, subject, run_input = _graph(slug="live-team-port-source-artifact-role")
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(run_roles={LiveResearchTeamRoleV1.SOURCE_VERIFIER}),
        agent_input_projection_service=_AgentInputProjection(),
    )
    async_to_sync(port.admit_run)(run_input)
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    work_item = TeamWorkItem.objects.get(
        id=run_input.role_work_items[5].work_item_ref.removeprefix("team-work-item:")
    )
    artifact = AgentArtifact.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=run,
        work_item=work_item,
        producer_role=LiveResearchTeamRoleV1.SOURCE_VERIFIER.value,
        artifact_type="SOURCE_VERIFICATION",
        schema_version="showra.growth.source-verification-artifact.v3",
        structured_payload={"proposal": "bounded"},
        source_refs=[],
        evidence_refs=[],
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot=work_item.model_snapshot,
        prompt_version=work_item.prompt_version,
        toolset_version=work_item.toolset_version,
        policy_version="source-verifier-proposal-only-v3",
        status=AgentArtifactStatus.PRODUCED,
        reason_codes=[],
        content_hash="f" * 64,
    )

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute('SET LOCAL ROLE "showra_growth_live"')
        locked = AgentArtifact.objects.select_for_update(of=("self",)).get(pk=artifact.id)
        locked.status = AgentArtifactStatus.ACCEPTED
        locked.save(update_fields=["status", "updated_at"])
        cursor.execute("RESET ROLE")

    artifact.refresh_from_db()
    assert artifact.status == AgentArtifactStatus.ACCEPTED
