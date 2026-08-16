"""Strict, SDK-neutral contracts for Growth provider adapters.

The contracts in this module are deliberately pure Python/Pydantic.  They do
not import Django, Temporal, PydanticAI, or a provider SDK, which keeps mode and
side-effect admission in the application layer instead of leaking an SDK type
into the domain boundary.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Protocol, runtime_checkable

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

Identifier = Annotated[
    StrictStr,
    Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
NonEmptyText = Annotated[StrictStr, Field(min_length=1, max_length=4000)]
ReasonCode = Annotated[
    StrictStr,
    Field(min_length=1, max_length=80, pattern=r"^[A-Z][A-Z0-9_]*$"),
]
ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
EmailAddress = Annotated[
    StrictStr,
    Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]
JsonObject = dict[StrictStr, JsonValue]


class StrictProviderDTO(BaseModel):
    """Base contract: no coercion, no undeclared fields, and no mutation."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        str_strip_whitespace=True,
        validate_default=True,
    )


def _canonical_json_default(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    raise TypeError(f"value of type {type(value).__name__} is not JSON serializable")


def canonical_sha256(value: BaseModel | object) -> str:
    """Return a stable content hash for a DTO or JSON object."""

    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_canonical_json_default,
    ).encode()
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _unique(values: tuple[str, ...], *, field_name: str) -> tuple[str, ...]:
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} must contain unique values")
    return values


class ExecutionMode(StrEnum):
    DRY_RUN = "DRY_RUN"
    SANDBOX = "SANDBOX"
    LIVE = "LIVE"


class ProviderKind(StrEnum):
    SEARCH = "SEARCH"
    SOURCE_FETCH = "SOURCE_FETCH"
    CHANNEL = "CHANNEL"
    SHOWRA_PAGE = "SHOWRA_PAGE"
    EVENT = "EVENT"


class DataAuthorizationBasis(StrEnum):
    PUBLIC_CORPORATE = "PUBLIC_CORPORATE"
    AUTHORIZED_COMMERCIAL = "AUTHORIZED_COMMERCIAL"
    SIMULATION_FIXTURE = "SIMULATION_FIXTURE"


class DeliveryCapability(StrEnum):
    NONE = "NONE"
    SIMULATION_LEDGER = "SIMULATION_LEDGER"
    SANDBOX_ALLOWLIST = "SANDBOX_ALLOWLIST"
    LIVE_SEND = "LIVE_SEND"


class EndpointType(StrEnum):
    CORPORATE_EMAIL = "CORPORATE_EMAIL"


class EndpointStatus(StrEnum):
    DISCOVERED = "DISCOVERED"
    VALID = "VALID"
    INVALID = "INVALID"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


class PageStatus(StrEnum):
    GENERATED = "GENERATED"
    VALIDATING = "VALIDATING"
    READY = "READY"
    BLOCKED = "BLOCKED"
    DISABLED = "DISABLED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"


class PageCtaIntent(StrEnum):
    TECHNICAL_REQUIREMENTS = "TECHNICAL_REQUIREMENTS"
    DRAWING_REVIEW = "DRAWING_REVIEW"
    SAMPLE_REQUEST = "SAMPLE_REQUEST"


class DeliveryStatusCode(StrEnum):
    SUBMITTED = "SUBMITTED"
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class ProviderEventType(StrEnum):
    PAGE_OPENED = "PAGE_OPENED"
    PRODUCT_VIEWED = "PRODUCT_VIEWED"
    SPEC_VIEWED = "SPEC_VIEWED"
    EVIDENCE_VIEWED = "EVIDENCE_VIEWED"
    CTA_CLICKED = "CTA_CLICKED"
    SAMPLE_REQUESTED = "SAMPLE_REQUESTED"
    INQUIRY_SUBMITTED = "INQUIRY_SUBMITTED"
    PAGE_EXPIRED = "PAGE_EXPIRED"
    DELIVERY_CONFIRMED = "DELIVERY_CONFIRMED"
    # Additive enum members preserve decoding of every ProviderEvent already
    # stored in Temporal history; new bounce events are admitted only by the
    # explicitly versioned v2 mappings at the application boundary.
    DELIVERY_BOUNCED = "DELIVERY_BOUNCED"
    REPLY_RECEIVED = "REPLY_RECEIVED"
    REJECTION_RECEIVED = "REJECTION_RECEIVED"
    UNSUBSCRIBE_RECEIVED = "UNSUBSCRIBE_RECEIVED"
    COMPLAINT_RECEIVED = "COMPLAINT_RECEIVED"


