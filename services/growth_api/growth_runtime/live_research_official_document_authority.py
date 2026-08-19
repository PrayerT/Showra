"""Mandate-rooted authorities for the narrow official-document read lane.

This contract does not enable the generic SourceFetch capability.  It freezes
one strictly smaller exception: a bounded GET of public CNINFO PDF documents
after an admitted buyer-evidence Search.  The same value is copied through the
control plane, ProductTruth receipt, and TeamRun execution admission so no
adapter may mint its own network authority.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import Field, ValidationError, model_validator

from .journey_contracts import ContentHash, StrictJourneyRuntimeDTO, canonical_payload_hash

OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1 = "official_public_document_fetch"
OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCHEMA_V1 = (
    "showra.growth.official-public-document-fetch-authority.v1"
)
OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1 = "static.cninfo.com.cn"
OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1 = "buyer-evidence-research"
OFFICIAL_PUBLIC_DOCUMENT_FETCH_MAX_FETCHES_V1 = 6
OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1 = "official_research_cycle"
PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1 = "public_web_source_fetch"
PUBLIC_WEB_SOURCE_FETCH_SCHEMA_V1 = "showra.growth.public-web-source-fetch-authority.v1"
OFFICIAL_RESEARCH_CYCLE_SCHEMA_V1 = "showra.growth.live-official-research-cycle-authority.v1"
OFFICIAL_RESEARCH_CYCLE_MAX_ROUNDS_V1 = 3
OFFICIAL_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V1 = 3
OFFICIAL_RESEARCH_CYCLE_MAX_DOCUMENTS_V1 = 30
OFFICIAL_RESEARCH_CYCLE_MAX_PDF_FETCHES_V1 = 15
OFFICIAL_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V1 = 15
OFFICIAL_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V1 = 15
CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 = "controlled_private_page"
CONTROLLED_PRIVATE_PAGE_SCHEMA_V1 = (
    "showra.growth.canonical-research-controlled-private-page-authority.v1"
)
CONTROLLED_PRIVATE_PAGE_AUTHORITY_CLASS_V1 = "CANONICAL_RESEARCH_CONTROLLED_PRIVATE_PAGE_ONLY"
CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1 = "sintera-pm-dfm-v1"
CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1 = "showra-catalog-pages-v1"
CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1 = "catalog-growth-page-contract-v1"
CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1 = 10_000
CONTROLLED_PRIVATE_PAGE_DEFAULT_MAX_PAGES_V1 = 1
_LIVE_RESEARCH_OFFICIAL_DOCUMENT_SCOPE_KEYS_V1 = frozenset(
    {
        "research_only",
        "customer_side_effects",
        "source_fetch",
        "page_publish",
        OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1,
    }
)
_LIVE_RESEARCH_OFFICIAL_CYCLE_SCOPE_KEYS_V1 = _LIVE_RESEARCH_OFFICIAL_DOCUMENT_SCOPE_KEYS_V1 | {
    OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1
}
_LIVE_RESEARCH_CONTROLLED_PRIVATE_PAGE_SCOPE_KEYS_V1 = (
    _LIVE_RESEARCH_OFFICIAL_CYCLE_SCOPE_KEYS_V1 | {CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1}
)
_LIVE_RESEARCH_GENERIC_PUBLIC_SCOPE_KEYS_V1 = _LIVE_RESEARCH_OFFICIAL_CYCLE_SCOPE_KEYS_V1 | {
    PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1
}
_LIVE_RESEARCH_GENERIC_PUBLIC_PAGE_SCOPE_KEYS_V1 = (
    _LIVE_RESEARCH_CONTROLLED_PRIVATE_PAGE_SCOPE_KEYS_V1 | {PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1}
)


class PublicWebSourceFetchAuthorityV1(StrictJourneyRuntimeDTO):
    """Bounded authority for direct reads of discovered public company pages."""

    schema_version: Literal["showra.growth.public-web-source-fetch-authority.v1"] = (
        PUBLIC_WEB_SOURCE_FETCH_SCHEMA_V1
    )
    enabled: Literal[True] = True
    allowed_scheme: Literal["https"] = "https"
    access_method: Literal["PUBLIC_WEB"] = "PUBLIC_WEB"
    max_source_fetches_per_study: int = Field(ge=1, le=3)
    max_source_fetches_total: int = Field(ge=1, le=5)
    requires_login: Literal[False] = False
    allows_captcha_bypass: Literal[False] = False
    persisted_personal_data: Literal[False] = False
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0
    external_write_limit: Literal[0] = 0

    @model_validator(mode="after")
    def limits_are_coherent(self) -> PublicWebSourceFetchAuthorityV1:
        if self.max_source_fetches_per_study > self.max_source_fetches_total:
            raise ValueError("per-study public fetch limit exceeds total limit")
        return self

    @property
    def content_hash(self) -> ContentHash:
        return canonical_payload_hash(self)


class OfficialPublicDocumentFetchAuthorityV1(StrictJourneyRuntimeDTO):
    """Closed, zero-write authority rooted in one GrowthMandate version."""

    schema_version: Literal["showra.growth.official-public-document-fetch-authority.v1"] = (
        OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCHEMA_V1
    )
    enabled: Literal[True] = True
    allowed_hosts: tuple[Literal["static.cninfo.com.cn"], ...] = Field(
        min_length=1,
        max_length=1,
    )
    purpose: Literal["buyer-evidence-research"] = OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1
    max_fetches_per_search: int = Field(ge=1, le=6)
    persisted_personal_data: Literal[False] = False
    customer_write_operations: Literal[False] = False
    provider_send_operations: Literal[False] = False

    @model_validator(mode="after")
    def host_is_exact_and_unique(self) -> OfficialPublicDocumentFetchAuthorityV1:
        if self.allowed_hosts != (OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,):
            raise ValueError("official public document authority host drifted")
        return self

    @property
    def content_hash(self) -> ContentHash:
        return canonical_payload_hash(self)


class LiveOfficialResearchCycleAuthorityV1(StrictJourneyRuntimeDTO):
    """Closed aggregate budget for one bounded, official-only research cycle.

    ``max_source_verifier_model_requests_total`` counts only the independent
    per-issuer SourceVerifier calls made from the multi-round discovery cycle.
    It deliberately excludes the proposal Agents in the initial nine-role
    TeamRun; later discovery rounds are not authorized to rerun those Agents.
    """

    schema_version: Literal["showra.growth.live-official-research-cycle-authority.v1"] = (
        OFFICIAL_RESEARCH_CYCLE_SCHEMA_V1
    )
    enabled: Literal[True] = True
    research_lane: Literal["CNINFO_OFFICIAL_DISCLOSURE_ONLY"] = "CNINFO_OFFICIAL_DISCLOSURE_ONLY"
    search_provider_id: Literal["cninfo-official-disclosure-lookup-v1"] = (
        "cninfo-official-disclosure-lookup-v1"
    )
    official_pdf_host: Literal["static.cninfo.com.cn"] = OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1
    max_rounds: int = Field(ge=1, le=OFFICIAL_RESEARCH_CYCLE_MAX_ROUNDS_V1)
    max_search_calls_total: int = Field(
        ge=1,
        le=OFFICIAL_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V1,
    )
    max_documents_total: int = Field(
        ge=1,
        le=OFFICIAL_RESEARCH_CYCLE_MAX_DOCUMENTS_V1,
    )
    max_official_pdf_fetches_total: int = Field(
        ge=1,
        le=OFFICIAL_RESEARCH_CYCLE_MAX_PDF_FETCHES_V1,
    )
    max_issuer_verifications_total: int = Field(
        ge=1,
        le=OFFICIAL_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V1,
    )
    max_source_verifier_model_requests_total: int = Field(
        ge=0,
        le=OFFICIAL_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V1,
    )
    generic_source_fetch_enabled: Literal[False] = False
    monetary_cost_limit_micros: int = Field(ge=0, le=100_000_000)
    qualification_grant_limit: Literal[0] = 0
    journey_write_limit: Literal[0] = 0
    page_write_limit: Literal[0] = 0
    channel_write_limit: Literal[0] = 0
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0
    external_write_limit: Literal[0] = 0
    persisted_personal_data: Literal[False] = False

    @model_validator(mode="after")
    def aggregate_limits_are_coherent(self) -> LiveOfficialResearchCycleAuthorityV1:
        if self.max_search_calls_total != self.max_rounds:
            raise ValueError("one official Search call must be authorized for each round")
        if self.max_documents_total > self.max_rounds * 10:
            raise ValueError("cycle document budget exceeds ten documents per round")
        if self.max_official_pdf_fetches_total != self.max_issuer_verifications_total:
            raise ValueError("each issuer verification requires exactly one official PDF slot")
        if self.max_issuer_verifications_total > self.max_rounds * 5:
            raise ValueError("cycle issuer budget exceeds five issuers per round")
        if self.max_source_verifier_model_requests_total > self.max_issuer_verifications_total:
            raise ValueError("SourceVerifier model budget exceeds issuer verifications")
        return self

    @property
    def content_hash(self) -> ContentHash:
        return canonical_payload_hash(self)

    @property
    def authority_ref(self) -> str:
        return f"official-research-cycle-authority:{self.content_hash[:32]}"


class ControlledPrivatePageAuthorityV1(StrictJourneyRuntimeDTO):
    """Closed authority for Catalog-hosted private preview materialization.

    The positive monetary value is an internal control-plane quota for the
    independent page-case ledger.  It is never a channel or send budget.  All
    customer/third-party write authorities remain exact zero.
    """

    schema_version: Literal[
        "showra.growth.canonical-research-controlled-private-page-authority.v1"
    ] = CONTROLLED_PRIVATE_PAGE_SCHEMA_V1
    enabled: Literal[True] = True
    authority_class: Literal["CANONICAL_RESEARCH_CONTROLLED_PRIVATE_PAGE_ONLY"] = (
        CONTROLLED_PRIVATE_PAGE_AUTHORITY_CLASS_V1
    )
    page_provider_id: Literal["showra-catalog-pages-v1"] = CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1
    page_provider_version: Literal["catalog-growth-page-contract-v1"] = (
        CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1
    )
    page_template_version: Literal["sintera-pm-dfm-v1"] = CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1
    controlled_preview: Literal[True] = True
    public_access: Literal[False] = False
    allowed_regions: tuple[str, ...] = Field(min_length=1, max_length=50)
    # Exact Mandate/Hypothesis target-segment vocabulary.  This is scope, not
    # evidence that an individual account belongs to the segment.
    allowed_account_types: tuple[str, ...] = Field(min_length=1, max_length=50)
    internal_budget_purpose: Literal["PRIVATE_PAGE_MATERIALIZATION_ONLY"] = (
        "PRIVATE_PAGE_MATERIALIZATION_ONLY"
    )
    internal_budget_limit_micros: int = Field(
        ge=CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1,
        le=1_000_000_000,
        multiple_of=CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1,
    )
    max_private_pages_total: int = Field(ge=1, le=50)
    daily_private_page_limit: int = Field(ge=1, le=50)
    max_page_provider_calls_total: int = Field(ge=4, le=200)
    max_page_versions_per_case: Literal[1] = 1
    public_page_publish_limit: Literal[0] = 0
    channel_write_limit: Literal[0] = 0
    message_write_limit: Literal[0] = 0
    delivery_attempt_limit: Literal[0] = 0
    campaign_delivery_authorization_limit: Literal[0] = 0
    market_experiment_write_limit: Literal[0] = 0
    campaign_write_limit: Literal[0] = 0
    journey_write_limit: Literal[0] = 0
    live_admission_limit: Literal[0] = 0
    buyer_label_grant_limit: Literal[0] = 0
    provider_send_limit: Literal[0] = 0
    third_party_write_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0

    @model_validator(mode="after")
    def private_page_limits_are_coherent(self) -> ControlledPrivatePageAuthorityV1:
        for field_name, values in (
            ("allowed_regions", self.allowed_regions),
            ("allowed_account_types", self.allowed_account_types),
        ):
            if (
                values != tuple(sorted(values))
                or len(values) != len(set(values))
                or any(
                    not value
                    or value != value.strip()
                    or len(value) > 120
                    or any(ord(character) < 32 for character in value)
                    for value in values
                )
            ):
                raise ValueError(f"{field_name} must be canonical, sorted, and unique")
        if self.daily_private_page_limit > self.max_private_pages_total:
            raise ValueError("daily private-page limit exceeds total page limit")
        if (
            self.internal_budget_limit_micros
            < self.max_private_pages_total * CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1
        ):
            raise ValueError("private-page budget cannot cover every authorized page")
        if self.max_page_provider_calls_total != self.max_private_pages_total * 4:
            raise ValueError("each private page must reserve exactly four Provider call slots")
        return self

    @property
    def content_hash(self) -> str:
        # Page contracts and PostgreSQL ledgers use the repository-wide
        # canonical ``sha256:<hex>`` representation.  Keep this independent
        # authority aligned with that boundary instead of the older research
        # runtime's unprefixed digest type.
        return f"sha256:{canonical_payload_hash(self)}"

    @property
    def internal_budget_decimal(self) -> Decimal:
        return (Decimal(self.internal_budget_limit_micros) / Decimal(1_000_000)).quantize(
            Decimal("0.01")
        )

    @property
    def authority_ref(self) -> str:
        digest = self.content_hash.removeprefix("sha256:")
        return f"controlled-private-page-authority:{digest[:32]}"


def build_official_public_document_fetch_authority_v1(
    *,
    max_fetches_per_search: int = OFFICIAL_PUBLIC_DOCUMENT_FETCH_MAX_FETCHES_V1,
) -> OfficialPublicDocumentFetchAuthorityV1:
    return OfficialPublicDocumentFetchAuthorityV1(
        allowed_hosts=(OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,),
        max_fetches_per_search=max_fetches_per_search,
    )


def build_live_official_research_cycle_authority_v1(
    *,
    max_rounds: int = OFFICIAL_RESEARCH_CYCLE_MAX_ROUNDS_V1,
    max_search_calls_total: int | None = None,
    max_documents_total: int = OFFICIAL_RESEARCH_CYCLE_MAX_DOCUMENTS_V1,
    max_official_pdf_fetches_total: int = OFFICIAL_RESEARCH_CYCLE_MAX_PDF_FETCHES_V1,
    max_issuer_verifications_total: int = (OFFICIAL_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V1),
    max_source_verifier_model_requests_total: int = (
        OFFICIAL_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V1
    ),
    monetary_cost_limit_micros: int = 0,
) -> LiveOfficialResearchCycleAuthorityV1:
    """Build a closed aggregate budget without granting any generic capability."""

    return LiveOfficialResearchCycleAuthorityV1(
        monetary_cost_limit_micros=monetary_cost_limit_micros,
        max_rounds=max_rounds,
        max_search_calls_total=(
            max_rounds if max_search_calls_total is None else max_search_calls_total
        ),
        max_documents_total=max_documents_total,
        max_official_pdf_fetches_total=max_official_pdf_fetches_total,
        max_issuer_verifications_total=max_issuer_verifications_total,
        max_source_verifier_model_requests_total=(max_source_verifier_model_requests_total),
    )


def build_controlled_private_page_authority_v1(
    *,
    allowed_regions: tuple[str, ...],
    allowed_account_types: tuple[str, ...],
    internal_budget_limit_micros: int = CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1,
    max_private_pages_total: int = CONTROLLED_PRIVATE_PAGE_DEFAULT_MAX_PAGES_V1,
    daily_private_page_limit: int | None = None,
) -> ControlledPrivatePageAuthorityV1:
    """Build a bounded private-preview authority with no outbound grant."""

    resolved_daily_limit = (
        max_private_pages_total if daily_private_page_limit is None else daily_private_page_limit
    )
    return ControlledPrivatePageAuthorityV1(
        allowed_regions=allowed_regions,
        allowed_account_types=allowed_account_types,
        internal_budget_limit_micros=internal_budget_limit_micros,
        max_private_pages_total=max_private_pages_total,
        daily_private_page_limit=resolved_daily_limit,
        max_page_provider_calls_total=max_private_pages_total * 4,
    )


def official_public_document_fetch_authority_from_scope_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> OfficialPublicDocumentFetchAuthorityV1:
    """Parse only the nested closed schema; callers still validate outer scope."""

    if not isinstance(portfolio_scope, Mapping):
        raise ValueError("portfolio_scope must be an object")
    raw = portfolio_scope.get(OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1)
    if not isinstance(raw, Mapping):
        raise ValueError("official public document fetch authority is required")
    try:
        return OfficialPublicDocumentFetchAuthorityV1.model_validate(dict(raw))
    except ValidationError as exc:
        raise ValueError("official public document fetch authority is invalid") from exc


def official_research_cycle_authority_from_scope_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> LiveOfficialResearchCycleAuthorityV1:
    """Parse only the nested cycle budget; callers still validate outer scope."""

    if not isinstance(portfolio_scope, Mapping):
        raise ValueError("portfolio_scope must be an object")
    raw = portfolio_scope.get(OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1)
    if not isinstance(raw, Mapping):
        raise ValueError("official research cycle authority is required")
    try:
        return LiveOfficialResearchCycleAuthorityV1.model_validate(dict(raw))
    except ValidationError as exc:
        raise ValueError("official research cycle authority is invalid") from exc


def controlled_private_page_authority_from_scope_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> ControlledPrivatePageAuthorityV1:
    """Parse the nested authority; callers must also validate the outer scope."""

    if not isinstance(portfolio_scope, Mapping):
        raise ValueError("portfolio_scope must be an object")
    raw = portfolio_scope.get(CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1)
    if not isinstance(raw, Mapping):
        raise ValueError("controlled private-page authority is required")
    try:
        return ControlledPrivatePageAuthorityV1.model_validate(dict(raw))
    except ValidationError as exc:
        raise ValueError("controlled private-page authority is invalid") from exc


def build_live_research_official_document_scope_v1(
    *,
    max_fetches_per_search: int = OFFICIAL_PUBLIC_DOCUMENT_FETCH_MAX_FETCHES_V1,
) -> dict[str, object]:
    """Build the only GrowthMandate scope accepted by the Agent-led PDF lane."""

    authority = build_official_public_document_fetch_authority_v1(
        max_fetches_per_search=max_fetches_per_search,
    )
    return {
        "research_only": True,
        "customer_side_effects": False,
        # The generic SourceFetch lane remains prohibited.  Only the nested,
        # host-bound official-document authority is enabled.
        "source_fetch": False,
        "page_publish": False,
        OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1: authority.model_dump(mode="json"),
    }


def build_live_research_official_cycle_scope_v1(
    *,
    max_fetches_per_search: int = 5,
    max_rounds: int = OFFICIAL_RESEARCH_CYCLE_MAX_ROUNDS_V1,
    max_search_calls_total: int | None = None,
    max_documents_total: int = OFFICIAL_RESEARCH_CYCLE_MAX_DOCUMENTS_V1,
    max_official_pdf_fetches_total: int = OFFICIAL_RESEARCH_CYCLE_MAX_PDF_FETCHES_V1,
    max_issuer_verifications_total: int = (OFFICIAL_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V1),
    max_source_verifier_model_requests_total: int = (
        OFFICIAL_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V1
    ),
    monetary_cost_limit_micros: int = 0,
    enable_public_web_source_fetch: bool = False,
    max_public_web_source_fetches_per_study: int = 3,
    max_public_web_source_fetches_total: int = 3,
) -> dict[str, object]:
    """Build the new closed multi-round Mandate scope.

    This is additive to the one-shot v1 scope.  The nested v1 PDF authority is
    retained because each round still needs its own independently fenced
    SourceFetch limit; the cycle authority adds the aggregate cap that the
    Supervisor/materializer must consume across TeamRuns.
    """

    scope = build_live_research_official_document_scope_v1(
        max_fetches_per_search=max_fetches_per_search,
    )
    cycle = build_live_official_research_cycle_authority_v1(
        max_rounds=max_rounds,
        max_search_calls_total=max_search_calls_total,
        max_documents_total=max_documents_total,
        max_official_pdf_fetches_total=max_official_pdf_fetches_total,
        max_issuer_verifications_total=max_issuer_verifications_total,
        max_source_verifier_model_requests_total=(max_source_verifier_model_requests_total),
        monetary_cost_limit_micros=monetary_cost_limit_micros,
    )
    scope[OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1] = cycle.model_dump(mode="json")
    if enable_public_web_source_fetch:
        public_web = PublicWebSourceFetchAuthorityV1(
            max_source_fetches_per_study=max_public_web_source_fetches_per_study,
            max_source_fetches_total=max_public_web_source_fetches_total,
        )
        scope["source_fetch"] = True
        scope[PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1] = public_web.model_dump(mode="json")
    return scope


def build_live_research_controlled_private_page_scope_v1(
    *,
    allowed_regions: tuple[str, ...],
    allowed_account_types: tuple[str, ...],
    max_fetches_per_search: int = 5,
    max_rounds: int = OFFICIAL_RESEARCH_CYCLE_MAX_ROUNDS_V1,
    max_search_calls_total: int | None = None,
    max_documents_total: int = OFFICIAL_RESEARCH_CYCLE_MAX_DOCUMENTS_V1,
    max_official_pdf_fetches_total: int = OFFICIAL_RESEARCH_CYCLE_MAX_PDF_FETCHES_V1,
    max_issuer_verifications_total: int = OFFICIAL_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V1,
    max_source_verifier_model_requests_total: int = (
        OFFICIAL_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V1
    ),
    monetary_cost_limit_micros: int = 0,
    internal_budget_limit_micros: int = CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1,
    max_private_pages_total: int = CONTROLLED_PRIVATE_PAGE_DEFAULT_MAX_PAGES_V1,
    daily_private_page_limit: int | None = None,
    enable_public_web_source_fetch: bool = False,
    max_public_web_source_fetches_per_study: int = 3,
    max_public_web_source_fetches_total: int = 3,
) -> dict[str, object]:
    """Build canonical research plus a separate, zero-send private-page grant."""

    scope = build_live_research_official_cycle_scope_v1(
        max_fetches_per_search=max_fetches_per_search,
        max_rounds=max_rounds,
        max_search_calls_total=max_search_calls_total,
        max_documents_total=max_documents_total,
        max_official_pdf_fetches_total=max_official_pdf_fetches_total,
        max_issuer_verifications_total=max_issuer_verifications_total,
        max_source_verifier_model_requests_total=(max_source_verifier_model_requests_total),
        monetary_cost_limit_micros=monetary_cost_limit_micros,
        enable_public_web_source_fetch=enable_public_web_source_fetch,
        max_public_web_source_fetches_per_study=max_public_web_source_fetches_per_study,
        max_public_web_source_fetches_total=max_public_web_source_fetches_total,
    )
    authority = build_controlled_private_page_authority_v1(
        allowed_regions=allowed_regions,
        allowed_account_types=allowed_account_types,
        internal_budget_limit_micros=internal_budget_limit_micros,
        max_private_pages_total=max_private_pages_total,
        daily_private_page_limit=daily_private_page_limit,
    )
    scope[CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1] = authority.model_dump(mode="json")
    return scope


def public_web_source_fetch_authority_from_scope_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> PublicWebSourceFetchAuthorityV1:
    if not isinstance(portfolio_scope, Mapping):
        raise ValueError("portfolio_scope must be an object")
    raw = portfolio_scope.get(PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1)
    if not isinstance(raw, Mapping):
        raise ValueError("public web source fetch authority is required")
    try:
        authority = PublicWebSourceFetchAuthorityV1.model_validate(dict(raw))
    except ValidationError as exc:
        raise ValueError("public web source fetch authority is invalid") from exc
    if portfolio_scope.get("source_fetch") is not True:
        raise ValueError("public web source fetch must be enabled at the Mandate root")
    return authority


def _scope_without_public_web_authority(
    portfolio_scope: Mapping[str, Any] | object,
) -> dict[str, Any]:
    if not isinstance(portfolio_scope, Mapping):
        raise ValueError("portfolio_scope must be an object")
    stripped = dict(portfolio_scope)
    stripped.pop(PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1, None)
    stripped["source_fetch"] = False
    return stripped


def resolve_public_web_source_fetch_authority_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> PublicWebSourceFetchAuthorityV1 | None:
    if not isinstance(portfolio_scope, Mapping) or (
        PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1 not in portfolio_scope
    ):
        return None
    authority = public_web_source_fetch_authority_from_scope_v1(portfolio_scope)
    stripped = _scope_without_public_web_authority(portfolio_scope)
    if CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 in stripped:
        validate_live_research_controlled_private_page_scope_v1(stripped)
    else:
        validate_live_research_official_cycle_scope_v1(stripped)
    allowed_keys = (
        _LIVE_RESEARCH_GENERIC_PUBLIC_PAGE_SCOPE_KEYS_V1
        if CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 in portfolio_scope
        else _LIVE_RESEARCH_GENERIC_PUBLIC_SCOPE_KEYS_V1
    )
    if set(portfolio_scope) != allowed_keys:
        raise ValueError("public web research portfolio_scope is not closed")
    return authority


def validate_live_research_official_document_scope_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> OfficialPublicDocumentFetchAuthorityV1:
    """Validate the complete outer GrowthMandate scope with no extra keys."""

    if not isinstance(portfolio_scope, Mapping) or (
        set(portfolio_scope) != _LIVE_RESEARCH_OFFICIAL_DOCUMENT_SCOPE_KEYS_V1
    ):
        raise ValueError("official document research portfolio_scope is not closed")
    authority = official_public_document_fetch_authority_from_scope_v1(portfolio_scope)
    expected = build_live_research_official_document_scope_v1(
        max_fetches_per_search=authority.max_fetches_per_search,
    )
    if dict(portfolio_scope) != expected:
        raise ValueError("official document research portfolio_scope drifted")
    return authority


def validate_live_research_official_cycle_scope_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> tuple[OfficialPublicDocumentFetchAuthorityV1, LiveOfficialResearchCycleAuthorityV1]:
    """Validate the complete new multi-round outer scope with no extra keys."""

    if not isinstance(portfolio_scope, Mapping) or (
        set(portfolio_scope) != _LIVE_RESEARCH_OFFICIAL_CYCLE_SCOPE_KEYS_V1
    ):
        raise ValueError("official research cycle portfolio_scope is not closed")
    document = official_public_document_fetch_authority_from_scope_v1(portfolio_scope)
    cycle = official_research_cycle_authority_from_scope_v1(portfolio_scope)
    if document.max_fetches_per_search > 5:
        raise ValueError("multi-round official PDF authority exceeds five fetches per round")
    if document.max_fetches_per_search > cycle.max_official_pdf_fetches_total:
        raise ValueError("per-round PDF authority exceeds the aggregate cycle budget")
    expected = build_live_research_official_cycle_scope_v1(
        max_fetches_per_search=document.max_fetches_per_search,
        max_rounds=cycle.max_rounds,
        max_search_calls_total=cycle.max_search_calls_total,
        max_documents_total=cycle.max_documents_total,
        max_official_pdf_fetches_total=cycle.max_official_pdf_fetches_total,
        max_issuer_verifications_total=cycle.max_issuer_verifications_total,
        max_source_verifier_model_requests_total=(cycle.max_source_verifier_model_requests_total),
        monetary_cost_limit_micros=cycle.monetary_cost_limit_micros,
    )
    if dict(portfolio_scope) != expected:
        raise ValueError("official research cycle portfolio_scope drifted")
    return document, cycle


def validate_live_research_controlled_private_page_scope_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> tuple[
    OfficialPublicDocumentFetchAuthorityV1,
    LiveOfficialResearchCycleAuthorityV1,
    ControlledPrivatePageAuthorityV1,
]:
    """Validate the complete research + controlled-preview outer scope."""

    if not isinstance(portfolio_scope, Mapping) or (
        set(portfolio_scope) != _LIVE_RESEARCH_CONTROLLED_PRIVATE_PAGE_SCOPE_KEYS_V1
    ):
        raise ValueError("controlled private-page research portfolio_scope is not closed")
    document = official_public_document_fetch_authority_from_scope_v1(portfolio_scope)
    cycle = official_research_cycle_authority_from_scope_v1(portfolio_scope)
    page = controlled_private_page_authority_from_scope_v1(portfolio_scope)
    if document.max_fetches_per_search > 5:
        raise ValueError("multi-round official PDF authority exceeds five fetches per round")
    if document.max_fetches_per_search > cycle.max_official_pdf_fetches_total:
        raise ValueError("per-round PDF authority exceeds the aggregate cycle budget")
    expected = build_live_research_controlled_private_page_scope_v1(
        allowed_regions=page.allowed_regions,
        allowed_account_types=page.allowed_account_types,
        max_fetches_per_search=document.max_fetches_per_search,
        max_rounds=cycle.max_rounds,
        max_search_calls_total=cycle.max_search_calls_total,
        max_documents_total=cycle.max_documents_total,
        max_official_pdf_fetches_total=cycle.max_official_pdf_fetches_total,
        max_issuer_verifications_total=cycle.max_issuer_verifications_total,
        max_source_verifier_model_requests_total=(cycle.max_source_verifier_model_requests_total),
        monetary_cost_limit_micros=cycle.monetary_cost_limit_micros,
        internal_budget_limit_micros=page.internal_budget_limit_micros,
        max_private_pages_total=page.max_private_pages_total,
        daily_private_page_limit=page.daily_private_page_limit,
    )
    if dict(portfolio_scope) != expected:
        raise ValueError("controlled private-page research portfolio_scope drifted")
    return document, cycle, page


def resolve_controlled_private_page_authority_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> ControlledPrivatePageAuthorityV1 | None:
    """Return the page grant only after validating the complete outer scope.

    Valid legacy one-shot and cycle scopes return ``None``.  A malformed scope
    never degrades into legacy behavior.
    """

    has_public_web_authority = isinstance(portfolio_scope, Mapping) and (
        PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1 in portfolio_scope
    )
    if has_public_web_authority:
        resolve_public_web_source_fetch_authority_v1(portfolio_scope)
    resolved_scope = (
        _scope_without_public_web_authority(portfolio_scope)
        if has_public_web_authority
        else portfolio_scope
    )
    if isinstance(resolved_scope, Mapping) and (
        CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 in resolved_scope
    ):
        _document, _cycle, page = validate_live_research_controlled_private_page_scope_v1(
            resolved_scope
        )
        return page
    resolve_live_research_official_authorities_v1(resolved_scope)
    return None


def assert_controlled_private_page_mandate_limits_v1(
    authority: ControlledPrivatePageAuthorityV1,
    *,
    allowed_regions: object,
    allowed_account_types: object,
    allowed_channels: object,
    daily_delivery_limit: object,
    total_budget: object,
    max_followups: object,
    allowed_claim_policy: object,
    allow_auto_create_experiment: object,
    allow_auto_promote: object,
    max_active_experiments: object,
    max_active_programs: object,
    experiment_budget_cap: object,
    program_budget_cap: object,
) -> None:
    """Bind legacy Mandate storage fields to private-page-only semantics.

    Internal page quotas live only in the nested authority.  Conventional
    delivery/Experiment/Campaign fields, including ``GrowthMandate.total_budget``,
    remain exact zero, so a private page case can never be adopted by the send
    graph.
    """

    try:
        normalized_total = Decimal(total_budget)
        normalized_experiment_cap = Decimal(experiment_budget_cap)
        normalized_program_cap = Decimal(program_budget_cap)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("controlled private-page monetary limits are invalid") from exc
    if any(
        not value.is_finite()
        for value in (normalized_total, normalized_experiment_cap, normalized_program_cap)
    ):
        raise ValueError("controlled private-page monetary limits are invalid")
    if (
        allowed_regions != list(authority.allowed_regions)
        or allowed_account_types != list(authority.allowed_account_types)
        or allowed_channels != []
        or daily_delivery_limit != 0
        or normalized_total != Decimal("0")
        or max_followups != 0
        or not isinstance(allowed_claim_policy, Mapping)
        or dict(allowed_claim_policy) != {"approved_claims_only": True}
        or allow_auto_create_experiment is not False
        or allow_auto_promote is not False
        or max_active_experiments != 0
        or max_active_programs != 0
        or normalized_experiment_cap != Decimal("0")
        or normalized_program_cap != Decimal("0")
    ):
        raise ValueError("Mandate limits drifted from controlled private-page authority")


def resolve_live_research_official_authorities_v1(
    portfolio_scope: Mapping[str, Any] | object,
) -> tuple[
    OfficialPublicDocumentFetchAuthorityV1,
    LiveOfficialResearchCycleAuthorityV1 | None,
]:
    """Resolve a closed legacy one-shot scope or the additive cycle scope.

    ``None`` is intentionally returned for a valid v1 scope.  That preserves
    old Mandates and replay histories while giving schedulers an unambiguous
    fail-closed signal: automatic next-round materialization requires a
    non-null cycle authority.
    """

    has_public_web_authority = isinstance(portfolio_scope, Mapping) and (
        PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1 in portfolio_scope
    )
    if has_public_web_authority:
        resolve_public_web_source_fetch_authority_v1(portfolio_scope)
    resolved_scope = (
        _scope_without_public_web_authority(portfolio_scope)
        if has_public_web_authority
        else portfolio_scope
    )
    if isinstance(resolved_scope, Mapping) and (
        CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 in resolved_scope
    ):
        document, cycle, _page = validate_live_research_controlled_private_page_scope_v1(
            resolved_scope
        )
        return document, cycle
    if isinstance(resolved_scope, Mapping) and (
        OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1 in resolved_scope
    ):
        return validate_live_research_official_cycle_scope_v1(resolved_scope)
    return validate_live_research_official_document_scope_v1(resolved_scope), None


def assert_official_public_document_fetch_request_v1(
    authority: OfficialPublicDocumentFetchAuthorityV1,
    *,
    authority_hash: ContentHash,
    host: str,
    purpose: str,
    fetch_count: int,
) -> None:
    """Fail closed when a planned or observed fetch count exceeds its Mandate root.

    A completed Search may legitimately observe zero PDF attempts when discovery
    returns no targets.  Execution request DTOs independently require a positive
    planned limit, while this authority check treats zero as zero consumption.
    """

    if (
        authority.content_hash != authority_hash
        or host not in authority.allowed_hosts
        or purpose != authority.purpose
        or not 0 <= fetch_count <= authority.max_fetches_per_search
    ):
        raise ValueError("official public document fetch request exceeds its Mandate authority")


def assert_live_official_research_cycle_consumption_v1(
    authority: LiveOfficialResearchCycleAuthorityV1,
    *,
    authority_hash: ContentHash,
    round_count: int,
    search_call_count: int,
    document_count: int,
    official_pdf_fetch_count: int,
    issuer_verification_count: int,
    source_verifier_model_request_count: int,
) -> None:
    """Fail closed for either a planned or observed aggregate consumption."""

    counts = (
        round_count,
        search_call_count,
        document_count,
        official_pdf_fetch_count,
        issuer_verification_count,
        source_verifier_model_request_count,
    )
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in counts):
        raise ValueError("official research cycle consumption must contain non-negative integers")
    if (
        authority.content_hash != authority_hash
        or round_count > authority.max_rounds
        or search_call_count > authority.max_search_calls_total
        or document_count > authority.max_documents_total
        or official_pdf_fetch_count > authority.max_official_pdf_fetches_total
        or issuer_verification_count > authority.max_issuer_verifications_total
        or source_verifier_model_request_count > authority.max_source_verifier_model_requests_total
    ):
        raise ValueError("official research cycle consumption exceeds its Mandate authority")


__all__ = [
    "CONTROLLED_PRIVATE_PAGE_AUTHORITY_CLASS_V1",
    "CONTROLLED_PRIVATE_PAGE_DEFAULT_MAX_PAGES_V1",
    "CONTROLLED_PRIVATE_PAGE_MIN_INTERNAL_BUDGET_MICROS_V1",
    "CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1",
    "CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1",
    "CONTROLLED_PRIVATE_PAGE_SCHEMA_V1",
    "CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1",
    "CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1",
    "OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1",
    "OFFICIAL_PUBLIC_DOCUMENT_FETCH_MAX_FETCHES_V1",
    "OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1",
    "OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCHEMA_V1",
    "OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1",
    "OFFICIAL_RESEARCH_CYCLE_MAX_DOCUMENTS_V1",
    "OFFICIAL_RESEARCH_CYCLE_MAX_ISSUER_VERIFICATIONS_V1",
    "OFFICIAL_RESEARCH_CYCLE_MAX_PDF_FETCHES_V1",
    "OFFICIAL_RESEARCH_CYCLE_MAX_ROUNDS_V1",
    "OFFICIAL_RESEARCH_CYCLE_MAX_SEARCH_CALLS_V1",
    "OFFICIAL_RESEARCH_CYCLE_MAX_SOURCE_VERIFIER_MODEL_REQUESTS_V1",
    "OFFICIAL_RESEARCH_CYCLE_SCHEMA_V1",
    "OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1",
    "PUBLIC_WEB_SOURCE_FETCH_SCHEMA_V1",
    "PUBLIC_WEB_SOURCE_FETCH_SCOPE_KEY_V1",
    "LiveOfficialResearchCycleAuthorityV1",
    "ControlledPrivatePageAuthorityV1",
    "OfficialPublicDocumentFetchAuthorityV1",
    "PublicWebSourceFetchAuthorityV1",
    "assert_controlled_private_page_mandate_limits_v1",
    "assert_live_official_research_cycle_consumption_v1",
    "assert_official_public_document_fetch_request_v1",
    "build_live_official_research_cycle_authority_v1",
    "build_controlled_private_page_authority_v1",
    "build_live_research_controlled_private_page_scope_v1",
    "build_live_research_official_cycle_scope_v1",
    "build_live_research_official_document_scope_v1",
    "build_official_public_document_fetch_authority_v1",
    "official_public_document_fetch_authority_from_scope_v1",
    "official_research_cycle_authority_from_scope_v1",
    "public_web_source_fetch_authority_from_scope_v1",
    "controlled_private_page_authority_from_scope_v1",
    "resolve_controlled_private_page_authority_v1",
    "resolve_live_research_official_authorities_v1",
    "resolve_public_web_source_fetch_authority_v1",
    "validate_live_research_official_cycle_scope_v1",
    "validate_live_research_official_document_scope_v1",
    "validate_live_research_controlled_private_page_scope_v1",
]
