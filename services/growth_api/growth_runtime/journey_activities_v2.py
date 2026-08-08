"""Activity boundary for GrowthProgram-owned OFFLINE_REPLAY journeys."""

from __future__ import annotations

import hashlib
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .journey_contracts import JourneyStage, canonical_payload_hash
from .journey_contracts_v2 import (
    ProgramJourneyArtifactRefV2,
    ProgramJourneyArtifactWriteV2,
    ProgramJourneyRunAdmissionV2,
    ProgramJourneyRunInputV2,
    ProgramJourneyStageReceiptV2,
    ProgramJourneyStageRequestV2,
)
from .journey_names import (
    ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2,
    APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
    PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
)


class ProgramJourneyRuntimePortV2(Protocol):
    """Django adapter seam for the second, GrowthProgram-owned Campaign.

    The adapter must resolve and revalidate ``parent_ref`` and both fingerprints
    in PostgreSQL on every call.  A v1 receipt is never a valid v2 response.
    """

    async def admit_run(
        self,
        run_input: ProgramJourneyRunInputV2,
    ) -> ProgramJourneyRunAdmissionV2: ...

    async def persist_artifact(
        self,
        artifact: ProgramJourneyArtifactWriteV2,
    ) -> ProgramJourneyArtifactRefV2: ...

    async def apply_stage(
        self,
        request: ProgramJourneyStageRequestV2,
    ) -> ProgramJourneyStageReceiptV2: ...


def _same_parent_fence(
    source: ProgramJourneyRunInputV2 | ProgramJourneyArtifactWriteV2 | ProgramJourneyStageRequestV2,
    result: ProgramJourneyRunAdmissionV2
    | ProgramJourneyArtifactRefV2
    | ProgramJourneyStageReceiptV2,
) -> bool:
    return (
        result.parent_kind == source.parent_kind
        and result.parent_ref == source.parent_ref
        and result.parent_fingerprint == source.parent_fingerprint
        and result.campaign_fingerprint == source.campaign_fingerprint
    )


