from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictStr,
    field_validator,
)

from .models import EpistemicType, EvidenceScope

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]
ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class StrictJourneyDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class EvidenceObjectInputV1(StrictJourneyDTO):
    schema_version: Literal["showra.growth.evidence-object-input.v1"] = (
        "showra.growth.evidence-object-input.v1"
    )
    evidence_ref: NonEmptyText
    scope: EvidenceScope
    source_type: NonEmptyText
    source_tier: NonEmptyText
    provider_name: NonEmptyText
    provider_version: NonEmptyText
    source_url: NonEmptyText
    canonical_url: NonEmptyText
    external_source_id: StrictStr = ""
    fetched_at: AwareDatetime
    published_at: AwareDatetime | None = None
    observed_at: AwareDatetime | None = None
    content_hash: ContentHash
    locator: StrictStr = ""
    excerpt: StrictStr = Field(default="", max_length=5000)
    legal_basis: NonEmptyText
    license_ref: StrictStr = ""
    retention_policy: NonEmptyText
    language: StrictStr = ""
    country: StrictStr = ""
    subject_entity_ref: NonEmptyText
    predicate: NonEmptyText
    object_value: dict[str, Any]
    epistemic_type: EpistemicType
    confidence: StrictFloat = Field(ge=0, le=1)
    valid_until: AwareDatetime | None = None
    contradiction_refs: tuple[NonEmptyText, ...] = ()
    extraction_model_version: StrictStr = ""
    extraction_prompt_version: StrictStr = ""

    @field_validator("contradiction_refs")
    @classmethod
    def unique_contradictions(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("contradiction_refs must be unique")
        return tuple(sorted(values))


class JourneyAccountInputV1(StrictJourneyDTO):
    schema_version: Literal["showra.growth.journey-account-input.v1"] = (
        "showra.growth.journey-account-input.v1"
    )
    normalized_account_key: NonEmptyText
    legal_entity_key: StrictStr = ""
    legal_name: NonEmptyText
    geographic_region: NonEmptyText
    account_type: NonEmptyText
    downstream_industry: NonEmptyText
    website: StrictStr = ""
    provider_result_ref: NonEmptyText
    provider_version: NonEmptyText
    discovered_at: AwareDatetime
    source_labels: tuple[NonEmptyText, ...] = ()

    @field_validator("source_labels")
    @classmethod
    def canonical_labels(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("source_labels must be unique")
        return tuple(sorted(values))

    def account_profile(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
