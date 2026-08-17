"""Activity boundary for the dedicated downstream-target lane.

The Workflow sees only typed, replay-stable DTOs.  Reads/writes are delegated
through this narrow port.  Fetch (network) and evaluate (ledger write) are two
separate activities; no Search, SourceFetch, channel, or send provider is
registered here, and the evaluate activity enforces the zero-send fence.
"""

from __future__ import annotations

from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .downstream_target_contracts import (
    DownstreamTargetEvaluateInputV1,
    DownstreamTargetFetchResultV1,
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
)
from .downstream_target_names import (
    EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
    FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1,
)


class DownstreamTargetRuntimePortV1(Protocol):
    async def fetch_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
    ) -> DownstreamTargetFetchResultV1: ...

    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetEvaluateInputV1,
    ) -> DownstreamTargetRunResultV1: ...


class DownstreamTargetRuntimeActivitiesV1:
    """Temporal Activities: fetch (network) + evaluate (zero-send ledger write)."""

    def __init__(self, port: DownstreamTargetRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1)
    async def fetch_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
    ) -> DownstreamTargetFetchResultV1:
        return await self._port.fetch_downstream_target(request)

    @activity.defn(name=EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1)
    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetEvaluateInputV1,
    ) -> DownstreamTargetRunResultV1:
        result = await self._port.evaluate_downstream_target(request)
        if result.customer_side_effect_count != 0 or result.provider_send_count != 0:
            raise ApplicationError(
                "downstream target evaluation crossed the zero-send fence",
                type="DownstreamTargetSideEffectBoundaryViolated",
                non_retryable=True,
            )
        return result

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.fetch_downstream_target, self.evaluate_downstream_target)


class InMemoryDownstreamTargetRuntimePortV1:
    """Idempotent zero-network adapter for workflow and replay regression."""

    def __init__(self) -> None:
        self.fetch_calls: list[DownstreamTargetRunInputV1] = []
        self.evaluate_calls: list[DownstreamTargetEvaluateInputV1] = []
        self._fetch_results: dict[str, DownstreamTargetFetchResultV1] = {}
        self._results: dict[str, DownstreamTargetRunResultV1] = {}

    async def fetch_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
    ) -> DownstreamTargetFetchResultV1:
        self.fetch_calls.append(request)
        key = f"{request.organization_id}:{request.candidate_observation_id}"
        existing = self._fetch_results.get(key)
        if existing is not None:
            return existing
        result = DownstreamTargetFetchResultV1(
            source_hash="sha256:" + "0" * 64,
            industry_tags=("液压泵",),
            public_contact=(),
            removed_contact_count=0,
            fetched_at=request.produced_at,
        )
        self._fetch_results[key] = result
        return result

    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetEvaluateInputV1,
    ) -> DownstreamTargetRunResultV1:
        self.evaluate_calls.append(request)
        run_input = request.run_input
        key = f"{run_input.organization_id}:{run_input.candidate_observation_id}"
        existing = self._results.get(key)
        if existing is not None:
            return existing
        result = DownstreamTargetRunResultV1(
            decision="QUALIFIED",
            reason_codes=(),
            evidence_ref=f"b2b-evidence:{run_input.candidate_observation_id}",
            receipt_ref=f"downstream-receipt:{run_input.candidate_observation_id}",
            removed_contact_count=0,
            customer_side_effect_count=0,
            provider_send_count=0,
        )
        self._results[key] = result
        return result


__all__ = [
    "DownstreamTargetRuntimeActivitiesV1",
    "DownstreamTargetRuntimePortV1",
    "InMemoryDownstreamTargetRuntimePortV1",
]
