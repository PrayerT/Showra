"""Typed Activity contracts for the initial automatic discovery round.

The first Search still belongs to the integrated nine-role TeamRun.  These
contracts expose its already committed batch to the coordinator and close all
independent SourceVerifier children without allowing another Search or any
customer-side effect.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
)
from .live_research_round_planning import LiveResearchSourceVerifierTerminalV2
from .live_research_team_contracts import (
    LiveResearchTeamRunInputV1,
    Reference,
    StrictLiveResearchTeamDTO,
)


class LiveResearchInitialRoundBatchLoadRequestV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-initial-round-batch-load-request.v2"] = (
        "showra.growth.live-research-initial-round-batch-load-request.v2"
    )
    run_input: LiveResearchTeamRunInputV1
    search_stage_receipt_ref: Reference
    idempotency_key: Reference

    @model_validator(mode="after")
    def cycle_authority_is_present(self) -> Self:
        if self.run_input.official_research_cycle_authority is None:
            raise ValueError("initial-round batch loading requires cycle authority")
        return self


class LiveResearchInitialRoundSourceVerifierSummaryRequestV2(StrictLiveResearchTeamDTO):
    schema_version: Literal[
        "showra.growth.live-research-initial-round-source-verifier-summary-request.v2"
    ] = "showra.growth.live-research-initial-round-source-verifier-summary-request.v2"
    run_input: LiveResearchTeamRunInputV1
    source_verifier_role_work_item_ref: Reference
    role_ordinal: Literal[6] = 6
    batch_receipt: LiveResearchDiscoveryRoundBatchReceiptV2
    source_verifier_terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...] = Field(
        default=(), max_length=5
    )
    idempotency_key: Reference

    @model_validator(mode="after")
    def every_plan_has_one_terminal(self) -> Self:
        expected_source_ref = self.run_input.role_work_items[self.role_ordinal - 1].work_item_ref
        if (
            self.run_input.official_research_cycle_authority is None
            or self.batch_receipt.organization_id != self.run_input.organization_id
            or self.batch_receipt.team_run_id != self.run_input.team_run_id
            or self.batch_receipt.round_number != 1
            or self.source_verifier_role_work_item_ref != expected_source_ref
            or tuple(item.issuer_key_ref for item in self.batch_receipt.source_verifier_plans)
            != tuple(item.issuer_key_ref for item in self.source_verifier_terminals)
        ):
            raise ValueError("initial-round SourceVerifier summary is incomplete")
        return self


__all__ = [
    "LiveResearchInitialRoundBatchLoadRequestV2",
    "LiveResearchInitialRoundSourceVerifierSummaryRequestV2",
]
