"""Pure V2 planning and reduction for bounded official research cycles.

This additive module turns one already-authorized Agent query into at most
three non-overlapping publication windows, newest first.  It then projects the
existing official batch V2 result into immutable round facts and decides
whether a later application service may materialize exactly one more TeamRun.

There is deliberately no Django, Temporal, model, Provider, or network call in
this module.  A returned ``ITERATE`` directive is data, not authorization to do
I/O.  The materializer must revalidate every frozen authority and runtime fence
before it writes or schedules anything.
"""

from __future__ import annotations

from datetime import date, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, StrictInt, StrictStr, field_validator, model_validator

from providers.contracts import StrictProviderDTO, canonical_sha256
from providers.official_disclosure_lookup import OfficialDisclosureDiscoveryRequestV1

from .live_research_official_batch import (
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_EXCLUDED_ISSUERS_V2,
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
    LiveResearchOfficialBatchExecutionResultV2,
)
from .live_research_official_document_authority import (
    LiveOfficialResearchCycleAuthorityV1,
    OfficialPublicDocumentFetchAuthorityV1,
)
from .live_research_round_strategy import (
    LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1,
    LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1,
    LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1,
    LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1,
    LiveResearchRoundActionV1,
)

LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2 = LIVE_RESEARCH_ROUND_MAX_ROUNDS_V1
LIVE_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V2 = LIVE_RESEARCH_ROUND_MAX_CNINFO_SEARCH_CALLS_V1
LIVE_RESEARCH_CYCLE_MAX_DOCUMENTS_V2 = (
    LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2 * LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2
)
LIVE_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V2 = (
    LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2 * LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2
)
LIVE_RESEARCH_CYCLE_MAX_PDF_FETCH_CALLS_V2 = LIVE_RESEARCH_ROUND_MAX_PDF_FETCH_CALLS_V1
LIVE_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V2 = (
    LIVE_RESEARCH_ROUND_MAX_MODEL_REQUESTS_V1
)
LIVE_RESEARCH_CYCLE_MAX_EXCLUDED_ISSUER_REFS_V2 = (
    LIVE_RESEARCH_OFFICIAL_BATCH_MAX_EXCLUDED_ISSUERS_V2
)

Reference = Annotated[
    StrictStr,
    Field(min_length=1, max_length=192, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
BareHash = Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{64}$")]
PrefixedHash = Annotated[StrictStr, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
RegionCode = Annotated[
    StrictStr,
    Field(pattern=r"^[A-Z]{2}(?:-[A-Z0-9]{1,4})?$", min_length=2, max_length=8),
]
ReasonCode = Annotated[
    StrictStr,
    Field(min_length=1, max_length=96, pattern=r"^[A-Z][A-Z0-9_]*$"),
]
IssuerKeyRef = Annotated[
    StrictStr,
    Field(pattern=r"^cninfo-unverified-issuer:[a-f0-9]{32}$"),
]


def _canonical_sorted(values: tuple[str, ...], *, field_name: str) -> None:
    if values != tuple(sorted(set(values))):
        raise ValueError(f"{field_name} must be sorted and unique")


def _hash_ref(prefix: str, digest: str) -> str:
    return f"{prefix}:{digest[7:39]}"


class LiveResearchRoundSettlementStateV2(StrEnum):
    PLANNED = "PLANNED"
    BEGUN = "BEGUN"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class LiveResearchCycleLineageV2(StrictProviderDTO):
    """Accepted Agent lineage reused by later rounds without rerunning proposals."""

    schema_version: Literal["showra.growth.live-research-cycle-lineage.v2"] = (
        "showra.growth.live-research-cycle-lineage.v2"
    )
    source_team_run_ref: Reference
    query_plan_ref: Reference
    query_plan_hash: BareHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: BareHash
    query_plan_application_ref: Reference
    query_plan_application_hash: BareHash
    risk_review_artifact_ref: Reference
    risk_review_artifact_hash: BareHash
    risk_review_application_ref: Reference
    risk_review_application_hash: BareHash
    risk_decision: Literal["ALLOW"] = "ALLOW"

    @model_validator(mode="after")
    def accepted_stages_are_distinct_and_hash_bound(self) -> Self:
        if self.query_plan_hash != self.query_plan_artifact_hash:
            raise ValueError("query plan and accepted Artifact hashes must be identical")
        if self.query_plan_artifact_ref == self.risk_review_artifact_ref:
            raise ValueError("query and risk stages require distinct Artifacts")
        if self.query_plan_application_ref == self.risk_review_application_ref:
            raise ValueError("query and risk stages require distinct Applications")
        return self


class LiveResearchCycleAuthorityFenceV2(StrictProviderDTO):
    """Credential-free copy of the Mandate-rooted official cycle authority."""

    schema_version: Literal["showra.growth.live-research-cycle-authority-fence.v2"] = (
        "showra.growth.live-research-cycle-authority-fence.v2"
    )
    official_document_fetch_authority: OfficialPublicDocumentFetchAuthorityV1
    official_document_fetch_authority_ref: Reference
    official_document_fetch_authority_hash: BareHash
    source_fetch_authority_ref: Reference
    source_fetch_authority_hash: PrefixedHash
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1
    official_research_cycle_authority_ref: Reference
    official_research_cycle_authority_hash: BareHash
    max_rounds_total: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    max_search_calls_total: StrictInt = Field(
        ge=1,
        le=LIVE_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V2,
    )
    max_documents_total: StrictInt = Field(
        ge=1,
        le=LIVE_RESEARCH_CYCLE_MAX_DOCUMENTS_V2,
    )
    max_issuer_verifications_total: StrictInt = Field(
        ge=1,
        le=LIVE_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V2,
    )
    max_official_pdf_fetches_total: StrictInt = Field(
        ge=1,
        le=LIVE_RESEARCH_CYCLE_MAX_PDF_FETCH_CALLS_V2,
    )
    max_source_verifier_model_requests_total: StrictInt = Field(
        ge=0,
        le=LIVE_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V2,
    )
    monetary_cost_limit_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    page_write_count: Literal[0] = 0
    channel_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def totals_can_cover_each_authorized_round(self) -> Self:
        cycle = self.official_research_cycle_authority
        document = self.official_document_fetch_authority
        expected_document_ref = f"official-document-fetch-authority:{document.content_hash[:32]}"
        if (
            self.official_document_fetch_authority_hash != document.content_hash
            or self.official_document_fetch_authority_ref != expected_document_ref
            or self.official_research_cycle_authority_hash != cycle.content_hash
            or self.official_research_cycle_authority_ref != cycle.authority_ref
            or self.max_rounds_total != cycle.max_rounds
            or self.max_search_calls_total != cycle.max_search_calls_total
            or self.max_documents_total != cycle.max_documents_total
            or self.max_issuer_verifications_total != cycle.max_issuer_verifications_total
            or self.max_official_pdf_fetches_total != cycle.max_official_pdf_fetches_total
            or self.max_source_verifier_model_requests_total
            != cycle.max_source_verifier_model_requests_total
            or document.max_fetches_per_search < LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2
        ):
            raise ValueError("official research authorities or copied totals drifted")
        if self.max_search_calls_total < self.max_rounds_total:
            raise ValueError("cycle search-call total cannot cover all authorized rounds")
        if self.max_documents_total > (
            self.max_rounds_total * LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2
        ):
            raise ValueError("cycle document total exceeds its round ceiling")
        if self.max_issuer_verifications_total > (
            self.max_rounds_total * LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2
        ):
            raise ValueError("cycle issuer-verification total exceeds its round ceiling")
        if self.max_official_pdf_fetches_total > (
            self.max_rounds_total * LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2
        ):
            raise ValueError("cycle PDF-fetch total exceeds its round ceiling")
        if self.max_source_verifier_model_requests_total > (
            self.max_rounds_total * LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2
        ):
            raise ValueError("cycle SourceVerifier model total exceeds its round ceiling")
        return self


class LiveResearchCyclePlanningRequestV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-cycle-planning-request.v2"] = (
        "showra.growth.live-research-cycle-planning-request.v2"
    )
    organization_id: Reference
    lineage: LiveResearchCycleLineageV2
    authority: LiveResearchCycleAuthorityFenceV2
    provider_binding_ref: Reference
    provider_binding_hash: PrefixedHash
    provider_id: Literal["cninfo-official-disclosure-lookup"] = "cninfo-official-disclosure-lookup"
    provider_version: Literal["cninfo-public-title-search-v1"] = "cninfo-public-title-search-v1"
    variant_id: Reference
    allowed_regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    source_type: Literal["REGULATORY_DISCLOSURE"] = "REGULATORY_DISCLOSURE"
    original_discovery_request: OfficialDisclosureDiscoveryRequestV1
    max_rounds: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    execution_mode: Literal["LIVE"] = "LIVE"
    simulation: Literal[False] = False
    proposal_agent_reexecution_count: Literal[0] = 0
    monetary_cost_limit_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @field_validator("allowed_regions")
    @classmethod
    def regions_are_canonical(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        _canonical_sorted(values, field_name="allowed_regions")
        return values

    @model_validator(mode="after")
    def requested_rounds_stay_within_authority(self) -> Self:
        if self.max_rounds > self.authority.max_rounds_total:
            raise ValueError("planned round count exceeds cycle authority")
        if self.original_discovery_request.max_results != (
            LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2
        ):
            raise ValueError("each official cycle round must reserve exactly ten documents")
        return self


class LiveResearchPublicationWindowV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-publication-window.v2"] = (
        "showra.growth.live-research-publication-window.v2"
    )
    research_cycle_ref: Reference
    round_number: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    max_rounds: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    original_date_from: date
    original_date_to: date
    date_from: date
    date_to: date
    inclusive_day_count: StrictInt = Field(ge=1, le=1097)
    traversal: Literal["NEWEST_TO_OLDEST"] = "NEWEST_TO_OLDEST"
    window_ref: Reference
    window_hash: PrefixedHash

    @model_validator(mode="after")
    def window_is_hash_bound_and_inside_original(self) -> Self:
        if (
            self.original_date_to < self.original_date_from
            or self.date_to < self.date_from
            or self.date_from < self.original_date_from
            or self.date_to > self.original_date_to
            or self.inclusive_day_count != (self.date_to - self.date_from).days + 1
            or self.round_number > self.max_rounds
        ):
            raise ValueError("publication window is outside the admitted original window")
        body = self.model_dump(mode="json", exclude={"window_ref", "window_hash"})
        expected = canonical_sha256(body)
        if self.window_hash != expected or self.window_ref != _hash_ref(
            "official-publication-window", expected
        ):
            raise ValueError("publication window hash drifted")
        return self


class LiveResearchRoundCursorV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-round-cursor.v2"] = (
        "showra.growth.live-research-round-cursor.v2"
    )
    research_cycle_ref: Reference
    round_number: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    window_ref: Reference
    window_hash: PrefixedHash
    next_older_date_to: date | None = None
    traversal: Literal["NEWEST_TO_OLDEST"] = "NEWEST_TO_OLDEST"
    cursor_ref: Reference
    cursor_hash: PrefixedHash

    @model_validator(mode="after")
    def cursor_is_hash_bound(self) -> Self:
        body = self.model_dump(mode="json", exclude={"cursor_ref", "cursor_hash"})
        expected = canonical_sha256(body)
        if self.cursor_hash != expected or self.cursor_ref != _hash_ref(
            "official-round-cursor", expected
        ):
            raise ValueError("round cursor hash drifted")
        return self


class LiveResearchCycleWindowTemplateV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-cycle-window-template.v2"] = (
        "showra.growth.live-research-cycle-window-template.v2"
    )
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    round_number: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    max_rounds: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    publication_window: LiveResearchPublicationWindowV2
    cursor: LiveResearchRoundCursorV2
    discovery_request: OfficialDisclosureDiscoveryRequestV1
    query_ref: Reference
    query_hash: PrefixedHash
    template_ref: Reference
    template_hash: PrefixedHash

    @model_validator(mode="after")
    def template_is_exact(self) -> Self:
        window = self.publication_window
        if (
            self.round_number != window.round_number
            or self.max_rounds != window.max_rounds
            or self.discovery_request.date_from != window.date_from
            or self.discovery_request.date_to != window.date_to
            or self.query_hash != canonical_sha256(self.discovery_request)
            or self.query_ref != _hash_ref("official-round-query", self.query_hash)
            or self.cursor.round_number != self.round_number
            or self.cursor.window_ref != window.window_ref
            or self.cursor.window_hash != window.window_hash
        ):
            raise ValueError("round window template drifted from its query/window/cursor")
        body = self.model_dump(mode="json", exclude={"template_ref", "template_hash"})
        expected = canonical_sha256(body)
        if self.template_hash != expected or self.template_ref != _hash_ref(
            "official-round-template", expected
        ):
            raise ValueError("round template hash drifted")
        return self


