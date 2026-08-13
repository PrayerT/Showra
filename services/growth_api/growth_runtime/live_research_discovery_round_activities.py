"""Activities for one continuation discovery TeamRun."""

from __future__ import annotations

from typing import Protocol

from temporalio import activity

from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundFinalizeRequestV2,
    LiveResearchDiscoveryRoundResultV2,
    LiveResearchDiscoveryRoundRunInputV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    LiveResearchDiscoveryRoundTerminalReceiptV2,
    LiveResearchDiscoveryRoundTerminalRequestV2,
)
from .live_research_discovery_round_names import (
    CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
)
from .live_research_round_planning import LiveResearchSourceVerifierTerminalV2


class LiveResearchDiscoveryRoundRuntimePortV2(Protocol):
    async def execute_round_batch(
        self,
        run_input: LiveResearchDiscoveryRoundRunInputV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2: ...

    async def claim_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2: ...

    async def record_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2: ...

    async def finalize_round(
        self,
        request: LiveResearchDiscoveryRoundFinalizeRequestV2,
    ) -> LiveResearchDiscoveryRoundResultV2: ...

    async def terminalize_round(
        self,
        request: LiveResearchDiscoveryRoundTerminalRequestV2,
    ) -> LiveResearchDiscoveryRoundTerminalReceiptV2: ...


class LiveResearchDiscoveryRoundActivitiesV2:
    def __init__(self, port: LiveResearchDiscoveryRoundRuntimePortV2) -> None:
        self._port = port

    @activity.defn(name=EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2)
    async def execute_round_batch(
        self,
        run_input: LiveResearchDiscoveryRoundRunInputV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        return await self._port.execute_round_batch(run_input)

    @activity.defn(name=CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2)
    async def claim_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2:
        return await self._port.claim_source_verifier(plan)

    @activity.defn(name=RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2)
    async def record_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2:
        return await self._port.record_source_verifier_terminal(request)

    @activity.defn(name=FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2)
    async def finalize_round(
        self,
        request: LiveResearchDiscoveryRoundFinalizeRequestV2,
    ) -> LiveResearchDiscoveryRoundResultV2:
        return await self._port.finalize_round(request)

    @activity.defn(name=TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2)
    async def terminalize_round(
        self,
        request: LiveResearchDiscoveryRoundTerminalRequestV2,
    ) -> LiveResearchDiscoveryRoundTerminalReceiptV2:
        return await self._port.terminalize_round(request)

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (
            self.execute_round_batch,
            self.claim_source_verifier,
            self.record_source_verifier_terminal,
            self.finalize_round,
            self.terminalize_round,
        )


__all__ = [
    "LiveResearchDiscoveryRoundActivitiesV2",
    "LiveResearchDiscoveryRoundRuntimePortV2",
]
