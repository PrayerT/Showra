"""Frozen contracts for the downstream-target discovery lane.

The Workflow owns the full read-only chain: fetch the B2B directory profile page,
judge it with the downstream-match model, then apply the deterministic three-AND
gate.  ``DownstreamTargetRunInputV1`` carries only the candidate scope (no
pre-fetched page text and no pre-computed verdict), so the 24/7 lane is
self-contained rather than fed by an upstream pre-computation.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, Field

from providers.contracts import ContentHash, Identifier, StrictProviderDTO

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
    produced_at: AwareDatetime


class PublicContactChannelV1(StrictProviderDTO):
    """One redacted public corporate channel (landline / address)."""

    kind: Literal["LANDLINE", "ADDRESS"]
    value: str = Field(min_length=1, max_length=500)


class DownstreamTargetFetchResultV1(StrictProviderDTO):
    """Fetched + redacted + parsed B2B directory profile evidence.

    The raw page text never enters Temporal history: the fetch Activity returns
    only the parsed, redacted, structured evidence plus its content hash.
    """

    schema_version: Literal["showra.downstream-target-runtime.v1"] = (
        DOWNSTREAM_TARGET_CONTRACT_VERSION_V1
    )
    source_hash: ContentHash
    industry_tags: tuple[str, ...] = ()
    public_contact: tuple[PublicContactChannelV1, ...] = ()
    removed_contact_count: int = Field(ge=0)
    fetched_at: AwareDatetime


class DownstreamTargetMatchResultV1(StrictProviderDTO):
    """Model-judged downstream classification (evidence, never a fact)."""

    schema_version: Literal["showra.downstream-target-runtime.v1"] = (
        DOWNSTREAM_TARGET_CONTRACT_VERSION_V1
    )
    verdict: Literal["DOWNSTREAM", "UPSTREAM", "PEER", "UNRELATED", "UNKNOWN"]
    rationale: str = Field(min_length=1, max_length=4000)


class DownstreamTargetEvaluateInputV1(StrictProviderDTO):
    """Deterministic-gate input: candidate scope + fetched page + model verdict."""

    schema_version: Literal["showra.downstream-target-runtime.v1"] = (
        DOWNSTREAM_TARGET_CONTRACT_VERSION_V1
    )
    run_input: DownstreamTargetRunInputV1
    fetch_result: DownstreamTargetFetchResultV1
    match_result: DownstreamTargetMatchResultV1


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
    "DownstreamTargetEvaluateInputV1",
    "DownstreamTargetFetchResultV1",
    "DownstreamTargetMatchResultV1",
    "DownstreamTargetRunInputV1",
    "DownstreamTargetRunResultV1",
    "PublicContactChannelV1",
]