class LiveResearchCyclePlanV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-cycle-plan.v2"] = (
        "showra.growth.live-research-cycle-plan.v2"
    )
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    planning_request: LiveResearchCyclePlanningRequestV2
    planned_round_count: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    window_templates: tuple[LiveResearchCycleWindowTemplateV2, ...] = Field(
        min_length=1,
        max_length=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2,
    )
    cycle_plan_hash: PrefixedHash

    @model_validator(mode="after")
    def plan_is_complete_non_overlapping_and_hash_bound(self) -> Self:
        request = self.planning_request
        root_body = {
            "schema_version": "showra.growth.live-research-cycle-root.v2",
            "planning_request": request.model_dump(mode="json"),
        }
        expected_cycle_hash = canonical_sha256(root_body)
        if (
            self.research_cycle_hash != expected_cycle_hash
            or self.research_cycle_ref != _hash_ref("official-research-cycle", expected_cycle_hash)
            or self.planned_round_count != len(self.window_templates)
            or self.planned_round_count
            != min(
                request.max_rounds,
                (
                    request.original_discovery_request.date_to
                    - request.original_discovery_request.date_from
                ).days
                + 1,
            )
        ):
            raise ValueError("research cycle root or round count drifted")

        expected_numbers = tuple(range(1, self.planned_round_count + 1))
        if tuple(item.round_number for item in self.window_templates) != expected_numbers:
            raise ValueError("research cycle windows must be contiguous from round one")
        if any(
            item.research_cycle_ref != self.research_cycle_ref
            or item.research_cycle_hash != self.research_cycle_hash
            or item.max_rounds != self.planned_round_count
            or item.discovery_request.query_terms != request.original_discovery_request.query_terms
            or item.discovery_request.max_results != request.original_discovery_request.max_results
            for item in self.window_templates
        ):
            raise ValueError("research cycle window crossed its frozen query or root")

        newest_to_oldest = tuple(
            (item.publication_window.date_from, item.publication_window.date_to)
            for item in self.window_templates
        )
        if newest_to_oldest[0][1] != request.original_discovery_request.date_to:
            raise ValueError("first research window must start at the newest boundary")
        if newest_to_oldest[-1][0] != request.original_discovery_request.date_from:
            raise ValueError("last research window must end at the oldest boundary")
        if any(
            newer_from - timedelta(days=1) != older_to
            for (newer_from, _newer_to), (_older_from, older_to) in zip(
                newest_to_oldest[:-1],
                newest_to_oldest[1:],
                strict=True,
            )
        ):
            raise ValueError("research windows must be gapless and non-overlapping")
        body = self.model_dump(mode="json", exclude={"cycle_plan_hash"})
        if self.cycle_plan_hash != canonical_sha256(body):
            raise ValueError("research cycle plan hash drifted")
        return self


