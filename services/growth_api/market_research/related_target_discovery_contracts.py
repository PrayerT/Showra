"""Versioned receipt for an observation-bound, cross-run target discovery."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StrictInt, StrictStr, model_validator

from providers.contracts import ContentHash, Identifier, StrictProviderDTO, canonical_sha256

RELATED_TARGET_DISCOVERY_RESULT_VERSION_V1 = "showra.related-target-discovery-result.v1"


class RelatedTargetDiscoveryResultV1(StrictProviderDTO):
    schema_version: Literal["showra.related-target-discovery-result.v1"] = (
        RELATED_TARGET_DISCOVERY_RESULT_VERSION_V1
    )
    related_target_discovery_attempt_ref: Identifier
    receipt_ref: Identifier
    receipt_lineage_kind: Literal["RELATED_TARGET_DISCOVERY"] = "RELATED_TARGET_DISCOVERY"
    authority_hash: ContentHash
    lineage_hash: ContentHash
    related_entity_observation_ref: Identifier
    related_entity_observation_result_hash: ContentHash
    source_study_ref: Identifier
    source_search_run_ref: Identifier
    source_candidate_observation_ref: Identifier
    source_candidate_observation_hash: ContentHash
    source_evidence_snapshot_ref: Identifier
    source_evidence_snapshot_hash: ContentHash
    source_text_span_set_hash: ContentHash
    study_multiround_authority_hash: ContentHash
    target_query_strategy_hash: ContentHash
    target_iteration_input_hash: ContentHash
    target_strategy_decision_ref: Identifier
    target_strategy_decision_hash: ContentHash
    source_span_ref: Identifier
    source_span_page_number: StrictInt | None = Field(default=None, ge=1, le=200)
    source_span_text_hash: ContentHash
    relation_context_hash: ContentHash
    target_mention_hash: ContentHash
    target_search_run_ref: Identifier
    target_search_run_query_hash: ContentHash
    target_candidate_observation_ref: Identifier
    target_candidate_observation_hash: ContentHash
    target_profile_attempt_ref: Identifier
    target_profile_result_hash: ContentHash
    target_profile_allowlist_hash: ContentHash
    legal_name: Annotated[StrictStr, Field(min_length=6, max_length=500)]
    geographic_region: Identifier
    official_domain_hint: Annotated[StrictStr, Field(min_length=4, max_length=253)]
    evidence_level: Literal["ISSUER_PROFILE_ORIGIN_ONLY"] = "ISSUER_PROFILE_ORIGIN_ONLY"
    qualification_grants: tuple[()] = ()
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0
    result_hash: ContentHash

    @model_validator(mode="after")
    def result_hash_is_closed(self) -> RelatedTargetDiscoveryResultV1:
        if (
            canonical_sha256(self.model_dump(mode="json", exclude={"result_hash"}))
            != self.result_hash
        ):
            raise ValueError("related target discovery result hash mismatch")
        return self


__all__ = [
    "RELATED_TARGET_DISCOVERY_RESULT_VERSION_V1",
    "RelatedTargetDiscoveryResultV1",
]
