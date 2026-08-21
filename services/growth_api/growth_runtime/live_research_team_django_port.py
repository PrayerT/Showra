"""Django/PostgreSQL port for the integrated nine-role LIVE research TeamRun.

The port owns durable admission, typed-Agent persistence, and role-timeline
linearization points.  It uses the existing ``TeamRun.usage`` JSON ledger
rather than introducing a second runtime state machine or a schema migration.
The legacy V1 execution request carries no PydanticAI output, so its ``RUN``
path remains fail closed; V2 persists only an explicit, validated proposal
produced by the Workflow's Agent call.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal, Protocol

from asgiref.sync import sync_to_async
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from pydantic import Field, JsonValue, model_validator

from experiments.models import GrowthProgram, MarketExperiment
from market_research.models import (
    BuyerSignalObservation,
    EvidenceLevel,
    SearchAttemptStatus,
    SearchProviderAdmission,
    SearchRun,
    SourceFetchAttempt,
    search_provider_binding_fingerprint,
)
from market_research.models import (
    canonical_sha256 as market_research_canonical_sha256,
)
from market_research.services import _database_now
from organizations.models import Organization, OrganizationStatus, OrganizationType
from portfolio.models import (
    PortfolioSnapshot,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductPromotionStatus,
)
from providers.contracts import canonical_sha256
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID
from providers.errors import LiveProviderError
from providers.official_disclosure_lookup import OfficialDisclosureDiscoveryRequestV1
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

from .journey_contracts import canonical_payload_hash
from .live_research_agent_contracts import (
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
    RoundStrategyActionV2,
    RoundStrategyProposalV2,
    canonical_live_research_agent_hash,
)
from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundRunInputV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    assert_live_research_discovery_source_verifier_result_v2,
)
from .live_research_discovery_round_django_port import (
    LiveResearchDiscoveryRoundPortError,
    _assert_persisted_source_verifier_success_v2,
    _evidence_complete,
)
from .live_research_doubao_search import (
    DOUBAO_NETWORK_POLICY_HASH,
    LiveResearchDoubaoExecutionAdmissionV1,
    LiveResearchDoubaoSearchExecutionRequestV1,
    LiveResearchDoubaoSearchExecutionResultV1,
    LiveResearchDoubaoSearchExecutorV1,
    _selected_whole_web_variant,
    build_live_research_doubao_execution_admission_v1,
)
from .live_research_doubao_source_verifier import (
    LiveResearchDoubaoSourceVerifierConfigurationError,
    build_doubao_cninfo_refetch_providers_v1,
    fetch_cninfo_evidence_for_doubao_candidate,
    refetch_cninfo_discovery_evidence,
)
from .live_research_exact_search_contracts import (
    ExactSearchPreparationStatusV1,
    LiveResearchAcceptedAgentStageV1,
    LiveResearchExactSearchAuthorityV1,
    LiveResearchExactSearchPreparationLedgerEntryV1,
    LiveResearchExactSearchPreparationRequestV1,
    LiveResearchExactSearchProductBindingV1,
    LiveResearchExactSearchProviderSnapshotV1,
)
from .live_research_exact_search_preparation import (
    prepare_live_research_exact_search_v1,
)
from .live_research_initial_round_contracts import (
    LiveResearchInitialRoundBatchLoadRequestV2,
    LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
)
from .live_research_official_batch import (
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
    LiveResearchOfficialBatchClaimStateV2,
    LiveResearchOfficialBatchExecutionResultV2,
)
from .live_research_official_batch_adapter import (
    LiveResearchOfficialBatchSearchExecutorV2,
    assert_live_research_official_batch_legacy_projection_v2,
)
from .live_research_official_document_authority import (
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
    LiveOfficialResearchCycleAuthorityV1,
    OfficialPublicDocumentFetchAuthorityV1,
    assert_controlled_private_page_mandate_limits_v1,
    assert_live_official_research_cycle_consumption_v1,
    assert_official_public_document_fetch_request_v1,
    resolve_controlled_private_page_authority_v1,
    resolve_live_research_official_authorities_v1,
)
from .live_research_official_search import (
    LIVE_RESEARCH_OFFICIAL_PROVIDER_AUTHORITY_WINDOW_V2,
    LiveResearchOfficialExecutionAdmissionV1,
    LiveResearchOfficialSearchExecutionRequestV1,
    LiveResearchOfficialSearchExecutionResultV1,
    LiveResearchOfficialSearchExecutorV1,
    build_live_research_official_execution_admission_v1,
    build_live_research_official_provider_snapshot_v1,
    build_live_research_official_source_fetch_authority_v1,
)
from .live_research_round_planning import (
    LiveResearchCycleAuthorityFenceV2,
    LiveResearchCycleDecisionV2,
    LiveResearchCycleLineageV2,
    LiveResearchCyclePlanningRequestV2,
    LiveResearchCyclePlanV2,
    LiveResearchCycleProgressV2,
    LiveResearchRoundPlanV2,
    LiveResearchRoundSnapshotV2,
    LiveResearchSourceVerifierTerminalV2,
    build_live_research_cycle_plan_v2,
    build_live_research_round_plan_v2,
    build_live_research_source_verifier_terminal_v2,
    project_live_research_batch_round_snapshot_v2,
    reduce_live_research_cycle_v2,
)
from .live_research_round_scheduler import (
    LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2,
    LiveResearchRoundSchedulingIntentV2,
    build_live_research_round_scheduling_intent_v2,
    deterministic_live_research_round_team_run_id_v2,
    record_live_research_round_scheduling_intent_v2,
)
from .live_research_round_strategy import LiveResearchRoundActionV1
from .live_research_supervisor_contracts import LiveResearchRecoveryWakeFenceV1
from .live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    live_research_team_child_workflow_id_v2,
)
from .live_research_team_agents import (
    LiveAccountResearcherInputV2,
    LiveExperimentManagerInputV2,
    LiveGrowthLeadInputV2,
    LiveMarketResearcherInputV2,
    LivePortfolioStrategistInputV2,
    LiveQueryPlanRiskReviewerInputV2,
    LiveResearchAgentArtifactRefV2,
    LiveResearchAgentExecutionInputV2,
    LiveResearchAgentInputLoadRequestV2,
    LiveResearchAgentProposalWriteV2,
    LiveResearchAgentStageApplicationV2,
    LiveResearchAgentStageApplyRequestV2,
    LiveResearchSearchStageReceiptV2,
    LiveResearchSearchStageRequestV2,
    LiveSourceVerifierChildBridgeV2,
)
from .live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    ContentHash,
    LiveResearchBusinessDecisionV1,
    LiveResearchExactPreparationCompletionRequestV3,
    LiveResearchExecutionLaneReceiptV3,
    LiveResearchExecutionLaneRequestV3,
    LiveResearchExecutionLaneV3,
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionRequestV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleExecutionRequestV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamPersistedTerminalStatusV2,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunAdmissionV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTerminalReceiptV2,
    LiveResearchTeamTerminalRequestV2,
    LiveResearchTeamTerminalStatusV2,
    LiveResearchTeamTimelineV1,
    Reference,
    StrictLiveResearchTeamDTO,
)
from .pilot_account_discovery import pilot_disclosure_query_terms_for_variant
from .pilot_official_evidence import PilotOfficialEvidenceBundleV1, PilotOfficialEvidenceError
from .portfolio_django_port import mandate_content_hash
from .source_verifier_contracts import SourceVerifierRunInputV3

LIVE_RESEARCH_PERSISTENCE_SCHEMA_V1 = "showra.growth.live-research-team-ledger.v1"
LIVE_RESEARCH_ADMISSION_USAGE_KEY_V1 = "live_research_team_admission_v1"
LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1 = "live_research_team_timeline_v1"
LIVE_RESEARCH_RESULT_USAGE_KEY_V1 = "live_research_team_result_v1"
LIVE_RESEARCH_EXECUTION_INTENTS_USAGE_KEY_V1 = "live_research_role_intents_v1"
LIVE_RESEARCH_AGENT_INPUTS_USAGE_KEY_V2 = "live_research_agent_inputs_v2"
LIVE_RESEARCH_AGENT_ARTIFACTS_USAGE_KEY_V2 = "live_research_agent_artifacts_v2"
LIVE_RESEARCH_AGENT_APPLICATIONS_USAGE_KEY_V2 = "live_research_agent_applications_v2"
LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2 = "live_research_search_stages_v2"
LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1 = "live_research_exact_search_preparations_v1"
LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1 = "live_research_official_search_results_v1"
LIVE_RESEARCH_OFFICIAL_BATCH_RESULTS_USAGE_KEY_V2 = "live_research_official_batch_results_v2"
LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1 = (
    "live_research_official_execution_admissions_v1"
)
LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1 = (
    "live_research_official_execution_attempts_v1"
)
LIVE_RESEARCH_DOUBAO_SEARCH_RESULTS_USAGE_KEY_V1 = "live_research_doubao_search_results_v1"
LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSIONS_USAGE_KEY_V1 = (
    "live_research_doubao_execution_admissions_v1"
)
LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPTS_USAGE_KEY_V1 = "live_research_doubao_execution_attempts_v1"
LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1 = "live_research_doubao_cninfo_evidence_v1"
LIVE_RESEARCH_DOUBAO_CONTINUATION_USAGE_KEY_V1 = "live_research_doubao_continuation_v1"
LIVE_RESEARCH_DOUBAO_ROUND_NUMBER_USAGE_KEY_V1 = "live_research_doubao_round_number_v1"
LIVE_RESEARCH_TERMINAL_USAGE_KEY_V2 = "live_research_team_terminal_v2"
LIVE_RESEARCH_EXECUTION_LANE_USAGE_KEY_V3 = "live_research_execution_lane_v3"
LIVE_RESEARCH_EXACT_PREPARATION_COMPLETION_USAGE_KEY_V3 = (
    "live_research_exact_preparation_completion_v3"
)
LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2 = "live_research_initial_round_batch_v2"
LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2 = "live_research_round_plan_v2"
LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2 = (
    "live_research_initial_round_source_verifier_claims_v2"
)
LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2 = (
    "live_research_initial_round_source_verifier_terminals_v2"
)
LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2 = "live_research_cycle_plan_v2"
LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2 = "live_research_round_snapshot_v2"
LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2 = "live_research_cycle_decision_v2"
LIVE_RESEARCH_AGENT_POLICY_VERSION_V2 = "live-research-agent-application.v2"
LIVE_RESEARCH_AGENT_APPLICATION_SERVICE_VERSION_V2 = "live-research-agent-application-service.v2"
_LIVE_OPERATIONAL_MATERIALIZATION_SCHEMA = "live-operational-materialization-v1"


class LiveResearchTeamPersistenceConflict(RuntimeError):
    """A persisted ref, fence, ledger entry, or idempotency key drifted."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class _LiveResearchOfficialExecutionAttemptV1(StrictLiveResearchTeamDTO):
    """Immutable pre-I/O claim; an unsettled claim may never execute again."""

    schema_version: Literal["showra.growth.live-research-official-execution-attempt.v1"] = (
        "showra.growth.live-research-official-execution-attempt.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    search_stage_idempotency_key: Reference
    attempt_ref: Reference
    attempt_hash: ContentHash
    execution_admission_ref: Reference
    execution_admission_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    execution_request_hash: ContentHash
    search_provider_call_limit: Literal[1] = 1
    source_fetch_attempt_limit: int = Field(ge=1, le=6)
    network_operation_limit: int = Field(ge=2, le=7)
    state: Literal["BEGUN"] = "BEGUN"
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def attempt_is_hash_bound(self) -> _LiveResearchOfficialExecutionAttemptV1:
        if self.network_operation_limit != (
            self.search_provider_call_limit + self.source_fetch_attempt_limit
        ):
            raise ValueError("official execution attempt limit drifted")
        expected = canonical_payload_hash(
            self.model_dump(mode="json", exclude={"attempt_ref", "attempt_hash"})
        )
        if (
            self.attempt_hash != expected
            or self.attempt_ref != f"official-execution-attempt:{expected[:32]}"
        ):
            raise ValueError("official execution attempt hash is invalid")
        return self


class _LiveResearchDoubaoExecutionAttemptV1(StrictLiveResearchTeamDTO):
    """不可逆的 whole-web 检索事前 claim；未结清的 claim 不得再次执行。"""

    schema_version: Literal["showra.growth.live-research-doubao-execution-attempt.v1"] = (
        "showra.growth.live-research-doubao-execution-attempt.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    search_stage_idempotency_key: Reference
    attempt_ref: Reference
    attempt_hash: ContentHash
    execution_admission_ref: Reference
    execution_admission_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    execution_request_hash: ContentHash
    search_provider_call_limit: Literal[1] = 1
    source_fetch_attempt_limit: Literal[0] = 0
    network_operation_limit: Literal[1] = 1
    state: Literal["BEGUN"] = "BEGUN"
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def attempt_is_hash_bound(self) -> _LiveResearchDoubaoExecutionAttemptV1:
        if self.network_operation_limit != (
            self.search_provider_call_limit + self.source_fetch_attempt_limit
        ):
            raise ValueError("whole-web execution attempt limit drifted")
        expected = canonical_payload_hash(
            self.model_dump(mode="json", exclude={"attempt_ref", "attempt_hash"})
        )
        if (
            self.attempt_hash != expected
            or self.attempt_ref != f"doubao-execution-attempt:{expected[:32]}"
        ):
            raise ValueError("whole-web execution attempt hash is invalid")
        return self


class ResolvedLiveResearchSubjectV1(StrictLiveResearchTeamDTO):
    """Canonical domain subject loaded independently of Workflow input."""

    subject_ref: Reference
    subject_content_hash: ContentHash
    subject_type: Reference
    subject_id: uuid.UUID
    subject_version: int = Field(ge=1)


class LiveResearchSubjectResolverV1(Protocol):
    def resolve(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> ResolvedLiveResearchSubjectV1: ...


class LiveResearchAdmissionPolicyV1(Protocol):
    def admit(
        self,
        run_input: LiveResearchTeamRunInputV1,
        subject: ResolvedLiveResearchSubjectV1,
    ) -> LiveResearchTeamRunAdmissionV1: ...


class LiveResearchAgentInputProjectionServiceV2(Protocol):
    """Deterministic DB projection provider; it must not call a model or Provider."""

    def load(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
        *,
        mandate: GrowthMandate,
        subject: ResolvedLiveResearchSubjectV1,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> LiveResearchAgentExecutionInputV2: ...


@dataclass(frozen=True, slots=True)
class _RuntimeGraph:
    organization: Organization
    team: CompanyGrowthTeam
    mandate: GrowthMandate
    binding: TeamRuntimeBinding
    team_run: TeamRun
    work_items: tuple[TeamWorkItem, ...]
    run_input: LiveResearchTeamRunInputV1
    subject: ResolvedLiveResearchSubjectV1


@dataclass(frozen=True, slots=True)
class _PreparedOfficialSearchV1:
    request: LiveResearchSearchStageRequestV2
    request_hash: str
    execution_request: LiveResearchOfficialSearchExecutionRequestV1
    execution_admission: LiveResearchOfficialExecutionAdmissionV1
    execution_attempt: _LiveResearchOfficialExecutionAttemptV1
    exact_search_preparation_ref: str
    exact_search_preparation_hash: str


@dataclass(frozen=True, slots=True)
class _PreparedDoubaoSearchV1:
    request: LiveResearchSearchStageRequestV2
    request_hash: str
    execution_request: LiveResearchDoubaoSearchExecutionRequestV1
    execution_admission: LiveResearchDoubaoExecutionAdmissionV1
    execution_attempt: _LiveResearchDoubaoExecutionAttemptV1
    exact_search_preparation_ref: str
    exact_search_preparation_hash: str


@dataclass(frozen=True, slots=True)
class _InitialCycleFinalizationClosureV2:
    batch: LiveResearchDiscoveryRoundBatchReceiptV2
    terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...]
    snapshot: LiveResearchRoundSnapshotV2
    decision: LiveResearchCycleDecisionV2
    intent: LiveResearchRoundSchedulingIntentV2 | None


_ROLE_WORK_TYPES_V1 = {
    role: f"LIVE_RESEARCH_{role.value}" for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
}
_ROLE_ARTIFACT_SCHEMAS_V1 = {
    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST: "showra.growth.live-hypothesis-proposal.v2",
    LiveResearchTeamRoleV1.MARKET_RESEARCHER: "showra.growth.market-research-review.v2",
    LiveResearchTeamRoleV1.GROWTH_LEAD: "showra.growth.growth-lead-selection.v2",
    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER: ("showra.growth.account-discovery-query-plan.v2"),
    LiveResearchTeamRoleV1.RISK_REVIEWER: "showra.growth.query-plan-risk-review.v2",
    LiveResearchTeamRoleV1.SOURCE_VERIFIER: ("showra.growth.source-verifier-agent-artifact.v3"),
    LiveResearchTeamRoleV1.EXPERIMENT_MANAGER: "showra.growth.round-strategy-proposal.v2",
    LiveResearchTeamRoleV1.CONTENT_SPECIALIST: "showra.growth.content-plan.v1",
    LiveResearchTeamRoleV1.ENGAGEMENT_AGENT: "showra.growth.engagement-plan.v1",
}
_TYPED_PROPOSAL_ROLES_V2 = {
    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
    LiveResearchTeamRoleV1.MARKET_RESEARCHER,
    LiveResearchTeamRoleV1.GROWTH_LEAD,
    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
    LiveResearchTeamRoleV1.RISK_REVIEWER,
    LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
}
_TYPED_ARTIFACT_TYPES_V2 = {
    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST: "LIVE_HYPOTHESIS_PROPOSAL",
    LiveResearchTeamRoleV1.MARKET_RESEARCHER: "MARKET_RESEARCH_REVIEW",
    LiveResearchTeamRoleV1.GROWTH_LEAD: "GROWTH_LEAD_SELECTION",
    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER: "ACCOUNT_DISCOVERY_QUERY_PLAN",
    LiveResearchTeamRoleV1.RISK_REVIEWER: "QUERY_PLAN_RISK_REVIEW",
    LiveResearchTeamRoleV1.EXPERIMENT_MANAGER: "ROUND_STRATEGY_PROPOSAL",
}
_RISK_DECISION_SEVERITY_V2 = {
    QueryPlanRiskDecisionV2.ALLOW: 0,
    QueryPlanRiskDecisionV2.REVIEW: 1,
    QueryPlanRiskDecisionV2.BLOCK: 2,
}
_MARKET_RESEARCH_FIT_SEVERITY_V2 = {
    MarketResearchFitV2.BLOCK: 0,
    MarketResearchFitV2.REVIEW: 1,
    MarketResearchFitV2.PROCEED: 2,
}
_GROWTH_DECISION_SEVERITY_V2 = {
    GrowthLeadDecisionV2.SELECT: 0,
    GrowthLeadDecisionV2.REVIEW: 1,
    GrowthLeadDecisionV2.BLOCK: 2,
}


@dataclass(frozen=True, slots=True)
class _DeterministicQueryPlanGateV2:
    decision: QueryPlanRiskDecisionV2
    blocked_variant_ids: tuple[str, ...]
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _SourceVerifierDynamicDeferV2:
    idempotency_key: str
    reason_codes: tuple[str, ...]
    wake_event_type: str


def _canonical_hash(value: JsonValue | dict[str, JsonValue]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def canonical_live_research_initial_cycle_result_refs_v2(
    *,
    team_run_id: uuid.UUID | str,
    result: LiveResearchTeamRunResultV1,
    batch: LiveResearchDiscoveryRoundBatchReceiptV2,
    snapshot: LiveResearchRoundSnapshotV2,
    decision: LiveResearchCycleDecisionV2,
    terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...],
    scheduling_intent: LiveResearchRoundSchedulingIntentV2 | None,
) -> list[str]:
    """Return the exact ordered first-round terminal and scheduling closure."""

    normalized_team_run_id = str(team_run_id).removeprefix("team-run:")
    refs: list[str] = [
        f"live-research-team-result:{normalized_team_run_id}",
        batch.research_cycle_ref,
        batch.receipt_ref,
        batch.batch_result_ref,
        snapshot.round_plan_ref,
        snapshot.snapshot_ref,
        decision.decision_ref,
    ]
    for entry in result.timeline.entries:
        if entry.artifact_ref is not None:
            refs.append(entry.artifact_ref)
        if entry.application_ref is not None:
            refs.append(entry.application_ref)
    for issuer in batch.batch_result.issuer_terminal_results:
        refs.append(f"official-issuer-terminal:{issuer.result_hash[7:39]}")
        if issuer.official_evidence is not None:
            refs.append(issuer.official_evidence.evidence_index.evidence_index_ref)
    for terminal in terminals:
        refs.extend(
            (
                terminal.terminal_ref,
                terminal.run_input_ref,
                terminal.evidence_index_ref,
                terminal.source_verifier_result_ref,
            )
        )
        if terminal.artifact_ref is not None:
            refs.append(terminal.artifact_ref)
        if terminal.application_ref is not None:
            refs.append(terminal.application_ref)
    if scheduling_intent is not None:
        refs.append(scheduling_intent.intent_ref)
    return list(dict.fromkeys(refs))


def _fail(reason_code: str, message: str) -> None:
    raise LiveResearchTeamPersistenceConflict(reason_code, message)


def _refetch_doubao_cninfo_evidence_best_effort(
    *,
    batch,
    product_terms: tuple[str, ...],
    application_terms: tuple[str, ...],
    document_authority,
    document_hash: str,
    receipt_key_version: str,
    receipt_key_sha256: str,
    organization_id: str,
) -> list[PilotOfficialEvidenceBundleV1]:
    """Run the CNInfo refetch for every Doubao candidate (best effort).

    A candidate whose legal name has no official disclosure target (or whose
    fetch/evidence validation fails) is skipped and stays UNVERIFIED; the
    successful ``PilotOfficialEvidenceBundleV1`` objects are returned for the
    downstream SourceVerifier.  This is pure network I/O and must never run
    inside a PostgreSQL transaction.
    """

    source_fetch_authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=document_authority,
        mandate_authority_hash=document_hash,
        receipt_key_version=receipt_key_version,
        receipt_key_sha256=receipt_key_sha256,
    )
    lookup, fetch = build_doubao_cninfo_refetch_providers_v1(
        source_fetch_authority=source_fetch_authority
    )
    bundles: list[object] = []
    with lookup, fetch:
        for candidate in batch.candidates:
            try:
                bundles.append(
                    fetch_cninfo_evidence_for_doubao_candidate(
                        candidate=candidate,
                        batch=batch,
                        product_terms=product_terms,
                        application_terms=application_terms,
                        lookup_provider=lookup,
                        fetch_provider=fetch,
                        organization_id=organization_id,
                    )
                )
            except (
                LiveResearchDoubaoSourceVerifierConfigurationError,
                LiveProviderError,
                PilotOfficialEvidenceError,
            ):
                continue
        # Deterministic fallback: when Doubao candidates carry noisy/former names
        # that CNInfo legal-name lookup cannot resolve, run CNInfo keyword
        # discovery with the frozen Agent terms to surface listed companies
        # (美湖股份/海昌新材 ...) and refetch their official PDFs into evidence.
        bundles.extend(
            refetch_cninfo_discovery_evidence(
                lookup_provider=lookup,
                fetch_provider=fetch,
                product_terms=product_terms,
                application_terms=application_terms,
                organization_id=organization_id,
            )
        )
    return bundles


def _read_team_run_input_read_only(team_run_id: uuid.UUID) -> LiveResearchTeamRunInputV1:
    """Read a TeamRun's immutable input without taking any row lock."""

    team_run = TeamRun.objects.get(pk=team_run_id)
    return LiveResearchTeamRunInputV1.model_validate(team_run.usage["run_input"])


def _exact_preparation_provider_rows_absent(
    *,
    organization_id: uuid.UUID,
    mandate_id: uuid.UUID,
    team_run_id: uuid.UUID,
) -> bool:
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.growth_live_exact_preparation_provider_rows_absent_v1(%s, %s, %s)",
                [organization_id, mandate_id, team_run_id],
            )
            row = cursor.fetchone()
        return row == (True,)
    return not (
        SearchRun.objects.filter(
            organization_id=organization_id,
            mandate_id=mandate_id,
        ).exists()
        or SourceFetchAttempt.objects.filter(
            search_run__organization_id=organization_id,
            search_run__mandate_id=mandate_id,
        ).exists()
    )


def _uuid_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _fail("LIVE_RESEARCH_REF_INVALID", f"{field} must use the {prefix}: prefix")
    candidate = value[len(marker) :].split(":", 1)[0]
    try:
        parsed = uuid.UUID(candidate)
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_REF_INVALID",
            f"{field} does not contain a canonical UUID",
        ) from exc
    if candidate != str(parsed):
        _fail("LIVE_RESEARCH_REF_INVALID", f"{field} UUID is not canonical")
    return parsed


def _entity_ref(value: str, *, field: str) -> uuid.UUID:
    try:
        parsed = uuid.UUID(value)
    except (AttributeError, TypeError, ValueError):
        if ":" not in value:
            _fail("LIVE_RESEARCH_REF_INVALID", f"{field} has no entity prefix")
        candidate = value.split(":", 1)[1].split(":", 1)[0]
        try:
            parsed = uuid.UUID(candidate)
        except (AttributeError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_REF_INVALID",
                f"{field} does not contain a canonical UUID",
            ) from exc
        if candidate != str(parsed):
            _fail("LIVE_RESEARCH_REF_INVALID", f"{field} UUID is not canonical")
    return parsed


def _work_item_ref(item_id: uuid.UUID) -> str:
    return f"team-work-item:{item_id}"


def _role_ordinal(role: LiveResearchTeamRoleV1) -> int:
    return LIVE_RESEARCH_TEAM_ROLE_ORDER_V1.index(role) + 1


def _subject_prefix(subject_ref: str) -> str:
    prefix = subject_ref.split(":", 1)[0].replace("-", "_").upper()
    if not prefix or len(prefix) > 80:
        _fail("LIVE_RESEARCH_SUBJECT_INVALID", "subject type is invalid")
    return prefix


def _child_workflow_id(run_input: LiveResearchTeamRunInputV1) -> str:
    run_id = _uuid_ref(run_input.team_run_id, prefix="team-run", field="team_run_id")
    team_id = _entity_ref(run_input.team_id, field="team_id")
    return live_research_team_child_workflow_id_v2(
        team_id=str(team_id),
        activation_epoch=run_input.activation_epoch,
        team_run_id=str(run_id),
    )


def _run_input_without_product_truth(
    value: LiveResearchTeamRunInputV1 | dict,
) -> dict:
    """Dump a TeamRun input with the later-attached receipt detached.

    The Doubao materializer freezes the next TeamRun input while the
    Supervisor attaches the fresh ProductTruth receipt only when it dispatches
    the child.  The persisted ``run_input`` can therefore carry
    ``product_truth_receipt=None`` while the live admission/terminalization
    request carries the new receipt.  Scope and terminal fences compare the
    immutable control-graph fields, not the receipt that arrives later.
    """
    if isinstance(value, LiveResearchTeamRunInputV1):
        return value.model_copy(
            update={"product_truth_receipt": None}
        ).model_dump(mode="json")
    normalized = dict(value)
    normalized["product_truth_receipt"] = None
    return normalized


def _has_exact_current_degraded_recovery_wake(
    *,
    run_input: LiveResearchTeamRunInputV1,
    organization: Organization,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
) -> bool:
    """Prove that this exact child came from the current recovery WAKE.

    ``control_team`` freezes the capability under the RuntimeBinding lock.
    Temporal can start this exact child only after the Supervisor receives the
    matching WAKE, while PostgreSQL admission remains independent of the later
    dispatcher-success projection.  DEGRADED is never generally runnable.
    """

    if (
        team.status != TeamStatus.DEGRADED
        or binding.observed_state != RuntimeObservedState.DEGRADED
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.last_domain_revision < 1
        or run_input.product_truth_receipt is None
    ):
        return False
    commands = list(
        RuntimeCommand.objects.filter(
            organization=organization,
            team=team,
            runtime_binding=binding,
            team_run__isnull=True,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
            command_type=RuntimeCommandType.WAKE,
            expected_state="WAKE_ACCEPTED",
            target_generation=binding.generation,
            domain_revision=binding.last_domain_revision,
            actor_type=CommandActorType.USER,
            status__in=[
                RuntimeCommandStatus.OUTBOXED,
                RuntimeCommandStatus.DELIVERED,
                RuntimeCommandStatus.APPLIED,
            ],
        )
    )
    if len(commands) != 1:
        return False
    command = commands[0]
    try:
        fence = LiveResearchRecoveryWakeFenceV1.model_validate(command.payload["recovery_fence"])
        frozen_run_input = LiveResearchTeamRunInputV1.model_validate(
            command.payload["live_research_run_input"]
        )
        wake_ref = str(command.payload["wake_ref"])
        runtime_lane = str(command.payload["runtime_lane"])
        team_run_uuid = _uuid_ref(
            run_input.team_run_id,
            prefix="team-run",
            field="team_run_id",
        )
    except (KeyError, TypeError, ValueError):
        return False
    run_without_product_truth = run_input.model_copy(update={"product_truth_receipt": None})
    expected_wake_ref = f"manual-wake:{team_run_uuid}"
    if (
        runtime_lane != "AGENT_LED_LIVE_RESEARCH_V2"
        or frozen_run_input.product_truth_receipt is not None
        or frozen_run_input != run_without_product_truth
        or wake_ref != expected_wake_ref
        or fence.organization_id != run_input.organization_id
        or fence.team_id != run_input.team_id
        or fence.runtime_binding_id != run_input.runtime_binding_id
        or fence.activation_epoch != binding.activation_epoch
        or fence.binding_generation != binding.generation
        or fence.domain_revision != command.domain_revision
        or fence.team_run_id != run_input.team_run_id
        or fence.wake_ref != wake_ref
    ):
        return False
    terminal_statuses = {
        TeamRunStatus.COMPLETED,
        TeamRunStatus.CANCELLED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }
    return not TeamRun.objects.filter(
        pk=team_run_uuid,
        status__in=terminal_statuses,
    ).exists()


def _role_idempotency_key(
    run_input: LiveResearchTeamRunInputV1,
    *,
    role_ordinal: int,
    action: str,
) -> str:
    digest = hashlib.sha256(
        (f"{run_input.organization_id}:{run_input.team_run_id}:{role_ordinal}:{action}").encode()
    ).hexdigest()[:32]
    return f"live-research-role:{role_ordinal}:{action}:{digest}"


def _execution_lane_idempotency_key(run_input: LiveResearchTeamRunInputV1) -> str:
    digest = hashlib.sha256(
        f"{run_input.organization_id}:{run_input.team_run_id}:execution-lane:v3".encode()
    ).hexdigest()[:32]
    return f"live-research-execution-lane:{digest}"


def _admission_from_usage(team_run: TeamRun) -> LiveResearchTeamRunAdmissionV1:
    try:
        return LiveResearchTeamRunAdmissionV1.model_validate(
            team_run.usage[LIVE_RESEARCH_ADMISSION_USAGE_KEY_V1]
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_ADMISSION_LEDGER_INVALID",
            "TeamRun admission ledger is absent or invalid",
        ) from exc


def _timeline_entries(team_run: TeamRun) -> tuple[LiveResearchRoleTimelineEntryV1, ...]:
    try:
        values = team_run.usage[LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1]["entries"]
        return tuple(
            LiveResearchRoleTimelineEntryV1.model_validate(value["entry"]) for value in values
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_TIMELINE_LEDGER_INVALID",
            "TeamRun timeline ledger is absent or invalid",
        ) from exc


def _entry_for_idempotency_key(
    team_run: TeamRun,
    *,
    idempotency_key: str,
    request_hash: str,
) -> LiveResearchRoleTimelineEntryV1 | None:
    ledger = team_run.usage[LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1]
    for value in ledger["entries"]:
        if value["idempotency_key"] != idempotency_key:
            continue
        if value["request_hash"] != request_hash:
            _fail(
                "LIVE_RESEARCH_ROLE_IDEMPOTENCY_CONFLICT",
                "role idempotency key was reused with different input",
            )
        return LiveResearchRoleTimelineEntryV1.model_validate(value["entry"])
    return None


def _v2_ledger_record(
    team_run: TeamRun,
    *,
    usage_key: str,
    idempotency_key: str,
    request_hash: str | None = None,
) -> dict[str, object] | None:
    values = team_run.usage.get(usage_key, [])
    if not isinstance(values, list):
        _fail("LIVE_RESEARCH_V2_LEDGER_INVALID", f"{usage_key} is not a list")
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get("idempotency_key"), str):
            _fail("LIVE_RESEARCH_V2_LEDGER_INVALID", f"{usage_key} contains an invalid row")
        if value["idempotency_key"] != idempotency_key:
            continue
        if request_hash is not None and value.get("request_hash") != request_hash:
            _fail(
                "LIVE_RESEARCH_V2_IDEMPOTENCY_CONFLICT",
                "V2 persistence key was reused with different input",
            )
        if not isinstance(value.get("request"), dict) or not isinstance(value.get("receipt"), dict):
            _fail("LIVE_RESEARCH_V2_LEDGER_INVALID", f"{usage_key} row is incomplete")
        return value
    return None


def _source_verifier_dynamic_defer_from_search_ledger(
    team_run: TeamRun,
    *,
    run_input: LiveResearchTeamRunInputV1,
    role_ordinal: int,
) -> _SourceVerifierDynamicDeferV2 | None:
    """Derive the coordinator's pre-child DEFER from durable Search state.

    The formal admission deliberately keeps SourceVerifier at ``RUN``.  When
    Search has not produced the one candidate/evidence pair required by the
    child boundary, the Workflow records a visible DEFER instead.  Persistence
    must independently derive that transition from the TeamRun ledger; caller
    supplied reason, wake, and idempotency values are never authority.
    """

    risk_base_key = _role_idempotency_key(
        run_input,
        role_ordinal=_role_ordinal(LiveResearchTeamRoleV1.RISK_REVIEWER),
        action="run",
    )
    record = _v2_ledger_record(
        team_run,
        usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
        idempotency_key=f"{risk_base_key}:search-stage",
    )
    receipt: LiveResearchSearchStageReceiptV2 | None = None
    if record is not None:
        try:
            receipt = LiveResearchSearchStageReceiptV2.model_validate(record["receipt"])
        except (TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_SEARCH_STAGE_LEDGER_INVALID",
                "SourceVerifier DEFER could not validate the durable Search receipt",
            ) from exc
        if (
            receipt.organization_id != run_input.organization_id
            or receipt.team_run_id != run_input.team_run_id
        ):
            _fail(
                "LIVE_RESEARCH_SEARCH_STAGE_LINEAGE_MISMATCH",
                "SourceVerifier DEFER Search receipt crossed TeamRun lineage",
            )

    if receipt is None:
        reason_code = "SOURCE_VERIFIER_WAITING_FOR_SEARCH_STAGE"
        wake_event_type = "SEARCH_STAGE_RECEIPT_RECORDED"
    elif not receipt.admitted:
        reason_code = "SOURCE_VERIFIER_BLOCKED_BY_SEARCH_ADMISSION"
        wake_event_type = "SEARCH_STAGE_ADMISSION_CHANGED"
    elif not receipt.candidate_observation_refs:
        reason_code = "SOURCE_VERIFIER_WAITING_FOR_CANDIDATE_REFS"
        wake_event_type = "SEARCH_CANDIDATE_REFS_READY"
    elif not receipt.evidence_index_preparation_refs:
        reason_code = "SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX"
        wake_event_type = "SOURCE_EVIDENCE_INDEX_READY"
    else:
        return None

    return _SourceVerifierDynamicDeferV2(
        idempotency_key=_role_idempotency_key(
            run_input,
            role_ordinal=role_ordinal,
            action="defer",
        ),
        reason_codes=(reason_code,),
        wake_event_type=wake_event_type,
    )


def _append_v2_ledger_record(
    team_run: TeamRun,
    *,
    usage_key: str,
    idempotency_key: str,
    request_hash: str,
    request: dict[str, JsonValue],
    receipt: dict[str, JsonValue],
) -> None:
    usage = dict(team_run.usage)
    values = list(usage.get(usage_key, []))
    if any(
        isinstance(value, dict) and value.get("idempotency_key") == idempotency_key
        for value in values
    ):
        _fail(
            "LIVE_RESEARCH_V2_IDEMPOTENCY_CONFLICT",
            "V2 persistence key was already recorded",
        )
    values.append(
        {
            "idempotency_key": idempotency_key,
            "request_hash": request_hash,
            "request": request,
            "receipt": receipt,
        }
    )
    usage[usage_key] = values
    team_run.usage = usage
    team_run.save(update_fields=["usage", "updated_at"])