def build_live_research_cycle_plan_v2(
    request: LiveResearchCyclePlanningRequestV2,
) -> LiveResearchCyclePlanV2:
    """Split the admitted publication window deterministically, newest first."""

    request = LiveResearchCyclePlanningRequestV2.model_validate_json(request.model_dump_json())
    root_body = {
        "schema_version": "showra.growth.live-research-cycle-root.v2",
        "planning_request": request.model_dump(mode="json"),
    }
    cycle_hash = canonical_sha256(root_body)
    cycle_ref = _hash_ref("official-research-cycle", cycle_hash)
    original = request.original_discovery_request
    inclusive_days = (original.date_to - original.date_from).days + 1
    round_count = min(request.max_rounds, inclusive_days)
    base_days, newer_remainder = divmod(inclusive_days, round_count)
    templates: list[LiveResearchCycleWindowTemplateV2] = []
    newest_cursor = original.date_to
    for index in range(round_count):
        round_number = index + 1
        days = base_days + (1 if index < newer_remainder else 0)
        window_from = newest_cursor - timedelta(days=days - 1)
        window_body = {
            "schema_version": "showra.growth.live-research-publication-window.v2",
            "research_cycle_ref": cycle_ref,
            "round_number": round_number,
            "max_rounds": round_count,
            "original_date_from": original.date_from,
            "original_date_to": original.date_to,
            "date_from": window_from,
            "date_to": newest_cursor,
            "inclusive_day_count": days,
            "traversal": "NEWEST_TO_OLDEST",
        }
        window_hash = canonical_sha256(
            {
                **window_body,
                "original_date_from": original.date_from.isoformat(),
                "original_date_to": original.date_to.isoformat(),
                "date_from": window_from.isoformat(),
                "date_to": newest_cursor.isoformat(),
            }
        )
        window = LiveResearchPublicationWindowV2(
            **window_body,
            window_ref=_hash_ref("official-publication-window", window_hash),
            window_hash=window_hash,
        )
        next_older_date_to = window_from - timedelta(days=1) if round_number < round_count else None
        cursor_body = {
            "schema_version": "showra.growth.live-research-round-cursor.v2",
            "research_cycle_ref": cycle_ref,
            "round_number": round_number,
            "window_ref": window.window_ref,
            "window_hash": window.window_hash,
            "next_older_date_to": next_older_date_to,
            "traversal": "NEWEST_TO_OLDEST",
        }
        cursor_hash = canonical_sha256(
            {
                **cursor_body,
                "next_older_date_to": (
                    next_older_date_to.isoformat() if next_older_date_to is not None else None
                ),
            }
        )
        cursor = LiveResearchRoundCursorV2(
            **cursor_body,
            cursor_ref=_hash_ref("official-round-cursor", cursor_hash),
            cursor_hash=cursor_hash,
        )
        discovery = OfficialDisclosureDiscoveryRequestV1(
            query_terms=original.query_terms,
            date_from=window_from,
            date_to=newest_cursor,
            max_results=original.max_results,
        )
        query_hash = canonical_sha256(discovery)
        template_body = {
            "schema_version": "showra.growth.live-research-cycle-window-template.v2",
            "research_cycle_ref": cycle_ref,
            "research_cycle_hash": cycle_hash,
            "round_number": round_number,
            "max_rounds": round_count,
            "publication_window": window,
            "cursor": cursor,
            "discovery_request": discovery,
            "query_ref": _hash_ref("official-round-query", query_hash),
            "query_hash": query_hash,
        }
        template_hash = canonical_sha256(template_body)
        templates.append(
            LiveResearchCycleWindowTemplateV2(
                **template_body,
                template_ref=_hash_ref("official-round-template", template_hash),
                template_hash=template_hash,
            )
        )
        newest_cursor = window_from - timedelta(days=1)

    plan_body = {
        "schema_version": "showra.growth.live-research-cycle-plan.v2",
        "research_cycle_ref": cycle_ref,
        "research_cycle_hash": cycle_hash,
        "planning_request": request,
        "planned_round_count": round_count,
        "window_templates": tuple(templates),
    }
    return LiveResearchCyclePlanV2(
        **plan_body,
        cycle_plan_hash=canonical_sha256(plan_body),
    )


