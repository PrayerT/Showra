"""Contracts for deterministic canonical identity and buyer-signal application.

These DTOs contain only facts deterministically extracted from an already
committed ``SourceEvidenceSnapshot``.  They are not Provider requests and do
not grant network or customer-side authority.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StrictInt, StrictStr, model_validator

from growth_runtime.journey_contracts import (
    ContentHash,
    Reference,
    StrictJourneyRuntimeDTO,
    canonical_payload_hash,
)

CANONICAL_IDENTITY_SIGNAL_SCHEMA_V1 = "showra.growth.canonical-identity-signal-application.v1"
CANONICAL_IDENTITY_EXTRACTION_RULE_V1 = "canonical-registry-identity-extraction-v1"
CANONICAL_BUYER_SIGNAL_EXTRACTION_RULE_V1 = "canonical-buyer-signal-extraction-v1"
CANONICAL_BUYER_SIGNAL_FRESHNESS_POLICY_V1 = "canonical-buyer-signal-freshness-v1"

LedgerContentHash = Annotated[
    StrictStr,
    Field(pattern=r"^sha256:[a-f0-9]{64}$"),
]


class CanonicalIdentitySignalStatusV1(StrEnum):
    BLOCKED = "BLOCKED"
    READY = "READY"
    APPLIED = "APPLIED"
    REPLAYED = "REPLAYED"


class CanonicalFactSpanV1(StrictJourneyRuntimeDTO):
    field_code: StrictStr = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    start_offset: StrictInt = Field(ge=0, le=200_000)
    end_offset: StrictInt = Field(gt=0, le=200_000)
    text_hash: LedgerContentHash

    @model_validator(mode="after")
    def ordered_offsets(self) -> CanonicalFactSpanV1:
        if self.end_offset <= self.start_offset:
            raise ValueError("fact span end must be after its start")
        return self


class CanonicalRegistryIdentityFactsV1(StrictJourneyRuntimeDTO):
    rule_version: Literal["canonical-registry-identity-extraction-v1"] = (
        CANONICAL_IDENTITY_EXTRACTION_RULE_V1
    )
    evidence_snapshot_ref: Reference
    evidence_snapshot_hash: LedgerContentHash
    evidence_content_hash: LedgerContentHash
    legal_name: StrictStr = Field(min_length=1, max_length=500)
    jurisdiction: StrictStr = Field(pattern=r"^CN-[A-Z]{2}$")
    registration_identifier: StrictStr = Field(
        pattern=r"^[0-9A-HJ-NPQRTUWXY]{18}$",
    )
    official_domain: StrictStr = Field(
        min_length=4,
        max_length=253,
        pattern=(
            r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
            r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
        ),
    )
    operating_status: Literal["ACTIVE", "INACTIVE"]
    spans: tuple[CanonicalFactSpanV1, ...] = Field(min_length=5, max_length=8)
    facts_hash: ContentHash

    @model_validator(mode="after")
    def facts_hash_matches(self) -> CanonicalRegistryIdentityFactsV1:
        document = self.model_dump(mode="json", exclude={"facts_hash"})
        expected = canonical_payload_hash(
            {
                "schema_version": "showra.growth.canonical-registry-identity-facts.v1",
                **document,
            }
        )
        if self.facts_hash != expected:
            raise ValueError("registry identity facts hash mismatch")
        return self


class CanonicalBuyerSignalFactsV1(StrictJourneyRuntimeDTO):
    rule_version: Literal["canonical-buyer-signal-extraction-v1"] = (
        CANONICAL_BUYER_SIGNAL_EXTRACTION_RULE_V1
    )
    freshness_policy_version: Literal["canonical-buyer-signal-freshness-v1"] = (
        CANONICAL_BUYER_SIGNAL_FRESHNESS_POLICY_V1
    )
    evidence_snapshot_ref: Reference
    evidence_snapshot_hash: LedgerContentHash
    evidence_content_hash: LedgerContentHash
    signal_type: Literal[
        "PUBLIC_RFQ",
        "PUBLIC_TENDER",
        "SUPPLIER_RECRUITMENT",
        "PROCUREMENT_NOTICE",
    ]
    signal_identifier: StrictStr = Field(min_length=1, max_length=255)
    published_at: AwareDatetime
    expires_at: AwareDatetime
    matched_product_term: StrictStr = Field(min_length=1, max_length=500)
    matched_application_term: StrictStr = Field(min_length=1, max_length=500)
    spans: tuple[CanonicalFactSpanV1, ...] = Field(min_length=6, max_length=10)
    facts_hash: ContentHash

    @model_validator(mode="after")
    def signal_window_is_forward(self) -> CanonicalBuyerSignalFactsV1:
        if self.expires_at <= self.published_at:
            raise ValueError("buyer-signal expiry must be after publication")
        document = self.model_dump(mode="json", exclude={"facts_hash"})
        expected = canonical_payload_hash(
            {
                "schema_version": "showra.growth.canonical-buyer-signal-facts.v1",
                **document,
            }
        )
        if self.facts_hash != expected:
            raise ValueError("buyer signal facts hash mismatch")
        return self


class CanonicalIdentitySignalApplicationV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.canonical-identity-signal-application.v1"] = (
        CANONICAL_IDENTITY_SIGNAL_SCHEMA_V1
    )
    status: CanonicalIdentitySignalStatusV1
    organization_id: Reference
    search_run_ref: Reference
    candidate_observation_ref: Reference
    registry_evidence_snapshot_ref: Reference
    origin_evidence_snapshot_ref: Reference
    evaluated_at: AwareDatetime
    reason_codes: tuple[StrictStr, ...] = Field(min_length=1, max_length=16)
    identity_facts: CanonicalRegistryIdentityFactsV1 | None = None
    signal_facts: CanonicalBuyerSignalFactsV1 | None = None
    legal_entity_ref: Reference | None = None
    buyer_signal_ref: Reference | None = None
    application_hash: ContentHash
    canonical_write_count: StrictInt = Field(ge=0, le=8)
    provider_call_count: Literal[0] = 0
    model_call_count: Literal[0] = 0
    page_write_count: Literal[0] = 0
    send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def status_matches_materialization(self) -> CanonicalIdentitySignalApplicationV1:
        if tuple(sorted(set(self.reason_codes))) != self.reason_codes:
            raise ValueError("reason codes must be unique and sorted")
        if self.status is CanonicalIdentitySignalStatusV1.BLOCKED:
            if (
                any(
                    value is not None
                    for value in (
                        self.identity_facts,
                        self.signal_facts,
                        self.legal_entity_ref,
                        self.buyer_signal_ref,
                    )
                )
                or self.canonical_write_count
            ):
                raise ValueError("blocked applications cannot carry applied facts")
        elif self.status is CanonicalIdentitySignalStatusV1.READY:
            if (
                self.identity_facts is None
                or self.signal_facts is None
                or self.legal_entity_ref is not None
                or self.buyer_signal_ref is not None
                or self.canonical_write_count
            ):
                raise ValueError("ready applications carry facts but no materialized rows")
        elif (
            self.identity_facts is None
            or self.signal_facts is None
            or self.legal_entity_ref is None
            or self.buyer_signal_ref is None
        ):
            raise ValueError("applied applications require both canonical fact rows")
        document = self.model_dump(mode="json", exclude={"application_hash"})
        if self.application_hash != canonical_payload_hash(document):
            raise ValueError("canonical identity-signal application hash mismatch")
        return self


def utc_iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


__all__ = [
    "CANONICAL_BUYER_SIGNAL_EXTRACTION_RULE_V1",
    "CANONICAL_BUYER_SIGNAL_FRESHNESS_POLICY_V1",
    "CANONICAL_IDENTITY_EXTRACTION_RULE_V1",
    "CANONICAL_IDENTITY_SIGNAL_SCHEMA_V1",
    "CanonicalBuyerSignalFactsV1",
    "CanonicalFactSpanV1",
    "CanonicalIdentitySignalApplicationV1",
    "CanonicalIdentitySignalStatusV1",
    "CanonicalRegistryIdentityFactsV1",
    "utc_iso",
]
