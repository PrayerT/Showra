"""Replay-stable DTOs for the LIVE product-truth preparation child lane.

This lane runs before the PortfolioStrategist Agent.  It materializes only the
Mandate-bound, read-only Catalog truth graph and carries no Search, SourceFetch,
page, channel, or send capability.  Temporal history contains refs, hashes and
bounded counters only; Catalog documents remain in PostgreSQL.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .journey_contracts import (
    ContentHash,
    ReasonCode,
    Reference,
    StrictJourneyRuntimeDTO,
    canonical_payload_hash,
)
from .live_research_official_document_authority import (
    LiveOfficialResearchCycleAuthorityV1,
    OfficialPublicDocumentFetchAuthorityV1,
)

Sha256ContentHash = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]


class LiveResearchProductTruthRunInputV1(StrictJourneyRuntimeDTO):
    """Immutable scope copied from one bounded LIVE research TeamRun."""

    schema_version: Literal["showra.growth.live-research-product-truth-input.v1"] = (
        "showra.growth.live-research-product-truth-input.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    requesting_team_run_ref: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    official_public_document_fetch_authority: OfficialPublicDocumentFetchAuthorityV1 | None = None
    official_public_document_fetch_authority_hash: ContentHash | None = None
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1 | None = None
    official_research_cycle_authority_hash: ContentHash | None = None
    # When absent, the immutable Mandate activator is used.  A supplied user
    # must independently pass the active ORG_ADMIN/OPERATOR membership gate.
    authorized_operator_ref: Reference | None = None
    activity_attempts: Literal[3] = 3
    customer_side_effects_enabled: Literal[False] = False

    @model_validator(mode="after")
    def official_document_authority_is_atomic(
        self,
    ) -> LiveResearchProductTruthRunInputV1:
        authority = self.official_public_document_fetch_authority
        authority_hash = self.official_public_document_fetch_authority_hash
        if (authority is None) != (authority_hash is None):
            raise ValueError("official document authority and hash must appear together")
        if authority is not None and authority.content_hash != authority_hash:
            raise ValueError("official document authority hash drifted")
        cycle = self.official_research_cycle_authority
        cycle_hash = self.official_research_cycle_authority_hash
        if (cycle is None) != (cycle_hash is None):
            raise ValueError("official research cycle authority and hash must appear together")
        if cycle is not None and (
            cycle.content_hash != cycle_hash
            or authority is None
            or authority.max_fetches_per_search > 5
            or authority.max_fetches_per_search > cycle.max_official_pdf_fetches_total
        ):
            raise ValueError("official research cycle authority crossed its document authority")
        return self


class LiveResearchProductTruthAssessmentReceiptV1(StrictJourneyRuntimeDTO):
    assessment_ref: Reference
    content_hash: Sha256ContentHash
    status: Literal["READY", "NOT_READY", "REVIEW_REQUIRED"]


class LiveResearchProductTruthStatusCountsV1(StrictJourneyRuntimeDTO):
    ready: int = Field(ge=0, le=50)
    not_ready: int = Field(ge=0, le=50)
    review_required: int = Field(ge=0, le=50)

    @property
    def total(self) -> int:
        return self.ready + self.not_ready + self.review_required


class LiveResearchProductTruthExcludedCountsV1(StrictJourneyRuntimeDTO):
    """Products not admitted to the Portfolio Agent, by deterministic reason."""

    mandate_excluded: Literal[0] = 0
    not_ready: int = Field(ge=0, le=50)
    review_required: int = Field(ge=0, le=50)


class LiveResearchCatalogCallCountsV1(StrictJourneyRuntimeDTO):
    fetch_portfolio_page: int = Field(ge=0)
    fetch_product_snapshot: int = Field(ge=0)
    fetch_product_evidence: int = Field(ge=0)
    fetch_product_event_page: int = Field(ge=0)
    total: int = Field(ge=0)

    @model_validator(mode="after")
    def total_matches_operations(self) -> LiveResearchCatalogCallCountsV1:
        expected = (
            self.fetch_portfolio_page
            + self.fetch_product_snapshot
            + self.fetch_product_evidence
            + self.fetch_product_event_page
        )
        if self.total != expected:
            raise ValueError("Catalog call total must equal the per-operation sum")
        return self


class LiveResearchProductTruthReceiptV1(StrictJourneyRuntimeDTO):
    """Canonical ref-only receipt returned to the parent research Workflow."""

    schema_version: Literal["showra.growth.live-research-product-truth-receipt.v1"] = (
        "showra.growth.live-research-product-truth-receipt.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    requesting_team_run_ref: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    official_public_document_fetch_authority: OfficialPublicDocumentFetchAuthorityV1 | None = None
    official_public_document_fetch_authority_hash: ContentHash | None = None
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1 | None = None
    official_research_cycle_authority_hash: ContentHash | None = None
    effective_operator_ref: Reference
    operator_authorization: Literal["MANDATE_ACTIVATOR", "AUTHORIZED_OPERATOR"]
    materialization_team_run_ref: Reference
    portfolio_snapshot_ref: Reference
    portfolio_snapshot_hash: Sha256ContentHash
    assessments: tuple[LiveResearchProductTruthAssessmentReceiptV1, ...] = Field(
        min_length=1,
        max_length=50,
    )
    status_counts: LiveResearchProductTruthStatusCountsV1
    excluded_counts: LiveResearchProductTruthExcludedCountsV1
    ready_product_count: int = Field(ge=0, le=50)
    catalog_product_count: int = Field(ge=1, le=50)
    catalog_calls: LiveResearchCatalogCallCountsV1
    portfolio_admitted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)
    customer_side_effect_count: Literal[0] = 0
    search_provider_call_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    external_write_count: Literal[0] = 0

    @model_validator(mode="after")
    def counts_and_admission_are_consistent(self) -> LiveResearchProductTruthReceiptV1:
        authority = self.official_public_document_fetch_authority
        authority_hash = self.official_public_document_fetch_authority_hash
        if (authority is None) != (authority_hash is None):
            raise ValueError("official document authority and hash must appear together")
        if authority is not None and authority.content_hash != authority_hash:
            raise ValueError("official document authority hash drifted")
        cycle = self.official_research_cycle_authority
        cycle_hash = self.official_research_cycle_authority_hash
        if (cycle is None) != (cycle_hash is None):
            raise ValueError("official research cycle authority and hash must appear together")
        if cycle is not None and (
            cycle.content_hash != cycle_hash
            or authority is None
            or authority.max_fetches_per_search > 5
            or authority.max_fetches_per_search > cycle.max_official_pdf_fetches_total
        ):
            raise ValueError("official research cycle authority crossed its document authority")
        if len(self.assessments) != self.catalog_product_count:
            raise ValueError("assessment count must match Catalog product count")
        if self.status_counts.total != self.catalog_product_count:
            raise ValueError("status counts must match Catalog product count")
        if self.ready_product_count != self.status_counts.ready:
            raise ValueError("ready_product_count must match READY status count")
        if (
            self.excluded_counts.not_ready != self.status_counts.not_ready
            or self.excluded_counts.review_required != self.status_counts.review_required
        ):
            raise ValueError("excluded counts must match non-READY status counts")
        observed = {
            "READY": sum(item.status == "READY" for item in self.assessments),
            "NOT_READY": sum(item.status == "NOT_READY" for item in self.assessments),
            "REVIEW_REQUIRED": sum(item.status == "REVIEW_REQUIRED" for item in self.assessments),
        }
        if observed != {
            "READY": self.status_counts.ready,
            "NOT_READY": self.status_counts.not_ready,
            "REVIEW_REQUIRED": self.status_counts.review_required,
        }:
            raise ValueError("assessment statuses must match declared status counts")
        admitted = self.ready_product_count > 0
        expected_reasons = (
            ("LIVE_PRODUCT_TRUTH_READY",) if admitted else ("LIVE_PRODUCT_TRUTH_ZERO_READY",)
        )
        if self.portfolio_admitted != admitted or self.reason_codes != expected_reasons:
            raise ValueError("Portfolio admission must be derived from READY product count")
        return self


def live_research_product_truth_input_hash_v1(
    run_input: LiveResearchProductTruthRunInputV1,
) -> str:
    """Stable digest used for the materialization idempotency key and request ID."""

    return canonical_payload_hash(run_input)


__all__ = [
    "LiveResearchCatalogCallCountsV1",
    "LiveResearchProductTruthAssessmentReceiptV1",
    "LiveResearchProductTruthExcludedCountsV1",
    "LiveResearchProductTruthReceiptV1",
    "LiveResearchProductTruthRunInputV1",
    "LiveResearchProductTruthStatusCountsV1",
    "live_research_product_truth_input_hash_v1",
]