class LiveResearchRoundPlanV2(StrictProviderDTO):
    """Self-contained ref/hash-only plan suitable for the next TeamRun input."""

    schema_version: Literal["showra.growth.live-research-round-plan.v2"] = (
        "showra.growth.live-research-round-plan.v2"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    cycle_plan_hash: PrefixedHash
    round_number: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    max_rounds: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    lineage: LiveResearchCycleLineageV2
    authority: LiveResearchCycleAuthorityFenceV2
    provider_binding_ref: Reference
    provider_binding_hash: PrefixedHash
    provider_id: Reference
    provider_version: Reference
    variant_id: Reference
    allowed_regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    source_type: Literal["REGULATORY_DISCLOSURE"] = "REGULATORY_DISCLOSURE"
    window_template: LiveResearchCycleWindowTemplateV2
    previous_round_result_ref: Reference | None = None
    previous_round_result_hash: PrefixedHash | None = None
    excluded_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_CYCLE_MAX_EXCLUDED_ISSUER_REFS_V2,
    )
    discovery_document_limit: Literal[10] = 10
    max_issuer_verifications: Literal[5] = 5
    max_source_fetches: Literal[5] = 5
    proposal_agent_reexecution_count: Literal[0] = 0
    monetary_cost_limit_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    page_write_count: Literal[0] = 0
    channel_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0
    round_plan_ref: Reference
    round_plan_hash: PrefixedHash

    @field_validator("allowed_regions", "excluded_issuer_key_refs")
    @classmethod
    def ordered_sets_are_canonical(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        _canonical_sorted(values, field_name="round plan set")
        return values

    @model_validator(mode="after")
    def plan_is_atomic_and_hash_bound(self) -> Self:
        if (self.previous_round_result_ref is None) != (self.previous_round_result_hash is None):
            raise ValueError("previous round result ref/hash must appear together")
        if self.round_number == 1:
            if self.previous_round_result_ref is not None or self.excluded_issuer_key_refs:
                raise ValueError("round one cannot carry prior result or issuer exclusions")
        elif self.previous_round_result_ref is None:
            raise ValueError("later rounds require the exact prior result")
        template = self.window_template
        if (
            template.research_cycle_ref != self.research_cycle_ref
            or template.research_cycle_hash != self.research_cycle_hash
            or template.round_number != self.round_number
            or template.max_rounds != self.max_rounds
        ):
            raise ValueError("round plan crossed its frozen cycle window")
        body = self.model_dump(mode="json", exclude={"round_plan_ref", "round_plan_hash"})
        expected = canonical_sha256(body)
        if self.round_plan_hash != expected or self.round_plan_ref != _hash_ref(
            "official-round-plan", expected
        ):
            raise ValueError("round plan hash drifted")
        return self


def build_live_research_round_plan_v2(
    cycle_plan: LiveResearchCyclePlanV2,
    *,
    round_number: int,
    previous_round_result_ref: str | None = None,
    previous_round_result_hash: str | None = None,
    excluded_issuer_key_refs: tuple[str, ...] = (),
) -> LiveResearchRoundPlanV2:
    cycle_plan = LiveResearchCyclePlanV2.model_validate_json(cycle_plan.model_dump_json())
    if not 1 <= round_number <= cycle_plan.planned_round_count:
        raise ValueError("round number is outside the planned research cycle")
    request = cycle_plan.planning_request
    body = {
        "schema_version": "showra.growth.live-research-round-plan.v2",
        "organization_id": request.organization_id,
        "research_cycle_ref": cycle_plan.research_cycle_ref,
        "research_cycle_hash": cycle_plan.research_cycle_hash,
        "cycle_plan_hash": cycle_plan.cycle_plan_hash,
        "round_number": round_number,
        "max_rounds": cycle_plan.planned_round_count,
        "lineage": request.lineage,
        "authority": request.authority,
        "provider_binding_ref": request.provider_binding_ref,
        "provider_binding_hash": request.provider_binding_hash,
        "provider_id": request.provider_id,
        "provider_version": request.provider_version,
        "variant_id": request.variant_id,
        "allowed_regions": request.allowed_regions,
        "source_type": request.source_type,
        "window_template": cycle_plan.window_templates[round_number - 1],
        "previous_round_result_ref": previous_round_result_ref,
        "previous_round_result_hash": previous_round_result_hash,
        "excluded_issuer_key_refs": tuple(sorted(excluded_issuer_key_refs)),
        "discovery_document_limit": LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
        "max_issuer_verifications": LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
        "max_source_fetches": LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
        "proposal_agent_reexecution_count": 0,
        "monetary_cost_limit_micros": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "page_write_count": 0,
        "channel_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }
    digest = canonical_sha256(body)
    return LiveResearchRoundPlanV2(
        **body,
        round_plan_ref=_hash_ref("official-round-plan", digest),
        round_plan_hash=digest,
    )


class LiveResearchIssuerTerminalProjectionV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-issuer-terminal-projection.v2"] = (
        "showra.growth.live-research-issuer-terminal-projection.v2"
    )
    issuer_key_ref: IssuerKeyRef
    issuer_key_hash: PrefixedHash
    issuer_terminal_result_ref: Reference
    issuer_terminal_result_hash: PrefixedHash
    fetch_claim_ref: Reference
    fetch_claim_hash: PrefixedHash
    fetch_state: Literal["SUCCEEDED", "FAILED", "UNKNOWN"]
    verified_document_count: StrictInt = Field(ge=0, le=1)
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def terminal_ref_is_hash_bound(self) -> Self:
        if self.issuer_terminal_result_ref != _hash_ref(
            "official-issuer-terminal", self.issuer_terminal_result_hash
        ):
            raise ValueError("issuer terminal result ref drifted")
        if (self.fetch_state == "SUCCEEDED") != (self.verified_document_count == 1):
            raise ValueError("issuer fetch state and verified-document count differ")
        return self


class LiveResearchSourceVerifierTerminalV2(StrictProviderDTO):
    """One independently claimed SourceVerifier terminal for one issuer."""

    schema_version: Literal["showra.growth.live-research-source-verifier-terminal.v2"] = (
        "showra.growth.live-research-source-verifier-terminal.v2"
    )
    issuer_key_ref: IssuerKeyRef
    run_input_ref: Reference
    run_input_hash: BareHash
    evidence_index_ref: Reference
    evidence_index_hash: BareHash
    source_verifier_result_ref: Reference
    source_verifier_result_hash: BareHash
    state: Literal["SUCCEEDED", "FAILED", "UNKNOWN"]
    model_request_count: StrictInt = Field(ge=0, le=1)
    artifact_ref: Reference | None = None
    artifact_hash: BareHash | None = None
    application_ref: Reference | None = None
    application_hash: BareHash | None = None
    application_status: Literal["PROPOSAL_RECORDED"] | None = None
    failure_code: ReasonCode | None = None
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    terminal_ref: Reference
    terminal_hash: PrefixedHash

    @model_validator(mode="after")
    def terminal_is_closed_and_hash_bound(self) -> Self:
        success_values = (
            self.artifact_ref,
            self.artifact_hash,
            self.application_ref,
            self.application_hash,
            self.application_status,
        )
        if self.state == "SUCCEEDED":
            if (
                any(value is None for value in success_values)
                or self.failure_code is not None
                or self.model_request_count != 1
            ):
                raise ValueError("successful SourceVerifier terminal is incomplete")
        elif any(value is not None for value in success_values) or self.failure_code is None:
            raise ValueError("failed/unknown SourceVerifier terminal is not fail closed")
        body = self.model_dump(mode="json", exclude={"terminal_ref", "terminal_hash"})
        expected = canonical_sha256(body)
        if self.terminal_hash != expected or self.terminal_ref != _hash_ref(
            "source-verifier-terminal", expected
        ):
            raise ValueError("SourceVerifier terminal ref/hash drifted")
        return self


def build_live_research_source_verifier_terminal_v2(
    *,
    issuer_key_ref: str,
    run_input_ref: str,
    run_input_hash: str,
    evidence_index_ref: str,
    evidence_index_hash: str,
    source_verifier_result_ref: str,
    source_verifier_result_hash: str,
    state: Literal["SUCCEEDED", "FAILED", "UNKNOWN"],
    model_request_count: int,
    artifact_ref: str | None = None,
    artifact_hash: str | None = None,
    application_ref: str | None = None,
    application_hash: str | None = None,
    application_status: Literal["PROPOSAL_RECORDED"] | None = None,
    failure_code: str | None = None,
) -> LiveResearchSourceVerifierTerminalV2:
    body = {
        "schema_version": "showra.growth.live-research-source-verifier-terminal.v2",
        "issuer_key_ref": issuer_key_ref,
        "run_input_ref": run_input_ref,
        "run_input_hash": run_input_hash,
        "evidence_index_ref": evidence_index_ref,
        "evidence_index_hash": evidence_index_hash,
        "source_verifier_result_ref": source_verifier_result_ref,
        "source_verifier_result_hash": source_verifier_result_hash,
        "state": state,
        "model_request_count": model_request_count,
        "artifact_ref": artifact_ref,
        "artifact_hash": artifact_hash,
        "application_ref": application_ref,
        "application_hash": application_hash,
        "application_status": application_status,
        "failure_code": failure_code,
        "identity_status": "UNVERIFIED",
        "region_scope_status": "UNKNOWN",
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    digest = canonical_sha256(body)
    return LiveResearchSourceVerifierTerminalV2(
        **body,
        terminal_ref=_hash_ref("source-verifier-terminal", digest),
        terminal_hash=digest,
    )


class LiveResearchRoundSnapshotV2(StrictProviderDTO):
    """One successful batch projected into cross-round, zero-effect facts."""

    schema_version: Literal["showra.growth.live-research-round-snapshot.v2"] = (
        "showra.growth.live-research-round-snapshot.v2"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    cycle_plan_hash: PrefixedHash
    round_plan_ref: Reference
    round_plan_hash: PrefixedHash
    round_number: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    max_rounds: StrictInt = Field(ge=1, le=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2)
    team_run_ref: Reference
    query_ref: Reference
    query_hash: PrefixedHash
    window_ref: Reference
    window_hash: PrefixedHash
    cursor_ref: Reference
    cursor_hash: PrefixedHash
    previous_round_result_ref: Reference | None = None
    previous_round_result_hash: PrefixedHash | None = None
    batch_result_ref: Reference
    batch_result_hash: PrefixedHash
    batch_request_hash: PrefixedHash
    settlement_state: Literal[LiveResearchRoundSettlementStateV2.SUCCEEDED] = (
        LiveResearchRoundSettlementStateV2.SUCCEEDED
    )
    observed_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(default=(), max_length=10)
    seen_before_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(default=(), max_length=20)
    net_new_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(default=(), max_length=10)
    duplicate_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(default=(), max_length=10)
    excluded_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_CYCLE_MAX_EXCLUDED_ISSUER_REFS_V2,
    )
    issuer_terminals: tuple[LiveResearchIssuerTerminalProjectionV2, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
    )
    source_verifier_planned_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
    )
    source_verifier_terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
    )
    source_verifier_succeeded_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(), max_length=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2
    )
    source_verifier_failed_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(), max_length=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2
    )
    source_verifier_unknown_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(), max_length=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2
    )
    raw_document_count: StrictInt = Field(ge=0, le=10)
    issuer_group_count: StrictInt = Field(ge=0, le=10)
    issuer_verification_count: StrictInt = Field(ge=0, le=5)
    search_call_count: Literal[1] = 1
    official_pdf_fetch_count: StrictInt = Field(ge=0, le=5)
    source_verifier_model_request_count: StrictInt = Field(ge=0, le=5)
    monetary_cost_micros: Literal[0] = 0
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    candidate_region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    page_write_count: Literal[0] = 0
    channel_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0
    snapshot_ref: Reference
    snapshot_hash: PrefixedHash

    @field_validator(
        "observed_issuer_key_refs",
        "seen_before_issuer_key_refs",
        "net_new_issuer_key_refs",
        "duplicate_issuer_key_refs",
        "excluded_issuer_key_refs",
        "source_verifier_planned_issuer_key_refs",
        "source_verifier_succeeded_issuer_key_refs",
        "source_verifier_failed_issuer_key_refs",
        "source_verifier_unknown_issuer_key_refs",
    )
    @classmethod
    def round_sets_are_canonical(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        _canonical_sorted(values, field_name="round snapshot set")
        return values

    @model_validator(mode="after")
    def snapshot_is_exact_and_hash_bound(self) -> Self:
        if (self.previous_round_result_ref is None) != (self.previous_round_result_hash is None):
            raise ValueError("snapshot previous-result ref/hash must appear together")
        observed = set(self.observed_issuer_key_refs)
        seen_before = set(self.seen_before_issuer_key_refs)
        net_new = set(self.net_new_issuer_key_refs)
        duplicate = set(self.duplicate_issuer_key_refs)
        terminal_keys = tuple(item.issuer_key_ref for item in self.issuer_terminals)
        verifier_terminal_keys = tuple(
            item.issuer_key_ref for item in self.source_verifier_terminals
        )
        verifier_succeeded = tuple(
            item.issuer_key_ref
            for item in self.source_verifier_terminals
            if item.state == "SUCCEEDED"
        )
        verifier_failed = tuple(
            item.issuer_key_ref for item in self.source_verifier_terminals if item.state == "FAILED"
        )
        verifier_unknown = tuple(
            item.issuer_key_ref
            for item in self.source_verifier_terminals
            if item.state == "UNKNOWN"
        )
        if (
            net_new != observed - seen_before
            or duplicate != observed & seen_before
            or net_new & duplicate
            or tuple(sorted(terminal_keys)) != terminal_keys
            or len(terminal_keys) != len(set(terminal_keys))
            or not set(terminal_keys).issubset(observed)
            or set(terminal_keys) & set(self.excluded_issuer_key_refs)
            or self.raw_document_count < len(observed)
            or self.issuer_group_count != len(observed)
            or self.issuer_verification_count != len(self.issuer_terminals)
            or self.official_pdf_fetch_count != len(self.issuer_terminals)
            or tuple(sorted(verifier_terminal_keys)) != verifier_terminal_keys
            or len(verifier_terminal_keys) != len(set(verifier_terminal_keys))
            or verifier_terminal_keys != self.source_verifier_planned_issuer_key_refs
            or tuple(sorted(verifier_succeeded)) != self.source_verifier_succeeded_issuer_key_refs
            or tuple(sorted(verifier_failed)) != self.source_verifier_failed_issuer_key_refs
            or tuple(sorted(verifier_unknown)) != self.source_verifier_unknown_issuer_key_refs
            or self.source_verifier_model_request_count
            != sum(item.model_request_count for item in self.source_verifier_terminals)
            or self.source_verifier_model_request_count
            > sum(item.verified_document_count for item in self.issuer_terminals)
        ):
            raise ValueError("round issuer sets or counters do not reconcile")
        body = self.model_dump(mode="json", exclude={"snapshot_ref", "snapshot_hash"})
        expected = canonical_sha256(body)
        if self.snapshot_hash != expected or self.snapshot_ref != _hash_ref(
            "official-round-snapshot", expected
        ):
            raise ValueError("round snapshot hash drifted")
        return self


class LiveResearchUnsettledRoundV2(StrictProviderDTO):
    """A claimed round without a successful, fully settled batch result."""

    schema_version: Literal["showra.growth.live-research-unsettled-round.v2"] = (
        "showra.growth.live-research-unsettled-round.v2"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    cycle_plan_hash: PrefixedHash
    round_plan: LiveResearchRoundPlanV2
    team_run_ref: Reference
    claim_ref: Reference
    claim_hash: PrefixedHash
    settlement_state: Literal[
        LiveResearchRoundSettlementStateV2.PLANNED,
        LiveResearchRoundSettlementStateV2.BEGUN,
        LiveResearchRoundSettlementStateV2.FAILED,
        LiveResearchRoundSettlementStateV2.UNKNOWN,
    ]
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)
    monetary_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    unsettled_ref: Reference
    unsettled_hash: PrefixedHash

    @model_validator(mode="after")
    def unsettled_round_is_hash_bound(self) -> Self:
        plan = self.round_plan
        if (
            plan.organization_id != self.organization_id
            or plan.research_cycle_ref != self.research_cycle_ref
            or plan.research_cycle_hash != self.research_cycle_hash
            or plan.cycle_plan_hash != self.cycle_plan_hash
        ):
            raise ValueError("unsettled round crossed its frozen plan")
        body = self.model_dump(mode="json", exclude={"unsettled_ref", "unsettled_hash"})
        expected = canonical_sha256(body)
        if self.unsettled_hash != expected or self.unsettled_ref != _hash_ref(
            "official-unsettled-round", expected
        ):
            raise ValueError("unsettled round hash drifted")
        return self


def _expected_exclusions(
    previous_rounds: tuple[LiveResearchRoundSnapshotV2, ...],
) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                issuer_ref
                for snapshot in previous_rounds
                for issuer_ref in snapshot.observed_issuer_key_refs
            }
        )
    )


