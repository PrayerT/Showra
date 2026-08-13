"""SourceVerifier V3 persistence over a continuation-round batch ledger."""

from __future__ import annotations

import json
from dataclasses import dataclass

from asgiref.sync import sync_to_async
from django.db import transaction

from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    TeamRun,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

from .journey_contracts import canonical_payload_hash
from .live_research_discovery_round_contracts import (
    DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
)
from .live_research_discovery_round_django_port import (
    LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
    DjangoPostgresLiveResearchDiscoveryRoundPortV2,
    LiveResearchDiscoveryRoundPortError,
    _evidence_complete,
    _uuid_ref,
)
from .live_research_round_scheduler import (
    LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2,
)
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
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
    SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
    SourceVerifierDjangoPortError,
)


def _fail(reason_code: str, message: str) -> None:
    raise SourceVerifierDjangoPortError(reason_code, message)


@dataclass(frozen=True, slots=True)
class _ContinuationVerifierGraphV2:
    team_run: TeamRun
    work_item: TeamWorkItem
    run_input: SourceVerifierRunInputV3
    evidence_index: SourceVerifierEvidenceIndexV3


class DjangoDiscoveryRoundSourceVerifierRuntimePortV3:
    async def owns_run(self, organization_id: str, team_run_id: str) -> bool:
        return await sync_to_async(self._owns_run, thread_sensitive=True)(
            organization_id,
            team_run_id,
        )

    def _owns_run(self, organization_id: str, team_run_id: str) -> bool:
        try:
            organization_uuid = _uuid_ref(organization_id, prefix="organization")
            run_uuid = _uuid_ref(team_run_id, prefix="team-run")
        except LiveResearchDiscoveryRoundPortError:
            return False
        usage = (
            TeamRun.objects.filter(
                id=run_uuid,
                organization_id=organization_uuid,
            )
            .values_list("usage", flat=True)
            .first()
        )
        return bool(
            isinstance(usage, dict)
            and LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2 in usage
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
        return await sync_to_async(self._load_evidence, thread_sensitive=True)(run_input)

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
    def _admit_run(self, run_input: SourceVerifierRunInputV3) -> SourceVerifierRunAdmissionV3:
        graph = self._locked_graph(run_input)
        input_hash = canonical_payload_hash(run_input)
        ledger = dict(
            graph.team_run.usage.get(
                DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2,
                {},
            )
        )
        stored = ledger.get(run_input.candidate_observation_ref)
        if stored is not None:
            if stored.get("input_hash") != input_hash:
                _fail("DISCOVERY_SOURCE_VERIFIER_ADMISSION_DRIFTED", "input changed")
            return SourceVerifierRunAdmissionV3.model_validate_json(
                json.dumps(stored["admission"], ensure_ascii=False, sort_keys=True)
            )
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
            account_researcher_work_item_ref=(run_input.account_researcher_work_item_ref),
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
        ledger[run_input.candidate_observation_ref] = {
            "input_hash": input_hash,
            "run_input": run_input.model_dump(mode="json"),
            "admission": admission.model_dump(mode="json"),
        }
        usage = dict(graph.team_run.usage)
        usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return admission

    @transaction.atomic
    def _load_evidence(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        graph = self._locked_graph(run_input)
        ledger = graph.team_run.usage.get(
            DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2,
            {},
        )
        stored = ledger.get(run_input.candidate_observation_ref)
        if not isinstance(stored, dict) or stored.get("input_hash") != canonical_payload_hash(
            run_input
        ):
            _fail("DISCOVERY_SOURCE_VERIFIER_ADMISSION_REQUIRED", "admission is absent")
        return graph.evidence_index

    @transaction.atomic
    def _persist_artifact(
        self,
        write: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        run_input = self._run_input_from_admission(
            write.team_run_id,
            write.candidate_observation_ref,
        )
        graph = self._locked_graph(run_input)
        if (
            write.organization_id != run_input.organization_id
            or write.team_id != run_input.team_id
            or write.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or write.candidate_observation_ref != run_input.candidate_observation_ref
        ):
            _fail("DISCOVERY_SOURCE_VERIFIER_ARTIFACT_SCOPE_MISMATCH", "scope changed")
        try:
            assert_source_verifier_artifact_evidence_boundary_v3(
                write.structured_output,
                graph.evidence_index,
            )
        except ValueError as exc:
            raise SourceVerifierDjangoPortError(
                "DISCOVERY_SOURCE_VERIFIER_ARTIFACT_EVIDENCE_INVALID",
                "artifact cited evidence outside the exact index",
            ) from exc
        ledger = dict(
            graph.team_run.usage.get(
                DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
                {},
            )
        )
        request_hash = canonical_payload_hash(write)
        stored = ledger.get(write.idempotency_key)
        if stored is not None:
            if stored.get("request_hash") != request_hash:
                _fail("DISCOVERY_SOURCE_VERIFIER_ARTIFACT_DRIFTED", "write changed")
            return SourceVerificationArtifactRefV3.model_validate_json(
                json.dumps(stored["receipt"], ensure_ascii=False, sort_keys=True)
            )
        artifact = AgentArtifact(
            organization=graph.team_run.organization,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=graph.team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            team_run=graph.team_run,
            work_item=graph.work_item,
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
            toolset_version=graph.work_item.toolset_version,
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
        usage = dict(graph.team_run.usage)
        usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt

    @transaction.atomic
    def _apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        run_input = self._run_input_from_admission(
            request.team_run_id,
            request.candidate_observation_ref,
        )
        graph = self._locked_graph(run_input)
        artifact_id = _uuid_ref(request.artifact_ref, prefix="agent-artifact")
        try:
            artifact = AgentArtifact.objects.select_for_update(of=("self",)).get(
                id=artifact_id,
                team_run=graph.team_run,
                work_item=graph.work_item,
                producer_role=AgentRole.SOURCE_VERIFIER,
                artifact_type=SOURCE_VERIFICATION,
            )
            payload = SourceVerificationArtifactV3.model_validate_json(
                json.dumps(
                    artifact.structured_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            assert_source_verifier_artifact_evidence_boundary_v3(
                payload,
                graph.evidence_index,
            )
        except (AgentArtifact.DoesNotExist, ValueError) as exc:
            raise SourceVerifierDjangoPortError(
                "DISCOVERY_SOURCE_VERIFIER_APPLICATION_ARTIFACT_INVALID",
                "application artifact is absent or invalid",
            ) from exc
        if (
            request.organization_id != run_input.organization_id
            or request.artifact_content_hash != artifact.content_hash
        ):
            _fail("DISCOVERY_SOURCE_VERIFIER_APPLICATION_SCOPE_MISMATCH", "scope changed")
        ledger = dict(
            graph.team_run.usage.get(
                DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
                {},
            )
        )
        request_hash = canonical_payload_hash(request)
        stored = ledger.get(request.idempotency_key)
        if stored is not None:
            if stored.get("request_hash") != request_hash:
                _fail("DISCOVERY_SOURCE_VERIFIER_APPLICATION_DRIFTED", "request changed")
            return SourceVerifierApplicationReceiptV3.model_validate_json(
                json.dumps(stored["receipt"], ensure_ascii=False, sort_keys=True)
            )
        candidate_id = _uuid_ref(
            request.candidate_observation_ref,
            prefix="search-candidate-observation",
        )
        application, created = ArtifactApplication.objects.get_or_create(
            organization=graph.team_run.organization,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            correlation_id=graph.team_run.correlation_id,
            artifact=artifact,
            application_type=SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
            target_entity_type=SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
            target_entity_id=candidate_id,
            target_version=1,
            defaults={
                "application_service_version": (SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3),
                "policy_version": SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
            },
        )
        if not created and (
            application.application_service_version != SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3
            or application.policy_version != SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3
        ):
            _fail("DISCOVERY_SOURCE_VERIFIER_APPLICATION_DRIFTED", "policy changed")
        artifact.status = AgentArtifactStatus.ACCEPTED
        artifact.save(update_fields=["status", "updated_at"])
        graph.work_item.status = TeamWorkItemStatus.SUCCEEDED
        graph.work_item.output_artifact_ids = [str(artifact.id)]
        graph.work_item.save(update_fields=["status", "output_artifact_ids", "updated_at"])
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
        usage = dict(graph.team_run.usage)
        usage[DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt

    def _run_input_from_admission(
        self,
        team_run_ref: str,
        candidate_ref: str,
    ) -> SourceVerifierRunInputV3:
        run_id = _uuid_ref(team_run_ref, prefix="team-run")
        try:
            usage = TeamRun.objects.values_list("usage", flat=True).get(pk=run_id)
            return SourceVerifierRunInputV3.model_validate_json(
                json.dumps(
                    usage[DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2][candidate_ref][
                        "run_input"
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        except (KeyError, TeamRun.DoesNotExist, TypeError, ValueError) as exc:
            raise SourceVerifierDjangoPortError(
                "DISCOVERY_SOURCE_VERIFIER_ADMISSION_INVALID",
                "admission input is absent or invalid",
            ) from exc

    @staticmethod
    def _locked_graph(run_input: SourceVerifierRunInputV3) -> _ContinuationVerifierGraphV2:
        discovery_input = DjangoPostgresLiveResearchDiscoveryRoundPortV2._run_input_for_team_run(
            object(),
            run_input.team_run_id,
        )
        graph = DjangoPostgresLiveResearchDiscoveryRoundPortV2._locked_graph(discovery_input)
        try:
            batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(
                    graph.team_run.usage[LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceVerifierDjangoPortError(
                "DISCOVERY_SOURCE_VERIFIER_BATCH_INVALID",
                "batch receipt is absent or invalid",
            ) from exc
        plan = next(
            (
                item
                for item in batch.source_verifier_plans
                if item.run_input.candidate_observation_ref == run_input.candidate_observation_ref
            ),
            None,
        )
        claims = graph.team_run.usage.get(
            LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
            {},
        )
        if plan is None or plan.run_input != run_input:
            _fail("DISCOVERY_SOURCE_VERIFIER_PLAN_INVALID", "plan/claim is absent")
        try:
            claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate_json(
                json.dumps(
                    claims.get(plan.issuer_key_ref),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        except (TypeError, ValueError) as exc:
            raise SourceVerifierDjangoPortError(
                "DISCOVERY_SOURCE_VERIFIER_CLAIM_INVALID",
                "persisted pre-model claim is absent or invalid",
            ) from exc
        if (
            claim.organization_id != run_input.organization_id
            or claim.team_run_id != run_input.team_run_id
            or claim.issuer_key_ref != plan.issuer_key_ref
            or claim.plan_ref != plan.plan_ref
            or claim.plan_hash != plan.plan_hash
            or claim.state != "BEGUN"
            or claim.model_request_limit != 1
        ):
            _fail(
                "DISCOVERY_SOURCE_VERIFIER_CLAIM_INVALID",
                "persisted pre-model claim crossed the exact batch plan",
            )
        terminal = next(
            (
                item
                for item in batch.batch_result.issuer_terminal_results
                if item.issuer_key.issuer_key_ref == plan.issuer_key_ref
            ),
            None,
        )
        if (
            terminal is None
            or terminal.official_evidence is None
            or plan.issuer_terminal_result_ref
            != f"official-issuer-terminal:{terminal.result_hash[7:39]}"
            or plan.issuer_terminal_result_hash != terminal.result_hash
        ):
            _fail("DISCOVERY_SOURCE_VERIFIER_EVIDENCE_INVALID", "evidence is absent")
        evidence_index = terminal.official_evidence.evidence_index
        if not _evidence_complete(terminal):
            _fail(
                "DISCOVERY_SOURCE_VERIFIER_EVIDENCE_INVALID",
                "candidate does not satisfy the evidence-complete gate",
            )
        account_work_item_id = _uuid_ref(
            run_input.account_researcher_work_item_ref,
            prefix="team-work-item",
        )
        try:
            account_work_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
                id=account_work_item_id,
                team_run=graph.team_run,
                assigned_role=AgentRole.ACCOUNT_RESEARCHER,
            )
        except TeamWorkItem.DoesNotExist as exc:
            raise SourceVerifierDjangoPortError(
                "DISCOVERY_SOURCE_VERIFIER_QUERY_LINEAGE_INVALID",
                "query/risk lineage WorkItem is absent",
            ) from exc
        expected_account_refs = [
            discovery_input.source_query_plan_artifact_ref,
            discovery_input.source_risk_review_artifact_ref,
        ]
        if (
            account_work_item.organization_id != graph.organization.id
            or account_work_item.execution_mode != ExecutionMode.LIVE
            or account_work_item.correlation_id != graph.team_run.correlation_id
            or account_work_item.simulation
            or account_work_item.scenario_id is not None
            or account_work_item.parent_work_item_id is not None
            or account_work_item.work_type != "LIVE_RESEARCH_CONTINUATION_QUERY_LINEAGE"
            or account_work_item.subject_type != "GROWTH_MANDATE"
            or account_work_item.subject_id != graph.mandate.id
            or account_work_item.input_refs != expected_account_refs
            or account_work_item.required_artifact_schema
            != {"schema_version": "showra.growth.account-discovery-query-plan.v2"}
            or account_work_item.status != TeamWorkItemStatus.SUCCEEDED
            or account_work_item.attempt_count != 0
            or account_work_item.max_attempts != 1
            or account_work_item.deadline_at != graph.team_run.deadline_at
            or account_work_item.agent_definition_version != "live-research-query-lineage-reuse-v2"
            or account_work_item.prompt_version != "no-proposal-agent-reexecution-v2"
            or account_work_item.model_snapshot != "no-model-request-v2"
            or account_work_item.toolset_version != "no-tools-v1"
            or account_work_item.output_artifact_ids
        ):
            _fail(
                "DISCOVERY_SOURCE_VERIFIER_QUERY_LINEAGE_INVALID",
                "query/risk lineage WorkItem drifted before model admission",
            )
        work_item_id = _uuid_ref(
            run_input.source_verifier_work_item_ref,
            prefix="team-work-item",
        )
        try:
            work_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
                id=work_item_id,
                team_run=graph.team_run,
                assigned_role=AgentRole.SOURCE_VERIFIER,
                max_attempts=1,
            )
        except TeamWorkItem.DoesNotExist as exc:
            raise SourceVerifierDjangoPortError(
                "DISCOVERY_SOURCE_VERIFIER_WORK_ITEM_INVALID",
                "SourceVerifier WorkItem is absent",
            ) from exc
        if (
            work_item.organization_id != graph.organization.id
            or work_item.execution_mode != ExecutionMode.LIVE
            or work_item.correlation_id != graph.team_run.correlation_id
            or work_item.simulation
            or work_item.scenario_id is not None
            or work_item.parent_work_item_id is not None
            or work_item.work_type != "LIVE_RESEARCH_ROUND_SOURCE_VERIFIER"
            or work_item.subject_type != "GROWTH_MANDATE"
            or work_item.subject_id != graph.mandate.id
            or work_item.input_refs != [plan.issuer_key_ref, evidence_index.evidence_index_ref]
            or work_item.required_artifact_schema
            != {"schema_version": SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3}
            or work_item.attempt_count != 1
            or work_item.deadline_at != graph.team_run.deadline_at
            or work_item.agent_definition_version != "source-verifier-live-v3"
            or work_item.toolset_version != "verified-evidence-no-tools-v3"
            or evidence_index.evidence_index_ref != run_input.evidence_index_ref
            or evidence_index.evidence_index_hash != run_input.evidence_index_hash
            or work_item.prompt_version != run_input.prompt_bundle_version
            or work_item.model_snapshot != run_input.model_bundle_version
            or work_item.status
            not in {
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.SUCCEEDED,
            }
        ):
            _fail("DISCOVERY_SOURCE_VERIFIER_EVIDENCE_INVALID", "scope changed")
        return _ContinuationVerifierGraphV2(
            team_run=graph.team_run,
            work_item=work_item,
            run_input=run_input,
            evidence_index=evidence_index,
        )


__all__ = ["DjangoDiscoveryRoundSourceVerifierRuntimePortV3"]
