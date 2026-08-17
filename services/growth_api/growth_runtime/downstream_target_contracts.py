"""Frozen contracts for the downstream-target discovery lane."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, Field

from providers.contracts import Identifier, StrictProviderDTO

DOWNSTREAM_TARGET_CONTRACT_VERSION_V1 = "showra.downstream-target-runtime.v1"


class DownstreamTargetRunInputV1(StrictProviderDTO):
    schema_version: Literal["showra.downstream-target-runtime.v1"] = (
        DOWNSTREAM_TARGET_CONTRACT_VERSION_V1
    )
    organization_id: Identifier
    candidate_observation_id: Identifier
    platform: Literal["GONGCHANG", "MADE_IN_CHINA"]
    company_name: str = Field(min_length=1, max_length=500)
    profile_url: str = Field(min_length=9, max_length=2048)
    page_text: str = Field(min_length=1, max_length=200_000)
    verdict: Literal["DOWNSTREAM", "UPSTREAM", "PEER", "UNRELATED", "UNKNOWN"]
    rationale: str = Field(min_length=1, max_length=4000)
    model: str = Field(min_length=1, max_length=128)
    prompt_version: Identifier
    produced_at: AwareDatetime


class DownstreamTargetRunResultV1(StrictProviderDTO):
    schema_version: Literal["showra.downstream-target-runtime.v1"] = (
        DOWNSTREAM_TARGET_CONTRACT_VERSION_V1
    )
    decision: Literal["QUALIFIED", "UNQUALIFIED", "UNKNOWN"]
    reason_codes: tuple[Identifier, ...] = ()
    evidence_ref: Identifier
    receipt_ref: Identifier
    removed_contact_count: int = Field(ge=0)
    customer_side_effect_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0


__all__ = [
    "DOWNSTREAM_TARGET_CONTRACT_VERSION_V1",
    "DownstreamTargetRunInputV1",
    "DownstreamTargetRunResultV1",
]