def _doubao_whole_web_search_recorded(team_run: TeamRun) -> bool:
    """Return True when this TeamRun's Search stage ran the Doubao whole-web lane.

    The whole-web lane never carries an official (CNInfo) execution admission,
    so ``official_execution_admission_ref is None`` on an admitted Search-stage
    receipt is the unambiguous signal.  The CNInfo official lane always sets it.
    """

    records = team_run.usage.get(LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2, [])
    if not isinstance(records, list):
        return False
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("receipt"), dict):
            continue
        receipt = record["receipt"]
        if receipt.get("admitted") and receipt.get("official_execution_admission_ref") is None:
            return True
    return False


def _doubao_continuation_decision(
    team_run: TeamRun,
    *,
    cycle_authority,
) -> dict | None:
    """Record a bounded Doubao whole-web continuation decision.

    The Doubao lane is a single bounded web search plus CNInfo refetch, so it
    has no date-window cycle ledger.  This projects the same ITERATE/STOP
    signal from the refetch evidence count so the control plane can keep
    rotating internal research without an official CNInfo cycle plan.
    """

    if cycle_authority is None:
        return None
    evidence = team_run.usage.get(LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1)
    # Count distinct candidate-name hints rather than raw evidence bundles: one
    # candidate can produce several refetch bundles and must not inflate the
    # "net new issuers" signal.  The whole-web lane is a lead pool, so this is
    # a deterministic name-level dedupe, not a canonical identity merge.
    evidence_list = evidence if isinstance(evidence, list) else []
    net_new = len(
        {
            (bundle.get("candidate_name_hint") or "").strip().casefold()
            for bundle in evidence_list
            if isinstance(bundle, dict)
        }
        - {""}
    )
    round_number = int(
        team_run.usage.get(LIVE_RESEARCH_DOUBAO_ROUND_NUMBER_USAGE_KEY_V1, 1) or 1
    )
    max_rounds = int(getattr(cycle_authority, "max_rounds", 1))
    action = "ITERATE" if net_new > 0 and round_number < max_rounds else "STOP"
    reason_codes = ("NET_NEW_ISSUERS_FOUND",) if net_new > 0 else ("NO_NET_NEW_ISSUERS",)
    return {
        "schema_version": "showra.growth.live-research-doubao-continuation.v1",
        "round_number": round_number,
        "max_rounds": max_rounds,
        "net_new_issuer_count": net_new,
        "action": action,
        "reason_codes": list(reason_codes),
    }


def _canonical_buyer_evidence_refs(team_run: TeamRun) -> tuple[str, ...]:
    """Read fetched buyer evidence scoped to this TeamRun's Search receipts.

    The formal official lane commits its receipt-verified evidence bundle to
    the TeamRun before the independent SourceVerifier starts.  That immutable
    ledger is its source of truth; querying legacy ``BuyerSignalObservation``
    rows here would both cross the official bridge and require unrelated
    market-research table privileges.  Old non-official histories retain the
    canonical BuyerSignal fallback below.
    """

    if _doubao_whole_web_search_recorded(team_run):
        # The whole-web lane keeps candidates UNVERIFIED and never writes the
        # canonical market-research tables.  Its fetched buyer evidence lives in
        # the CNInfo-refetch bundles consumed by the SourceVerifier bridge.
        bundles = team_run.usage.get(LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1)
        if not isinstance(bundles, list):
            return ()
        return tuple(
            PilotOfficialEvidenceBundleV1.model_validate(bundle).evidence_index.evidence_index_ref
            for bundle in bundles
            if isinstance(bundle, dict)
        )

    official_records = team_run.usage.get(LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1)
    if official_records is not None:
        if not isinstance(official_records, list):
            _fail(
                "LIVE_RESEARCH_OFFICIAL_SEARCH_LEDGER_INVALID",
                "official Search result ledger is not a list",
            )
        evidence_refs: list[str] = []
        for record in official_records:
            if not isinstance(record, dict) or not isinstance(record.get("receipt"), dict):
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_SEARCH_LEDGER_INVALID",
                    "official Search result receipt is invalid",
                )
            result = LiveResearchOfficialSearchExecutionResultV1.model_validate(record["receipt"])
            if (
                result.organization_id != team_run.usage["run_input"]["organization_id"]
                or result.team_run_id != f"team-run:{team_run.id}"
            ):
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_SEARCH_LEDGER_INVALID",
                    "official Search result crossed its TeamRun scope",
                )
            evidence = result.official_evidence
            if evidence is None:
                continue
            if (
                not evidence.receipt_durable
                or evidence.receipt_key_scope != "CONFIGURED_DURABLE"
                or not evidence.provider_receipt_verified
                or not evidence.official_route_verified
            ):
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_EVIDENCE_RECEIPT_INVALID",
                    "official evidence is not backed by a durable verified receipt",
                )
            evidence_refs.extend(item.evidence_snapshot_ref for item in evidence.citations)
        return tuple(dict.fromkeys(evidence_refs))

    records = team_run.usage.get(LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2, [])
    if not isinstance(records, list):
        _fail("LIVE_RESEARCH_SEARCH_LEDGER_INVALID", "Search-stage ledger is not a list")
    candidate_ids: set[uuid.UUID] = set()
    search_run_ids: set[uuid.UUID] = set()
    admitted_provider_calls = 0
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("receipt"), dict):
            _fail("LIVE_RESEARCH_SEARCH_LEDGER_INVALID", "Search-stage receipt is invalid")
        receipt = LiveResearchSearchStageReceiptV2.model_validate(record["receipt"])
        if receipt.organization_id != team_run.usage["run_input"]["organization_id"]:
            _fail("LIVE_RESEARCH_SEARCH_LEDGER_INVALID", "Search-stage organization drifted")
        if not receipt.admitted:
            continue
        admitted_provider_calls += receipt.research_provider_call_count
        candidate_ids.update(
            _uuid_ref(
                value,
                prefix="search-candidate-observation",
                field="candidate_observation_ref",
            )
            for value in receipt.candidate_observation_refs
        )
        search_run_ids.update(
            _uuid_ref(value, prefix="search-run", field="search_run_ref")
            for value in receipt.search_run_refs
        )
    if admitted_provider_calls <= 0 or not candidate_ids or not search_run_ids:
        return ()
    signals = BuyerSignalObservation.objects.filter(
        organization=team_run.organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        candidate_observation_id__in=candidate_ids,
        candidate_observation__search_run_id__in=search_run_ids,
        source_evidence__fetch_receipt_verified=True,
        source_evidence__evidence_level=EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        source_evidence__source_fetch_attempt__isnull=False,
        source_evidence__source_fetch_attempt__operation_key__isnull=False,
        source_evidence__source_fetch_attempt__status=SearchAttemptStatus.SUCCEEDED,
        source_evidence__source_fetch_attempt__completed_at__isnull=False,
        source_evidence__source_fetch_attempt__ledger_completed_at__isnull=False,
    ).order_by("id")
    return tuple(f"buyer-signal-observation:{signal.id}" for signal in signals)


def _execution_role_input(
    execution_input: LiveResearchAgentExecutionInputV2,
) -> (
    LivePortfolioStrategistInputV2
    | LiveMarketResearcherInputV2
    | LiveGrowthLeadInputV2
    | LiveAccountResearcherInputV2
    | LiveQueryPlanRiskReviewerInputV2
    | LiveExperimentManagerInputV2
):
    value = {
        LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST: (execution_input.portfolio_strategist_input),
        LiveResearchTeamRoleV1.MARKET_RESEARCHER: execution_input.market_researcher_input,
        LiveResearchTeamRoleV1.GROWTH_LEAD: execution_input.growth_lead_input,
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER: execution_input.account_researcher_input,
        LiveResearchTeamRoleV1.RISK_REVIEWER: execution_input.risk_reviewer_input,
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER: execution_input.experiment_manager_input,
    }[execution_input.role]
    if value is None:  # Defensive against a corrupted JSON ledger bypassing constructor use.
        _fail("LIVE_RESEARCH_AGENT_INPUT_INVALID", "role input payload is absent")
    return value


def _assert_agent_lineage(
    lineage: LiveResearchAgentLineageV2,
    *,
    graph: _RuntimeGraph,
    work_item: TeamWorkItem,
) -> None:
    if (
        lineage.organization_id != graph.run_input.organization_id
        or lineage.team_run_id != graph.run_input.team_run_id
        or lineage.work_item_ref != _work_item_ref(work_item.id)
        or lineage.mandate_ref != graph.run_input.mandate_ref
        or lineage.mandate_content_hash != graph.run_input.mandate_content_hash
        or lineage.subject_ref != graph.run_input.subject_ref
        or lineage.subject_content_hash != graph.run_input.subject_content_hash
        or lineage.prompt_bundle_version != work_item.prompt_version
        or lineage.model_bundle_version != work_item.model_snapshot
        or lineage.toolset_version != work_item.toolset_version
        or lineage.policy_bundle_version != LIVE_RESEARCH_AGENT_POLICY_VERSION_V2
    ):
        _fail("LIVE_RESEARCH_AGENT_LINEAGE_MISMATCH", "typed Agent lineage drifted")


