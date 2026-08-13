"""Activity ports for the bounded-evidence SourceVerifier LIVE V3 runtime.

The Workflow owns orchestration only.  A production adapter must independently
resolve the evidence-index ref to receipt-verified snapshots and bounded,
receipt-bound official excerpts, then perform all deterministic application
checks.  The included in-memory port is a zero-network regression adapter; it
never writes qualification state.
"""

from __future__ import annotations

import hashlib
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .source_verifier_contracts import (
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierRunAdmissionV3,
    SourceVerifierRunInputV3,
    assert_source_verifier_artifact_evidence_boundary_v3,
)
from .source_verifier_names import (
    ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3,
    APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3,
    LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3,
    PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3,
)


class SourceVerifierRuntimePortV3(Protocol):
    async def admit_run(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunAdmissionV3: ...

    async def load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3: ...

    async def persist_artifact(
        self,
        artifact: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3: ...

    async def apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3: ...


class SourceVerifierRuntimeActivitiesV3:
    """Temporal Activity adapter enforcing the immutable runtime fence."""

    def __init__(self, port: SourceVerifierRuntimePortV3) -> None:
        self._port = port

    @activity.defn(name=ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3)
    async def admit_run(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunAdmissionV3:
        admission = await self._port.admit_run(run_input)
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
                "SourceVerifier admission crossed the LIVE runtime fence",
                type="SourceVerifierAdmissionBoundaryViolated",
                non_retryable=True,
            )
        return admission

    @activity.defn(name=LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3)
    async def load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        evidence_index = await self._port.load_verified_evidence_index(run_input)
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
                "SourceVerifier evidence index crossed the bounded-evidence boundary",
                type="SourceVerifierEvidenceIndexBoundaryViolated",
                non_retryable=True,
            )
        return evidence_index

    @activity.defn(name=PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3)
    async def persist_artifact(
        self,
        artifact: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        receipt = await self._port.persist_artifact(artifact)
        if (
            receipt.organization_id != artifact.organization_id
            or receipt.team_run_id != artifact.team_run_id
            or receipt.source_verifier_work_item_ref != artifact.source_verifier_work_item_ref
            or receipt.candidate_observation_ref != artifact.candidate_observation_ref
            or receipt.content_hash != artifact.content_hash
            or receipt.domain_write_count != 0
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier artifact receipt did not match its immutable write",
                type="SourceVerifierArtifactReceiptBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3)
    async def apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        receipt = await self._port.apply_stage(request)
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
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (
            self.admit_run,
            self.load_verified_evidence_index,
            self.persist_artifact,
            self.apply_stage,
        )


class InMemorySourceVerifierRuntimePortV3:
    """Idempotent, zero-network regression port for the V3 Workflow."""

    def __init__(
        self,
        *,
        evidence_indexes: tuple[SourceVerifierEvidenceIndexV3, ...],
        admitted: bool = True,
        admission_reason_codes: tuple[str, ...] | None = None,
    ) -> None:
        self._evidence_indexes = {item.evidence_index_ref: item for item in evidence_indexes}
        if len(self._evidence_indexes) != len(evidence_indexes):
            raise ValueError("evidence index refs must be unique")
        self._admitted = admitted
        self._admission_reason_codes = admission_reason_codes or (
            ("SOURCE_VERIFIER_RUN_ADMITTED",) if admitted else ("SOURCE_VERIFIER_RUN_BLOCKED",)
        )
        self.admission_calls: list[SourceVerifierRunInputV3] = []
        self.evidence_load_calls: list[SourceVerifierRunInputV3] = []
        self.artifact_writes: list[SourceVerificationArtifactWriteV3] = []
        self.application_requests: list[SourceVerifierApplicationRequestV3] = []
        self._admissions: dict[str, SourceVerifierRunAdmissionV3] = {}
        self._artifacts_by_key: dict[
            str,
            tuple[SourceVerificationArtifactWriteV3, SourceVerificationArtifactRefV3],
        ] = {}
        self._artifacts_by_ref: dict[
            str,
            tuple[SourceVerificationArtifactWriteV3, SourceVerificationArtifactRefV3],
        ] = {}
        self._applications: dict[
            str,
            tuple[SourceVerifierApplicationRequestV3, SourceVerifierApplicationReceiptV3],
        ] = {}
        self.provider_call_count = 0
        self.external_side_effect_count = 0

    async def admit_run(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierRunAdmissionV3:
        self.admission_calls.append(run_input)
        index = self._evidence_indexes.get(run_input.evidence_index_ref)
        index_matches = (
            index is not None
            and index.evidence_index_hash == run_input.evidence_index_hash
            and index.source_policy_set_ref == run_input.source_policy_set_ref
            and index.source_policy_set_hash == run_input.source_policy_set_hash
        )
        admitted = self._admitted and index_matches
        reason_codes = (
            self._admission_reason_codes
            if admitted or not self._admitted
            else ("EVIDENCE_INDEX_NOT_ADMITTED",)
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
            account_researcher_work_item_ref=run_input.account_researcher_work_item_ref,
            source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
            evidence_index_ref=run_input.evidence_index_ref,
            evidence_index_hash=run_input.evidence_index_hash,
            source_policy_set_ref=run_input.source_policy_set_ref,
            source_policy_set_hash=run_input.source_policy_set_hash,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            admitted=admitted,
            reason_codes=reason_codes,
        )
        existing = self._admissions.get(run_input.team_run_id)
        if existing is not None:
            if existing != admission:
                raise RuntimeError(
                    "SourceVerifier TeamRun admission was replayed with a different fence"
                )
            return existing
        self._admissions[run_input.team_run_id] = admission
        return admission

    async def load_verified_evidence_index(
        self,
        run_input: SourceVerifierRunInputV3,
    ) -> SourceVerifierEvidenceIndexV3:
        self.evidence_load_calls.append(run_input)
        admission = self._admissions.get(run_input.team_run_id)
        if admission is None or not admission.admitted:
            raise RuntimeError("evidence index load requires an admitted SourceVerifier run")
        evidence_index = self._evidence_indexes.get(run_input.evidence_index_ref)
        if (
            evidence_index is None
            or evidence_index.evidence_index_hash != run_input.evidence_index_hash
            or evidence_index.source_policy_set_ref != run_input.source_policy_set_ref
            or evidence_index.source_policy_set_hash != run_input.source_policy_set_hash
        ):
            raise RuntimeError("frozen evidence index ref/hash is unavailable")
        return evidence_index

    async def persist_artifact(
        self,
        artifact: SourceVerificationArtifactWriteV3,
    ) -> SourceVerificationArtifactRefV3:
        admission = self._admissions.get(artifact.team_run_id)
        if admission is None or not admission.admitted:
            raise RuntimeError("artifact persistence requires an admitted SourceVerifier run")
        evidence_index = self._evidence_indexes[admission.evidence_index_ref]
        self._assert_artifact_matches_index(artifact, evidence_index)
        existing = self._artifacts_by_key.get(artifact.idempotency_key)
        if existing is not None:
            original, receipt = existing
            if original != artifact:
                raise RuntimeError("artifact idempotency key was reused with different content")
            return receipt

        digest = hashlib.sha256(artifact.idempotency_key.encode()).hexdigest()[:24]
        receipt = SourceVerificationArtifactRefV3(
            organization_id=artifact.organization_id,
            team_run_id=artifact.team_run_id,
            source_verifier_work_item_ref=artifact.source_verifier_work_item_ref,
            candidate_observation_ref=artifact.candidate_observation_ref,
            artifact_ref=f"source-verification-artifact:{digest}",
            content_hash=artifact.content_hash,
        )
        self.artifact_writes.append(artifact)
        record = (artifact, receipt)
        self._artifacts_by_key[artifact.idempotency_key] = record
        self._artifacts_by_ref[receipt.artifact_ref] = record
        return receipt

    async def apply_stage(
        self,
        request: SourceVerifierApplicationRequestV3,
    ) -> SourceVerifierApplicationReceiptV3:
        existing = self._applications.get(request.idempotency_key)
        if existing is not None:
            original, receipt = existing
            if original != request:
                raise RuntimeError("application idempotency key was reused with different content")
            return receipt
        artifact_record = self._artifacts_by_ref.get(request.artifact_ref)
        if artifact_record is None:
            raise RuntimeError("application requires a persisted SourceVerifier artifact")
        artifact, artifact_ref = artifact_record
        if (
            artifact_ref.organization_id != request.organization_id
            or artifact_ref.team_run_id != request.team_run_id
            or artifact_ref.candidate_observation_ref != request.candidate_observation_ref
            or artifact_ref.content_hash != request.artifact_content_hash
        ):
            raise RuntimeError("application request does not match the persisted artifact")
        evidence_index_ref = artifact.structured_output.evidence_index_ref
        evidence_index = self._evidence_indexes[evidence_index_ref]
        self._assert_artifact_matches_index(artifact, evidence_index)

        has_fetch_verified_evidence = bool(artifact.structured_output.evidence_snapshot_refs)
        status = (
            SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
            if has_fetch_verified_evidence
            else SourceVerifierApplicationStatusV3.REJECTED_NO_FETCH_VERIFIED_EVIDENCE
        )
        reason_codes = (
            ("FETCH_VERIFIED_PROPOSAL_RECORDED",)
            if has_fetch_verified_evidence
            else ("NO_FETCH_VERIFIED_EVIDENCE", "QUALIFICATION_REMAINS_UNVERIFIED")
        )
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        receipt = SourceVerifierApplicationReceiptV3(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            candidate_observation_ref=request.candidate_observation_ref,
            artifact_ref=request.artifact_ref,
            artifact_content_hash=request.artifact_content_hash,
            application_ref=f"source-verifier-application:{digest}",
            status=status,
            proposal_application_recorded=has_fetch_verified_evidence,
            reason_codes=reason_codes,
        )
        self.application_requests.append(request)
        self._applications[request.idempotency_key] = (request, receipt)
        return receipt

    @classmethod
    def _assert_artifact_matches_index(
        cls,
        artifact: SourceVerificationArtifactWriteV3,
        evidence_index: SourceVerifierEvidenceIndexV3,
    ) -> None:
        try:
            assert_source_verifier_artifact_evidence_boundary_v3(
                artifact.structured_output,
                evidence_index,
            )
        except ValueError as exc:
            raise RuntimeError(
                "Agent proposal crossed the official evidence input boundary"
            ) from exc
