"""Read-only loader for an accepted Agent-owned official discovery plan.

The batch Pilot must not accept company names, URLs, or hand-written search
terms from its operator.  It starts from the exact AccountResearcher Artifact
already accepted in a completed Agent-led LIVE TeamRun and revalidates the
Artifact/Application and official-fetch authority lineage before returning a
typed projection.
"""

from __future__ import annotations

from uuid import UUID

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict

from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode, MandateStatus

from .journey_contracts import canonical_payload_hash
from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    canonical_live_research_agent_hash,
)
from .live_research_official_document_authority import (
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
    assert_official_public_document_fetch_request_v1,
    resolve_live_research_official_authorities_v1,
)
from .live_research_official_search import (
    LiveResearchOfficialSearchExecutionRequestV1,
    LiveResearchOfficialSearchExecutionResultV1,
)
from .live_research_team_django_port import (
    LIVE_RESEARCH_AGENT_APPLICATION_SERVICE_VERSION_V2,
    LIVE_RESEARCH_AGENT_POLICY_VERSION_V2,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
)
from .portfolio_django_port import mandate_content_hash


class LiveResearchBatchQuerySourceError(RuntimeError):
    """The requested TeamRun is not a safe source for autonomous batch research."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class LiveResearchBatchQuerySourceV1(BaseModel):
    """Immutable, credential-free input for a report-only batch execution."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: str = "showra.growth.live-research-batch-query-source.v1"
    organization_id: str
    team_run_ref: str
    runtime_binding_ref: str
    mandate_ref: str
    mandate_content_hash: str
    query_plan_artifact_ref: str
    query_plan_artifact_hash: str
    query_plan_application_ref: str
    query_plan: AccountDiscoveryQueryPlanV2
    source_execution_request: LiveResearchOfficialSearchExecutionRequestV1
    source_fetch_authority_ref: str
    source_fetch_authority_hash: str


def _fail(reason_code: str, message: str) -> None:
    raise LiveResearchBatchQuerySourceError(reason_code, message)


def _uuid(value: str | UUID, *, field: str) -> UUID:
    try:
        parsed = value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise LiveResearchBatchQuerySourceError(
            "LIVE_RESEARCH_BATCH_SOURCE_REF_INVALID",
            f"{field} must be a canonical UUID",
        ) from exc
    if str(parsed) != str(value):
        _fail("LIVE_RESEARCH_BATCH_SOURCE_REF_INVALID", f"{field} is not canonical")
    return parsed


