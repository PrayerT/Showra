"""Read-only acceptance audit for one formal Agent-led LIVE research TeamRun.

The auditor never dispatches a command, starts a Workflow, invokes a model or
calls a research Provider.  It reads the immutable PostgreSQL ledgers and, only
after a completed TeamRun exists, queries Temporal visibility/snapshot state.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from pydantic import BaseModel, ValidationError

from journeys.models import (
    CampaignDeliveryAuthorization,
    DeliveryAttempt,
    EngagementEvent,
    ProspectJourney,
    SmtpDeliveryLedgerEntry,
)
from market_research.models import (
    LiveShadowStudy,
    QualificationEvidenceLink,
    SearchRun,
    ShadowQualificationDecision,
)
from portfolio.models import ProductMarketHypothesis
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

from .config import RuntimeConnectionSettings
from .journey_contracts import canonical_payload_hash
from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoverySourceTypeV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    MarketResearchReviewV2,
    QueryPlanRiskReviewV2,
    RoundStrategyProposalV2,
    canonical_live_research_agent_hash,
)
from .live_research_exact_search_contracts import (
    LiveResearchExactSearchPreparationLedgerEntryV1,
)
from .live_research_official_document_authority import (
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
    resolve_live_research_official_authorities_v1,
)
from .live_research_official_search import (
    LiveResearchOfficialExecutionAdmissionV1,
    LiveResearchOfficialSearchExecutionResultV1,
)
from .live_research_supervisor_contracts import (
    LiveResearchSupervisorSnapshotV1,
    canonical_live_research_team_result_hash_v1,
    live_research_team_result_ref_v1,
)
from .live_research_team_agents import (
    LiveResearchAgentArtifactRefV2,
    LiveResearchAgentStageApplicationV2,
    LiveResearchSearchStageReceiptV2,
)
from .live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunAdmissionV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTimelineV1,
)
from .live_research_team_dispatcher import LiveResearchSupervisorDispatcherV1
from .live_research_team_django_port import (
    LIVE_RESEARCH_ADMISSION_USAGE_KEY_V1,
    LIVE_RESEARCH_AGENT_APPLICATIONS_USAGE_KEY_V2,
    LIVE_RESEARCH_AGENT_ARTIFACTS_USAGE_KEY_V2,
    LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
    LIVE_RESEARCH_RESULT_USAGE_KEY_V1,
    LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
    LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1,
    _LiveResearchOfficialExecutionAttemptV1,
)
from .runtime import connect_runtime_client, describe_workflow_execution
from .source_verifier_contracts import (
    SOURCE_VERIFICATION,
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierProposalStatusV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierRunAdmissionV3,
    SourceVerifierRunInputV3,
    assert_source_verifier_artifact_evidence_boundary_v3,
)
from .source_verifier_django_port import (
    SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3,
    SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3,
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3,
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
)

LIVE_RESEARCH_ACCEPTANCE_AUDIT_SCHEMA_V1 = "showra.growth.live-research-acceptance-audit.v1"

_TYPED_ARTIFACT_MODELS: dict[str, type[BaseModel]] = {
    "LIVE_HYPOTHESIS_PROPOSAL": LiveHypothesisProposalV2,
    "MARKET_RESEARCH_REVIEW": MarketResearchReviewV2,
    "GROWTH_LEAD_SELECTION": GrowthLeadSelectionV2,
    "ACCOUNT_DISCOVERY_QUERY_PLAN": AccountDiscoveryQueryPlanV2,
    "QUERY_PLAN_RISK_REVIEW": QueryPlanRiskReviewV2,
    "ROUND_STRATEGY_PROPOSAL": RoundStrategyProposalV2,
}
_EXPECTED_APPLICATION_TYPES = {
    role.value: f"APPLY_{role.value}_PROPOSAL_V2"
    for role in (
        LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        LiveResearchTeamRoleV1.MARKET_RESEARCHER,
        LiveResearchTeamRoleV1.GROWTH_LEAD,
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        LiveResearchTeamRoleV1.RISK_REVIEWER,
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
    )
}
_EXPECTED_APPLICATION_TYPES[LiveResearchTeamRoleV1.SOURCE_VERIFIER.value] = (
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3
)
_REQUIRED_BUYER_PREDICATES = (
    SourceVerifierQualificationPredicateV3.DIRECT_ACCOUNT_ROLE,
    SourceVerifierQualificationPredicateV3.MAKE_OR_BUY,
)


def _failure(failures: list[str], code: str) -> None:
    if code not in failures:
        failures.append(code)


def _expect(
    checks: dict[str, bool],
    failures: list[str],
    name: str,
    value: bool,
    code: str,
) -> None:
    checks[name] = bool(value)
    if not value:
        _failure(failures, code)


def _verified_official_evidence_result_refs(
    *,
    citation_refs: tuple[str, ...],
    indexed_visible_refs: tuple[str, ...],
    official_chain_valid: bool,
    source_verifier_chain_valid: bool,
) -> tuple[str, ...] | None:
    """Return only the evidence refs proven by both official and verifier lineage.

    The formal finalizer appends the de-duplicated official citation snapshot
    refs after the result, Artifact, and application refs.  Exact set
    reconciliation with the independently admitted SourceVerifier index keeps
    this audit from accepting an arbitrary extra ``TeamRun.result_refs`` value.
    """

    if not official_chain_valid or not source_verifier_chain_valid:
        return None
    canonical_citations = tuple(dict.fromkeys(citation_refs))
    canonical_indexed = tuple(dict.fromkeys(indexed_visible_refs))
    if not canonical_citations or set(canonical_citations) != set(canonical_indexed):
        return None
    return canonical_citations


def _final_result_refs_are_exact(
    *,
    actual_refs: object,
    result_ref: str,
    artifact_refs: tuple[str, ...],
    application_refs: tuple[str, ...],
    buyer_evidence_refs: tuple[str, ...] | None,
) -> bool:
    """Reject missing, reordered, or additional refs in the terminal ledger."""

    if not isinstance(actual_refs, list) or buyer_evidence_refs is None:
        return False
    expected_refs = [
        result_ref,
        *artifact_refs,
        *application_refs,
        *buyer_evidence_refs,
    ]
    return actual_refs == expected_refs


def _supervisor_current_success_matches_database(
    snapshot: LiveResearchSupervisorSnapshotV1,
    database_report: Mapping[str, Any],
    *,
    root_workflow_id: str,
) -> bool:
    """Validate the exact current successful child, excluding history counters."""

    binding = database_report.get("binding")
    team_run = database_report.get("team_run")
    if not isinstance(binding, Mapping) or not isinstance(team_run, Mapping):
        return False
    team_run_ref = f"team-run:{database_report.get('team_run_id')}"
    return bool(
        snapshot.organization_id == f"organization:{database_report.get('organization_id')}"
        and snapshot.team_id == f"company-growth-team:{binding.get('team_id')}"
        and snapshot.runtime_binding_id
        == f"runtime-binding:{database_report.get('runtime_binding_id')}"
        and snapshot.activation_epoch == binding.get("activation_epoch")
        and snapshot.binding_generation == binding.get("generation")
        and snapshot.supervisor_workflow_id == root_workflow_id
        and snapshot.status.value == "WAITING"
        and snapshot.active_child_workflow_id is None
        and snapshot.active_team_run_id is None
        and snapshot.pending_wake_count == 0
        and not snapshot.pause_requested
        and not snapshot.stop_requested
        and snapshot.completed_team_runs >= 1
        and snapshot.last_team_run_id == team_run_ref
        and snapshot.last_team_run_result_ref == live_research_team_result_ref_v1(team_run_ref)
        and snapshot.last_team_run_outcome == LiveResearchTeamOutcomeV1.NOOP
        and snapshot.last_team_run_result_hash == team_run.get("canonical_result_hash")
        and snapshot.last_failure_reason_code is None
        and snapshot.supervisor_provider_call_count == 0
        and snapshot.provider_send_count == 0
        and snapshot.customer_side_effect_count == 0
        and snapshot.external_side_effect_count == 0
    )


def _supervisor_failure_history_is_consistent(
    *,
    failed_child_workflows: int,
    persisted_failed_team_runs: int,
) -> bool:
    """Treat persisted failed TeamRuns as a lower bound for all failed children.

    The Supervisor counter also includes failed ProductTruth children, including
    failures that occur before a bounded TeamRun row exists.  It therefore must
    not be required to equal the narrower PostgreSQL TeamRun count.
    """

    return 0 <= persisted_failed_team_runs <= failed_child_workflows


def _single_list_receipt(
    usage: Mapping[str, Any],
    key: str,
    failures: list[str],
) -> Mapping[str, Any] | None:
    values = usage.get(key)
    if not isinstance(values, list) or len(values) != 1:
        _failure(failures, f"{key.upper()}_CARDINALITY_INVALID")
        return None
    record = values[0]
    if not isinstance(record, Mapping) or not isinstance(record.get("receipt"), Mapping):
        _failure(failures, f"{key.upper()}_RECEIPT_INVALID")
        return None
    return record["receipt"]


def _single_dict_receipt(
    usage: Mapping[str, Any],
    key: str,
    failures: list[str],
) -> Mapping[str, Any] | None:
    values = usage.get(key)
    if not isinstance(values, Mapping) or len(values) != 1:
        _failure(failures, f"{key.upper()}_CARDINALITY_INVALID")
        return None
    record = next(iter(values.values()))
    if not isinstance(record, Mapping) or not isinstance(record.get("receipt"), Mapping):
        _failure(failures, f"{key.upper()}_RECEIPT_INVALID")
        return None
    return record["receipt"]


def _typed_model(
    model: type[BaseModel],
    value: object,
    failures: list[str],
    code: str,
) -> BaseModel | None:
    try:
        return model.model_validate(value)
    except (TypeError, ValueError, ValidationError):
        _failure(failures, code)
        return None


def _empty_database_report(
    *,
    organization_id: UUID,
    binding: TeamRuntimeBinding | None,
    failures: list[str],
) -> dict[str, Any]:
    return {
        "state": "PENDING",
        "organization_id": str(organization_id),
        "runtime_binding_id": str(binding.id) if binding else None,
        "team_run_id": None,
        "team_run_count": 0,
        "checks": {},
        "failures": failures,
    }


def collect_live_research_database_audit_v1(
    *,
    organization_id: UUID,
    runtime_binding_id: UUID,
    team_run_id: UUID | None = None,
) -> dict[str, Any]:
    """Collect one consistent PostgreSQL snapshot without acquiring write locks."""

    failures: list[str] = []
    checks: dict[str, bool] = {}
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
        binding = (
            TeamRuntimeBinding.objects.select_related("team", "mandate")
            .filter(id=runtime_binding_id, organization_id=organization_id)
            .first()
        )
        if binding is None:
            _failure(failures, "RUNTIME_BINDING_NOT_FOUND")
            return _empty_database_report(
                organization_id=organization_id,
                binding=None,
                failures=failures,
            )
        run_query = TeamRun.objects.filter(
            organization_id=organization_id,
            runtime_binding=binding,
        )
        team_run_count = run_query.count()
        run_history = list(
            run_query.order_by("created_at", "id").values(
                "id",
                "status",
                "outcome",
                "error_code",
                "created_at",
            )
        )
        if team_run_id is not None:
            run_query = run_query.filter(id=team_run_id)
        team_run = run_query.order_by("-created_at", "-id").first()
        if team_run is None:
            _failure(failures, "TEAM_RUN_NOT_FOUND")
            report = _empty_database_report(
                organization_id=organization_id,
                binding=binding,
                failures=failures,
            )
            report["team_run_count"] = team_run_count
            report["team_run_history"] = [
                {
                    "team_run_id": str(item["id"]),
                    "status": item["status"],
                    "outcome": item["outcome"] or None,
                    "error_code": item["error_code"] or None,
                    "created_at": item["created_at"].isoformat(),
                }
                for item in run_history
            ]
            report["binding"] = {
                "desired_state": binding.desired_state,
                "observed_state": binding.observed_state,
                "execution_profile": binding.execution_profile,
                "workflow_id": binding.workflow_id,
            }
            return report

        usage = team_run.usage if isinstance(team_run.usage, Mapping) else {}
        run_input = _typed_model(
            LiveResearchTeamRunInputV1,
            usage.get("run_input"),
            failures,
            "TEAM_RUN_INPUT_INVALID",
        )
        admission = _typed_model(
            LiveResearchTeamRunAdmissionV1,
            usage.get(LIVE_RESEARCH_ADMISSION_USAGE_KEY_V1),
            failures,
            "TEAM_ADMISSION_INVALID",
        )
        result = _typed_model(
            LiveResearchTeamRunResultV1,
            usage.get(LIVE_RESEARCH_RESULT_USAGE_KEY_V1),
            failures,
            "TEAM_RESULT_INVALID",
        )

        timeline_values = usage.get(LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1)
        timeline = None
        if isinstance(timeline_values, Mapping) and isinstance(
            timeline_values.get("entries"), list
        ):
            entries = []
            for record in timeline_values["entries"]:
                if not isinstance(record, Mapping):
                    _failure(failures, "TEAM_TIMELINE_INVALID")
                    break
                entry = _typed_model(
                    LiveResearchRoleTimelineEntryV1,
                    record.get("entry"),
                    failures,
                    "TEAM_TIMELINE_INVALID",
                )
                if entry is None:
                    break
                entries.append(entry)
            if len(entries) == 9:
                try:
                    timeline = LiveResearchTeamTimelineV1(
                        entries=tuple(entries),
                        model_request_count=sum(item.model_request_count for item in entries),
                        research_provider_call_count=sum(
                            item.research_provider_call_count for item in entries
                        ),
                    )
                except (TypeError, ValueError, ValidationError):
                    _failure(failures, "TEAM_TIMELINE_INVALID")
        else:
            _failure(failures, "TEAM_TIMELINE_INVALID")

        _expect(
            checks,
            failures,
            "exact_team_run_selected",
            team_run_id is not None and team_run.id == team_run_id,
            "EXACT_TEAM_RUN_ID_REQUIRED",
        )
        _expect(
            checks,
            failures,
            "binding_scope",
            bool(
                binding.execution_mode == ExecutionMode.LIVE
                and binding.execution_profile == ExecutionProfile.LIVE_SHADOW
                and binding.desired_state == RuntimeDesiredState.RUNNING
                and binding.observed_state == RuntimeObservedState.RUNNING
                and binding.team_id == team_run.team_id
                and binding.mandate_id == team_run.mandate_id
                and binding.mandate_version == team_run.mandate_version
            ),
            "RUNTIME_BINDING_SCOPE_INVALID",
        )
        _expect(
            checks,
            failures,
            "team_run_terminal_noop",
            bool(
                team_run.status == TeamRunStatus.COMPLETED
                and team_run.outcome == TeamRunOutcome.NOOP
                and team_run.execution_mode == ExecutionMode.LIVE
                and not team_run.simulation
                and team_run.scenario_id is None
                and team_run.completed_at is not None
                and not team_run.error_code
            ),
            "TEAM_RUN_NOT_COMPLETED_NOOP",
        )
        if isinstance(run_input, LiveResearchTeamRunInputV1):
            try:
                current_authority, current_cycle_authority = (
                    resolve_live_research_official_authorities_v1(binding.mandate.portfolio_scope)
                )
                authority_valid = bool(
                    run_input.organization_id == f"organization:{organization_id}"
                    and run_input.runtime_binding_id == f"runtime-binding:{binding.id}"
                    and run_input.team_run_id == f"team-run:{team_run.id}"
                    and run_input.team_id == f"company-growth-team:{binding.team_id}"
                    and run_input.activation_epoch == binding.activation_epoch
                    and run_input.binding_generation == binding.generation
                    and run_input.mandate_version == binding.mandate_version
                    and run_input.official_public_document_fetch_authority == current_authority
                    and run_input.official_public_document_fetch_authority_hash
                    == current_authority.content_hash
                    and run_input.official_research_cycle_authority == current_cycle_authority
                    and run_input.official_research_cycle_authority_hash
                    == (
                        current_cycle_authority.content_hash
                        if current_cycle_authority is not None
                        else None
                    )
                    and run_input.product_truth_receipt is not None
                )
            except ValueError:
                authority_valid = False
            _expect(
                checks,
                failures,
                "mandate_product_truth_authority_fence",
                authority_valid,
                "MANDATE_PRODUCT_TRUTH_AUTHORITY_FENCE_INVALID",
            )

        work_items = list(team_run.work_items.order_by("priority", "id"))
        expected_roles = tuple(role.value for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1)
        actual_roles = tuple(item.assigned_role for item in work_items)
        expected_statuses = (
            *(TeamWorkItemStatus.SUCCEEDED for _ in range(7)),
            TeamWorkItemStatus.SKIPPED,
            TeamWorkItemStatus.SKIPPED,
        )
        _expect(
            checks,
            failures,
            "nine_role_work_items",
            bool(
                len(work_items) == 9
                and actual_roles == expected_roles
                and tuple(item.priority for item in work_items) == tuple(range(1, 10))
                and tuple(item.status for item in work_items) == expected_statuses
                and tuple(item.attempt_count for item in work_items) == (1,) * 7 + (0, 0)
                and all(item.max_attempts == 1 for item in work_items)
            ),
            "NINE_ROLE_WORK_ITEM_SET_INVALID",
        )

        artifacts = list(
            AgentArtifact.objects.filter(team_run=team_run)
            .select_related("work_item")
            .order_by("work_item__priority", "id")
        )
        applications = list(
            ArtifactApplication.objects.filter(artifact__team_run=team_run)
            .select_related("artifact", "artifact__work_item")
            .order_by("artifact__work_item__priority", "id")
        )
        artifact_roles = tuple(item.producer_role for item in artifacts)
        expected_artifact_roles = expected_roles[:7]
        typed_payloads: dict[str, BaseModel] = {}
        typed_payloads_valid = True
        for artifact in artifacts:
            model = _TYPED_ARTIFACT_MODELS.get(artifact.artifact_type)
            if model is None:
                if artifact.artifact_type != SOURCE_VERIFICATION:
                    typed_payloads_valid = False
                continue
            parsed = _typed_model(
                model,
                artifact.structured_payload,
                failures,
                "TYPED_AGENT_ARTIFACT_INVALID",
            )
            if parsed is None or artifact.content_hash != canonical_live_research_agent_hash(
                parsed
            ):
                typed_payloads_valid = False
                continue
            typed_payloads[artifact.producer_role] = parsed
        application_types_valid = all(
            application.application_type
            == _EXPECTED_APPLICATION_TYPES.get(application.artifact.producer_role)
            for application in applications
        )
        artifact_ledger = usage.get(LIVE_RESEARCH_AGENT_ARTIFACTS_USAGE_KEY_V2)
        application_ledger = usage.get(LIVE_RESEARCH_AGENT_APPLICATIONS_USAGE_KEY_V2)
        ledger_artifact_refs: list[str] = []
        ledger_application_refs: list[str] = []
        ledgers_valid = bool(
            isinstance(artifact_ledger, list)
            and len(artifact_ledger) == 6
            and isinstance(application_ledger, list)
            and len(application_ledger) == 6
        )
        if ledgers_valid:
            try:
                ledger_artifact_refs = [
                    LiveResearchAgentArtifactRefV2.model_validate(record["receipt"]).artifact_ref
                    for record in artifact_ledger
                ]
                ledger_application_refs = [
                    LiveResearchAgentStageApplicationV2.model_validate(
                        record["receipt"]
                    ).application_ref
                    for record in application_ledger
                ]
            except (KeyError, TypeError, ValueError, ValidationError):
                ledgers_valid = False
        expected_typed_artifact_refs = {
            f"agent-artifact:{artifact.id}"
            for artifact in artifacts
            if artifact.producer_role != LiveResearchTeamRoleV1.SOURCE_VERIFIER.value
        }
        expected_typed_application_refs = {
            f"artifact-application:{application.id}"
            for application in applications
            if application.artifact.producer_role != LiveResearchTeamRoleV1.SOURCE_VERIFIER.value
        }
        ledgers_valid = bool(
            ledgers_valid
            and set(ledger_artifact_refs) == expected_typed_artifact_refs
            and set(ledger_application_refs) == expected_typed_application_refs
        )
        _expect(
            checks,
            failures,
            "seven_artifacts_and_applications",
            bool(
                len(artifacts) == 7
                and len(applications) == 7
                and artifact_roles == expected_artifact_roles
                and all(item.status == AgentArtifactStatus.ACCEPTED for item in artifacts)
                and all(len(item.applications.all()) == 1 for item in artifacts)
                and application_types_valid
                and typed_payloads_valid
                and len(typed_payloads) == 6
                and ledgers_valid
            ),
            "SEVEN_ARTIFACT_APPLICATION_SET_INVALID",
        )

        market = typed_payloads.get(LiveResearchTeamRoleV1.MARKET_RESEARCHER.value)
        growth = typed_payloads.get(LiveResearchTeamRoleV1.GROWTH_LEAD.value)
        plan = typed_payloads.get(LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER.value)
        risk = typed_payloads.get(LiveResearchTeamRoleV1.RISK_REVIEWER.value)
        _expect(
            checks,
            failures,
            "agent_business_gates",
            bool(
                isinstance(market, MarketResearchReviewV2)
                and market.research_fit.value == "PROCEED"
                and isinstance(growth, GrowthLeadSelectionV2)
                and growth.decision.value == "SELECT"
                and isinstance(risk, QueryPlanRiskReviewV2)
                and risk.decision.value == "ALLOW"
            ),
            "AGENT_BUSINESS_GATE_NOT_PROCEED_SELECT_ALLOW",
        )
        official_variant = None
        if isinstance(plan, AccountDiscoveryQueryPlanV2):
            official_variant = next(
                (
                    variant
                    for variant in plan.variants
                    if variant.intent_code == "OFFICIAL_BUYER_EVIDENCE_DISCOVERY"
                ),
                None,
            )
        _expect(
            checks,
            failures,
            "sparse_official_query_variant",
            bool(
                official_variant is not None
                and len(official_variant.product_terms) == 1
                and len(official_variant.application_terms) == 1
                and official_variant.source_types
                == (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
                and official_variant.max_calls == 1
                and official_variant.max_pages == 1
                and official_variant.max_cost_micros == 0
            ),
            "OFFICIAL_QUERY_VARIANT_NOT_SPARSE",
        )

        official_admission = _typed_model(
            LiveResearchOfficialExecutionAdmissionV1,
            _single_list_receipt(
                usage,
                LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
                failures,
            ),
            failures,
            "OFFICIAL_EXECUTION_ADMISSION_INVALID",
        )
        official_attempt = _typed_model(
            _LiveResearchOfficialExecutionAttemptV1,
            _single_list_receipt(
                usage,
                LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
                failures,
            ),
            failures,
            "OFFICIAL_EXECUTION_ATTEMPT_INVALID",
        )
        official_result = _typed_model(
            LiveResearchOfficialSearchExecutionResultV1,
            _single_list_receipt(
                usage,
                LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
                failures,
            ),
            failures,
            "OFFICIAL_SEARCH_RESULT_INVALID",
        )
        search_stage = _typed_model(
            LiveResearchSearchStageReceiptV2,
            _single_list_receipt(
                usage,
                LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
                failures,
            ),
            failures,
            "SEARCH_STAGE_RECEIPT_INVALID",
        )
        exact_preparation = _typed_model(
            LiveResearchExactSearchPreparationLedgerEntryV1,
            _single_list_receipt(
                usage,
                LIVE_RESEARCH_EXACT_SEARCH_PREPARATIONS_USAGE_KEY_V1,
                failures,
            ),
            failures,
            "EXACT_SEARCH_PREPARATION_INVALID",
        )

        bundle = (
            official_result.official_evidence
            if isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
            else None
        )
        official_chain_valid = bool(
            isinstance(official_admission, LiveResearchOfficialExecutionAdmissionV1)
            and official_admission.admitted
            and isinstance(official_attempt, _LiveResearchOfficialExecutionAttemptV1)
            and isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
            and isinstance(search_stage, LiveResearchSearchStageReceiptV2)
            and isinstance(
                exact_preparation,
                LiveResearchExactSearchPreparationLedgerEntryV1,
            )
            and isinstance(plan, AccountDiscoveryQueryPlanV2)
            and official_result.query_plan_ref == plan.plan_ref
            and official_result.query_plan_hash == canonical_live_research_agent_hash(plan)
            and official_admission.query_plan_ref == official_result.query_plan_ref
            and official_admission.query_plan_hash == official_result.query_plan_hash
            and not exact_preparation.execution_admitted
            and not exact_preparation.preparation_receipt.execution_admitted
            and official_result.discovery_provider_call_count == 1
            and 1 <= official_result.source_fetch_attempt_count <= 6
            and official_result.research_provider_call_count
            == 1 + official_result.source_fetch_attempt_count
            and official_result.source_fetch_verified_document_count >= 1
            and official_result.selected_target is not None
            and bundle is not None
            and bundle.receipt_durable
            and bundle.receipt_key_scope == "CONFIGURED_DURABLE"
            and bundle.provider_receipt_verified
            and bundle.official_route_verified
            and all(
                item.receipt_durable
                and item.receipt_key_scope == "CONFIGURED_DURABLE"
                and item.provider_receipt_verified
                and item.official_route_verified
                for item in official_result.verified_evidence_bundles
            )
            and urlparse(bundle.exact_source_uri).hostname == OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1
            and official_result.candidate_region_scope_status == "UNKNOWN"
            and official_result.candidate_identity_status == "UNVERIFIED"
            and search_stage.admitted
            and search_stage.candidate_region_scope_status == "UNKNOWN"
            and search_stage.candidate_identity_status == "UNVERIFIED"
            and search_stage.research_provider_call_count
            == official_result.research_provider_call_count
            and official_admission.admission_ref == search_stage.official_execution_admission_ref
            and official_admission.admission_hash == search_stage.official_execution_admission_hash
            and official_attempt.execution_admission_ref == official_admission.admission_ref
            and official_result.source_fetch_attempt_count
            <= official_admission.source_fetch_attempt_limit
            and official_result.research_provider_call_count
            <= official_attempt.network_operation_limit
        )
        _expect(
            checks,
            failures,
            "official_receipt_chain",
            official_chain_valid,
            "OFFICIAL_RECEIPT_CHAIN_INVALID",
        )

        source_admission_record = usage.get(SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3)
        source_run_input = source_admission = source_index = None
        if isinstance(source_admission_record, Mapping):
            source_run_input = _typed_model(
                SourceVerifierRunInputV3,
                source_admission_record.get("run_input"),
                failures,
                "SOURCE_VERIFIER_RUN_INPUT_INVALID",
            )
            source_admission = _typed_model(
                SourceVerifierRunAdmissionV3,
                source_admission_record.get("admission"),
                failures,
                "SOURCE_VERIFIER_ADMISSION_INVALID",
            )
            source_index = _typed_model(
                SourceVerifierEvidenceIndexV3,
                source_admission_record.get("evidence_index"),
                failures,
                "SOURCE_VERIFIER_EVIDENCE_INDEX_INVALID",
            )
        else:
            _failure(failures, "SOURCE_VERIFIER_ADMISSION_MISSING")
        source_artifact = next(
            (item for item in artifacts if item.producer_role == "SOURCE_VERIFIER"),
            None,
        )
        source_payload = None
        if source_artifact is not None:
            source_payload = _typed_model(
                SourceVerificationArtifactV3,
                source_artifact.structured_payload,
                failures,
                "SOURCE_VERIFIER_ARTIFACT_INVALID",
            )
        source_application_receipt = _typed_model(
            SourceVerifierApplicationReceiptV3,
            _single_dict_receipt(
                usage,
                SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3,
                failures,
            ),
            failures,
            "SOURCE_VERIFIER_APPLICATION_RECEIPT_INVALID",
        )
        source_artifact_receipt = _single_dict_receipt(
            usage,
            SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3,
            failures,
        )
        source_application = next(
            (
                item
                for item in applications
                if item.artifact.producer_role == LiveResearchTeamRoleV1.SOURCE_VERIFIER.value
            ),
            None,
        )
        boundary_valid = False
        if isinstance(source_payload, SourceVerificationArtifactV3) and isinstance(
            source_index, SourceVerifierEvidenceIndexV3
        ):
            try:
                assert_source_verifier_artifact_evidence_boundary_v3(
                    source_payload,
                    source_index,
                )
                boundary_valid = True
            except ValueError:
                boundary_valid = False
        proposal_map = (
            {item.predicate: item for item in source_payload.predicate_proposals}
            if isinstance(source_payload, SourceVerificationArtifactV3)
            else {}
        )
        required_supported = all(
            predicate in proposal_map
            and proposal_map[predicate].status == SourceVerifierProposalStatusV3.SUPPORTED
            and bool(proposal_map[predicate].evidence_snapshot_refs)
            for predicate in _REQUIRED_BUYER_PREDICATES
        )
        source_chain_valid = bool(
            isinstance(run_input, LiveResearchTeamRunInputV1)
            and isinstance(source_run_input, SourceVerifierRunInputV3)
            and isinstance(source_admission, SourceVerifierRunAdmissionV3)
            and source_admission.admitted
            and isinstance(source_admission_record, Mapping)
            and source_admission_record.get("input_hash")
            == canonical_payload_hash(source_run_input)
            and source_run_input.organization_id == run_input.organization_id
            and source_run_input.team_run_id == run_input.team_run_id
            and source_run_input.runtime_binding_id == run_input.runtime_binding_id
            and source_run_input.activation_epoch == run_input.activation_epoch
            and source_run_input.binding_generation == run_input.binding_generation
            and source_run_input.limits.activity_attempts == 1
            and source_admission.organization_id == source_run_input.organization_id
            and source_admission.team_run_id == source_run_input.team_run_id
            and source_admission.evidence_index_ref == source_run_input.evidence_index_ref
            and source_admission.evidence_index_hash == source_run_input.evidence_index_hash
            and isinstance(source_index, SourceVerifierEvidenceIndexV3)
            and bundle is not None
            and source_index == bundle.evidence_index
            and isinstance(source_payload, SourceVerificationArtifactV3)
            and source_payload.schema_version == SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3
            and source_artifact is not None
            and source_artifact.content_hash == canonical_payload_hash(source_payload)
            and isinstance(source_artifact_receipt, Mapping)
            and source_artifact_receipt.get("artifact_ref")
            == f"agent-artifact:{source_artifact.id}"
            and source_artifact_receipt.get("content_hash") == source_artifact.content_hash
            and isinstance(
                source_application_receipt,
                SourceVerifierApplicationReceiptV3,
            )
            and source_application_receipt.status
            == SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
            and source_application_receipt.proposal_application_recorded
            and source_application_receipt.qualification_grant_count == 0
            and source_application_receipt.domain_write_count == 0
            and source_application_receipt.external_side_effect_count == 0
            and source_application is not None
            and source_application_receipt.application_ref
            == f"artifact-application:{source_application.id}"
            and source_application_receipt.artifact_ref == f"agent-artifact:{source_artifact.id}"
            and tuple(item.predicate for item in source_payload.predicate_proposals)
            == SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
            and boundary_valid
            and required_supported
            and source_payload.raw_document_count == 0
            and source_payload.contact_record_count == 0
            and source_payload.qualification_grant_count == 0
            and source_payload.domain_write_count == 0
            and source_payload.provider_call_count == 0
            and source_payload.external_side_effect_count == 0
        )
        _expect(
            checks,
            failures,
            "source_verifier_evidence_bound_proposal",
            source_chain_valid,
            "SOURCE_VERIFIER_EVIDENCE_BOUND_PROPOSAL_INVALID",
        )

        if isinstance(timeline, LiveResearchTeamTimelineV1):
            _expect(
                checks,
                failures,
                "nine_role_timeline",
                bool(
                    tuple(item.role for item in timeline.entries)
                    == LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
                    and timeline.model_request_count == 7
                    and tuple(item.disposition for item in timeline.entries[:7])
                    == (LiveResearchRoleDispositionV1.RUN,) * 7
                    and tuple(item.disposition for item in timeline.entries[7:])
                    == (LiveResearchRoleDispositionV1.DEFER,) * 2
                    and isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
                    and timeline.research_provider_call_count
                    == official_result.research_provider_call_count
                    and all(item.provider_send_count == 0 for item in timeline.entries)
                    and all(item.customer_side_effect_count == 0 for item in timeline.entries)
                    and all(item.external_side_effect_count == 0 for item in timeline.entries)
                ),
                "NINE_ROLE_TIMELINE_INVALID",
            )
        if (
            isinstance(result, LiveResearchTeamRunResultV1)
            and isinstance(admission, LiveResearchTeamRunAdmissionV1)
            and isinstance(timeline, LiveResearchTeamTimelineV1)
        ):
            _expect(
                checks,
                failures,
                "final_noop_result",
                bool(
                    result.admission == admission
                    and result.timeline == timeline
                    and result.outcome == LiveResearchTeamOutcomeV1.NOOP
                    and result.reason_codes
                    == ("BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED",)
                    and result.provider_send_count == 0
                    and result.customer_side_effect_count == 0
                    and result.external_side_effect_count == 0
                ),
                "FINAL_NOOP_RESULT_INVALID",
            )
            citation_evidence_refs = (
                tuple(item.evidence_snapshot_ref for item in bundle.citations)
                if bundle is not None
                else ()
            )
            indexed_visible_refs = (
                tuple(
                    dict.fromkeys(
                        evidence.evidence_snapshot_ref
                        for entry in source_index.predicate_evidence
                        for evidence in entry.evidence
                        if evidence.official_excerpt is not None
                    )
                )
                if isinstance(source_index, SourceVerifierEvidenceIndexV3)
                else ()
            )
            buyer_evidence_result_refs = _verified_official_evidence_result_refs(
                citation_refs=citation_evidence_refs,
                indexed_visible_refs=indexed_visible_refs,
                official_chain_valid=official_chain_valid,
                source_verifier_chain_valid=source_chain_valid,
            )
            _expect(
                checks,
                failures,
                "final_result_refs",
                _final_result_refs_are_exact(
                    actual_refs=team_run.result_refs,
                    result_ref=f"live-research-team-result:{team_run.id}",
                    artifact_refs=tuple(
                        item.artifact_ref
                        for item in timeline.entries
                        if item.artifact_ref is not None
                    ),
                    application_refs=tuple(
                        item.application_ref
                        for item in timeline.entries
                        if item.application_ref is not None
                    ),
                    buyer_evidence_refs=buyer_evidence_result_refs,
                ),
                "FINAL_RESULT_REFS_INVALID",
            )

        zero_business_counts = {
            "legacy_live_shadow_studies": LiveShadowStudy.objects.filter(
                organization_id=organization_id
            ).count(),
            "legacy_search_runs": SearchRun.objects.filter(organization_id=organization_id).count(),
            "product_market_hypotheses": ProductMarketHypothesis.objects.filter(
                organization_id=organization_id
            ).count(),
            "qualification_decisions": ShadowQualificationDecision.objects.filter(
                organization_id=organization_id
            ).count(),
            "qualification_evidence_links": QualificationEvidenceLink.objects.filter(
                organization_id=organization_id
            ).count(),
            "prospect_journeys": ProspectJourney.objects.filter(
                organization_id=organization_id
            ).count(),
            "campaign_delivery_authorizations": CampaignDeliveryAuthorization.objects.filter(
                organization_id=organization_id
            ).count(),
            "delivery_attempts": DeliveryAttempt.objects.filter(
                organization_id=organization_id
            ).count(),
            "smtp_delivery_ledger_entries": SmtpDeliveryLedgerEntry.objects.filter(
                organization_id=organization_id
            ).count(),
            "engagement_events": EngagementEvent.objects.filter(
                organization_id=organization_id
            ).count(),
        }
        _expect(
            checks,
            failures,
            "zero_qualification_journey_delivery_send",
            not any(zero_business_counts.values()),
            "FORBIDDEN_BUSINESS_OR_SEND_ROWS_PRESENT",
        )

        predicate_statuses = (
            {item.predicate.value: item.status.value for item in source_payload.predicate_proposals}
            if isinstance(source_payload, SourceVerificationArtifactV3)
            else {}
        )
        report = {
            "state": (
                "TERMINAL"
                if team_run.status
                in {
                    TeamRunStatus.COMPLETED,
                    TeamRunStatus.CANCELLED,
                    TeamRunStatus.FAILED,
                    TeamRunStatus.TIMED_OUT,
                }
                else "IN_PROGRESS"
            ),
            "organization_id": str(organization_id),
            "runtime_binding_id": str(binding.id),
            "team_run_id": str(team_run.id),
            "team_run_count": team_run_count,
            "team_run_history": [
                {
                    "team_run_id": str(item["id"]),
                    "status": item["status"],
                    "outcome": item["outcome"] or None,
                    "error_code": item["error_code"] or None,
                    "created_at": item["created_at"].isoformat(),
                    "selected": item["id"] == team_run.id,
                }
                for item in run_history
            ],
            "binding": {
                "team_id": str(binding.team_id),
                "mandate_id": str(binding.mandate_id),
                "activation_epoch": binding.activation_epoch,
                "generation": binding.generation,
                "desired_state": binding.desired_state,
                "observed_state": binding.observed_state,
                "workflow_id": binding.workflow_id,
                "workflow_run_id": binding.latest_workflow_run_id or None,
                "temporal_namespace": binding.temporal_namespace,
                "task_queue": binding.task_queue,
            },
            "team_run": {
                "status": team_run.status,
                "outcome": team_run.outcome,
                "child_workflow_id": team_run.child_workflow_id,
                "child_workflow_run_id": team_run.child_workflow_run_id or None,
                "canonical_result_hash": (
                    canonical_live_research_team_result_hash_v1(result)
                    if isinstance(result, LiveResearchTeamRunResultV1)
                    else None
                ),
                "result_ref_count": len(team_run.result_refs),
                "error_code": team_run.error_code or None,
            },
            "counts": {
                "work_items": len(work_items),
                "succeeded_work_items": sum(
                    item.status == TeamWorkItemStatus.SUCCEEDED for item in work_items
                ),
                "skipped_work_items": sum(
                    item.status == TeamWorkItemStatus.SKIPPED for item in work_items
                ),
                "failed_team_runs": sum(
                    item["status"] == TeamRunStatus.FAILED for item in run_history
                ),
                "artifacts": len(artifacts),
                "artifact_applications": len(applications),
                "model_requests": timeline.model_request_count if timeline else None,
                "research_provider_calls": (
                    timeline.research_provider_call_count if timeline else None
                ),
            },
            "official_evidence": {
                "execution_admitted": bool(
                    isinstance(official_admission, LiveResearchOfficialExecutionAdmissionV1)
                    and official_admission.admitted
                ),
                "discovery_provider_calls": (
                    official_result.discovery_provider_call_count
                    if isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
                    else None
                ),
                "document_fetch_attempts": (
                    official_result.source_fetch_attempt_count
                    if isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
                    else None
                ),
                "verified_documents": (
                    official_result.source_fetch_verified_document_count
                    if isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
                    else None
                ),
                "selected_target_rank": (
                    official_result.selected_target_rank
                    if isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
                    else None
                ),
                "candidate_region_scope_status": (
                    official_result.candidate_region_scope_status
                    if isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
                    else None
                ),
                "candidate_identity_status": (
                    official_result.candidate_identity_status
                    if isinstance(official_result, LiveResearchOfficialSearchExecutionResultV1)
                    else None
                ),
                "receipt_durable": bundle.receipt_durable if bundle else False,
                "receipt_key_version": bundle.receipt_key_version if bundle else None,
                "source_content_hash": bundle.source_content_hash if bundle else None,
                "evidence_index_hash": (
                    bundle.evidence_index.evidence_index_hash if bundle else None
                ),
            },
            "source_verifier": {
                "admitted": bool(
                    isinstance(source_admission, SourceVerifierRunAdmissionV3)
                    and source_admission.admitted
                ),
                "application_status": (
                    source_application_receipt.status.value
                    if isinstance(
                        source_application_receipt,
                        SourceVerifierApplicationReceiptV3,
                    )
                    else None
                ),
                "predicate_statuses": predicate_statuses,
                "required_supported_predicates": [
                    predicate.value for predicate in _REQUIRED_BUYER_PREDICATES
                ],
                "qualification_grants": (
                    source_application_receipt.qualification_grant_count
                    if isinstance(
                        source_application_receipt,
                        SourceVerifierApplicationReceiptV3,
                    )
                    else None
                ),
            },
            "zero_business_counts": zero_business_counts,
            "checks": checks,
            "failures": failures,
        }
        return report


async def collect_live_research_temporal_audit_v1(
    database_report: Mapping[str, Any],
) -> dict[str, Any]:
    """Query only the root snapshot and root/child execution descriptions."""

    binding = database_report.get("binding")
    team_run = database_report.get("team_run")
    if not isinstance(binding, Mapping) or not isinstance(team_run, Mapping):
        return {
            "state": "NOT_QUERIED",
            "checks": {},
            "failures": ["TEMPORAL_NOT_QUERIED_WITHOUT_TEAM_RUN"],
        }
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=str(binding["temporal_namespace"]),
        task_queue=str(binding["task_queue"]),
    )
    client = await connect_runtime_client(runtime_settings)
    dispatcher = LiveResearchSupervisorDispatcherV1(
        client,
        task_queue=str(binding["task_queue"]),
    )
    root_workflow_id = str(binding["workflow_id"])
    child_workflow_id = str(team_run["child_workflow_id"])
    snapshot, root_description, child_description = await asyncio.gather(
        dispatcher.snapshot(root_workflow_id),
        describe_workflow_execution(client, workflow_id=root_workflow_id),
        describe_workflow_execution(client, workflow_id=child_workflow_id),
    )
    snapshot = LiveResearchSupervisorSnapshotV1.model_validate(snapshot.model_dump(mode="json"))
    failures: list[str] = []
    checks: dict[str, bool] = {}
    database_result = database_report.get("checks")
    _expect(
        checks,
        failures,
        "supervisor_snapshot_lineage",
        _supervisor_current_success_matches_database(
            snapshot,
            database_report,
            root_workflow_id=root_workflow_id,
        ),
        "TEMPORAL_SUPERVISOR_SNAPSHOT_INVALID",
    )
    database_counts = database_report.get("counts")
    persisted_failed_team_runs = (
        database_counts.get("failed_team_runs") if isinstance(database_counts, Mapping) else None
    )
    _expect(
        checks,
        failures,
        "supervisor_failure_history_consistency",
        isinstance(persisted_failed_team_runs, int)
        and _supervisor_failure_history_is_consistent(
            failed_child_workflows=snapshot.failed_team_runs,
            persisted_failed_team_runs=persisted_failed_team_runs,
        ),
        "TEMPORAL_FAILURE_HISTORY_INCONSISTENT",
    )
    _expect(
        checks,
        failures,
        "temporal_visibility",
        bool(
            root_description.workflow_id == root_workflow_id
            and root_description.workflow_run_id == snapshot.workflow_run_id
            and root_description.close_status == "RUNNING"
            and not root_description.closed_at
            and child_description.workflow_id == child_workflow_id
            and child_description.close_status == "COMPLETED"
            and bool(child_description.closed_at)
            and (
                not team_run.get("child_workflow_run_id")
                or team_run["child_workflow_run_id"] == child_description.workflow_run_id
            )
        ),
        "TEMPORAL_VISIBILITY_INVALID",
    )
    _expect(
        checks,
        failures,
        "database_snapshot_preconditions",
        bool(isinstance(database_result, Mapping) and all(database_result.values())),
        "DATABASE_ACCEPTANCE_PRECONDITIONS_FAILED",
    )
    return {
        "state": "QUERIED",
        "root": {
            "workflow_id": root_description.workflow_id,
            "workflow_run_id": root_description.workflow_run_id,
            "close_status": root_description.close_status,
            "snapshot_status": snapshot.status.value,
            "completed_team_runs": snapshot.completed_team_runs,
            # Backward-compatible v1 alias; the explicit field below documents
            # that this is the aggregate of ProductTruth and Team child failures.
            "failed_team_runs": snapshot.failed_team_runs,
            "failed_child_workflows": snapshot.failed_team_runs,
            "persisted_failed_team_runs_lower_bound": persisted_failed_team_runs,
            "last_team_run_id": snapshot.last_team_run_id,
            "last_team_run_result_ref": snapshot.last_team_run_result_ref,
            "last_team_run_outcome": (
                snapshot.last_team_run_outcome.value
                if snapshot.last_team_run_outcome is not None
                else None
            ),
            "last_team_run_result_hash": snapshot.last_team_run_result_hash,
        },
        "child": {
            "workflow_id": child_description.workflow_id,
            "workflow_run_id": child_description.workflow_run_id,
            "close_status": child_description.close_status,
            "closed_at": child_description.closed_at,
        },
        "checks": checks,
        "failures": failures,
    }


def run_live_research_acceptance_audit_v1(
    *,
    organization_id: UUID,
    runtime_binding_id: UUID,
    team_run_id: UUID | None = None,
    query_temporal: bool = True,
) -> dict[str, Any]:
    database = collect_live_research_database_audit_v1(
        organization_id=organization_id,
        runtime_binding_id=runtime_binding_id,
        team_run_id=team_run_id,
    )
    temporal = {
        "state": "NOT_QUERIED",
        "checks": {},
        "failures": ["TEMPORAL_QUERY_DISABLED"],
    }
    if query_temporal and database.get("team_run_id") is not None:
        try:
            temporal = asyncio.run(collect_live_research_temporal_audit_v1(database))
        except Exception:  # noqa: BLE001 - redact transport details from the audit JSON
            temporal = {
                "state": "QUERY_FAILED",
                "checks": {},
                "failures": ["TEMPORAL_READ_ONLY_QUERY_FAILED"],
            }
    database_checks = database.get("checks")
    temporal_checks = temporal.get("checks")
    accepted = bool(
        database.get("state") == "TERMINAL"
        and not database.get("failures")
        and isinstance(database_checks, Mapping)
        and database_checks
        and all(database_checks.values())
        and temporal.get("state") == "QUERIED"
        and not temporal.get("failures")
        and isinstance(temporal_checks, Mapping)
        and temporal_checks
        and all(temporal_checks.values())
    )
    return {
        "schema_version": LIVE_RESEARCH_ACCEPTANCE_AUDIT_SCHEMA_V1,
        "accepted": accepted,
        "audit_mode": "READ_ONLY",
        "network_scope": "TEMPORAL_QUERY_ONLY" if query_temporal else "DATABASE_ONLY",
        "provider_calls": 0,
        "model_requests": 0,
        "commands_dispatched": 0,
        "customer_writes": 0,
        "database": database,
        "temporal": temporal,
    }


__all__ = [
    "LIVE_RESEARCH_ACCEPTANCE_AUDIT_SCHEMA_V1",
    "collect_live_research_database_audit_v1",
    "collect_live_research_temporal_audit_v1",
    "run_live_research_acceptance_audit_v1",
]
