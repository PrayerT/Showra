"""SourceVerifier V3 persistence adapter for Agent-led official Search results.

This adapter is deliberately narrower than the legacy Study/SearchRun port. It
consumes only the receipt-verified V3 evidence index already committed in the
same TeamRun official-search ledger.  It never creates an account, buyer fact,
qualification grant, Journey, or customer-side write.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from organizations.models import OrganizationStatus, OrganizationType
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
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

from .journey_contracts import canonical_payload_hash
from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    canonical_live_research_agent_hash,
)
from .live_research_discovery_source_verifier_port import (
    DjangoDiscoveryRoundSourceVerifierRuntimePortV3,
)
from .live_research_initial_source_verifier_port import (
    DjangoInitialRoundSourceVerifierRuntimePortV3,
)
from .live_research_official_document_authority import (
    resolve_live_research_official_authorities_v1,
)
from .live_research_official_search import (
    LiveResearchOfficialExecutionAdmissionV1,
    LiveResearchOfficialSearchExecutionResultV1,
)
from .live_research_supervisor_names import LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
from .live_research_team_agents import LiveResearchSearchStageReceiptV2
from .live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchBusinessDecisionV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunInputV1,
)
from .live_research_team_django_port import (
    LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
    LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2,
    DjangoPostgresLiveResearchTeamRuntimePortV1,
    _entry_for_idempotency_key,
    _role_idempotency_key,
    _timeline_entries,
)
from .pilot_official_evidence import PilotOfficialEvidenceBundleV1
from .portfolio_django_port import mandate_content_hash
from .source_verifier_contracts import (
    SOURCE_VERIFICATION,
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierRunAdmissionV3,
    SourceVerifierRunInputV3,
    assert_source_verifier_artifact_evidence_boundary_v3,
)
from .source_verifier_django_port import (
    SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3,
    SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3,
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3,
    SOURCE_VERIFIER_PERSISTENCE_SCHEMA_V3,
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
    SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
    SourceVerifierDjangoPortError,
)

_OFFICIAL_CANDIDATE_TARGET_TYPE_V1 = "OfficialDisclosureCandidate"


def _fail(reason_code: str, message: str) -> None:
    raise SourceVerifierDjangoPortError(reason_code, message)


def _uuid_ref(value: str, *, prefix: str, field: str) -> UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _fail("SOURCE_VERIFIER_REF_INVALID", f"{field} must use {marker}")
    candidate = value.removeprefix(marker).split(":", 1)[0]
    try:
        parsed = UUID(candidate)
    except (TypeError, ValueError) as exc:
        raise SourceVerifierDjangoPortError(
            "SOURCE_VERIFIER_REF_INVALID",
            f"{field} has no canonical UUID",
        ) from exc
    if candidate != str(parsed):
        _fail("SOURCE_VERIFIER_REF_INVALID", f"{field} UUID is not canonical")
    return parsed


@dataclass(frozen=True, slots=True)
class _OfficialTeamRunGraphV1:
    team_run: TeamRun
    account_work_item: TeamWorkItem
    source_work_item: TeamWorkItem
    parent_run_input: LiveResearchTeamRunInputV1
    evidence_index: SourceVerifierEvidenceIndexV3
    search_receipt: LiveResearchSearchStageReceiptV2 | None = None
    execution_admission: LiveResearchOfficialExecutionAdmissionV1 | None = None
    official_result: LiveResearchOfficialSearchExecutionResultV1 | None = None


class DjangoTeamRunEvidenceSourceVerifierRuntimePortV3:
    """Proposal-only V3 port over the TeamRun official-evidence ledger."""

    async def owns_run(self, organization_id: str, team_run_id: str) -> bool:
        return await sync_to_async(self._owns_run, thread_sensitive=True)(
            organization_id,
            team_run_id,
        )

    def _owns_run(self, organization_id: str, team_run_id: str) -> bool:
        organization_uuid = _uuid_ref(
            organization_id,
            prefix="organization",
            field="organization_id",
        )
        run_uuid = _uuid_ref(team_run_id, prefix="team-run", field="team_run_id")
        usage = (
            TeamRun.objects.filter(id=run_uuid, organization_id=organization_uuid)
            .values_list("usage", flat=True)
            .first()
        )
        return bool(
            isinstance(usage, dict)
            and (
                usage.get(LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1)
                or usage.get(LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1)
            )
        )

    async def admit_run(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunAdmissionV3:
        return await sync_to_async(self._admit_run, thread_sensitive=True)(run_input)

    async def load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        return await sync_to_async(
            self._load_verified_evidence_index,
            thread_sensitive=True,
        )(run_input)

    async def persist_artifact(
        self,
        artifact: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        return await sync_to_async(self._persist_artifact, thread_sensitive=True)(artifact)

    async def apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        return await sync_to_async(self._apply_stage, thread_sensitive=True)(request)

    @transaction.atomic
    def _admit_run(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunAdmissionV3:
        graph = self._locked_graph(run_input)
        usage = dict(graph.team_run.usage)
        input_hash = canonical_payload_hash(run_input)
        stored = usage.get(SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3)
        if stored is not None:
            if not isinstance(stored, dict) or stored.get("input_hash") != input_hash:
                _fail(
                    "SOURCE_VERIFIER_ADMISSION_IDEMPOTENCY_CONFLICT",
                    "TeamRun admission input changed",
                )
            try:
                return SourceVerifierRunAdmissionV3.model_validate(stored["admission"])
            except (KeyError, PydanticValidationError) as exc:
                raise SourceVerifierDjangoPortError(
                    "SOURCE_VERIFIER_ADMISSION_LEDGER_INVALID",
                    "persisted official admission is invalid",
                ) from exc

        admission = SourceVerifierRunAdmissionV3(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            mandate_ref=run_input.mandate_ref,
            mandate_version=run_input.mandate_version,
            mandate_content_hash=run_input.mandate_content_hash,
            study_ref=run_input.study_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            search_run_ref=run_input.search_run_ref,
            account_researcher_work_item_ref=run_input.account_researcher_work_item_ref,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            evidence_index_hash=run_input.evidence_index_hash,
            source_policy_set_ref=run_input.source_policy_set_ref,
            source_policy_set_hash=run_input.source_policy_set_hash,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            admitted=True,
            reason_codes=(
                "SOURCE_VERIFIER_RUN_ADMITTED",
                "OFFICIAL_EVIDENCE_PROPOSAL_ONLY",
                "CANDIDATE_REGION_SCOPE_UNKNOWN",
            ),
        )
        usage[SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3] = {
            "schema": SOURCE_VERIFIER_PERSISTENCE_SCHEMA_V3,
            "input_hash": input_hash,
            "run_input": run_input.model_dump(mode="json"),
            "admission": admission.model_dump(mode="json"),
            "evidence_index": graph.evidence_index.model_dump(mode="json"),
        }
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        if graph.source_work_item.status == TeamWorkItemStatus.QUEUED:
            graph.source_work_item.status = TeamWorkItemStatus.RUNNING
            graph.source_work_item.attempt_count = 1
            graph.source_work_item.save(update_fields=["status", "attempt_count", "updated_at"])
        return admission

    @transaction.atomic
    def _load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        graph = self._locked_graph(run_input)
        stored = graph.team_run.usage.get(SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3)
        if not isinstance(stored, dict) or stored.get("input_hash") != canonical_payload_hash(
            run_input
        ):
            _fail(
                "SOURCE_VERIFIER_ADMISSION_REQUIRED",
                "official evidence loading requires the exact admission",
            )
        try:
            admission = SourceVerifierRunAdmissionV3.model_validate(stored["admission"])
            index = SourceVerifierEvidenceIndexV3.model_validate(stored["evidence_index"])
        except (KeyError, PydanticValidationError) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_EVIDENCE_INDEX_LEDGER_INVALID",
                "official evidence index is absent or invalid",
            ) from exc
        if not admission.admitted or index != graph.evidence_index:
            _fail(
                "SOURCE_VERIFIER_EVIDENCE_INDEX_DRIFTED",
                "official evidence changed after admission",
            )
        return index

    @transaction.atomic
    def _persist_artifact(
        self,
        write: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        run_input, graph = self._graph_from_admission(
            organization_id=write.organization_id,
            team_run_id=write.team_run_id,
        )
        if (
            write.team_id != run_input.team_id
            or write.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or write.candidate_observation_ref != run_input.candidate_observation_ref
        ):
            _fail(
                "SOURCE_VERIFIER_ARTIFACT_SCOPE_MISMATCH",
                "official proposal crossed its admitted TeamRun scope",
            )
        try:
            assert_source_verifier_artifact_evidence_boundary_v3(
                write.structured_output,
                graph.evidence_index,
            )
        except ValueError as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ARTIFACT_EVIDENCE_LINEAGE_INVALID",
                "official proposal cites evidence outside its index",
            ) from exc

        usage = dict(graph.team_run.usage)
        ledger = dict(usage.get(SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3, {}))
        request_hash = canonical_payload_hash(write)
        stored = ledger.get(write.idempotency_key)
        if stored is not None:
            if not isinstance(stored, dict) or stored.get("request_hash") != request_hash:
                _fail(
                    "SOURCE_VERIFIER_ARTIFACT_IDEMPOTENCY_CONFLICT",
                    "official proposal key was reused with different content",
                )
            return SourceVerificationArtifactRefV3.model_validate(stored["receipt"])

        artifact = AgentArtifact(
            organization=graph.team_run.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=graph.team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=graph.team_run,
            work_item=graph.source_work_item,
            producer_role=AgentRole.SOURCE_VERIFIER,
            artifact_type=SOURCE_VERIFICATION,
            schema_version=SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
            structured_payload=write.structured_output.model_dump(mode="json"),
            source_refs=list(
                dict.fromkeys(
                    (
                        run_input.search_run_ref,
                        run_input.candidate_observation_ref,
                        run_input.account_researcher_work_item_ref,
                        run_input.source_verifier_work_item_ref,
                        run_input.evidence_index_ref,
                        *write.structured_output.source_fetch_attempt_refs,
                    )
                )
            ),
            evidence_refs=list(write.structured_output.evidence_snapshot_refs),
            epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
            model_snapshot=run_input.model_bundle_version,
            prompt_version=run_input.prompt_bundle_version,
            toolset_version=graph.source_work_item.toolset_version,
            policy_version=SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
            status=AgentArtifactStatus.PRODUCED,
            reason_codes=list(write.structured_output.reason_codes),
            content_hash=write.content_hash,
        )
        artifact.full_clean()
        artifact.save()
        receipt = SourceVerificationArtifactRefV3(
            organization_id=write.organization_id,
            team_run_id=write.team_run_id,
            source_verifier_work_item_ref=write.source_verifier_work_item_ref,
            candidate_observation_ref=write.candidate_observation_ref,
            artifact_ref=f"agent-artifact:{artifact.id}",
            content_hash=write.content_hash,
        )
        ledger[write.idempotency_key] = {
            "request_hash": request_hash,
            "receipt": receipt.model_dump(mode="json"),
        }
        usage[SOURCE_VERIFIER_ARTIFACT_USAGE_KEY_V3] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt

    @transaction.atomic
    def _apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        run_input, graph = self._graph_from_admission(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
        )
        artifact_uuid = _uuid_ref(
            request.artifact_ref,
            prefix="agent-artifact",
            field="artifact_ref",
        )
        try:
            artifact = AgentArtifact.objects.select_for_update(of=("self",)).get(
                id=artifact_uuid,
                organization=graph.team_run.organization,
                team_run=graph.team_run,
                work_item=graph.source_work_item,
                producer_role=AgentRole.SOURCE_VERIFIER,
                artifact_type=SOURCE_VERIFICATION,
                schema_version=SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
            )
        except AgentArtifact.DoesNotExist as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ARTIFACT_NOT_FOUND",
                "official proposal Artifact is unavailable",
            ) from exc
        if (
            request.candidate_observation_ref != run_input.candidate_observation_ref
            or artifact.content_hash != request.artifact_content_hash
        ):
            _fail(
                "SOURCE_VERIFIER_APPLICATION_SCOPE_MISMATCH",
                "official proposal application crossed its Artifact",
            )
        try:
            payload = SourceVerificationArtifactV3.model_validate(artifact.structured_payload)
            assert_source_verifier_artifact_evidence_boundary_v3(
                payload,
                graph.evidence_index,
            )
        except (PydanticValidationError, ValueError) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_APPLICATION_ARTIFACT_INVALID",
                "official proposal Artifact no longer matches its evidence",
            ) from exc

        usage = dict(graph.team_run.usage)
        ledger = dict(usage.get(SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3, {}))
        request_hash = canonical_payload_hash(request)
        stored = ledger.get(request.idempotency_key)
        if stored is not None:
            if not isinstance(stored, dict) or stored.get("request_hash") != request_hash:
                _fail(
                    "SOURCE_VERIFIER_APPLICATION_IDEMPOTENCY_CONFLICT",
                    "official proposal application key changed",
                )
            return SourceVerifierApplicationReceiptV3.model_validate(stored["receipt"])

        has_verified_evidence = bool(payload.evidence_snapshot_refs)
        if not has_verified_evidence:
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_EVIDENCE_REQUIRED",
                "formal official lane cannot record an evidence-free proposal",
            )
        candidate_uuid = _uuid_ref(
            request.candidate_observation_ref,
            prefix="search-candidate-observation",
            field="candidate_observation_ref",
        )
        application, created = ArtifactApplication.objects.get_or_create(
            organization=graph.team_run.organization,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            correlation_id=graph.team_run.correlation_id,
            artifact=artifact,
            application_type=SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
            target_entity_type=_OFFICIAL_CANDIDATE_TARGET_TYPE_V1,
            target_entity_id=candidate_uuid,
            target_version=1,
            defaults={
                "application_service_version": SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
                "policy_version": SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
            },
        )
        if not created and (
            application.application_service_version != SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3
            or application.policy_version != SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3
        ):
            _fail(
                "SOURCE_VERIFIER_APPLICATION_CONFLICT",
                "official proposal application policy changed",
            )
        if created:
            application.full_clean()
            # ``get_or_create`` already completed the only permitted INSERT.
            # ArtifactApplication is an immutable receipt; saving it again
            # would issue a redundant full-row UPDATE and require the minimal
            # LIVE Worker role to own mutation rights it must not have.

        artifact.status = AgentArtifactStatus.ACCEPTED
        artifact.save(update_fields=["status", "updated_at"])
        graph.source_work_item.status = TeamWorkItemStatus.SUCCEEDED
        graph.source_work_item.output_artifact_ids = [str(artifact.id)]
        graph.source_work_item.save(update_fields=["status", "output_artifact_ids", "updated_at"])
        receipt = SourceVerifierApplicationReceiptV3(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            candidate_observation_ref=request.candidate_observation_ref,
            artifact_ref=request.artifact_ref,
            artifact_content_hash=request.artifact_content_hash,
            application_ref=f"artifact-application:{application.id}",
            status=SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED,
            proposal_application_recorded=True,
            reason_codes=("FETCH_VERIFIED_PROPOSAL_RECORDED",),
        )
        ledger[request.idempotency_key] = {
            "request_hash": request_hash,
            "receipt": receipt.model_dump(mode="json"),
        }
        usage[SOURCE_VERIFIER_APPLICATION_USAGE_KEY_V3] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])

        role_ordinal = (
            LIVE_RESEARCH_TEAM_ROLE_ORDER_V1.index(LiveResearchTeamRoleV1.SOURCE_VERIFIER) + 1
        )
        timeline_key = _role_idempotency_key(
            graph.parent_run_input,
            role_ordinal=role_ordinal,
            action="run",
        )
        timeline_entry = LiveResearchRoleTimelineEntryV1(
            role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
            work_item_ref=run_input.source_verifier_work_item_ref,
            disposition=LiveResearchRoleDispositionV1.RUN,
            started_ordinal=(role_ordinal * 2) - 1,
            completed_ordinal=role_ordinal * 2,
            business_decision=LiveResearchBusinessDecisionV1.PROCEED,
            reason_codes=receipt.reason_codes,
            model_request_count=1,
            artifact_ref=receipt.artifact_ref,
            application_ref=receipt.application_ref,
        )
        if len(_timeline_entries(graph.team_run)) != role_ordinal - 1:
            _fail(
                "SOURCE_VERIFIER_TIMELINE_PREFIX_MISMATCH",
                "official verifier is not the sixth canonical Team role",
            )
        existing_entry = _entry_for_idempotency_key(
            graph.team_run,
            idempotency_key=timeline_key,
            request_hash=request_hash,
        )
        if existing_entry is None:
            DjangoPostgresLiveResearchTeamRuntimePortV1._append_timeline_entry(
                graph.team_run,
                idempotency_key=timeline_key,
                request_hash=request_hash,
                request=request.model_dump(mode="json"),
                entry=timeline_entry,
            )
        elif existing_entry != timeline_entry:
            _fail(
                "SOURCE_VERIFIER_TIMELINE_CONFLICT",
                "official verifier timeline entry changed",
            )
        return receipt

    def _graph_from_admission(
        self,
        *,
        organization_id: str,
        team_run_id: str,
    ) -> tuple[SourceVerifierRunInputV3, _OfficialTeamRunGraphV1]:
        organization_uuid = _uuid_ref(
            organization_id,
            prefix="organization",
            field="organization_id",
        )
        run_uuid = _uuid_ref(team_run_id, prefix="team-run", field="team_run_id")
        try:
            # Read the immutable admission refs first; ``_locked_graph`` then
            # acquires the canonical RuntimeBinding -> TeamRun lock order and
            # revalidates the complete persisted input.
            team_run = TeamRun.objects.get(
                id=run_uuid,
                organization_id=organization_uuid,
            )
            stored = team_run.usage[SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3]
            run_input = SourceVerifierRunInputV3.model_validate(stored["run_input"])
            admission = SourceVerifierRunAdmissionV3.model_validate(stored["admission"])
        except (TeamRun.DoesNotExist, KeyError, TypeError, PydanticValidationError) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ADMISSION_LEDGER_INVALID",
                "official verifier admission is absent or invalid",
            ) from exc
        if not admission.admitted:
            _fail("SOURCE_VERIFIER_RUN_NOT_ADMITTED", "blocked run cannot write a proposal")
        return run_input, self._locked_graph(run_input)

    def _locked_graph(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> _OfficialTeamRunGraphV1:
        organization_uuid = _uuid_ref(
            run_input.organization_id,
            prefix="organization",
            field="organization_id",
        )
        team_uuid = _uuid_ref(run_input.team_id, prefix="company-growth-team", field="team_id")
        binding_uuid = _uuid_ref(
            run_input.runtime_binding_id,
            prefix="runtime-binding",
            field="runtime_binding_id",
        )
        team_run_uuid = _uuid_ref(
            run_input.team_run_id,
            prefix="team-run",
            field="team_run_id",
        )
        mandate_uuid = _uuid_ref(
            run_input.mandate_ref,
            prefix="growth-mandate",
            field="mandate_ref",
        )
        account_uuid = _uuid_ref(
            run_input.account_researcher_work_item_ref,
            prefix="team-work-item",
            field="account_researcher_work_item_ref",
        )
        source_uuid = _uuid_ref(
            run_input.source_verifier_work_item_ref,
            prefix="team-work-item",
            field="source_verifier_work_item_ref",
        )
        try:
            # Match the parent nine-role port's global lock order.  Binding is
            # the mutable control fence; Organization, Team, Mandate, accepted
            # Artifacts and official-result payloads remain read-only facts.
            binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
                id=binding_uuid,
                organization_id=organization_uuid,
            )
            team_run = (
                TeamRun.objects.select_for_update(of=("self",))
                .select_related("organization", "team", "mandate")
                .get(id=team_run_uuid, organization_id=organization_uuid)
            )
            work_items = {
                item.id: item
                for item in TeamWorkItem.objects.select_for_update(of=("self",)).filter(
                    id__in=(account_uuid, source_uuid),
                    organization_id=organization_uuid,
                    team_run_id=team_run_uuid,
                )
            }
            parent_input = LiveResearchTeamRunInputV1.model_validate(team_run.usage["run_input"])
        except (
            TeamRuntimeBinding.DoesNotExist,
            TeamRun.DoesNotExist,
            KeyError,
            PydanticValidationError,
        ) as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_TEAM_RUN_NOT_FOUND",
                "Agent-led official TeamRun is unavailable",
            ) from exc
        if set(work_items) != {account_uuid, source_uuid}:
            _fail("SOURCE_VERIFIER_WORK_ITEM_SCOPE_INVALID", "both WorkItems are required")
        account_item = work_items[account_uuid]
        source_item = work_items[source_uuid]
        organization = team_run.organization
        team = team_run.team
        mandate = team_run.mandate
        now = timezone.now()
        admission_persisted = SOURCE_VERIFIER_ADMISSION_USAGE_KEY_V3 in team_run.usage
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
            or team_run.team_id != team_uuid
            or team_run.runtime_binding_id != binding_uuid
            or team_run.mandate_id != mandate_uuid
            or team_run.execution_mode != ExecutionMode.LIVE
            or team_run.simulation
            or team_run.scenario_id is not None
            or team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
            or (not admission_persisted and team_run.status != TeamRunStatus.RUNNING)
            or team_run.deadline_at <= now
        ):
            _fail("SOURCE_VERIFIER_TEAM_RUN_FENCE_MISMATCH", "TeamRun is not runnable")
        if (
            organization.status != OrganizationStatus.ACTIVE
            or organization.type != OrganizationType.SUPPLIER
            or team.status != TeamStatus.ACTIVE
            or team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V2
            or team.active_runtime_binding_id != binding.id
            or binding.team_id != team.id
            or binding.mandate_id != mandate.id
            or binding.mandate_version != mandate.version
            or binding.execution_mode != ExecutionMode.LIVE
            or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
            or binding.task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
            or binding.activation_epoch != run_input.activation_epoch
            or binding.generation != run_input.binding_generation
            or binding.desired_state != RuntimeDesiredState.RUNNING
            # The parent TeamRun may reach this child before the asynchronous
            # control-plane reconciliation changes STARTING to RUNNING.  Exact
            # TeamRun/binding/epoch/generation lineage above makes that one
            # acknowledgement state safe; pause/stop still wins immediately.
            or binding.observed_state
            not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
        ):
            _fail(
                "SOURCE_VERIFIER_AGENT_LED_BINDING_FENCE_MISMATCH",
                "Agent-led runtime binding is not active",
            )
        if (
            mandate.status != MandateStatus.ACTIVE
            or mandate.execution_mode != ExecutionMode.LIVE
            or mandate.version != run_input.mandate_version
            or mandate_content_hash(mandate) != run_input.mandate_content_hash
            or mandate.effective_from > now
            or (mandate.expires_at is not None and mandate.expires_at <= now)
        ):
            _fail("SOURCE_VERIFIER_MANDATE_FENCE_MISMATCH", "Mandate is stale or inactive")
        try:
            mandate_document_authority, mandate_cycle_authority = (
                resolve_live_research_official_authorities_v1(mandate.portfolio_scope)
            )
        except ValueError as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_OFFICIAL_DOCUMENT_AUTHORITY_INVALID",
                "current Mandate no longer authorizes official PDF evidence",
            ) from exc
        if (
            parent_input.official_public_document_fetch_authority != mandate_document_authority
            or parent_input.official_public_document_fetch_authority_hash
            != mandate_document_authority.content_hash
            or parent_input.product_truth_receipt is None
            or parent_input.product_truth_receipt.official_public_document_fetch_authority
            != mandate_document_authority
            or parent_input.product_truth_receipt.official_public_document_fetch_authority_hash
            != mandate_document_authority.content_hash
            or parent_input.official_research_cycle_authority != mandate_cycle_authority
            or parent_input.official_research_cycle_authority_hash
            != (
                mandate_cycle_authority.content_hash
                if mandate_cycle_authority is not None
                else None
            )
            or parent_input.product_truth_receipt.official_research_cycle_authority
            != mandate_cycle_authority
            or parent_input.product_truth_receipt.official_research_cycle_authority_hash
            != parent_input.official_research_cycle_authority_hash
        ):
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_DOCUMENT_AUTHORITY_INVALID",
                "Mandate, TeamRun, and ProductTruth official PDF authorities differ",
            )
        if (
            account_item.assigned_role != AgentRole.ACCOUNT_RESEARCHER
            or account_item.status != TeamWorkItemStatus.SUCCEEDED
            or not account_item.output_artifact_ids
            or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
            or source_item.work_type != "LIVE_RESEARCH_SOURCE_VERIFIER"
            or source_item.parent_work_item_id is not None
            or source_item.max_attempts != 1
            or source_item.attempt_count not in {0, 1}
            or source_item.status
            not in {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.SUCCEEDED,
            }
            or source_item.prompt_version != run_input.prompt_bundle_version
            or source_item.model_snapshot != run_input.model_bundle_version
        ):
            _fail(
                "SOURCE_VERIFIER_WORK_ITEM_SCOPE_INVALID",
                "Agent-led AccountResearcher/SourceVerifier WorkItems drifted",
            )
        account_artifacts = tuple(
            AgentArtifact.objects.filter(
                id__in=account_item.output_artifact_ids,
                organization_id=organization_uuid,
                team_run=team_run,
                work_item=account_item,
                producer_role=AgentRole.ACCOUNT_RESEARCHER,
                status=AgentArtifactStatus.ACCEPTED,
            )
        )
        if len(account_artifacts) != 1:
            _fail(
                "SOURCE_VERIFIER_ACCOUNT_RESEARCH_LINEAGE_INVALID",
                "AccountResearcher lacks its accepted QueryPlan Artifact",
            )

        if run_input.study_ref.startswith("doubao-whole-web:"):
            return self._locked_whole_web_graph(
                team_run=team_run,
                run_input=run_input,
                account_item=account_item,
                source_item=source_item,
                parent_input=parent_input,
            )

        receipt_matches: list[LiveResearchSearchStageReceiptV2] = []
        for row in team_run.usage.get(LIVE_RESEARCH_SEARCH_STAGES_USAGE_KEY_V2, []):
            if isinstance(row, dict) and isinstance(row.get("receipt"), dict):
                receipt = LiveResearchSearchStageReceiptV2.model_validate(row["receipt"])
                if (
                    receipt.admitted
                    and receipt.exact_search_preparation_ref == run_input.study_ref
                    and receipt.search_run_refs == (run_input.search_run_ref,)
                    and receipt.candidate_observation_refs == (run_input.candidate_observation_ref,)
                    and receipt.evidence_index_preparation_refs == (run_input.evidence_index_ref,)
                ):
                    receipt_matches.append(receipt)
        if len(receipt_matches) != 1:
            _fail(
                "SOURCE_VERIFIER_SEARCH_RECEIPT_MISMATCH",
                "official Search receipt is absent or ambiguous",
            )
        search_receipt = receipt_matches[0]
        admission_matches: list[LiveResearchOfficialExecutionAdmissionV1] = []
        for row in team_run.usage.get(
            LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSIONS_USAGE_KEY_V1,
            [],
        ):
            if isinstance(row, dict) and isinstance(row.get("receipt"), dict):
                execution_admission = LiveResearchOfficialExecutionAdmissionV1.model_validate(
                    row["receipt"]
                )
                if (
                    execution_admission.admitted
                    and execution_admission.admission_ref
                    == search_receipt.official_execution_admission_ref
                    and execution_admission.admission_hash
                    == search_receipt.official_execution_admission_hash
                    and execution_admission.exact_search_preparation_ref == run_input.study_ref
                ):
                    admission_matches.append(execution_admission)
        if len(admission_matches) != 1:
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_EXECUTION_ADMISSION_MISMATCH",
                "official evidence has no unique pre-I/O execution admission",
            )
        execution_admission = admission_matches[0]
        result_matches: list[LiveResearchOfficialSearchExecutionResultV1] = []
        for row in team_run.usage.get(
            LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
            [],
        ):
            if isinstance(row, dict) and isinstance(row.get("receipt"), dict):
                result = LiveResearchOfficialSearchExecutionResultV1.model_validate(row["receipt"])
                evidence = result.official_evidence
                if (
                    evidence is not None
                    and evidence.evidence_index.evidence_index_ref == run_input.evidence_index_ref
                    and evidence.evidence_index.evidence_index_hash == run_input.evidence_index_hash
                ):
                    result_matches.append(result)
        if len(result_matches) != 1:
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_RESULT_MISMATCH",
                "official Search result is absent or ambiguous",
            )
        official_result = result_matches[0]
        account_artifact = account_artifacts[0]
        try:
            query_plan = AccountDiscoveryQueryPlanV2.model_validate(
                account_artifact.structured_payload
            )
        except PydanticValidationError as exc:
            raise SourceVerifierDjangoPortError(
                "SOURCE_VERIFIER_ACCOUNT_RESEARCH_LINEAGE_INVALID",
                "AccountResearcher Artifact is not a typed QueryPlan",
            ) from exc
        if (
            official_result.query_plan_ref != query_plan.plan_ref
            or official_result.query_plan_hash != canonical_live_research_agent_hash(query_plan)
            or official_result.query_plan_artifact_ref != f"agent-artifact:{account_artifact.id}"
            or official_result.query_plan_artifact_hash != account_artifact.content_hash
            or execution_admission.query_plan_ref != official_result.query_plan_ref
            or execution_admission.query_plan_hash != official_result.query_plan_hash
            or execution_admission.query_plan_artifact_ref
            != official_result.query_plan_artifact_ref
            or execution_admission.query_plan_artifact_hash
            != official_result.query_plan_artifact_hash
            or execution_admission.variant_id != official_result.variant_id
            or execution_admission.mandate_official_document_fetch_authority_hash
            != mandate_document_authority.content_hash
            or official_result.mandate_official_document_fetch_authority_hash
            != mandate_document_authority.content_hash
            or execution_admission.mandate_official_research_cycle_authority_ref
            != (
                mandate_cycle_authority.authority_ref
                if mandate_cycle_authority is not None
                else None
            )
            or execution_admission.mandate_official_research_cycle_authority_hash
            != (
                mandate_cycle_authority.content_hash
                if mandate_cycle_authority is not None
                else None
            )
            or official_result.mandate_official_research_cycle_authority_ref
            != execution_admission.mandate_official_research_cycle_authority_ref
            or official_result.mandate_official_research_cycle_authority_hash
            != execution_admission.mandate_official_research_cycle_authority_hash
            or execution_admission.mandate_official_document_fetch_authority_ref
            != official_result.mandate_official_document_fetch_authority_ref
            or execution_admission.source_fetch_authority_ref
            != official_result.source_fetch_authority_ref
            or execution_admission.source_fetch_authority_hash
            != official_result.source_fetch_authority_hash
        ):
            _fail(
                "SOURCE_VERIFIER_ACCOUNT_RESEARCH_LINEAGE_INVALID",
                "official evidence is not bound to the accepted QueryPlan Artifact",
            )
        evidence_bundle = official_result.official_evidence
        assert evidence_bundle is not None
        evidence_index = evidence_bundle.evidence_index
        if (
            tuple(mandate.allowed_regions) != official_result.frozen_regions
            or official_result.candidate_region_scope_status != "UNKNOWN"
            or official_result.candidate_identity_status != "UNVERIFIED"
            or search_receipt.candidate_region_scope_status != "UNKNOWN"
            or search_receipt.candidate_identity_status != "UNVERIFIED"
            or evidence_bundle.receipt_durable is not True
            or evidence_bundle.receipt_key_scope != "CONFIGURED_DURABLE"
            or evidence_index.organization_id != run_input.organization_id
            or evidence_index.candidate_observation_ref != run_input.candidate_observation_ref
            or evidence_index.search_run_ref != run_input.search_run_ref
            or evidence_index.source_policy_set_ref != run_input.source_policy_set_ref
            or evidence_index.source_policy_set_hash != run_input.source_policy_set_hash
            or not any(item.evidence for item in evidence_index.predicate_evidence)
        ):
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_EVIDENCE_SCOPE_MISMATCH",
                "official evidence crossed receipt, region, identity, or policy scope",
            )
        timeline = _timeline_entries(team_run)
        source_ordinal = LIVE_RESEARCH_TEAM_ROLE_ORDER_V1.index(
            LiveResearchTeamRoleV1.SOURCE_VERIFIER
        )
        if (
            tuple(item.role for item in timeline[:source_ordinal])
            != (LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:source_ordinal])
        ):
            _fail(
                "SOURCE_VERIFIER_TIMELINE_PREFIX_MISMATCH",
                "official verifier predecessors are not canonical",
            )
        return _OfficialTeamRunGraphV1(
            team_run=team_run,
            account_work_item=account_item,
            source_work_item=source_item,
            parent_run_input=parent_input,
            search_receipt=search_receipt,
            execution_admission=execution_admission,
            official_result=official_result,
            evidence_index=evidence_index,
        )

    def _locked_whole_web_graph(
        self,
        *,
        team_run: TeamRun,
        run_input: SourceVerifierRunInputV3,
        account_item: TeamWorkItem,
        source_item: TeamWorkItem,
        parent_input: LiveResearchTeamRunInputV1,
    ) -> _OfficialTeamRunGraphV1:
        """Build the whole-web (Doubao→CNInfo discovery) verifier graph.

        The whole-web lane never writes the CNInfo official Search result or
        execution admission; its verified evidence index already lives in the
        refetch bundles (``live_research_doubao_cninfo_evidence_v1``).  The
        generic TeamRun/binding/Mandate/WorkItem fences are identical to the
        official lane and were validated before this branch.
        """

        bundles: list[PilotOfficialEvidenceBundleV1] = []
        for row in team_run.usage.get(LIVE_RESEARCH_DOUBAO_CNINFO_EVIDENCE_USAGE_KEY_V1, []):
            try:
                bundles.append(PilotOfficialEvidenceBundleV1.model_validate(row))
            except PydanticValidationError:
                continue
        matched = [
            bundle
            for bundle in bundles
            if bundle.evidence_index.evidence_index_ref == run_input.evidence_index_ref
            and bundle.evidence_index.evidence_index_hash == run_input.evidence_index_hash
        ]
        if len(matched) != 1:
            _fail(
                "SOURCE_VERIFIER_SEARCH_RECEIPT_MISMATCH",
                "whole-web evidence bundle is absent or ambiguous",
            )
        evidence_index = matched[0].evidence_index
        if (
            evidence_index.organization_id != run_input.organization_id
            or evidence_index.candidate_observation_ref != run_input.candidate_observation_ref
            or evidence_index.search_run_ref != run_input.search_run_ref
            or evidence_index.source_policy_set_ref != run_input.source_policy_set_ref
            or evidence_index.source_policy_set_hash != run_input.source_policy_set_hash
            or not any(item.evidence for item in evidence_index.predicate_evidence)
        ):
            _fail(
                "SOURCE_VERIFIER_OFFICIAL_EVIDENCE_SCOPE_MISMATCH",
                "whole-web evidence crossed receipt, region, identity, or policy scope",
            )
        timeline = _timeline_entries(team_run)
        source_ordinal = LIVE_RESEARCH_TEAM_ROLE_ORDER_V1.index(
            LiveResearchTeamRoleV1.SOURCE_VERIFIER
        )
        if (
            tuple(item.role for item in timeline[:source_ordinal])
            != (LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:source_ordinal])
        ):
            _fail(
                "SOURCE_VERIFIER_TIMELINE_PREFIX_MISMATCH",
                "whole-web verifier predecessors are not canonical",
            )
        return _OfficialTeamRunGraphV1(
            team_run=team_run,
            account_work_item=account_item,
            source_work_item=source_item,
            parent_run_input=parent_input,
            evidence_index=evidence_index,
        )


class RoutedDjangoSourceVerifierRuntimePortV3:
    """Route new official TeamRuns without changing legacy Study histories."""

    def __init__(self, *, legacy_port: object) -> None:
        self._legacy_port = legacy_port
        self._official_port = DjangoTeamRunEvidenceSourceVerifierRuntimePortV3()
        self._discovery_round_port = DjangoDiscoveryRoundSourceVerifierRuntimePortV3()
        self._initial_round_port = DjangoInitialRoundSourceVerifierRuntimePortV3()

    async def admit_run(self, run_input: SourceVerifierRunInputV3) -> SourceVerifierRunAdmissionV3:
        if run_input.study_ref.startswith("official-initial-batch-verification:"):
            return await self._initial_round_port.admit_run(run_input)
        if run_input.study_ref.startswith("official-round-verification:"):
            return await self._discovery_round_port.admit_run(run_input)
        if run_input.study_ref.startswith("exact-search-preparation:"):
            return await self._official_port.admit_run(run_input)
        if run_input.study_ref.startswith("doubao-whole-web:"):
            return await self._official_port.admit_run(run_input)
        return await self._legacy_port.admit_run(run_input)

    async def load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        if run_input.study_ref.startswith("official-initial-batch-verification:"):
            return await self._initial_round_port.load_verified_evidence_index(run_input)
        if run_input.study_ref.startswith("official-round-verification:"):
            return await self._discovery_round_port.load_verified_evidence_index(run_input)
        if run_input.study_ref.startswith("exact-search-preparation:"):
            return await self._official_port.load_verified_evidence_index(run_input)
        if run_input.study_ref.startswith("doubao-whole-web:"):
            return await self._official_port.load_verified_evidence_index(run_input)
        return await self._legacy_port.load_verified_evidence_index(run_input)

    async def persist_artifact(
        self,
        artifact: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        if await self._initial_round_port.owns_run(
            artifact.organization_id,
            artifact.team_run_id,
        ):
            return await self._initial_round_port.persist_artifact(artifact)
        if await self._discovery_round_port.owns_run(
            artifact.organization_id,
            artifact.team_run_id,
        ):
            return await self._discovery_round_port.persist_artifact(artifact)
        if await self._official_port.owns_run(artifact.organization_id, artifact.team_run_id):
            return await self._official_port.persist_artifact(artifact)
        return await self._legacy_port.persist_artifact(artifact)

    async def apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        if await self._initial_round_port.owns_run(
            request.organization_id,
            request.team_run_id,
        ):
            return await self._initial_round_port.apply_stage(request)
        if await self._discovery_round_port.owns_run(
            request.organization_id,
            request.team_run_id,
        ):
            return await self._discovery_round_port.apply_stage(request)
        if await self._official_port.owns_run(request.organization_id, request.team_run_id):
            return await self._official_port.apply_stage(request)
        return await self._legacy_port.apply_stage(request)


__all__ = [
    "DjangoTeamRunEvidenceSourceVerifierRuntimePortV3",
    "RoutedDjangoSourceVerifierRuntimePortV3",
]
