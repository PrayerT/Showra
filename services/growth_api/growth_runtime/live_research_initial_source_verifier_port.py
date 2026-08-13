"""SourceVerifier V3 persistence for first-round official batch children."""

from __future__ import annotations

import json

from asgiref.sync import sync_to_async
from django.utils import timezone

from organizations.models import OrganizationStatus, OrganizationType
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    canonical_live_research_agent_hash,
)
from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
)
from .live_research_discovery_round_django_port import _evidence_complete
from .live_research_discovery_source_verifier_port import (
    DjangoDiscoveryRoundSourceVerifierRuntimePortV3,
    _ContinuationVerifierGraphV2,
)
from .live_research_official_document_authority import (
    resolve_live_research_official_authorities_v1,
)
from .live_research_round_planning import (
    LiveResearchCyclePlanV2,
    LiveResearchRoundPlanV2,
    build_live_research_round_plan_v2,
)
from .live_research_supervisor_names import LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
from .live_research_team_contracts import (
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunInputV1,
)
from .live_research_team_django_port import (
    LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
)
from .portfolio_django_port import mandate_content_hash
from .source_verifier_contracts import SourceVerifierRunInputV3
from .source_verifier_django_port import (
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SourceVerifierDjangoPortError,
)


def _fail(reason_code: str, message: str) -> None:
    raise SourceVerifierDjangoPortError(reason_code, message)


def _uuid_ref(value: str, *, prefix: str):
    from .live_research_discovery_round_django_port import _uuid_ref as parse

    return parse(value, prefix=prefix)