class ProviderDescriptor(StrictProviderDTO):
    provider_id: Identifier
    provider_version: Identifier
    provider_kind: ProviderKind
    supported_modes: tuple[ExecutionMode, ...] = Field(min_length=1, max_length=3)
    simulation: StrictBool
    network_access: StrictBool
    customer_side_effects: StrictBool

    @field_validator("supported_modes")
    @classmethod
    def unique_modes(cls, values: tuple[ExecutionMode, ...]) -> tuple[ExecutionMode, ...]:
        if len(values) != len(set(values)):
            raise ValueError("supported_modes must contain unique values")
        return values


class SearchCapabilities(StrictProviderDTO):
    descriptor: ProviderDescriptor
    authorization_bases: tuple[DataAuthorizationBasis, ...] = Field(min_length=1)
    regions: tuple[Identifier, ...] = Field(min_length=1)
    languages: tuple[Identifier, ...] = Field(min_length=1)
    supports_fetch: Literal[True] = True
    max_page_size: StrictInt = Field(ge=1, le=100)
    retention_days: StrictInt = Field(ge=0, le=3650)

    @model_validator(mode="after")
    def valid_search_descriptor(self) -> SearchCapabilities:
        if self.descriptor.provider_kind is not ProviderKind.SEARCH:
            raise ValueError("search capabilities require a SEARCH descriptor")
        for field_name in ("regions", "languages"):
            _unique(getattr(self, field_name), field_name=field_name)
        if len(self.authorization_bases) != len(set(self.authorization_bases)):
            raise ValueError("authorization_bases must contain unique values")
        return self


class ChannelCapabilities(StrictProviderDTO):
    descriptor: ProviderDescriptor
    delivery_capability: DeliveryCapability
    official_or_authorized_interface: StrictBool
    requires_human_login: StrictBool
    requires_captcha: StrictBool
    supports_delivery_status: StrictBool
    supports_reply: StrictBool
    supports_unsubscribe: StrictBool
    daily_limit: StrictInt = Field(ge=0)
    regions: tuple[Identifier, ...] = Field(min_length=1)
    fee_micros_per_send: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def valid_channel_descriptor(self) -> ChannelCapabilities:
        if self.descriptor.provider_kind is not ProviderKind.CHANNEL:
            raise ValueError("channel capabilities require a CHANNEL descriptor")
        _unique(self.regions, field_name="regions")
        if self.delivery_capability is DeliveryCapability.NONE and self.daily_limit != 0:
            raise ValueError("a channel without send capability must have daily_limit=0")
        return self


