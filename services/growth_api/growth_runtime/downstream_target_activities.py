"""Activity boundary for the dedicated downstream-target lane.

The Workflow sees only typed, replay-stable DTOs.  Reads/writes are delegated
through this narrow port.  No Search, SourceFetch, channel, or send provider is
registered here; the activity enforces the zero-send fence.
"""

from __future__ import annotations

from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .downstream_target_contracts import (
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
)
from .downstream_target_names import EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1


class DownstreamTargetRuntimePortV1(Protocol):
    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
    ) -> DownstreamTargetRunResultV1: ...


class DownstreamTargetRuntimeActivitiesV1:
    """Temporal Activity enforcing the zero-send fence on the downstream chain."""

    def __init__(self, port: DownstreamTargetRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1)
    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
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
        return (self.evaluate_downstream_target,)


class InMemoryDownstreamTargetRuntimePortV1:
    """Idempotent zero-network adapter for workflow and replay regression."""

    def __init__(self) -> None:
        self.calls: list[DownstreamTargetRunInputV1] = []
        self._results: dict[str, DownstreamTargetRunResultV1] = {}

    async def evaluate_downstream_target(
        self,
        request: DownstreamTargetRunInputV1,
    ) -> DownstreamTargetRunResultV1:
        self.calls.append(request)
        key = f"{request.organization_id}:{request.candidate_observation_id}"
        existing = self._results.get(key)
        if existing is not None:
            return existing
        result = DownstreamTargetRunResultV1(
            decision="QUALIFIED",
            reason_codes=(),
            evidence_ref=f"b2b-evidence:{request.candidate_observation_id}",
            receipt_ref=f"downstream-receipt:{request.candidate_observation_id}",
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