class ProgramJourneyRuntimeActivitiesV2:
    def __init__(self, port: ProgramJourneyRuntimePortV2) -> None:
        self._port = port

    @activity.defn(name=ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2)
    async def admit_run(
        self,
        run_input: ProgramJourneyRunInputV2,
    ) -> ProgramJourneyRunAdmissionV2:
        result = await self._port.admit_run(run_input)
        if (
            result.organization_id != run_input.organization_id
            or result.team_run_id != run_input.team_run_id
            or result.scenario_id != run_input.scenario_id
            or result.campaign_ref != run_input.campaign_ref
            or result.provider_registry_hash != run_input.provider_registry_hash
            or not _same_parent_fence(run_input, result)
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "program journey admission crossed its immutable parent boundary",
                type="ProgramJourneyRuntimeAdmissionBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2)
    async def persist_artifact(
        self,
        artifact: ProgramJourneyArtifactWriteV2,
    ) -> ProgramJourneyArtifactRefV2:
        result = await self._port.persist_artifact(artifact)
        if (
            result.organization_id != artifact.organization_id
            or result.team_run_id != artifact.team_run_id
            or result.scenario_id != artifact.scenario_id
            or result.campaign_ref != artifact.campaign_ref
            or result.producer_role is not artifact.producer_role
            or result.artifact_type is not artifact.artifact_type
            or result.source_artifact_refs != artifact.source_artifact_refs
            or result.content_hash != artifact.content_hash
            or not _same_parent_fence(artifact, result)
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "program journey artifact receipt crossed its immutable parent boundary",
                type="ProgramJourneyArtifactReceiptBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2)
    async def apply_stage(
        self,
        request: ProgramJourneyStageRequestV2,
    ) -> ProgramJourneyStageReceiptV2:
        result = await self._port.apply_stage(request)
        if (
            result.organization_id != request.organization_id
            or result.team_run_id != request.team_run_id
            or result.scenario_id != request.scenario_id
            or result.campaign_ref != request.campaign_ref
            or result.stage is not request.stage
            or not _same_parent_fence(request, result)
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "program journey stage receipt crossed its immutable parent boundary",
                type="ProgramJourneyStageReceiptBoundaryViolated",
                non_retryable=True,
            )
        return result

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.admit_run, self.persist_artifact, self.apply_stage)


class InMemoryOfflineReplayProgramJourneyPort:
    """Idempotent zero-side-effect reference implementation for v2 tests."""

    def __init__(self, *, admitted: bool = True) -> None:
        self._admitted = admitted
        self._admissions: dict[str, ProgramJourneyRunAdmissionV2] = {}
        self._artifacts: dict[
            str,
            tuple[ProgramJourneyArtifactWriteV2, ProgramJourneyArtifactRefV2],
        ] = {}
        self._stages: dict[
            str,
            tuple[ProgramJourneyStageRequestV2, ProgramJourneyStageReceiptV2],
        ] = {}
        self.artifact_writes: list[ProgramJourneyArtifactWriteV2] = []
        self.stage_requests: list[ProgramJourneyStageRequestV2] = []
        self.external_side_effect_count = 0

    async def admit_run(
        self,
        run_input: ProgramJourneyRunInputV2,
    ) -> ProgramJourneyRunAdmissionV2:
        existing = self._admissions.get(run_input.team_run_id)
        if existing is not None:
            return existing
        result = ProgramJourneyRunAdmissionV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            parent_kind=run_input.parent_kind,
            parent_ref=run_input.parent_ref,
            parent_fingerprint=run_input.parent_fingerprint,
            campaign_fingerprint=run_input.campaign_fingerprint,
            admitted=self._admitted,
            reason_codes=(
                ("PROGRAM_JOURNEY_RUN_ADMITTED",)
                if self._admitted
                else ("PROGRAM_JOURNEY_RUN_NOT_ADMITTED",)
            ),
            provider_registry_hash=run_input.provider_registry_hash,
        )
        self._admissions[run_input.team_run_id] = result
        return result

    async def persist_artifact(
        self,
        artifact: ProgramJourneyArtifactWriteV2,
    ) -> ProgramJourneyArtifactRefV2:
        admission = self._admissions.get(artifact.team_run_id)
        if admission is None or not admission.admitted:
            raise RuntimeError("artifact persistence requires successful admission")
        if not _same_parent_fence(artifact, admission):
            raise RuntimeError("artifact parent fence differs from admission")
        existing = self._artifacts.get(artifact.idempotency_key)
        if existing is not None:
            original, receipt = existing
            if original != artifact:
                raise RuntimeError("artifact idempotency key was reused with new content")
            return receipt
        digest = hashlib.sha256(artifact.idempotency_key.encode()).hexdigest()[:24]
        result = ProgramJourneyArtifactRefV2(
            organization_id=artifact.organization_id,
            team_run_id=artifact.team_run_id,
            scenario_id=artifact.scenario_id,
            campaign_ref=artifact.campaign_ref,
            parent_kind=artifact.parent_kind,
            parent_ref=artifact.parent_ref,
            parent_fingerprint=artifact.parent_fingerprint,
            campaign_fingerprint=artifact.campaign_fingerprint,
            artifact_ref=(
                f"program-journey-artifact:{artifact.producer_role.value.lower()}:{digest}"
            ),
            producer_role=artifact.producer_role,
            artifact_type=artifact.artifact_type,
            source_artifact_refs=artifact.source_artifact_refs,
            content_hash=artifact.content_hash,
        )
        self.artifact_writes.append(artifact)
        self._artifacts[artifact.idempotency_key] = (artifact, result)
        return result

    async def apply_stage(
        self,
        request: ProgramJourneyStageRequestV2,
    ) -> ProgramJourneyStageReceiptV2:
        admission = self._admissions.get(request.team_run_id)
        if admission is None or not admission.admitted:
            raise RuntimeError("stage application requires successful admission")
        if not _same_parent_fence(request, admission):
            raise RuntimeError("stage parent fence differs from admission")
        if not any(
            receipt.artifact_ref == request.artifact_ref
            and receipt.content_hash == request.artifact_content_hash
            and _same_parent_fence(request, receipt)
            for _, receipt in self._artifacts.values()
        ):
            raise RuntimeError("stage application requires a persisted v2 artifact")
        existing = self._stages.get(request.idempotency_key)
        if existing is not None:
            original, receipt = existing
            if original != request:
                raise RuntimeError("stage idempotency key was reused with new content")
            return receipt
        expected_previous = self.stage_requests[-1] if self.stage_requests else None
        if expected_previous is None:
            if request.previous_receipt_ref is not None:
                raise RuntimeError("first stage cannot reference a previous receipt")
        else:
            prior_receipt = self._stages[expected_previous.idempotency_key][1]
            if request.previous_receipt_ref != prior_receipt.receipt_ref:
                raise RuntimeError("stage receipt lineage is incomplete")

        counters = {
            JourneyStage.DISCOVER_AND_SCREEN: (8, 6, 1, 1, 0, 0, 0, 0),
            JourneyStage.PREPARE_AND_DELIVER: (8, 6, 1, 1, 6, 0, 0, 0),
            JourneyStage.SCHEDULE_FOLLOWUP: (8, 6, 1, 1, 6, 0, 0, 0),
            JourneyStage.APPLY_EVENTS_AND_FOLLOWUP: (8, 6, 1, 1, 6, 1, 2, 1),
        }[request.stage]
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        result_values = {
            "schema_version": "showra.growth.journey-stage-receipt.v2",
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "scenario_id": request.scenario_id,
            "campaign_ref": request.campaign_ref,
            "parent_kind": request.parent_kind,
            "parent_ref": request.parent_ref,
            "parent_fingerprint": request.parent_fingerprint,
            "campaign_fingerprint": request.campaign_fingerprint,
            "stage": request.stage,
            "receipt_ref": (
                f"program-journey-stage-receipt:{request.stage.value.lower()}:{digest}"
            ),
            "result_set_ref": (
                f"program-journey-stage-result:{request.stage.value.lower()}:{digest}"
            ),
            "journey_count": counters[0],
            "eligible_count": counters[1],
            "excluded_count": counters[2],
            "review_count": counters[3],
            "delivery_count": counters[4],
            "followup_count": counters[5],
            "handoff_count": counters[6],
            "suppression_count": counters[7],
            "reason_codes": (f"PROGRAM_{request.stage.value}_APPLIED",),
            "external_side_effect_count": 0,
        }
        result = ProgramJourneyStageReceiptV2(
            **result_values,
            result_set_hash=canonical_payload_hash(result_values),
        )
        self.stage_requests.append(request)
        self._stages[request.idempotency_key] = (request, result)
        return result
