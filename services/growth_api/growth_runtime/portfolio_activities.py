"""Activity ports for the Slice 2 portfolio runtime.

The Workflow never imports Django or an ORM. A production adapter can resolve
the refs and persist immutable ``AgentArtifact`` rows behind this port. The
included in-memory adapter is local-only OFFLINE_REPLAY infrastructure and has
no provider or customer-side capability.
"""

from __future__ import annotations

import hashlib
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .portfolio_contracts import (
    PortfolioArtifactRefV1,
    PortfolioArtifactWriteV1,
    PortfolioRunAdmissionV1,
    PortfolioRunInputV1,
)
from .portfolio_names import (
    ADMIT_PORTFOLIO_RUN_ACTIVITY_V1,
    PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
)

OFFLINE_REPLAY_PAYLOAD_HASHES_V1 = {
    "hypothesis-proposal-set:sintera-ready:v1": "5" * 64,
    "market-research-payload:proposal-set:v1": "b" * 64,
    "risk-review-payload:allow:v1": "7" * 64,
    "risk-review-payload:block:v1": "8" * 64,
    "risk-review-payload:review:v1": "9" * 64,
    "next-action-payload:select:v1": "a" * 64,
}


class PortfolioRuntimePortV1(Protocol):
    async def admit_run(self, run_input: PortfolioRunInputV1) -> PortfolioRunAdmissionV1: ...

    async def persist_artifact(
        self,
        artifact: PortfolioArtifactWriteV1,
    ) -> PortfolioArtifactRefV1: ...


class PortfolioRuntimeActivitiesV1:
    """Temporal Activity adapter around an explicit application-service port."""

    def __init__(self, port: PortfolioRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=ADMIT_PORTFOLIO_RUN_ACTIVITY_V1)
    async def admit_run(self, run_input: PortfolioRunInputV1) -> PortfolioRunAdmissionV1:
        admission = await self._port.admit_run(run_input)
        if (
            admission.organization_id != run_input.organization_id
            or admission.team_run_id != run_input.team_run_id
            or admission.scenario_id != run_input.scenario_id
            or admission.provider_names
            or admission.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "portfolio admission response crossed the OFFLINE_REPLAY boundary",
                type="PortfolioRuntimeAdmissionBoundaryViolated",
                non_retryable=True,
            )
        return admission

    @activity.defn(name=PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1)
    async def persist_artifact(
        self,
        artifact: PortfolioArtifactWriteV1,
    ) -> PortfolioArtifactRefV1:
        receipt = await self._port.persist_artifact(artifact)
        if (
            receipt.organization_id != artifact.organization_id
            or receipt.team_run_id != artifact.team_run_id
            or receipt.scenario_id != artifact.scenario_id
            or receipt.producer_role != artifact.producer_role
            or receipt.artifact_type != artifact.artifact_type
            or receipt.source_artifact_refs != artifact.source_artifact_refs
            or receipt.payload_ref != artifact.payload_ref
            or receipt.payload_content_hash != artifact.payload_content_hash
            or receipt.content_hash != artifact.content_hash
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "portfolio artifact receipt crossed the OFFLINE_REPLAY boundary",
                type="PortfolioArtifactReceiptBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.admit_run, self.persist_artifact)


class InMemoryOfflineReplayPortfolioPort:
    """Idempotent, zero-provider port used by local replay and time-skipping tests."""

    def __init__(
        self,
        *,
        admitted: bool = True,
        admission_reason_codes: tuple[str, ...] | None = None,
        payload_hashes: dict[str, str] | None = None,
    ) -> None:
        self._admitted = admitted
        self._admission_reason_codes = admission_reason_codes or (
            ("PORTFOLIO_RUN_ADMITTED",) if admitted else ("PORTFOLIO_RUN_BLOCKED",)
        )
        self._payload_hashes = dict(payload_hashes or OFFLINE_REPLAY_PAYLOAD_HASHES_V1)
        self.admission_calls: list[PortfolioRunInputV1] = []
        self.artifact_writes: list[PortfolioArtifactWriteV1] = []
        self._admissions: dict[str, PortfolioRunAdmissionV1] = {}
        self._artifacts: dict[str, tuple[PortfolioArtifactWriteV1, PortfolioArtifactRefV1]] = {}
        self.provider_call_count = 0
        self.external_side_effect_count = 0

    async def admit_run(self, run_input: PortfolioRunInputV1) -> PortfolioRunAdmissionV1:
        self.admission_calls.append(run_input)
        existing = self._admissions.get(run_input.team_run_id)
        if existing is not None:
            return existing
        admission = PortfolioRunAdmissionV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            admitted=self._admitted,
            reason_codes=self._admission_reason_codes,
        )
        self._admissions[run_input.team_run_id] = admission
        return admission

    async def persist_artifact(
        self,
        artifact: PortfolioArtifactWriteV1,
    ) -> PortfolioArtifactRefV1:
        admission = self._admissions.get(artifact.team_run_id)
        if admission is None or not admission.admitted:
            raise RuntimeError("artifact persistence requires a successful portfolio admission")
        if self._payload_hashes.get(artifact.payload_ref) != artifact.payload_content_hash:
            raise RuntimeError("artifact payload ref/hash is absent from the frozen replay fixture")

        existing = self._artifacts.get(artifact.idempotency_key)
        if existing is not None:
            original, receipt = existing
            if original != artifact:
                raise RuntimeError("portfolio artifact idempotency key was reused with new content")
            return receipt

        digest = hashlib.sha256(artifact.idempotency_key.encode("utf-8")).hexdigest()[:24]
        receipt = PortfolioArtifactRefV1(
            organization_id=artifact.organization_id,
            team_run_id=artifact.team_run_id,
            scenario_id=artifact.scenario_id,
            artifact_ref=f"artifact:{artifact.producer_role.value.lower()}:{digest}",
            producer_role=artifact.producer_role,
            artifact_type=artifact.artifact_type,
            source_artifact_refs=artifact.source_artifact_refs,
            payload_ref=artifact.payload_ref,
            payload_content_hash=artifact.payload_content_hash,
            content_hash=artifact.content_hash,
        )
        self.artifact_writes.append(artifact)
        self._artifacts[artifact.idempotency_key] = (artifact, receipt)
        return receipt