@transaction.atomic
def load_live_research_batch_query_source_v1(
    *,
    organization_id: str | UUID,
    team_run_id: str | UUID,
) -> LiveResearchBatchQuerySourceV1:
    """Load one accepted AccountResearcher plan without mutating any ledger."""

    organization_uuid = _uuid(organization_id, field="organization_id")
    team_run_uuid = _uuid(team_run_id, field="team_run_id")
    try:
        run = TeamRun.objects.select_related("mandate", "runtime_binding", "team").get(
            id=team_run_uuid,
            organization_id=organization_uuid,
        )
    except TeamRun.DoesNotExist as exc:
        raise LiveResearchBatchQuerySourceError(
            "LIVE_RESEARCH_BATCH_SOURCE_TEAM_RUN_NOT_FOUND",
            "the source TeamRun does not exist",
        ) from exc
    if (
        run.status != TeamRunStatus.COMPLETED
        or run.execution_mode != ExecutionMode.LIVE
        or run.simulation
        or run.scenario_id is not None
        or not isinstance(run.usage, dict)
    ):
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_TEAM_RUN_NOT_ACCEPTED",
            "batch research requires a completed non-simulated LIVE TeamRun",
        )
    checked_at = timezone.now()
    mandate = run.mandate
    binding = run.runtime_binding
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > checked_at
        or (mandate.expires_at is not None and mandate.expires_at <= checked_at)
        or mandate.organization_id != organization_uuid
        or mandate.company_growth_team_id != run.team_id
        or mandate.execution_mode != ExecutionMode.LIVE
        or mandate.version != run.mandate_version
        or binding.organization_id != organization_uuid
        or binding.team_id != run.team_id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.execution_mode != ExecutionMode.LIVE
        or binding.simulation
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state
        not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
        or run.team.active_runtime_binding_id != binding.id
    ):
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_RUNTIME_FENCE_CLOSED",
            "the current Mandate or runtime binding no longer authorizes LIVE research",
        )

    work_items = tuple(
        TeamWorkItem.objects.filter(
            organization_id=organization_uuid,
            team_run=run,
            assigned_role=AgentRole.ACCOUNT_RESEARCHER,
        )
    )
    if (
        len(work_items) != 1
        or work_items[0].status != TeamWorkItemStatus.SUCCEEDED
        or len(work_items[0].output_artifact_ids) != 1
    ):
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_QUERY_PLAN_MISSING",
            "the source TeamRun has no unique successful AccountResearcher WorkItem",
        )
    work_item = work_items[0]
    try:
        artifact_id = UUID(work_item.output_artifact_ids[0])
        artifact = AgentArtifact.objects.get(
            id=artifact_id,
            organization_id=organization_uuid,
            team_run=run,
            work_item=work_item,
            producer_role=AgentRole.ACCOUNT_RESEARCHER,
            artifact_type="ACCOUNT_DISCOVERY_QUERY_PLAN",
            status=AgentArtifactStatus.ACCEPTED,
        )
        query_plan = AccountDiscoveryQueryPlanV2.model_validate(artifact.structured_payload)
    except (ValueError, AgentArtifact.DoesNotExist) as exc:
        raise LiveResearchBatchQuerySourceError(
            "LIVE_RESEARCH_BATCH_SOURCE_QUERY_PLAN_INVALID",
            "the accepted AccountResearcher Artifact is absent or invalid",
        ) from exc
    plan_hash = canonical_live_research_agent_hash(query_plan)
    current_mandate_hash = mandate_content_hash(mandate)
    if (
        artifact.content_hash != plan_hash
        or query_plan.lineage.organization_id != f"organization:{organization_uuid}"
        or query_plan.lineage.team_run_id != f"team-run:{team_run_uuid}"
        or query_plan.lineage.mandate_ref != f"growth-mandate:{mandate.id}:v{mandate.version}"
        or query_plan.lineage.mandate_content_hash != current_mandate_hash
    ):
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_QUERY_PLAN_INVALID",
            "the AccountResearcher Artifact or current Mandate lineage drifted",
        )

    applications = tuple(
        ArtifactApplication.objects.filter(
            organization_id=organization_uuid,
            artifact=artifact,
            application_type="APPLY_ACCOUNT_RESEARCHER_PROPOSAL_V2",
        )
    )
    if len(applications) != 1 or (
        applications[0].application_service_version
        != LIVE_RESEARCH_AGENT_APPLICATION_SERVICE_VERSION_V2
        or applications[0].policy_version != LIVE_RESEARCH_AGENT_POLICY_VERSION_V2
    ):
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_QUERY_PLAN_NOT_APPLIED",
            "the AccountResearcher Artifact lacks its exact accepted application",
        )

    result_rows = run.usage.get(LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1)
    if not isinstance(result_rows, list) or len(result_rows) != 1:
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_AUTHORITY_MISSING",
            "the source TeamRun has no unique official execution result",
        )
    result_row = result_rows[0]
    if (
        not isinstance(result_row, dict)
        or set(result_row) != {"idempotency_key", "request_hash", "request", "receipt"}
        or not isinstance(result_row.get("idempotency_key"), str)
        or not result_row["idempotency_key"].endswith(":official-search-result")
        or not isinstance(result_row.get("request_hash"), str)
        or not isinstance(result_row.get("request"), dict)
        or not isinstance(result_row.get("receipt"), dict)
    ):
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_AUTHORITY_INVALID",
            "the source TeamRun official execution ledger row is malformed",
        )
    try:
        source_execution_request = LiveResearchOfficialSearchExecutionRequestV1.model_validate(
            result_row["request"]
        )
        official_result = LiveResearchOfficialSearchExecutionResultV1.model_validate(
            result_row["receipt"]
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise LiveResearchBatchQuerySourceError(
            "LIVE_RESEARCH_BATCH_SOURCE_AUTHORITY_INVALID",
            "the source TeamRun official execution result is invalid",
        ) from exc
    try:
        current_document_authority, current_cycle_authority = (
            resolve_live_research_official_authorities_v1(mandate.portfolio_scope)
        )
        assert_official_public_document_fetch_request_v1(
            current_document_authority,
            authority_hash=source_execution_request.official_public_document_fetch_authority_hash,
            host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
            purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
            fetch_count=min(5, source_execution_request.max_target_fetches),
        )
    except ValueError as exc:
        raise LiveResearchBatchQuerySourceError(
            "LIVE_RESEARCH_BATCH_SOURCE_AUTHORITY_INVALID",
            "the current Mandate no longer grants the frozen official PDF scope",
        ) from exc
    if (
        result_row["request_hash"] != canonical_payload_hash(source_execution_request)
        or official_result.organization_id != f"organization:{organization_uuid}"
        or official_result.team_run_id != f"team-run:{team_run_uuid}"
        or official_result.query_plan_ref != query_plan.plan_ref
        or official_result.query_plan_hash != plan_hash
        or official_result.query_plan_artifact_ref != f"agent-artifact:{artifact.id}"
        or official_result.query_plan_artifact_hash != artifact.content_hash
        or source_execution_request.organization_id != f"organization:{organization_uuid}"
        or source_execution_request.team_run_id != f"team-run:{team_run_uuid}"
        or source_execution_request.query_plan != query_plan
        or source_execution_request.query_plan_artifact_ref != f"agent-artifact:{artifact.id}"
        or source_execution_request.query_plan_artifact_hash != artifact.content_hash
        or source_execution_request.source_fetch_authority.authority_ref
        != official_result.source_fetch_authority_ref
        or source_execution_request.source_fetch_authority.authority_hash
        != official_result.source_fetch_authority_hash
        or source_execution_request.allowed_regions != official_result.frozen_regions
        or source_execution_request.official_public_document_fetch_authority
        != current_document_authority
        or source_execution_request.official_public_document_fetch_authority_hash
        != current_document_authority.content_hash
        or source_execution_request.official_research_cycle_authority != current_cycle_authority
        or source_execution_request.official_research_cycle_authority_hash
        != (current_cycle_authority.content_hash if current_cycle_authority is not None else None)
        or official_result.mandate_official_research_cycle_authority_ref
        != (current_cycle_authority.authority_ref if current_cycle_authority is not None else None)
        or official_result.mandate_official_research_cycle_authority_hash
        != source_execution_request.official_research_cycle_authority_hash
    ):
        _fail(
            "LIVE_RESEARCH_BATCH_SOURCE_AUTHORITY_INVALID",
            "official execution and AccountResearcher Artifact lineage differ",
        )

    return LiveResearchBatchQuerySourceV1(
        organization_id=f"organization:{organization_uuid}",
        team_run_ref=f"team-run:{team_run_uuid}",
        runtime_binding_ref=f"runtime-binding:{run.runtime_binding_id}",
        mandate_ref=f"growth-mandate:{run.mandate_id}:v{run.mandate_version}",
        mandate_content_hash=query_plan.lineage.mandate_content_hash,
        query_plan_artifact_ref=f"agent-artifact:{artifact.id}",
        query_plan_artifact_hash=artifact.content_hash,
        query_plan_application_ref=f"artifact-application:{applications[0].id}",
        query_plan=query_plan,
        source_execution_request=source_execution_request,
        source_fetch_authority_ref=official_result.source_fetch_authority_ref,
        source_fetch_authority_hash=official_result.source_fetch_authority_hash,
    )


__all__ = [
    "LiveResearchBatchQuerySourceError",
    "LiveResearchBatchQuerySourceV1",
    "load_live_research_batch_query_source_v1",
]