class PageCapabilities(StrictProviderDTO):
    descriptor: ProviderDescriptor
    supports_create: Literal[True] = True
    supports_validate: Literal[True] = True
    supports_disable: Literal[True] = True
    supports_webhook: StrictBool
    supports_public_publish: StrictBool
    supports_controlled_preview: StrictBool
    templates: tuple[Identifier, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def valid_page_descriptor(self) -> PageCapabilities:
        if self.descriptor.provider_kind is not ProviderKind.SHOWRA_PAGE:
            raise ValueError("page capabilities require a SHOWRA_PAGE descriptor")
        _unique(self.templates, field_name="templates")
        return self


class EventCapabilities(StrictProviderDTO):
    descriptor: ProviderDescriptor
    event_types: tuple[ProviderEventType, ...] = Field(min_length=1)
    supports_cursor_poll: Literal[True] = True
    supports_replay: Literal[True] = True
    deterministic: StrictBool
    max_page_size: StrictInt = Field(ge=1, le=100)

    @model_validator(mode="after")
    def valid_event_descriptor(self) -> EventCapabilities:
        if self.descriptor.provider_kind is not ProviderKind.EVENT:
            raise ValueError("event capabilities require an EVENT descriptor")
        if len(self.event_types) != len(set(self.event_types)):
            raise ValueError("event_types must contain unique values")
        return self


class AccountSearchQuery(StrictProviderDTO):
    query_id: Identifier
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    geographic_region: Identifier
    target_account_type: NonEmptyText
    downstream_industry: NonEmptyText
    keywords: tuple[NonEmptyText, ...] = Field(min_length=1, max_length=12)
    limit: StrictInt = Field(ge=1, le=100)
    cursor: Identifier | None = None

    @model_validator(mode="after")
    def mode_matches_scenario(self) -> AccountSearchQuery:
        if self.execution_mode is ExecutionMode.LIVE and self.scenario_id is not None:
            raise ValueError("LIVE search queries cannot carry a scenario_id")
        if self.execution_mode is not ExecutionMode.LIVE and self.scenario_id is None:
            raise ValueError("simulated/test search queries require scenario_id")
        _unique(self.keywords, field_name="keywords")
        return self


class SourceRef(StrictProviderDTO):
    source_ref: Identifier
    source_uri: NonEmptyText
    authorization_basis: DataAuthorizationBasis
    captured_at: AwareDatetime
    content_hash: ContentHash


class AccountSearchResult(StrictProviderDTO):
    result_ref: Identifier
    account_key: Identifier
    legal_name: NonEmptyText
    geographic_region: Identifier
    downstream_industry: NonEmptyText
    account_type: NonEmptyText
    website: NonEmptyText
    source_refs: tuple[SourceRef, ...] = Field(min_length=1, max_length=8)
    simulation: StrictBool

    @field_validator("source_refs")
    @classmethod
    def unique_source_refs(cls, values: tuple[SourceRef, ...]) -> tuple[SourceRef, ...]:
        refs = tuple(item.source_ref for item in values)
        _unique(refs, field_name="source_refs")
        return values


class SearchResultPage(StrictProviderDTO):
    query_id: Identifier
    provider_id: Identifier
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    results: tuple[AccountSearchResult, ...]
    next_cursor: Identifier | None
    result_set_hash: ContentHash

    @model_validator(mode="after")
    def unique_accounts(self) -> SearchResultPage:
        account_keys = tuple(item.account_key for item in self.results)
        _unique(account_keys, field_name="account results")
        return self


class SourceDocument(StrictProviderDTO):
    source_ref: Identifier
    media_type: Literal["text/plain", "application/json"]
    content: NonEmptyText
    content_hash: ContentHash
    authorization_basis: DataAuthorizationBasis
    simulation: StrictBool


class TargetAccount(StrictProviderDTO):
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    account_key: Identifier
    legal_name: NonEmptyText
    geographic_region: Identifier
    account_type: NonEmptyText
    evidence_refs: tuple[Identifier, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def valid_target_account(self) -> TargetAccount:
        if self.execution_mode is ExecutionMode.LIVE and self.scenario_id is not None:
            raise ValueError("LIVE target accounts cannot carry scenario_id")
        if self.execution_mode is not ExecutionMode.LIVE and self.scenario_id is None:
            raise ValueError("simulated/test target accounts require scenario_id")
        _unique(self.evidence_refs, field_name="evidence_refs")
        return self


class ChannelEndpoint(StrictProviderDTO):
    endpoint_id: Identifier
    provider_id: Identifier
    account_key: Identifier
    endpoint_type: EndpointType
    normalized_endpoint: EmailAddress
    source_ref: Identifier
    authorization_basis: DataAuthorizationBasis
    status: EndpointStatus
    simulation: StrictBool
    content_hash: ContentHash


class ChannelValidationResult(StrictProviderDTO):
    endpoint_id: Identifier
    provider_id: Identifier
    status: EndpointStatus
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    validated_at: AwareDatetime
    valid_until: AwareDatetime | None
    content_hash: ContentHash


class JourneyDeliveryContext(StrictProviderDTO):
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    organization_id: Identifier
    journey_id: Identifier
    campaign_id: Identifier
    channel_endpoint_id: Identifier
    runtime_binding_id: Identifier
    activation_epoch: StrictInt = Field(ge=1)
    binding_generation: StrictInt = Field(ge=1)
    logical_operation_id: Identifier
    action_version: StrictInt = Field(ge=1)
    idempotency_key: Identifier
    # Optional-with-default preserves decoding of already-persisted v1 Temporal
    # payloads.  New DRY_RUN preparation always supplies the Scenario offset.
    business_offset_seconds: StrictInt = Field(default=0, ge=0)

    @model_validator(mode="after")
    def valid_delivery_context(self) -> JourneyDeliveryContext:
        if self.execution_mode is ExecutionMode.LIVE and self.scenario_id is not None:
            raise ValueError("LIVE delivery contexts cannot carry scenario_id")
        if self.execution_mode is not ExecutionMode.LIVE and self.scenario_id is None:
            raise ValueError("simulated/test delivery contexts require scenario_id")
        return self


class DeliveryContent(StrictProviderDTO):
    page_version_id: Identifier
    page_content_hash: ContentHash
    message_version_id: Identifier
    message_content_hash: ContentHash
    approved_claim_refs: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    sender_identity_ref: Identifier
    unsubscribe_supported: Literal[True] = True

    @field_validator("approved_claim_refs")
    @classmethod
    def unique_claims(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique(values, field_name="approved_claim_refs")


class PreparedDelivery(StrictProviderDTO):
    prepared_delivery_id: Identifier
    provider_id: Identifier
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    organization_id: Identifier
    journey_id: Identifier
    endpoint_id: Identifier
    logical_operation_id: Identifier
    action_version: StrictInt = Field(ge=1)
    idempotency_key: Identifier
    business_offset_seconds: StrictInt = Field(default=0, ge=0)
    authorization_fence: ContentHash
    content_hash: ContentHash
    simulation: StrictBool


class DeliveryResult(StrictProviderDTO):
    delivery_id: Identifier
    provider_id: Identifier
    prepared_delivery_id: Identifier
    provider_receipt_ref: Identifier
    status: DeliveryStatusCode
    accepted_at: AwareDatetime
    simulation: StrictBool
    customer_side_effect_count: StrictInt = Field(ge=0, le=1)
    content_hash: ContentHash


class DeliveryStatusResult(StrictProviderDTO):
    delivery_id: Identifier
    provider_id: Identifier
    status: DeliveryStatusCode
    checked_at: AwareDatetime
    simulation: StrictBool
    content_hash: ContentHash


class ChannelWebhookEnvelope(StrictProviderDTO):
    """Frozen v1 Channel webhook contract kept for historical payloads."""

    event_id: Identifier
    provider_id: Identifier
    delivery_id: Identifier
    event_type: Literal[
        ProviderEventType.DELIVERY_CONFIRMED,
        ProviderEventType.REPLY_RECEIVED,
        ProviderEventType.REJECTION_RECEIVED,
        ProviderEventType.UNSUBSCRIBE_RECEIVED,
        ProviderEventType.COMPLAINT_RECEIVED,
    ]
    occurred_at: AwareDatetime
    payload: JsonObject
    payload_hash: ContentHash


ChannelWebhookEnvelopeV1 = ChannelWebhookEnvelope
CHANNEL_WEBHOOK_SCHEMA_VERSION_V1 = "channel-webhook-v1"


class ChannelWebhookEnvelopeV2(StrictProviderDTO):
    """Additive v2 Channel webhook contract with hard-bounce delivery events."""

    event_id: Identifier
    provider_id: Identifier
    delivery_id: Identifier
    event_type: Literal[
        ProviderEventType.DELIVERY_CONFIRMED,
        ProviderEventType.DELIVERY_BOUNCED,
        ProviderEventType.REPLY_RECEIVED,
        ProviderEventType.REJECTION_RECEIVED,
        ProviderEventType.UNSUBSCRIBE_RECEIVED,
        ProviderEventType.COMPLAINT_RECEIVED,
    ]
    occurred_at: AwareDatetime
    payload: JsonObject
    payload_hash: ContentHash


CHANNEL_WEBHOOK_SCHEMA_VERSION_V2 = "channel-webhook-v2"


class ChannelEvent(StrictProviderDTO):
    event_id: Identifier
    provider_id: Identifier
    delivery_id: Identifier
    event_type: ProviderEventType
    occurred_at: AwareDatetime
    payload: JsonObject
    simulation: StrictBool
    content_hash: ContentHash


class PageModule(StrictProviderDTO):
    module_key: Identifier
    heading: NonEmptyText
    body: NonEmptyText
    evidence_refs: tuple[Identifier, ...] = Field(max_length=16)

    @field_validator("evidence_refs")
    @classmethod
    def unique_evidence(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique(values, field_name="evidence_refs")


class PageCreateRequest(StrictProviderDTO):
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    organization_id: Identifier
    journey_id: Identifier
    campaign_id: Identifier
    product_snapshot_id: Identifier
    template_version: Identifier
    approved_claim_refs: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    modules: tuple[PageModule, ...] = Field(min_length=1, max_length=16)
    logical_operation_id: Identifier
    action_version: StrictInt = Field(ge=1)
    idempotency_key: Identifier
    recipient_name: StrictStr = Field(min_length=1, max_length=255)
    recipient_label: StrictStr = Field(default="", max_length=255)
    language: Literal["zh-CN", "en"] = "zh-CN"
    cta_intent: PageCtaIntent | None = None
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def valid_page_request(self) -> PageCreateRequest:
        if self.execution_mode is ExecutionMode.LIVE and self.scenario_id is not None:
            raise ValueError("LIVE page requests cannot carry scenario_id")
        if self.execution_mode is not ExecutionMode.LIVE and self.scenario_id is None:
            raise ValueError("simulated/test page requests require scenario_id")
        _unique(self.approved_claim_refs, field_name="approved_claim_refs")
        module_keys = tuple(item.module_key for item in self.modules)
        _unique(module_keys, field_name="page module keys")
        return self


class ControlledPrivatePageCreateRequestV1(StrictProviderDTO):
    """Versioned Catalog request for a page-case subject, never a Journey.

    The explicit subject type prevents a six-gate research account from being
    represented as a send-capable Campaign/Journey.  This DTO carries no
    channel, message, delivery, or buyer-label authority.
    """

    contract_version: Literal["2.0"] = "2.0"
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    organization_id: Identifier
    subject_type: Literal["CONTROLLED_PRIVATE_PAGE_CASE"] = "CONTROLLED_PRIVATE_PAGE_CASE"
    subject_id: Identifier
    subject_version: StrictInt = Field(ge=1)
    subject_content_hash: ContentHash
    authority_ref: Identifier
    authority_hash: ContentHash
    study_ref: Identifier
    study_research_scope_hash: ContentHash
    qualification_supplement_ref: Identifier
    qualification_supplement_hash: ContentHash
    content_plan_artifact_ref: Identifier
    content_plan_artifact_hash: ContentHash
    content_plan_application_ref: Identifier
    content_plan_application_hash: ContentHash
    admission_class: Literal["RESEARCH_REVIEW", "EVIDENCE_REVIEW"] = "RESEARCH_REVIEW"
    unknown_gate_codes: tuple[
        Literal["ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"], ...
    ] = ("APPLICATION_TECHNICAL_FIT",)
    review_intent: Literal["DRAWING_REVIEW"] = "DRAWING_REVIEW"
    application_fit_gate_outcome: Literal["UNKNOWN"] = "UNKNOWN"
    product_snapshot_id: Identifier
    template_version: Identifier
    approved_claim_refs: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    modules: tuple[PageModule, ...] = Field(min_length=1, max_length=16)
    logical_operation_id: Identifier
    action_version: StrictInt = Field(ge=1)
    idempotency_key: Identifier
    recipient_name: StrictStr = Field(min_length=1, max_length=255)
    recipient_label: StrictStr = Field(default="", max_length=255)
    language: Literal["zh-CN", "en"] = "zh-CN"
    public_access: Literal[False] = False
    delivery_authorization: Literal["NONE"] = "NONE"
    buyer_label_authorization: Literal["NONE"] = "NONE"
    customer_side_effects: Literal[False] = False
    interaction_authorization: Literal["NONE"] = "NONE"
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def valid_controlled_private_page_request(
        self,
    ) -> ControlledPrivatePageCreateRequestV1:
        _unique(self.approved_claim_refs, field_name="approved_claim_refs")
        if self.approved_claim_refs != tuple(sorted(self.approved_claim_refs)):
            raise ValueError("approved_claim_refs must be sorted")
        _unique(tuple(item.module_key for item in self.modules), field_name="page module keys")
        if self.recipient_label != "":
            raise ValueError("controlled private pages cannot carry a recipient/buyer label")
        expected_unknowns = (
            ("APPLICATION_TECHNICAL_FIT",)
            if self.admission_class == "RESEARCH_REVIEW"
            else ("ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION")
        )
        if self.unknown_gate_codes != expected_unknowns:
            raise ValueError("unknown_gate_codes do not match admission_class")
        return self


class PageVersionResult(StrictProviderDTO):
    page_version_id: Identifier
    provider_id: Identifier
    journey_id: Identifier
    status: PageStatus
    template_version: Identifier
    content_hash: ContentHash
    public_access: Literal[False] = False
    controlled_preview_ref: NonEmptyText
    simulation: StrictBool
    created_at: AwareDatetime


class ProductCatalogCreateRequest(StrictProviderDTO):
    """One Catalog-native multi-product 产品图册 request (zero send)."""

    execution_mode: ExecutionMode
    organization_id: Identifier
    journey_id: Identifier
    campaign_id: Identifier
    recipient_name: StrictStr = Field(min_length=1, max_length=255)
    recipient_label: StrictStr = Field(default="", max_length=255)
    product_snapshot_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=60)
    title_hint: StrictStr = Field(default="", max_length=255)
    language: Literal["zh-CN", "en"] = "zh-CN"
    expires_at: AwareDatetime | None = None
    idempotency_key: Identifier

    @model_validator(mode="after")
    def valid_product_catalog_request(self) -> ProductCatalogCreateRequest:
        _unique(self.product_snapshot_ids, field_name="product_snapshot_ids")
        return self


class ProductCatalogVersionResult(StrictProviderDTO):
    page_version_id: Identifier
    provider_id: Identifier
    journey_id: Identifier
    status: PageStatus
    template_version: Identifier
    content_hash: ContentHash
    public_access: Literal[False] = False
    controlled_preview_ref: NonEmptyText
    simulation: StrictBool
    created_at: AwareDatetime
    catalog_organization_id: Identifier
    execution_mode: ExecutionMode
    product_count: StrictInt = Field(ge=1)


class ControlledPrivatePageVersionResultV1(StrictProviderDTO):
    page_version_id: Identifier
    provider_id: Identifier
    subject_type: Literal["CONTROLLED_PRIVATE_PAGE_CASE"] = "CONTROLLED_PRIVATE_PAGE_CASE"
    subject_id: Identifier
    subject_version: StrictInt = Field(ge=1)
    subject_content_hash: ContentHash
    authority_hash: ContentHash
    study_research_scope_hash: ContentHash
    qualification_supplement_hash: ContentHash
    content_plan_artifact_ref: Identifier
    content_plan_artifact_hash: ContentHash
    content_plan_application_ref: Identifier
    content_plan_application_hash: ContentHash
    admission_class: Literal["RESEARCH_REVIEW", "EVIDENCE_REVIEW"]
    unknown_gate_codes: tuple[
        Literal["ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"], ...
    ]
    review_intent: Literal["DRAWING_REVIEW"]
    application_fit_gate_outcome: Literal["UNKNOWN"]
    status: PageStatus
    template_version: Identifier
    content_hash: ContentHash
    public_access: Literal[False] = False
    controlled_preview_ref: NonEmptyText
    delivery_authorization: Literal["NONE"] = "NONE"
    buyer_label_authorization: Literal["NONE"] = "NONE"
    customer_side_effects: Literal[False] = False
    interaction_authorization: Literal["NONE"] = "NONE"
    simulation: Literal[False] = False
    created_at: AwareDatetime

    @model_validator(mode="after")
    def valid_unknown_gate_codes(self) -> ControlledPrivatePageVersionResultV1:
        expected_unknowns = (
            ("APPLICATION_TECHNICAL_FIT",)
            if self.admission_class == "RESEARCH_REVIEW"
            else ("ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION")
        )
        if self.unknown_gate_codes != expected_unknowns:
            raise ValueError("unknown_gate_codes do not match admission_class")
        return self


class PublishedPage(StrictProviderDTO):
    page_version_id: Identifier
    provider_id: Identifier
    status: PageStatus
    controlled_preview_ref: NonEmptyText
    public_access: Literal[False] = False
    published_at: AwareDatetime
    simulation: StrictBool
    content_hash: ContentHash


class PageValidationResult(StrictProviderDTO):
    page_version_id: Identifier
    provider_id: Identifier
    status: PageStatus
    reachable: StrictBool
    public_access: Literal[False] = False
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    validated_at: AwareDatetime
    content_hash: ContentHash


class PageWebhookEnvelope(StrictProviderDTO):
    event_id: Identifier
    provider_id: Identifier
    page_version_id: Identifier
    event_type: Literal[
        ProviderEventType.PAGE_OPENED,
        ProviderEventType.PRODUCT_VIEWED,
        ProviderEventType.SPEC_VIEWED,
        ProviderEventType.EVIDENCE_VIEWED,
        ProviderEventType.CTA_CLICKED,
        ProviderEventType.SAMPLE_REQUESTED,
        ProviderEventType.INQUIRY_SUBMITTED,
        ProviderEventType.PAGE_EXPIRED,
    ]
    occurred_at: AwareDatetime
    payload: JsonObject
    payload_hash: ContentHash


class PageEvent(StrictProviderDTO):
    event_id: Identifier
    provider_id: Identifier
    page_version_id: Identifier
    event_type: ProviderEventType
    occurred_at: AwareDatetime
    payload: JsonObject
    simulation: StrictBool
    content_hash: ContentHash


class ProviderEvent(StrictProviderDTO):
    event_id: Identifier
    sequence: StrictInt = Field(ge=1)
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    account_key: Identifier
    journey_ref: Identifier
    event_type: ProviderEventType
    business_offset_seconds: StrictInt = Field(ge=0)
    occurred_at: AwareDatetime
    payload: JsonObject
    simulation: StrictBool
    content_hash: ContentHash

    @model_validator(mode="after")
    def event_mode_matches_scenario(self) -> ProviderEvent:
        if self.execution_mode is ExecutionMode.LIVE:
            if self.scenario_id is not None or self.simulation:
                raise ValueError("LIVE events cannot carry a scenario or simulation marker")
        elif self.scenario_id is None:
            raise ValueError("DRY_RUN/SANDBOX events require a scenario_id")
        return self


PROVIDER_EVENT_SCHEMA_VERSION_V1 = "provider-event-v1"
PROVIDER_EVENT_SCHEMA_VERSION_V2 = "provider-event-v2"


class EventPollRequest(StrictProviderDTO):
    execution_mode: ExecutionMode = ExecutionMode.DRY_RUN
    scenario_id: Identifier | None
    through_business_offset_seconds: StrictInt = Field(ge=0)
    cursor: Identifier | None = None
    limit: StrictInt = Field(ge=1, le=100)

    @model_validator(mode="after")
    def poll_mode_matches_scenario(self) -> EventPollRequest:
        if self.execution_mode is ExecutionMode.LIVE and self.scenario_id is not None:
            raise ValueError("LIVE event polling cannot carry scenario_id")
        if self.execution_mode is not ExecutionMode.LIVE and self.scenario_id is None:
            raise ValueError("DRY_RUN/SANDBOX event polling requires scenario_id")
        return self


class EventReplayRequest(StrictProviderDTO):
    execution_mode: ExecutionMode = ExecutionMode.DRY_RUN
    scenario_id: Identifier | None
    event_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=100)

    @field_validator("event_ids")
    @classmethod
    def unique_event_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique(values, field_name="event_ids")

    @model_validator(mode="after")
    def replay_mode_matches_scenario(self) -> EventReplayRequest:
        if self.execution_mode is ExecutionMode.LIVE and self.scenario_id is not None:
            raise ValueError("LIVE event replay cannot carry scenario_id")
        if self.execution_mode is not ExecutionMode.LIVE and self.scenario_id is None:
            raise ValueError("DRY_RUN/SANDBOX event replay requires scenario_id")
        return self


class EventPage(StrictProviderDTO):
    provider_id: Identifier
    execution_mode: ExecutionMode
    scenario_id: Identifier | None
    events: tuple[ProviderEvent, ...]
    next_cursor: Identifier | None
    page_hash: ContentHash

    @model_validator(mode="after")
    def ordered_unique_events(self) -> EventPage:
        ids = tuple(item.event_id for item in self.events)
        _unique(ids, field_name="event IDs")
        sequences = tuple(item.sequence for item in self.events)
        if sequences != tuple(sorted(sequences)):
            raise ValueError("events must be ordered by sequence")
        if any(item.execution_mode is not self.execution_mode for item in self.events):
            raise ValueError("event page items must match page execution_mode")
        if any(item.scenario_id != self.scenario_id for item in self.events):
            raise ValueError("event page items must match page scenario_id")
        return self


class SimulationClockConfig(StrictProviderDTO):
    scenario_id: Identifier
    seed: StrictInt = Field(ge=0)
    origin: AwareDatetime
    wall_microseconds_per_business_second: StrictInt = Field(ge=0, le=1_000_000)


class ClockAtRequest(StrictProviderDTO):
    business_offset_seconds: StrictInt = Field(ge=0)


class ClockInstant(StrictProviderDTO):
    scenario_id: Identifier
    business_offset_seconds: StrictInt = Field(ge=0)
    simulated_at: AwareDatetime
    wall_delay_microseconds: StrictInt = Field(ge=0)


class DurationMapRequest(StrictProviderDTO):
    business_duration_seconds: StrictInt = Field(ge=0)


class MappedDuration(StrictProviderDTO):
    business_duration_seconds: StrictInt = Field(ge=0)
    wall_duration_microseconds: StrictInt = Field(ge=0)


@runtime_checkable
class SearchProvider(Protocol):
    def capabilities(self) -> SearchCapabilities: ...

    def search(self, query: AccountSearchQuery) -> SearchResultPage: ...

    def fetch(self, result: AccountSearchResult) -> SourceDocument: ...


@runtime_checkable
class ChannelProvider(Protocol):
    def capabilities(self) -> ChannelCapabilities: ...

    def discover(self, account: TargetAccount) -> tuple[ChannelEndpoint, ...]: ...

    def validate(self, endpoint: ChannelEndpoint) -> ChannelValidationResult: ...

    def prepare(
        self,
        journey: JourneyDeliveryContext,
        content: DeliveryContent,
    ) -> PreparedDelivery: ...

    def send(self, prepared: PreparedDelivery) -> DeliveryResult: ...

    def poll(self, delivery_id: str) -> DeliveryStatusResult: ...

    def handle_webhook(
        self,
        payload: ChannelWebhookEnvelope | ChannelWebhookEnvelopeV2,
    ) -> ChannelEvent: ...


@runtime_checkable
class ShowraPageProvider(Protocol):
    def capabilities(self) -> PageCapabilities: ...

    def create(self, request: PageCreateRequest) -> PageVersionResult: ...

    def publish(self, page_version_id: str) -> PublishedPage: ...

    def validate(self, page_version_id: str) -> PageValidationResult: ...

    def disable(self, page_version_id: str, reason: str) -> None: ...

    def handle_webhook(self, payload: PageWebhookEnvelope) -> PageEvent: ...


@runtime_checkable
class ControlledPrivatePageProvider(Protocol):
    def capabilities(self) -> PageCapabilities: ...

    def create_controlled_private_page(
        self,
        request: ControlledPrivatePageCreateRequestV1,
    ) -> ControlledPrivatePageVersionResultV1: ...

    def publish(self, page_version_id: str) -> PublishedPage: ...

    def validate(self, page_version_id: str) -> PageValidationResult: ...

    def disable(self, page_version_id: str, reason: str) -> None: ...


@runtime_checkable
class EventProvider(Protocol):
    def capabilities(self) -> EventCapabilities: ...

    def poll(self, request: EventPollRequest) -> EventPage: ...

    def replay(self, request: EventReplayRequest) -> EventPage: ...


@runtime_checkable
class SimulationClock(Protocol):
    def config(self) -> SimulationClockConfig: ...

    def now(self) -> ClockInstant: ...

    def at(self, request: ClockAtRequest) -> ClockInstant: ...

    def map_duration(self, request: DurationMapRequest) -> MappedDuration: ...


ProviderCapabilities = (
    SearchCapabilities | ChannelCapabilities | PageCapabilities | EventCapabilities
)


def aware_datetime(value: datetime) -> datetime:
    """Validate helper used by pure in-memory adapters."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value