def project_live_research_batch_round_snapshot_v2(
    cycle_plan: LiveResearchCyclePlanV2,
    round_plan: LiveResearchRoundPlanV2,
    batch_result: LiveResearchOfficialBatchExecutionResultV2,
    *,
    batch_result_ref: str,
    previous_rounds: tuple[LiveResearchRoundSnapshotV2, ...] = (),
    source_verifier_terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...] = (),
) -> LiveResearchRoundSnapshotV2:
    """Recompute all cross-round claims from an existing signed batch result."""

    cycle_plan = LiveResearchCyclePlanV2.model_validate_json(cycle_plan.model_dump_json())
    round_plan = LiveResearchRoundPlanV2.model_validate_json(round_plan.model_dump_json())
    batch_result = LiveResearchOfficialBatchExecutionResultV2.model_validate_json(
        batch_result.model_dump_json()
    )
    previous_rounds = tuple(
        LiveResearchRoundSnapshotV2.model_validate_json(item.model_dump_json())
        for item in previous_rounds
    )
    if len(previous_rounds) != round_plan.round_number - 1 or tuple(
        item.round_number for item in previous_rounds
    ) != tuple(range(1, round_plan.round_number)):
        raise ValueError("previous round snapshots are not contiguous")
    if any(
        item.research_cycle_ref != cycle_plan.research_cycle_ref
        or item.research_cycle_hash != cycle_plan.research_cycle_hash
        or item.cycle_plan_hash != cycle_plan.cycle_plan_hash
        for item in previous_rounds
    ):
        raise ValueError("previous round snapshot crossed the research cycle")

    expected_exclusions = _expected_exclusions(previous_rounds)
    expected_previous = previous_rounds[-1] if previous_rounds else None
    expected_round_plan = build_live_research_round_plan_v2(
        cycle_plan,
        round_number=round_plan.round_number,
        previous_round_result_ref=(
            expected_previous.batch_result_ref if expected_previous else None
        ),
        previous_round_result_hash=(
            expected_previous.batch_result_hash if expected_previous else None
        ),
        excluded_issuer_key_refs=expected_exclusions,
    )
    request = batch_result.request
    template = round_plan.window_template
    receipt = batch_result.discovery_result.receipt
    authority = round_plan.authority
    if (
        round_plan != expected_round_plan
        or round_plan.excluded_issuer_key_refs != expected_exclusions
        or request.excluded_issuer_key_refs != expected_exclusions
        or round_plan.previous_round_result_ref
        != (expected_previous.batch_result_ref if expected_previous else None)
        or round_plan.previous_round_result_hash
        != (expected_previous.batch_result_hash if expected_previous else None)
        or request.organization_id != round_plan.organization_id
        or request.query_plan_ref != round_plan.lineage.query_plan_ref
        or request.query_plan_hash != round_plan.lineage.query_plan_hash
        or request.query_plan_artifact_ref != round_plan.lineage.query_plan_artifact_ref
        or request.query_plan_artifact_hash != round_plan.lineage.query_plan_artifact_hash
        or request.variant_id != round_plan.variant_id
        or request.allowed_regions != round_plan.allowed_regions
        or request.discovery_request != template.discovery_request
        or request.discovery_document_limit != round_plan.discovery_document_limit
        or request.max_issuer_verifications != round_plan.max_issuer_verifications
        or request.max_source_fetches != round_plan.max_source_fetches
        or request.source_fetch_authority_ref != authority.source_fetch_authority_ref
        or request.source_fetch_authority_hash != authority.source_fetch_authority_hash
        or request.official_research_cycle_authority != authority.official_research_cycle_authority
        or request.official_research_cycle_authority_ref
        != authority.official_research_cycle_authority_ref
        or request.official_research_cycle_authority_hash
        != authority.official_research_cycle_authority_hash
        or receipt.provider_id != round_plan.provider_id
        or receipt.provider_version != round_plan.provider_version
    ):
        raise ValueError("batch result crossed its frozen cycle/round/Agent authority")

    observed = tuple(sorted(item.issuer_key.issuer_key_ref for item in batch_result.issuer_groups))
    seen_before = tuple(
        sorted(
            {
                issuer_ref
                for snapshot in previous_rounds
                for issuer_ref in snapshot.observed_issuer_key_refs
            }
        )
    )
    observed_set = set(observed)
    seen_before_set = set(seen_before)
    net_new = tuple(sorted(observed_set - seen_before_set))
    duplicate = tuple(sorted(observed_set & seen_before_set))
    terminals = tuple(
        sorted(
            (
                LiveResearchIssuerTerminalProjectionV2(
                    issuer_key_ref=item.issuer_key.issuer_key_ref,
                    issuer_key_hash=item.issuer_key.issuer_key_hash,
                    issuer_terminal_result_ref=_hash_ref(
                        "official-issuer-terminal", item.result_hash
                    ),
                    issuer_terminal_result_hash=item.result_hash,
                    fetch_claim_ref=item.terminal_fetch_claim.operation_ref,
                    fetch_claim_hash=item.terminal_fetch_claim.claim_hash,
                    fetch_state=item.terminal_fetch_claim.state.value,
                    verified_document_count=item.verified_document_count,
                )
                for item in batch_result.issuer_terminal_results
            ),
            key=lambda item: item.issuer_key_ref,
        )
    )
    verifier_terminals = tuple(
        sorted(source_verifier_terminals, key=lambda item: item.issuer_key_ref)
    )
    evidence_complete_issuer_keys = tuple(
        sorted(
            item.issuer_key.issuer_key_ref
            for item in batch_result.issuer_terminal_results
            if item.official_evidence is not None
            and {"DIRECT_ACCOUNT_ROLE", "MAKE_OR_BUY"}.issubset(
                {
                    predicate.predicate.value
                    for predicate in item.official_evidence.evidence_index.predicate_evidence
                    if any(evidence.official_excerpt is not None for evidence in predicate.evidence)
                }
            )
            and item.issuer_key.issuer_key_ref in net_new
        )
    )
    if tuple(item.issuer_key_ref for item in verifier_terminals) != (evidence_complete_issuer_keys):
        raise ValueError(
            "every net-new evidence-complete issuer requires one SourceVerifier terminal"
        )
    verifier_succeeded = tuple(
        item.issuer_key_ref for item in verifier_terminals if item.state == "SUCCEEDED"
    )
    verifier_failed = tuple(
        item.issuer_key_ref for item in verifier_terminals if item.state == "FAILED"
    )
    verifier_unknown = tuple(
        item.issuer_key_ref for item in verifier_terminals if item.state == "UNKNOWN"
    )
    body = {
        "schema_version": "showra.growth.live-research-round-snapshot.v2",
        "organization_id": round_plan.organization_id,
        "research_cycle_ref": round_plan.research_cycle_ref,
        "research_cycle_hash": round_plan.research_cycle_hash,
        "cycle_plan_hash": round_plan.cycle_plan_hash,
        "round_plan_ref": round_plan.round_plan_ref,
        "round_plan_hash": round_plan.round_plan_hash,
        "round_number": round_plan.round_number,
        "max_rounds": round_plan.max_rounds,
        "team_run_ref": request.team_run_id,
        "query_ref": template.query_ref,
        "query_hash": template.query_hash,
        "window_ref": template.publication_window.window_ref,
        "window_hash": template.publication_window.window_hash,
        "cursor_ref": template.cursor.cursor_ref,
        "cursor_hash": template.cursor.cursor_hash,
        "previous_round_result_ref": round_plan.previous_round_result_ref,
        "previous_round_result_hash": round_plan.previous_round_result_hash,
        "batch_result_ref": batch_result_ref,
        "batch_result_hash": batch_result.result_hash,
        "batch_request_hash": batch_result.request_hash,
        "settlement_state": LiveResearchRoundSettlementStateV2.SUCCEEDED,
        "observed_issuer_key_refs": observed,
        "seen_before_issuer_key_refs": seen_before,
        "net_new_issuer_key_refs": net_new,
        "duplicate_issuer_key_refs": duplicate,
        "excluded_issuer_key_refs": expected_exclusions,
        "issuer_terminals": terminals,
        "source_verifier_planned_issuer_key_refs": evidence_complete_issuer_keys,
        "source_verifier_terminals": verifier_terminals,
        "source_verifier_succeeded_issuer_key_refs": verifier_succeeded,
        "source_verifier_failed_issuer_key_refs": verifier_failed,
        "source_verifier_unknown_issuer_key_refs": verifier_unknown,
        "raw_document_count": batch_result.raw_document_count,
        "issuer_group_count": batch_result.issuer_group_count,
        "issuer_verification_count": batch_result.selected_issuer_count,
        "search_call_count": batch_result.discovery_provider_call_count,
        "official_pdf_fetch_count": batch_result.source_fetch_provider_call_count,
        "source_verifier_model_request_count": sum(
            item.model_request_count for item in verifier_terminals
        ),
        "monetary_cost_micros": batch_result.monetary_cost_micros,
        "candidate_identity_status": batch_result.candidate_identity_status,
        "candidate_region_scope_status": batch_result.candidate_region_scope_status,
        "qualification_grant_count": batch_result.qualification_grant_count,
        "journey_write_count": batch_result.journey_write_count,
        "page_write_count": batch_result.page_write_count,
        "channel_write_count": batch_result.channel_write_count,
        "provider_send_count": batch_result.provider_send_count,
        "customer_side_effect_count": batch_result.customer_side_effect_count,
        "external_side_effect_count": batch_result.external_side_effect_count,
    }
    digest = canonical_sha256(body)
    return LiveResearchRoundSnapshotV2(
        **body,
        snapshot_ref=_hash_ref("official-round-snapshot", digest),
        snapshot_hash=digest,
    )