class DjangoInitialRoundSourceVerifierRuntimePortV3(
    DjangoDiscoveryRoundSourceVerifierRuntimePortV3
):
    """Explicit initial-batch route; never accepts legacy-first evidence."""

    async def owns_run(self, organization_id: str, team_run_id: str) -> bool:
        return await sync_to_async(self._owns_initial_run, thread_sensitive=True)(
            organization_id, team_run_id
        )

    @staticmethod
    def _owns_initial_run(organization_id: str, team_run_id: str) -> bool:
        try:
            organization_uuid = _uuid_ref(organization_id, prefix="organization")
            run_uuid = _uuid_ref(team_run_id, prefix="team-run")
        except Exception:
            return False
        usage = (
            TeamRun.objects.filter(id=run_uuid, organization_id=organization_uuid)
            .values_list("usage", flat=True)
            .first()
        )
        return bool(
            isinstance(usage, dict) and LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2 in usage
        )

    @staticmethod
    def _locked_graph(run_input: SourceVerifierRunInputV3) -> _ContinuationVerifierGraphV2:
        organization_id = _uuid_ref(run_input.organization_id, prefix="organization")
        team_id = _uuid_ref(run_input.team_id, prefix="company-growth-team")
        binding_id = _uuid_ref(run_input.runtime_binding_id, prefix="runtime-binding")
        team_run_id = _uuid_ref(run_input.team_run_id, prefix="team-run")
        mandate_id = _uuid_ref(run_input.mandate_ref, prefix="growth-mandate")
        account_id = _uuid_ref(run_input.account_researcher_work_item_ref, prefix="team-work-item")
        child_id = _uuid_ref(run_input.source_verifier_work_item_ref, prefix="team-work-item")
        try:
            binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
                id=binding_id, organization_id=organization_id
            )
            team_run = (
                TeamRun.objects.select_for_update(of=("self",))
                .select_related("organization", "team", "mandate")
                .get(id=team_run_id, organization_id=organization_id)
            )
            parent_input = LiveResearchTeamRunInputV1.model_validate(team_run.usage["run_input"])
            batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2])
            )
            cycle = LiveResearchCyclePlanV2.model_validate_json(
                json.dumps(team_run.usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2])
            )
            round_plan = LiveResearchRoundPlanV2.model_validate_json(
                json.dumps(team_run.usage[LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2])
            )
            account = TeamWorkItem.objects.select_for_update(of=("self",)).get(
                id=account_id,
                team_run=team_run,
                assigned_role=AgentRole.ACCOUNT_RESEARCHER,
            )
            child = TeamWorkItem.objects.select_for_update(of=("self",)).get(
                id=child_id,
                team_run=team_run,
                assigned_role=AgentRole.SOURCE_VERIFIER,
            )
        except (
            KeyError,
            TypeError,
            ValueError,
            TeamRun.DoesNotExist,
            TeamWorkItem.DoesNotExist,
            TeamRuntimeBinding.DoesNotExist,
        ) as exc:
            raise SourceVerifierDjangoPortError(
                "INITIAL_SOURCE_VERIFIER_GRAPH_INVALID",
                "initial batch graph is absent or invalid",
            ) from exc
        now = timezone.now()
        organization = team_run.organization
        team = team_run.team
        mandate = team_run.mandate
        if (
            parent_input.organization_id != run_input.organization_id
            or parent_input.team_id != run_input.team_id
            or parent_input.runtime_binding_id != run_input.runtime_binding_id
            or parent_input.team_run_id != run_input.team_run_id
            or parent_input.activation_epoch != run_input.activation_epoch
            or parent_input.binding_generation != run_input.binding_generation
            or parent_input.mandate_ref != run_input.mandate_ref
            or parent_input.mandate_version != run_input.mandate_version
            or parent_input.mandate_content_hash != run_input.mandate_content_hash
            or team_run.team_id != team_id
            or team_run.runtime_binding_id != binding_id
            or team_run.mandate_id != mandate_id
            or team_run.execution_mode != ExecutionMode.LIVE
            or team_run.simulation
            or team_run.status != TeamRunStatus.RUNNING
            or team_run.deadline_at <= now
        ):
            _fail("INITIAL_SOURCE_VERIFIER_TEAM_RUN_FENCE_INVALID", "TeamRun scope changed")
        if (
            organization.status != OrganizationStatus.ACTIVE
            or organization.type != OrganizationType.SUPPLIER
            or team.status != TeamStatus.ACTIVE
            or team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V2
            or team.active_runtime_binding_id != binding.id
            or binding.team_id != team.id
            or binding.mandate_id != mandate.id
            or binding.execution_mode != ExecutionMode.LIVE
            or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
            or binding.task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
            or binding.activation_epoch != run_input.activation_epoch
            or binding.generation != run_input.binding_generation
            or binding.desired_state != RuntimeDesiredState.RUNNING
            or binding.observed_state
            not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
        ):
            _fail("INITIAL_SOURCE_VERIFIER_BINDING_FENCE_INVALID", "binding changed")
        if (
            mandate.status != MandateStatus.ACTIVE
            or mandate.execution_mode != ExecutionMode.LIVE
            or mandate.version != run_input.mandate_version
            or mandate_content_hash(mandate) != run_input.mandate_content_hash
            or mandate.effective_from > now
            or (mandate.expires_at is not None and mandate.expires_at <= now)
        ):
            _fail("INITIAL_SOURCE_VERIFIER_MANDATE_FENCE_INVALID", "Mandate changed")
        try:
            document_authority, cycle_authority = resolve_live_research_official_authorities_v1(
                mandate.portfolio_scope
            )
        except ValueError as exc:
            raise SourceVerifierDjangoPortError(
                "INITIAL_SOURCE_VERIFIER_AUTHORITY_INVALID", "authority is absent"
            ) from exc
        if (
            cycle_authority is None
            or parent_input.official_public_document_fetch_authority != document_authority
            or parent_input.official_research_cycle_authority != cycle_authority
            or cycle.planning_request.authority.official_document_fetch_authority
            != document_authority
            or cycle.planning_request.authority.official_research_cycle_authority != cycle_authority
            or round_plan != build_live_research_round_plan_v2(cycle, round_number=1)
            or batch.research_cycle_ref != cycle.research_cycle_ref
            or batch.round_number != 1
        ):
            _fail("INITIAL_SOURCE_VERIFIER_AUTHORITY_INVALID", "cycle authority drifted")
        plan = next(
            (
                item
                for item in batch.source_verifier_plans
                if item.run_input.candidate_observation_ref == run_input.candidate_observation_ref
            ),
            None,
        )
        try:
            claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate_json(
                json.dumps(
                    team_run.usage[
                        LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2
                    ].get(plan.issuer_key_ref if plan else "")
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceVerifierDjangoPortError(
                "INITIAL_SOURCE_VERIFIER_CLAIM_INVALID", "pre-model claim is absent"
            ) from exc
        terminal = next(
            (
                item
                for item in batch.batch_result.issuer_terminal_results
                if plan is not None and item.issuer_key.issuer_key_ref == plan.issuer_key_ref
            ),
            None,
        )
        if (
            plan is None
            or plan.run_input != run_input
            or claim.plan_ref != plan.plan_ref
            or claim.plan_hash != plan.plan_hash
            or claim.issuer_key_ref != plan.issuer_key_ref
            or terminal is None
            or terminal.official_evidence is None
            or not _evidence_complete(terminal)
            or plan.issuer_terminal_result_ref
            != f"official-issuer-terminal:{terminal.result_hash[7:39]}"
            or plan.issuer_terminal_result_hash != terminal.result_hash
        ):
            _fail("INITIAL_SOURCE_VERIFIER_PLAN_INVALID", "plan/evidence/claim changed")
        evidence = terminal.official_evidence.evidence_index
        source_parent_ref = parent_input.role_work_items[
            list(item.role for item in parent_input.role_work_items).index(
                LiveResearchTeamRoleV1.SOURCE_VERIFIER
            )
        ].work_item_ref
        source_parent_id = _uuid_ref(source_parent_ref, prefix="team-work-item")
        if (
            account.status != TeamWorkItemStatus.SUCCEEDED
            or not account.output_artifact_ids
            or child.parent_work_item_id != source_parent_id
            or child.work_type != "LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER"
            or child.input_refs != [plan.issuer_key_ref, evidence.evidence_index_ref]
            or child.required_artifact_schema
            != {"schema_version": SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3}
            or child.idempotency_key
            != (
                f"live-research-initial:{team_run.id}:source-verifier:"
                f"{plan.issuer_key_ref.rsplit(':', 1)[-1]}"
            )
            or child.priority != 60 + batch.source_verifier_plans.index(plan) + 1
            or child.attempt_count != 1
            or child.max_attempts != 1
            or child.status not in {TeamWorkItemStatus.RUNNING, TeamWorkItemStatus.SUCCEEDED}
            or child.deadline_at != team_run.deadline_at
            or child.agent_definition_version != "source-verifier-live-v3"
            or child.prompt_version != run_input.prompt_bundle_version
            or child.model_snapshot != run_input.model_bundle_version
            or child.toolset_version != "verified-evidence-no-tools-v3"
            or evidence.evidence_index_ref != run_input.evidence_index_ref
            or evidence.evidence_index_hash != run_input.evidence_index_hash
        ):
            _fail("INITIAL_SOURCE_VERIFIER_WORK_ITEM_INVALID", "WorkItem scope changed")
        account_artifacts = tuple(
            AgentArtifact.objects.filter(
                id__in=account.output_artifact_ids,
                team_run=team_run,
                work_item=account,
                producer_role=AgentRole.ACCOUNT_RESEARCHER,
                status=AgentArtifactStatus.ACCEPTED,
            )
        )
        if len(account_artifacts) != 1:
            _fail("INITIAL_SOURCE_VERIFIER_QUERY_LINEAGE_INVALID", "query Artifact missing")
        query_artifact = account_artifacts[0]
        try:
            query_plan = AccountDiscoveryQueryPlanV2.model_validate_json(
                json.dumps(query_artifact.structured_payload)
            )
        except ValueError as exc:
            raise SourceVerifierDjangoPortError(
                "INITIAL_SOURCE_VERIFIER_QUERY_LINEAGE_INVALID", "query is invalid"
            ) from exc
        if (
            batch.batch_result.request.query_plan_ref != query_plan.plan_ref
            or batch.batch_result.request.query_plan_hash
            != canonical_live_research_agent_hash(query_plan)
            or batch.batch_result.request.query_plan_artifact_ref
            != f"agent-artifact:{query_artifact.id}"
            or batch.batch_result.request.query_plan_artifact_hash != query_artifact.content_hash
            or round_plan.lineage.risk_review_artifact_ref
            not in {
                f"agent-artifact:{value}"
                for value in TeamWorkItem.objects.get(
                    team_run=team_run, assigned_role=AgentRole.RISK_REVIEWER
                ).output_artifact_ids
            }
        ):
            _fail("INITIAL_SOURCE_VERIFIER_QUERY_LINEAGE_INVALID", "query/risk drifted")
        return _ContinuationVerifierGraphV2(
            team_run=team_run,
            work_item=child,
            run_input=run_input,
            evidence_index=evidence,
        )


__all__ = ["DjangoInitialRoundSourceVerifierRuntimePortV3"]