def _deterministic_query_plan_gate(
    *,
    plan: AccountDiscoveryQueryPlanV2,
    mandate: GrowthMandate,
    run_input: LiveResearchTeamRunInputV1,
) -> _DeterministicQueryPlanGateV2:
    reason_codes: list[str] = []
    allowed_regions = set(mandate.allowed_regions)
    blocked_regions = set(mandate.blocked_regions)
    if not set(plan.allowed_regions).issubset(allowed_regions) or (
        set(plan.allowed_regions) & blocked_regions
    ):
        reason_codes.append("QUERY_PLAN_REGION_OUTSIDE_MANDATE")
    if not set(plan.allowed_account_types).issubset(set(mandate.allowed_account_types)):
        reason_codes.append("QUERY_PLAN_ACCOUNT_TYPE_OUTSIDE_MANDATE")
    if plan.total_max_calls > run_input.limits.max_research_provider_calls:
        reason_codes.append("QUERY_PLAN_PROVIDER_CALL_LIMIT_EXCEEDED")
    _, mandate_cycle = resolve_live_research_official_authorities_v1(mandate.portfolio_scope)
    mandate_cost_micros = (
        mandate_cycle.monetary_cost_limit_micros if mandate_cycle is not None else 0
    )
    if plan.total_max_cost_micros > mandate_cost_micros:
        reason_codes.append("QUERY_PLAN_RESEARCH_BUDGET_EXCEEDED")
    if mandate_cost_micros == 0 and any(
        variant.max_cost_micros != 0
        or variant.source_types != (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
        for variant in plan.variants
    ):
        reason_codes.append("ZERO_BUDGET_REQUIRES_ZERO_COST_OFFICIAL_SOURCE")
    if reason_codes:
        return _DeterministicQueryPlanGateV2(
            decision=QueryPlanRiskDecisionV2.BLOCK,
            blocked_variant_ids=tuple(variant.variant_id for variant in plan.variants),
            reason_codes=tuple(reason_codes),
        )
    return _DeterministicQueryPlanGateV2(
        decision=QueryPlanRiskDecisionV2.ALLOW,
        blocked_variant_ids=(),
        reason_codes=("QUERY_PLAN_WITHIN_DETERMINISTIC_GATE",),
    )


def _assert_risk_review_preserves_gate(
    *,
    review: QueryPlanRiskReviewV2,
    plan: AccountDiscoveryQueryPlanV2,
    gate: _DeterministicQueryPlanGateV2,
) -> None:
    variant_ids = tuple(variant.variant_id for variant in plan.variants)
    if (
        review.query_plan_ref != plan.plan_ref
        or review.query_plan_hash != canonical_live_research_agent_hash(plan)
        or review.reviewed_variant_ids != variant_ids
        or not set(gate.blocked_variant_ids).issubset(set(review.blocked_variant_ids))
        or (
            gate.decision is QueryPlanRiskDecisionV2.BLOCK
            and not set(gate.reason_codes).issubset(set(review.reason_codes))
        )
        or _RISK_DECISION_SEVERITY_V2[review.decision] < _RISK_DECISION_SEVERITY_V2[gate.decision]
    ):
        _fail(
            "LIVE_RESEARCH_RISK_GATE_WIDENED",
            "RiskReviewer proposal weakened or changed the deterministic query-plan gate",
        )


def _unprefixed_sha256(value: str, *, field: str) -> str:
    candidate = value.removeprefix("sha256:")
    if len(candidate) != 64 or any(char not in "0123456789abcdef" for char in candidate):
        _fail("LIVE_RESEARCH_EXACT_SEARCH_HASH_INVALID", f"{field} is not canonical sha256")
    return candidate


def _exact_search_application_document(application: ArtifactApplication) -> dict[str, JsonValue]:
    return {
        "application_ref": f"artifact-application:{application.id}",
        "artifact_ref": f"agent-artifact:{application.artifact_id}",
        "application_type": application.application_type,
        "target_entity_type": application.target_entity_type,
        "target_entity_id": str(application.target_entity_id),
        "target_version": application.target_version,
        "application_service_version": application.application_service_version,
        "policy_version": application.policy_version,
        "applied_at": application.applied_at.isoformat(),
    }


def _accepted_exact_search_stage(
    graph: _RuntimeGraph,
    *,
    artifact: AgentArtifact,
    role: LiveResearchTeamRoleV1,
    business_decision: str,
) -> LiveResearchAcceptedAgentStageV1:
    expected_application_type = f"APPLY_{role.value}_PROPOSAL_V2"
    applications = list(
        ArtifactApplication.objects.filter(
            organization=graph.organization,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
            artifact=artifact,
            application_type=expected_application_type,
        ).order_by("id")[:2]
    )
    if len(applications) != 1:
        _fail(
            "LIVE_RESEARCH_EXACT_SEARCH_APPLICATION_NOT_UNIQUE",
            f"{role.value} must have exactly one accepted application",
        )
    application = applications[0]
    work_item = artifact.work_item
    if (
        artifact.status != AgentArtifactStatus.ACCEPTED
        or work_item.team_run_id != graph.team_run.id
        or work_item.assigned_role != role.value
        or work_item.status != TeamWorkItemStatus.SUCCEEDED
        or work_item.output_artifact_ids != [str(artifact.id)]
        or application.target_entity_type != graph.subject.subject_type
        or application.target_entity_id != graph.subject.subject_id
        or application.target_version != graph.subject.subject_version
    ):
        _fail(
            "LIVE_RESEARCH_EXACT_SEARCH_APPLICATION_LINEAGE_MISMATCH",
            f"{role.value} accepted Artifact/Application lineage drifted",
        )
    application_document = _exact_search_application_document(application)
    return LiveResearchAcceptedAgentStageV1(
        organization_id=graph.run_input.organization_id,
        team_run_id=graph.run_input.team_run_id,
        work_item_ref=_work_item_ref(work_item.id),
        role=role,
        artifact_ref=f"agent-artifact:{artifact.id}",
        artifact_hash=artifact.content_hash,
        application_ref=f"artifact-application:{application.id}",
        application_hash=canonical_payload_hash(application_document),
        application_service_version=application.application_service_version,
        application_policy_version=application.policy_version,
        application_target_ref=graph.subject.subject_ref,
        application_target_content_hash=graph.subject.subject_content_hash,
        business_decision=business_decision,
    )


def _policy_string_tuple(
    policy: dict[str, object],
    field: str,
    *,
    allow_empty: bool = False,
) -> tuple[str, ...]:
    value = policy.get(field)
    if (
        not isinstance(value, list)
        or (not allow_empty and not value)
        or any(not isinstance(item, str) or not item for item in value)
        or len(value) != len(set(value))
    ):
        _fail(
            "LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_POLICY_INVALID",
            f"source policy {field} is not a frozen string set",
        )
    return tuple(value)


def _pending_source_summary_ref(search_stage_receipt_ref: str) -> str:
    digest = hashlib.sha256(search_stage_receipt_ref.encode()).hexdigest()[:32]
    return f"source-verification-summary:pending:{digest}"


def _assert_persisted_product_truth_receipt(
    *,
    run_input: LiveResearchTeamRunInputV1,
    organization: Organization,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
) -> None:
    receipt = run_input.product_truth_receipt
    if receipt is None:
        return
    source_run_id = _uuid_ref(
        receipt.materialization_team_run_ref,
        prefix="team-run",
        field="materialization_team_run_ref",
    )
    portfolio_id = _uuid_ref(
        receipt.portfolio_snapshot_ref,
        prefix="portfolio-snapshot",
        field="portfolio_snapshot_ref",
    )
    assessment_ids = tuple(
        _uuid_ref(
            value.assessment_ref,
            prefix="product-promotion-assessment",
            field="product_truth_assessment_ref",
        )
        for value in receipt.assessments
    )
    source_run = TeamRun.objects.filter(
        id=source_run_id,
        organization=organization,
        team_id=binding.team_id,
        runtime_binding=binding,
        mandate=mandate,
        mandate_version=mandate.version,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id__isnull=True,
        status=TeamRunStatus.COMPLETED,
        usage__schema=_LIVE_OPERATIONAL_MATERIALIZATION_SCHEMA,
    ).first()
    latest_source_run = (
        TeamRun.objects.filter(
            organization=organization,
            team_id=binding.team_id,
            runtime_binding=binding,
            mandate=mandate,
            mandate_version=mandate.version,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
            status=TeamRunStatus.COMPLETED,
            usage__schema=_LIVE_OPERATIONAL_MATERIALIZATION_SCHEMA,
        )
        .order_by("-completed_at", "-created_at", "-id")
        .first()
    )
    portfolio = (
        PortfolioSnapshot.objects.filter(
            id=portfolio_id,
            organization=organization,
            team_run=source_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
        ).first()
        if source_run is not None
        else None
    )
    assessments = list(
        ProductPromotionAssessment.objects.filter(
            id__in=assessment_ids,
            organization=organization,
            team_run=source_run,
            portfolio_snapshot=portfolio,
            mandate=mandate,
            mandate_version=mandate.version,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
        ).order_by("catalog_product_id", "id")
    )
    by_ref = {f"product-promotion-assessment:{value.id}": value for value in assessments}
    allowed_product_ids = {str(value) for value in mandate.allowed_product_ids}
    if (
        source_run is None
        or latest_source_run is None
        or latest_source_run.id != source_run.id
        or portfolio is None
        or source_run.portfolio_snapshot_id != portfolio.id
        or portfolio.content_hash != receipt.portfolio_snapshot_hash
        or receipt.catalog_product_count != len(allowed_product_ids)
        or len(assessments) != len(receipt.assessments)
        or {str(value.catalog_product_id) for value in assessments} != allowed_product_ids
        or any(
            (persisted := by_ref.get(frozen.assessment_ref)) is None
            or persisted.content_hash != frozen.content_hash
            or persisted.status != frozen.status
            for frozen in receipt.assessments
        )
        or (
            receipt.operator_authorization == "MANDATE_ACTIVATOR"
            and receipt.effective_operator_ref != f"user:{mandate.activated_by_id}"
        )
        or source_run.usage.get("provider_calls") != 0
        or source_run.usage.get("customer_side_effects") != 0
        or source_run.usage.get("source_fetches") != 0
        or source_run.usage.get("page_publishes") != 0
        or source_run.usage.get("deliveries") != 0
    ):
        _fail(
            "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_MISMATCH",
            "product-truth receipt is not the latest exact zero-side-effect DB lineage",
        )


def _matches_blocked_industry(
    *industry_texts: str,
    blocked_industries: tuple[str, ...],
) -> bool:
    """Match the frozen Mandate gate with normalized, case-insensitive text."""

    normalized_text = " ".join(
        normalized for value in industry_texts if (normalized := " ".join(value.casefold().split()))
    )
    return any(
        normalized_blocked in normalized_text or normalized_text in normalized_blocked
        for blocked_industry in blocked_industries
        if (normalized_blocked := " ".join(blocked_industry.casefold().split()))
    )


class DjangoPostgresLiveResearchTeamRuntimePortV1:
    """PostgreSQL-backed, fail-closed implementation of the TeamRun port."""

    def __init__(
        self,
        *,
        subject_resolver: LiveResearchSubjectResolverV1,
        admission_policy: LiveResearchAdmissionPolicyV1,
        agent_input_projection_service: LiveResearchAgentInputProjectionServiceV2 | None = None,
        official_search_executor: LiveResearchOfficialSearchExecutorV1 | None = None,
        official_batch_executor: LiveResearchOfficialBatchSearchExecutorV2 | None = None,
        doubao_search_executor: LiveResearchDoubaoSearchExecutorV1 | None = None,
    ) -> None:
        self._subject_resolver = subject_resolver
        self._admission_policy = admission_policy
        self._agent_input_projection_service = agent_input_projection_service
        self._official_search_executor = official_search_executor
        self._official_batch_executor = official_batch_executor
        self._doubao_search_executor = doubao_search_executor
        if official_batch_executor is not None and (
            official_search_executor is None
            or official_batch_executor.receipt_key_version
            != official_search_executor.receipt_key_version
            or official_batch_executor.receipt_key_sha256
            != official_search_executor.receipt_key_sha256
        ):
            raise ValueError(
                "official batch and legacy executors must share one frozen receipt key"
            )

    async def admit_run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunAdmissionV1:
        return await sync_to_async(self._admit_run, thread_sensitive=True)(run_input)

    async def resolve_execution_lane(
        self,
        request: LiveResearchExecutionLaneRequestV3,
    ) -> LiveResearchExecutionLaneReceiptV3:
        return await sync_to_async(self._resolve_execution_lane, thread_sensitive=True)(request)

    @transaction.atomic
    def _admit_run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunAdmissionV1:
        graph = self._load_or_create_graph(run_input)
        stored = graph.team_run.usage.get(LIVE_RESEARCH_ADMISSION_USAGE_KEY_V1)
        if stored is not None:
            return _admission_from_usage(graph.team_run)

        admission = self._admission_policy.admit(run_input, graph.subject)
        expected_items = tuple(
            (item.role, item.work_item_ref) for item in run_input.role_work_items
        )
        actual_items = tuple(
            (directive.role, directive.work_item_ref) for directive in admission.role_directives
        )
        if (
            admission.organization_id != run_input.organization_id
            or admission.team_run_id != run_input.team_run_id
            or actual_items != expected_items
            or admission.provider_send_count != 0
            or admission.customer_side_effect_count != 0
            or admission.external_side_effect_count != 0
        ):
            _fail(
                "LIVE_RESEARCH_ADMISSION_SCOPE_MISMATCH",
                "deterministic admission crossed the frozen TeamRun scope",
            )
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_ADMISSION_USAGE_KEY_V1] = admission.model_dump(mode="json")
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return admission

    @transaction.atomic
    def _resolve_execution_lane(
        self,
        request: LiveResearchExecutionLaneRequestV3,
    ) -> LiveResearchExecutionLaneReceiptV3:
        run_input = request.run_input
        graph = self._load_graph_for_request(run_input.organization_id, run_input.team_run_id)
        expected_key = _execution_lane_idempotency_key(run_input)
        if request.idempotency_key != expected_key:
            _fail(
                "LIVE_RESEARCH_EXECUTION_LANE_IDEMPOTENCY_INVALID",
                "execution-lane request key drifted",
            )
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_EXECUTION_LANE_USAGE_KEY_V3,
            idempotency_key=expected_key,
            request_hash=request_hash,
        )
        if existing is not None:
            receipt = LiveResearchExecutionLaneReceiptV3.model_validate(existing["receipt"])
            if (
                receipt.organization_id != run_input.organization_id
                or receipt.team_run_id != run_input.team_run_id
                or receipt.mandate_ref != run_input.mandate_ref
                or receipt.mandate_content_hash != run_input.mandate_content_hash
            ):
                _fail(
                    "LIVE_RESEARCH_EXECUTION_LANE_LEDGER_INVALID",
                    "execution-lane receipt crossed the immutable TeamRun",
                )
            return receipt

        try:
            private_page_authority = resolve_controlled_private_page_authority_v1(
                graph.mandate.portfolio_scope
            )
            _, cycle_authority = resolve_live_research_official_authorities_v1(
                graph.mandate.portfolio_scope
            )
        except ValueError as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_EXECUTION_LANE_AUTHORITY_INVALID",
                "execution lane requires a closed Mandate authority",
            ) from exc
        authority_ref = None
        authority_hash = None
        # A positive research-cycle budget means the AccountResearcher is allowed
        # to perform a real read-only search.  That must take the research lane
        # even when the same Mandate also carries a zero-send private-page grant;
        # the page materialization runs as a separate, later step.
        research_cycle_enabled = (
            cycle_authority is not None and cycle_authority.monetary_cost_limit_micros > 0
        )
        if research_cycle_enabled or private_page_authority is None:
            execution_lane = LiveResearchExecutionLaneV3.OFFICIAL_RESEARCH_EXECUTION
            reason_codes = ("OFFICIAL_RESEARCH_EXECUTION_LANE",)
        else:
            try:
                assert_controlled_private_page_mandate_limits_v1(
                    private_page_authority,
                    allowed_regions=graph.mandate.allowed_regions,
                    allowed_account_types=graph.mandate.allowed_account_types,
                    allowed_channels=graph.mandate.allowed_channels,
                    daily_delivery_limit=graph.mandate.daily_delivery_limit,
                    total_budget=graph.mandate.total_budget,
                    max_followups=graph.mandate.max_followups,
                    allowed_claim_policy=graph.mandate.allowed_claim_policy,
                    allow_auto_create_experiment=graph.mandate.allow_auto_create_experiment,
                    allow_auto_promote=graph.mandate.allow_auto_promote,
                    max_active_experiments=graph.mandate.max_active_experiments,
                    max_active_programs=graph.mandate.max_active_programs,
                    experiment_budget_cap=graph.mandate.experiment_budget_cap,
                    program_budget_cap=graph.mandate.program_budget_cap,
                )
            except ValueError as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_EXACT_PREPARATION_MANDATE_LIMITS_INVALID",
                    "controlled private-page Mandate has nonzero traditional authority",
                ) from exc
            if (
                graph.team_run.execution_mode != ExecutionMode.LIVE
                or graph.team_run.simulation
                or graph.team_run.scenario_id is not None
                or MarketExperiment.objects.filter(mandate=graph.mandate).exists()
                or GrowthProgram.objects.filter(mandate=graph.mandate).exists()
            ):
                _fail(
                    "LIVE_RESEARCH_EXACT_PREPARATION_BUSINESS_GRAPH_NOT_EMPTY",
                    "preparation-only lane requires LIVE/non-simulation and zero business graph",
                )
            execution_lane = LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY
            authority_ref = private_page_authority.authority_ref
            authority_hash = private_page_authority.content_hash
            reason_codes = ("CONTROLLED_PRIVATE_PAGE_EXACT_PREPARATION_ONLY",)

        receipt_base = {
            "schema_version": "showra.growth.live-research-execution-lane-receipt.v3",
            "organization_id": run_input.organization_id,
            "team_run_id": run_input.team_run_id,
            "mandate_ref": run_input.mandate_ref,
            "mandate_content_hash": run_input.mandate_content_hash,
            "execution_lane": execution_lane,
            "controlled_private_page_authority_ref": authority_ref,
            "controlled_private_page_authority_hash": authority_hash,
            "reason_codes": reason_codes,
            "research_provider_call_count": 0,
            "source_fetch_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
            "external_side_effect_count": 0,
        }
        receipt_hash = canonical_payload_hash(receipt_base)
        receipt = LiveResearchExecutionLaneReceiptV3(
            **receipt_base,
            lane_receipt_ref=f"live-research-execution-lane:{receipt_hash[:32]}",
            lane_receipt_hash=receipt_hash,
        )
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_EXECUTION_LANE_USAGE_KEY_V3,
            idempotency_key=expected_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            receipt=receipt.model_dump(mode="json"),
        )
        return receipt

    async def execute_role(
        self,
        request: LiveResearchRoleExecutionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        return await sync_to_async(self._reject_v1_run_without_artifact, thread_sensitive=True)(
            request
        )

    @transaction.atomic
    def _reject_v1_run_without_artifact(
        self,
        request: LiveResearchRoleExecutionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        _, directive = self._assert_role_request(graph, request)
        if directive.disposition != LiveResearchRoleDispositionV1.RUN:
            _fail("LIVE_RESEARCH_ROLE_NOT_ADMITTED", "role was not admitted to RUN")
        self._assert_role_prefix(graph, request.role_ordinal)
        self._assert_predecessor_lineage(graph, request)
        expected_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=request.role_ordinal,
            action="run",
        )
        if request.idempotency_key != expected_key:
            _fail("LIVE_RESEARCH_ROLE_IDEMPOTENCY_INVALID", "RUN key drifted")
        _fail(
            "LIVE_RESEARCH_AGENT_ARTIFACT_REQUIRED",
            "V1 execution request carries no PydanticAI Artifact write receipt; "
            "RUN must remain fail-closed until the V2 write contract is wired",
        )

    async def load_agent_input(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
    ) -> LiveResearchAgentExecutionInputV2:
        return await sync_to_async(self._load_agent_input, thread_sensitive=True)(request)

    @transaction.atomic
    def _load_agent_input(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
    ) -> LiveResearchAgentExecutionInputV2:
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        work_item, directive = self._assert_role_request(graph, request)
        self._assert_typed_run_scope(graph, request, directive)
        base_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=request.role_ordinal,
            action="run",
        )
        expected_key = (
            f"{base_key}:load-source-verifier-bridge"
            if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
            else f"{base_key}:load-input"
        )
        if request.idempotency_key != expected_key:
            _fail("LIVE_RESEARCH_ROLE_IDEMPOTENCY_INVALID", "Agent input key drifted")
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_INPUTS_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            return LiveResearchAgentExecutionInputV2.model_validate(existing["receipt"])

        self._assert_role_prefix(graph, request.role_ordinal)
        self._assert_predecessor_lineage(graph, request)
        predecessor_artifacts = self._load_predecessor_objects(graph, request)
        if self._agent_input_projection_service is None:
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_PROJECTION_UNAVAILABLE",
                "typed Agent input requires a deterministic production projection service",
            )
        execution_input = self._agent_input_projection_service.load(
            request,
            mandate=graph.mandate,
            subject=graph.subject,
            predecessor_artifacts=predecessor_artifacts,
        )
        self._assert_execution_input(
            graph=graph,
            work_item=work_item,
            request=request,
            execution_input=execution_input,
            predecessor_artifacts=predecessor_artifacts,
        )
        if work_item.status != TeamWorkItemStatus.QUEUED or work_item.attempt_count != 0:
            _fail(
                "LIVE_RESEARCH_WORK_ITEM_STATE_MISMATCH", "Agent input may start only a queued role"
            )
        bridge = execution_input.source_verifier_bridge
        if bridge is None or bridge.decision == "READY":
            work_item.status = TeamWorkItemStatus.RUNNING
            work_item.attempt_count = 1
            work_item.error_code = ""
            work_item.save(update_fields=["status", "attempt_count", "error_code", "updated_at"])
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_INPUTS_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            receipt=execution_input.model_dump(mode="json"),
        )
        return execution_input

    async def persist_agent_proposal(
        self,
        request: LiveResearchAgentProposalWriteV2,
    ) -> LiveResearchAgentArtifactRefV2:
        return await sync_to_async(self._persist_agent_proposal, thread_sensitive=True)(request)

    @transaction.atomic
    def _persist_agent_proposal(
        self,
        request: LiveResearchAgentProposalWriteV2,
    ) -> LiveResearchAgentArtifactRefV2:
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        work_item, directive = self._assert_role_request(graph, request)
        self._assert_typed_run_scope(graph, request, directive)
        expected_base_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=request.role_ordinal,
            action="run",
        )
        if request.idempotency_key != f"{expected_base_key}:persist-artifact":
            _fail("LIVE_RESEARCH_ROLE_IDEMPOTENCY_INVALID", "Artifact persistence key drifted")
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_ARTIFACTS_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            return LiveResearchAgentArtifactRefV2.model_validate(existing["receipt"])

        self._assert_role_prefix(graph, request.role_ordinal)
        self._assert_predecessor_lineage(graph, request)
        execution_input, load_request = self._persisted_execution_input(
            graph,
            role=request.role,
            role_ordinal=request.role_ordinal,
        )
        if (
            request.predecessor_artifact_refs != load_request.predecessor_artifact_refs
            or request.predecessor_application_refs != load_request.predecessor_application_refs
        ):
            _fail(
                "LIVE_RESEARCH_PREDECESSOR_LINEAGE_MISMATCH",
                "proposal predecessor refs changed after its frozen Agent input",
            )
        if canonical_live_research_agent_hash(request.proposal) != request.proposal_hash:
            _fail("LIVE_RESEARCH_AGENT_PROPOSAL_HASH_MISMATCH", "proposal hash was not canonical")
        role_input = _execution_role_input(execution_input)
        if request.proposal.lineage != role_input.lineage:
            _fail("LIVE_RESEARCH_AGENT_LINEAGE_MISMATCH", "proposal changed its input lineage")
        self._assert_proposal_inside_input(
            graph=graph,
            role_input=role_input,
            proposal=request.proposal,
        )
        predecessor_artifacts = self._load_predecessor_objects(graph, request)
        if work_item.status != TeamWorkItemStatus.RUNNING or work_item.attempt_count != 1:
            _fail(
                "LIVE_RESEARCH_WORK_ITEM_STATE_MISMATCH",
                "Artifact can be written only for its running one-attempt WorkItem",
            )
        if AgentArtifact.objects.filter(work_item=work_item).exists():
            _fail(
                "LIVE_RESEARCH_AGENT_ARTIFACT_CONFLICT",
                "WorkItem already owns a different typed Agent Artifact",
            )
        artifact = AgentArtifact(
            organization=graph.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=graph.team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=graph.team_run,
            work_item=work_item,
            producer_role=request.role.value,
            artifact_type=_TYPED_ARTIFACT_TYPES_V2[request.role],
            schema_version=request.proposal.schema_version,
            structured_payload=request.proposal.model_dump(mode="json"),
            source_refs=list(
                dict.fromkeys(
                    (
                        graph.run_input.runtime_binding_id,
                        graph.run_input.team_run_id,
                        request.work_item_ref,
                        graph.run_input.mandate_ref,
                        graph.run_input.subject_ref,
                        *(f"agent-artifact:{value.id}" for value in predecessor_artifacts),
                    )
                )
            ),
            evidence_refs=[],
            epistemic_classification=(
                EpistemicClassification.HYPOTHESIS
                if request.role
                in {
                    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                }
                else EpistemicClassification.SUPPORTED_INFERENCE
            ),
            model_snapshot=work_item.model_snapshot,
            prompt_version=work_item.prompt_version,
            toolset_version=work_item.toolset_version,
            policy_version=LIVE_RESEARCH_AGENT_POLICY_VERSION_V2,
            status=AgentArtifactStatus.ACCEPTED,
            reason_codes=list(self._proposal_reason_codes(request.proposal)),
            content_hash=request.proposal_hash,
        )
        artifact.full_clean()
        artifact.save()
        work_item.output_artifact_ids = [str(artifact.id)]
        work_item.save(update_fields=["output_artifact_ids", "updated_at"])
        receipt = LiveResearchAgentArtifactRefV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            role=request.role,
            work_item_ref=request.work_item_ref,
            artifact_ref=f"agent-artifact:{artifact.id}",
            proposal_hash=request.proposal_hash,
        )
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_ARTIFACTS_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            receipt=receipt.model_dump(mode="json"),
        )
        return receipt

    async def apply_agent_stage(
        self,
        request: LiveResearchAgentStageApplyRequestV2,
    ) -> LiveResearchAgentStageApplicationV2:
        return await sync_to_async(self._apply_agent_stage, thread_sensitive=True)(request)

    @transaction.atomic
    def _apply_agent_stage(
        self,
        request: LiveResearchAgentStageApplyRequestV2,
    ) -> LiveResearchAgentStageApplicationV2:
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        work_item, directive = self._assert_role_request(graph, request)
        self._assert_typed_run_scope(graph, request, directive)
        expected_base_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=request.role_ordinal,
            action="run",
        )
        if request.idempotency_key != f"{expected_base_key}:apply-stage":
            _fail("LIVE_RESEARCH_ROLE_IDEMPOTENCY_INVALID", "stage application key drifted")
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_APPLICATIONS_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            timeline_entry = _entry_for_idempotency_key(
                graph.team_run,
                idempotency_key=request.idempotency_key,
                request_hash=request_hash,
            )
            if timeline_entry is None:
                _fail(
                    "LIVE_RESEARCH_AGENT_APPLICATION_LEDGER_INVALID",
                    "application receipt has no matching role timeline entry",
                )
            return LiveResearchAgentStageApplicationV2.model_validate(existing["receipt"])

        self._assert_role_prefix(graph, request.role_ordinal)
        execution_input, _ = self._persisted_execution_input(
            graph,
            role=request.role,
            role_ordinal=request.role_ordinal,
        )
        role_input = _execution_role_input(execution_input)
        if canonical_live_research_agent_hash(request.proposal) != request.proposal_hash:
            _fail("LIVE_RESEARCH_AGENT_PROPOSAL_HASH_MISMATCH", "application proposal drifted")
        if request.proposal.lineage != role_input.lineage:
            _fail("LIVE_RESEARCH_AGENT_LINEAGE_MISMATCH", "application changed Agent lineage")
        self._assert_proposal_inside_input(
            graph=graph,
            role_input=role_input,
            proposal=request.proposal,
        )
        artifact_id = _uuid_ref(request.artifact_ref, prefix="agent-artifact", field="artifact_ref")
        try:
            artifact = AgentArtifact.objects.get(
                id=artifact_id,
                organization=graph.organization,
                team_run=graph.team_run,
                work_item=work_item,
                producer_role=request.role.value,
                status=AgentArtifactStatus.ACCEPTED,
            )
        except AgentArtifact.DoesNotExist as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_AGENT_ARTIFACT_NOT_FOUND",
                "accepted typed Agent Artifact was not found in this WorkItem",
            ) from exc
        if (
            artifact.artifact_type != _TYPED_ARTIFACT_TYPES_V2[request.role]
            or artifact.schema_version != request.proposal.schema_version
            or artifact.content_hash != request.proposal_hash
            or artifact.structured_payload != request.proposal.model_dump(mode="json")
            or work_item.output_artifact_ids != [str(artifact.id)]
        ):
            _fail("LIVE_RESEARCH_AGENT_ARTIFACT_MISMATCH", "Artifact payload or lineage drifted")
        persist_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_ARTIFACTS_USAGE_KEY_V2,
            idempotency_key=f"{expected_base_key}:persist-artifact",
        )
        if persist_record is None:
            _fail("LIVE_RESEARCH_AGENT_ARTIFACT_LEDGER_INVALID", "Artifact receipt is absent")
        persisted_receipt = LiveResearchAgentArtifactRefV2.model_validate(persist_record["receipt"])
        if (
            persisted_receipt.artifact_ref != request.artifact_ref
            or persisted_receipt.proposal_hash != request.proposal_hash
        ):
            _fail("LIVE_RESEARCH_AGENT_ARTIFACT_MISMATCH", "Artifact receipt drifted")
        if work_item.status != TeamWorkItemStatus.RUNNING or work_item.attempt_count != 1:
            _fail(
                "LIVE_RESEARCH_WORK_ITEM_STATE_MISMATCH",
                "proposal application requires its running one-attempt WorkItem",
            )
        application = ArtifactApplication(
            organization=graph.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=graph.team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            artifact=artifact,
            application_type=f"APPLY_{request.role.value}_PROPOSAL_V2",
            target_entity_type=graph.subject.subject_type,
            target_entity_id=graph.subject.subject_id,
            target_version=graph.subject.subject_version,
            application_service_version=LIVE_RESEARCH_AGENT_APPLICATION_SERVICE_VERSION_V2,
            policy_version=LIVE_RESEARCH_AGENT_POLICY_VERSION_V2,
        )
        application.full_clean()
        application.save()
        reason_codes = self._proposal_reason_codes(request.proposal)
        receipt = LiveResearchAgentStageApplicationV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            role=request.role,
            work_item_ref=request.work_item_ref,
            artifact_ref=request.artifact_ref,
            proposal_hash=request.proposal_hash,
            application_ref=f"artifact-application:{application.id}",
            business_decision=self._proposal_business_decision(request.proposal).value,
            reason_codes=reason_codes,
        )
        entry = LiveResearchRoleTimelineEntryV1(
            role=request.role,
            work_item_ref=request.work_item_ref,
            disposition=LiveResearchRoleDispositionV1.RUN,
            started_ordinal=(request.role_ordinal * 2) - 1,
            completed_ordinal=request.role_ordinal * 2,
            business_decision=self._proposal_business_decision(request.proposal),
            reason_codes=reason_codes,
            model_request_count=1,
            artifact_ref=request.artifact_ref,
            application_ref=receipt.application_ref,
        )
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_APPLICATIONS_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            receipt=receipt.model_dump(mode="json"),
        )
        self._append_timeline_entry(
            graph.team_run,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            entry=entry,
        )
        work_item.status = TeamWorkItemStatus.SUCCEEDED
        work_item.error_code = ""
        work_item.save(update_fields=["status", "error_code", "updated_at"])
        return receipt

    def _exact_search_predecessor_artifact(
        self,
        graph: _RuntimeGraph,
        *,
        role: LiveResearchTeamRoleV1,
    ) -> AgentArtifact:
        expected_type = _TYPED_ARTIFACT_TYPES_V2[role]
        artifacts = list(
            AgentArtifact.objects.select_related("work_item")
            .filter(
                organization=graph.organization,
                team_run=graph.team_run,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario_id__isnull=True,
                producer_role=role.value,
                artifact_type=expected_type,
                status=AgentArtifactStatus.ACCEPTED,
            )
            .order_by("id")[:2]
        )
        if len(artifacts) != 1:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_ARTIFACT_NOT_UNIQUE",
                f"{role.value} must have exactly one accepted typed Artifact",
            )
        return artifacts[0]

    @staticmethod
    def _exact_search_product_binding(
        graph: _RuntimeGraph,
        proposal: LiveHypothesisProposalV2,
    ) -> LiveResearchExactSearchProductBindingV1:
        product_truth = graph.run_input.product_truth_receipt
        if product_truth is None:
            _fail(
                "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_REQUIRED",
                "exact-search preparation requires the persisted ProductTruth receipt",
            )
        assessment_id = _uuid_ref(
            proposal.promotion_assessment_ref,
            prefix="product-promotion-assessment",
            field="promotion_assessment_ref",
        )
        assessment = (
            ProductPromotionAssessment.objects.select_related(
                "portfolio_snapshot", "product_snapshot", "team_run"
            )
            .filter(
                id=assessment_id,
                organization=graph.organization,
                team_run_id=_uuid_ref(
                    product_truth.materialization_team_run_ref,
                    prefix="team-run",
                    field="materialization_team_run_ref",
                ),
                mandate=graph.mandate,
                mandate_version=graph.mandate.version,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario_id__isnull=True,
                status=ProductPromotionStatus.READY,
                rule_bundle_version="STRICT_V2",
            )
            .first()
        )
        if assessment is None or assessment.product_snapshot is None:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_READY_PRODUCT_MISSING",
                "selected Agent product has no exact READY assessment lineage",
            )
        product = assessment.product_snapshot
        frozen = next(
            (
                value
                for value in product_truth.assessments
                if value.assessment_ref == proposal.promotion_assessment_ref
            ),
            None,
        )
        gate_ids = tuple(uuid.UUID(str(value)) for value in assessment.gate_result_ids)
        gates = list(
            ProductPromotionGateResult.objects.filter(
                id__in=gate_ids,
                assessment_version=assessment.assessment_version,
            ).order_by("ordinal")
        )
        expected_refs = {
            "catalog_product_ref": f"catalog-product:{assessment.catalog_product_id}",
            "product_snapshot_ref": f"growth-product-snapshot:{product.id}",
            "product_snapshot_hash": _unprefixed_sha256(
                product.content_hash,
                field="product_snapshot.content_hash",
            ),
            "promotion_assessment_hash": _unprefixed_sha256(
                assessment.content_hash,
                field="promotion_assessment.content_hash",
            ),
        }
        if (
            frozen is None
            or frozen.status != ProductPromotionStatus.READY
            or frozen.content_hash != assessment.content_hash
            or assessment.portfolio_snapshot_id
            != _uuid_ref(
                product_truth.portfolio_snapshot_ref,
                prefix="portfolio-snapshot",
                field="portfolio_snapshot_ref",
            )
            or assessment.portfolio_snapshot.content_hash != product_truth.portfolio_snapshot_hash
            or len(gates) != len(gate_ids)
            or tuple(gate.id for gate in gates) != gate_ids
            or any(gate.outcome != "PASS" or gate.reason_codes for gate in gates)
            or proposal.catalog_product_ref != expected_refs["catalog_product_ref"]
            or proposal.product_snapshot_ref != expected_refs["product_snapshot_ref"]
            or proposal.product_snapshot_hash != expected_refs["product_snapshot_hash"]
            or proposal.promotion_assessment_hash != expected_refs["promotion_assessment_hash"]
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PRODUCT_LINEAGE_MISMATCH",
                "selected proposal drifted from the exact ProductTruth READY graph",
            )
        return LiveResearchExactSearchProductBindingV1(
            organization_id=graph.run_input.organization_id,
            materialization_team_run_ref=product_truth.materialization_team_run_ref,
            portfolio_snapshot_ref=product_truth.portfolio_snapshot_ref,
            portfolio_snapshot_hash=product_truth.portfolio_snapshot_hash,
            catalog_product_ref=proposal.catalog_product_ref,
            product_snapshot_ref=proposal.product_snapshot_ref,
            product_snapshot_hash=proposal.product_snapshot_hash,
            promotion_assessment_ref=proposal.promotion_assessment_ref,
            promotion_assessment_hash=proposal.promotion_assessment_hash,
            assessment_gate_content_hashes=tuple(gate.content_hash for gate in gates),
        )

    @staticmethod
    def _exact_search_provider_snapshot(
        graph: _RuntimeGraph,
        *,
        checked_at,
    ) -> LiveResearchExactSearchProviderSnapshotV1:
        if connection.vendor != "postgresql":
            return DjangoPostgresLiveResearchTeamRuntimePortV1._exact_search_provider_snapshot_orm(
                graph, checked_at=checked_at
            )
        # Search provider admission/binding live in the append-only LIVE Shadow
        # ledger (LIVE_ONLY_TABLES) behind a capability-scoped RLS policy.  The
        # LIVE worker role has no direct table access, so read through a
        # SECURITY DEFINER helper (row_security=off, owned by the table owner)
        # instead of the ORM; SQLite (tests) has no RLS and reads via the ORM.
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.growth_live_active_search_provider_admission_v1(%s, %s)",
                [str(graph.organization.id), checked_at],
            )
            row = cursor.fetchone()
        raw_matches = row[0] if row and row[0] is not None else None
        if isinstance(raw_matches, str):
            matches = json.loads(raw_matches)
        elif raw_matches is None:
            matches = []
        else:
            matches = raw_matches
        if not matches:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_MISSING",
                "no active search-only Provider admission exists",
            )
        if len(matches) != 1:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_NOT_UNIQUE",
                "more than one active search-only Provider admission exists",
            )
        payload = matches[0]
        admission = payload["admission"]
        binding = payload["provider_binding"]
        binding_fingerprint = market_research_canonical_sha256(
            {
                "access_method": binding["access_method"],
                "authorization_basis": binding["authorization_basis"],
                "binding_id": binding["id"],
                "binding_version": binding["binding_version"],
                "capability_hash": binding["capability_hash"],
                "customer_side_effects": binding["customer_side_effects"],
                "customer_write_operations": binding["customer_write_operations"],
                "execution_mode": binding["execution_mode"],
                "network_policy_hash": binding["network_policy_hash"],
                "organization_id": binding["organization_id"],
                "persisted_personal_data": binding["persisted_personal_data"],
                "provider_contract_version": binding["provider_contract_version"],
                "provider_id": binding["provider_id"],
                "provider_version": binding["provider_version"],
                "redaction_policy_version": binding["redaction_policy_version"],
                "registry_snapshot_hash": binding["registry_snapshot_hash"],
                "response_receipt_key_id": binding["response_receipt_key_id"],
                "response_receipt_key_version": binding["response_receipt_key_version"],
                "simulation": binding["simulation"],
                "source_id": binding["source_id"],
                "source_policy_hash": binding["source_policy_hash"],
                "source_policy_id": binding["source_policy_id"],
                "source_policy_set_hash": binding["source_policy_set_hash"],
                "source_policy_version": binding["source_policy_version"],
                "supports_fetch": binding["supports_fetch"],
            }
        )
        if (
            admission["binding_fingerprint"] != binding_fingerprint
            or admission["admission_document"].get("provider_binding_id") != binding["id"]
            or admission["admission_hash"]
            != market_research_canonical_sha256(admission["admission_document"])
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_AUTHORITY_DRIFT",
                "Provider binding/admission immutable hashes no longer agree",
            )
        policy = binding["source_policy_document"]
        if not isinstance(policy, dict):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_POLICY_INVALID",
                "Provider source policy is not a JSON object",
            )
        allowed_purposes = _policy_string_tuple(policy, "allowed_purposes")
        prohibited_purposes = _policy_string_tuple(
            policy,
            "prohibited_purposes",
            allow_empty=True,
        )
        regions = _policy_string_tuple(policy, "regions")
        languages = _policy_string_tuple(policy, "languages")
        max_page_size = policy.get("max_page_size")
        if (
            not isinstance(max_page_size, int)
            or isinstance(max_page_size, bool)
            or not 1 <= max_page_size <= 100
            or admission["request_limit_per_minute"] < 1
            or admission["cost_limit_micros_per_minute"] < 1
            or admission["max_cost_micros_per_request"] < 1
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_LIMIT_INVALID",
                "Provider policy/admission limits are not positive and bounded",
            )
        binding_expires_at = (
            parse_datetime(binding["expires_at"]) if binding.get("expires_at") else None
        )
        admission_expires_at = (
            parse_datetime(admission["expires_at"]) if admission.get("expires_at") else None
        )
        source_policy_expires_at = (
            parse_datetime(binding["source_policy_expires_at"])
            if binding.get("source_policy_expires_at")
            else None
        )
        expires_at = min(
            value
            for value in (
                binding_expires_at,
                admission_expires_at,
                source_policy_expires_at,
            )
            if value is not None
        )
        return LiveResearchExactSearchProviderSnapshotV1(
            organization_id=graph.run_input.organization_id,
            provider_binding_ref=f"search-provider-binding:{binding['id']}",
            provider_binding_fingerprint=admission["binding_fingerprint"],
            provider_admission_ref=f"search-provider-admission:{admission['id']}",
            provider_admission_hash=admission["admission_hash"],
            provider_id=binding["provider_id"],
            provider_version=binding["provider_version"],
            binding_version=binding["binding_version"],
            provider_registry_hash=binding["registry_snapshot_hash"],
            provider_capabilities_hash=binding["capability_hash"],
            source_id=binding["source_id"],
            source_policy_set_hash=binding["source_policy_set_hash"],
            source_policy_hash=binding["source_policy_hash"],
            network_policy_hash=binding["network_policy_hash"],
            authorization_basis=binding["authorization_basis"],
            access_method=binding["access_method"],
            allowed_purposes=allowed_purposes,
            prohibited_purposes=prohibited_purposes,
            regions=regions,
            languages=languages,
            source_types=(),
            max_page_size=max_page_size,
            request_page_size=min(20, max_page_size),
            stage_call_limit=min(
                admission["request_limit_per_minute"],
                graph.run_input.limits.max_research_provider_calls,
            ),
            stage_cost_limit_micros=admission["cost_limit_micros_per_minute"],
            max_cost_micros_per_request=admission["max_cost_micros_per_request"],
            admitted_at=max(
                parse_datetime(binding["admitted_at"]),
                parse_datetime(admission["issued_at"]),
            ),
            expires_at=expires_at,
            source_policy_expires_at=source_policy_expires_at,
            response_receipt_key_id=binding["response_receipt_key_id"],
            response_receipt_key_version=binding["response_receipt_key_version"],
            response_receipt_key_sha256=None,
        )

    @staticmethod
    def _exact_search_provider_snapshot_orm(
        graph: _RuntimeGraph,
        *,
        checked_at,
    ) -> LiveResearchExactSearchProviderSnapshotV1:
        # SQLite (tests) has no RLS on the LIVE Shadow ledger tables, so read the
        # same admission/binding rows through the ORM and run the identical
        # deterministic validation as the PostgreSQL SECURITY DEFINER path.
        admissions = list(
            SearchProviderAdmission.objects.select_related("provider_binding")
            .filter(
                organization=graph.organization,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                operation_scope="SEARCH_ONLY",
                max_source_fetches=0,
                issued_at__lte=checked_at,
                expires_at__gt=checked_at,
                customer_side_effects=False,
                customer_write_operations=False,
                provider_binding__execution_mode=ExecutionMode.LIVE,
                provider_binding__simulation=False,
                provider_binding__admitted_at__lte=checked_at,
                provider_binding__customer_side_effects=False,
                provider_binding__customer_write_operations=False,
                provider_binding__persisted_personal_data=False,
            )
            .filter(
                Q(provider_binding__expires_at__isnull=True)
                | Q(provider_binding__expires_at__gt=checked_at)
            )
            .filter(
                Q(provider_binding__source_policy_expires_at__isnull=True)
                | Q(provider_binding__source_policy_expires_at__gt=checked_at)
            )
            .order_by("id")[:2]
        )
        if not admissions:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_MISSING",
                "no active search-only Provider admission exists",
            )
        if len(admissions) != 1:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_NOT_UNIQUE",
                "more than one active search-only Provider admission exists",
            )
        admission = admissions[0]
        binding = admission.provider_binding
        if (
            admission.binding_fingerprint != search_provider_binding_fingerprint(binding)
            or admission.admission_document.get("provider_binding_id") != str(binding.id)
            or admission.admission_hash
            != market_research_canonical_sha256(admission.admission_document)
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_AUTHORITY_DRIFT",
                "Provider binding/admission immutable hashes no longer agree",
            )
        policy = binding.source_policy_document
        if not isinstance(policy, dict):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_POLICY_INVALID",
                "Provider source policy is not a JSON object",
            )
        allowed_purposes = _policy_string_tuple(policy, "allowed_purposes")
        prohibited_purposes = _policy_string_tuple(
            policy,
            "prohibited_purposes",
            allow_empty=True,
        )
        regions = _policy_string_tuple(policy, "regions")
        languages = _policy_string_tuple(policy, "languages")
        max_page_size = policy.get("max_page_size")
        if (
            not isinstance(max_page_size, int)
            or isinstance(max_page_size, bool)
            or not 1 <= max_page_size <= 100
            or admission.request_limit_per_minute < 1
            or admission.cost_limit_micros_per_minute < 1
            or admission.max_cost_micros_per_request < 1
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PROVIDER_LIMIT_INVALID",
                "Provider policy/admission limits are not positive and bounded",
            )
        expires_at = min(
            value
            for value in (
                binding.expires_at,
                admission.expires_at,
                binding.source_policy_expires_at,
            )
            if value is not None
        )
        return LiveResearchExactSearchProviderSnapshotV1(
            organization_id=graph.run_input.organization_id,
            provider_binding_ref=f"search-provider-binding:{binding.id}",
            provider_binding_fingerprint=admission.binding_fingerprint,
            provider_admission_ref=f"search-provider-admission:{admission.id}",
            provider_admission_hash=admission.admission_hash,
            provider_id=binding.provider_id,
            provider_version=binding.provider_version,
            binding_version=binding.binding_version,
            provider_registry_hash=binding.registry_snapshot_hash,
            provider_capabilities_hash=binding.capability_hash,
            source_id=binding.source_id,
            source_policy_set_hash=binding.source_policy_set_hash,
            source_policy_hash=binding.source_policy_hash,
            network_policy_hash=binding.network_policy_hash,
            authorization_basis=binding.authorization_basis,
            access_method=binding.access_method,
            allowed_purposes=allowed_purposes,
            prohibited_purposes=prohibited_purposes,
            regions=regions,
            languages=languages,
            source_types=(),
            max_page_size=max_page_size,
            request_page_size=min(20, max_page_size),
            stage_call_limit=min(
                admission.request_limit_per_minute,
                graph.run_input.limits.max_research_provider_calls,
            ),
            stage_cost_limit_micros=admission.cost_limit_micros_per_minute,
            max_cost_micros_per_request=admission.max_cost_micros_per_request,
            admitted_at=max(binding.admitted_at, admission.issued_at),
            expires_at=expires_at,
            source_policy_expires_at=binding.source_policy_expires_at,
            response_receipt_key_id=binding.response_receipt_key_id,
            response_receipt_key_version=binding.response_receipt_key_version,
            response_receipt_key_sha256=None,
        )

    def _build_exact_search_preparation_request(
        self,
        graph: _RuntimeGraph,
        *,
        request: LiveResearchSearchStageRequestV2,
        query_artifact: AgentArtifact,
        risk_artifact: AgentArtifact,
        query_plan: AccountDiscoveryQueryPlanV2,
        risk_review: QueryPlanRiskReviewV2,
    ) -> LiveResearchExactSearchPreparationRequestV1:
        product_truth = graph.run_input.product_truth_receipt
        if product_truth is None:
            _fail(
                "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_REQUIRED",
                "exact-search preparation requires ProductTruth",
            )
        portfolio_artifact = self._exact_search_predecessor_artifact(
            graph,
            role=LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        )
        growth_artifact = self._exact_search_predecessor_artifact(
            graph,
            role=LiveResearchTeamRoleV1.GROWTH_LEAD,
        )
        proposal = LiveHypothesisProposalV2.model_validate(portfolio_artifact.structured_payload)
        growth = GrowthLeadSelectionV2.model_validate(growth_artifact.structured_payload)
        hypothesis_stage = _accepted_exact_search_stage(
            graph,
            artifact=portfolio_artifact,
            role=LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
            business_decision="PROCEED",
        )
        growth_stage = _accepted_exact_search_stage(
            graph,
            artifact=growth_artifact,
            role=LiveResearchTeamRoleV1.GROWTH_LEAD,
            business_decision="PROCEED",
        )
        query_stage = _accepted_exact_search_stage(
            graph,
            artifact=query_artifact,
            role=LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
            business_decision="PROCEED",
        )
        risk_stage = _accepted_exact_search_stage(
            graph,
            artifact=risk_artifact,
            role=LiveResearchTeamRoleV1.RISK_REVIEWER,
            business_decision="ALLOW",
        )
        product_binding = self._exact_search_product_binding(graph, proposal)
        # Provider admissions are issued against the monotonic database clock.
        # Reuse that same authority for the active-at boundary so a freshly
        # issued admission cannot be rejected by application/DB clock skew.
        checked_at = _database_now()
        if (
            graph.mandate.status != MandateStatus.ACTIVE
            or graph.mandate.effective_from > checked_at
            or (graph.mandate.expires_at is not None and graph.mandate.expires_at <= checked_at)
            or mandate_content_hash(graph.mandate) != graph.run_input.mandate_content_hash
            or graph.binding.desired_state != RuntimeDesiredState.RUNNING
            # Dispatch linearizes STARTING before Temporal acknowledges the
            # root Workflow.  This already-admitted TeamRun is fenced by the
            # exact binding/epoch/generation below and may therefore progress
            # during that narrow acknowledgement window.  Any desired-state
            # change still fails closed.
            or graph.binding.observed_state
            not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
            or graph.team.active_runtime_binding_id != graph.binding.id
            or graph.binding.activation_epoch != graph.run_input.activation_epoch
            or graph.binding.generation != graph.run_input.binding_generation
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_RUNTIME_FENCE_DRIFT",
                "Mandate or runtime binding is not currently authorized for preparation",
            )
        official_only = bool(self._official_search_executor) and all(
            variant.source_types == (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
            and variant.max_cost_micros == 0
            and variant.max_pages == 1
            and variant.max_calls == 1
            and variant.cursor_strategy == "FIRST_PAGE_ONLY"
            for variant in query_plan.variants
        )
        if official_only:
            assert self._official_search_executor is not None
            provider_expires_at = checked_at + LIVE_RESEARCH_OFFICIAL_PROVIDER_AUTHORITY_WINDOW_V2
            if graph.mandate.expires_at is not None:
                provider_expires_at = min(
                    provider_expires_at,
                    graph.mandate.expires_at,
                )
            provider_snapshot = build_live_research_official_provider_snapshot_v1(
                organization_id=graph.run_input.organization_id,
                regions=tuple(graph.mandate.allowed_regions),
                admitted_at=checked_at,
                expires_at=provider_expires_at,
                stage_call_limit=query_plan.total_max_calls,
                receipt_key_version=self._official_search_executor.receipt_key_version,
                receipt_key_sha256=self._official_search_executor.receipt_key_sha256,
            )
        else:
            # Paid adapters remain on the existing positive-cost, persisted
            # SearchProviderAdmission path.  A zero Mandate never widens it.
            provider_snapshot = self._exact_search_provider_snapshot(
                graph,
                checked_at=checked_at,
            )
        _, mandate_cycle = resolve_live_research_official_authorities_v1(
            graph.mandate.portfolio_scope
        )
        total_budget_micros = (
            mandate_cycle.monetary_cost_limit_micros if mandate_cycle is not None else 0
        )
        authority = LiveResearchExactSearchAuthorityV1(
            organization_id=graph.run_input.organization_id,
            team_id=graph.run_input.team_id,
            runtime_binding_id=graph.run_input.runtime_binding_id,
            team_run_id=graph.run_input.team_run_id,
            activation_epoch=graph.run_input.activation_epoch,
            binding_generation=graph.run_input.binding_generation,
            mandate_ref=graph.run_input.mandate_ref,
            mandate_version=graph.run_input.mandate_version,
            mandate_content_hash=graph.run_input.mandate_content_hash,
            subject_ref=graph.run_input.subject_ref,
            subject_content_hash=graph.run_input.subject_content_hash,
            allowed_catalog_product_refs=tuple(
                f"catalog-product:{value}" for value in graph.mandate.allowed_product_ids
            ),
            allowed_regions=tuple(graph.mandate.allowed_regions),
            allowed_account_types=tuple(graph.mandate.allowed_account_types),
            blocked_regions=tuple(graph.mandate.blocked_regions),
            blocked_industries=tuple(graph.mandate.blocked_industries),
            total_research_budget_micros=total_budget_micros,
            scheduled_for=checked_at,
            # CNInfo accepts a bounded three-year disclosure window.  The
            # exact timestamps are frozen in the preparation ledger before I/O.
            query_published_after=checked_at - timedelta(days=1096),
            query_published_before=checked_at,
            mandate_expires_at=graph.mandate.expires_at,
        )
        exact_key = f"{request.idempotency_key}:exact-preparation"
        return LiveResearchExactSearchPreparationRequestV1(
            idempotency_key=exact_key,
            authority=authority,
            authority_hash=canonical_payload_hash(authority),
            product_truth_receipt=product_truth,
            product_truth_receipt_hash=canonical_payload_hash(product_truth),
            product_binding=product_binding,
            product_binding_hash=canonical_payload_hash(product_binding),
            hypothesis_proposal=proposal,
            hypothesis_stage=hypothesis_stage,
            growth_lead_selection=growth,
            growth_lead_stage=growth_stage,
            query_plan=query_plan,
            query_plan_stage=query_stage,
            risk_review=risk_review,
            risk_review_stage=risk_stage,
            provider_snapshot=provider_snapshot,
            provider_snapshot_hash=canonical_payload_hash(provider_snapshot),
        )

    @staticmethod
    def _official_authorities(
        graph: _RuntimeGraph,
    ) -> tuple[
        OfficialPublicDocumentFetchAuthorityV1,
        ContentHash,
        LiveOfficialResearchCycleAuthorityV1 | None,
        ContentHash | None,
    ]:
        """Rebuild the per-round and aggregate authorities from the Mandate."""

        try:
            current, current_cycle = resolve_live_research_official_authorities_v1(
                graph.mandate.portfolio_scope
            )
        except ValueError as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_OFFICIAL_DOCUMENT_MANDATE_AUTHORITY_INVALID",
                "current Mandate does not authorize bounded official PDF reads",
            ) from exc
        frozen = graph.run_input.official_public_document_fetch_authority
        frozen_hash = graph.run_input.official_public_document_fetch_authority_hash
        frozen_cycle = graph.run_input.official_research_cycle_authority
        frozen_cycle_hash = graph.run_input.official_research_cycle_authority_hash
        product_truth = graph.run_input.product_truth_receipt
        if (
            frozen is None
            or frozen_hash is None
            or frozen != current
            or frozen_hash != current.content_hash
            or product_truth is None
            or product_truth.official_public_document_fetch_authority != current
            or product_truth.official_public_document_fetch_authority_hash != frozen_hash
            or frozen_cycle != current_cycle
            or (current_cycle.content_hash if current_cycle is not None else None)
            != frozen_cycle_hash
            or product_truth.official_research_cycle_authority != current_cycle
            or product_truth.official_research_cycle_authority_hash != frozen_cycle_hash
        ):
            _fail(
                "LIVE_RESEARCH_OFFICIAL_DOCUMENT_AUTHORITY_FENCE_MISMATCH",
                "Mandate, TeamRun, and ProductTruth official PDF authorities differ",
            )
        try:
            assert_official_public_document_fetch_request_v1(
                current,
                authority_hash=frozen_hash,
                host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
                purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
                fetch_count=current.max_fetches_per_search,
            )
        except ValueError as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_OFFICIAL_DOCUMENT_AUTHORITY_FENCE_MISMATCH",
                "official PDF request exceeds the Mandate-rooted authority",
            ) from exc
        if current_cycle is not None:
            try:
                assert_live_official_research_cycle_consumption_v1(
                    current_cycle,
                    authority_hash=frozen_cycle_hash,
                    round_count=1,
                    search_call_count=1,
                    document_count=10,
                    official_pdf_fetch_count=current.max_fetches_per_search,
                    issuer_verification_count=current.max_fetches_per_search,
                    source_verifier_model_request_count=0,
                )
            except ValueError as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_OFFICIAL_CYCLE_AUTHORITY_FENCE_MISMATCH",
                    "official round request exceeds the Mandate-rooted cycle authority",
                ) from exc
        return current, frozen_hash, current_cycle, frozen_cycle_hash

    @staticmethod
    def _claim_official_execution_attempt(
        team_run: TeamRun,
        *,
        request: LiveResearchSearchStageRequestV2,
        execution_request: LiveResearchOfficialSearchExecutionRequestV1,
        execution_admission: LiveResearchOfficialExecutionAdmissionV1,
        source_fetch_attempt_limit: int | None = None,
    ) -> _LiveResearchOfficialExecutionAttemptV1:
        """Persist exactly one irreversible claim before any network I/O."""

        execution_request_hash = canonical_payload_hash(execution_request)
        claimed_source_fetch_limit = (
            execution_admission.source_fetch_attempt_limit
            if source_fetch_attempt_limit is None
            else source_fetch_attempt_limit
        )
        if not 1 <= claimed_source_fetch_limit <= execution_admission.source_fetch_attempt_limit:
            _fail(
                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_LIMIT_INVALID",
                "official network claim exceeds or empties its admitted SourceFetch scope",
            )
        body = {
            "schema_version": ("showra.growth.live-research-official-execution-attempt.v1"),
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "search_stage_idempotency_key": request.idempotency_key,
            "execution_admission_ref": execution_admission.admission_ref,
            "execution_admission_hash": execution_admission.admission_hash,
            "execution_request_hash": execution_request_hash,
            "search_provider_call_limit": execution_admission.search_provider_call_limit,
            "source_fetch_attempt_limit": claimed_source_fetch_limit,
            "network_operation_limit": (
                execution_admission.search_provider_call_limit + claimed_source_fetch_limit
            ),
            "state": "BEGUN",
            "customer_side_effect_count": 0,
        }
        attempt_hash = canonical_payload_hash(body)
        attempt = _LiveResearchOfficialExecutionAttemptV1(
            **body,
            attempt_ref=f"official-execution-attempt:{attempt_hash[:32]}",
            attempt_hash=attempt_hash,
        )
        attempt_key = f"{request.idempotency_key}:official-execution-attempt"
        claim_request = {
            "schema_version": ("showra.growth.live-research-official-execution-attempt-request.v1"),
            "execution_admission_ref": execution_admission.admission_ref,
            "execution_admission_hash": execution_admission.admission_hash,
            "execution_request_hash": execution_request_hash,
        }
        claim_request_hash = canonical_payload_hash(claim_request)
        existing = _v2_ledger_record(
            team_run,
            usage_key=LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            idempotency_key=attempt_key,
            request_hash=claim_request_hash,
        )
        if existing is not None:
            persisted = _LiveResearchOfficialExecutionAttemptV1.model_validate(existing["receipt"])
            if persisted != attempt:
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_DRIFTED",
                    "official network attempt claim changed after it began",
                )
            _fail(
                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_ALREADY_BEGUN",
                "official network attempt already began without a committed result",
            )
        _append_v2_ledger_record(
            team_run,
            usage_key=LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            idempotency_key=attempt_key,
            request_hash=claim_request_hash,
            request=claim_request,
            receipt=attempt.model_dump(mode="json"),
        )
        return attempt

    @staticmethod
    def _claim_doubao_execution_attempt(
        team_run: TeamRun,
        *,
        request: LiveResearchSearchStageRequestV2,
        execution_request: LiveResearchDoubaoSearchExecutionRequestV1,
        execution_admission: LiveResearchDoubaoExecutionAdmissionV1,
    ) -> _LiveResearchDoubaoExecutionAttemptV1:
        """在任何网络 I/O 前持久化恰好一次不可逆的 whole-web 检索 claim。"""

        execution_request_hash = canonical_payload_hash(execution_request)
        body = {
            "schema_version": "showra.growth.live-research-doubao-execution-attempt.v1",
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "search_stage_idempotency_key": request.idempotency_key,
            "execution_admission_ref": execution_admission.admission_ref,
            "execution_admission_hash": execution_admission.admission_hash,
            "execution_request_hash": execution_request_hash,
            "search_provider_call_limit": execution_admission.search_provider_call_limit,
            "source_fetch_attempt_limit": 0,
            "network_operation_limit": execution_admission.search_provider_call_limit,
            "state": "BEGUN",
            "customer_side_effect_count": 0,
        }
        attempt_hash = canonical_payload_hash(body)
        attempt = _LiveResearchDoubaoExecutionAttemptV1(
            **body,
            attempt_ref=f"doubao-execution-attempt:{attempt_hash[:32]}",
            attempt_hash=attempt_hash,
        )
        attempt_key = f"{request.idempotency_key}:doubao-execution-attempt"
        claim_request = {
            "schema_version": "showra.growth.live-research-doubao-execution-attempt-request.v1",
            "execution_admission_ref": execution_admission.admission_ref,
            "execution_admission_hash": execution_admission.admission_hash,
            "execution_request_hash": execution_request_hash,
        }
        claim_request_hash = canonical_payload_hash(claim_request)
        existing = _v2_ledger_record(
            team_run,
            usage_key=LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            idempotency_key=attempt_key,
            request_hash=claim_request_hash,
        )
        if existing is not None:
            persisted = _LiveResearchDoubaoExecutionAttemptV1.model_validate(existing["receipt"])
            if persisted != attempt:
                _fail(
                    "LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPT_DRIFTED",
                    "whole-web network attempt claim changed after it began",
                )
            _fail(
                "LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPT_ALREADY_BEGUN",
                "whole-web network attempt already began without a committed result",
            )
        _append_v2_ledger_record(
            team_run,
            usage_key=LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            idempotency_key=attempt_key,
            request_hash=claim_request_hash,
            request=claim_request,
            receipt=attempt.model_dump(mode="json"),
        )
        return attempt

    async def _refetch_doubao_cninfo_evidence(
        self,
        prepared: _PreparedDoubaoSearchV1,
        execution_result: LiveResearchDoubaoSearchExecutionResultV1,
    ) -> list[PilotOfficialEvidenceBundleV1]:
        official_executor = self._official_search_executor
        if official_executor is None:
            # CNInfo refetch is a best-effort filter step; without the official
            # Search receipt key the candidates simply stay UNVERIFIED.
            return []
        try:
            run_id = _uuid_ref(
                prepared.request.team_run_id,
                prefix="team-run",
                field="team_run_id",
            )
            run_input = await sync_to_async(_read_team_run_input_read_only, thread_sensitive=True)(
                run_id
            )
            document_authority = run_input.official_public_document_fetch_authority
            document_hash = run_input.official_public_document_fetch_authority_hash
            if document_authority is None or document_hash is None:
                return []
            variant = _selected_whole_web_variant(prepared.execution_request.query_plan)
            assert variant is not None
            # Pure network I/O: run outside the Django ORM thread and transaction.
            return await sync_to_async(
                _refetch_doubao_cninfo_evidence_best_effort,
                thread_sensitive=False,
            )(
                batch=execution_result.discovery,
                product_terms=variant.product_terms,
                application_terms=variant.application_terms,
                document_authority=document_authority,
                document_hash=document_hash,
                receipt_key_version=official_executor.receipt_key_version,
                receipt_key_sha256=official_executor.receipt_key_sha256,
                organization_id=prepared.request.organization_id,
            )
        except LiveResearchDoubaoSourceVerifierConfigurationError:
            # Missing CNInfo receipt credentials is a non-fatal refetch skip.
            return []

    async def execute_search_stage(
        self,
        request: LiveResearchSearchStageRequestV2,
    ) -> LiveResearchSearchStageReceiptV2:
        prepared_or_receipt = await sync_to_async(
            self._prepare_search_stage,
            thread_sensitive=True,
        )(request)
        if isinstance(prepared_or_receipt, LiveResearchSearchStageReceiptV2):
            return prepared_or_receipt
        if isinstance(prepared_or_receipt, _PreparedDoubaoSearchV1):
            executor = self._doubao_search_executor
            if executor is None:  # Defensive: preparation never returns work without it.
                _fail(
                    "LIVE_RESEARCH_DOUBAO_SEARCH_EXECUTOR_MISSING",
                    "whole-web Search execution was prepared without its registered executor",
                )
            # Public network I/O must not hold a PostgreSQL transaction or row lock.
            execution_result = await sync_to_async(
                executor.execute,
                thread_sensitive=False,
            )(prepared_or_receipt.execution_request)
            # 筛选(CNInfo 复取): refetch each candidate (best effort) before the
            # durable CAS, so the evidence index is committed alongside the
            # UNVERIFIED candidates.
            evidence_bundles = await self._refetch_doubao_cninfo_evidence(
                prepared_or_receipt, execution_result
            )
            return await sync_to_async(
                self._commit_doubao_search_stage,
                thread_sensitive=True,
            )(prepared_or_receipt, execution_result, evidence_bundles)
        executor = self._official_search_executor
        if executor is None:  # Defensive: preparation never returns work without it.
            _fail(
                "LIVE_RESEARCH_OFFICIAL_SEARCH_EXECUTOR_MISSING",
                "official Search execution was prepared without its registered executor",
            )
        # Public network I/O must not hold a PostgreSQL transaction or row lock.
        batch_executor = self._official_batch_executor
        if batch_executor is None:
            execution_result = await sync_to_async(
                executor.execute,
                thread_sensitive=False,
            )(prepared_or_receipt.execution_request)
            batch_result = None
        else:
            adapter_result = await sync_to_async(
                batch_executor.execute,
                thread_sensitive=False,
            )(prepared_or_receipt.execution_request)
            execution_result = adapter_result.legacy_result
            batch_result = adapter_result.batch_result
        return await sync_to_async(
            self._commit_official_search_stage,
            thread_sensitive=True,
        )(prepared_or_receipt, execution_result, batch_result)

    async def load_initial_round_batch(
        self,
        request: LiveResearchInitialRoundBatchLoadRequestV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        return await sync_to_async(
            self._load_initial_round_batch,
            thread_sensitive=True,
        )(request)

    async def claim_initial_round_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2:
        return await sync_to_async(
            self._claim_initial_round_source_verifier,
            thread_sensitive=True,
        )(plan)

    async def record_initial_round_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2:
        return await sync_to_async(
            self._record_initial_round_source_verifier_terminal,
            thread_sensitive=True,
        )(request)

    async def record_initial_round_source_verifier_summary(
        self,
        request: LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
    ) -> LiveResearchRoleTimelineEntryV1:
        return await sync_to_async(
            self._record_initial_round_source_verifier_summary,
            thread_sensitive=True,
        )(request)

    @staticmethod
    def _freeze_initial_cycle_plan(
        graph: _RuntimeGraph,
        *,
        preparation_request: LiveResearchExactSearchPreparationRequestV1,
        selected_variant: AccountDiscoveryQueryVariantV2,
        execution_request: LiveResearchOfficialSearchExecutionRequestV1,
    ) -> LiveResearchCyclePlanV2:
        cycle = execution_request.official_research_cycle_authority
        cycle_hash = execution_request.official_research_cycle_authority_hash
        document = execution_request.official_public_document_fetch_authority
        document_hash = execution_request.official_public_document_fetch_authority_hash
        assert cycle is not None
        assert cycle_hash is not None
        variant = selected_variant
        planning = LiveResearchCyclePlanningRequestV2(
            organization_id=graph.run_input.organization_id,
            lineage=LiveResearchCycleLineageV2(
                source_team_run_ref=graph.run_input.team_run_id,
                query_plan_ref=execution_request.query_plan.plan_ref,
                query_plan_hash=canonical_live_research_agent_hash(execution_request.query_plan),
                query_plan_artifact_ref=preparation_request.query_plan_stage.artifact_ref,
                query_plan_artifact_hash=preparation_request.query_plan_stage.artifact_hash,
                query_plan_application_ref=(preparation_request.query_plan_stage.application_ref),
                query_plan_application_hash=(preparation_request.query_plan_stage.application_hash),
                risk_review_artifact_ref=preparation_request.risk_review_stage.artifact_ref,
                risk_review_artifact_hash=preparation_request.risk_review_stage.artifact_hash,
                risk_review_application_ref=(preparation_request.risk_review_stage.application_ref),
                risk_review_application_hash=(
                    preparation_request.risk_review_stage.application_hash
                ),
            ),
            authority=LiveResearchCycleAuthorityFenceV2(
                official_document_fetch_authority=document,
                official_document_fetch_authority_ref=(
                    f"official-document-fetch-authority:{document_hash[:32]}"
                ),
                official_document_fetch_authority_hash=document_hash,
                source_fetch_authority_ref=execution_request.source_fetch_authority.authority_ref,
                source_fetch_authority_hash=execution_request.source_fetch_authority.authority_hash,
                official_research_cycle_authority=cycle,
                official_research_cycle_authority_ref=cycle.authority_ref,
                official_research_cycle_authority_hash=cycle_hash,
                max_rounds_total=cycle.max_rounds,
                max_search_calls_total=cycle.max_search_calls_total,
                max_documents_total=cycle.max_documents_total,
                max_issuer_verifications_total=cycle.max_issuer_verifications_total,
                max_official_pdf_fetches_total=cycle.max_official_pdf_fetches_total,
                max_source_verifier_model_requests_total=(
                    cycle.max_source_verifier_model_requests_total
                ),
            ),
            provider_binding_ref=preparation_request.provider_snapshot.provider_binding_ref,
            provider_binding_hash=(
                preparation_request.provider_snapshot.provider_binding_fingerprint
            ),
            variant_id=variant.variant_id,
            allowed_regions=tuple(sorted(variant.regions)),
            original_discovery_request=OfficialDisclosureDiscoveryRequestV1(
                query_terms=pilot_disclosure_query_terms_for_variant(variant),
                date_from=preparation_request.authority.query_published_after.date(),
                date_to=preparation_request.authority.query_published_before.date(),
                max_results=10,
            ),
            max_rounds=cycle.max_rounds,
        )
        cycle_plan = build_live_research_cycle_plan_v2(planning)
        usage = dict(graph.team_run.usage)
        payload = cycle_plan.model_dump(mode="json")
        stored = usage.get(LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2)
        if stored is not None and stored != payload:
            _fail(
                "LIVE_RESEARCH_CYCLE_PLAN_DRIFTED",
                "cycle plan changed before the first network claim",
            )
        usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2] = payload
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return cycle_plan

    @staticmethod
    def _execution_lane_receipt(
        graph: _RuntimeGraph,
    ) -> LiveResearchExecutionLaneReceiptV3:
        expected_key = _execution_lane_idempotency_key(graph.run_input)
        request = LiveResearchExecutionLaneRequestV3(
            run_input=graph.run_input,
            idempotency_key=expected_key,
        )
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_EXECUTION_LANE_USAGE_KEY_V3,
            idempotency_key=expected_key,
            request_hash=request_hash,
        )
        if record is None:
            try:
                private_page_authority = resolve_controlled_private_page_authority_v1(
                    graph.mandate.portfolio_scope
                )
            except ValueError as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_EXECUTION_LANE_AUTHORITY_INVALID",
                    "Search stage could not resolve its Mandate authority",
                ) from exc
            if private_page_authority is not None:
                _fail(
                    "LIVE_RESEARCH_EXECUTION_LANE_REQUIRED",
                    "controlled private-page Search requires its durable preparation lane",
                )
            # Histories and ordinary LIVE callers predating V3 retain the old
            # executable lane.  This compatibility branch can never select the
            # new preparation-only endpoint.
            base = {
                "schema_version": "showra.growth.live-research-execution-lane-receipt.v3",
                "organization_id": graph.run_input.organization_id,
                "team_run_id": graph.run_input.team_run_id,
                "mandate_ref": graph.run_input.mandate_ref,
                "mandate_content_hash": graph.run_input.mandate_content_hash,
                "execution_lane": LiveResearchExecutionLaneV3.OFFICIAL_RESEARCH_EXECUTION,
                "controlled_private_page_authority_ref": None,
                "controlled_private_page_authority_hash": None,
                "reason_codes": ("LEGACY_OFFICIAL_RESEARCH_EXECUTION_LANE",),
                "research_provider_call_count": 0,
                "source_fetch_count": 0,
                "provider_send_count": 0,
                "customer_side_effect_count": 0,
                "external_side_effect_count": 0,
            }
            digest = canonical_payload_hash(base)
            return LiveResearchExecutionLaneReceiptV3(
                **base,
                lane_receipt_ref=f"live-research-execution-lane:{digest[:32]}",
                lane_receipt_hash=digest,
            )
        try:
            receipt = LiveResearchExecutionLaneReceiptV3.model_validate(record["receipt"])
        except (TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_EXECUTION_LANE_LEDGER_INVALID",
                "execution-lane receipt failed its strict contract",
            ) from exc
        if (
            receipt.organization_id != graph.run_input.organization_id
            or receipt.team_run_id != graph.run_input.team_run_id
            or receipt.mandate_ref != graph.run_input.mandate_ref
            or receipt.mandate_content_hash != graph.run_input.mandate_content_hash
        ):
            _fail(
                "LIVE_RESEARCH_EXECUTION_LANE_LEDGER_INVALID",
                "execution-lane receipt crossed its TeamRun lineage",
            )
        return receipt

    @transaction.atomic
    def _prepare_search_stage(
        self,
        request: LiveResearchSearchStageRequestV2,
    ) -> LiveResearchSearchStageReceiptV2 | _PreparedOfficialSearchV1:
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        execution_lane = self._execution_lane_receipt(graph)
        risk_base_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=_role_ordinal(LiveResearchTeamRoleV1.RISK_REVIEWER),
            action="run",
        )
        expected_key = f"{risk_base_key}:search-stage"
        if request.idempotency_key != expected_key:
            _fail("LIVE_RESEARCH_ROLE_IDEMPOTENCY_INVALID", "Search-stage key drifted")
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            receipt = LiveResearchSearchStageReceiptV2.model_validate(existing["receipt"])
            self._reconcile_search_provider_calls_in_timeline(
                graph.team_run,
                receipt=receipt,
            )
            return receipt
        attempt_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            idempotency_key=(f"{request.idempotency_key}:official-execution-attempt"),
        )
        if attempt_record is not None:
            attempt = _LiveResearchOfficialExecutionAttemptV1.model_validate(
                attempt_record["receipt"]
            )
            if (
                attempt.organization_id != request.organization_id
                or attempt.team_run_id != request.team_run_id
                or attempt.search_stage_idempotency_key != request.idempotency_key
            ):
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_DRIFTED",
                    "official network attempt claim crossed its Search-stage scope",
                )
            _fail(
                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_ALREADY_BEGUN",
                "official network attempt already began without a committed result",
            )

        query_artifact = self._load_typed_artifact(
            graph,
            artifact_ref=request.query_plan_artifact_ref,
            role=LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
            content_hash=request.query_plan_hash,
        )
        risk_artifact = self._load_typed_artifact(
            graph,
            artifact_ref=request.risk_review_artifact_ref,
            role=LiveResearchTeamRoleV1.RISK_REVIEWER,
            content_hash=request.risk_review_hash,
        )
        query_plan = AccountDiscoveryQueryPlanV2.model_validate(query_artifact.structured_payload)
        risk_review = QueryPlanRiskReviewV2.model_validate(risk_artifact.structured_payload)
        gate = _deterministic_query_plan_gate(
            plan=query_plan,
            mandate=graph.mandate,
            run_input=graph.run_input,
        )
        _assert_risk_review_preserves_gate(review=risk_review, plan=query_plan, gate=gate)
        if request.risk_decision != risk_review.decision:
            _fail("LIVE_RESEARCH_SEARCH_RISK_DECISION_MISMATCH", "Search risk decision drifted")
        applied_pairs = (
            (
                query_artifact,
                "APPLY_ACCOUNT_RESEARCHER_PROPOSAL_V2",
            ),
            (
                risk_artifact,
                "APPLY_RISK_REVIEWER_PROPOSAL_V2",
            ),
        )
        if any(
            ArtifactApplication.objects.filter(
                organization=graph.organization,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario_id__isnull=True,
                artifact=artifact,
                application_type=application_type,
                target_entity_type=graph.subject.subject_type,
                target_entity_id=graph.subject.subject_id,
                target_version=graph.subject.subject_version,
            ).count()
            != 1
            for artifact, application_type in applied_pairs
        ):
            _fail(
                "LIVE_RESEARCH_SEARCH_PREDECESSOR_NOT_APPLIED",
                "Search requires applied QueryPlan and RiskReview Artifacts",
            )
        if request.risk_decision != QueryPlanRiskDecisionV2.ALLOW:
            reason_codes = ("SEARCH_STAGE_BLOCKED_BY_RISK_DECISION",)
            preparation_ref = None
            preparation_hash = None
        elif gate.decision != QueryPlanRiskDecisionV2.ALLOW:
            reason_codes = ("SEARCH_STAGE_BLOCKED_BY_DETERMINISTIC_GATE",)
            preparation_ref = None
            preparation_hash = None
        elif graph.run_input.product_truth_receipt is None:
            # Frozen V2 test/history inputs created before the ProductTruth
            # parent lane remain readable and fail closed with their original
            # receipt shape.  New formal Supervisor inputs always carry it.
            reason_codes = ("QUERY_PLAN_TO_EXACT_OPERATION_MAPPING_NOT_IMPLEMENTED",)
            preparation_ref = None
            preparation_hash = None
        else:
            preparation_request = self._build_exact_search_preparation_request(
                graph,
                request=request,
                query_artifact=query_artifact,
                risk_artifact=risk_artifact,
                query_plan=query_plan,
                risk_review=risk_review,
            )
            preparation_request_hash = canonical_payload_hash(preparation_request)
            preparation_record = _v2_ledger_record(
                graph.team_run,
                usage_key=LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
                idempotency_key=preparation_request.idempotency_key,
                request_hash=preparation_request_hash,
            )
            if preparation_record is None:
                preparation_receipt = prepare_live_research_exact_search_v1(preparation_request)
                durable_entry = LiveResearchExactSearchPreparationLedgerEntryV1(
                    organization_id=request.organization_id,
                    team_run_id=request.team_run_id,
                    idempotency_key=preparation_request.idempotency_key,
                    request_hash=preparation_receipt.request_hash,
                    preparation_ref=preparation_receipt.preparation_ref,
                    preparation_receipt_hash=preparation_receipt.receipt_hash,
                    preparation_receipt=preparation_receipt,
                )
                _append_v2_ledger_record(
                    graph.team_run,
                    usage_key=LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
                    idempotency_key=preparation_request.idempotency_key,
                    request_hash=preparation_request_hash,
                    request=preparation_request.model_dump(mode="json"),
                    receipt=durable_entry.model_dump(mode="json"),
                )
            else:
                durable_entry = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(
                    preparation_record["receipt"]
                )
                preparation_receipt = durable_entry.preparation_receipt
                if preparation_receipt.request_hash != preparation_request_hash:
                    _fail(
                        "LIVE_RESEARCH_EXACT_SEARCH_PREPARATION_LEDGER_INVALID",
                        "durable pure-preparation request hash drifted",
                    )
            preparation_ref = preparation_receipt.preparation_ref
            preparation_hash = preparation_receipt.receipt_hash
            if (
                preparation_receipt.status is ExactSearchPreparationStatusV1.PREPARED
                and execution_lane.execution_lane
                is LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY
            ):
                reason_codes = (
                    "EXACT_SEARCH_PREPARATION_ONLY_PREPARED",
                    "OFFICIAL_SEARCH_PROVIDER_NOT_INVOKED",
                    "SOURCE_FETCH_PROVIDER_NOT_INVOKED",
                )
            elif (
                preparation_receipt.status is ExactSearchPreparationStatusV1.PREPARED
                and self._doubao_search_executor is not None
                and _selected_whole_web_variant(query_plan) is not None
            ):
                whole_web_variant = _selected_whole_web_variant(query_plan)
                assert whole_web_variant is not None
                execution_request = LiveResearchDoubaoSearchExecutionRequestV1(
                    organization_id=request.organization_id,
                    team_run_id=request.team_run_id,
                    query_plan=query_plan,
                    query_plan_artifact_ref=request.query_plan_artifact_ref,
                    query_plan_artifact_hash=request.query_plan_hash,
                    allowed_regions=tuple(sorted(whole_web_variant.regions)),
                    variant_id=whole_web_variant.variant_id,
                    source_id=DOUBAO_WEB_SEARCH_SOURCE_ID,
                    network_policy_hash=DOUBAO_NETWORK_POLICY_HASH,
                    max_calls=1,
                    max_cost_micros=whole_web_variant.max_cost_micros,
                )
                try:
                    execution_admission = build_live_research_doubao_execution_admission_v1(
                        preparation_receipt=preparation_receipt,
                        provider_snapshot=preparation_request.provider_snapshot,
                        execution_request=execution_request,
                    )
                except ValueError as exc:
                    raise LiveResearchTeamPersistenceConflict(
                        "LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_INVALID",
                        "whole-web Search bridge was not admitted",
                    ) from exc
                admission_key = f"{request.idempotency_key}:doubao-execution-admission"
                admission_request = {
                    "schema_version": (
                        "showra.growth.live-research-doubao-execution-admission-request.v1"
                    ),
                    "exact_search_preparation_ref": preparation_ref,
                    "exact_search_preparation_hash": preparation_hash,
                    "execution_request_hash": canonical_payload_hash(execution_request),
                }
                admission_request_hash = canonical_payload_hash(admission_request)
                admission_record = _v2_ledger_record(
                    graph.team_run,
                    usage_key=LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
                    idempotency_key=admission_key,
                    request_hash=admission_request_hash,
                )
                if admission_record is None:
                    _append_v2_ledger_record(
                        graph.team_run,
                        usage_key=LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
                        idempotency_key=admission_key,
                        request_hash=admission_request_hash,
                        request=admission_request,
                        receipt=execution_admission.model_dump(mode="json"),
                    )
                else:
                    persisted_admission = LiveResearchDoubaoExecutionAdmissionV1.model_validate(
                        admission_record["receipt"]
                    )
                    if persisted_admission != execution_admission:
                        _fail(
                            "LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_DRIFTED",
                            "whole-web execution authority changed before network I/O",
                        )
                # 在不可逆 BEGUN claim 前，于同一 Binding/TeamRun 锁事务内重验
                # 严格可变 fence（pause/stop 后不得发起新的公开 I/O）。
                self._assert_control_graph(
                    run_input=graph.run_input,
                    organization=graph.organization,
                    team=graph.team,
                    mandate=graph.mandate,
                    binding=graph.binding,
                    subject=graph.subject,
                    allow_runtime_drain=False,
                )
                execution_attempt = self._claim_doubao_execution_attempt(
                    graph.team_run,
                    request=request,
                    execution_request=execution_request,
                    execution_admission=execution_admission,
                )
                return _PreparedDoubaoSearchV1(
                    request=request,
                    request_hash=request_hash,
                    execution_request=execution_request,
                    execution_admission=execution_admission,
                    execution_attempt=execution_attempt,
                    exact_search_preparation_ref=preparation_ref,
                    exact_search_preparation_hash=preparation_hash,
                )
            elif (
                preparation_receipt.status is ExactSearchPreparationStatusV1.PREPARED
                and self._official_search_executor is not None
            ):
                eligible = tuple(
                    variant
                    for variant in query_plan.variants
                    if AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE in variant.source_types
                )
                selected_variant = next(
                    (
                        item
                        for item in eligible
                        if item.intent_code == "OFFICIAL_BUYER_EVIDENCE_DISCOVERY"
                    ),
                    eligible[0] if eligible else None,
                )
                if selected_variant is not None:
                    (
                        mandate_document_authority,
                        mandate_document_authority_hash,
                        mandate_cycle_authority,
                        mandate_cycle_authority_hash,
                    ) = self._official_authorities(graph)
                    source_fetch_authority = build_live_research_official_source_fetch_authority_v1(
                        mandate_authority=mandate_document_authority,
                        mandate_authority_hash=mandate_document_authority_hash,
                        receipt_key_version=(self._official_search_executor.receipt_key_version),
                        receipt_key_sha256=(self._official_search_executor.receipt_key_sha256),
                    )
                    execution_request = LiveResearchOfficialSearchExecutionRequestV1(
                        organization_id=request.organization_id,
                        team_run_id=request.team_run_id,
                        query_plan=query_plan,
                        query_plan_artifact_ref=request.query_plan_artifact_ref,
                        query_plan_artifact_hash=request.query_plan_hash,
                        date_from=preparation_request.authority.query_published_after.date(),
                        date_to=preparation_request.authority.query_published_before.date(),
                        allowed_regions=tuple(sorted(selected_variant.regions)),
                        official_public_document_fetch_authority=(mandate_document_authority),
                        official_public_document_fetch_authority_hash=(
                            mandate_document_authority_hash
                        ),
                        official_research_cycle_authority=(mandate_cycle_authority),
                        official_research_cycle_authority_hash=(mandate_cycle_authority_hash),
                        source_fetch_authority=source_fetch_authority,
                        max_target_fetches=(mandate_document_authority.max_fetches_per_search),
                    )
                    if mandate_cycle_authority is not None:
                        cycle_plan = self._freeze_initial_cycle_plan(
                            graph,
                            preparation_request=preparation_request,
                            selected_variant=selected_variant,
                            execution_request=execution_request,
                        )
                        round_plan = build_live_research_round_plan_v2(
                            cycle_plan,
                            round_number=1,
                        )
                        window = round_plan.window_template.publication_window
                        execution_request = (
                            LiveResearchOfficialSearchExecutionRequestV1.model_validate(
                                execution_request.model_copy(
                                    update={
                                        "date_from": window.date_from,
                                        "date_to": window.date_to,
                                    }
                                ).model_dump(mode="json")
                            )
                        )
                        usage = dict(graph.team_run.usage)
                        stored_round = usage.get(LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2)
                        round_payload = round_plan.model_dump(mode="json")
                        if stored_round is not None and stored_round != round_payload:
                            _fail(
                                "LIVE_RESEARCH_INITIAL_ROUND_PLAN_DRIFTED",
                                "round-one plan changed before network I/O",
                            )
                        usage[LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2] = round_payload
                        graph.team_run.usage = usage
                        graph.team_run.save(update_fields=["usage", "updated_at"])
                    try:
                        execution_admission = build_live_research_official_execution_admission_v1(
                            preparation_receipt=preparation_receipt,
                            provider_snapshot=preparation_request.provider_snapshot,
                            execution_request=execution_request,
                        )
                    except ValueError as exc:
                        raise LiveResearchTeamPersistenceConflict(
                            "LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_INVALID",
                            "official public Search/SourceFetch bridge was not admitted",
                        ) from exc
                    admission_key = f"{request.idempotency_key}:official-execution-admission"
                    admission_request = {
                        "schema_version": (
                            "showra.growth.live-research-official-execution-admission-request.v1"
                        ),
                        "exact_search_preparation_ref": preparation_ref,
                        "exact_search_preparation_hash": preparation_hash,
                        "execution_request_hash": canonical_payload_hash(execution_request),
                        "mandate_official_document_fetch_authority_hash": (
                            mandate_document_authority_hash
                        ),
                        "mandate_official_research_cycle_authority_hash": (
                            mandate_cycle_authority_hash
                        ),
                    }
                    admission_request_hash = canonical_payload_hash(admission_request)
                    admission_record = _v2_ledger_record(
                        graph.team_run,
                        usage_key=(LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1),
                        idempotency_key=admission_key,
                        request_hash=admission_request_hash,
                    )
                    if admission_record is None:
                        _append_v2_ledger_record(
                            graph.team_run,
                            usage_key=(LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1),
                            idempotency_key=admission_key,
                            request_hash=admission_request_hash,
                            request=admission_request,
                            receipt=execution_admission.model_dump(mode="json"),
                        )
                    else:
                        persisted_admission = (
                            LiveResearchOfficialExecutionAdmissionV1.model_validate(
                                admission_record["receipt"]
                            )
                        )
                        if persisted_admission != execution_admission:
                            _fail(
                                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_DRIFTED",
                                "official execution authority changed before network I/O",
                            )
                    # Admission history may drain after a pause/stop, but no
                    # new public I/O may begin.  Recheck the strict mutable
                    # fence in this same Binding/TeamRun lock transaction
                    # immediately before the irreversible BEGUN claim.
                    self._assert_control_graph(
                        run_input=graph.run_input,
                        organization=graph.organization,
                        team=graph.team,
                        mandate=graph.mandate,
                        binding=graph.binding,
                        subject=graph.subject,
                        allow_runtime_drain=False,
                    )
                    execution_attempt = self._claim_official_execution_attempt(
                        graph.team_run,
                        request=request,
                        execution_request=execution_request,
                        execution_admission=execution_admission,
                        source_fetch_attempt_limit=(
                            min(
                                LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
                                execution_admission.source_fetch_attempt_limit,
                            )
                            if self._official_batch_executor is not None
                            else None
                        ),
                    )
                    return _PreparedOfficialSearchV1(
                        request=request,
                        request_hash=request_hash,
                        execution_request=execution_request,
                        execution_admission=execution_admission,
                        execution_attempt=execution_attempt,
                        exact_search_preparation_ref=preparation_ref,
                        exact_search_preparation_hash=preparation_hash,
                    )
                reason_codes = ("OFFICIAL_REGULATORY_VARIANT_NOT_AVAILABLE",)
            elif preparation_receipt.status is ExactSearchPreparationStatusV1.PREPARED:
                reason_codes = (
                    "EXACT_SEARCH_PREPARED_EXECUTION_BLOCKED",
                    *tuple(gap.reason_code for gap in preparation_receipt.contract_gaps[:7]),
                )
            else:
                reason_codes = preparation_receipt.reason_codes[:8]
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:32]
        receipt = LiveResearchSearchStageReceiptV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            search_stage_receipt_ref=f"search-stage-receipt:{digest}",
            admitted=False,
            exact_operation_stage_recorded=True,
            exact_search_preparation_ref=preparation_ref,
            exact_search_preparation_hash=preparation_hash,
            research_provider_call_count=0,
            reason_codes=reason_codes,
        )
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            receipt=receipt.model_dump(mode="json"),
        )
        self._reconcile_search_provider_calls_in_timeline(
            graph.team_run,
            receipt=receipt,
        )
        return receipt

    def _commit_initial_round_batch(
        self,
        graph: _RuntimeGraph,
        *,
        batch_result: LiveResearchOfficialBatchExecutionResultV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        stored = graph.team_run.usage.get(LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2)
        if stored is not None:
            receipt = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(stored)
            )
            if receipt.batch_result != batch_result:
                _fail(
                    "LIVE_RESEARCH_INITIAL_ROUND_BATCH_DRIFTED",
                    "initial batch result changed after commit",
                )
            return receipt
        try:
            cycle_plan = LiveResearchCyclePlanV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2])
            )
            round_plan = LiveResearchRoundPlanV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2])
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_INITIAL_ROUND_PLAN_INVALID",
                "cycle and round-one plans must predate the batch result",
            ) from exc
        expected_round = build_live_research_round_plan_v2(cycle_plan, round_number=1)
        batch_request = batch_result.request
        if (
            round_plan != expected_round
            or batch_request.discovery_request != round_plan.window_template.discovery_request
            or batch_request.query_plan_ref != round_plan.lineage.query_plan_ref
            or batch_request.query_plan_hash != round_plan.lineage.query_plan_hash
            or batch_request.query_plan_artifact_ref != round_plan.lineage.query_plan_artifact_ref
            or batch_request.query_plan_artifact_hash != round_plan.lineage.query_plan_artifact_hash
            or batch_request.variant_id != round_plan.variant_id
            or batch_request.allowed_regions != round_plan.allowed_regions
            or batch_request.excluded_issuer_key_refs != round_plan.excluded_issuer_key_refs
        ):
            _fail(
                "LIVE_RESEARCH_INITIAL_ROUND_BATCH_SCOPE_MISMATCH",
                "initial batch crossed its frozen round-one plan",
            )
        account_item = graph.work_items[
            _role_ordinal(LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER) - 1
        ]
        source_parent = graph.work_items[_role_ordinal(LiveResearchTeamRoleV1.SOURCE_VERIFIER) - 1]
        plans: list[LiveResearchDiscoveryRoundSourceVerifierPlanV2] = []
        now = timezone.now()
        eligible = sorted(
            (
                item
                for item in batch_result.issuer_terminal_results
                if item.terminal_fetch_claim.state
                is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED
                and _evidence_complete(item)
                and item.issuer_key.issuer_key_ref not in round_plan.excluded_issuer_key_refs
            ),
            key=lambda item: item.issuer_key.issuer_key_ref,
        )
        if len(eligible) > graph.run_input.limits.max_source_verifier_model_requests:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_LIMIT_EXCEEDED",
                "eligible issuers exceeded the frozen TeamRun limit",
            )
        cycle_authority = graph.run_input.official_research_cycle_authority
        assert cycle_authority is not None
        if len(eligible) > cycle_authority.max_source_verifier_model_requests_total:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_CYCLE_BUDGET_EXCEEDED",
                "all initial verifier children must fit before the first model claim",
            )
        for priority_offset, terminal in enumerate(eligible, start=1):
            evidence = terminal.official_evidence
            assert evidence is not None
            index = evidence.evidence_index
            issuer_ref = terminal.issuer_key.issuer_key_ref
            child_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"showra:{graph.run_input.team_run_id}:{issuer_ref}:initial-source-verifier:v2",
            )
            input_refs = [issuer_ref, index.evidence_index_ref]
            child_key = (
                f"live-research-initial:{graph.team_run.id}:source-verifier:"
                f"{issuer_ref.rsplit(':', 1)[-1]}"
            )
            child, _created = TeamWorkItem.objects.get_or_create(
                id=child_id,
                defaults={
                    "organization": graph.organization,
                    "execution_mode": ExecutionMode.LIVE,
                    "correlation_id": graph.team_run.correlation_id,
                    "simulation": False,
                    "scenario_id": None,
                    "team_run": graph.team_run,
                    "parent_work_item": source_parent,
                    "assigned_role": AgentRole.SOURCE_VERIFIER,
                    "work_type": "LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER",
                    "subject_type": graph.subject.subject_type,
                    "subject_id": graph.subject.subject_id,
                    "input_refs": input_refs,
                    "required_artifact_schema": {
                        "schema_version": "showra.growth.source-verification-artifact.v3"
                    },
                    "idempotency_key": child_key,
                    "priority": 60 + priority_offset,
                    "status": TeamWorkItemStatus.QUEUED,
                    "attempt_count": 0,
                    "max_attempts": 1,
                    "not_before": now,
                    "deadline_at": graph.team_run.deadline_at,
                    "agent_definition_version": "source-verifier-live-v3",
                    "prompt_version": source_parent.prompt_version,
                    "model_snapshot": source_parent.model_snapshot,
                    "toolset_version": "verified-evidence-no-tools-v3",
                    "output_artifact_ids": [],
                },
            )
            if (
                child.organization_id != graph.organization.id
                or child.team_run_id != graph.team_run.id
                or child.parent_work_item_id != source_parent.id
                or child.assigned_role != AgentRole.SOURCE_VERIFIER
                or child.work_type != "LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER"
                or child.input_refs != input_refs
                or child.idempotency_key != child_key
                or child.priority != 60 + priority_offset
                or child.max_attempts != 1
                or child.attempt_count not in {0, 1}
                or child.status
                not in {
                    TeamWorkItemStatus.QUEUED,
                    TeamWorkItemStatus.RUNNING,
                    TeamWorkItemStatus.SUCCEEDED,
                    TeamWorkItemStatus.FAILED,
                }
                or child.deadline_at != graph.team_run.deadline_at
                or child.prompt_version != source_parent.prompt_version
                or child.model_snapshot != source_parent.model_snapshot
                or child.toolset_version != "verified-evidence-no-tools-v3"
            ):
                _fail(
                    "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_WORK_ITEM_DRIFTED",
                    "initial SourceVerifier child WorkItem changed",
                )
            verifier_input = SourceVerifierRunInputV3(
                organization_id=graph.run_input.organization_id,
                team_id=graph.run_input.team_id,
                runtime_binding_id=graph.run_input.runtime_binding_id,
                team_run_id=graph.run_input.team_run_id,
                activation_epoch=graph.run_input.activation_epoch,
                binding_generation=graph.run_input.binding_generation,
                mandate_ref=graph.run_input.mandate_ref,
                mandate_version=graph.run_input.mandate_version,
                mandate_content_hash=graph.run_input.mandate_content_hash,
                study_ref=(
                    f"official-initial-batch-verification:{round_plan.round_plan_hash[7:39]}"
                ),
                candidate_observation_ref=index.candidate_observation_ref,
                search_run_ref=index.search_run_ref,
                account_researcher_work_item_ref=_work_item_ref(account_item.id),
                source_verifier_work_item_ref=_work_item_ref(child.id),
                evidence_index_ref=index.evidence_index_ref,
                evidence_index_hash=index.evidence_index_hash,
                source_policy_set_ref=index.source_policy_set_ref,
                source_policy_set_hash=index.source_policy_set_hash,
                prompt_bundle_version=source_parent.prompt_version,
                model_bundle_version=source_parent.model_snapshot,
            )
            input_hash = canonical_payload_hash(verifier_input)
            plan_body = {
                "schema_version": ("showra.growth.live-research-round-source-verifier-plan.v2"),
                "issuer_key_ref": issuer_ref,
                "issuer_terminal_result_ref": (
                    f"official-issuer-terminal:{terminal.result_hash[7:39]}"
                ),
                "issuer_terminal_result_hash": terminal.result_hash,
                "evidence_index_ref": index.evidence_index_ref,
                "evidence_index_hash": index.evidence_index_hash,
                "run_input": verifier_input,
                "run_input_ref": f"source-verifier-run-input:{input_hash[:32]}",
                "run_input_hash": input_hash,
            }
            plan_hash = canonical_sha256(plan_body)
            plans.append(
                LiveResearchDiscoveryRoundSourceVerifierPlanV2(
                    **plan_body,
                    plan_ref=f"round-source-verifier-plan:{plan_hash[7:39]}",
                    plan_hash=plan_hash,
                )
            )
        batch_ref = f"official-batch-result:{batch_result.result_hash[7:39]}"
        receipt_body = {
            "schema_version": ("showra.growth.live-research-discovery-round-batch-receipt.v2"),
            "organization_id": graph.run_input.organization_id,
            "team_run_id": graph.run_input.team_run_id,
            "research_cycle_ref": cycle_plan.research_cycle_ref,
            "round_number": 1,
            "batch_result_ref": batch_ref,
            "batch_result_hash": batch_result.result_hash,
            "batch_result": batch_result,
            "source_verifier_plans": tuple(plans),
            "search_provider_call_count": 1,
            "proposal_model_request_count": 0,
            "customer_side_effect_count": 0,
            "external_side_effect_count": 0,
        }
        receipt_hash = canonical_sha256(receipt_body)
        receipt = LiveResearchDiscoveryRoundBatchReceiptV2(
            **receipt_body,
            receipt_ref=f"discovery-round-batch-receipt:{receipt_hash[7:39]}",
            receipt_hash=receipt_hash,
        )
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2] = receipt.model_dump(mode="json")
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt

    @transaction.atomic
    def _load_initial_round_batch(
        self,
        request: LiveResearchInitialRoundBatchLoadRequestV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        graph = self._load_graph_for_request(
            request.run_input.organization_id,
            request.run_input.team_run_id,
        )
        if graph.run_input != request.run_input:
            _fail(
                "LIVE_RESEARCH_INITIAL_ROUND_INPUT_DRIFTED",
                "initial round loader crossed immutable TeamRun input",
            )
        search_rows = graph.team_run.usage.get(LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2, [])
        matching = [
            row
            for row in search_rows
            if isinstance(row, dict)
            and isinstance(row.get("receipt"), dict)
            and row["receipt"].get("search_stage_receipt_ref") == request.search_stage_receipt_ref
        ]
        if len(matching) != 1:
            _fail(
                "LIVE_RESEARCH_INITIAL_ROUND_SEARCH_RECEIPT_INVALID",
                "initial batch has no unique Search-stage receipt",
            )
        try:
            receipt = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2])
            )
            cycle = LiveResearchCyclePlanV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2])
            )
            round_plan = LiveResearchRoundPlanV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2])
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_INITIAL_ROUND_LEDGER_INVALID",
                "initial batch/cycle ledger is absent or invalid",
            ) from exc
        if (
            receipt.organization_id != request.run_input.organization_id
            or receipt.team_run_id != request.run_input.team_run_id
            or receipt.round_number != 1
            or receipt.research_cycle_ref != cycle.research_cycle_ref
            or round_plan != build_live_research_round_plan_v2(cycle, round_number=1)
            or tuple(plan.issuer_key_ref for plan in receipt.source_verifier_plans)
            != tuple(sorted(plan.issuer_key_ref for plan in receipt.source_verifier_plans))
            or len(receipt.source_verifier_plans)
            > request.run_input.limits.max_source_verifier_model_requests
        ):
            _fail(
                "LIVE_RESEARCH_INITIAL_ROUND_LEDGER_INVALID",
                "initial batch crossed its cycle/model boundary",
            )
        return receipt

    @transaction.atomic
    def _claim_initial_round_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2:
        graph = self._load_graph_for_request(
            plan.run_input.organization_id,
            plan.run_input.team_run_id,
        )
        try:
            batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2])
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_INITIAL_ROUND_LEDGER_INVALID",
                "SourceVerifier claim has no exact initial batch",
            ) from exc
        expected = next(
            (
                item
                for item in batch.source_verifier_plans
                if item.issuer_key_ref == plan.issuer_key_ref
            ),
            None,
        )
        if expected != plan:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_PLAN_DRIFTED",
                "SourceVerifier plan changed before model admission",
            )
        claims = dict(
            graph.team_run.usage.get(
                LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
                {},
            )
        )
        stored = claims.get(plan.issuer_key_ref)
        if stored is not None:
            claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate(stored)
            if claim.plan_ref != plan.plan_ref or claim.plan_hash != plan.plan_hash:
                _fail(
                    "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_CLAIM_DRIFTED",
                    "SourceVerifier claim changed",
                )
            return claim
        body = {
            "schema_version": "showra.growth.live-research-round-source-verifier-claim.v2",
            "organization_id": plan.run_input.organization_id,
            "team_run_id": plan.run_input.team_run_id,
            "issuer_key_ref": plan.issuer_key_ref,
            "plan_ref": plan.plan_ref,
            "plan_hash": plan.plan_hash,
            "state": "BEGUN",
            "model_request_limit": 1,
        }
        digest = canonical_sha256(body)
        claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2(
            **body,
            claim_ref=f"round-source-verifier-claim:{digest[7:39]}",
            claim_hash=digest,
        )
        child_id = _uuid_ref(
            plan.run_input.source_verifier_work_item_ref,
            prefix="team-work-item",
            field="initial_source_verifier_work_item_ref",
        )
        updated = TeamWorkItem.objects.filter(
            id=child_id,
            team_run=graph.team_run,
            parent_work_item=graph.work_items[
                _role_ordinal(LiveResearchTeamRoleV1.SOURCE_VERIFIER) - 1
            ],
            assigned_role=AgentRole.SOURCE_VERIFIER,
            status=TeamWorkItemStatus.QUEUED,
            attempt_count=0,
            max_attempts=1,
        ).update(
            status=TeamWorkItemStatus.RUNNING,
            attempt_count=1,
            updated_at=timezone.now(),
        )
        if updated != 1:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_WORK_ITEM_INVALID",
                "SourceVerifier child was not queued exactly once",
            )
        claims[plan.issuer_key_ref] = claim.model_dump(mode="json")
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2] = claims
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return claim

    @transaction.atomic
    def _record_initial_round_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2:
        plan = request.plan
        graph = self._load_graph_for_request(
            plan.run_input.organization_id,
            plan.run_input.team_run_id,
        )
        try:
            batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2])
            )
            persisted_claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate(
                graph.team_run.usage[
                    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2
                ][plan.issuer_key_ref]
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_CLAIM_INVALID",
                "terminal has no exact pre-model claim",
            ) from exc
        expected = next(
            (
                item
                for item in batch.source_verifier_plans
                if item.issuer_key_ref == plan.issuer_key_ref
            ),
            None,
        )
        if expected != plan or persisted_claim != request.claim:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_CLAIM_DRIFTED",
                "terminal crossed its exact plan/claim",
            )
        terminals = dict(
            graph.team_run.usage.get(
                LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
                {},
            )
        )
        stored = terminals.get(plan.issuer_key_ref)
        if stored is not None:
            return LiveResearchSourceVerifierTerminalV2.model_validate_json(json.dumps(stored))
        child_id = _uuid_ref(
            plan.run_input.source_verifier_work_item_ref,
            prefix="team-work-item",
            field="initial_source_verifier_work_item_ref",
        )
        if request.state == "SUCCEEDED":
            result = request.source_verifier_result
            assert result is not None
            try:
                assert_live_research_discovery_source_verifier_result_v2(
                    plan=plan,
                    result=result,
                )
                _assert_persisted_source_verifier_success_v2(
                    graph=graph,
                    plan=plan,
                    result=result,
                )
            except (LiveResearchDiscoveryRoundPortError, ValueError) as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_RESULT_INVALID",
                    "successful SourceVerifier child has no exact PostgreSQL closure",
                ) from exc
            artifact = result.artifact_ref
            application = result.application_receipt
            model_usage = result.usage
            if (
                artifact is None
                or application is None
                or model_usage is None
                or result.organization_id != plan.run_input.organization_id
                or result.team_id != plan.run_input.team_id
                or result.runtime_binding_id != plan.run_input.runtime_binding_id
                or result.team_run_id != plan.run_input.team_run_id
                or result.candidate_observation_ref != plan.run_input.candidate_observation_ref
                or result.evidence_index_ref != plan.evidence_index_ref
                or result.evidence_index_hash != plan.evidence_index_hash
                or not result.admission.admitted
                or artifact.source_verifier_work_item_ref
                != plan.run_input.source_verifier_work_item_ref
                or artifact.candidate_observation_ref != plan.run_input.candidate_observation_ref
                or application.artifact_ref != artifact.artifact_ref
                or application.artifact_content_hash != artifact.content_hash
                or not application.proposal_application_recorded
                or model_usage.requests != 1
                or model_usage.tool_calls != 0
                or result.provider_call_count != 0
                or result.external_side_effect_count != 0
                or artifact.domain_write_count != 0
                or artifact.external_side_effect_count != 0
                or application.qualification_grant_count != 0
                or application.domain_write_count != 0
                or application.external_side_effect_count != 0
            ):
                _fail(
                    "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_RESULT_INVALID",
                    "successful SourceVerifier child crossed proposal-only scope",
                )
            result_hash = canonical_payload_hash(result)
            terminal = build_live_research_source_verifier_terminal_v2(
                issuer_key_ref=plan.issuer_key_ref,
                run_input_ref=plan.run_input_ref,
                run_input_hash=plan.run_input_hash,
                evidence_index_ref=plan.evidence_index_ref,
                evidence_index_hash=plan.evidence_index_hash,
                source_verifier_result_ref=f"source-verifier-result:{result_hash[:32]}",
                source_verifier_result_hash=result_hash,
                state="SUCCEEDED",
                model_request_count=1,
                artifact_ref=artifact.artifact_ref,
                artifact_hash=artifact.content_hash,
                application_ref=application.application_ref,
                application_hash=canonical_payload_hash(application),
                application_status=application.status.value,
            )
            next_status = TeamWorkItemStatus.SUCCEEDED
            error_code = ""
        else:
            failure_body = {
                "schema_version": "showra.growth.source-verifier-failure-receipt.v2",
                "claim_ref": request.claim.claim_ref,
                "claim_hash": request.claim.claim_hash,
                "state": request.state,
                "failure_code": request.failure_code,
                "model_request_count": 1,
            }
            result_hash = canonical_payload_hash(failure_body)
            terminal = build_live_research_source_verifier_terminal_v2(
                issuer_key_ref=plan.issuer_key_ref,
                run_input_ref=plan.run_input_ref,
                run_input_hash=plan.run_input_hash,
                evidence_index_ref=plan.evidence_index_ref,
                evidence_index_hash=plan.evidence_index_hash,
                source_verifier_result_ref=f"source-verifier-failure:{result_hash[:32]}",
                source_verifier_result_hash=result_hash,
                state=request.state,
                model_request_count=1,
                failure_code=request.failure_code,
            )
            next_status = TeamWorkItemStatus.FAILED
            error_code = request.failure_code or "SOURCE_VERIFIER_FAILED"
        updated = TeamWorkItem.objects.filter(
            id=child_id,
            team_run=graph.team_run,
            status__in={TeamWorkItemStatus.RUNNING, next_status},
            attempt_count=1,
        ).update(status=next_status, error_code=error_code, updated_at=timezone.now())
        if updated != 1:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_WORK_ITEM_INVALID",
                "SourceVerifier terminal crossed its claimed WorkItem",
            )
        terminals[plan.issuer_key_ref] = terminal.model_dump(mode="json")
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2] = terminals
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return terminal

    @transaction.atomic
    def _record_initial_round_source_verifier_summary(
        self,
        request: LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
    ) -> LiveResearchRoleTimelineEntryV1:
        graph = self._load_graph_for_request(
            request.run_input.organization_id,
            request.run_input.team_run_id,
        )
        if graph.run_input != request.run_input:
            _fail(
                "LIVE_RESEARCH_INITIAL_ROUND_INPUT_DRIFTED",
                "SourceVerifier summary crossed immutable TeamRun input",
            )
        try:
            batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2])
            )
            terminal_ledger = graph.team_run.usage[
                LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2
            ]
            terminals = tuple(
                LiveResearchSourceVerifierTerminalV2.model_validate_json(
                    json.dumps(terminal_ledger[plan.issuer_key_ref])
                )
                for plan in batch.source_verifier_plans
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_TERMINALS_INVALID",
                "summary requires every exact SourceVerifier terminal",
            ) from exc
        if batch != request.batch_receipt or terminals != request.source_verifier_terminals:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_TERMINALS_DRIFTED",
                "summary terminal set changed",
            )
        request_hash = canonical_payload_hash(request)
        existing = _entry_for_idempotency_key(
            graph.team_run,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            return existing
        self._assert_role_prefix(graph, request.role_ordinal)
        successful = tuple(item for item in terminals if item.state == "SUCCEEDED")
        if successful:
            first = successful[0]
            entry = LiveResearchRoleTimelineEntryV1(
                role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
                work_item_ref=request.source_verifier_role_work_item_ref,
                disposition=LiveResearchRoleDispositionV1.RUN,
                started_ordinal=11,
                completed_ordinal=12,
                business_decision=LiveResearchBusinessDecisionV1.PROCEED,
                reason_codes=(
                    "INITIAL_BATCH_SOURCE_VERIFIER_TERMINALS_RECORDED",
                    "FETCH_VERIFIED_PROPOSAL_RECORDED",
                ),
                model_request_count=len(terminals),
                artifact_ref=first.artifact_ref,
                application_ref=first.application_ref,
            )
            parent_status = TeamWorkItemStatus.SUCCEEDED
        else:
            entry = LiveResearchRoleTimelineEntryV1(
                role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
                work_item_ref=request.source_verifier_role_work_item_ref,
                disposition=LiveResearchRoleDispositionV1.DEFER,
                started_ordinal=11,
                completed_ordinal=12,
                business_decision=LiveResearchBusinessDecisionV1.DEFER,
                reason_codes=("SOURCE_VERIFIER_INITIAL_BATCH_NO_SUCCESSFUL_PROPOSAL",),
                wake_event_type="SOURCE_VERIFIER_NEXT_ROUND_OR_REVIEW",
                model_request_count=len(terminals),
            )
            parent_status = TeamWorkItemStatus.SKIPPED
        parent = graph.work_items[request.role_ordinal - 1]
        if (
            _work_item_ref(parent.id) != request.source_verifier_role_work_item_ref
            or parent.status != TeamWorkItemStatus.QUEUED
            or parent.attempt_count != 0
        ):
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_PARENT_INVALID",
                "aggregate SourceVerifier role WorkItem changed",
            )
        parent.status = parent_status
        parent.error_code = ""
        parent.output_artifact_ids = [
            str(
                _uuid_ref(
                    item.artifact_ref or "",
                    prefix="agent-artifact",
                    field="source_verifier_artifact_ref",
                )
            )
            for item in successful
        ]
        parent.save(update_fields=["status", "error_code", "output_artifact_ids", "updated_at"])
        self._append_timeline_entry(
            graph.team_run,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            entry=entry,
        )
        return entry

    @staticmethod
    def _reconcile_search_provider_calls_in_timeline(
        team_run: TeamRun,
        *,
        receipt: LiveResearchSearchStageReceiptV2,
    ) -> None:
        """Persist the same RiskReviewer count returned to the Workflow.

        The RiskReviewer application linearizes before network I/O with zero
        calls.  Search CAS owns the one legal update to that already-persisted
        entry so finalize can deterministically reconstruct the Workflow
        timeline after a real non-zero Search/SourceFetch execution.
        """

        usage = dict(team_run.usage)
        try:
            timeline = dict(usage[LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1])
            rows = list(timeline["entries"])
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_TIMELINE_LEDGER_INVALID",
                "Search CAS cannot load the RiskReviewer timeline entry",
            ) from exc
        matches: list[int] = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or not isinstance(row.get("entry"), dict):
                _fail(
                    "LIVE_RESEARCH_TIMELINE_LEDGER_INVALID",
                    "Search CAS found an invalid timeline row",
                )
            entry = LiveResearchRoleTimelineEntryV1.model_validate(row["entry"])
            if entry.role == LiveResearchTeamRoleV1.RISK_REVIEWER:
                matches.append(index)
        if len(matches) != 1:
            _fail(
                "LIVE_RESEARCH_SEARCH_RISK_TIMELINE_MISMATCH",
                "Search CAS requires exactly one persisted RiskReviewer entry",
            )
        row_index = matches[0]
        row = dict(rows[row_index])
        entry = LiveResearchRoleTimelineEntryV1.model_validate(row["entry"])
        if entry.research_provider_call_count not in {
            0,
            receipt.research_provider_call_count,
        }:
            _fail(
                "LIVE_RESEARCH_SEARCH_RISK_TIMELINE_MISMATCH",
                "RiskReviewer Provider count was already changed by another result",
            )
        if entry.research_provider_call_count == receipt.research_provider_call_count:
            return
        row["entry"] = entry.model_copy(
            update={
                "research_provider_call_count": receipt.research_provider_call_count,
            }
        ).model_dump(mode="json")
        rows[row_index] = row
        timeline["entries"] = rows
        usage[LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1] = timeline
        team_run.usage = usage
        team_run.save(update_fields=["usage", "updated_at"])

    @transaction.atomic
    def _commit_official_search_stage(
        self,
        prepared: _PreparedOfficialSearchV1,
        result: LiveResearchOfficialSearchExecutionResultV1,
        batch_result: LiveResearchOfficialBatchExecutionResultV2 | None = None,
    ) -> LiveResearchSearchStageReceiptV2:
        request = prepared.request
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=prepared.request_hash,
        )
        if existing is not None:
            receipt = LiveResearchSearchStageReceiptV2.model_validate(existing["receipt"])
            self._reconcile_search_provider_calls_in_timeline(
                graph.team_run,
                receipt=receipt,
            )
            return receipt

        # Recheck the complete control fence after network I/O.  A pause,
        # revoke, generation change, or Mandate expiry wins the CAS.
        self._assert_control_graph(
            run_input=graph.run_input,
            organization=graph.organization,
            team=graph.team,
            mandate=graph.mandate,
            binding=graph.binding,
            subject=graph.subject,
            allow_runtime_drain=False,
        )
        result = LiveResearchOfficialSearchExecutionResultV1.model_validate(
            result.model_dump(mode="json")
        )
        execution_request = prepared.execution_request
        (
            mandate_document_authority,
            mandate_document_authority_hash,
            mandate_cycle_authority,
            mandate_cycle_authority_hash,
        ) = self._official_authorities(graph)
        try:
            assert_official_public_document_fetch_request_v1(
                mandate_document_authority,
                authority_hash=mandate_document_authority_hash,
                host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
                purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
                fetch_count=result.source_fetch_attempt_count,
            )
        except ValueError as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_OFFICIAL_DOCUMENT_AUTHORITY_FENCE_MISMATCH",
                "official PDF result exceeded the current Mandate authority",
            ) from exc
        if mandate_cycle_authority is not None:
            try:
                assert_live_official_research_cycle_consumption_v1(
                    mandate_cycle_authority,
                    authority_hash=mandate_cycle_authority_hash,
                    round_count=1,
                    search_call_count=result.discovery_provider_call_count,
                    document_count=len(result.discovery.targets),
                    official_pdf_fetch_count=result.source_fetch_attempt_count,
                    issuer_verification_count=result.attempted_target_count,
                    source_verifier_model_request_count=0,
                )
            except ValueError as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_OFFICIAL_CYCLE_AUTHORITY_FENCE_MISMATCH",
                    "official Search result exceeded the current cycle authority",
                ) from exc
        if (
            result.organization_id != execution_request.organization_id
            or result.team_run_id != execution_request.team_run_id
            or result.query_plan_ref != execution_request.query_plan.plan_ref
            or result.query_plan_hash
            != canonical_live_research_agent_hash(execution_request.query_plan)
            or result.query_plan_artifact_ref != execution_request.query_plan_artifact_ref
            or result.query_plan_artifact_hash != execution_request.query_plan_artifact_hash
            or execution_request.official_public_document_fetch_authority
            != mandate_document_authority
            or execution_request.official_public_document_fetch_authority_hash
            != mandate_document_authority_hash
            or execution_request.official_research_cycle_authority != mandate_cycle_authority
            or execution_request.official_research_cycle_authority_hash
            != mandate_cycle_authority_hash
            or execution_request.source_fetch_authority.mandate_authority_hash
            != mandate_document_authority_hash
            or result.mandate_official_document_fetch_authority_ref
            != execution_request.source_fetch_authority.mandate_authority_ref
            or result.mandate_official_document_fetch_authority_hash
            != mandate_document_authority_hash
            or result.mandate_official_research_cycle_authority_ref
            != (
                mandate_cycle_authority.authority_ref
                if mandate_cycle_authority is not None
                else None
            )
            or result.mandate_official_research_cycle_authority_hash != mandate_cycle_authority_hash
            or result.source_fetch_authority_ref
            != execution_request.source_fetch_authority.authority_ref
            or result.source_fetch_authority_hash
            != execution_request.source_fetch_authority.authority_hash
            or result.frozen_regions != execution_request.allowed_regions
            or result.candidate_region_scope_status != "UNKNOWN"
            or result.candidate_identity_status != "UNVERIFIED"
            or result.qualification_grant_count != 0
            or result.journey_write_count != 0
            or result.provider_send_count != 0
            or result.customer_side_effect_count != 0
        ):
            _fail(
                "LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_SCOPE_MISMATCH",
                "official Search result crossed its prepared Agent/Mandate scope",
            )
        exact_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
            idempotency_key=f"{request.idempotency_key}:exact-preparation",
        )
        if exact_record is None:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PREPARATION_LEDGER_INVALID",
                "official Search CAS requires its durable preparation",
            )
        exact_entry = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(
            exact_record["receipt"]
        )
        if (
            exact_entry.preparation_ref != prepared.exact_search_preparation_ref
            or exact_entry.preparation_receipt_hash != prepared.exact_search_preparation_hash
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PREPARATION_LEDGER_INVALID",
                "official Search preparation changed during network I/O",
            )
        admission_key = f"{request.idempotency_key}:official-execution-admission"
        admission_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
            idempotency_key=admission_key,
        )
        if admission_record is None:
            _fail(
                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_MISSING",
                "official Search CAS requires its pre-I/O execution admission",
            )
        persisted_admission = LiveResearchOfficialExecutionAdmissionV1.model_validate(
            admission_record["receipt"]
        )
        if (
            persisted_admission != prepared.execution_admission
            or not persisted_admission.admitted
            or persisted_admission.exact_search_preparation_ref != exact_entry.preparation_ref
            or persisted_admission.exact_search_preparation_hash
            != exact_entry.preparation_receipt_hash
            or persisted_admission.query_plan_ref != result.query_plan_ref
            or persisted_admission.query_plan_hash != result.query_plan_hash
            or persisted_admission.query_plan_artifact_ref != result.query_plan_artifact_ref
            or persisted_admission.query_plan_artifact_hash != result.query_plan_artifact_hash
            or persisted_admission.variant_id != result.variant_id
            or persisted_admission.frozen_regions != result.frozen_regions
            or persisted_admission.mandate_official_document_fetch_authority_ref
            != result.mandate_official_document_fetch_authority_ref
            or persisted_admission.mandate_official_document_fetch_authority_hash
            != mandate_document_authority_hash
            or persisted_admission.mandate_official_research_cycle_authority_ref
            != result.mandate_official_research_cycle_authority_ref
            or persisted_admission.mandate_official_research_cycle_authority_hash
            != mandate_cycle_authority_hash
            or persisted_admission.source_fetch_authority_ref != result.source_fetch_authority_ref
            or persisted_admission.source_fetch_authority_hash != result.source_fetch_authority_hash
            or result.discovery_provider_call_count > persisted_admission.search_provider_call_limit
            or result.source_fetch_attempt_count > persisted_admission.source_fetch_attempt_limit
        ):
            _fail(
                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_DRIFTED",
                "official Search result exceeded its durable pre-I/O admission",
            )

        attempt_key = f"{request.idempotency_key}:official-execution-attempt"
        attempt_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            idempotency_key=attempt_key,
        )
        if attempt_record is None:
            _fail(
                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_MISSING",
                "official Search CAS requires its irreversible pre-I/O claim",
            )
        persisted_attempt = _LiveResearchOfficialExecutionAttemptV1.model_validate(
            attempt_record["receipt"]
        )
        if (
            persisted_attempt != prepared.execution_attempt
            or persisted_attempt.execution_admission_ref != persisted_admission.admission_ref
            or persisted_attempt.execution_admission_hash != persisted_admission.admission_hash
            or persisted_attempt.execution_request_hash != canonical_payload_hash(execution_request)
            or result.research_provider_call_count > persisted_attempt.network_operation_limit
        ):
            _fail(
                "LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPT_DRIFTED",
                "official Search result crossed its one-shot pre-I/O claim",
            )

        if batch_result is not None:
            if self._official_batch_executor is None:
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_BATCH_EXECUTOR_MISSING",
                    "a V2 batch result arrived without its registered executor",
                )
            try:
                batch_result = LiveResearchOfficialBatchExecutionResultV2.model_validate(
                    batch_result.model_dump(mode="python")
                )
                assert_live_research_official_batch_legacy_projection_v2(
                    legacy_result=result,
                    batch_result=batch_result,
                )
            except ValueError as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_OFFICIAL_BATCH_RESULT_INVALID",
                    "V2 official batch or its legacy projection is invalid",
                ) from exc
            batch_request = batch_result.request
            expected_fetch_limit = persisted_attempt.source_fetch_attempt_limit
            if (
                batch_request.organization_id != execution_request.organization_id
                or batch_request.team_run_id != execution_request.team_run_id
                or batch_request.query_plan_ref != execution_request.query_plan.plan_ref
                or batch_request.query_plan_hash
                != canonical_live_research_agent_hash(execution_request.query_plan)
                or batch_request.query_plan_artifact_ref
                != execution_request.query_plan_artifact_ref
                or batch_request.query_plan_artifact_hash
                != execution_request.query_plan_artifact_hash
                or batch_request.variant_id != result.variant_id
                or batch_request.allowed_regions != execution_request.allowed_regions
                or batch_request.discovery_request.date_from != execution_request.date_from
                or batch_request.discovery_request.date_to != execution_request.date_to
                or batch_request.discovery_document_limit != 10
                or batch_request.max_issuer_verifications != expected_fetch_limit
                or batch_request.max_source_fetches != expected_fetch_limit
                or batch_request.source_fetch_authority_ref
                != execution_request.source_fetch_authority.authority_ref
                or batch_request.source_fetch_authority_hash
                != execution_request.source_fetch_authority.authority_hash
                or batch_request.official_research_cycle_authority != mandate_cycle_authority
                or batch_request.official_research_cycle_authority_ref
                != (
                    mandate_cycle_authority.authority_ref
                    if mandate_cycle_authority is not None
                    else None
                )
                or batch_request.official_research_cycle_authority_hash
                != mandate_cycle_authority_hash
                or batch_result.discovery_provider_call_count
                > persisted_attempt.search_provider_call_limit
                or batch_result.source_fetch_provider_call_count
                > persisted_attempt.source_fetch_attempt_limit
                or batch_result.research_provider_call_count
                > persisted_attempt.network_operation_limit
                or tuple(item.candidate_ref for item in batch_result.discovery_result.targets)
                != tuple(item.candidate_ref for item in result.discovery.targets)
            ):
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_BATCH_RESULT_SCOPE_MISMATCH",
                    "V2 official batch crossed its Agent, Mandate, or pre-I/O claim",
                )
        elif self._official_batch_executor is not None:
            _fail(
                "LIVE_RESEARCH_OFFICIAL_BATCH_RESULT_MISSING",
                "production V2 official execution returned no batch ledger",
            )

        result_key = f"{request.idempotency_key}:official-search-result"
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
            idempotency_key=result_key,
            request_hash=canonical_payload_hash(execution_request),
            request=execution_request.model_dump(mode="json"),
            receipt=result.model_dump(mode="json"),
        )
        if batch_result is not None:
            batch_key = f"{request.idempotency_key}:official-batch-result-v2"
            _append_v2_ledger_record(
                graph.team_run,
                usage_key=LIVE_RESEARCH_OFFICIAL_BATCH_RESULTS_USAGE_KEY_V2,
                idempotency_key=batch_key,
                request_hash=batch_result.request_hash,
                request=batch_result.request.model_dump(mode="json"),
                receipt=batch_result.model_dump(mode="json"),
            )
            if mandate_cycle_authority is not None:
                self._commit_initial_round_batch(graph, batch_result=batch_result)
        evidence = result.official_evidence
        if evidence is not None:
            index = evidence.evidence_index
            search_run_refs = (index.search_run_ref,)
            candidate_refs = (index.candidate_observation_ref,)
            evidence_index_refs = (index.evidence_index_ref,)
            assert result.selected_target is not None
            locator_digest = result.selected_target.source_locator_hash.removeprefix("sha256:")[:32]
            source_locator_refs = (f"source-locator:{locator_digest}",)
            reason_codes = (
                "OFFICIAL_DISCLOSURE_EVIDENCE_FETCHED",
                "FETCH_VERIFIED_EVIDENCE_INDEX_RECORDED",
                "CANDIDATE_REGION_SCOPE_UNKNOWN",
                "QUALIFICATION_REMAINS_UNVERIFIED",
            )
        else:
            search_run_uuid = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"showra:official-search-run:{result.result_hash}",
            )
            search_run_refs = (f"search-run:{search_run_uuid}",)
            candidate_refs = ()
            evidence_index_refs = ()
            source_locator_refs = ()
            reason_codes = (
                "OFFICIAL_DISCLOSURE_SEARCH_COMPLETED_NO_EVIDENCE",
                "CANDIDATE_REGION_SCOPE_UNKNOWN",
                "QUALIFICATION_REMAINS_UNVERIFIED",
            )
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:32]
        receipt = LiveResearchSearchStageReceiptV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            search_stage_receipt_ref=f"search-stage-receipt:{digest}",
            admitted=True,
            exact_operation_stage_recorded=True,
            exact_search_preparation_ref=prepared.exact_search_preparation_ref,
            exact_search_preparation_hash=prepared.exact_search_preparation_hash,
            official_execution_admission_ref=persisted_admission.admission_ref,
            official_execution_admission_hash=persisted_admission.admission_hash,
            research_provider_call_count=result.research_provider_call_count,
            discovery_provider_call_count=result.discovery_provider_call_count,
            source_fetch_attempt_count=result.source_fetch_attempt_count,
            source_fetch_verified_document_count=(result.source_fetch_verified_document_count),
            selected_target_rank=result.selected_target_rank,
            candidate_region_scope_status="UNKNOWN",
            candidate_identity_status="UNVERIFIED",
            search_run_refs=search_run_refs,
            candidate_observation_refs=candidate_refs,
            source_locator_refs=source_locator_refs,
            evidence_index_preparation_refs=evidence_index_refs,
            reason_codes=reason_codes,
        )
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=prepared.request_hash,
            request=request.model_dump(mode="json"),
            receipt=receipt.model_dump(mode="json"),
        )
        self._reconcile_search_provider_calls_in_timeline(
            graph.team_run,
            receipt=receipt,
        )
        return receipt

    @transaction.atomic
    def _commit_doubao_search_stage(
        self,
        prepared: _PreparedDoubaoSearchV1,
        result: LiveResearchDoubaoSearchExecutionResultV1,
        evidence_bundles: list[PilotOfficialEvidenceBundleV1] | None = None,
    ) -> LiveResearchSearchStageReceiptV2:
        request = prepared.request
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=prepared.request_hash,
        )
        if existing is not None:
            receipt = LiveResearchSearchStageReceiptV2.model_validate(existing["receipt"])
            self._reconcile_search_provider_calls_in_timeline(
                graph.team_run,
                receipt=receipt,
            )
            return receipt

        # 网络 I/O 后重验完整控制 fence；pause/revoke/generation/到期必须赢得 CAS。
        self._assert_control_graph(
            run_input=graph.run_input,
            organization=graph.organization,
            team=graph.team,
            mandate=graph.mandate,
            binding=graph.binding,
            subject=graph.subject,
            allow_runtime_drain=False,
        )
        # Doubao batch 内嵌 StrictProviderDTO（strict=True）嵌套，JSON 往返会把
        # datetime/tuple 降级为 str/list 而无法再 strict 校验；改用 python 往返以
        # 保留原始类型后重验，防注入调用方绕过冻结的 Agent variant。
        result = LiveResearchDoubaoSearchExecutionResultV1.model_validate(
            result.model_dump(mode="python")
        )
        execution_request = prepared.execution_request
        if (
            result.organization_id != execution_request.organization_id
            or result.team_run_id != execution_request.team_run_id
            or result.query_plan_ref != execution_request.query_plan.plan_ref
            or result.query_plan_hash
            != canonical_live_research_agent_hash(execution_request.query_plan)
            or result.query_plan_artifact_ref != execution_request.query_plan_artifact_ref
            or result.query_plan_artifact_hash != execution_request.query_plan_artifact_hash
            or result.variant_id != execution_request.variant_id
            or result.frozen_regions != execution_request.allowed_regions
            or result.source_id != execution_request.source_id
            or result.network_policy_hash != execution_request.network_policy_hash
            or result.candidate_region_scope_status != "UNKNOWN"
            or result.candidate_identity_status != "UNVERIFIED"
            or result.source_fetch_attempt_count != 0
            or result.qualification_grant_count != 0
            or result.journey_write_count != 0
            or result.provider_send_count != 0
            or result.customer_side_effect_count != 0
        ):
            _fail(
                "LIVE_RESEARCH_DOUBAO_SEARCH_RESULT_SCOPE_MISMATCH",
                "whole-web Search result crossed its prepared Agent/Mandate scope",
            )
        exact_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
            idempotency_key=f"{request.idempotency_key}:exact-preparation",
        )
        if exact_record is None:
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PREPARATION_LEDGER_INVALID",
                "whole-web Search CAS requires its durable preparation",
            )
        exact_entry = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(
            exact_record["receipt"]
        )
        if (
            exact_entry.preparation_ref != prepared.exact_search_preparation_ref
            or exact_entry.preparation_receipt_hash != prepared.exact_search_preparation_hash
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PREPARATION_LEDGER_INVALID",
                "whole-web Search preparation changed during network I/O",
            )
        admission_key = f"{request.idempotency_key}:doubao-execution-admission"
        admission_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
            idempotency_key=admission_key,
        )
        if admission_record is None:
            _fail(
                "LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_MISSING",
                "whole-web Search CAS requires its pre-I/O execution admission",
            )
        persisted_admission = LiveResearchDoubaoExecutionAdmissionV1.model_validate(
            admission_record["receipt"]
        )
        if (
            persisted_admission != prepared.execution_admission
            or not persisted_admission.admitted
            or persisted_admission.exact_search_preparation_ref != exact_entry.preparation_ref
            or persisted_admission.exact_search_preparation_hash
            != exact_entry.preparation_receipt_hash
            or persisted_admission.query_plan_ref != result.query_plan_ref
            or persisted_admission.query_plan_hash != result.query_plan_hash
            or persisted_admission.query_plan_artifact_ref != result.query_plan_artifact_ref
            or persisted_admission.query_plan_artifact_hash != result.query_plan_artifact_hash
            or persisted_admission.variant_id != result.variant_id
            or persisted_admission.frozen_regions != result.frozen_regions
            or result.discovery_provider_call_count > persisted_admission.search_provider_call_limit
        ):
            _fail(
                "LIVE_RESEARCH_DOUBAO_EXECUTION_ADMISSION_DRIFTED",
                "whole-web Search result exceeded its durable pre-I/O admission",
            )
        attempt_key = f"{request.idempotency_key}:doubao-execution-attempt"
        attempt_record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            idempotency_key=attempt_key,
        )
        if attempt_record is None:
            _fail(
                "LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPT_MISSING",
                "whole-web Search CAS requires its irreversible pre-I/O claim",
            )
        persisted_attempt = _LiveResearchDoubaoExecutionAttemptV1.model_validate(
            attempt_record["receipt"]
        )
        if (
            persisted_attempt != prepared.execution_attempt
            or persisted_attempt.execution_admission_ref != persisted_admission.admission_ref
            or persisted_attempt.execution_admission_hash != persisted_admission.admission_hash
            or persisted_attempt.execution_request_hash != canonical_payload_hash(execution_request)
            or result.research_provider_call_count > persisted_attempt.network_operation_limit
        ):
            _fail(
                "LIVE_RESEARCH_DOUBAO_EXECUTION_ATTEMPT_DRIFTED",
                "whole-web Search result crossed its one-shot pre-I/O claim",
            )

        result_key = f"{request.idempotency_key}:doubao-search-result"
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_DOUBAO_SEARCH_RESULTS_USAGE_KEY_V1,
            idempotency_key=result_key,
            request_hash=canonical_payload_hash(execution_request),
            request=execution_request.model_dump(mode="json"),
            receipt=result.model_dump(mode="json"),
        )
        candidate_refs = tuple(item.candidate_ref for item in result.discovery.candidates)
        search_run_uuid = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"showra:doubao-whole-web-search-run:{result.result_hash}",
        )
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:32]
        evidence_bundles_tuple = tuple(evidence_bundles or ())
        evidence_index_refs = tuple(
            bundle.evidence_index.evidence_index_ref for bundle in evidence_bundles_tuple
        )
        verified_bundle_count = sum(
            1
            for bundle in evidence_bundles_tuple
            if bundle.evidence_index.reason_codes
            == ("PILOT_FETCH_VERIFIED_OFFICIAL_EVIDENCE_READY",)
        )
        evidence_search_run_refs = tuple(
            dict.fromkeys(bundle.evidence_index.search_run_ref for bundle in evidence_bundles_tuple)
        )
        evidence_candidate_refs = tuple(
            dict.fromkeys(
                bundle.evidence_index.candidate_observation_ref for bundle in evidence_bundles_tuple
            )
        )
        receipt = LiveResearchSearchStageReceiptV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            search_stage_receipt_ref=f"search-stage-receipt:{digest}",
            admitted=True,
            exact_operation_stage_recorded=True,
            exact_search_preparation_ref=prepared.exact_search_preparation_ref,
            exact_search_preparation_hash=prepared.exact_search_preparation_hash,
            official_execution_admission_ref=None,
            official_execution_admission_hash=None,
            research_provider_call_count=(
                result.discovery_provider_call_count + len(evidence_index_refs)
            ),
            discovery_provider_call_count=result.discovery_provider_call_count,
            source_fetch_attempt_count=len(evidence_index_refs),
            source_fetch_verified_document_count=verified_bundle_count,
            selected_target_rank=None,
            candidate_region_scope_status="UNKNOWN",
            candidate_identity_status="UNVERIFIED",
            search_run_refs=(f"search-run:{search_run_uuid}", *evidence_search_run_refs),
            candidate_observation_refs=(*candidate_refs, *evidence_candidate_refs),
            source_locator_refs=(),
            evidence_index_preparation_refs=evidence_index_refs,
            reason_codes=(
                "DOUBAO_WHOLE_WEB_DISCOVERY_COMPLETED",
                "CANDIDATE_REGION_SCOPE_UNKNOWN",
                "QUALIFICATION_REMAINS_UNVERIFIED",
            ),
        )
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=request.idempotency_key,
            request_hash=prepared.request_hash,
            request=request.model_dump(mode="json"),
            receipt=receipt.model_dump(mode="json"),
        )
        if evidence_bundles:
            usage = dict(graph.team_run.usage)
            usage[LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1] = [
                bundle.model_dump(mode="json") for bundle in evidence_bundles
            ]
            graph.team_run.usage = usage
            graph.team_run.save(update_fields=["usage", "updated_at"])
        self._reconcile_search_provider_calls_in_timeline(
            graph.team_run,
            receipt=receipt,
        )
        return receipt

    async def record_role_disposition(
        self,
        request: LiveResearchRoleDispositionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        return await sync_to_async(self._record_role_disposition, thread_sensitive=True)(request)

    @transaction.atomic
    def _record_role_disposition(
        self,
        request: LiveResearchRoleDispositionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        graph = self._load_graph_for_request(request.organization_id, request.team_run_id)
        work_item, directive = self._assert_role_request(graph, request)
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        existing = _entry_for_idempotency_key(
            graph.team_run,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            return existing
        self._assert_role_prefix(graph, request.role_ordinal)
        standard_expected_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=request.role_ordinal,
            action=request.disposition.value.lower(),
        )
        matches_admission = (
            request.idempotency_key == standard_expected_key
            and directive.disposition == request.disposition
            and directive.reason_codes == request.reason_codes
            and directive.wake_event_type == request.wake_event_type
        )
        matches_source_bridge = False
        matches_source_search_defer = False
        if (
            request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
            and directive.disposition == LiveResearchRoleDispositionV1.RUN
            and request.disposition == LiveResearchRoleDispositionV1.DEFER
        ):
            expected_search_defer = _source_verifier_dynamic_defer_from_search_ledger(
                graph.team_run,
                run_input=graph.run_input,
                role_ordinal=request.role_ordinal,
            )
            matches_source_search_defer = bool(
                expected_search_defer is not None
                and request.idempotency_key == expected_search_defer.idempotency_key
                and request.reason_codes == expected_search_defer.reason_codes
                and request.wake_event_type == expected_search_defer.wake_event_type
                and work_item.status == TeamWorkItemStatus.QUEUED
                and work_item.attempt_count == 0
            )
            run_base_key = _role_idempotency_key(
                graph.run_input,
                role_ordinal=request.role_ordinal,
                action="run",
            )
            bridge_record = _v2_ledger_record(
                graph.team_run,
                usage_key=LIVE_RESEARCH_AGENT_INPUTS_USAGE_KEY_V2,
                idempotency_key=f"{run_base_key}:load-source-verifier-bridge",
            )
            if bridge_record is not None:
                execution_input = LiveResearchAgentExecutionInputV2.model_validate(
                    bridge_record["receipt"]
                )
                bridge = execution_input.source_verifier_bridge
                matches_source_bridge = bool(
                    bridge is not None
                    and bridge.decision == "DEFER"
                    and request.idempotency_key == f"{run_base_key}:defer-source-verifier-bridge"
                    and request.reason_codes == bridge.reason_codes
                    and request.wake_event_type == bridge.wake_event_type
                    and work_item.status == TeamWorkItemStatus.QUEUED
                    and work_item.attempt_count == 0
                )
        if not matches_admission and not matches_source_bridge and not matches_source_search_defer:
            _fail(
                "LIVE_RESEARCH_ROLE_DISPOSITION_SCOPE_MISMATCH",
                "recorded disposition did not match deterministic admission",
            )
        entry = LiveResearchRoleTimelineEntryV1(
            role=request.role,
            work_item_ref=request.work_item_ref,
            disposition=request.disposition,
            started_ordinal=(request.role_ordinal * 2) - 1,
            completed_ordinal=request.role_ordinal * 2,
            business_decision=(
                LiveResearchBusinessDecisionV1.DEFER
                if request.disposition == LiveResearchRoleDispositionV1.DEFER
                else LiveResearchBusinessDecisionV1.BLOCK
            ),
            reason_codes=request.reason_codes,
            wake_event_type=request.wake_event_type,
            model_request_count=0,
        )
        self._append_timeline_entry(
            graph.team_run,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            entry=entry,
        )
        work_item.status = TeamWorkItemStatus.SKIPPED
        work_item.attempt_count = 0
        work_item.output_artifact_ids = []
        work_item.error_code = request.reason_codes[0]
        work_item.save(
            update_fields=[
                "status",
                "attempt_count",
                "output_artifact_ids",
                "error_code",
                "updated_at",
            ]
        )
        return entry

    async def finalize_run(
        self,
        result: LiveResearchTeamRunResultV1,
    ) -> LiveResearchTeamRunResultV1:
        return await sync_to_async(self._finalize_run, thread_sensitive=True)(result)

    async def complete_exact_preparation(
        self,
        request: LiveResearchExactPreparationCompletionRequestV3,
    ) -> LiveResearchTeamRunResultV1:
        return await sync_to_async(
            self._complete_exact_preparation,
            thread_sensitive=True,
        )(request)

    async def terminalize_run(
        self,
        request: LiveResearchTeamTerminalRequestV2,
    ) -> LiveResearchTeamTerminalReceiptV2:
        return await sync_to_async(self._terminalize_run, thread_sensitive=True)(request)

    @transaction.atomic
    def _complete_exact_preparation(
        self,
        request: LiveResearchExactPreparationCompletionRequestV3,
    ) -> LiveResearchTeamRunResultV1:
        run_input = request.run_input
        graph = self._load_graph_for_request(
            run_input.organization_id,
            run_input.team_run_id,
            allow_terminal=True,
        )
        expected_key = f"{_execution_lane_idempotency_key(run_input)}:complete-exact-preparation"
        if request.idempotency_key != expected_key:
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_COMPLETION_IDEMPOTENCY_INVALID",
                "preparation-only completion key drifted",
            )
        request_hash = _canonical_hash(request.model_dump(mode="json"))
        existing = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_EXACT_PREPARATION_COMPLETION_USAGE_KEY_V3,
            idempotency_key=expected_key,
            request_hash=request_hash,
        )
        if existing is not None:
            result = LiveResearchTeamRunResultV1.model_validate(existing["receipt"])
            persisted = graph.team_run.usage.get(LIVE_RESEARCH_RESULT_USAGE_KEY_V1)
            if (
                result.organization_id != run_input.organization_id
                or result.team_run_id != run_input.team_run_id
                or persisted != result.model_dump(mode="json")
                or graph.team_run.status != TeamRunStatus.COMPLETED
                or graph.team_run.outcome != TeamRunOutcome.NOOP
            ):
                _fail(
                    "LIVE_RESEARCH_EXACT_PREPARATION_COMPLETION_LEDGER_INVALID",
                    "completed preparation-only TeamRun drifted",
                )
            return result

        lane = self._execution_lane_receipt(graph)
        if (
            lane.execution_lane is not LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY
            or lane.lane_receipt_ref != request.lane_receipt_ref
            or lane.lane_receipt_hash != request.lane_receipt_hash
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_LANE_MISMATCH",
                "completion was not authorized by the durable preparation-only lane",
            )

        search_rows = graph.team_run.usage.get(LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2, [])
        if not isinstance(search_rows, list):
            _fail(
                "LIVE_RESEARCH_SEARCH_STAGE_LEDGER_INVALID",
                "preparation completion requires a valid Search-stage ledger",
            )
        matching_search = tuple(
            row
            for row in search_rows
            if isinstance(row, dict)
            and isinstance(row.get("receipt"), dict)
            and row["receipt"].get("search_stage_receipt_ref") == request.search_stage_receipt_ref
        )
        if len(matching_search) != 1:
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_SEARCH_RECEIPT_NOT_UNIQUE",
                "completion must select exactly one durable Search-stage receipt",
            )
        search_receipt = LiveResearchSearchStageReceiptV2.model_validate(
            matching_search[0]["receipt"]
        )
        if (
            search_receipt.organization_id != run_input.organization_id
            or search_receipt.team_run_id != run_input.team_run_id
            or search_receipt.admitted
            or not search_receipt.exact_operation_stage_recorded
            or search_receipt.exact_search_preparation_ref != request.exact_search_preparation_ref
            or search_receipt.exact_search_preparation_hash != request.exact_search_preparation_hash
            or search_receipt.research_provider_call_count != 0
            or search_receipt.discovery_provider_call_count != 0
            or search_receipt.source_fetch_attempt_count != 0
            or search_receipt.source_fetch_verified_document_count != 0
            or search_receipt.search_run_refs
            or search_receipt.candidate_observation_refs
            or search_receipt.source_locator_refs
            or search_receipt.evidence_index_preparation_refs
            or "EXACT_SEARCH_PREPARATION_ONLY_PREPARED" not in search_receipt.reason_codes
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_SEARCH_RECEIPT_INVALID",
                "Search-stage receipt is not a zero-I/O preparation terminal",
            )

        preparation_rows = graph.team_run.usage.get(
            LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
            [],
        )
        if not isinstance(preparation_rows, list):
            _fail(
                "LIVE_RESEARCH_EXACT_SEARCH_PREPARATION_LEDGER_INVALID",
                "preparation ledger is not a list",
            )
        matching_preparations = tuple(
            row
            for row in preparation_rows
            if isinstance(row, dict)
            and isinstance(row.get("receipt"), dict)
            and row["receipt"].get("preparation_ref") == request.exact_search_preparation_ref
            and row["receipt"].get("preparation_receipt_hash")
            == request.exact_search_preparation_hash
        )
        if len(matching_preparations) != 1:
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_RECEIPT_NOT_UNIQUE",
                "completion must select one exact PREPARED receipt",
            )
        preparation = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(
            matching_preparations[0]["receipt"]
        )
        if (
            preparation.organization_id != run_input.organization_id
            or preparation.team_run_id != run_input.team_run_id
            or preparation.preparation_receipt.status is not ExactSearchPreparationStatusV1.PREPARED
            or preparation.preparation_receipt.provider_call_count != 0
            or preparation.preparation_receipt.source_fetch_count != 0
            or preparation.preparation_receipt.provider_send_count != 0
            or preparation.preparation_receipt.customer_side_effect_count != 0
            or preparation.preparation_receipt.external_write_count != 0
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_RECEIPT_INVALID",
                "completion receipt is not the exact zero-I/O PREPARED record",
            )

        forbidden_usage_keys = (
            LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
            LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
            LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
            LIVE_RESEARCH_OFFICIAL_BATCH_RESULTS_USAGE_KEY_V2,
            LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2,
            LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2,
            LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2,
        )
        if any(graph.team_run.usage.get(key) for key in forbidden_usage_keys):
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_NETWORK_LEDGER_PRESENT",
                "preparation-only TeamRun contains an execution or Provider ledger",
            )
        if not _exact_preparation_provider_rows_absent(
            organization_id=graph.organization.id,
            mandate_id=graph.mandate.id,
            team_run_id=graph.team_run.id,
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_PROVIDER_ROWS_PRESENT",
                "preparation-only Mandate already owns Search or SourceFetch rows",
            )

        admission = _admission_from_usage(graph.team_run)
        persisted_prefix = _timeline_entries(graph.team_run)
        if persisted_prefix != request.completed_prefix or len(persisted_prefix) != 5:
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_TIMELINE_PREFIX_MISMATCH",
                "completion requires the exact persisted five-role prefix",
            )
        if tuple(entry.role for entry in persisted_prefix) != LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[
            :5
        ] or any(
            entry.disposition is not LiveResearchRoleDispositionV1.RUN
            or entry.model_request_count != 1
            or entry.research_provider_call_count != 0
            for entry in persisted_prefix
        ):
            _fail(
                "LIVE_RESEARCH_EXACT_PREPARATION_TIMELINE_PREFIX_INVALID",
                "preparation prefix must contain five applied proposal Agents "
                "and zero Provider calls",
            )

        suffix: list[LiveResearchRoleTimelineEntryV1] = []
        work_items = {item.id: item for item in graph.work_items}
        for role_ordinal, item_ref in enumerate(run_input.role_work_items[5:], start=6):
            item_id = _uuid_ref(
                item_ref.work_item_ref,
                prefix="team-work-item",
                field="work_item_ref",
            )
            work_item = work_items[item_id]
            if work_item.status != TeamWorkItemStatus.QUEUED or work_item.attempt_count != 0:
                _fail(
                    "LIVE_RESEARCH_EXACT_PREPARATION_WORK_ITEM_STATE_INVALID",
                    "unexecuted preparation suffix WorkItem changed state",
                )
            entry = LiveResearchRoleTimelineEntryV1(
                role=item_ref.role,
                work_item_ref=item_ref.work_item_ref,
                disposition=LiveResearchRoleDispositionV1.DEFER,
                started_ordinal=(role_ordinal * 2) - 1,
                completed_ordinal=role_ordinal * 2,
                business_decision=LiveResearchBusinessDecisionV1.DEFER,
                reason_codes=("EXACT_PREPARATION_ONLY_HANDOFF_REQUIRED",),
                wake_event_type="EXACT_PREPARATION_HANDOFF_READY",
                model_request_count=0,
            )
            disposition_request = LiveResearchRoleDispositionRequestV1(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                role=item_ref.role,
                work_item_ref=item_ref.work_item_ref,
                role_ordinal=role_ordinal,
                disposition=LiveResearchRoleDispositionV1.DEFER,
                reason_codes=entry.reason_codes,
                wake_event_type=entry.wake_event_type,
                idempotency_key=(f"{expected_key}:defer-role-{role_ordinal}"),
            )
            self._append_timeline_entry(
                graph.team_run,
                idempotency_key=disposition_request.idempotency_key,
                request_hash=_canonical_hash(disposition_request.model_dump(mode="json")),
                request=disposition_request.model_dump(mode="json"),
                entry=entry,
            )
            work_item.status = TeamWorkItemStatus.SKIPPED
            work_item.attempt_count = 0
            work_item.output_artifact_ids = []
            work_item.error_code = entry.reason_codes[0]
            work_item.save(
                update_fields=[
                    "status",
                    "attempt_count",
                    "output_artifact_ids",
                    "error_code",
                    "updated_at",
                ]
            )
            suffix.append(entry)

        entries = (*persisted_prefix, *suffix)
        timeline = LiveResearchTeamTimelineV1(
            entries=entries,
            model_request_count=sum(entry.model_request_count for entry in entries),
            research_provider_call_count=0,
        )
        result = LiveResearchTeamRunResultV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            admission=admission,
            timeline=timeline,
            outcome=LiveResearchTeamOutcomeV1.NOOP,
            reason_codes=("EXACT_SEARCH_PREPARATION_ONLY_COMPLETED",),
        )
        _append_v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_EXACT_PREPARATION_COMPLETION_USAGE_KEY_V3,
            idempotency_key=expected_key,
            request_hash=request_hash,
            request=request.model_dump(mode="json"),
            receipt=result.model_dump(mode="json"),
        )
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_RESULT_USAGE_KEY_V1] = result.model_dump(mode="json")
        graph.team_run.usage = usage
        graph.team_run.status = TeamRunStatus.COMPLETED
        graph.team_run.outcome = TeamRunOutcome.NOOP
        graph.team_run.error_code = ""
        graph.team_run.completed_at = timezone.now()
        graph.team_run.result_refs = [
            f"live-research-team-result:{graph.team_run.id}",
            lane.lane_receipt_ref,
            preparation.preparation_ref,
            *(entry.artifact_ref for entry in persisted_prefix if entry.artifact_ref is not None),
            *(
                entry.application_ref
                for entry in persisted_prefix
                if entry.application_ref is not None
            ),
        ]
        graph.team_run.save(
            update_fields=[
                "usage",
                "status",
                "outcome",
                "error_code",
                "completed_at",
                "result_refs",
                "updated_at",
            ]
        )
        graph.binding.last_heartbeat_at = graph.team_run.completed_at
        graph.binding.save(update_fields=["last_heartbeat_at", "updated_at"])
        return result

    @transaction.atomic
    def _terminalize_run(
        self,
        request: LiveResearchTeamTerminalRequestV2,
    ) -> LiveResearchTeamTerminalReceiptV2:
        run_input = request.run_input
        organization_id = _uuid_ref(
            run_input.organization_id,
            prefix="organization",
            field="organization_id",
        )
        team_id = _uuid_ref(
            run_input.team_id,
            prefix="company-growth-team",
            field="team_id",
        )
        binding_id = _uuid_ref(
            run_input.runtime_binding_id,
            prefix="runtime-binding",
            field="runtime_binding_id",
        )
        mandate_id = _uuid_ref(
            run_input.mandate_ref,
            prefix="growth-mandate",
            field="mandate_ref",
        )
        run_id = _uuid_ref(run_input.team_run_id, prefix="team-run", field="team_run_id")
        try:
            binding = TeamRuntimeBinding.objects.select_for_update().get(pk=binding_id)
        except TeamRuntimeBinding.DoesNotExist as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_TERMINAL_SCOPE_NOT_FOUND",
                "runtime binding for terminalization was not found",
            ) from exc
        if (
            binding.organization_id != organization_id
            or binding.team_id != team_id
            or binding.mandate_id != mandate_id
            or binding.mandate_version != run_input.mandate_version
            or binding.activation_epoch != run_input.activation_epoch
            or binding.generation != run_input.binding_generation
            or binding.execution_mode != ExecutionMode.LIVE
            or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
            or binding.simulation
            or binding.scenario_id is not None
        ):
            _fail(
                "LIVE_RESEARCH_TERMINAL_FENCE_MISMATCH",
                "terminalization crossed the tenant, binding, epoch, or generation fence",
            )

        team_run = TeamRun.objects.select_for_update().filter(pk=run_id).first()
        if team_run is None:
            return LiveResearchTeamTerminalReceiptV2(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                persisted_team_run=False,
                final_status=request.requested_status.value,
                terminal_work_item_count=0,
                newly_terminalized=False,
                error_code=request.error_code,
            )
        try:
            persisted_input = LiveResearchTeamRunInputV1.model_validate(team_run.usage["run_input"])
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_TERMINAL_LEDGER_INVALID",
                "TeamRun immutable input is absent or invalid",
            ) from exc
        if (
            _run_input_without_product_truth(persisted_input)
            != _run_input_without_product_truth(run_input)
            or team_run.organization_id != organization_id
            or team_run.team_id != team_id
            or team_run.runtime_binding_id != binding_id
            or team_run.mandate_id != mandate_id
            or team_run.mandate_version != run_input.mandate_version
            or team_run.execution_mode != ExecutionMode.LIVE
            or team_run.simulation
            or team_run.scenario_id is not None
            or team_run.correlation_id != binding.correlation_id
            or team_run.child_workflow_id != _child_workflow_id(run_input)
        ):
            _fail(
                "LIVE_RESEARCH_TERMINAL_FENCE_MISMATCH",
                "persisted TeamRun crossed its immutable terminalization fence",
            )
        work_items = tuple(
            TeamWorkItem.objects.select_for_update().filter(team_run=team_run).order_by("priority")
        )
        expected_ids = {
            _uuid_ref(value.work_item_ref, prefix="team-work-item", field="work_item_ref")
            for value in run_input.role_work_items
        }
        expected_child_ids: set[uuid.UUID] = set()
        batch = None
        raw_initial_batch = team_run.usage.get(LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2)
        if (
            run_input.official_research_cycle_authority is not None
            and raw_initial_batch is not None
        ):
            try:
                batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                    json.dumps(raw_initial_batch)
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_TERMINAL_WORK_ITEM_FENCE_MISMATCH",
                    "cycle terminalization requires its exact initial batch",
                ) from exc
            source_parent_id = _uuid_ref(
                next(
                    item.work_item_ref
                    for item in run_input.role_work_items
                    if item.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
                ),
                prefix="team-work-item",
                field="source_verifier_parent_work_item_ref",
            )
            by_id = {item.id: item for item in work_items}
            for offset, plan in enumerate(batch.source_verifier_plans, start=1):
                child_id = _uuid_ref(
                    plan.run_input.source_verifier_work_item_ref,
                    prefix="team-work-item",
                    field="initial_source_verifier_work_item_ref",
                )
                expected_child_ids.add(child_id)
                child = by_id.get(child_id)
                if (
                    child is None
                    or child.id
                    != uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"showra:{run_input.team_run_id}:{plan.issuer_key_ref}:initial-source-verifier:v2",
                    )
                    or child.parent_work_item_id != source_parent_id
                    or child.assigned_role != AgentRole.SOURCE_VERIFIER
                    or child.work_type != "LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER"
                    or child.input_refs != [plan.issuer_key_ref, plan.evidence_index_ref]
                    or child.priority != 60 + offset
                    or child.max_attempts != 1
                    or child.prompt_version != plan.run_input.prompt_bundle_version
                    or child.model_snapshot != plan.run_input.model_bundle_version
                    or child.toolset_version != "verified-evidence-no-tools-v3"
                ):
                    _fail(
                        "LIVE_RESEARCH_TERMINAL_WORK_ITEM_FENCE_MISMATCH",
                        "initial SourceVerifier child WorkItem changed",
                    )
        if {value.id for value in work_items} != expected_ids | expected_child_ids:
            _fail(
                "LIVE_RESEARCH_TERMINAL_WORK_ITEM_FENCE_MISMATCH",
                "terminalization requires the exact canonical and planned WorkItem set",
            )

        terminal_statuses = {
            TeamRunStatus.COMPLETED,
            TeamRunStatus.CANCELLED,
            TeamRunStatus.FAILED,
            TeamRunStatus.TIMED_OUT,
        }
        newly_terminalized = team_run.status not in terminal_statuses
        if newly_terminalized:
            now = timezone.now()
            unfinished_statuses = {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.RETRY_WAIT,
            }
            for work_item in work_items:
                if work_item.status not in unfinished_statuses:
                    continue
                work_item.status = (
                    TeamWorkItemStatus.CANCELLED
                    if request.requested_status is LiveResearchTeamTerminalStatusV2.CANCELLED
                    else TeamWorkItemStatus.FAILED
                )
                work_item.error_code = request.error_code
                work_item.save(update_fields=["status", "error_code", "updated_at"])
            usage = dict(team_run.usage)
            usage[LIVE_RESEARCH_TERMINAL_USAGE_KEY_V2] = {
                "idempotency_key": request.idempotency_key,
                "requested_status": request.requested_status.value,
                "error_code": request.error_code,
            }
            team_run.usage = usage
            team_run.status = request.requested_status.value
            team_run.outcome = TeamRunOutcome.DEGRADED
            team_run.error_code = request.error_code
            team_run.completed_at = now
            team_run.save(
                update_fields=[
                    "usage",
                    "status",
                    "outcome",
                    "error_code",
                    "completed_at",
                    "updated_at",
                ]
            )
            binding.last_heartbeat_at = now
            binding.save(update_fields=["last_heartbeat_at", "updated_at"])

        if team_run.status in {
            TeamRunStatus.CANCELLED,
            TeamRunStatus.FAILED,
            TeamRunStatus.TIMED_OUT,
        }:
            error_code = team_run.error_code
            if not error_code:
                _fail(
                    "LIVE_RESEARCH_TERMINAL_LEDGER_INVALID",
                    "persisted failure terminal has no error code",
                )
        else:
            error_code = None
        terminal_work_item_count = sum(
            value.status
            in {
                TeamWorkItemStatus.SUCCEEDED,
                TeamWorkItemStatus.SKIPPED,
                TeamWorkItemStatus.FAILED,
                TeamWorkItemStatus.CANCELLED,
            }
            for value in work_items
        )
        if terminal_work_item_count != len(work_items):
            _fail(
                "LIVE_RESEARCH_TERMINAL_WORK_ITEM_STATE_INVALID",
                "terminal TeamRun retained one or more unfinished WorkItems",
            )
        return LiveResearchTeamTerminalReceiptV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            persisted_team_run=True,
            final_status=LiveResearchTeamPersistedTerminalStatusV2(team_run.status),
            terminal_work_item_count=terminal_work_item_count,
            newly_terminalized=newly_terminalized,
            error_code=error_code,
        )

    @transaction.atomic
    def _finalize_run(
        self,
        result: LiveResearchTeamRunResultV1,
    ) -> LiveResearchTeamRunResultV1:
        graph = self._load_graph_for_request(
            result.organization_id,
            result.team_run_id,
            allow_terminal=True,
        )
        persisted_result = graph.team_run.usage.get(LIVE_RESEARCH_RESULT_USAGE_KEY_V1)
        if persisted_result is not None:
            existing = LiveResearchTeamRunResultV1.model_validate(persisted_result)
            if existing != result:
                _fail("LIVE_RESEARCH_RESULT_IDEMPOTENCY_CONFLICT", "final result drifted")
            if (
                graph.run_input.official_research_cycle_authority is not None
                and not _doubao_whole_web_search_recorded(graph.team_run)
            ):
                if existing.outcome != LiveResearchTeamOutcomeV1.NOOP:
                    _fail(
                        "LIVE_RESEARCH_INITIAL_CYCLE_OUTCOME_INVALID",
                        "unverified first-round issuer proposals cannot claim business progress",
                    )
                closure = self._initial_cycle_finalization_closure(graph, result=existing)
                if graph.team_run.result_refs != self._initial_cycle_result_refs(
                    graph,
                    result=existing,
                    closure=closure,
                ):
                    _fail(
                        "LIVE_RESEARCH_INITIAL_CYCLE_RESULT_CLOSURE_DRIFTED",
                        "initial cycle result refs changed after completion",
                    )
            return existing
        admission = _admission_from_usage(graph.team_run)
        entries = _timeline_entries(graph.team_run)
        timeline = LiveResearchTeamTimelineV1(
            entries=entries,
            model_request_count=sum(value.model_request_count for value in entries),
            research_provider_call_count=sum(
                value.research_provider_call_count for value in entries
            ),
        )
        if (
            admission != result.admission
            or timeline != result.timeline
            or result.provider_send_count != 0
            or result.customer_side_effect_count != 0
            or result.external_side_effect_count != 0
        ):
            _fail("LIVE_RESEARCH_RESULT_SCOPE_MISMATCH", "final result crossed its ledger")
        if (
            graph.run_input.official_research_cycle_authority is not None
            and not _doubao_whole_web_search_recorded(graph.team_run)
            and result.outcome != LiveResearchTeamOutcomeV1.NOOP
        ):
            _fail(
                "LIVE_RESEARCH_INITIAL_CYCLE_OUTCOME_INVALID",
                "unverified first-round issuer proposals cannot claim business progress",
            )
        buyer_evidence_refs = _canonical_buyer_evidence_refs(graph.team_run)
        if result.outcome == LiveResearchTeamOutcomeV1.PROGRESSED and not buyer_evidence_refs:
            _fail(
                "LIVE_RESEARCH_PROGRESS_EVIDENCE_MISSING",
                "PROGRESSED requires canonical fetched buyer evidence in this Search lineage",
            )
        terminal_statuses = {
            TeamWorkItemStatus.SUCCEEDED,
            TeamWorkItemStatus.SKIPPED,
        }
        if len(graph.work_items) != 9 or any(
            item.status not in terminal_statuses for item in graph.work_items
        ):
            _fail("LIVE_RESEARCH_WORK_ITEMS_NOT_TERMINAL", "all nine WorkItems must be terminal")
        closure = None
        if (
            graph.run_input.official_research_cycle_authority is not None
            and not _doubao_whole_web_search_recorded(graph.team_run)
        ):
            closure = self._initial_cycle_finalization_closure(graph, result=result)
            all_items = tuple(
                TeamWorkItem.objects.select_for_update(of=("self",))
                .filter(team_run=graph.team_run)
                .order_by("priority", "id")
            )
            child_ids = {
                _uuid_ref(
                    plan.run_input.source_verifier_work_item_ref,
                    prefix="team-work-item",
                    field="initial_source_verifier_work_item_ref",
                )
                for plan in closure.batch.source_verifier_plans
            }
            canonical_ids = {item.id for item in graph.work_items}
            if {item.id for item in all_items} != canonical_ids | child_ids or any(
                item.status not in {TeamWorkItemStatus.SUCCEEDED, TeamWorkItemStatus.FAILED}
                for item in all_items
                if item.id in child_ids
            ):
                _fail(
                    "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_WORK_ITEMS_NOT_TERMINAL",
                    "every planned initial verifier child must be terminal",
                )
        doubao_continuation = None
        if (
            graph.run_input.official_research_cycle_authority is not None
            and _doubao_whole_web_search_recorded(graph.team_run)
        ):
            doubao_continuation = _doubao_continuation_decision(
                graph.team_run,
                cycle_authority=graph.run_input.official_research_cycle_authority,
            )
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_RESULT_USAGE_KEY_V1] = result.model_dump(mode="json")
        if closure is not None:
            usage[LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2] = closure.snapshot.model_dump(
                mode="json"
            )
            usage[LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2] = closure.decision.model_dump(
                mode="json"
            )
        if doubao_continuation is not None:
            usage[LIVE_RESEARCH_DOUBAO_CONTINUATION_USAGE_KEY_V1] = doubao_continuation
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        if closure is not None and closure.intent is not None:
            record_live_research_round_scheduling_intent_v2(
                graph.team_run,
                closure.intent,
            )
        graph.team_run.status = TeamRunStatus.COMPLETED
        graph.team_run.outcome = {
            LiveResearchTeamOutcomeV1.PROGRESSED: TeamRunOutcome.PROGRESSED,
            LiveResearchTeamOutcomeV1.BLOCKED: TeamRunOutcome.BLOCKED,
            LiveResearchTeamOutcomeV1.NOOP: TeamRunOutcome.NOOP,
        }[result.outcome]
        graph.team_run.completed_at = timezone.now()
        graph.team_run.result_refs = (
            self._initial_cycle_result_refs(graph, result=result, closure=closure)
            if closure is not None
            else [
                f"live-research-team-result:{graph.team_run.id}",
                *(value.artifact_ref for value in entries if value.artifact_ref is not None),
                *(value.application_ref for value in entries if value.application_ref is not None),
                *buyer_evidence_refs,
            ]
        )
        graph.team_run.save(
            update_fields=[
                "usage",
                "status",
                "outcome",
                "completed_at",
                "result_refs",
                "updated_at",
            ]
        )
        return result

    @staticmethod
    def _initial_cycle_finalization_closure(
        graph: _RuntimeGraph,
        *,
        result: LiveResearchTeamRunResultV1,
    ) -> _InitialCycleFinalizationClosureV2:
        try:
            cycle = LiveResearchCyclePlanV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2])
            )
            round_plan = LiveResearchRoundPlanV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2])
            )
            batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(graph.team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2])
            )
            terminal_ledger = graph.team_run.usage.get(
                LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
                {},
            )
            terminals = tuple(
                LiveResearchSourceVerifierTerminalV2.model_validate_json(
                    json.dumps(terminal_ledger[plan.issuer_key_ref])
                )
                for plan in batch.source_verifier_plans
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_INITIAL_CYCLE_LEDGER_INVALID",
                "cycle finalization requires every exact first-round terminal",
            ) from exc
        snapshot = project_live_research_batch_round_snapshot_v2(
            cycle,
            round_plan,
            batch.batch_result,
            batch_result_ref=batch.batch_result_ref,
            source_verifier_terminals=terminals,
        )
        decision = reduce_live_research_cycle_v2(
            LiveResearchCycleProgressV2(
                cycle_plan=cycle,
                completed_rounds=(snapshot,),
            )
        )
        persisted_snapshot = graph.team_run.usage.get(LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2)
        if (
            persisted_snapshot is not None
            and LiveResearchRoundSnapshotV2.model_validate_json(json.dumps(persisted_snapshot))
            != snapshot
        ):
            _fail(
                "LIVE_RESEARCH_INITIAL_ROUND_SNAPSHOT_DRIFTED",
                "persisted round-one snapshot changed",
            )
        persisted_decision = graph.team_run.usage.get(LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2)
        if (
            persisted_decision is not None
            and LiveResearchCycleDecisionV2.model_validate_json(json.dumps(persisted_decision))
            != decision
        ):
            _fail(
                "LIVE_RESEARCH_INITIAL_CYCLE_DECISION_DRIFTED",
                "persisted cycle decision changed",
            )
        intent = None
        if decision.action is LiveResearchRoundActionV1.ITERATE:
            directive = decision.next_round_directive
            assert directive is not None
            execution_rows = graph.team_run.usage.get(
                LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
                [],
            )
            try:
                execution_requests = tuple(
                    LiveResearchOfficialSearchExecutionRequestV1.model_validate(row["request"])
                    for row in execution_rows
                    if isinstance(row, dict) and isinstance(row.get("request"), dict)
                )
            except ValueError as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_INITIAL_EXECUTION_REQUEST_INVALID",
                    "source execution request is invalid",
                ) from exc
            if len(execution_requests) != 1:
                _fail(
                    "LIVE_RESEARCH_INITIAL_EXECUTION_REQUEST_INVALID",
                    "continuation requires one exact source execution request",
                )
            authority = graph.run_input.official_research_cycle_authority
            authority_hash = graph.run_input.official_research_cycle_authority_hash
            assert authority is not None
            assert authority_hash is not None
            next_id = deterministic_live_research_round_team_run_id_v2(
                research_cycle_ref=cycle.research_cycle_ref,
                round_number=2,
            )
            source_parent = graph.work_items[
                _role_ordinal(LiveResearchTeamRoleV1.SOURCE_VERIFIER) - 1
            ]
            next_input = LiveResearchDiscoveryRoundRunInputV2(
                organization_id=graph.run_input.organization_id,
                team_id=graph.run_input.team_id,
                runtime_binding_id=graph.run_input.runtime_binding_id,
                team_run_id=f"team-run:{next_id}",
                activation_epoch=graph.run_input.activation_epoch,
                binding_generation=graph.run_input.binding_generation,
                mandate_ref=graph.run_input.mandate_ref,
                mandate_version=graph.run_input.mandate_version,
                mandate_content_hash=graph.run_input.mandate_content_hash,
                official_research_cycle_authority=authority,
                official_research_cycle_authority_hash=authority_hash,
                research_cycle_plan=cycle,
                completed_round_snapshots=(snapshot,),
                round_plan=directive.next_round_plan,
                source_team_run_ref=graph.run_input.team_run_id,
                source_team_run_result_ref=(f"live-research-team-result:{graph.team_run.id}"),
                source_team_run_result_hash=canonical_payload_hash(result),
                source_query_plan_artifact_ref=(
                    cycle.planning_request.lineage.query_plan_artifact_ref
                ),
                source_query_plan_artifact_hash=(
                    cycle.planning_request.lineage.query_plan_artifact_hash
                ),
                source_risk_review_artifact_ref=(
                    cycle.planning_request.lineage.risk_review_artifact_ref
                ),
                source_risk_review_artifact_hash=(
                    cycle.planning_request.lineage.risk_review_artifact_hash
                ),
                source_verifier_prompt_bundle_version=source_parent.prompt_version,
                source_verifier_model_bundle_version=source_parent.model_snapshot,
                source_execution_request=execution_requests[0],
                excluded_issuer_key_refs=directive.excluded_issuer_key_refs,
            )
            raw_intent = graph.team_run.usage.get(
                LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2
            )
            if raw_intent is not None:
                intent = LiveResearchRoundSchedulingIntentV2.model_validate_json(
                    json.dumps(raw_intent)
                )
                if intent.decision != decision or intent.next_run_input != next_input:
                    _fail(
                        "LIVE_RESEARCH_INITIAL_ROUND_INTENT_DRIFTED",
                        "persisted continuation intent changed",
                    )
            else:
                if graph.binding.last_domain_revision < 1:
                    _fail(
                        "LIVE_RESEARCH_INITIAL_CYCLE_DOMAIN_REVISION_INVALID",
                        "automatic continuation requires a committed binding revision",
                    )
                intent = build_live_research_round_scheduling_intent_v2(
                    decision=decision,
                    next_run_input=next_input,
                    source_domain_revision=graph.binding.last_domain_revision,
                )
        elif LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2 in graph.team_run.usage:
            _fail(
                "LIVE_RESEARCH_INITIAL_ROUND_INTENT_UNEXPECTED",
                "a non-ITERATE decision cannot retain a continuation intent",
            )
        return _InitialCycleFinalizationClosureV2(
            batch=batch,
            terminals=terminals,
            snapshot=snapshot,
            decision=decision,
            intent=intent,
        )

    @staticmethod
    def _initial_cycle_result_refs(
        graph: _RuntimeGraph,
        *,
        result: LiveResearchTeamRunResultV1,
        closure: _InitialCycleFinalizationClosureV2,
    ) -> list[str]:
        return canonical_live_research_initial_cycle_result_refs_v2(
            team_run_id=graph.team_run.id,
            result=result,
            batch=closure.batch,
            snapshot=closure.snapshot,
            decision=closure.decision,
            terminals=closure.terminals,
            scheduling_intent=closure.intent,
        )

    def _load_or_create_graph(
        self,
        run_input: LiveResearchTeamRunInputV1,
        *,
        allow_terminal: bool = False,
        allow_runtime_drain: bool = False,
    ) -> _RuntimeGraph:
        organization_id = _uuid_ref(
            run_input.organization_id,
            prefix="organization",
            field="organization_id",
        )
        team_id = _uuid_ref(
            run_input.team_id,
            prefix="company-growth-team",
            field="team_id",
        )
        binding_id = _uuid_ref(
            run_input.runtime_binding_id,
            prefix="runtime-binding",
            field="runtime_binding_id",
        )
        mandate_id = _uuid_ref(run_input.mandate_ref, prefix="growth-mandate", field="mandate_ref")
        team_run_id = _uuid_ref(run_input.team_run_id, prefix="team-run", field="team_run_id")
        try:
            # RuntimeBinding is the control-graph serialization row.  The
            # supplier, Team, and Mandate records are only revalidated facts;
            # locking them would require mutation privileges that a LIVE
            # research Worker must never receive.
            binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(pk=binding_id)
            organization = Organization.objects.get(pk=organization_id)
            team = CompanyGrowthTeam.objects.get(pk=team_id)
            mandate = GrowthMandate.objects.get(pk=mandate_id)
        except (
            Organization.DoesNotExist,
            CompanyGrowthTeam.DoesNotExist,
            GrowthMandate.DoesNotExist,
            TeamRuntimeBinding.DoesNotExist,
        ) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_RUNTIME_SCOPE_NOT_FOUND",
                "one or more runtime refs were not found",
            ) from exc
        team_run = TeamRun.objects.select_for_update().filter(pk=team_run_id).first()
        admitted_runtime_drain = bool(
            allow_runtime_drain
            and team_run is not None
            and LIVE_RESEARCH_ADMISSION_USAGE_KEY_V1 in team_run.usage
        )
        terminal_read_only = bool(
            allow_terminal
            and team_run is not None
            and team_run.status
            in {
                TeamRunStatus.COMPLETED,
                TeamRunStatus.CANCELLED,
                TeamRunStatus.FAILED,
                TeamRunStatus.TIMED_OUT,
            }
            and (
                LIVE_RESEARCH_RESULT_USAGE_KEY_V1 in team_run.usage
                or LIVE_RESEARCH_TERMINAL_USAGE_KEY_V2 in team_run.usage
            )
        )
        subject = self._subject_resolver.resolve(run_input)
        self._assert_control_graph(
            run_input=run_input,
            organization=organization,
            team=team,
            mandate=mandate,
            binding=binding,
            subject=subject,
            allow_runtime_drain=admitted_runtime_drain,
            allow_terminal_read_only=terminal_read_only,
        )
        _assert_persisted_product_truth_receipt(
            run_input=run_input,
            organization=organization,
            mandate=mandate,
            binding=binding,
        )
        now = timezone.now()
        base_usage = {
            "schema_version": LIVE_RESEARCH_PERSISTENCE_SCHEMA_V1,
            "run_input": run_input.model_dump(mode="json"),
            "resolved_subject": subject.model_dump(mode="json"),
            LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1: {"entries": []},
            LIVE_RESEARCH_EXECUTION_INTENTS_USAGE_KEY_V1: [],
        }
        if team_run is None:
            team_run = TeamRun(
                id=team_run_id,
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
                input_cursor=subject.subject_ref,
                limits=run_input.limits.model_dump(mode="json"),
                status=TeamRunStatus.QUEUED,
                child_workflow_id=_child_workflow_id(run_input),
                usage=base_usage,
                result_refs=[],
                deadline_at=now + timedelta(seconds=run_input.limits.deadline_seconds),
            )
            team_run.full_clean()
            team_run.save()
        elif (
            team_run.organization_id != organization.id
            or team_run.team_id != team.id
            or team_run.runtime_binding_id != binding.id
            or team_run.mandate_id != mandate.id
            or team_run.mandate_version != mandate.version
            or team_run.execution_mode != ExecutionMode.LIVE
            or team_run.simulation
            or team_run.scenario_id is not None
            or team_run.correlation_id != binding.correlation_id
            or team_run.input_cursor != subject.subject_ref
            or team_run.limits != run_input.limits.model_dump(mode="json")
            or team_run.child_workflow_id != _child_workflow_id(run_input)
            or team_run.usage.get("schema_version") != LIVE_RESEARCH_PERSISTENCE_SCHEMA_V1
            or _run_input_without_product_truth(team_run.usage.get("run_input"))
            != _run_input_without_product_truth(run_input)
            or team_run.usage.get("resolved_subject") != subject.model_dump(mode="json")
        ):
            _fail("LIVE_RESEARCH_TEAM_RUN_SCOPE_MISMATCH", "persisted TeamRun drifted")
        if not allow_terminal and team_run.status not in {
            TeamRunStatus.QUEUED,
            TeamRunStatus.RUNNING,
        }:
            _fail("LIVE_RESEARCH_TEAM_RUN_TERMINAL", "terminal TeamRun cannot be admitted")
        if team_run.usage.get("run_input") != run_input.model_dump(mode="json"):
            # A pre-materialized continuation persists its run_input before the
            # Supervisor attaches the ProductTruth receipt.  Freeze the live
            # receipt here so later lane/role activities re-read the same
            # immutable input instead of the receipt-less materializer shape.
            usage = dict(team_run.usage)
            usage["run_input"] = run_input.model_dump(mode="json")
            team_run.usage = usage
            team_run.save(update_fields=["usage", "updated_at"])
        work_items = self._ensure_work_items(
            organization=organization,
            team_run=team_run,
            run_input=run_input,
            subject=subject,
        )
        return _RuntimeGraph(
            organization=organization,
            team=team,
            mandate=mandate,
            binding=binding,
            team_run=team_run,
            work_items=work_items,
            run_input=run_input,
            subject=subject,
        )

    def _load_graph_for_request(
        self,
        organization_ref: str,
        team_run_ref: str,
        *,
        allow_terminal: bool = False,
    ) -> _RuntimeGraph:
        run_id = _uuid_ref(team_run_ref, prefix="team-run", field="team_run_id")
        try:
            # Read only enough immutable lineage to resolve the binding.  The
            # canonical lock order in ``_load_or_create_graph`` is
            # RuntimeBinding -> TeamRun; locking TeamRun here first would
            # invert that order and can deadlock terminalization.
            team_run = TeamRun.objects.get(pk=run_id)
            run_input = LiveResearchTeamRunInputV1.model_validate(team_run.usage["run_input"])
        except (TeamRun.DoesNotExist, KeyError, TypeError, ValueError) as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_TEAM_RUN_NOT_FOUND",
                "TeamRun or its immutable input was not found",
            ) from exc
        if organization_ref != run_input.organization_id:
            _fail("LIVE_RESEARCH_ORGANIZATION_SCOPE_MISMATCH", "organization ref drifted")
        graph = self._load_or_create_graph(
            run_input,
            allow_terminal=allow_terminal,
            allow_runtime_drain=True,
        )
        if graph.team_run.status == TeamRunStatus.QUEUED:
            graph.team_run.status = TeamRunStatus.RUNNING
            graph.team_run.started_at = timezone.now()
            graph.team_run.save(update_fields=["status", "started_at", "updated_at"])
        return graph

    def _assert_control_graph(
        self,
        *,
        run_input: LiveResearchTeamRunInputV1,
        organization: Organization,
        team: CompanyGrowthTeam,
        mandate: GrowthMandate,
        binding: TeamRuntimeBinding,
        subject: ResolvedLiveResearchSubjectV1,
        allow_runtime_drain: bool = False,
        allow_terminal_read_only: bool = False,
    ) -> None:
        now = timezone.now()
        if (
            organization.status != OrganizationStatus.ACTIVE
            or organization.type != OrganizationType.SUPPLIER
        ):
            _fail("LIVE_RESEARCH_ORGANIZATION_INACTIVE", "supplier organization is inactive")
        exact_degraded_recovery = bool(
            not allow_terminal_read_only
            and _has_exact_current_degraded_recovery_wake(
                run_input=run_input,
                organization=organization,
                team=team,
                binding=binding,
            )
        )
        allowed_team_statuses = (
            {TeamStatus.ACTIVE, TeamStatus.PAUSED} if allow_runtime_drain else {TeamStatus.ACTIVE}
        )
        if exact_degraded_recovery:
            allowed_team_statuses.add(TeamStatus.DEGRADED)
        if (
            team.organization_id != organization.id
            or team.status not in allowed_team_statuses
            or team.active_runtime_binding_id != binding.id
            or team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V2
        ):
            _fail("LIVE_RESEARCH_TEAM_FENCE_MISMATCH", "nine-role team is not active")
        expected_mandate_ref = f"growth-mandate:{mandate.id}:v{mandate.version}"
        mandate_status = mandate.status
        mandate_hash_status = mandate_status
        if allow_runtime_drain and mandate_status in {
            MandateStatus.PAUSED,
            MandateStatus.REVOKED,
        }:
            mandate_hash_status = MandateStatus.ACTIVE
        mandate.status = mandate_hash_status
        try:
            effective_mandate_content_hash = mandate_content_hash(mandate)
        finally:
            mandate.status = mandate_status
        allowed_mandate_statuses = (
            {MandateStatus.ACTIVE, MandateStatus.PAUSED, MandateStatus.REVOKED}
            if allow_runtime_drain
            else {MandateStatus.ACTIVE}
        )
        try:
            private_page_authority = resolve_controlled_private_page_authority_v1(
                mandate.portfolio_scope
            )
        except ValueError:
            _fail(
                "LIVE_RESEARCH_MANDATE_FENCE_MISMATCH",
                "Mandate authority scope is invalid",
            )
        if private_page_authority is None:
            zero_side_effect_limits_valid = bool(
                mandate.daily_delivery_limit == 0
                and mandate.allowed_channels == []
                and mandate.max_followups == 0
                and mandate.experiment_budget_cap == 0
                and mandate.program_budget_cap == 0
                and not mandate.allow_auto_create_experiment
                and not mandate.allow_auto_promote
            )
        else:
            try:
                assert_controlled_private_page_mandate_limits_v1(
                    private_page_authority,
                    allowed_regions=mandate.allowed_regions,
                    allowed_account_types=mandate.allowed_account_types,
                    allowed_channels=mandate.allowed_channels,
                    daily_delivery_limit=mandate.daily_delivery_limit,
                    total_budget=mandate.total_budget,
                    max_followups=mandate.max_followups,
                    allowed_claim_policy=mandate.allowed_claim_policy,
                    allow_auto_create_experiment=mandate.allow_auto_create_experiment,
                    allow_auto_promote=mandate.allow_auto_promote,
                    max_active_experiments=mandate.max_active_experiments,
                    max_active_programs=mandate.max_active_programs,
                    experiment_budget_cap=mandate.experiment_budget_cap,
                    program_budget_cap=mandate.program_budget_cap,
                )
            except ValueError:
                zero_side_effect_limits_valid = False
            else:
                zero_side_effect_limits_valid = True
        if (
            mandate.organization_id != organization.id
            or mandate.company_growth_team_id != team.id
            or mandate.execution_mode != ExecutionMode.LIVE
            or mandate.status not in allowed_mandate_statuses
            or mandate.version != run_input.mandate_version
            or run_input.mandate_ref != expected_mandate_ref
            or (not allow_runtime_drain and mandate.effective_from > now)
            or (
                not allow_runtime_drain
                and mandate.expires_at is not None
                and mandate.expires_at <= now
            )
            or effective_mandate_content_hash != run_input.mandate_content_hash
            or not zero_side_effect_limits_valid
        ):
            _fail("LIVE_RESEARCH_MANDATE_FENCE_MISMATCH", "Mandate is not read-only LIVE")
        allowed_desired_states = (
            {
                RuntimeDesiredState.RUNNING,
                RuntimeDesiredState.PAUSED,
                RuntimeDesiredState.STOPPED,
            }
            if allow_runtime_drain
            else {RuntimeDesiredState.RUNNING}
        )
        allowed_observed_states = (
            {
                RuntimeObservedState.STARTING,
                RuntimeObservedState.RUNNING,
                RuntimeObservedState.DRAINING,
                RuntimeObservedState.PAUSED,
                RuntimeObservedState.STOPPING,
                *(
                    {
                        RuntimeObservedState.STOPPED,
                        RuntimeObservedState.DEGRADED,
                    }
                    if allow_terminal_read_only
                    else set()
                ),
            }
            if allow_runtime_drain
            else {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
        )
        if exact_degraded_recovery:
            allowed_observed_states.add(RuntimeObservedState.DEGRADED)
        if (
            binding.organization_id != organization.id
            or binding.team_id != team.id
            or binding.mandate_id != mandate.id
            or binding.mandate_version != mandate.version
            or binding.execution_mode != ExecutionMode.LIVE
            or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
            or binding.simulation
            or binding.scenario_id is not None
            or binding.activation_epoch != run_input.activation_epoch
            or binding.generation != run_input.binding_generation
            or binding.task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
            or binding.desired_state not in allowed_desired_states
            or binding.observed_state not in allowed_observed_states
        ):
            _fail("LIVE_RESEARCH_BINDING_FENCE_MISMATCH", "runtime binding drifted")
        if (
            subject.subject_ref != run_input.subject_ref
            or subject.subject_content_hash != run_input.subject_content_hash
            or subject.subject_id != _entity_ref(run_input.subject_ref, field="subject_ref")
            or subject.subject_type != _subject_prefix(run_input.subject_ref)
        ):
            _fail("LIVE_RESEARCH_SUBJECT_FENCE_MISMATCH", "resolved subject drifted")

    def _ensure_work_items(
        self,
        *,
        organization: Organization,
        team_run: TeamRun,
        run_input: LiveResearchTeamRunInputV1,
        subject: ResolvedLiveResearchSubjectV1,
    ) -> tuple[TeamWorkItem, ...]:
        existing = {
            item.id: item
            for item in TeamWorkItem.objects.select_for_update().filter(team_run=team_run)
        }
        if len(existing) > 14:
            _fail("LIVE_RESEARCH_WORK_ITEM_SET_MISMATCH", "TeamRun has extra WorkItems")
        now = timezone.now()
        ordered: list[TeamWorkItem] = []
        for ordinal, item_ref in enumerate(run_input.role_work_items, start=1):
            item_id = _uuid_ref(
                item_ref.work_item_ref,
                prefix="team-work-item",
                field="work_item_ref",
            )
            expected_key = f"live-research-team:{team_run.id}:role:{ordinal}"
            product_truth = run_input.product_truth_receipt
            expected_input_refs = [
                run_input.mandate_ref,
                subject.subject_ref,
                f"subject-content-hash:{subject.subject_content_hash}",
                *(
                    [
                        product_truth.materialization_team_run_ref,
                        product_truth.portfolio_snapshot_ref,
                        *(item.assessment_ref for item in product_truth.assessments),
                    ]
                    if product_truth is not None
                    else []
                ),
            ]
            expected_artifact_schema = {"schema_version": _ROLE_ARTIFACT_SCHEMAS_V1[item_ref.role]}
            expected_agent_definition_version = f"live-research-{item_ref.role.value.lower()}-v1"
            expected_toolset_version = (
                "approved-research-read-tools-v1"
                if item_ref.role
                in {
                    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                    LiveResearchTeamRoleV1.SOURCE_VERIFIER,
                }
                else "no-tools-v1"
            )
            work_item = existing.get(item_id)
            if work_item is None:
                work_item = TeamWorkItem(
                    id=item_id,
                    organization=organization,
                    execution_mode=ExecutionMode.LIVE,
                    correlation_id=team_run.correlation_id,
                    simulation=False,
                    scenario_id=None,
                    team_run=team_run,
                    assigned_role=item_ref.role.value,
                    work_type=_ROLE_WORK_TYPES_V1[item_ref.role],
                    subject_type=subject.subject_type,
                    subject_id=subject.subject_id,
                    input_refs=expected_input_refs,
                    required_artifact_schema=expected_artifact_schema,
                    idempotency_key=expected_key,
                    priority=ordinal,
                    status=TeamWorkItemStatus.QUEUED,
                    attempt_count=0,
                    max_attempts=1,
                    not_before=now,
                    deadline_at=team_run.deadline_at,
                    agent_definition_version=expected_agent_definition_version,
                    prompt_version="live-research-team-prompts-v1",
                    model_snapshot="live-research-team-model-bundle-v1",
                    toolset_version=expected_toolset_version,
                    output_artifact_ids=[],
                )
                work_item.full_clean()
                work_item.save()
            elif (
                work_item.organization_id != organization.id
                or work_item.execution_mode != ExecutionMode.LIVE
                or work_item.simulation
                or work_item.scenario_id is not None
                or work_item.correlation_id != team_run.correlation_id
                or work_item.assigned_role != item_ref.role.value
                or work_item.work_type != _ROLE_WORK_TYPES_V1[item_ref.role]
                or work_item.subject_type != subject.subject_type
                or work_item.subject_id != subject.subject_id
                or work_item.team_run_id != team_run.id
                or work_item.parent_work_item_id is not None
                or work_item.input_refs != expected_input_refs
                or work_item.idempotency_key != expected_key
                or work_item.required_artifact_schema != expected_artifact_schema
                or work_item.priority != ordinal
                or work_item.max_attempts != 1
                or work_item.deadline_at != team_run.deadline_at
                or work_item.agent_definition_version != expected_agent_definition_version
                or work_item.prompt_version != "live-research-team-prompts-v1"
                or work_item.model_snapshot != "live-research-team-model-bundle-v1"
                or work_item.toolset_version != expected_toolset_version
            ):
                _fail("LIVE_RESEARCH_WORK_ITEM_SCOPE_MISMATCH", "WorkItem drifted")
            ordered.append(work_item)
        extra_ids = set(existing) - {item.id for item in ordered}
        expected_extra_ids: set[uuid.UUID] = set()
        if extra_ids:
            try:
                batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                    json.dumps(team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2])
                )
                expected_extra_ids = {
                    _uuid_ref(
                        plan.run_input.source_verifier_work_item_ref,
                        prefix="team-work-item",
                        field="initial_source_verifier_work_item_ref",
                    )
                    for plan in batch.source_verifier_plans
                }
                self._assert_initial_child_work_items(
                    organization=organization,
                    team_run=team_run,
                    run_input=run_input,
                    subject=subject,
                    source_parent=ordered[
                        _role_ordinal(LiveResearchTeamRoleV1.SOURCE_VERIFIER) - 1
                    ],
                    batch=batch,
                    existing=existing,
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise LiveResearchTeamPersistenceConflict(
                    "LIVE_RESEARCH_WORK_ITEM_SET_MISMATCH",
                    "cycle-enabled extra WorkItems have no exact initial batch ledger",
                ) from exc
        if extra_ids != expected_extra_ids:
            _fail("LIVE_RESEARCH_WORK_ITEM_SET_MISMATCH", "TeamRun has unknown WorkItems")
        return tuple(ordered)

    @staticmethod
    def _assert_initial_child_work_items(
        *,
        organization: Organization,
        team_run: TeamRun,
        run_input: LiveResearchTeamRunInputV1,
        subject: ResolvedLiveResearchSubjectV1,
        source_parent: TeamWorkItem,
        batch: LiveResearchDiscoveryRoundBatchReceiptV2,
        existing: dict[uuid.UUID, TeamWorkItem],
    ) -> None:
        claims = team_run.usage.get(
            LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
            {},
        )
        terminals = team_run.usage.get(
            LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
            {},
        )
        if not isinstance(claims, dict) or not isinstance(terminals, dict):
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_LEDGER_INVALID",
                "initial verifier claim/terminal ledgers are invalid",
            )
        if set(claims) - {item.issuer_key_ref for item in batch.source_verifier_plans} or set(
            terminals
        ) - {item.issuer_key_ref for item in batch.source_verifier_plans}:
            _fail(
                "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_LEDGER_INVALID",
                "initial verifier ledgers contain an unplanned issuer",
            )
        for offset, plan in enumerate(batch.source_verifier_plans, start=1):
            child_id = _uuid_ref(
                plan.run_input.source_verifier_work_item_ref,
                prefix="team-work-item",
                field="initial_source_verifier_work_item_ref",
            )
            child = existing.get(child_id)
            expected_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"showra:{run_input.team_run_id}:{plan.issuer_key_ref}:initial-source-verifier:v2",
            )
            raw_terminal = terminals.get(plan.issuer_key_ref)
            terminal = (
                LiveResearchSourceVerifierTerminalV2.model_validate_json(json.dumps(raw_terminal))
                if raw_terminal is not None
                else None
            )
            claimed = plan.issuer_key_ref in claims
            expected_statuses = (
                {TeamWorkItemStatus.SUCCEEDED}
                if terminal is not None and terminal.state == "SUCCEEDED"
                else {TeamWorkItemStatus.FAILED}
                if terminal is not None
                else {TeamWorkItemStatus.RUNNING, TeamWorkItemStatus.SUCCEEDED}
                if claimed
                else {TeamWorkItemStatus.QUEUED}
            )
            expected_attempts = 1 if claimed else 0
            expected_outputs = []
            if terminal is not None and terminal.artifact_ref is not None:
                expected_outputs = [
                    str(
                        _uuid_ref(
                            terminal.artifact_ref,
                            prefix="agent-artifact",
                            field="initial_source_verifier_artifact_ref",
                        )
                    )
                ]
            if (
                child is None
                or child.id != expected_id
                or child.organization_id != organization.id
                or child.execution_mode != ExecutionMode.LIVE
                or child.correlation_id != team_run.correlation_id
                or child.simulation
                or child.scenario_id is not None
                or child.team_run_id != team_run.id
                or child.parent_work_item_id != source_parent.id
                or child.assigned_role != AgentRole.SOURCE_VERIFIER
                or child.work_type != "LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER"
                or child.subject_type != subject.subject_type
                or child.subject_id != subject.subject_id
                or child.input_refs != [plan.issuer_key_ref, plan.evidence_index_ref]
                or child.required_artifact_schema
                != {"schema_version": "showra.growth.source-verification-artifact.v3"}
                or child.idempotency_key
                != (
                    f"live-research-initial:{team_run.id}:source-verifier:"
                    f"{plan.issuer_key_ref.rsplit(':', 1)[-1]}"
                )
                or child.priority != 60 + offset
                or child.status not in expected_statuses
                or child.attempt_count != expected_attempts
                or child.max_attempts != 1
                or child.deadline_at != team_run.deadline_at
                or child.agent_definition_version != "source-verifier-live-v3"
                or child.prompt_version != plan.run_input.prompt_bundle_version
                or child.model_snapshot != plan.run_input.model_bundle_version
                or child.toolset_version != "verified-evidence-no-tools-v3"
                or (terminal is not None and child.output_artifact_ids != expected_outputs)
                or (
                    terminal is None
                    and child.status == TeamWorkItemStatus.RUNNING
                    and child.output_artifact_ids
                )
                or (
                    terminal is None
                    and child.status == TeamWorkItemStatus.SUCCEEDED
                    and len(child.output_artifact_ids) != 1
                )
            ):
                _fail(
                    "LIVE_RESEARCH_INITIAL_SOURCE_VERIFIER_WORK_ITEM_DRIFTED",
                    "initial SourceVerifier child WorkItem or ledger state changed",
                )

    @staticmethod
    def _assert_typed_run_scope(
        graph: _RuntimeGraph,
        request: LiveResearchAgentInputLoadRequestV2
        | LiveResearchAgentProposalWriteV2
        | LiveResearchAgentStageApplyRequestV2,
        directive: LiveResearchRoleDirectiveV1,
    ) -> None:
        is_source_bridge = (
            isinstance(request, LiveResearchAgentInputLoadRequestV2)
            and request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
        )
        if (
            request.role not in _TYPED_PROPOSAL_ROLES_V2 and not is_source_bridge
        ) or directive.disposition != LiveResearchRoleDispositionV1.RUN:
            _fail("LIVE_RESEARCH_ROLE_NOT_ADMITTED", "typed role was not admitted to RUN")
        if isinstance(request, LiveResearchAgentInputLoadRequestV2):
            if (
                request.team_id != graph.run_input.team_id
                or request.runtime_binding_id != graph.run_input.runtime_binding_id
                or request.activation_epoch != graph.run_input.activation_epoch
                or request.binding_generation != graph.run_input.binding_generation
                or request.mandate_ref != graph.run_input.mandate_ref
                or request.mandate_version != graph.run_input.mandate_version
                or request.mandate_content_hash != graph.run_input.mandate_content_hash
                or request.subject_ref != graph.run_input.subject_ref
                or request.subject_content_hash != graph.run_input.subject_content_hash
            ):
                _fail(
                    "LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH",
                    "Agent input request changed immutable Mandate or subject lineage",
                )
            if request.role not in {
                LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
                LiveResearchTeamRoleV1.SOURCE_VERIFIER,
            } and (
                request.search_stage_receipt_ref is not None
                or request.search_run_refs
                or request.candidate_observation_refs
                or request.source_locator_refs
                or request.evidence_index_preparation_refs
            ):
                _fail(
                    "LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH",
                    "only ExperimentManager or SourceVerifier may consume Search-stage refs",
                )
            if is_source_bridge and (
                request.account_researcher_work_item_ref
                != graph.run_input.role_work_items[
                    _role_ordinal(LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER) - 1
                ].work_item_ref
                or request.search_stage_receipt_ref is None
                or request.predecessor_artifact_refs
                or request.predecessor_application_refs
            ):
                _fail(
                    "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_SCOPE_MISMATCH",
                    "SourceVerifier bridge changed its independent discovery/Search scope",
                )

    @staticmethod
    def _load_predecessor_objects(
        graph: _RuntimeGraph,
        request: LiveResearchRoleExecutionRequestV1
        | LiveResearchAgentInputLoadRequestV2
        | LiveResearchAgentProposalWriteV2,
    ) -> tuple[AgentArtifact, ...]:
        artifact_ids = tuple(
            _uuid_ref(value, prefix="agent-artifact", field="predecessor_artifact_refs")
            for value in request.predecessor_artifact_refs
        )
        application_ids = tuple(
            _uuid_ref(
                value,
                prefix="artifact-application",
                field="predecessor_application_refs",
            )
            for value in request.predecessor_application_refs
        )
        artifacts_by_id = {
            artifact.id: artifact
            for artifact in AgentArtifact.objects.filter(
                id__in=artifact_ids,
                organization=graph.organization,
                team_run=graph.team_run,
                status=AgentArtifactStatus.ACCEPTED,
            )
        }
        applications_by_id = {
            application.id: application
            for application in ArtifactApplication.objects.filter(
                id__in=application_ids,
                organization=graph.organization,
                artifact__team_run=graph.team_run,
            )
        }
        if len(artifacts_by_id) != len(artifact_ids) or len(applications_by_id) != len(
            application_ids
        ):
            _fail(
                "LIVE_RESEARCH_PREDECESSOR_LINEAGE_MISMATCH",
                "one or more predecessor objects are absent",
            )
        artifacts = tuple(artifacts_by_id[value] for value in artifact_ids)
        applications = tuple(applications_by_id[value] for value in application_ids)
        if tuple(application.artifact_id for application in applications) != tuple(
            artifact.id for artifact in artifacts
        ):
            _fail(
                "LIVE_RESEARCH_PREDECESSOR_LINEAGE_MISMATCH",
                "predecessor Application-to-Artifact pairing drifted",
            )
        return artifacts

    def _assert_execution_input(
        self,
        *,
        graph: _RuntimeGraph,
        work_item: TeamWorkItem,
        request: LiveResearchAgentInputLoadRequestV2,
        execution_input: LiveResearchAgentExecutionInputV2,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> None:
        if execution_input.role != request.role:
            _fail("LIVE_RESEARCH_AGENT_INPUT_ROLE_MISMATCH", "projection returned another role")
        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER:
            bridge = execution_input.source_verifier_bridge
            if bridge is None:
                _fail(
                    "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_INVALID",
                    "SourceVerifier projection did not return its child bridge",
                )
            _assert_agent_lineage(bridge.lineage, graph=graph, work_item=work_item)
            self._assert_source_verifier_bridge(
                graph=graph,
                work_item=work_item,
                request=request,
                bridge=bridge,
            )
            return
        role_input = _execution_role_input(execution_input)
        _assert_agent_lineage(role_input.lineage, graph=graph, work_item=work_item)
        if isinstance(role_input, LivePortfolioStrategistInputV2):
            self._assert_portfolio_strategist_input(
                graph=graph,
                role_input=role_input,
                predecessor_artifacts=predecessor_artifacts,
            )
        elif isinstance(role_input, LiveMarketResearcherInputV2):
            self._assert_market_researcher_input(
                graph=graph,
                role_input=role_input,
                predecessor_artifacts=predecessor_artifacts,
            )
        elif isinstance(role_input, LiveGrowthLeadInputV2):
            self._assert_growth_lead_input(
                graph=graph,
                role_input=role_input,
                predecessor_artifacts=predecessor_artifacts,
            )
        elif isinstance(role_input, LiveAccountResearcherInputV2):
            self._assert_account_researcher_input(
                graph=graph,
                role_input=role_input,
                predecessor_artifacts=predecessor_artifacts,
            )
        elif isinstance(role_input, LiveQueryPlanRiskReviewerInputV2):
            self._assert_risk_reviewer_input(
                graph=graph,
                role_input=role_input,
                predecessor_artifacts=predecessor_artifacts,
            )
        else:
            self._assert_experiment_manager_input(
                graph=graph,
                request=request,
                role_input=role_input,
                predecessor_artifacts=predecessor_artifacts,
            )

    @staticmethod
    def _assert_source_verifier_bridge(
        *,
        graph: _RuntimeGraph,
        work_item: TeamWorkItem,
        request: LiveResearchAgentInputLoadRequestV2,
        bridge: LiveSourceVerifierChildBridgeV2,
    ) -> None:
        risk_base_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=_role_ordinal(LiveResearchTeamRoleV1.RISK_REVIEWER),
            action="run",
        )
        record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=f"{risk_base_key}:search-stage",
        )
        if record is None:
            _fail(
                "LIVE_RESEARCH_SEARCH_STAGE_LINEAGE_MISMATCH",
                "SourceVerifier bridge requires its durable Search-stage receipt",
            )
        receipt = LiveResearchSearchStageReceiptV2.model_validate(record["receipt"])
        account_work_item = graph.work_items[
            _role_ordinal(LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER) - 1
        ]
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_run_id != request.team_run_id
            or not receipt.exact_operation_stage_recorded
            or bridge.search_stage_receipt_ref != request.search_stage_receipt_ref
            or receipt.search_stage_receipt_ref != request.search_stage_receipt_ref
            or receipt.search_run_refs != request.search_run_refs
            or receipt.candidate_observation_refs != request.candidate_observation_refs
            or receipt.source_locator_refs != request.source_locator_refs
            or receipt.evidence_index_preparation_refs != request.evidence_index_preparation_refs
            or request.account_researcher_work_item_ref != _work_item_ref(account_work_item.id)
            or account_work_item.status != TeamWorkItemStatus.SUCCEEDED
            or not account_work_item.output_artifact_ids
            or AgentArtifact.objects.filter(work_item=work_item).exists()
        ):
            _fail(
                "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_SCOPE_MISMATCH",
                "SourceVerifier bridge crossed its Search/discovery WorkItem lineage",
            )
        if receipt.official_execution_admission_ref is None:
            # Doubao whole-web lane: the deterministic projection consumes the
            # CNInfo-refetch evidence bundles directly, so match its whole-web
            # bridge decisions instead of the single-candidate official lane.
            if bridge.decision == "DEFER":
                if (
                    bridge.reason_codes != ("SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX",)
                    or bridge.wake_event_type != "SOURCE_EVIDENCE_INDEX_READY"
                ):
                    _fail(
                        "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_DEFER_MISMATCH",
                        "whole-web DEFER bridge did not use its stable wake condition",
                    )
                return
            child_input = bridge.source_verifier_run_input
            if (
                child_input is None
                or bridge.reason_codes != ("WHOLE_WEB_CNINFO_REFETCH_BRIDGE_READY",)
                or bridge.selected_search_run_ref is None
                or bridge.selected_candidate_observation_ref is None
                or bridge.selected_evidence_index_preparation_ref is None
                or child_input.organization_id != request.organization_id
                or child_input.team_id != request.team_id
                or child_input.runtime_binding_id != request.runtime_binding_id
                or child_input.team_run_id != request.team_run_id
                or child_input.activation_epoch != request.activation_epoch
                or child_input.binding_generation != request.binding_generation
                or child_input.mandate_ref != request.mandate_ref
                or child_input.mandate_version != request.mandate_version
                or child_input.mandate_content_hash != request.mandate_content_hash
                or child_input.account_researcher_work_item_ref
                != request.account_researcher_work_item_ref
                or child_input.source_verifier_work_item_ref != request.work_item_ref
            ):
                _fail(
                    "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_READY_MISMATCH",
                    "whole-web READY bridge requires a resolved V3 input "
                    "from CNInfo-refetch evidence",
                )
            return
        single_candidate_ready = (
            receipt.admitted
            and len(request.search_run_refs) == 1
            and len(request.candidate_observation_refs) == 1
            and len(request.evidence_index_preparation_refs) == 1
        )
        if bridge.decision == "DEFER":
            expected_reason = (
                "FETCH_VERIFIED_EVIDENCE_INDEX_NOT_RESOLVED"
                if single_candidate_ready
                else "SOURCE_VERIFIER_SINGLE_CANDIDATE_BRIDGE_NOT_READY"
            )
            expected_wake = (
                "FETCH_VERIFIED_EVIDENCE_INDEX_READY"
                if single_candidate_ready
                else "SOURCE_VERIFIER_SINGLE_CANDIDATE_INPUT_READY"
            )
            if bridge.reason_codes != (expected_reason,) or bridge.wake_event_type != expected_wake:
                _fail(
                    "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_DEFER_MISMATCH",
                    "SourceVerifier DEFER bridge did not use its stable wake condition",
                )
            return
        child_input = bridge.source_verifier_run_input
        if (
            child_input is None
            or not single_candidate_ready
            or bridge.reason_codes != ("FETCH_VERIFIED_EVIDENCE_INDEX_BRIDGE_READY",)
        ):
            _fail(
                "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_READY_MISMATCH",
                "READY bridge requires one admitted Search candidate and resolved V3 input",
            )
        if (
            bridge.selected_search_run_ref != request.search_run_refs[0]
            or bridge.selected_candidate_observation_ref != request.candidate_observation_refs[0]
            or bridge.selected_evidence_index_preparation_ref
            != request.evidence_index_preparation_refs[0]
            or child_input.organization_id != request.organization_id
            or child_input.team_id != request.team_id
            or child_input.runtime_binding_id != request.runtime_binding_id
            or child_input.team_run_id != request.team_run_id
            or child_input.activation_epoch != request.activation_epoch
            or child_input.binding_generation != request.binding_generation
            or child_input.mandate_ref != request.mandate_ref
            or child_input.mandate_version != request.mandate_version
            or child_input.mandate_content_hash != request.mandate_content_hash
            or child_input.account_researcher_work_item_ref
            != request.account_researcher_work_item_ref
            or child_input.source_verifier_work_item_ref != request.work_item_ref
            or child_input.search_run_ref != request.search_run_refs[0]
            or child_input.candidate_observation_ref != request.candidate_observation_refs[0]
        ):
            _fail(
                "LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_READY_MISMATCH",
                "resolved SourceVerifier V3 input crossed immutable TeamRun/Search lineage",
            )

    @staticmethod
    def _assert_portfolio_strategist_input(
        *,
        graph: _RuntimeGraph,
        role_input: LivePortfolioStrategistInputV2,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> None:
        if predecessor_artifacts:
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "PortfolioStrategist must start from a deterministic truth projection",
            )
        allowed_product_ids = set(graph.mandate.allowed_product_ids)
        projected_product_ids: list[str] = []
        for candidate in role_input.candidate_projections:
            try:
                projected_product_ids.append(
                    str(
                        _entity_ref(
                            candidate.catalog_product_ref,
                            field="catalog_product_ref",
                        )
                    )
                )
            except LiveResearchTeamPersistenceConflict:
                projected_product_ids.append("")
        if (
            not set(projected_product_ids).issubset(allowed_product_ids)
            or not set(role_input.allowed_regions).issubset(set(graph.mandate.allowed_regions))
            or set(role_input.allowed_regions) & set(graph.mandate.blocked_regions)
            or not set(role_input.allowed_target_account_types).issubset(
                set(graph.mandate.allowed_account_types)
            )
            or role_input.blocked_industries != tuple(graph.mandate.blocked_industries)
        ):
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH",
                "PortfolioStrategist projection crossed Mandate product or market scope",
            )

    @staticmethod
    def _assert_market_researcher_input(
        *,
        graph: _RuntimeGraph,
        role_input: LiveMarketResearcherInputV2,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> None:
        if (
            len(predecessor_artifacts) != 1
            or predecessor_artifacts[0].producer_role
            != LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST.value
        ):
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "MarketResearcher requires exactly the PortfolioStrategist Artifact",
            )
        hypothesis = LiveHypothesisProposalV2.model_validate(
            predecessor_artifacts[0].structured_payload
        )
        blocked_by_mandate = _matches_blocked_industry(
            hypothesis.downstream_industry,
            hypothesis.application_scenario,
            blocked_industries=role_input.blocked_industries,
        )
        if (
            role_input.hypothesis_artifact_ref != f"agent-artifact:{predecessor_artifacts[0].id}"
            or role_input.hypothesis_proposal != hypothesis
            or role_input.hypothesis_proposal_hash != canonical_live_research_agent_hash(hypothesis)
            or predecessor_artifacts[0].content_hash
            != canonical_live_research_agent_hash(hypothesis)
            or not set(role_input.allowed_target_account_types).issubset(
                set(graph.mandate.allowed_account_types)
            )
            or role_input.blocked_industries != tuple(graph.mandate.blocked_industries)
            or (
                blocked_by_mandate
                and role_input.research_policy_ceiling != MarketResearchFitV2.BLOCK
            )
        ):
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH",
                "MarketResearcher projection changed its hypothesis Artifact",
            )

    @staticmethod
    def _assert_growth_lead_input(
        *,
        graph: _RuntimeGraph,
        role_input: LiveGrowthLeadInputV2,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> None:
        artifacts_by_role = {artifact.producer_role: artifact for artifact in predecessor_artifacts}
        hypothesis_artifact = artifacts_by_role.get(
            LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST.value
        )
        market_artifact = artifacts_by_role.get(LiveResearchTeamRoleV1.MARKET_RESEARCHER.value)
        if hypothesis_artifact is None or market_artifact is None:
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "GrowthLead requires applied hypothesis and market-review Artifacts",
            )
        hypothesis = LiveHypothesisProposalV2.model_validate(hypothesis_artifact.structured_payload)
        market_review = MarketResearchReviewV2.model_validate(market_artifact.structured_payload)
        blocked_by_mandate = _matches_blocked_industry(
            hypothesis.downstream_industry,
            hypothesis.application_scenario,
            market_review.reviewed_downstream_industry,
            market_review.reviewed_application_scenario,
            blocked_industries=role_input.blocked_industries,
        )
        selection_scope_matches = (
            not blocked_by_mandate
            and set(hypothesis.geographic_regions).issubset(role_input.allowed_regions)
            and market_review.recommended_target_account_type
            in role_input.allowed_target_account_types
        )
        if blocked_by_mandate or market_review.research_fit == MarketResearchFitV2.BLOCK:
            expected_decision = GrowthLeadDecisionV2.BLOCK
        elif market_review.research_fit == MarketResearchFitV2.PROCEED and selection_scope_matches:
            expected_decision = GrowthLeadDecisionV2.SELECT
        else:
            expected_decision = GrowthLeadDecisionV2.REVIEW
        if (
            role_input.hypothesis_artifact_ref != f"agent-artifact:{hypothesis_artifact.id}"
            or role_input.market_review_artifact_ref != f"agent-artifact:{market_artifact.id}"
            or role_input.hypothesis_proposal != hypothesis
            or role_input.hypothesis_proposal_hash != canonical_live_research_agent_hash(hypothesis)
            or role_input.market_research_review != market_review
            or role_input.market_research_review_hash
            != canonical_live_research_agent_hash(market_review)
            or role_input.deterministic_selection_decision != expected_decision
            or not set(role_input.allowed_regions).issubset(set(graph.mandate.allowed_regions))
            or not set(role_input.allowed_target_account_types).issubset(
                set(graph.mandate.allowed_account_types)
            )
            or role_input.blocked_industries != tuple(graph.mandate.blocked_industries)
        ):
            _fail(
                "LIVE_RESEARCH_GROWTH_GATE_PROJECTION_MISMATCH",
                "GrowthLead input changed its predecessors or deterministic selection ceiling",
            )

    @staticmethod
    def _assert_account_researcher_input(
        *,
        graph: _RuntimeGraph,
        role_input: LiveAccountResearcherInputV2,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> None:
        _, mandate_cycle = resolve_live_research_official_authorities_v1(
            graph.mandate.portfolio_scope
        )
        monetary_limit_micros = (
            mandate_cycle.monetary_cost_limit_micros if mandate_cycle is not None else 0
        )
        if (
            len(predecessor_artifacts) != 1
            or predecessor_artifacts[0].producer_role != LiveResearchTeamRoleV1.GROWTH_LEAD.value
        ):
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "AccountResearcher requires exactly the applied GrowthLead Artifact",
            )
        try:
            selection = GrowthLeadSelectionV2.model_validate(
                predecessor_artifacts[0].structured_payload
            )
        except ValueError as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "GrowthLead predecessor is not a typed selection",
            ) from exc
        if (
            predecessor_artifacts[0].content_hash != canonical_live_research_agent_hash(selection)
            or role_input.growth_lead_selection != selection
            or role_input.growth_lead_selection_hash
            != canonical_live_research_agent_hash(selection)
            or not set(role_input.allowed_regions).issubset(set(graph.mandate.allowed_regions))
            or set(role_input.allowed_regions) & set(graph.mandate.blocked_regions)
            or not set(role_input.allowed_account_types).issubset(
                set(graph.mandate.allowed_account_types)
            )
            or role_input.max_calls_per_variant * len(role_input.query_intent_codes)
            > graph.run_input.limits.max_research_provider_calls
            or role_input.max_cost_micros_per_variant * len(role_input.query_intent_codes)
            > monetary_limit_micros
        ):
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH",
                "AccountResearcher safe projection crossed predecessor, scope, or budget",
            )

    @staticmethod
    def _assert_risk_reviewer_input(
        *,
        graph: _RuntimeGraph,
        role_input: LiveQueryPlanRiskReviewerInputV2,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> None:
        if (
            len(predecessor_artifacts) != 1
            or predecessor_artifacts[0].producer_role
            != LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER.value
        ):
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "RiskReviewer requires exactly the applied AccountResearcher Artifact",
            )
        try:
            query_plan = AccountDiscoveryQueryPlanV2.model_validate(
                predecessor_artifacts[0].structured_payload
            )
        except ValueError as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "AccountResearcher predecessor is not a typed QueryPlan",
            ) from exc
        gate = _deterministic_query_plan_gate(
            plan=query_plan,
            mandate=graph.mandate,
            run_input=graph.run_input,
        )
        if (
            predecessor_artifacts[0].content_hash != canonical_live_research_agent_hash(query_plan)
            or role_input.query_plan != query_plan
            or role_input.query_plan_hash != canonical_live_research_agent_hash(query_plan)
            or role_input.deterministic_gate_decision != gate.decision
            or role_input.deterministic_blocked_variant_ids != gate.blocked_variant_ids
            or role_input.deterministic_reason_codes != gate.reason_codes
        ):
            _fail(
                "LIVE_RESEARCH_RISK_GATE_PROJECTION_MISMATCH",
                "RiskReviewer input did not preserve the port's deterministic gate",
            )

    def _assert_experiment_manager_input(
        self,
        *,
        graph: _RuntimeGraph,
        request: LiveResearchAgentInputLoadRequestV2,
        role_input: LiveExperimentManagerInputV2,
        predecessor_artifacts: tuple[AgentArtifact, ...],
    ) -> None:
        artifacts_by_role = {artifact.producer_role: artifact for artifact in predecessor_artifacts}
        account_artifact = artifacts_by_role.get(LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER.value)
        risk_artifact = artifacts_by_role.get(LiveResearchTeamRoleV1.RISK_REVIEWER.value)
        source_artifact = artifacts_by_role.get(LiveResearchTeamRoleV1.SOURCE_VERIFIER.value)
        if account_artifact is None or risk_artifact is None:
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_PREDECESSOR_MISMATCH",
                "ExperimentManager requires applied QueryPlan and RiskReview Artifacts",
            )
        query_plan = AccountDiscoveryQueryPlanV2.model_validate(account_artifact.structured_payload)
        risk_review = QueryPlanRiskReviewV2.model_validate(risk_artifact.structured_payload)
        gate = _deterministic_query_plan_gate(
            plan=query_plan,
            mandate=graph.mandate,
            run_input=graph.run_input,
        )
        _assert_risk_review_preserves_gate(review=risk_review, plan=query_plan, gate=gate)
        self._assert_search_stage_refs(graph=graph, request=request, role_input=role_input)
        expected_source_summary_ref = (
            f"agent-artifact:{source_artifact.id}"
            if source_artifact is not None
            else (
                _pending_source_summary_ref(request.search_stage_receipt_ref)
                if request.search_stage_receipt_ref is not None
                else ""
            )
        )
        _, mandate_cycle = resolve_live_research_official_authorities_v1(
            graph.mandate.portfolio_scope
        )
        mandate_cost_micros = (
            mandate_cycle.monetary_cost_limit_micros if mandate_cycle is not None else 0
        )
        if (
            role_input.query_plan_artifact_ref != f"agent-artifact:{account_artifact.id}"
            or role_input.account_research_artifact_ref != f"agent-artifact:{account_artifact.id}"
            or role_input.source_verification_summary_ref != expected_source_summary_ref
            or role_input.metrics.charged_cost_micros + role_input.remaining_cost_micros
            > mandate_cost_micros
        ):
            _fail(
                "LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH",
                "ExperimentManager projection crossed predecessor or research budget scope",
            )

    @staticmethod
    def _assert_search_stage_refs(
        *,
        graph: _RuntimeGraph,
        request: LiveResearchAgentInputLoadRequestV2,
        role_input: LiveExperimentManagerInputV2,
    ) -> None:
        if (
            role_input.search_stage_receipt_ref != request.search_stage_receipt_ref
            or role_input.search_run_refs != request.search_run_refs
            or role_input.candidate_observation_refs != request.candidate_observation_refs
            or role_input.source_locator_refs != request.source_locator_refs
            or role_input.evidence_index_preparation_refs != request.evidence_index_preparation_refs
        ):
            _fail(
                "LIVE_RESEARCH_SEARCH_STAGE_LINEAGE_MISMATCH",
                "ExperimentManager changed immutable Search-stage refs",
            )
        if request.search_stage_receipt_ref is None:
            if (
                request.search_run_refs
                or request.candidate_observation_refs
                or request.source_locator_refs
                or request.evidence_index_preparation_refs
            ):
                _fail(
                    "LIVE_RESEARCH_SEARCH_STAGE_LINEAGE_MISMATCH",
                    "Search refs require their receipt",
                )
            return
        risk_base_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=_role_ordinal(LiveResearchTeamRoleV1.RISK_REVIEWER),
            action="run",
        )
        expected_key = f"{risk_base_key}:search-stage"
        record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
            idempotency_key=expected_key,
        )
        if record is None:
            _fail(
                "LIVE_RESEARCH_SEARCH_STAGE_LINEAGE_MISMATCH",
                "Search-stage receipt is not in the TeamRun ledger",
            )
        receipt = LiveResearchSearchStageReceiptV2.model_validate(record["receipt"])
        if (
            receipt.search_stage_receipt_ref != request.search_stage_receipt_ref
            or receipt.search_run_refs != request.search_run_refs
            or receipt.candidate_observation_refs != request.candidate_observation_refs
            or receipt.source_locator_refs != request.source_locator_refs
            or receipt.evidence_index_preparation_refs != request.evidence_index_preparation_refs
        ):
            _fail(
                "LIVE_RESEARCH_SEARCH_STAGE_LINEAGE_MISMATCH",
                "Search-stage receipt refs drifted",
            )

    def _persisted_execution_input(
        self,
        graph: _RuntimeGraph,
        *,
        role: LiveResearchTeamRoleV1,
        role_ordinal: int,
    ) -> tuple[LiveResearchAgentExecutionInputV2, LiveResearchAgentInputLoadRequestV2]:
        base_key = _role_idempotency_key(
            graph.run_input,
            role_ordinal=role_ordinal,
            action="run",
        )
        expected_key = f"{base_key}:load-input"
        record = _v2_ledger_record(
            graph.team_run,
            usage_key=LIVE_RESEARCH_AGENT_INPUTS_USAGE_KEY_V2,
            idempotency_key=expected_key,
        )
        if record is None:
            _fail("LIVE_RESEARCH_AGENT_INPUT_LEDGER_INVALID", "frozen Agent input is absent")
        load_request = LiveResearchAgentInputLoadRequestV2.model_validate(record["request"])
        execution_input = LiveResearchAgentExecutionInputV2.model_validate(record["receipt"])
        if load_request.role != role or execution_input.role != role:
            _fail("LIVE_RESEARCH_AGENT_INPUT_ROLE_MISMATCH", "frozen Agent input role drifted")
        work_item = graph.work_items[role_ordinal - 1]
        predecessor_artifacts = self._load_predecessor_objects(graph, load_request)
        self._assert_execution_input(
            graph=graph,
            work_item=work_item,
            request=load_request,
            execution_input=execution_input,
            predecessor_artifacts=predecessor_artifacts,
        )
        return execution_input, load_request

    @staticmethod
    def _assert_proposal_inside_input(
        *,
        graph: _RuntimeGraph,
        role_input: LivePortfolioStrategistInputV2
        | LiveMarketResearcherInputV2
        | LiveGrowthLeadInputV2
        | LiveAccountResearcherInputV2
        | LiveQueryPlanRiskReviewerInputV2
        | LiveExperimentManagerInputV2,
        proposal: LiveHypothesisProposalV2
        | MarketResearchReviewV2
        | GrowthLeadSelectionV2
        | AccountDiscoveryQueryPlanV2
        | QueryPlanRiskReviewV2
        | RoundStrategyProposalV2,
    ) -> None:
        if isinstance(role_input, LivePortfolioStrategistInputV2) and isinstance(
            proposal, LiveHypothesisProposalV2
        ):
            matching_candidates = tuple(
                candidate
                for candidate in role_input.candidate_projections
                if (
                    proposal.catalog_product_ref == candidate.catalog_product_ref
                    and proposal.product_snapshot_ref == candidate.product_snapshot_ref
                    and proposal.product_snapshot_hash == candidate.product_snapshot_hash
                    and proposal.promotion_assessment_ref == candidate.promotion_assessment_ref
                    and proposal.promotion_assessment_hash == candidate.promotion_assessment_hash
                )
            )
            if len(matching_candidates) != 1:
                _fail(
                    "LIVE_RESEARCH_PORTFOLIO_PROPOSAL_EXPANDED",
                    "hypothesis did not select exactly one frozen Catalog candidate",
                )
            candidate = matching_candidates[0]
            allowed_application_scenarios = {
                *candidate.verified_application_facts,
                *candidate.supported_application_inferences,
            }
            allowed_evidence_refs = {
                candidate.promotion_assessment_ref,
                *candidate.evidence_refs,
                *candidate.approved_claim_refs,
            }
            if _matches_blocked_industry(
                proposal.downstream_industry,
                proposal.application_scenario,
                candidate.product_category,
                blocked_industries=role_input.blocked_industries,
            ):
                _fail(
                    "LIVE_RESEARCH_MANDATE_INDUSTRY_GATE_WIDENED",
                    "PortfolioStrategist proposed a Mandate-blocked industry",
                )
            if (
                proposal.application_scenario not in allowed_application_scenarios
                or proposal.target_account_type not in role_input.allowed_target_account_types
                or not set(proposal.geographic_regions).issubset(set(role_input.allowed_regions))
                or not set(proposal.supporting_evidence_refs).issubset(allowed_evidence_refs)
                or not set(role_input.mandate_unknown_codes).issubset(set(proposal.unknown_codes))
                or not set(role_input.safety_risk_codes).issubset(set(proposal.risk_codes))
                or not set(role_input.required_exclusion_terms).issubset(
                    set(proposal.exclusion_terms)
                )
            ):
                _fail(
                    "LIVE_RESEARCH_PORTFOLIO_PROPOSAL_EXPANDED",
                    "hypothesis proposal expanded its Catalog/Mandate truth projection",
                )
            return
        if isinstance(role_input, LiveMarketResearcherInputV2) and isinstance(
            proposal, MarketResearchReviewV2
        ):
            blocked_by_mandate = _matches_blocked_industry(
                role_input.hypothesis_proposal.downstream_industry,
                role_input.hypothesis_proposal.application_scenario,
                proposal.reviewed_downstream_industry,
                proposal.reviewed_application_scenario,
                blocked_industries=role_input.blocked_industries,
            )
            if blocked_by_mandate and (
                proposal.research_fit != MarketResearchFitV2.BLOCK
                or "RESEARCH_DIRECTION_BLOCKED_BY_MANDATE_INDUSTRY" not in proposal.reason_codes
            ):
                _fail(
                    "LIVE_RESEARCH_MANDATE_INDUSTRY_GATE_WIDENED",
                    "MarketResearcher weakened the blocked-industry gate",
                )
            if (
                proposal.hypothesis_proposal_ref != role_input.hypothesis_proposal.proposal_ref
                or proposal.hypothesis_proposal_hash != role_input.hypothesis_proposal_hash
                or proposal.reviewed_application_scenario
                != role_input.hypothesis_proposal.application_scenario
                or proposal.recommended_target_account_type
                not in role_input.allowed_target_account_types
                or not set(proposal.evidence_refs).issubset(
                    set(role_input.catalog_application_evidence_refs)
                )
                or not set(role_input.policy_reason_codes).issubset(set(proposal.reason_codes))
                or not set(role_input.market_unknown_codes).issubset(set(proposal.unknown_codes))
                or not set(role_input.hypothesis_proposal.exclusion_terms).issubset(
                    set(proposal.reviewed_exclusion_terms)
                )
                or _MARKET_RESEARCH_FIT_SEVERITY_V2[proposal.research_fit]
                > _MARKET_RESEARCH_FIT_SEVERITY_V2[role_input.research_policy_ceiling]
            ):
                _fail(
                    "LIVE_RESEARCH_MARKET_GATE_WIDENED",
                    "MarketResearcher proposal weakened its deterministic evidence gate",
                )
            return
        if isinstance(role_input, LiveGrowthLeadInputV2) and isinstance(
            proposal, GrowthLeadSelectionV2
        ):
            selected = proposal.decision == GrowthLeadDecisionV2.SELECT
            blocked_by_mandate = _matches_blocked_industry(
                role_input.hypothesis_proposal.downstream_industry,
                role_input.hypothesis_proposal.application_scenario,
                role_input.market_research_review.reviewed_downstream_industry,
                role_input.market_research_review.reviewed_application_scenario,
                blocked_industries=role_input.blocked_industries,
            )
            if blocked_by_mandate and (
                proposal.decision != GrowthLeadDecisionV2.BLOCK
                or "MANDATE_BLOCKED_INDUSTRY_PRESERVED" not in proposal.reason_codes
            ):
                _fail(
                    "LIVE_RESEARCH_MANDATE_INDUSTRY_GATE_WIDENED",
                    "GrowthLead attempted to select a Mandate-blocked industry",
                )
            if (
                proposal.source_artifact_refs
                != (
                    role_input.hypothesis_artifact_ref,
                    role_input.market_review_artifact_ref,
                )
                or _GROWTH_DECISION_SEVERITY_V2[proposal.decision]
                < _GROWTH_DECISION_SEVERITY_V2[role_input.deterministic_selection_decision]
                or not set(role_input.deterministic_reason_codes).issubset(
                    set(proposal.reason_codes)
                )
                or (
                    selected
                    and (
                        proposal.selected_hypothesis_proposal_ref
                        != role_input.hypothesis_proposal.proposal_ref
                        or proposal.selected_hypothesis_proposal_hash
                        != role_input.hypothesis_proposal_hash
                    )
                )
            ):
                _fail(
                    "LIVE_RESEARCH_GROWTH_GATE_WIDENED",
                    "GrowthLead proposal weakened or changed its deterministic selection gate",
                )
            return
        if isinstance(role_input, LiveAccountResearcherInputV2) and isinstance(
            proposal, AccountDiscoveryQueryPlanV2
        ):
            official_public_lane = (
                role_input.query_intent_codes == ("OFFICIAL_BUYER_EVIDENCE_DISCOVERY",)
                and role_input.allowed_source_types
                == (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
                and role_input.max_pages_per_variant == 1
                and role_input.max_calls_per_variant == 1
                and role_input.max_cost_micros_per_variant == 0
                and role_input.cursor_strategy == "FIRST_PAGE_ONLY"
            )
            if (
                proposal.selected_hypothesis_ref != role_input.selected_hypothesis_ref
                or proposal.selected_hypothesis_hash != role_input.selected_hypothesis_hash
                or proposal.product_snapshot_ref != role_input.product_snapshot_ref
                or proposal.product_snapshot_hash != role_input.product_snapshot_hash
                or proposal.deduplication_key_version != role_input.deduplication_key_version
                or not set(proposal.allowed_regions).issubset(set(role_input.allowed_regions))
                or not set(proposal.allowed_account_types).issubset(
                    set(role_input.allowed_account_types)
                )
                or not set(role_input.expected_unknown_codes).issubset(
                    set(proposal.expected_unknown_codes)
                )
            ):
                _fail(
                    "LIVE_RESEARCH_ACCOUNT_QUERY_PLAN_EXPANDED",
                    "QueryPlan changed its frozen product, hypothesis, region, or account scope",
                )
            if official_public_lane and (
                len(proposal.variants) != 1
                or proposal.total_max_pages != 1
                or proposal.total_max_calls != 1
                or proposal.total_max_cost_micros != 0
                or len(proposal.variants[0].product_terms) != 1
                or len(proposal.variants[0].application_terms) != 1
                or proposal.variants[0].product_terms != (role_input.product_terms[0],)
                or proposal.variants[0].application_terms != (role_input.application_terms[0],)
                or proposal.variants[0].source_types
                != (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
            ):
                _fail(
                    "LIVE_RESEARCH_OFFICIAL_QUERY_PLAN_NOT_NARROW",
                    "official public lane requires exactly one short zero-cost variant",
                )
            for variant in proposal.variants:
                if (
                    variant.intent_code not in role_input.query_intent_codes
                    or not set(variant.product_terms).issubset(set(role_input.product_terms))
                    or not set(variant.application_terms).issubset(
                        set(role_input.application_terms)
                    )
                    or not set(variant.direct_account_role_terms).issubset(
                        set(role_input.direct_account_role_terms)
                    )
                    or not set(variant.negative_terms).issubset(set(role_input.negative_terms))
                    or not set(variant.regions).issubset(set(role_input.allowed_regions))
                    or variant.language != role_input.language
                    or not set(variant.source_types).issubset(set(role_input.allowed_source_types))
                    or not set(variant.source_ids).issubset(set(role_input.allowed_source_ids))
                    or variant.max_pages > role_input.max_pages_per_variant
                    or variant.max_calls > role_input.max_calls_per_variant
                    or variant.max_cost_micros > role_input.max_cost_micros_per_variant
                    or variant.cursor_strategy != role_input.cursor_strategy
                    or not set(variant.evidence_goal_codes).issubset(
                        set(role_input.evidence_goal_codes)
                    )
                    or not set(variant.stop_condition_codes).issubset(
                        set(role_input.stop_condition_codes)
                    )
                ):
                    _fail(
                        "LIVE_RESEARCH_ACCOUNT_QUERY_PLAN_EXPANDED",
                        "QueryPlan variant expanded its deterministic safe projection",
                    )
            if proposal.source_proposals:
                from market_research.research_source_directory import (
                    ResearchSourceAdmissionDecisionV1,
                    admit_research_source_proposal,
                )

                # ResearchSourceAdmission is a control-plane-private ledger.
                # A LIVE Worker must validate Agent proposals only against the
                # exact source ids frozen into its role input; the accepted
                # typed Artifact is the durable proposal for later control-plane
                # review/binding.  Reading or writing that table here would
                # cross the split-role database boundary.
                admitted_source_ids = frozenset(role_input.allowed_source_ids)
                for source_proposal in proposal.source_proposals:
                    admission = admit_research_source_proposal(
                        source_proposal,
                        admitted_source_ids=admitted_source_ids,
                    )
                    if admission.decision is ResearchSourceAdmissionDecisionV1.REJECT:
                        _fail(
                            "LIVE_RESEARCH_SOURCE_PROPOSAL_NOT_ADMITTED",
                            "QueryPlan source proposal failed deterministic admission",
                        )
            _, mandate_cycle = resolve_live_research_official_authorities_v1(
                graph.mandate.portfolio_scope
            )
            monetary_limit_micros = (
                mandate_cycle.monetary_cost_limit_micros if mandate_cycle is not None else 0
            )
            if (
                proposal.total_max_calls > graph.run_input.limits.max_research_provider_calls
                or proposal.total_max_cost_micros > monetary_limit_micros
            ):
                _fail(
                    "LIVE_RESEARCH_ACCOUNT_QUERY_PLAN_EXPANDED",
                    "QueryPlan exceeded TeamRun or Mandate research limits",
                )
            return
        if isinstance(role_input, LiveQueryPlanRiskReviewerInputV2) and isinstance(
            proposal, QueryPlanRiskReviewV2
        ):
            gate = _deterministic_query_plan_gate(
                plan=role_input.query_plan,
                mandate=graph.mandate,
                run_input=graph.run_input,
            )
            if (
                role_input.deterministic_gate_decision != gate.decision
                or role_input.deterministic_blocked_variant_ids != gate.blocked_variant_ids
                or role_input.deterministic_reason_codes != gate.reason_codes
            ):
                _fail(
                    "LIVE_RESEARCH_RISK_GATE_PROJECTION_MISMATCH",
                    "persisted RiskReviewer input no longer matches the deterministic gate",
                )
            _assert_risk_review_preserves_gate(
                review=proposal,
                plan=role_input.query_plan,
                gate=gate,
            )
            return
        if isinstance(role_input, LiveExperimentManagerInputV2) and isinstance(
            proposal, RoundStrategyProposalV2
        ):
            allowed_source_refs = {
                role_input.query_plan_artifact_ref,
                role_input.account_research_artifact_ref,
                role_input.source_verification_summary_ref,
                *role_input.search_run_refs,
                *role_input.candidate_observation_refs,
                *role_input.source_locator_refs,
                *role_input.evidence_index_preparation_refs,
            }
            if role_input.search_stage_receipt_ref is not None:
                allowed_source_refs.add(role_input.search_stage_receipt_ref)
            required_source_refs = {
                role_input.query_plan_artifact_ref,
                role_input.account_research_artifact_ref,
                role_input.source_verification_summary_ref,
            }
            if (
                proposal.metrics_ref != role_input.metrics.metrics_ref
                or proposal.metrics_hash != role_input.metrics.metrics_hash
                or not required_source_refs.issubset(set(proposal.source_artifact_refs))
                or not set(proposal.source_artifact_refs).issubset(allowed_source_refs)
            ):
                _fail(
                    "LIVE_RESEARCH_EXPERIMENT_SCOPE_EXPANDED",
                    "round strategy changed metrics or predecessor/Search refs",
                )
            if proposal.action == RoundStrategyActionV2.ITERATE and not (
                role_input.metrics.round_number < role_input.max_rounds
                and role_input.metrics.provider_has_more
                and role_input.remaining_cost_micros > 0
                and proposal.next_query_plan_ref == role_input.next_query_plan_ref
                and proposal.next_query_plan_hash == role_input.next_query_plan_hash
                and proposal.next_scheduled_window_ref == role_input.next_scheduled_window_ref
            ):
                _fail(
                    "LIVE_RESEARCH_EXPERIMENT_SCOPE_EXPANDED",
                    "ITERATE exceeded frozen round, budget, or next-plan scope",
                )
            return
        _fail(
            "LIVE_RESEARCH_AGENT_PROPOSAL_ROLE_MISMATCH",
            "typed proposal does not match its frozen role input",
        )

    @staticmethod
    def _proposal_reason_codes(
        proposal: LiveHypothesisProposalV2
        | MarketResearchReviewV2
        | GrowthLeadSelectionV2
        | AccountDiscoveryQueryPlanV2
        | QueryPlanRiskReviewV2
        | RoundStrategyProposalV2,
    ) -> tuple[str, ...]:
        if isinstance(proposal, LiveHypothesisProposalV2):
            return ("LIVE_HYPOTHESIS_PROPOSAL_RECORDED",)
        if isinstance(proposal, AccountDiscoveryQueryPlanV2):
            return ("ACCOUNT_DISCOVERY_QUERY_PLAN_RECORDED",)
        return proposal.reason_codes

    @staticmethod
    def _proposal_business_decision(
        proposal: LiveHypothesisProposalV2
        | MarketResearchReviewV2
        | GrowthLeadSelectionV2
        | AccountDiscoveryQueryPlanV2
        | QueryPlanRiskReviewV2
        | RoundStrategyProposalV2,
    ) -> LiveResearchBusinessDecisionV1:
        if isinstance(proposal, (LiveHypothesisProposalV2, AccountDiscoveryQueryPlanV2)):
            return LiveResearchBusinessDecisionV1.PROCEED
        if isinstance(proposal, MarketResearchReviewV2):
            return {
                MarketResearchFitV2.PROCEED: LiveResearchBusinessDecisionV1.PROCEED,
                MarketResearchFitV2.REVIEW: LiveResearchBusinessDecisionV1.REVIEW,
                MarketResearchFitV2.BLOCK: LiveResearchBusinessDecisionV1.BLOCK,
            }[proposal.research_fit]
        if isinstance(proposal, GrowthLeadSelectionV2):
            return {
                GrowthLeadDecisionV2.SELECT: LiveResearchBusinessDecisionV1.PROCEED,
                GrowthLeadDecisionV2.REVIEW: LiveResearchBusinessDecisionV1.REVIEW,
                GrowthLeadDecisionV2.BLOCK: LiveResearchBusinessDecisionV1.BLOCK,
            }[proposal.decision]
        if isinstance(proposal, QueryPlanRiskReviewV2):
            return LiveResearchBusinessDecisionV1(proposal.decision.value)
        return LiveResearchBusinessDecisionV1(proposal.action.value)

    @staticmethod
    def _load_typed_artifact(
        graph: _RuntimeGraph,
        *,
        artifact_ref: str,
        role: LiveResearchTeamRoleV1,
        content_hash: str,
    ) -> AgentArtifact:
        artifact_id = _uuid_ref(artifact_ref, prefix="agent-artifact", field="artifact_ref")
        try:
            artifact = AgentArtifact.objects.select_related("work_item").get(
                id=artifact_id,
                organization=graph.organization,
                team_run=graph.team_run,
                producer_role=role.value,
                status=AgentArtifactStatus.ACCEPTED,
            )
        except AgentArtifact.DoesNotExist as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_AGENT_ARTIFACT_NOT_FOUND",
                "typed Agent Artifact is outside this TeamRun",
            ) from exc
        expected_type = {
            LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER: AccountDiscoveryQueryPlanV2,
            LiveResearchTeamRoleV1.RISK_REVIEWER: QueryPlanRiskReviewV2,
        }[role]
        try:
            proposal = expected_type.model_validate(artifact.structured_payload)
        except ValueError as exc:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_AGENT_ARTIFACT_MISMATCH",
                "typed Agent Artifact payload is invalid",
            ) from exc
        if (
            artifact.artifact_type != _TYPED_ARTIFACT_TYPES_V2[role]
            or artifact.content_hash != content_hash
            or canonical_live_research_agent_hash(proposal) != content_hash
            or artifact.work_item.status != TeamWorkItemStatus.SUCCEEDED
            or artifact.work_item.output_artifact_ids != [str(artifact.id)]
        ):
            _fail("LIVE_RESEARCH_AGENT_ARTIFACT_MISMATCH", "typed Agent Artifact drifted")
        return artifact

    def _assert_role_request(
        self,
        graph: _RuntimeGraph,
        request: LiveResearchRoleExecutionRequestV1
        | LiveResearchRoleDispositionRequestV1
        | LiveResearchAgentInputLoadRequestV2
        | LiveResearchAgentProposalWriteV2
        | LiveResearchAgentStageApplyRequestV2,
    ) -> tuple[TeamWorkItem, LiveResearchRoleDirectiveV1]:
        if request.role_ordinal != _role_ordinal(request.role):
            _fail("LIVE_RESEARCH_ROLE_ORDER_MISMATCH", "role ordinal drifted")
        work_item = graph.work_items[request.role_ordinal - 1]
        admission = _admission_from_usage(graph.team_run)
        directive = admission.role_directives[request.role_ordinal - 1]
        if (
            request.organization_id != graph.run_input.organization_id
            or request.team_run_id != graph.run_input.team_run_id
            or request.work_item_ref != _work_item_ref(work_item.id)
            or request.role.value != work_item.assigned_role
            or directive.role != request.role
            or directive.work_item_ref != request.work_item_ref
        ):
            _fail("LIVE_RESEARCH_ROLE_SCOPE_MISMATCH", "role request crossed scope")
        return work_item, directive

    @staticmethod
    def _assert_role_prefix(graph: _RuntimeGraph, role_ordinal: int) -> None:
        entries = _timeline_entries(graph.team_run)
        if (
            len(entries) != role_ordinal - 1
            or tuple(value.role for value in entries)
            != (LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[: role_ordinal - 1])
        ):
            _fail("LIVE_RESEARCH_TIMELINE_PREFIX_MISMATCH", "role timeline is not canonical")

    @staticmethod
    def _assert_predecessor_lineage(
        graph: _RuntimeGraph,
        request: LiveResearchRoleExecutionRequestV1
        | LiveResearchAgentInputLoadRequestV2
        | LiveResearchAgentProposalWriteV2,
    ) -> None:
        # Mirror the coordinator allowlist without trusting refs supplied by the
        # Activity request. SourceVerifier deliberately receives no upstream
        # Agent conclusion.
        allowed = {
            LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST: (),
            LiveResearchTeamRoleV1.MARKET_RESEARCHER: (
                LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
            ),
            LiveResearchTeamRoleV1.GROWTH_LEAD: (
                LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                LiveResearchTeamRoleV1.MARKET_RESEARCHER,
            ),
            LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER: (LiveResearchTeamRoleV1.GROWTH_LEAD,),
            LiveResearchTeamRoleV1.RISK_REVIEWER: (LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,),
            LiveResearchTeamRoleV1.SOURCE_VERIFIER: (),
            LiveResearchTeamRoleV1.EXPERIMENT_MANAGER: (
                LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                LiveResearchTeamRoleV1.RISK_REVIEWER,
                LiveResearchTeamRoleV1.SOURCE_VERIFIER,
            ),
            LiveResearchTeamRoleV1.CONTENT_SPECIALIST: (
                LiveResearchTeamRoleV1.GROWTH_LEAD,
                LiveResearchTeamRoleV1.SOURCE_VERIFIER,
                LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
            ),
            LiveResearchTeamRoleV1.ENGAGEMENT_AGENT: (
                LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
                LiveResearchTeamRoleV1.CONTENT_SPECIALIST,
            ),
        }[request.role]
        entries = _timeline_entries(graph.team_run)
        selected = tuple(
            value
            for value in entries
            if value.role in allowed and value.disposition == LiveResearchRoleDispositionV1.RUN
        )
        expected_artifacts = tuple(
            value.artifact_ref for value in selected if value.artifact_ref is not None
        )
        expected_applications = tuple(
            value.application_ref for value in selected if value.application_ref is not None
        )
        if (
            request.predecessor_artifact_refs != expected_artifacts
            or request.predecessor_application_refs != expected_applications
        ):
            _fail("LIVE_RESEARCH_PREDECESSOR_LINEAGE_MISMATCH", "handoff refs drifted")
        artifact_ids = [
            _uuid_ref(value, prefix="agent-artifact", field="predecessor_artifact_refs")
            for value in expected_artifacts
        ]
        application_ids = [
            _uuid_ref(
                value,
                prefix="artifact-application",
                field="predecessor_application_refs",
            )
            for value in expected_applications
        ]
        if (
            len(artifact_ids)
            != AgentArtifact.objects.filter(
                id__in=artifact_ids,
                team_run=graph.team_run,
                status=AgentArtifactStatus.ACCEPTED,
            ).count()
            or len(application_ids)
            != ArtifactApplication.objects.filter(
                id__in=application_ids,
                artifact__team_run=graph.team_run,
            ).count()
        ):
            _fail("LIVE_RESEARCH_PREDECESSOR_LINEAGE_MISMATCH", "handoff objects are absent")

    @staticmethod
    def _append_timeline_entry(
        team_run: TeamRun,
        *,
        idempotency_key: str,
        request_hash: str,
        request: dict[str, JsonValue],
        entry: LiveResearchRoleTimelineEntryV1,
    ) -> None:
        usage = dict(team_run.usage)
        ledger = dict(usage[LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1])
        entries = list(ledger["entries"])
        entries.append(
            {
                "idempotency_key": idempotency_key,
                "request_hash": request_hash,
                "request": request,
                "entry": entry.model_dump(mode="json"),
            }
        )
        ledger["entries"] = entries
        usage[LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1] = ledger
        team_run.usage = usage
        team_run.save(update_fields=["usage", "updated_at"])


__all__ = [
    "DjangoPostgresLiveResearchTeamRuntimePortV1",
    "LiveResearchAgentInputProjectionServiceV2",
    "LiveResearchAdmissionPolicyV1",
    "LiveResearchSubjectResolverV1",
    "LiveResearchTeamPersistenceConflict",
    "ResolvedLiveResearchSubjectV1",
    "canonical_live_research_initial_cycle_result_refs_v2",
]
