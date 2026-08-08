"""Activity ports for the Slice 3 Journey OFFLINE_REPLAY runtime."""

from __future__ import annotations

import hashlib
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .journey_contracts import (
    JourneyArtifactRefV1,
    JourneyArtifactWriteV1,
    JourneyRunAdmissionV1,
    JourneyRunInputV1,
    JourneyStage,
    JourneyStageReceiptV1,
    JourneyStageRequestV1,
    canonical_payload_hash,
)
from .journey_names import (
    ADMIT_JOURNEY_RUN_ACTIVITY_V1,
    APPLY_JOURNEY_STAGE_ACTIVITY_V1,
    PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
)


class JourneyRuntimePortV1(Protocol):
    async def admit_run(self, run_input: JourneyRunInputV1) -> JourneyRunAdmissionV1: ...

    async def persist_artifact(
        self,
        artifact: JourneyArtifactWriteV1,
    ) -> JourneyArtifactRefV1: ...

    async def apply_stage(
        self,
        request: JourneyStageRequestV1,
    ) -> JourneyStageReceiptV1: ...


class JourneyRuntimeActivitiesV1:
    def __init__(self, port: JourneyRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=ADMIT_JOURNEY_RUN_ACTIVITY_V1)
    async def admit_run(self, run_input: JourneyRunInputV1) -> JourneyRunAdmissionV1:
        result = await self._port.admit_run(run_input)
        if (
            result.organization_id != run_input.organization_id
            or result.team_run_id != run_input.team_run_id
            or result.scenario_id != run_input.scenario_id
            or result.campaign_ref != run_input.campaign_ref
            or result.provider_registry_hash != run_input.provider_registry_hash
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "journey admission crossed the OFFLINE_REPLAY boundary",
                type="JourneyRuntimeAdmissionBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1)
    async def persist_artifact(
        self,
        artifact: JourneyArtifactWriteV1,
    ) -> JourneyArtifactRefV1:
        result = await self._port.persist_artifact(artifact)
        if (
            result.organization_id != artifact.organization_id
            or result.team_run_id != artifact.team_run_id
            or result.scenario_id != artifact.scenario_id
            or result.producer_role is not artifact.producer_role
            or result.artifact_type is not artifact.artifact_type
            or result.source_artifact_refs != artifact.source_artifact_refs
            or result.content_hash != artifact.content_hash
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "journey artifact receipt crossed the OFFLINE_REPLAY boundary",
                type="JourneyArtifactReceiptBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=APPLY_JOURNEY_STAGE_ACTIVITY_V1)
    async def apply_stage(self, request: JourneyStageRequestV1) -> JourneyStageReceiptV1:
        result = await self._port.apply_stage(request)
        if (
            result.organization_id != request.organization_id
            or result.team_run_id != request.team_run_id
            or result.scenario_id != request.scenario_id
            or result.campaign_ref != request.campaign_ref
            or result.stage is not request.stage
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "journey stage receipt crossed the OFFLINE_REPLAY boundary",
                type="JourneyStageReceiptBoundaryViolated",
                non_retryable=True,
            )
        return result

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.admit_run, self.persist_artifact, self.apply_stage)


class InMemoryOfflineReplayJourneyPort:
    """Idempotent zero-side-effect port for Workflow and replay tests."""

    def __init__(self, *, admitted: bool = True) -> None:
        self._admitted = admitted
        self._admissions: dict[str, JourneyRunAdmissionV1] = {}
        self._artifacts: dict[
            str,
            tuple[JourneyArtifactWriteV1, JourneyArtifactRefV1],
        ] = {}
        self._stages: dict[
            str,
            tuple[JourneyStageRequestV1, JourneyStageReceiptV1],
        ] = {}
        self.artifact_writes: list[JourneyArtifactWriteV1] = []
        self.stage_requests: list[JourneyStageRequestV1] = []
        self.external_side_effect_count = 0

    async def admit_run(self, run_input: JourneyRunInputV1) -> JourneyRunAdmissionV1:
        existing = self._admissions.get(run_input.team_run_id)
        if existing is not None:
            return existing
        result = JourneyRunAdmissionV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            admitted=self._admitted,
            reason_codes=(
                ("JOURNEY_RUN_ADMITTED",) if self._admitted else ("JOURNEY_RUN_NOT_ADMITTED",)
            ),
            provider_registry_hash=run_input.provider_registry_hash,
        )
        self._admissions[run_input.team_run_id] = result
        return result

    async def persist_artifact(
        self,
        artifact: JourneyArtifactWriteV1,
    ) -> JourneyArtifactRefV1:
        admission = self._admissions.get(artifact.team_run_id)
        if admission is None or not admission.admitted:
            raise RuntimeError("artifact persistence requires successful admission")
        existing = self._artifacts.get(artifact.idempotency_key)
        if existing is not None:
            original, receipt = existing
            if original != artifact:
                raise RuntimeError("artifact idempotency key was reused with new content")
            return receipt
        digest = hashlib.sha256(artifact.idempotency_key.encode()).hexdigest()[:24]
        result = JourneyArtifactRefV1(
            organization_id=artifact.organization_id,
            team_run_id=artifact.team_run_id,
            scenario_id=artifact.scenario_id,
            artifact_ref=f"journey-artifact:{artifact.producer_role.value.lower()}:{digest}",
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
        request: JourneyStageRequestV1,
    ) -> JourneyStageReceiptV1:
        admission = self._admissions.get(request.team_run_id)
        if admission is None or not admission.admitted:
            raise RuntimeError("stage application requires successful admission")
        if not any(
            receipt.artifact_ref == request.artifact_ref
            and receipt.content_hash == request.artifact_content_hash
            for _, receipt in self._artifacts.values()
        ):
            raise RuntimeError("stage application requires a persisted artifact")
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
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "scenario_id": request.scenario_id,
            "campaign_ref": request.campaign_ref,
            "stage": request.stage,
            "receipt_ref": f"journey-stage-receipt:{request.stage.value.lower()}:{digest}",
            "result_set_ref": f"journey-stage-result:{request.stage.value.lower()}:{digest}",
            "journey_count": counters[0],
            "eligible_count": counters[1],
            "excluded_count": counters[2],
            "review_count": counters[3],
            "delivery_count": counters[4],
            "followup_count": counters[5],
            "handoff_count": counters[6],
            "suppression_count": counters[7],
            "reason_codes": (f"{request.stage.value}_APPLIED",),
            "external_side_effect_count": 0,
        }
        result = JourneyStageReceiptV1(
            **result_values,
            result_set_hash=canonical_payload_hash(result_values),
        )
        self.stage_requests.append(request)
        self._stages[request.idempotency_key] = (request, result)
        return result
