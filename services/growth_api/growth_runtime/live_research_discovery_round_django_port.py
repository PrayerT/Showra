"""PostgreSQL port for one automatic official-discovery continuation round."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Literal

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from organizations.models import Organization, OrganizationStatus, OrganizationType
from providers.contracts import canonical_sha256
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
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .journey_contracts import canonical_payload_hash
from .live_research_discovery_round_activities import (
    LiveResearchDiscoveryRoundRuntimePortV2,
)
from .live_research_discovery_round_contracts import (
    DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
    DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundFinalizeRequestV2,
    LiveResearchDiscoveryRoundResultV2,
    LiveResearchDiscoveryRoundRunInputV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    LiveResearchDiscoveryRoundStatusV2,
    LiveResearchDiscoveryRoundTerminalReceiptV2,
    LiveResearchDiscoveryRoundTerminalRequestV2,
    assert_live_research_discovery_source_verifier_result_v2,
)
from .live_research_discovery_round_names import (
    live_research_discovery_round_child_workflow_id_v2,
)
from .live_research_official_batch import (
    LiveResearchOfficialBatchClaimStateV2,
    LiveResearchOfficialBatchExecutionResultV2,
    LiveResearchOfficialIssuerTerminalResultV2,
)
from .live_research_official_batch_adapter import (
    LiveResearchOfficialBatchSearchExecutorV2,
)
from .live_research_official_document_authority import (
    resolve_live_research_official_authorities_v1,
)
from .live_research_round_planning import (
    LiveResearchCycleProgressV2,
    LiveResearchSourceVerifierTerminalV2,
    build_live_research_source_verifier_terminal_v2,
    project_live_research_batch_round_snapshot_v2,
    reduce_live_research_cycle_v2,
)
from .live_research_round_scheduler import (
    LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2,
    LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2,
    LiveResearchRoundSchedulingIntentV2,
    build_live_research_round_scheduling_intent_v2,
    deterministic_live_research_round_team_run_id_v2,
    record_live_research_round_scheduling_intent_v2,
)
from .live_research_round_strategy import LiveResearchRoundActionV1
from .live_research_supervisor_names import LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
from .portfolio_django_port import mandate_content_hash
from .source_verifier_contracts import (
    SOURCE_VERIFICATION,
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierRunInputV3,
    SourceVerifierRunResultV3,
)
from .source_verifier_django_port import (
    SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3,
    SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3,
    SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3,
    SOURCE_VERIFIER_PROPOSAL_TARGET_V3,
)

LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_ATTEMPT_USAGE_KEY_V2 = (
    "live_research_discovery_round_batch_attempt_v2"
)
LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2 = (
    "live_research_discovery_round_batch_receipt_v2"
)
LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2 = (
    "live_research_discovery_round_source_verifier_claims_v2"
)
LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2 = (
    "live_research_discovery_round_source_verifier_terminals_v2"
)
LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2 = "live_research_discovery_round_result_v2"
LIVE_RESEARCH_DISCOVERY_ROUND_TERMINAL_USAGE_KEY_V2 = "live_research_discovery_round_terminal_v2"


class LiveResearchDiscoveryRoundPortError(RuntimeError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise LiveResearchDiscoveryRoundPortError(reason_code, message)


def _uuid_ref(value: str, *, prefix: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _fail("DISCOVERY_ROUND_REF_INVALID", f"expected {marker}")
    candidate = value.removeprefix(marker).split(":", 1)[0]
    try:
        parsed = uuid.UUID(candidate)
    except (TypeError, ValueError) as exc:
        raise LiveResearchDiscoveryRoundPortError(
            "DISCOVERY_ROUND_REF_INVALID",
            "reference has no canonical UUID",
        ) from exc
    if candidate != str(parsed):
        _fail("DISCOVERY_ROUND_REF_INVALID", "reference UUID is not canonical")
    return parsed


def _evidence_complete(item: LiveResearchOfficialIssuerTerminalResultV2) -> bool:
    evidence = item.official_evidence
    if evidence is None:
        return False
    supported = {
        predicate.predicate.value
        for predicate in evidence.evidence_index.predicate_evidence
        if any(value.official_excerpt is not None for value in predicate.evidence)
    }
    return {"DIRECT_ACCOUNT_ROLE", "MAKE_OR_BUY"}.issubset(supported)


def canonical_live_research_discovery_round_result_refs_v2(
    *,
    result: LiveResearchDiscoveryRoundResultV2,
    batch: LiveResearchDiscoveryRoundBatchReceiptV2,
    scheduling_intent: LiveResearchRoundSchedulingIntentV2 | None = None,
) -> list[str]:
    """Return the exact ordered, deduplicated terminal evidence closure."""

    refs: list[str] = [
        result.result_ref,
        result.round_snapshot.research_cycle_ref,
        result.round_snapshot.round_plan_ref,
        batch.receipt_ref,
        batch.batch_result_ref,
        result.round_snapshot.snapshot_ref,
        result.cycle_decision.decision_ref,
    ]
    if scheduling_intent is not None:
        refs.append(scheduling_intent.intent_ref)
    for issuer in batch.batch_result.issuer_terminal_results:
        refs.append(f"official-issuer-terminal:{issuer.result_hash[7:39]}")
        evidence = issuer.official_evidence
        if evidence is not None:
            refs.append(evidence.evidence_index.evidence_index_ref)
    for terminal in result.source_verifier_terminals:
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
    return list(dict.fromkeys(refs))


@dataclass(frozen=True, slots=True)
class _LockedRoundGraphV2:
    organization: Organization
    team_run: TeamRun
    binding: TeamRuntimeBinding
    mandate: GrowthMandate
    run_input: LiveResearchDiscoveryRoundRunInputV2


@dataclass(frozen=True, slots=True)
class _PreparedRoundBatchV2:
    run_input: LiveResearchDiscoveryRoundRunInputV2
    execution_request: object
    attempt_hash: str


def _assert_persisted_source_verifier_success_v2(
    *,
    graph: _LockedRoundGraphV2,
    plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    result: SourceVerifierRunResultV3,
) -> None:
    result_artifact_receipt = result.artifact_ref
    application_receipt = result.application_receipt
    assert result_artifact_receipt is not None
    assert application_receipt is not None
    artifact_id = _uuid_ref(
        result_artifact_receipt.artifact_ref,
        prefix="agent-artifact",
    )
    application_id = _uuid_ref(
        application_receipt.application_ref,
        prefix="artifact-application",
    )
    work_item_id = _uuid_ref(
        plan.run_input.source_verifier_work_item_ref,
        prefix="team-work-item",
    )
    candidate_id = _uuid_ref(
        plan.run_input.candidate_observation_ref,
        prefix="search-candidate-observation",
    )
    try:
        # The enclosing graph already serializes on Binding -> TeamRun ->
        # WorkItem.  These immutable receipts are read-only closure evidence;
        # taking row locks would incorrectly require UPDATE privilege from the
        # least-privilege LIVE role, especially for ArtifactApplication.
        artifact = AgentArtifact.objects.get(
            id=artifact_id,
            organization=graph.organization,
            team_run=graph.team_run,
            work_item_id=work_item_id,
        )
        application = ArtifactApplication.objects.get(
            id=application_id,
            organization=graph.organization,
            artifact=artifact,
        )
    except (AgentArtifact.DoesNotExist, ArtifactApplication.DoesNotExist) as exc:
        raise LiveResearchDiscoveryRoundPortError(
            "DISCOVERY_ROUND_VERIFIER_PERSISTED_CLOSURE_MISSING",
            "successful child receipts have no exact PostgreSQL closure",
        ) from exc
    try:
        payload = SourceVerificationArtifactV3.model_validate_json(
            json.dumps(
                artifact.structured_payload,
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    except ValueError as exc:
        raise LiveResearchDiscoveryRoundPortError(
            "DISCOVERY_ROUND_VERIFIER_PERSISTED_CLOSURE_DRIFTED",
            "successful child Artifact payload is invalid",
        ) from exc
    child_input = plan.run_input
    expected_source_refs = list(
        dict.fromkeys(
            [
                child_input.search_run_ref,
                child_input.candidate_observation_ref,
                child_input.account_researcher_work_item_ref,
                child_input.source_verifier_work_item_ref,
                child_input.evidence_index_ref,
                *payload.source_fetch_attempt_refs,
            ]
        )
    )
    work_item = artifact.work_item
    if child_input.study_ref.startswith("official-initial-batch-verification:"):
        expected_work_type = "LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER"
    elif child_input.study_ref.startswith("official-round-verification:"):
        expected_work_type = "LIVE_RESEARCH_ROUND_SOURCE_VERIFIER"
    else:
        _fail(
            "DISCOVERY_ROUND_VERIFIER_PERSISTED_CLOSURE_DRIFTED",
            "SourceVerifier study route is not an official round",
        )
    if (
        artifact.execution_mode != ExecutionMode.LIVE
        or artifact.simulation
        or artifact.scenario_id is not None
        or artifact.correlation_id != graph.team_run.correlation_id
        or artifact.producer_role != AgentRole.SOURCE_VERIFIER
        or artifact.artifact_type != SOURCE_VERIFICATION
        or artifact.schema_version != SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3
        or artifact.content_hash != result_artifact_receipt.content_hash
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE
        or artifact.model_snapshot != plan.run_input.model_bundle_version
        or artifact.prompt_version != plan.run_input.prompt_bundle_version
        or artifact.toolset_version != "verified-evidence-no-tools-v3"
        or artifact.policy_version != SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3
        or canonical_payload_hash(payload) != artifact.content_hash
        or payload.organization_id != child_input.organization_id
        or payload.team_run_id != child_input.team_run_id
        or payload.source_verifier_work_item_ref != child_input.source_verifier_work_item_ref
        or payload.candidate_observation_ref != child_input.candidate_observation_ref
        or payload.search_run_ref != child_input.search_run_ref
        or payload.evidence_index_ref != child_input.evidence_index_ref
        or payload.evidence_index_hash != child_input.evidence_index_hash
        or payload.prompt_bundle_version != child_input.prompt_bundle_version
        or payload.model_bundle_version != child_input.model_bundle_version
        or artifact.source_refs != expected_source_refs
        or artifact.evidence_refs != list(payload.evidence_snapshot_refs)
        or artifact.reason_codes != list(payload.reason_codes)
        or work_item.assigned_role != AgentRole.SOURCE_VERIFIER
        or work_item.work_type != expected_work_type
        or work_item.organization_id != graph.organization.id
        or work_item.team_run_id != graph.team_run.id
        or work_item.input_refs != [plan.issuer_key_ref, child_input.evidence_index_ref]
        or work_item.required_artifact_schema
        != {"schema_version": SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3}
        or work_item.status != TeamWorkItemStatus.SUCCEEDED
        or work_item.attempt_count != 1
        or work_item.max_attempts != 1
        or work_item.model_snapshot != child_input.model_bundle_version
        or work_item.prompt_version != child_input.prompt_bundle_version
        or work_item.toolset_version != "verified-evidence-no-tools-v3"
        or work_item.output_artifact_ids != [str(artifact.id)]
        or application.execution_mode != ExecutionMode.LIVE
        or application.simulation
        or application.scenario_id is not None
        or application.correlation_id != graph.team_run.correlation_id
        or application.application_type != SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V3
        or application.target_entity_type != SOURCE_VERIFIER_PROPOSAL_TARGET_V3
        or application.target_entity_id != candidate_id
        or application.target_version != 1
        or application.application_service_version != SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V3
        or application.policy_version != SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V3
    ):
        _fail(
            "DISCOVERY_ROUND_VERIFIER_PERSISTED_CLOSURE_DRIFTED",
            "successful child Artifact/Application crossed its exact scope",
        )
    artifact_key_hash = hashlib.sha256(
        f"{child_input.team_run_id}:{artifact.content_hash}".encode()
    ).hexdigest()[:32]
    artifact_write = SourceVerificationArtifactWriteV3(
        organization_id=child_input.organization_id,
        team_id=child_input.team_id,
        team_run_id=child_input.team_run_id,
        source_verifier_work_item_ref=child_input.source_verifier_work_item_ref,
        candidate_observation_ref=child_input.candidate_observation_ref,
        structured_output=payload,
        content_hash=artifact.content_hash,
        idempotency_key=f"source-verifier-artifact:{artifact_key_hash}",
    )
    application_key_hash = hashlib.sha256(
        (
            f"{child_input.team_run_id}:{result_artifact_receipt.artifact_ref}:"
            f"{artifact.content_hash}"
        ).encode()
    ).hexdigest()[:32]
    application_request = SourceVerifierApplicationRequestV3(
        organization_id=child_input.organization_id,
        team_run_id=child_input.team_run_id,
        candidate_observation_ref=child_input.candidate_observation_ref,
        artifact_ref=result_artifact_receipt.artifact_ref,
        artifact_content_hash=artifact.content_hash,
        idempotency_key=f"source-verifier-application:{application_key_hash}",
    )
    artifact_ledger = graph.team_run.usage.get(
        DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2,
    )
    application_ledger = graph.team_run.usage.get(
        DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2,
    )
    try:
        artifact_record = artifact_ledger[artifact_write.idempotency_key]
        persisted_artifact_receipt = SourceVerificationArtifactRefV3.model_validate_json(
            json.dumps(artifact_record["receipt"], ensure_ascii=False, sort_keys=True)
        )
        application_record = application_ledger[application_request.idempotency_key]
        application_receipt_row = SourceVerifierApplicationReceiptV3.model_validate_json(
            json.dumps(application_record["receipt"], ensure_ascii=False, sort_keys=True)
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise LiveResearchDiscoveryRoundPortError(
            "DISCOVERY_ROUND_VERIFIER_PERSISTED_CLOSURE_DRIFTED",
            "SourceVerifier receipt ledgers are absent or invalid",
        ) from exc
    if (
        artifact_record.get("request_hash") != canonical_payload_hash(artifact_write)
        or application_record.get("request_hash") != canonical_payload_hash(application_request)
        or persisted_artifact_receipt.content_hash != artifact.content_hash
        or canonical_payload_hash(persisted_artifact_receipt)
        != canonical_payload_hash(result_artifact_receipt)
        or application_receipt_row.artifact_ref != persisted_artifact_receipt.artifact_ref
        or application_receipt_row.artifact_content_hash != artifact.content_hash
        or application_receipt_row.status is not SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
        or canonical_payload_hash(application_receipt_row)
        != canonical_payload_hash(application_receipt)
    ):
        _fail(
            "DISCOVERY_ROUND_VERIFIER_PERSISTED_CLOSURE_DRIFTED",
            "successful child receipts are not the exact persisted ledgers",
        )


class DjangoPostgresLiveResearchDiscoveryRoundPortV2(LiveResearchDiscoveryRoundRuntimePortV2):
    def __init__(self, *, official_batch_executor: LiveResearchOfficialBatchSearchExecutorV2):
        self._official_batch_executor = official_batch_executor

    async def execute_round_batch(
        self,
        run_input: LiveResearchDiscoveryRoundRunInputV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        prepared = await sync_to_async(
            self._prepare_round_batch,
            thread_sensitive=True,
        )(run_input)
        if isinstance(prepared, LiveResearchDiscoveryRoundBatchReceiptV2):
            return prepared
        adapter_result = await sync_to_async(
            self._official_batch_executor.execute,
            thread_sensitive=False,
        )(
            prepared.execution_request,
            excluded_issuer_key_refs=run_input.excluded_issuer_key_refs,
        )
        return await sync_to_async(
            self._commit_round_batch,
            thread_sensitive=True,
        )(prepared, adapter_result.batch_result)

    async def claim_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2:
        return await sync_to_async(
            self._claim_source_verifier,
            thread_sensitive=True,
        )(plan)

    async def record_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2:
        return await sync_to_async(
            self._record_source_verifier_terminal,
            thread_sensitive=True,
        )(request)

    async def finalize_round(
        self,
        request: LiveResearchDiscoveryRoundFinalizeRequestV2,
    ) -> LiveResearchDiscoveryRoundResultV2:
        return await sync_to_async(self._finalize_round, thread_sensitive=True)(request)

    async def terminalize_round(
        self,
        request: LiveResearchDiscoveryRoundTerminalRequestV2,
    ) -> LiveResearchDiscoveryRoundTerminalReceiptV2:
        return await sync_to_async(self._terminalize_round, thread_sensitive=True)(request)

    @transaction.atomic
    def _prepare_round_batch(
        self,
        run_input: LiveResearchDiscoveryRoundRunInputV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2 | _PreparedRoundBatchV2:
        graph = self._locked_graph(run_input)
        existing = graph.team_run.usage.get(
            LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2
        )
        if existing is not None:
            return LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(existing, ensure_ascii=False, sort_keys=True)
            )
        if LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_ATTEMPT_USAGE_KEY_V2 in graph.team_run.usage:
            _fail(
                "DISCOVERY_ROUND_BATCH_ALREADY_BEGUN",
                "an unsettled network claim may never execute twice",
            )
        window = run_input.round_plan.window_template.publication_window
        execution_request = run_input.source_execution_request.model_copy(
            update={
                "team_run_id": run_input.team_run_id,
                "date_from": window.date_from,
                "date_to": window.date_to,
            }
        )
        execution_request = type(run_input.source_execution_request).model_validate(
            execution_request.model_dump(mode="json")
        )
        attempt_body = {
            "schema_version": "showra.growth.live-research-discovery-round-batch-attempt.v2",
            "organization_id": run_input.organization_id,
            "team_run_id": run_input.team_run_id,
            "round_plan_ref": run_input.round_plan.round_plan_ref,
            "round_plan_hash": run_input.round_plan.round_plan_hash,
            "execution_request_hash": canonical_payload_hash(execution_request),
            "excluded_issuer_key_refs": run_input.excluded_issuer_key_refs,
            "state": "BEGUN",
            "network_activity_max_attempts": 1,
        }
        attempt_hash = canonical_sha256(attempt_body)
        attempt = {
            **attempt_body,
            "attempt_ref": f"discovery-round-batch-attempt:{attempt_hash[7:39]}",
            "attempt_hash": attempt_hash,
        }
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_ATTEMPT_USAGE_KEY_V2] = attempt
        graph.team_run.usage = usage
        if graph.team_run.status == TeamRunStatus.QUEUED:
            graph.team_run.status = TeamRunStatus.RUNNING
            graph.team_run.started_at = timezone.now()
        graph.team_run.save(update_fields=["usage", "status", "started_at", "updated_at"])
        return _PreparedRoundBatchV2(
            run_input=run_input,
            execution_request=execution_request,
            attempt_hash=attempt_hash,
        )

    @transaction.atomic
    def _commit_round_batch(
        self,
        prepared: _PreparedRoundBatchV2,
        batch_result: LiveResearchOfficialBatchExecutionResultV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        graph = self._locked_graph(prepared.run_input)
        existing = graph.team_run.usage.get(
            LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2
        )
        if existing is not None:
            return LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(existing, ensure_ascii=False, sort_keys=True)
            )
        attempt = graph.team_run.usage.get(LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_ATTEMPT_USAGE_KEY_V2)
        if not isinstance(attempt, dict) or attempt.get("attempt_hash") != prepared.attempt_hash:
            _fail("DISCOVERY_ROUND_BATCH_CLAIM_DRIFTED", "network claim changed")
        batch_result = LiveResearchOfficialBatchExecutionResultV2.model_validate_json(
            batch_result.model_dump_json()
        )
        request = batch_result.request
        run_input = prepared.run_input
        if (
            request.organization_id != run_input.organization_id
            or request.team_run_id != run_input.team_run_id
            or request.discovery_request != run_input.round_plan.window_template.discovery_request
            or request.excluded_issuer_key_refs != run_input.excluded_issuer_key_refs
            or request.official_research_cycle_authority
            != run_input.official_research_cycle_authority
            or request.official_research_cycle_authority_hash
            != run_input.official_research_cycle_authority_hash
            or request.query_plan_artifact_ref != run_input.source_query_plan_artifact_ref
            or request.query_plan_artifact_hash != run_input.source_query_plan_artifact_hash
        ):
            _fail("DISCOVERY_ROUND_BATCH_SCOPE_MISMATCH", "batch crossed frozen round input")

        plans = self._ensure_verifier_work_items_and_plans(graph, batch_result=batch_result)
        batch_ref = f"official-batch-result:{batch_result.result_hash[7:39]}"
        receipt_body = {
            "schema_version": "showra.growth.live-research-discovery-round-batch-receipt.v2",
            "organization_id": run_input.organization_id,
            "team_run_id": run_input.team_run_id,
            "research_cycle_ref": run_input.round_plan.research_cycle_ref,
            "round_number": run_input.round_plan.round_number,
            "batch_result_ref": batch_ref,
            "batch_result_hash": batch_result.result_hash,
            "batch_result": batch_result,
            "source_verifier_plans": plans,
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
        usage[LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2] = receipt.model_dump(
            mode="json"
        )
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt

    def _ensure_verifier_work_items_and_plans(
        self,
        graph: _LockedRoundGraphV2,
        *,
        batch_result: LiveResearchOfficialBatchExecutionResultV2,
    ) -> tuple[LiveResearchDiscoveryRoundSourceVerifierPlanV2, ...]:
        run_input = graph.run_input
        now = timezone.now()
        account_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"showra:{run_input.team_run_id}:continuation-account-lineage:v2",
        )
        account_input_refs = [
            run_input.source_query_plan_artifact_ref,
            run_input.source_risk_review_artifact_ref,
        ]
        account_schema = {"schema_version": "showra.growth.account-discovery-query-plan.v2"}
        account_key = f"live-research-round:{graph.team_run.id}:query-lineage"
        account_item, _created = TeamWorkItem.objects.get_or_create(
            id=account_id,
            defaults={
                "organization": graph.organization,
                "execution_mode": ExecutionMode.LIVE,
                "correlation_id": graph.team_run.correlation_id,
                "simulation": False,
                "scenario_id": None,
                "team_run": graph.team_run,
                "assigned_role": AgentRole.ACCOUNT_RESEARCHER,
                "work_type": "LIVE_RESEARCH_CONTINUATION_QUERY_LINEAGE",
                "subject_type": "GROWTH_MANDATE",
                "subject_id": graph.mandate.id,
                "input_refs": account_input_refs,
                "required_artifact_schema": account_schema,
                "idempotency_key": account_key,
                "priority": 1,
                "status": TeamWorkItemStatus.SUCCEEDED,
                "attempt_count": 0,
                "max_attempts": 1,
                "not_before": now,
                "deadline_at": graph.team_run.deadline_at,
                "agent_definition_version": "live-research-query-lineage-reuse-v2",
                "prompt_version": "no-proposal-agent-reexecution-v2",
                "model_snapshot": "no-model-request-v2",
                "toolset_version": "no-tools-v1",
                "output_artifact_ids": [],
            },
        )
        if (
            account_item.organization_id != graph.organization.id
            or account_item.execution_mode != ExecutionMode.LIVE
            or account_item.correlation_id != graph.team_run.correlation_id
            or account_item.simulation
            or account_item.scenario_id is not None
            or account_item.team_run_id != graph.team_run.id
            or account_item.parent_work_item_id is not None
            or account_item.assigned_role != AgentRole.ACCOUNT_RESEARCHER
            or account_item.work_type != "LIVE_RESEARCH_CONTINUATION_QUERY_LINEAGE"
            or account_item.subject_type != "GROWTH_MANDATE"
            or account_item.subject_id != graph.mandate.id
            or account_item.input_refs != account_input_refs
            or account_item.required_artifact_schema != account_schema
            or account_item.idempotency_key != account_key
            or account_item.status != TeamWorkItemStatus.SUCCEEDED
            or account_item.attempt_count != 0
            or account_item.max_attempts != 1
            or account_item.deadline_at != graph.team_run.deadline_at
            or account_item.agent_definition_version != "live-research-query-lineage-reuse-v2"
            or account_item.prompt_version != "no-proposal-agent-reexecution-v2"
            or account_item.model_snapshot != "no-model-request-v2"
            or account_item.toolset_version != "no-tools-v1"
            or account_item.output_artifact_ids
        ):
            _fail(
                "DISCOVERY_ROUND_QUERY_LINEAGE_WORK_ITEM_DRIFTED",
                "continuation query-lineage WorkItem changed",
            )
        plans: list[LiveResearchDiscoveryRoundSourceVerifierPlanV2] = []
        expected_work_item_ids = {account_item.id}
        for terminal in sorted(
            (
                item
                for item in batch_result.issuer_terminal_results
                if item.terminal_fetch_claim.state
                is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED
                and _evidence_complete(item)
                and item.issuer_key.issuer_key_ref
                not in run_input.round_plan.excluded_issuer_key_refs
            ),
            key=lambda value: value.issuer_key.issuer_key_ref,
        ):
            evidence = terminal.official_evidence
            assert evidence is not None
            index = evidence.evidence_index
            issuer_ref = terminal.issuer_key.issuer_key_ref
            source_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"showra:{run_input.team_run_id}:{issuer_ref}:source-verifier:v2",
            )
            source_input_refs = [issuer_ref, index.evidence_index_ref]
            source_schema = {"schema_version": SOURCE_VERIFIER_ARTIFACT_SCHEMA_V3}
            source_key = (
                f"live-research-round:{graph.team_run.id}:source-verifier:"
                f"{issuer_ref.rsplit(':', 1)[-1]}"
            )
            source_item, _created = TeamWorkItem.objects.get_or_create(
                id=source_id,
                defaults={
                    "organization": graph.organization,
                    "execution_mode": ExecutionMode.LIVE,
                    "correlation_id": graph.team_run.correlation_id,
                    "simulation": False,
                    "scenario_id": None,
                    "team_run": graph.team_run,
                    "assigned_role": AgentRole.SOURCE_VERIFIER,
                    "work_type": "LIVE_RESEARCH_ROUND_SOURCE_VERIFIER",
                    "subject_type": "GROWTH_MANDATE",
                    "subject_id": graph.mandate.id,
                    "input_refs": source_input_refs,
                    "required_artifact_schema": source_schema,
                    "idempotency_key": source_key,
                    "priority": 10 + len(plans),
                    "status": TeamWorkItemStatus.QUEUED,
                    "attempt_count": 0,
                    "max_attempts": 1,
                    "not_before": now,
                    "deadline_at": graph.team_run.deadline_at,
                    "agent_definition_version": "source-verifier-live-v3",
                    "prompt_version": run_input.source_verifier_prompt_bundle_version,
                    "model_snapshot": run_input.source_verifier_model_bundle_version,
                    "toolset_version": "verified-evidence-no-tools-v3",
                    "output_artifact_ids": [],
                },
            )
            if (
                source_item.organization_id != graph.organization.id
                or source_item.execution_mode != ExecutionMode.LIVE
                or source_item.correlation_id != graph.team_run.correlation_id
                or source_item.simulation
                or source_item.scenario_id is not None
                or source_item.team_run_id != graph.team_run.id
                or source_item.parent_work_item_id is not None
                or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
                or source_item.work_type != "LIVE_RESEARCH_ROUND_SOURCE_VERIFIER"
                or source_item.subject_type != "GROWTH_MANDATE"
                or source_item.subject_id != graph.mandate.id
                or source_item.input_refs != source_input_refs
                or source_item.required_artifact_schema != source_schema
                or source_item.idempotency_key != source_key
                or source_item.status
                not in {
                    TeamWorkItemStatus.QUEUED,
                    TeamWorkItemStatus.RUNNING,
                    TeamWorkItemStatus.SUCCEEDED,
                    TeamWorkItemStatus.FAILED,
                }
                or source_item.attempt_count not in {0, 1}
                or source_item.max_attempts != 1
                or source_item.deadline_at != graph.team_run.deadline_at
                or source_item.agent_definition_version != "source-verifier-live-v3"
                or source_item.prompt_version != run_input.source_verifier_prompt_bundle_version
                or source_item.model_snapshot != run_input.source_verifier_model_bundle_version
                or source_item.toolset_version != "verified-evidence-no-tools-v3"
            ):
                _fail(
                    "DISCOVERY_ROUND_SOURCE_VERIFIER_WORK_ITEM_DRIFTED",
                    "continuation SourceVerifier WorkItem changed",
                )
            expected_work_item_ids.add(source_item.id)
            verifier_input = SourceVerifierRunInputV3(
                organization_id=run_input.organization_id,
                team_id=run_input.team_id,
                runtime_binding_id=run_input.runtime_binding_id,
                team_run_id=run_input.team_run_id,
                activation_epoch=run_input.activation_epoch,
                binding_generation=run_input.binding_generation,
                mandate_ref=run_input.mandate_ref,
                mandate_version=run_input.mandate_version,
                mandate_content_hash=run_input.mandate_content_hash,
                study_ref=(
                    f"official-round-verification:{run_input.round_plan.round_plan_hash[7:39]}"
                ),
                candidate_observation_ref=index.candidate_observation_ref,
                search_run_ref=index.search_run_ref,
                account_researcher_work_item_ref=f"team-work-item:{account_item.id}",
                source_verifier_work_item_ref=f"team-work-item:{source_item.id}",
                evidence_index_ref=index.evidence_index_ref,
                evidence_index_hash=index.evidence_index_hash,
                source_policy_set_ref=index.source_policy_set_ref,
                source_policy_set_hash=index.source_policy_set_hash,
                prompt_bundle_version=run_input.source_verifier_prompt_bundle_version,
                model_bundle_version=run_input.source_verifier_model_bundle_version,
            )
            input_hash = canonical_payload_hash(verifier_input)
            plan_body = {
                "schema_version": "showra.growth.live-research-round-source-verifier-plan.v2",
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
        if len(plans) > run_input.limits.max_source_verifier_model_requests:
            _fail(
                "DISCOVERY_ROUND_SOURCE_VERIFIER_LIMIT_EXCEEDED",
                "eligible verifier plans exceeded the frozen round limit",
            )
        prior_model_requests = sum(
            item.source_verifier_model_request_count for item in run_input.completed_round_snapshots
        )
        if (
            prior_model_requests + len(plans)
            > run_input.official_research_cycle_authority.max_source_verifier_model_requests_total
        ):
            _fail(
                "DISCOVERY_ROUND_SOURCE_VERIFIER_CYCLE_BUDGET_EXCEEDED",
                "all verifier children must fit before the first model claim",
            )
        actual_work_item_ids = set(
            TeamWorkItem.objects.select_for_update(of=("self",))
            .filter(team_run=graph.team_run)
            .values_list("id", flat=True)
        )
        if actual_work_item_ids != expected_work_item_ids:
            _fail(
                "DISCOVERY_ROUND_WORK_ITEM_SET_DRIFTED",
                "continuation TeamRun has missing or extra WorkItems",
            )
        return tuple(plans)

    @transaction.atomic
    def _claim_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2:
        run_input = self._run_input_for_team_run(plan.run_input.team_run_id)
        graph = self._locked_graph(run_input)
        batch = self._batch_receipt(graph.team_run)
        expected = next(
            (
                item
                for item in batch.source_verifier_plans
                if item.issuer_key_ref == plan.issuer_key_ref
            ),
            None,
        )
        if expected != plan:
            _fail("DISCOVERY_ROUND_VERIFIER_PLAN_DRIFTED", "verifier plan changed")
        claims = dict(
            graph.team_run.usage.get(
                LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
                {},
            )
        )
        work_item_id = _uuid_ref(
            plan.run_input.source_verifier_work_item_ref,
            prefix="team-work-item",
        )
        stored = claims.get(plan.issuer_key_ref)
        if stored is not None:
            claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate_json(
                json.dumps(stored, ensure_ascii=False, sort_keys=True)
            )
            if (
                claim.organization_id != run_input.organization_id
                or claim.team_run_id != run_input.team_run_id
                or claim.issuer_key_ref != plan.issuer_key_ref
                or claim.plan_ref != plan.plan_ref
                or claim.plan_hash != plan.plan_hash
                or claim.state != "BEGUN"
                or claim.model_request_limit != 1
            ):
                _fail("DISCOVERY_ROUND_VERIFIER_CLAIM_DRIFTED", "claim changed")
            work_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
                id=work_item_id,
                team_run=graph.team_run,
            )
            terminal_exists = plan.issuer_key_ref in graph.team_run.usage.get(
                LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
                {},
            )
            allowed_statuses = (
                {
                    TeamWorkItemStatus.SUCCEEDED,
                    TeamWorkItemStatus.FAILED,
                }
                if terminal_exists
                else {TeamWorkItemStatus.RUNNING}
            )
            if work_item.attempt_count != 1 or work_item.status not in allowed_statuses:
                _fail(
                    "DISCOVERY_ROUND_VERIFIER_WORK_ITEM_DRIFTED",
                    "claimed SourceVerifier WorkItem changed",
                )
            return claim
        body = {
            "schema_version": "showra.growth.live-research-round-source-verifier-claim.v2",
            "organization_id": run_input.organization_id,
            "team_run_id": run_input.team_run_id,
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
        claims[plan.issuer_key_ref] = claim.model_dump(mode="json")
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2] = claims
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        updated = TeamWorkItem.objects.filter(
            id=work_item_id,
            team_run=graph.team_run,
            status=TeamWorkItemStatus.QUEUED,
            attempt_count=0,
        ).update(
            status=TeamWorkItemStatus.RUNNING,
            attempt_count=1,
            updated_at=timezone.now(),
        )
        if updated != 1:
            _fail(
                "DISCOVERY_ROUND_VERIFIER_WORK_ITEM_CLAIM_FAILED",
                "SourceVerifier WorkItem was not atomically claimed",
            )
        return claim

    @transaction.atomic
    def _record_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2:
        plan = request.plan
        run_input = self._run_input_for_team_run(plan.run_input.team_run_id)
        graph = self._locked_graph(run_input)
        claims = graph.team_run.usage.get(
            LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_CLAIMS_USAGE_KEY_V2,
            {},
        )
        persisted_claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate_json(
            json.dumps(
                claims.get(plan.issuer_key_ref),
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        if persisted_claim != request.claim:
            _fail("DISCOVERY_ROUND_VERIFIER_CLAIM_DRIFTED", "terminal crossed claim")
        terminals = dict(
            graph.team_run.usage.get(
                LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
                {},
            )
        )
        stored = terminals.get(plan.issuer_key_ref)
        if stored is not None:
            terminal = LiveResearchSourceVerifierTerminalV2.model_validate_json(
                json.dumps(stored, ensure_ascii=False, sort_keys=True)
            )
            work_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
                id=_uuid_ref(
                    plan.run_input.source_verifier_work_item_ref,
                    prefix="team-work-item",
                ),
                team_run=graph.team_run,
            )
            expected_status = (
                TeamWorkItemStatus.SUCCEEDED
                if terminal.state == "SUCCEEDED"
                else TeamWorkItemStatus.FAILED
            )
            if work_item.attempt_count != 1 or work_item.status != expected_status:
                _fail(
                    "DISCOVERY_ROUND_VERIFIER_WORK_ITEM_DRIFTED",
                    "terminal SourceVerifier WorkItem changed",
                )
            return terminal

        if request.state == "SUCCEEDED":
            result = request.source_verifier_result
            assert result is not None
            try:
                assert_live_research_discovery_source_verifier_result_v2(
                    plan=plan,
                    result=result,
                )
            except ValueError as exc:
                raise LiveResearchDiscoveryRoundPortError(
                    "DISCOVERY_ROUND_VERIFIER_RESULT_INVALID",
                    "success crossed its exact child receipt boundary",
                ) from exc
            _assert_persisted_source_verifier_success_v2(
                graph=graph,
                plan=plan,
                result=result,
            )
            artifact = result.artifact_ref
            application = result.application_receipt
            usage = result.usage
            if artifact is None or application is None or usage is None:
                _fail("DISCOVERY_ROUND_VERIFIER_RESULT_INVALID", "success is incomplete")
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
                model_request_count=usage.requests,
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
                "model_request_count": request.model_request_count,
            }
            result_hash = canonical_payload_hash(failure_body)
            terminal = build_live_research_source_verifier_terminal_v2(
                issuer_key_ref=plan.issuer_key_ref,
                run_input_ref=plan.run_input_ref,
                run_input_hash=plan.run_input_hash,
                evidence_index_ref=plan.evidence_index_ref,
                evidence_index_hash=plan.evidence_index_hash,
                source_verifier_result_ref=(f"source-verifier-failure:{result_hash[:32]}"),
                source_verifier_result_hash=result_hash,
                state=request.state,
                model_request_count=request.model_request_count,
                failure_code=request.failure_code,
            )
            next_status = TeamWorkItemStatus.FAILED
            error_code = request.failure_code or "SOURCE_VERIFIER_FAILED"
        work_item_id = _uuid_ref(
            plan.run_input.source_verifier_work_item_ref,
            prefix="team-work-item",
        )
        if request.state == "SUCCEEDED":
            work_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
                id=work_item_id,
                team_run=graph.team_run,
                status=TeamWorkItemStatus.SUCCEEDED,
                attempt_count=1,
            )
            if work_item.output_artifact_ids != [
                artifact.artifact_ref.removeprefix("agent-artifact:")
            ]:
                _fail(
                    "DISCOVERY_ROUND_VERIFIER_WORK_ITEM_DRIFTED",
                    "successful SourceVerifier WorkItem has no exact artifact",
                )
        else:
            updated = TeamWorkItem.objects.filter(
                id=work_item_id,
                team_run=graph.team_run,
                status=TeamWorkItemStatus.RUNNING,
                attempt_count=1,
            ).update(
                status=next_status,
                error_code=error_code,
                updated_at=timezone.now(),
            )
            if updated != 1:
                _fail(
                    "DISCOVERY_ROUND_VERIFIER_WORK_ITEM_TERMINAL_CAS_FAILED",
                    "SourceVerifier WorkItem was not atomically terminalized",
                )
        terminals[plan.issuer_key_ref] = terminal.model_dump(mode="json")
        usage_payload = dict(graph.team_run.usage)
        usage_payload[LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2] = (
            terminals
        )
        graph.team_run.usage = usage_payload
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return terminal

    @transaction.atomic
    def _finalize_round(
        self,
        request: LiveResearchDiscoveryRoundFinalizeRequestV2,
    ) -> LiveResearchDiscoveryRoundResultV2:
        graph = self._locked_graph(request.run_input, allow_terminal=True)
        batch = self._batch_receipt(graph.team_run)
        terminal_ledger = graph.team_run.usage.get(
            LIVE_RESEARCH_DISCOVERY_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
            {},
        )
        terminals = tuple(
            LiveResearchSourceVerifierTerminalV2.model_validate_json(
                json.dumps(
                    terminal_ledger[item.issuer_key_ref],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            for item in batch.source_verifier_plans
        )
        stored = graph.team_run.usage.get(LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2)
        if stored is not None:
            result = LiveResearchDiscoveryRoundResultV2.model_validate_json(
                json.dumps(stored, ensure_ascii=False, sort_keys=True)
            )
            raw_intent = graph.team_run.usage.get(
                LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2
            )
            scheduling_intent = None
            if result.cycle_decision.action is LiveResearchRoundActionV1.ITERATE:
                try:
                    scheduling_intent = LiveResearchRoundSchedulingIntentV2.model_validate_json(
                        json.dumps(
                            raw_intent,
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    )
                except (TypeError, ValueError) as exc:
                    raise LiveResearchDiscoveryRoundPortError(
                        "DISCOVERY_ROUND_SCHEDULING_INTENT_INVALID",
                        "completed ITERATE result has no exact scheduling intent",
                    ) from exc
            if (
                batch != request.batch_receipt
                or terminals != request.source_verifier_terminals
                or result.source_verifier_terminals != terminals
                or result.team_run_id != request.run_input.team_run_id
                or result.research_cycle_ref
                != request.run_input.research_cycle_plan.research_cycle_ref
                or result.round_snapshot.round_plan_ref
                != request.run_input.round_plan.round_plan_ref
                or (
                    scheduling_intent is not None
                    and scheduling_intent.decision != result.cycle_decision
                )
                or (
                    result.cycle_decision.action is not LiveResearchRoundActionV1.ITERATE
                    and raw_intent is not None
                )
                or graph.team_run.status != TeamRunStatus.COMPLETED
                or graph.team_run.outcome != TeamRunOutcome.NOOP
                or graph.team_run.completed_at is None
                or graph.team_run.error_code
                or graph.team_run.result_refs
                != canonical_live_research_discovery_round_result_refs_v2(
                    result=result,
                    batch=batch,
                    scheduling_intent=scheduling_intent,
                )
            ):
                _fail(
                    "DISCOVERY_ROUND_RESULT_CLOSURE_DRIFTED",
                    "TeamRun result refs changed after completion",
                )
            return result
        graph = self._locked_graph(request.run_input)
        if batch != request.batch_receipt:
            _fail("DISCOVERY_ROUND_BATCH_RECEIPT_DRIFTED", "finalizer batch changed")
        if terminals != request.source_verifier_terminals:
            _fail("DISCOVERY_ROUND_VERIFIER_TERMINALS_DRIFTED", "terminals changed")
        snapshots = (*request.run_input.completed_round_snapshots,)
        snapshot = project_live_research_batch_round_snapshot_v2(
            request.run_input.research_cycle_plan,
            request.run_input.round_plan,
            batch.batch_result,
            batch_result_ref=batch.batch_result_ref,
            previous_rounds=snapshots,
            source_verifier_terminals=terminals,
        )
        completed = (*snapshots, snapshot)
        decision = reduce_live_research_cycle_v2(
            LiveResearchCycleProgressV2(
                cycle_plan=request.run_input.research_cycle_plan,
                completed_rounds=completed,
            )
        )
        result_body = {
            "schema_version": "showra.growth.live-research-discovery-round-result.v2",
            "organization_id": request.run_input.organization_id,
            "team_id": request.run_input.team_id,
            "runtime_binding_id": request.run_input.runtime_binding_id,
            "team_run_id": request.run_input.team_run_id,
            "activation_epoch": request.run_input.activation_epoch,
            "binding_generation": request.run_input.binding_generation,
            "mandate_ref": request.run_input.mandate_ref,
            "mandate_version": request.run_input.mandate_version,
            "research_cycle_ref": request.run_input.round_plan.research_cycle_ref,
            "round_number": request.run_input.round_plan.round_number,
            "status": LiveResearchDiscoveryRoundStatusV2.COMPLETED,
            "outcome": "NOOP",
            "round_snapshot": snapshot,
            "cycle_decision": decision,
            "source_verifier_terminals": terminals,
            "search_provider_call_count": 1,
            "proposal_model_request_count": 0,
            "source_verifier_model_request_count": sum(
                item.model_request_count for item in terminals
            ),
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "page_write_count": 0,
            "channel_write_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
            "external_side_effect_count": 0,
        }
        result_hash = canonical_payload_hash(
            {
                **result_body,
                "round_snapshot": snapshot.model_dump(mode="json"),
                "cycle_decision": decision.model_dump(mode="json"),
                "source_verifier_terminals": [item.model_dump(mode="json") for item in terminals],
            }
        )
        result = LiveResearchDiscoveryRoundResultV2(
            **result_body,
            result_ref=f"discovery-round-result:{result_hash[:32]}",
            result_hash=result_hash,
        )
        scheduling_intent = None
        if decision.action is LiveResearchRoundActionV1.ITERATE:
            directive = decision.next_round_directive
            assert directive is not None
            next_id = deterministic_live_research_round_team_run_id_v2(
                research_cycle_ref=decision.research_cycle_ref,
                round_number=directive.next_round_plan.round_number,
            )
            next_input = request.run_input.model_copy(
                update={
                    "team_run_id": f"team-run:{next_id}",
                    "completed_round_snapshots": completed,
                    "round_plan": directive.next_round_plan,
                    "excluded_issuer_key_refs": directive.excluded_issuer_key_refs,
                }
            )
            next_input = LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
                next_input.model_dump_json()
            )
            scheduling_intent = build_live_research_round_scheduling_intent_v2(
                decision=decision,
                next_run_input=next_input,
                source_domain_revision=graph.binding.last_domain_revision,
            )
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_DISCOVERY_ROUND_RESULT_USAGE_KEY_V2] = result.model_dump(mode="json")
        graph.team_run.usage = usage
        graph.team_run.status = TeamRunStatus.COMPLETED
        graph.team_run.outcome = TeamRunOutcome.NOOP
        graph.team_run.result_refs = canonical_live_research_discovery_round_result_refs_v2(
            result=result,
            batch=batch,
            scheduling_intent=scheduling_intent,
        )
        graph.team_run.completed_at = timezone.now()
        graph.team_run.error_code = ""
        graph.team_run.save(
            update_fields=[
                "usage",
                "status",
                "outcome",
                "result_refs",
                "completed_at",
                "error_code",
                "updated_at",
            ]
        )
        if scheduling_intent is not None:
            record_live_research_round_scheduling_intent_v2(
                graph.team_run,
                scheduling_intent,
            )
        return result

    @transaction.atomic
    def _terminalize_round(
        self,
        request: LiveResearchDiscoveryRoundTerminalRequestV2,
    ) -> LiveResearchDiscoveryRoundTerminalReceiptV2:
        run_input = self._run_input_for_team_run(request.team_run_id)
        if request.organization_id != run_input.organization_id:
            _fail(
                "DISCOVERY_ROUND_TERMINAL_SCOPE_MISMATCH",
                "terminal request crossed the persisted organization fence",
            )
        graph = self._locked_graph(run_input, allow_terminal=True)
        stored = graph.team_run.usage.get(LIVE_RESEARCH_DISCOVERY_ROUND_TERMINAL_USAGE_KEY_V2)
        if stored is not None:
            return LiveResearchDiscoveryRoundTerminalReceiptV2.model_validate_json(
                json.dumps(stored, ensure_ascii=False, sort_keys=True)
            )
        if graph.team_run.status in {
            TeamRunStatus.COMPLETED,
            TeamRunStatus.FAILED,
            TeamRunStatus.TIMED_OUT,
            TeamRunStatus.CANCELLED,
        }:
            final_status = (
                LiveResearchDiscoveryRoundStatusV2.TIMED_OUT
                if graph.team_run.status == TeamRunStatus.TIMED_OUT
                else LiveResearchDiscoveryRoundStatusV2.FAILED
            )
        else:
            final_status = request.requested_status
            graph.team_run.status = (
                TeamRunStatus.TIMED_OUT
                if final_status is LiveResearchDiscoveryRoundStatusV2.TIMED_OUT
                else TeamRunStatus.FAILED
            )
            graph.team_run.outcome = TeamRunOutcome.DEGRADED
            graph.team_run.error_code = request.reason_code
            graph.team_run.completed_at = timezone.now()
        attempt_state: Literal["FAILED", "UNKNOWN"] = (
            "UNKNOWN"
            if LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_ATTEMPT_USAGE_KEY_V2 in graph.team_run.usage
            else "FAILED"
        )
        receipt = LiveResearchDiscoveryRoundTerminalReceiptV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            final_status=final_status,
            attempt_state=attempt_state,
            reason_code=request.reason_code,
        )
        usage = dict(graph.team_run.usage)
        usage[LIVE_RESEARCH_DISCOVERY_ROUND_TERMINAL_USAGE_KEY_V2] = receipt.model_dump(mode="json")
        graph.team_run.usage = usage
        graph.team_run.save(
            update_fields=[
                "usage",
                "status",
                "outcome",
                "error_code",
                "completed_at",
                "updated_at",
            ]
        )
        TeamWorkItem.objects.filter(
            team_run=graph.team_run,
            status__in=[
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.RETRY_WAIT,
            ],
        ).update(
            status=TeamWorkItemStatus.FAILED,
            error_code=request.reason_code,
            updated_at=timezone.now(),
        )
        return receipt

    def _run_input_for_team_run(
        self,
        team_run_ref: str,
    ) -> LiveResearchDiscoveryRoundRunInputV2:
        run_id = _uuid_ref(team_run_ref, prefix="team-run")
        try:
            usage = TeamRun.objects.values_list("usage", flat=True).get(pk=run_id)
            return LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
                json.dumps(
                    usage[LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        except (KeyError, TeamRun.DoesNotExist, TypeError, ValueError) as exc:
            raise LiveResearchDiscoveryRoundPortError(
                "DISCOVERY_ROUND_INPUT_LEDGER_INVALID",
                "continuation TeamRun input is absent or invalid",
            ) from exc

    @staticmethod
    def _batch_receipt(team_run: TeamRun) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        try:
            return LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
                json.dumps(
                    team_run.usage[LIVE_RESEARCH_DISCOVERY_ROUND_BATCH_RECEIPT_USAGE_KEY_V2],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchDiscoveryRoundPortError(
                "DISCOVERY_ROUND_BATCH_RECEIPT_INVALID",
                "batch receipt is absent or invalid",
            ) from exc

    @staticmethod
    def _locked_graph(
        run_input: LiveResearchDiscoveryRoundRunInputV2,
        *,
        allow_terminal: bool = False,
    ) -> _LockedRoundGraphV2:
        organization_id = _uuid_ref(run_input.organization_id, prefix="organization")
        team_id = _uuid_ref(run_input.team_id, prefix="company-growth-team")
        binding_id = _uuid_ref(run_input.runtime_binding_id, prefix="runtime-binding")
        run_id = _uuid_ref(run_input.team_run_id, prefix="team-run")
        mandate_id = _uuid_ref(run_input.mandate_ref, prefix="growth-mandate")
        # The minimal LIVE Worker role may update only its binding-independent
        # TeamRun/WorkItem ledgers.  Organization, Team, and Mandate are
        # immutable read fences here and must never be row-locked (PostgreSQL
        # SELECT FOR UPDATE requires UPDATE privilege).
        organization = Organization.objects.get(pk=organization_id)
        team = organization.growth_teams.get(pk=team_id)
        binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
            pk=binding_id,
            organization=organization,
            team=team,
        )
        team_run = TeamRun.objects.select_for_update(of=("self",)).get(
            pk=run_id,
            organization=organization,
            team=team,
            runtime_binding=binding,
        )
        mandate = GrowthMandate.objects.get(
            pk=mandate_id,
            organization=organization,
            company_growth_team=team,
        )
        try:
            persisted = LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
                json.dumps(
                    team_run.usage[LIVE_RESEARCH_DISCOVERY_ROUND_RUN_INPUT_USAGE_KEY_V2],
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveResearchDiscoveryRoundPortError(
                "DISCOVERY_ROUND_INPUT_LEDGER_INVALID",
                "persisted continuation input is invalid",
            ) from exc
        now = timezone.now()
        open_statuses = {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}
        expected_child_workflow_id = live_research_discovery_round_child_workflow_id_v2(
            team_id=run_input.team_id,
            activation_epoch=run_input.activation_epoch,
            team_run_id=run_input.team_run_id,
        )
        if (
            persisted != run_input
            or organization.id != organization_id
            or team.id != team_id
            or binding.organization_id != organization_id
            or binding.team_id != team_id
            or binding.execution_mode != ExecutionMode.LIVE
            or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
            or binding.task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
            or binding.simulation
            or binding.scenario_id is not None
            or binding.activation_epoch != run_input.activation_epoch
            or binding.generation != run_input.binding_generation
            or binding.mandate_id != mandate_id
            or binding.mandate_version != run_input.mandate_version
            or team_run.execution_mode != ExecutionMode.LIVE
            or team_run.simulation
            or team_run.scenario_id is not None
            or team_run.correlation_id != binding.correlation_id
            or team_run.mandate_id != mandate_id
            or team_run.mandate_version != run_input.mandate_version
            or team_run.child_workflow_id != expected_child_workflow_id
            or team_run.input_cursor != run_input.round_plan.window_template.cursor.cursor_ref
            or team_run.limits != run_input.limits.model_dump(mode="json")
            or (not allow_terminal and team_run.status not in open_statuses)
            or mandate.execution_mode != ExecutionMode.LIVE
            or mandate.version != run_input.mandate_version
        ):
            _fail("DISCOVERY_ROUND_IMMUTABLE_FENCE_DRIFTED", "persisted lineage drifted")
        if allow_terminal:
            return _LockedRoundGraphV2(
                organization=organization,
                team_run=team_run,
                binding=binding,
                mandate=mandate,
                run_input=run_input,
            )
        if (
            organization.status != OrganizationStatus.ACTIVE
            or organization.type != OrganizationType.SUPPLIER
            or team.status != TeamStatus.ACTIVE
            or team.active_runtime_binding_id != binding.id
            or binding.desired_state != RuntimeDesiredState.RUNNING
            or binding.observed_state
            not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
            or team_run.deadline_at <= now
            or mandate.status != MandateStatus.ACTIVE
            or mandate_content_hash(mandate) != run_input.mandate_content_hash
            or mandate.effective_from > now
            or (mandate.expires_at is not None and mandate.expires_at <= now)
        ):
            _fail("DISCOVERY_ROUND_CONTROL_FENCE_CLOSED", "runtime or Mandate closed")
        try:
            _document, cycle = resolve_live_research_official_authorities_v1(
                mandate.portfolio_scope
            )
        except ValueError as exc:
            raise LiveResearchDiscoveryRoundPortError(
                "DISCOVERY_ROUND_CYCLE_AUTHORITY_INVALID",
                "Mandate cycle authority is invalid",
            ) from exc
        if (
            cycle is None
            or cycle != run_input.official_research_cycle_authority
            or cycle.content_hash != run_input.official_research_cycle_authority_hash
        ):
            _fail("DISCOVERY_ROUND_CYCLE_AUTHORITY_CLOSED", "cycle authority drifted")
        return _LockedRoundGraphV2(
            organization=organization,
            team_run=team_run,
            binding=binding,
            mandate=mandate,
            run_input=run_input,
        )


__all__ = [
    "DjangoPostgresLiveResearchDiscoveryRoundPortV2",
    "LiveResearchDiscoveryRoundPortError",
    "canonical_live_research_discovery_round_result_refs_v2",
]
