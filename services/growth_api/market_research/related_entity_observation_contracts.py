"""Pure contracts for deterministic related-entity observations.

The observation is a bounded semantic projection over one already committed
canonical source snapshot.  It never accepts a caller-supplied entity name:
the disclosed name is derived from exact character offsets and remains either
an explicit full legal name or an explicitly weaker disclosed name.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictInt, StrictStr

from providers.contracts import ContentHash, Identifier, StrictProviderDTO
from providers.live_source_fetch_contracts import SourceSpanPageStatusV2

RELATED_ENTITY_OBSERVATION_RESULT_VERSION_V1 = "showra.related-entity-observation-result.v1"


class RelatedEntityObservationResultV1(StrictProviderDTO):
    schema_version: Literal["showra.related-entity-observation-result.v1"] = (
        RELATED_ENTITY_OBSERVATION_RESULT_VERSION_V1
    )
    observation_attempt_ref: Identifier
    source_evidence_snapshot_ref: Identifier
    source_evidence_snapshot_hash: ContentHash
    source_candidate_observation_ref: Identifier
    source_candidate_observation_hash: ContentHash
    source_sanitized_content_hash: ContentHash
    source_text_span_set_hash: ContentHash
    span_ref: Identifier
    page_status: SourceSpanPageStatusV2
    page_number: StrictInt | None = Field(default=None, ge=1, le=200)
    target_mention: StrictStr = Field(min_length=2, max_length=500)
    target_name_kind: Literal["FULL_LEGAL_NAME", "DISCLOSED_NAME"]
    target_mention_start_char_offset: StrictInt = Field(ge=0, le=200_000)
    target_mention_end_char_offset: StrictInt = Field(gt=0, le=200_000)
    target_mention_hash: ContentHash
    relation_context_start_char_offset: StrictInt = Field(ge=0, le=200_000)
    relation_context_end_char_offset: StrictInt = Field(gt=0, le=200_000)
    relation_context_hash: ContentHash
    relation_type: Literal["DIRECT_CUSTOMER"]
    assertion_scope: Literal["SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION"] = (
        "SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION"
    )
    evidence_level: Literal["FETCHED_ORIGIN_SNAPSHOT"] = "FETCHED_ORIGIN_SNAPSHOT"
    qualification_grants: tuple[()] = ()
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0
    result_hash: ContentHash


__all__ = [
    "RELATED_ENTITY_OBSERVATION_RESULT_VERSION_V1",
    "RelatedEntityObservationResultV1",
]
