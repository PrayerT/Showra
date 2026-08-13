"""Single-candidate SourceVerifier LIVE V3 TeamRun Workflow."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta

from pydantic_ai import UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

from .journey_contracts import canonical_payload_hash
from .source_verifier_agents import SOURCE_VERIFIER_LIVE_AGENTS_V3, source_verifier_agent_v3
from .source_verifier_contracts import (
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierAgentInputV3,
    SourceVerifierAgentUsageV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierRunAdmissionV3,
    SourceVerifierRunInputV3,
    SourceVerifierRunResultV3,
    assert_source_verifier_artifact_evidence_boundary_v3,
    materialize_source_verification_artifact_v3,
    source_verifier_agent_evidence_index_v3,
)
from .source_verifier_names import (
    ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3,
    APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3,
    LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3,
    PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3,
    SOURCE_VERIFIER_WORKFLOW_V3,
)

SOURCE_VERIFIER_NON_RETRYABLE_ACTIVITY_ERRORS_V3 = (
    "SourceVerifierAdmissionBoundaryViolated",
    "SourceVerifierEvidenceIndexBoundaryViolated",
    "SourceVerifierArtifactReceiptBoundaryViolated",
    "SourceVerifierApplicationReceiptBoundaryViolated",
)

SOURCE_VERIFIER_ALLOWED_REASON_CODES_V3 = (
    "FETCH_VERIFIED_EVIDENCE_SUPPORTS",
    "FETCH_VERIFIED_EVIDENCE_REFUTES",
    "FETCH_VERIFIED_EVIDENCE_CONFLICTED",
    "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
    "SOURCE_VERIFIER_PROPOSAL_ONLY",
    "DETERMINISTIC_APPLICATION_REQUIRED",
)


@workflow.defn(
    name=SOURCE_VERIFIER_WORKFLOW_V3,
    versioning_behavior=VersioningBehavior.PINNED,
)
class SourceVerifierLiveTeamRunWorkflowV3(PydanticAIWorkflow):
    """Admit, load verified refs, propose, persist and apply one candidate."""

    __pydantic_ai_agents__ = SOURCE_VERIFIER_LIVE_AGENTS_V3

    @workflow.run
    async def run(self, run_input: SourceVerifierRunInputV3) -> SourceVerifierRunResultV3:
        self._assert_runtime_boundary(run_input)
        try:
            return await asyncio.wait_for(
                self._run_pipeline(run_input),
                timeout=run_input.limits.deadline_seconds,
            )
        except TimeoutError as exc:
            raise ApplicationError(
                "SourceVerifier TeamRun exceeded its fixed deadline",
                type="SourceVerifierRunDeadlineExceeded",
                non_retryable=True,
            ) from exc

    async def _run_pipeline(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunResultV3:
        activity_retry_policy = RetryPolicy(
            initial_interval=timedelta(milliseconds=200),
            backoff_coefficient=2.0,
            maximum_interval=timedelta(seconds=2),
            maximum_attempts=run_input.limits.activity_attempts,
            non_retryable_error_types=list(SOURCE_VERIFIER_NON_RETRYABLE_ACTIVITY_ERRORS_V3),
        )
        admission = await workflow.execute_activity(
            ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3,
            run_input,
            result_type=SourceVerifierRunAdmissionV3,
            schedule_to_close_timeout=timedelta(seconds=15),
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=activity_retry_policy,
        )
        self._assert_admission_scope(run_input, admission)
        if not admission.admitted:
            return self._result(run_input, admission)

        evidence_index = await workflow.execute_activity(
            LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3,
            run_input,
            result_type=SourceVerifierEvidenceIndexV3,
            schedule_to_close_timeout=timedelta(seconds=20),
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=activity_retry_policy,
        )
        self._assert_evidence_index_scope(run_input, evidence_index)

        agent_input = SourceVerifierAgentInputV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            search_run_ref=run_input.search_run_ref,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            evidence_index=source_verifier_agent_evidence_index_v3(evidence_index),
            allowed_reason_codes=SOURCE_VERIFIER_ALLOWED_REASON_CODES_V3,
        )
        agent_result = await source_verifier_agent_v3.run(
            agent_input.model_dump_json(),
            usage_limits=UsageLimits(
                request_limit=1,
                tool_calls_limit=0,
                input_tokens_limit=run_input.limits.per_agent_input_tokens,
                output_tokens_limit=run_input.limits.per_agent_output_tokens,
                total_tokens_limit=run_input.limits.per_agent_total_tokens,
            ),
        )
        usage = agent_result.usage
        if usage.requests != 1 or usage.tool_calls != 0:
            raise ApplicationError(
                "SourceVerifier Agent exceeded the one-request/no-tool boundary",
                type="SourceVerifierAgentUsageBoundaryViolated",
                non_retryable=True,
            )
        try:
            artifact = materialize_source_verification_artifact_v3(
                agent_input=agent_input,
                semantic_decisions=agent_result.output,
            )
        except ValueError as exc:
            raise ApplicationError(
                "SourceVerifier semantic decision cited invalid evidence ordinal",
                type="SourceVerifierAgentSemanticDecisionRejected",
                non_retryable=True,
            ) from exc
        self._assert_agent_output(run_input, evidence_index, artifact)

        content_hash = canonical_payload_hash(artifact)
        artifact_key_hash = hashlib.sha256(
            f"{run_input.team_run_id}:{content_hash}".encode()
        ).hexdigest()[:32]
        artifact_write = SourceVerificationArtifactWriteV3(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            team_run_id=run_input.team_run_id,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            candidate_observation_ref=run_input.candidate_observation_ref,
            structured_output=artifact,
            content_hash=content_hash,
            idempotency_key=f"source-verifier-artifact:{artifact_key_hash}",
        )
        artifact_ref = await workflow.execute_activity(
            PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3,
            artifact_write,
            result_type=SourceVerificationArtifactRefV3,
            schedule_to_close_timeout=timedelta(seconds=15),
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=activity_retry_policy,
        )
        self._assert_artifact_receipt(artifact_write, artifact_ref)

        application_key_hash = hashlib.sha256(
            f"{run_input.team_run_id}:{artifact_ref.artifact_ref}:{content_hash}".encode()
        ).hexdigest()[:32]
        application_request = SourceVerifierApplicationRequestV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=artifact_ref.artifact_ref,
            artifact_content_hash=artifact_ref.content_hash,
            idempotency_key=f"source-verifier-application:{application_key_hash}",
        )
        application_receipt = await workflow.execute_activity(
            APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3,
            application_request,
            result_type=SourceVerifierApplicationReceiptV3,
            schedule_to_close_timeout=timedelta(seconds=15),
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=activity_retry_policy,
        )
        self._assert_application_receipt(application_request, application_receipt)

        return self._result(
            run_input,
            admission,
            artifact_ref=artifact_ref,
            application_receipt=application_receipt,
            usage=SourceVerifierAgentUsageV3(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                total_tokens=usage.input_tokens + usage.output_tokens,
            ),
        )

    @staticmethod
    def _result(
        run_input: SourceVerifierRunInputV3,
        admission: SourceVerifierRunAdmissionV3,
        *,
        artifact_ref: SourceVerificationArtifactRefV3 | None = None,
        application_receipt: SourceVerifierApplicationReceiptV3 | None = None,
        usage: SourceVerifierAgentUsageV3 | None = None,
    ) -> SourceVerifierRunResultV3:
        return SourceVerifierRunResultV3(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            candidate_observation_ref=run_input.candidate_observation_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            evidence_index_hash=run_input.evidence_index_hash,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            admission=admission,
            artifact_ref=artifact_ref,
            application_receipt=application_receipt,
            usage=usage,
        )

    @staticmethod
    def _assert_runtime_boundary(run_input: SourceVerifierRunInputV3) -> None:
        if (
            run_input.execution_mode != "LIVE"
            or run_input.execution_profile != "LIVE_SOURCE_VERIFICATION"
            or run_input.customer_side_effects_enabled
            or run_input.limits.max_candidates != 1
            or run_input.limits.max_agent_turns != 1
            or run_input.limits.max_model_requests != 1
            or run_input.limits.max_tool_calls != 0
        ):
            raise ApplicationError(
                "SourceVerifier input is outside the single-candidate LIVE read-only boundary",
                type="SourceVerifierLiveInputRejected",
                non_retryable=True,
            )

    @staticmethod
    def _assert_admission_scope(
        run_input: SourceVerifierRunInputV3,
        admission: SourceVerifierRunAdmissionV3,
    ) -> None:
        if (
            admission.organization_id != run_input.organization_id
            or admission.team_id != run_input.team_id
            or admission.runtime_binding_id != run_input.runtime_binding_id
            or admission.team_run_id != run_input.team_run_id
            or admission.activation_epoch != run_input.activation_epoch
            or admission.binding_generation != run_input.binding_generation
            or admission.mandate_ref != run_input.mandate_ref
            or admission.mandate_version != run_input.mandate_version
            or admission.mandate_content_hash != run_input.mandate_content_hash
            or admission.study_ref != run_input.study_ref
            or admission.candidate_observation_ref != run_input.candidate_observation_ref
            or admission.search_run_ref != run_input.search_run_ref
            or admission.account_researcher_work_item_ref
            != run_input.account_researcher_work_item_ref
            or admission.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or admission.evidence_index_ref != run_input.evidence_index_ref
            or admission.evidence_index_hash != run_input.evidence_index_hash
            or admission.source_policy_set_ref != run_input.source_policy_set_ref
            or admission.source_policy_set_hash != run_input.source_policy_set_hash
            or admission.prompt_bundle_version != run_input.prompt_bundle_version
            or admission.model_bundle_version != run_input.model_bundle_version
            or admission.provider_call_count != 0
            or admission.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier admission did not match the TeamRun fence",
                type="SourceVerifierAdmissionBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_evidence_index_scope(
        run_input: SourceVerifierRunInputV3,
        evidence_index: SourceVerifierEvidenceIndexV3,
    ) -> None:
        if (
            evidence_index.organization_id != run_input.organization_id
            or evidence_index.candidate_observation_ref != run_input.candidate_observation_ref
            or evidence_index.search_run_ref != run_input.search_run_ref
            or evidence_index.evidence_index_ref != run_input.evidence_index_ref
            or evidence_index.evidence_index_hash != run_input.evidence_index_hash
            or evidence_index.source_policy_set_ref != run_input.source_policy_set_ref
            or evidence_index.source_policy_set_hash != run_input.source_policy_set_hash
            or evidence_index.raw_document_count != 0
            or evidence_index.contact_record_count != 0
            or evidence_index.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier evidence index did not match the TeamRun fence",
                type="SourceVerifierEvidenceIndexBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_agent_output(
        run_input: SourceVerifierRunInputV3,
        evidence_index: SourceVerifierEvidenceIndexV3,
        artifact: SourceVerificationArtifactV3,
    ) -> None:
        if (
            artifact.organization_id != run_input.organization_id
            or artifact.team_run_id != run_input.team_run_id
            or artifact.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or artifact.candidate_observation_ref != run_input.candidate_observation_ref
            or artifact.search_run_ref != run_input.search_run_ref
            or artifact.evidence_index_ref != evidence_index.evidence_index_ref
            or artifact.evidence_index_hash != evidence_index.evidence_index_hash
            or artifact.prompt_bundle_version != run_input.prompt_bundle_version
            or artifact.model_bundle_version != run_input.model_bundle_version
            or artifact.raw_document_count != 0
            or artifact.contact_record_count != 0
            or artifact.qualification_grant_count != 0
            or artifact.domain_write_count != 0
            or artifact.provider_call_count != 0
            or artifact.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier Agent changed immutable lineage or a forbidden counter",
                type="SourceVerifierAgentOutputRejected",
                non_retryable=True,
            )
        try:
            assert_source_verifier_artifact_evidence_boundary_v3(artifact, evidence_index)
        except ValueError as exc:
            raise ApplicationError(
                "SourceVerifier Agent cited evidence outside its official excerpt input",
                type="SourceVerifierAgentEvidenceLineageRejected",
                non_retryable=True,
            ) from exc

    @staticmethod
    def _assert_artifact_receipt(
        write: SourceVerificationArtifactWriteV3,
        receipt: SourceVerificationArtifactRefV3,
    ) -> None:
        if (
            receipt.organization_id != write.organization_id
            or receipt.team_run_id != write.team_run_id
            or receipt.source_verifier_work_item_ref != write.source_verifier_work_item_ref
            or receipt.candidate_observation_ref != write.candidate_observation_ref
            or receipt.content_hash != write.content_hash
            or receipt.domain_write_count != 0
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier artifact receipt did not match its immutable write",
                type="SourceVerifierArtifactReceiptBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_application_receipt(
        request: SourceVerifierApplicationRequestV3,
        receipt: SourceVerifierApplicationReceiptV3,
    ) -> None:
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_run_id != request.team_run_id
            or receipt.candidate_observation_ref != request.candidate_observation_ref
            or receipt.artifact_ref != request.artifact_ref
            or receipt.artifact_content_hash != request.artifact_content_hash
            or receipt.qualification_grant_count != 0
            or receipt.domain_write_count != 0
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier application receipt crossed the proposal-only boundary",
                type="SourceVerifierApplicationReceiptBoundaryViolated",
                non_retryable=True,
            )