def build_live_research_unsettled_round_v2(
    round_plan: LiveResearchRoundPlanV2,
    *,
    team_run_ref: str,
    claim_ref: str,
    claim_hash: str,
    settlement_state: LiveResearchRoundSettlementStateV2,
    reason_codes: tuple[str, ...],
) -> LiveResearchUnsettledRoundV2:
    if settlement_state is LiveResearchRoundSettlementStateV2.SUCCEEDED:
        raise ValueError("a successful round requires the exact batch-result projection")
    round_plan = LiveResearchRoundPlanV2.model_validate_json(round_plan.model_dump_json())
    body = {
        "schema_version": "showra.growth.live-research-unsettled-round.v2",
        "organization_id": round_plan.organization_id,
        "research_cycle_ref": round_plan.research_cycle_ref,
        "research_cycle_hash": round_plan.research_cycle_hash,
        "cycle_plan_hash": round_plan.cycle_plan_hash,
        "round_plan": round_plan,
        "team_run_ref": team_run_ref,
        "claim_ref": claim_ref,
        "claim_hash": claim_hash,
        "settlement_state": settlement_state,
        "reason_codes": reason_codes,
        "monetary_cost_micros": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    digest = canonical_sha256(body)
    return LiveResearchUnsettledRoundV2(
        **body,
        unsettled_ref=_hash_ref("official-unsettled-round", digest),
        unsettled_hash=digest,
    )


class LiveResearchCycleProgressV2(StrictProviderDTO):
    """Closed immutable input for one cycle decision."""

    schema_version: Literal["showra.growth.live-research-cycle-progress.v2"] = (
        "showra.growth.live-research-cycle-progress.v2"
    )
    cycle_plan: LiveResearchCyclePlanV2
    completed_rounds: tuple[LiveResearchRoundSnapshotV2, ...] = Field(
        default=(), max_length=LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2
    )
    unsettled_round: LiveResearchUnsettledRoundV2 | None = None

    @model_validator(mode="after")
    def progress_is_contiguous_linked_and_within_total_authority(self) -> Self:
        if not self.completed_rounds and self.unsettled_round is None:
            raise ValueError("cycle progress requires one completed or unsettled round")
        cycle = self.cycle_plan
        completed = self.completed_rounds
        if tuple(item.round_number for item in completed) != tuple(range(1, len(completed) + 1)):
            raise ValueError("completed research rounds must be contiguous")
        if len(completed) > cycle.planned_round_count:
            raise ValueError("completed rounds exceed the planned research cycle")

        prior: tuple[LiveResearchRoundSnapshotV2, ...] = ()
        for snapshot in completed:
            expected_exclusions = _expected_exclusions(prior)
            previous = prior[-1] if prior else None
            expected_plan = build_live_research_round_plan_v2(
                cycle,
                round_number=snapshot.round_number,
                previous_round_result_ref=(
                    previous.batch_result_ref if previous is not None else None
                ),
                previous_round_result_hash=(
                    previous.batch_result_hash if previous is not None else None
                ),
                excluded_issuer_key_refs=expected_exclusions,
            )
            if (
                snapshot.organization_id != cycle.planning_request.organization_id
                or snapshot.research_cycle_ref != cycle.research_cycle_ref
                or snapshot.research_cycle_hash != cycle.research_cycle_hash
                or snapshot.cycle_plan_hash != cycle.cycle_plan_hash
                or snapshot.round_plan_ref != expected_plan.round_plan_ref
                or snapshot.round_plan_hash != expected_plan.round_plan_hash
                or snapshot.excluded_issuer_key_refs != expected_exclusions
            ):
                raise ValueError("completed round crossed its exact planned lineage")
            if previous is not None and not previous.net_new_issuer_key_refs:
                raise ValueError("a no-net-new round cannot have a later round")
            prior = (*prior, snapshot)

        unsettled = self.unsettled_round
        if unsettled is not None:
            expected_round_number = len(completed) + 1
            if expected_round_number > cycle.planned_round_count:
                raise ValueError("unsettled round exceeds the planned research cycle")
            previous = completed[-1] if completed else None
            if previous is not None and not previous.net_new_issuer_key_refs:
                raise ValueError("a no-net-new round cannot claim a later round")
            expected_plan = build_live_research_round_plan_v2(
                cycle,
                round_number=expected_round_number,
                previous_round_result_ref=(
                    previous.batch_result_ref if previous is not None else None
                ),
                previous_round_result_hash=(
                    previous.batch_result_hash if previous is not None else None
                ),
                excluded_issuer_key_refs=_expected_exclusions(completed),
            )
            if (
                unsettled.round_plan != expected_plan
                or unsettled.organization_id != cycle.planning_request.organization_id
                or unsettled.research_cycle_ref != cycle.research_cycle_ref
                or unsettled.research_cycle_hash != cycle.research_cycle_hash
                or unsettled.cycle_plan_hash != cycle.cycle_plan_hash
            ):
                raise ValueError("unsettled round crossed its exact next-round plan")

        authority = cycle.planning_request.authority
        totals = (
            (
                sum(item.search_call_count for item in completed),
                authority.max_search_calls_total,
            ),
            (
                sum(item.raw_document_count for item in completed),
                authority.max_documents_total,
            ),
            (
                sum(item.issuer_verification_count for item in completed),
                authority.max_issuer_verifications_total,
            ),
            (
                sum(item.official_pdf_fetch_count for item in completed),
                authority.max_official_pdf_fetches_total,
            ),
            (
                sum(item.source_verifier_model_request_count for item in completed),
                authority.max_source_verifier_model_requests_total,
            ),
        )
        if any(observed > limit for observed, limit in totals):
            raise ValueError("research cycle cumulative authority was exceeded")
        if len(_expected_exclusions(completed)) > (LIVE_RESEARCH_CYCLE_MAX_EXCLUDED_ISSUER_REFS_V2):
            raise ValueError("research cycle issuer exclusion ceiling was exceeded")
        return self


class LiveResearchNextRoundDirectiveV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-next-round-directive.v2"] = (
        "showra.growth.live-research-next-round-directive.v2"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    cycle_plan_hash: PrefixedHash
    official_research_cycle_authority_ref: Reference
    official_research_cycle_authority_hash: BareHash
    previous_team_run_ref: Reference
    previous_round_result_ref: Reference
    previous_round_result_hash: PrefixedHash
    seen_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(default=(), max_length=30)
    excluded_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(), max_length=LIVE_RESEARCH_CYCLE_MAX_EXCLUDED_ISSUER_REFS_V2
    )
    next_round_plan: LiveResearchRoundPlanV2
    remaining_search_calls: StrictInt = Field(ge=0, le=3)
    remaining_documents: StrictInt = Field(ge=0, le=30)
    remaining_issuer_verifications: StrictInt = Field(ge=0, le=15)
    remaining_official_pdf_fetches: StrictInt = Field(ge=0, le=15)
    remaining_source_verifier_model_requests: StrictInt = Field(ge=0, le=15)
    proposal_agent_reexecution_count: Literal[0] = 0
    monetary_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    directive_ref: Reference
    directive_hash: PrefixedHash

    @field_validator("seen_issuer_key_refs", "excluded_issuer_key_refs")
    @classmethod
    def directive_sets_are_canonical(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        _canonical_sorted(values, field_name="next-round directive set")
        return values

    @model_validator(mode="after")
    def directive_is_hash_bound(self) -> Self:
        plan = self.next_round_plan
        if (
            plan.organization_id != self.organization_id
            or plan.research_cycle_ref != self.research_cycle_ref
            or plan.research_cycle_hash != self.research_cycle_hash
            or plan.cycle_plan_hash != self.cycle_plan_hash
            or plan.previous_round_result_ref != self.previous_round_result_ref
            or plan.previous_round_result_hash != self.previous_round_result_hash
            or plan.excluded_issuer_key_refs != self.excluded_issuer_key_refs
            or plan.authority.official_research_cycle_authority_ref
            != self.official_research_cycle_authority_ref
            or plan.authority.official_research_cycle_authority_hash
            != self.official_research_cycle_authority_hash
        ):
            raise ValueError("next-round directive crossed its frozen plan")
        body = self.model_dump(mode="json", exclude={"directive_ref", "directive_hash"})
        expected = canonical_sha256(body)
        if self.directive_hash != expected or self.directive_ref != _hash_ref(
            "official-next-round-directive", expected
        ):
            raise ValueError("next-round directive hash drifted")
        return self


class LiveResearchCycleDecisionV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-cycle-decision.v2"] = (
        "showra.growth.live-research-cycle-decision.v2"
    )
    organization_id: Reference
    research_cycle_ref: Reference
    research_cycle_hash: PrefixedHash
    cycle_plan_hash: PrefixedHash
    action: LiveResearchRoundActionV1
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)
    completed_round_count: StrictInt = Field(ge=0, le=3)
    latest_completed_round_number: StrictInt | None = Field(default=None, ge=1, le=3)
    latest_round_result_ref: Reference | None = None
    latest_round_result_hash: PrefixedHash | None = None
    seen_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(default=(), max_length=30)
    excluded_issuer_key_refs: tuple[IssuerKeyRef, ...] = Field(
        default=(), max_length=LIVE_RESEARCH_CYCLE_MAX_EXCLUDED_ISSUER_REFS_V2
    )
    cumulative_net_new_issuer_count: StrictInt = Field(ge=0, le=30)
    cumulative_duplicate_issuer_count: StrictInt = Field(ge=0, le=30)
    search_call_count: StrictInt = Field(ge=0, le=3)
    document_count: StrictInt = Field(ge=0, le=30)
    issuer_verification_count: StrictInt = Field(ge=0, le=15)
    official_pdf_fetch_count: StrictInt = Field(ge=0, le=15)
    source_verifier_model_request_count: StrictInt = Field(ge=0, le=15)
    next_round_directive: LiveResearchNextRoundDirectiveV2 | None = None
    proposal_agent_reexecution_count: Literal[0] = 0
    monetary_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    decision_ref: Reference
    decision_hash: PrefixedHash

    @field_validator("seen_issuer_key_refs", "excluded_issuer_key_refs")
    @classmethod
    def decision_sets_are_canonical(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        _canonical_sorted(values, field_name="cycle decision set")
        return values

    @model_validator(mode="after")
    def decision_is_atomic_and_hash_bound(self) -> Self:
        if (self.latest_round_result_ref is None) != (self.latest_round_result_hash is None):
            raise ValueError("latest round result ref/hash must appear together")
        if (self.action is LiveResearchRoundActionV1.ITERATE) != (
            self.next_round_directive is not None
        ):
            raise ValueError("only ITERATE may carry one next-round directive")
        body = self.model_dump(mode="json", exclude={"decision_ref", "decision_hash"})
        expected = canonical_sha256(body)
        if self.decision_hash != expected or self.decision_ref != _hash_ref(
            "official-cycle-decision", expected
        ):
            raise ValueError("research cycle decision hash drifted")
        return self


def _cycle_totals(
    completed: tuple[LiveResearchRoundSnapshotV2, ...],
) -> tuple[int, int, int, int, int]:
    return (
        sum(item.search_call_count for item in completed),
        sum(item.raw_document_count for item in completed),
        sum(item.issuer_verification_count for item in completed),
        sum(item.official_pdf_fetch_count for item in completed),
        sum(item.source_verifier_model_request_count for item in completed),
    )


def reduce_live_research_cycle_v2(
    progress: LiveResearchCycleProgressV2,
) -> LiveResearchCycleDecisionV2:
    """Return a replay-stable decision; never materialize or schedule a round."""

    progress = LiveResearchCycleProgressV2.model_validate_json(progress.model_dump_json())
    cycle = progress.cycle_plan
    completed = progress.completed_rounds
    authority = cycle.planning_request.authority
    search_calls, documents, issuers, pdf_fetches, model_requests = _cycle_totals(completed)
    seen = tuple(
        sorted(
            {
                issuer_ref
                for snapshot in completed
                for issuer_ref in snapshot.observed_issuer_key_refs
            }
        )
    )
    excluded = _expected_exclusions(completed)
    latest = completed[-1] if completed else None
    directive: LiveResearchNextRoundDirectiveV2 | None = None

    if progress.unsettled_round is not None:
        action = LiveResearchRoundActionV1.INCONCLUSIVE
        reason_codes = (
            "ROUND_NOT_TERMINAL",
            f"ROUND_{progress.unsettled_round.settlement_state.value}",
        )
    elif latest is None:
        action = LiveResearchRoundActionV1.INCONCLUSIVE
        reason_codes = ("ROUND_RESULT_MISSING",)
    elif not latest.net_new_issuer_key_refs:
        action = LiveResearchRoundActionV1.STOP
        reason_codes = ("NO_NET_NEW_ISSUERS",)
    elif latest.round_number >= cycle.planned_round_count:
        action = LiveResearchRoundActionV1.STOP
        reason_codes = ("MAX_ROUNDS_REACHED",)
    else:
        remaining = (
            authority.max_search_calls_total - search_calls,
            authority.max_documents_total - documents,
            authority.max_issuer_verifications_total - issuers,
            authority.max_official_pdf_fetches_total - pdf_fetches,
            authority.max_source_verifier_model_requests_total - model_requests,
        )
        required_next_capacity = (
            1,
            LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
            LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
            LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
            LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
        )
        if any(
            left < required
            for left, required in zip(remaining, required_next_capacity, strict=True)
        ):
            action = LiveResearchRoundActionV1.STOP
            reason_codes = ("CYCLE_BUDGET_EXHAUSTED",)
        else:
            action = LiveResearchRoundActionV1.ITERATE
            reason_codes = ("NET_NEW_ISSUERS_FOUND",)
            next_plan = build_live_research_round_plan_v2(
                cycle,
                round_number=latest.round_number + 1,
                previous_round_result_ref=latest.batch_result_ref,
                previous_round_result_hash=latest.batch_result_hash,
                excluded_issuer_key_refs=excluded,
            )
            directive_body = {
                "schema_version": "showra.growth.live-research-next-round-directive.v2",
                "organization_id": cycle.planning_request.organization_id,
                "research_cycle_ref": cycle.research_cycle_ref,
                "research_cycle_hash": cycle.research_cycle_hash,
                "cycle_plan_hash": cycle.cycle_plan_hash,
                "official_research_cycle_authority_ref": (
                    authority.official_research_cycle_authority_ref
                ),
                "official_research_cycle_authority_hash": (
                    authority.official_research_cycle_authority_hash
                ),
                "previous_team_run_ref": latest.team_run_ref,
                "previous_round_result_ref": latest.batch_result_ref,
                "previous_round_result_hash": latest.batch_result_hash,
                "seen_issuer_key_refs": seen,
                "excluded_issuer_key_refs": excluded,
                "next_round_plan": next_plan,
                "remaining_search_calls": remaining[0],
                "remaining_documents": remaining[1],
                "remaining_issuer_verifications": remaining[2],
                "remaining_official_pdf_fetches": remaining[3],
                "remaining_source_verifier_model_requests": remaining[4],
                "proposal_agent_reexecution_count": 0,
                "monetary_cost_micros": 0,
                "qualification_grant_count": 0,
                "journey_write_count": 0,
                "provider_send_count": 0,
                "customer_side_effect_count": 0,
            }
            directive_hash = canonical_sha256(directive_body)
            directive = LiveResearchNextRoundDirectiveV2(
                **directive_body,
                directive_ref=_hash_ref("official-next-round-directive", directive_hash),
                directive_hash=directive_hash,
            )

    decision_body = {
        "schema_version": "showra.growth.live-research-cycle-decision.v2",
        "organization_id": cycle.planning_request.organization_id,
        "research_cycle_ref": cycle.research_cycle_ref,
        "research_cycle_hash": cycle.research_cycle_hash,
        "cycle_plan_hash": cycle.cycle_plan_hash,
        "action": action,
        "reason_codes": reason_codes,
        "completed_round_count": len(completed),
        "latest_completed_round_number": latest.round_number if latest else None,
        "latest_round_result_ref": latest.batch_result_ref if latest else None,
        "latest_round_result_hash": latest.batch_result_hash if latest else None,
        "seen_issuer_key_refs": seen,
        "excluded_issuer_key_refs": excluded,
        "cumulative_net_new_issuer_count": sum(
            len(item.net_new_issuer_key_refs) for item in completed
        ),
        "cumulative_duplicate_issuer_count": sum(
            len(item.duplicate_issuer_key_refs) for item in completed
        ),
        "search_call_count": search_calls,
        "document_count": documents,
        "issuer_verification_count": issuers,
        "official_pdf_fetch_count": pdf_fetches,
        "source_verifier_model_request_count": model_requests,
        "next_round_directive": directive,
        "proposal_agent_reexecution_count": 0,
        "monetary_cost_micros": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    decision_hash = canonical_sha256(decision_body)
    return LiveResearchCycleDecisionV2(
        **decision_body,
        decision_ref=_hash_ref("official-cycle-decision", decision_hash),
        decision_hash=decision_hash,
    )


__all__ = [
    "LIVE_RESEARCH_CYCLE_MAX_DOCUMENTS_V2",
    "LIVE_RESEARCH_CYCLE_MAX_EXCLUDED_ISSUER_REFS_V2",
    "LIVE_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V2",
    "LIVE_RESEARCH_CYCLE_MAX_PDF_FETCH_CALLS_V2",
    "LIVE_RESEARCH_CYCLE_MAX_ROUNDS_V2",
    "LIVE_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V2",
    "LIVE_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V2",
    "LiveResearchCycleAuthorityFenceV2",
    "LiveResearchCycleDecisionV2",
    "LiveResearchCycleLineageV2",
    "LiveResearchCyclePlanV2",
    "LiveResearchCyclePlanningRequestV2",
    "LiveResearchCycleProgressV2",
    "LiveResearchCycleWindowTemplateV2",
    "LiveResearchIssuerTerminalProjectionV2",
    "LiveResearchNextRoundDirectiveV2",
    "LiveResearchPublicationWindowV2",
    "LiveResearchRoundCursorV2",
    "LiveResearchRoundPlanV2",
    "LiveResearchRoundSettlementStateV2",
    "LiveResearchRoundSnapshotV2",
    "LiveResearchSourceVerifierTerminalV2",
    "LiveResearchUnsettledRoundV2",
    "build_live_research_cycle_plan_v2",
    "build_live_research_round_plan_v2",
    "build_live_research_source_verifier_terminal_v2",
    "build_live_research_unsettled_round_v2",
    "project_live_research_batch_round_snapshot_v2",
    "reduce_live_research_cycle_v2",
]
