"""Typed runtime contracts for the receipt-bound direct-review verifier.

The Workflow receives only frozen refs and hashes.  A Django Activity rebuilds
the bounded Agent input from committed registry, profile, source-fetch, span,
related-entity, and target-discovery receipts.  The model can return only the
eight ordered semantic statuses with local evidence ordinals; it cannot author
refs, hashes, facts, grants, or side effects.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .canonical_direct_review_source_verifier_contracts import (
    IdentityBundleRef,
    IssuerProfileAttemptRef,
    LegalEntityRef,
    PrefixedContentHash,
    RegistryAttemptRef,
    RelatedEntityObservationRef,
    RelatedTargetDiscoveryAttemptRef,
    SourceEvidenceSnapshotRef,
    SourceFetchAttemptRef,
    SourceFetchAuthorityPinRef,
)
from .journey_contracts import (
    ReasonCode,
    Reference,
    StrictJourneyRuntimeDTO,
    canonical_payload_hash,
)
from .source_verifier_contracts import (
    SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3,
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    CandidateObservationRef,
    SearchRunRef,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierSemanticDecisionSetV3,
    TeamWorkItemRef,
)

CANONICAL_DIRECT_REVIEW_RUNTIME_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-source-verifier-run.v1"
)
CANONICAL_DIRECT_REVIEW_AGENT_INPUT_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-source-verifier-agent-input.v1"
)
CANONICAL_DIRECT_REVIEW_PROPOSAL_WRITE_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-source-verifier-proposal-write.v1"
)
CANONICAL_DIRECT_REVIEW_PROPOSAL_RECEIPT_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-source-verifier-proposal-receipt.v1"
)
CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1 = (
    "showra.growth.related-target-discovery-application-artifact.v1"
)
CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1 = (
    "CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION"
)

UuidRefSuffix = (
    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
TeamRunRef = Annotated[str, Field(pattern=rf"^team-run:{UuidRefSuffix}$")]
OrganizationRef = Annotated[str, Field(pattern=rf"^organization:{UuidRefSuffix}$")]
TeamRef = Annotated[str, Field(pattern=rf"^company-growth-team:{UuidRefSuffix}$")]
RuntimeBindingRef = Annotated[str, Field(pattern=rf"^runtime-binding:{UuidRefSuffix}$")]
MandateRef = Annotated[
    str,
    Field(pattern=rf"^growth-mandate:{UuidRefSuffix}:v[1-9][0-9]*$"),
]
BareContentHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
StudyRef = Annotated[str, Field(pattern=rf"^live-shadow-study:{UuidRefSuffix}$")]
AgentArtifactRef = Annotated[str, Field(pattern=rf"^agent-artifact:{UuidRefSuffix}$")]
ArtifactApplicationRef = Annotated[
    str,
    Field(pattern=rf"^artifact-application:{UuidRefSuffix}$"),
]


def canonical_direct_review_runtime_hash_v1(
    value: StrictJourneyRuntimeDTO | dict[str, object],
) -> str:
    return f"sha256:{canonical_payload_hash(value)}"


class CanonicalDirectReviewModelManifestV1(StrictJourneyRuntimeDTO):
    """Exact, hash-closed model identity frozen before Temporal dispatch."""

    schema_version: Literal["showra.growth.canonical-direct-review-model-manifest.v1"] = (
        "showra.growth.canonical-direct-review-model-manifest.v1"
    )
    provider: Literal["offline", "deepseek", "dashscope"]
    model_name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
    provider_base_url_hash: PrefixedContentHash
    model_settings_hash: PrefixedContentHash
    agent_name: Literal["showra_growth_canonical_direct_review_source_verifier_v1"]
    model_activity_name: Literal[
        "agent__showra_growth_canonical_direct_review_source_verifier_v1__model_request"
    ]
    prompt_bundle_version: Literal["canonical-direct-review-source-verifier-prompts-v1"]
    prompt_content_hash: PrefixedContentHash
    policy_bundle_version: Literal["canonical-direct-review-policy-v1"]
    toolset_version: Literal["no-tools-v1"]
    structured_output_mode: Literal["pydantic-output-tool"] = "pydantic-output-tool"
    thinking_mode: Literal["disabled"] = "disabled"
    model_request_limit: Literal[1] = 1
    tool_call_limit: Literal[0] = 0
    manifest_hash: PrefixedContentHash
    bundle_ref: Reference

    @model_validator(mode="after")
    def hash_and_bundle_ref_are_closed(self) -> CanonicalDirectReviewModelManifestV1:
        expected_hash = canonical_direct_review_runtime_hash_v1(
            self.model_dump(mode="json", exclude={"manifest_hash", "bundle_ref"})
        )
        expected_ref = (
            "canonical-direct-review-model-bundle-v1:"
            f"{self.provider}:{self.model_name}:"
            f"{expected_hash.removeprefix('sha256:')}"
        )
        if self.manifest_hash != expected_hash or self.bundle_ref != expected_ref:
            raise ValueError("direct-review model manifest hash or bundle ref drifted")
        return self


class CanonicalDirectReviewEvidenceKindV1(StrEnum):
    OFFICIAL_REGISTRY_IDENTITY = "OFFICIAL_REGISTRY_IDENTITY"
    FETCHED_ORIGIN_RELATED_ENTITY = "FETCHED_ORIGIN_RELATED_ENTITY"


class CanonicalRelatedTargetDiscoveryApplicationArtifactV1(StrictJourneyRuntimeDTO):
    """Deterministic AccountResearcher receipt application, never model fact."""

    schema_version: Literal["showra.growth.related-target-discovery-application-artifact.v1"] = (
        CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1
    )
    organization_id: OrganizationRef
    team_run_id: TeamRunRef
    account_researcher_work_item_ref: TeamWorkItemRef
    study_ref: StudyRef
    source_search_run_ref: SearchRunRef
    source_candidate_observation_ref: CandidateObservationRef
    target_search_run_ref: SearchRunRef
    target_candidate_observation_ref: CandidateObservationRef
    related_entity_observation_ref: RelatedEntityObservationRef
    related_entity_observation_result_hash: PrefixedContentHash
    related_target_discovery_attempt_ref: RelatedTargetDiscoveryAttemptRef
    related_target_discovery_result_hash: PrefixedContentHash
    related_target_discovery_authority_hash: PrefixedContentHash
    related_target_discovery_lineage_hash: PrefixedContentHash
    target_profile_attempt_ref: IssuerProfileAttemptRef
    target_profile_result_hash: PrefixedContentHash
    target_profile_allowlist_hash: PrefixedContentHash
    target_identity_bundle_ref: IdentityBundleRef
    target_identity_bundle_hash: PrefixedContentHash
    target_legal_entity_ref: LegalEntityRef
    target_legal_entity_hash: PrefixedContentHash
    receipt_lineage_kind: Literal["RELATED_TARGET_DISCOVERY"] = "RELATED_TARGET_DISCOVERY"
    reason_codes: tuple[ReasonCode, ...] = (
        "DETERMINISTIC_TARGET_DISCOVERY_APPLICATION",
        "NO_MODEL_FACT_ASSERTION",
        "NO_QUALIFICATION_GRANT",
    )
    model_request_count: Literal[0] = 0
    tool_call_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def source_and_target_are_distinct(
        self,
    ) -> CanonicalRelatedTargetDiscoveryApplicationArtifactV1:
        if self.source_candidate_observation_ref == self.target_candidate_observation_ref:
            raise ValueError("target-discovery application requires distinct candidates")
        if self.reason_codes != (
            "DETERMINISTIC_TARGET_DISCOVERY_APPLICATION",
            "NO_MODEL_FACT_ASSERTION",
            "NO_QUALIFICATION_GRANT",
        ):
            raise ValueError("target-discovery application reason codes drifted")
        return self

    def source_refs(self) -> tuple[str, ...]:
        return (
            self.study_ref,
            self.source_search_run_ref,
            self.source_candidate_observation_ref,
            self.target_search_run_ref,
            self.target_candidate_observation_ref,
            self.related_entity_observation_ref,
            self.related_target_discovery_attempt_ref,
            self.target_profile_attempt_ref,
            self.target_identity_bundle_ref,
            self.target_legal_entity_ref,
            self.account_researcher_work_item_ref,
        )


class CanonicalDirectReviewAssertionScopeV1(StrEnum):
    REGISTRY_OPERATING_STATUS = "REGISTRY_OPERATING_STATUS"
    REGISTRY_PROFILE_IDENTITY_CONJUNCTION = "REGISTRY_PROFILE_IDENTITY_CONJUNCTION"
    PROFILE_OFFICIAL_DOMAIN_CORROBORATION = "PROFILE_OFFICIAL_DOMAIN_CORROBORATION"
    SOURCE_TEXT_DIRECT_CUSTOMER = "SOURCE_TEXT_DIRECT_CUSTOMER"
    SOURCE_TEXT_ONE_HOP_DOWNSTREAM = "SOURCE_TEXT_ONE_HOP_DOWNSTREAM"
    SOURCE_TEXT_MAKE_OR_BUY = "SOURCE_TEXT_MAKE_OR_BUY"


class CanonicalDirectReviewAgentEvidenceV1(StrictJourneyRuntimeDTO):
    """One bounded, status-free evidence projection visible to the model."""

    ordinal: Literal[0] = 0
    evidence_kind: CanonicalDirectReviewEvidenceKindV1
    assertion_scope: CanonicalDirectReviewAssertionScopeV1
    receipt_ref: Reference
    receipt_hash: PrefixedContentHash
    excerpt_location: str = Field(min_length=1, max_length=128)
    excerpt_text: str = Field(min_length=1, max_length=800)

    @model_validator(mode="after")
    def bounded_text_is_data_only(self) -> CanonicalDirectReviewAgentEvidenceV1:
        if self.excerpt_location != self.excerpt_location.strip():
            raise ValueError("evidence location must be stripped")
        if self.excerpt_text != self.excerpt_text.strip():
            raise ValueError("evidence excerpt must be stripped")
        if any(ord(character) < 32 and character not in "\n\t" for character in self.excerpt_text):
            raise ValueError("evidence excerpt contains control characters")
        lowered = self.excerpt_text.casefold()
        if any(token in lowered for token in ("http://", "https://", "@", "api_key")):
            raise ValueError("Agent evidence cannot contain URLs, contacts, or credentials")
        return self


class CanonicalDirectReviewAgentPredicateEvidenceV1(StrictJourneyRuntimeDTO):
    predicate: SourceVerifierQualificationPredicateV3
    evidence: tuple[CanonicalDirectReviewAgentEvidenceV1, ...] = Field(
        default=(),
        max_length=1,
    )


class CanonicalDirectReviewAgentInputV1(StrictJourneyRuntimeDTO):
    """Complete status-free input for exactly one SourceVerifier model request."""

    schema_version: Literal[
        "showra.growth.canonical-direct-review-source-verifier-agent-input.v1"
    ] = CANONICAL_DIRECT_REVIEW_AGENT_INPUT_SCHEMA_V1
    organization_id: OrganizationRef
    team_run_id: TeamRunRef
    source_verifier_work_item_ref: TeamWorkItemRef
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    evidence_index_ref: Reference
    evidence_index_hash: PrefixedContentHash
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    predicate_evidence: tuple[CanonicalDirectReviewAgentPredicateEvidenceV1, ...] = Field(
        min_length=8,
        max_length=8,
    )
    allowed_reason_codes: tuple[ReasonCode, ...] = Field(min_length=4, max_length=4)
    raw_document_count: Literal[0] = 0
    contact_record_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def complete_receipt_typed_status_free_index(self) -> CanonicalDirectReviewAgentInputV1:
        if tuple(item.predicate for item in self.predicate_evidence) != (
            SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        ):
            raise ValueError("Agent input must contain all predicates in canonical order")
        for index, item in enumerate(self.predicate_evidence):
            if index < 6 and len(item.evidence) != 1:
                raise ValueError("the first six direct-review predicates require one receipt")
            if index >= 6 and item.evidence:
                raise ValueError("buyer-signal predicates must have no evidence")
            if not item.evidence:
                continue
            expected_kind = (
                CanonicalDirectReviewEvidenceKindV1.OFFICIAL_REGISTRY_IDENTITY
                if index < 3
                else CanonicalDirectReviewEvidenceKindV1.FETCHED_ORIGIN_RELATED_ENTITY
            )
            if item.evidence[0].evidence_kind != expected_kind:
                raise ValueError("predicate evidence receipt kind is invalid")
            receipt_ref = item.evidence[0].receipt_ref
            expected_prefix = (
                "source-evidence-snapshot:"
                if index == 0
                else "legal-entity-identity-evidence-bundle:"
                if index < 3
                else "related-entity-observation-attempt:"
            )
            if not receipt_ref.startswith(expected_prefix):
                raise ValueError("predicate evidence ref/hash object kind is invalid")
        expected_reasons = tuple(SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3.values())
        if self.allowed_reason_codes != expected_reasons:
            raise ValueError("Agent reason-code allowlist drifted")
        expected_hash = canonical_direct_review_runtime_hash_v1(
            {
                "schema_version": "showra.growth.canonical-direct-review-evidence-index.v1",
                "organization_id": self.organization_id,
                "candidate_observation_ref": self.candidate_observation_ref,
                "search_run_ref": self.search_run_ref,
                "predicate_evidence": [
                    item.model_dump(mode="json") for item in self.predicate_evidence
                ],
            }
        )
        if self.evidence_index_hash != expected_hash:
            raise ValueError("Agent evidence-index hash does not match its exact projection")
        return self


def canonical_direct_review_predicate_evidence_v1(
    *,
    registry_evidence_snapshot_ref: str,
    registry_evidence_snapshot_hash: str,
    identity_bundle_ref: str,
    identity_bundle_hash: str,
    registry_status_label: str,
    registry_legal_name: str,
    issuer_profile_legal_name: str,
    issuer_profile_domain: str,
    identity_domain: str,
    related_entity_observation_ref: str,
    related_entity_result_hash: str,
    source_span_ref: str,
    relation_context: str,
) -> tuple[CanonicalDirectReviewAgentPredicateEvidenceV1, ...]:
    """Build the status-free model projection from receipt-derived values only.

    Field labels describe origin, never an answer.  In particular the three
    direct predicates all receive the same untouched source span; no service
    code prefixes ``direct customer``, ``one hop``, ``purchase`` or another
    affirmative conclusion.
    """

    identity_values = (
        f"registry_status_label={registry_status_label}",
        (
            f"registry_legal_name={registry_legal_name}\n"
            f"issuer_profile_legal_name={issuer_profile_legal_name}"
        ),
        (f"issuer_profile_domain={issuer_profile_domain}\nidentity_domain={identity_domain}"),
    )
    identity_scopes = (
        CanonicalDirectReviewAssertionScopeV1.REGISTRY_OPERATING_STATUS,
        CanonicalDirectReviewAssertionScopeV1.REGISTRY_PROFILE_IDENTITY_CONJUNCTION,
        CanonicalDirectReviewAssertionScopeV1.PROFILE_OFFICIAL_DOMAIN_CORROBORATION,
    )
    direct_scopes = (
        CanonicalDirectReviewAssertionScopeV1.SOURCE_TEXT_DIRECT_CUSTOMER,
        CanonicalDirectReviewAssertionScopeV1.SOURCE_TEXT_ONE_HOP_DOWNSTREAM,
        CanonicalDirectReviewAssertionScopeV1.SOURCE_TEXT_MAKE_OR_BUY,
    )
    rows: list[CanonicalDirectReviewAgentPredicateEvidenceV1] = []
    for index, predicate in enumerate(SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3):
        if index < 3:
            receipt_ref = registry_evidence_snapshot_ref if index == 0 else identity_bundle_ref
            receipt_hash = registry_evidence_snapshot_hash if index == 0 else identity_bundle_hash
            evidence = (
                CanonicalDirectReviewAgentEvidenceV1(
                    evidence_kind=(CanonicalDirectReviewEvidenceKindV1.OFFICIAL_REGISTRY_IDENTITY),
                    assertion_scope=identity_scopes[index],
                    receipt_ref=receipt_ref,
                    receipt_hash=receipt_hash,
                    excerpt_location="owner-applied-registry-profile-fields",
                    excerpt_text=identity_values[index],
                ),
            )
        elif index < 6:
            evidence = (
                CanonicalDirectReviewAgentEvidenceV1(
                    evidence_kind=(
                        CanonicalDirectReviewEvidenceKindV1.FETCHED_ORIGIN_RELATED_ENTITY
                    ),
                    assertion_scope=direct_scopes[index - 3],
                    receipt_ref=related_entity_observation_ref,
                    receipt_hash=related_entity_result_hash,
                    excerpt_location=source_span_ref,
                    excerpt_text=relation_context,
                ),
            )
        else:
            evidence = ()
        rows.append(
            CanonicalDirectReviewAgentPredicateEvidenceV1(
                predicate=predicate,
                evidence=evidence,
            )
        )
    return tuple(rows)


def canonical_direct_review_evidence_index_document_v1(
    *,
    organization_id: str,
    candidate_observation_ref: str,
    search_run_ref: str,
    predicate_evidence: tuple[CanonicalDirectReviewAgentPredicateEvidenceV1, ...],
) -> dict[str, object]:
    return {
        "schema_version": "showra.growth.canonical-direct-review-evidence-index.v1",
        "organization_id": organization_id,
        "candidate_observation_ref": candidate_observation_ref,
        "search_run_ref": search_run_ref,
        "predicate_evidence": [item.model_dump(mode="json") for item in predicate_evidence],
    }


def build_canonical_direct_review_agent_input_v1(
    *,
    organization_id: str,
    team_run_id: str,
    source_verifier_work_item_ref: str,
    candidate_observation_ref: str,
    search_run_ref: str,
    evidence_index_ref: str,
    prompt_bundle_version: str,
    model_bundle_version: str,
    predicate_evidence: tuple[CanonicalDirectReviewAgentPredicateEvidenceV1, ...],
) -> CanonicalDirectReviewAgentInputV1:
    document = canonical_direct_review_evidence_index_document_v1(
        organization_id=organization_id,
        candidate_observation_ref=candidate_observation_ref,
        search_run_ref=search_run_ref,
        predicate_evidence=predicate_evidence,
    )
    return CanonicalDirectReviewAgentInputV1(
        organization_id=organization_id,
        team_run_id=team_run_id,
        source_verifier_work_item_ref=source_verifier_work_item_ref,
        candidate_observation_ref=candidate_observation_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=canonical_direct_review_runtime_hash_v1(document),
        prompt_bundle_version=prompt_bundle_version,
        model_bundle_version=model_bundle_version,
        predicate_evidence=predicate_evidence,
        allowed_reason_codes=tuple(SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3.values()),
    )


class CanonicalDirectReviewRunLimitsV1(StrictJourneyRuntimeDTO):
    model_request_limit: Literal[1] = 1
    tool_call_limit: Literal[0] = 0
    provider_call_limit: Literal[0] = 0
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0
    input_token_limit: int = Field(default=8192, ge=512, le=8192)
    output_token_limit: int = Field(default=4096, ge=256, le=4096)
    total_token_limit: int = Field(default=12288, ge=768, le=12288)
    deadline_seconds: int = Field(default=120, ge=30, le=300)
    activity_attempts: Literal[3] = 3


class CanonicalDirectReviewSourceVerifierRunInputV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.canonical-direct-review-source-verifier-run.v1"] = (
        CANONICAL_DIRECT_REVIEW_RUNTIME_SCHEMA_V1
    )
    organization_id: OrganizationRef
    team_id: TeamRef
    runtime_binding_id: RuntimeBindingRef
    team_run_id: TeamRunRef
    account_researcher_work_item_ref: TeamWorkItemRef
    source_verifier_work_item_ref: TeamWorkItemRef
    workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    mandate_ref: MandateRef
    mandate_version: int = Field(ge=1)
    mandate_content_hash: BareContentHash
    study_ref: StudyRef
    search_run_ref: SearchRunRef
    search_run_query_hash: PrefixedContentHash
    candidate_observation_ref: CandidateObservationRef
    candidate_observation_hash: PrefixedContentHash
    registry_attempt_ref: RegistryAttemptRef
    issuer_profile_attempt_ref: IssuerProfileAttemptRef
    identity_bundle_ref: IdentityBundleRef
    identity_bundle_hash: PrefixedContentHash
    registry_evidence_snapshot_ref: SourceEvidenceSnapshotRef
    legal_entity_ref: LegalEntityRef
    source_search_run_ref: SearchRunRef
    source_candidate_observation_ref: CandidateObservationRef
    source_fetch_attempt_ref: SourceFetchAttemptRef
    source_fetch_authority_pin_ref: SourceFetchAuthorityPinRef
    source_evidence_snapshot_ref: SourceEvidenceSnapshotRef
    related_entity_observation_ref: RelatedEntityObservationRef
    related_target_discovery_attempt_ref: RelatedTargetDiscoveryAttemptRef
    related_target_discovery_result_hash: PrefixedContentHash
    related_target_discovery_authority_hash: PrefixedContentHash
    related_target_discovery_lineage_hash: PrefixedContentHash
    evidence_index_ref: Reference
    evidence_index_hash: PrefixedContentHash
    prompt_bundle_version: Reference = "canonical-direct-review-source-verifier-prompts-v1"
    model_bundle_version: Reference
    model_manifest: CanonicalDirectReviewModelManifestV1
    toolset_version: Literal["no-tools-v1"] = "no-tools-v1"
    policy_bundle_version: Literal["canonical-direct-review-policy-v1"] = (
        "canonical-direct-review-policy-v1"
    )
    limits: CanonicalDirectReviewRunLimitsV1 = Field(
        default_factory=CanonicalDirectReviewRunLimitsV1
    )
    execution_mode: Literal["LIVE"] = "LIVE"
    simulation: Literal[False] = False
    qualification_grant: Literal[False] = False

    @model_validator(mode="after")
    def distinct_work_items_and_candidates(self) -> CanonicalDirectReviewSourceVerifierRunInputV1:
        if self.account_researcher_work_item_ref == self.source_verifier_work_item_ref:
            raise ValueError("AccountResearcher and SourceVerifier WorkItems must be distinct")
        if self.source_candidate_observation_ref == self.candidate_observation_ref:
            raise ValueError("cross-candidate direct review requires distinct source and target")
        if (
            self.model_bundle_version != self.model_manifest.bundle_ref
            or self.prompt_bundle_version != self.model_manifest.prompt_bundle_version
            or self.toolset_version != self.model_manifest.toolset_version
            or self.policy_bundle_version != self.model_manifest.policy_bundle_version
            or self.limits.model_request_limit != self.model_manifest.model_request_limit
            or self.limits.tool_call_limit != self.model_manifest.tool_call_limit
        ):
            raise ValueError("direct-review run and exact model manifest drifted")
        return self


class CanonicalDirectReviewModelUsageV1(StrictJourneyRuntimeDTO):
    requests: Literal[1] = 1
    tool_calls: Literal[0] = 0
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)

    @model_validator(mode="after")
    def total_is_exact(self) -> CanonicalDirectReviewModelUsageV1:
        if self.total_tokens != self.input_tokens + self.output_tokens:
            raise ValueError("direct-review model token total is not exact")
        return self


class CanonicalDirectReviewProposalWriteV1(StrictJourneyRuntimeDTO):
    schema_version: Literal[
        "showra.growth.canonical-direct-review-source-verifier-proposal-write.v1"
    ] = CANONICAL_DIRECT_REVIEW_PROPOSAL_WRITE_SCHEMA_V1
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1
    agent_input: CanonicalDirectReviewAgentInputV1
    semantic_decisions: SourceVerifierSemanticDecisionSetV3
    model_usage: CanonicalDirectReviewModelUsageV1
    idempotency_key: Reference
    write_hash: PrefixedContentHash

    @model_validator(mode="after")
    def hash_and_scope_match(self) -> CanonicalDirectReviewProposalWriteV1:
        if (
            self.agent_input.organization_id != self.run_input.organization_id
            or self.agent_input.team_run_id != self.run_input.team_run_id
            or self.agent_input.source_verifier_work_item_ref
            != self.run_input.source_verifier_work_item_ref
            or self.agent_input.candidate_observation_ref
            != self.run_input.candidate_observation_ref
            or self.agent_input.search_run_ref != self.run_input.search_run_ref
            or self.agent_input.evidence_index_ref != self.run_input.evidence_index_ref
            or self.agent_input.evidence_index_hash != self.run_input.evidence_index_hash
        ):
            raise ValueError("proposal write crossed the prepared run scope")
        expected = canonical_direct_review_runtime_hash_v1(
            self.model_dump(mode="json", exclude={"write_hash"})
        )
        if self.write_hash != expected:
            raise ValueError("proposal write hash drifted")
        return self


class CanonicalDirectReviewProposalReceiptV1(StrictJourneyRuntimeDTO):
    schema_version: Literal[
        "showra.growth.canonical-direct-review-source-verifier-proposal-receipt.v1"
    ] = CANONICAL_DIRECT_REVIEW_PROPOSAL_RECEIPT_SCHEMA_V1
    organization_id: OrganizationRef
    team_run_id: TeamRunRef
    source_verifier_work_item_ref: TeamWorkItemRef
    candidate_observation_ref: CandidateObservationRef
    artifact_ref: AgentArtifactRef
    artifact_content_hash: PrefixedContentHash
    application_ref: ArtifactApplicationRef
    application_hash: PrefixedContentHash
    write_hash: PrefixedContentHash
    replayed: bool
    proposal_recorded: Literal[True] = True
    qualification_grant_count: Literal[0] = 0
    buyer_signal_grant_count: Literal[0] = 0
    page_grant_count: Literal[0] = 0
    interaction_grant_count: Literal[0] = 0
    delivery_grant_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


class CanonicalDirectReviewRunResultV1(StrictJourneyRuntimeDTO):
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1
    proposal_receipt: CanonicalDirectReviewProposalReceiptV1
    model_usage: CanonicalDirectReviewModelUsageV1
    status: Literal["PROPOSAL_RECORDED"] = "PROPOSAL_RECORDED"
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


class CanonicalDirectReviewFailureStageV1(StrEnum):
    LOAD_AGENT_INPUT = "LOAD_AGENT_INPUT"
    SOURCE_VERIFIER_MODEL = "SOURCE_VERIFIER_MODEL"
    PERSIST_PROPOSAL = "PERSIST_PROPOSAL"
    FINALIZE_RUN = "FINALIZE_RUN"
    WORKFLOW_DEADLINE = "WORKFLOW_DEADLINE"
    WORKFLOW_CANCELLED = "WORKFLOW_CANCELLED"


class CanonicalDirectReviewFailureRequestV1(StrictJourneyRuntimeDTO):
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1
    stage: CanonicalDirectReviewFailureStageV1
    error_code: ReasonCode
    failure_hash: PrefixedContentHash
    idempotency_key: Reference
    terminal_status: Literal["FAILED", "CANCELLED"] = "FAILED"


class CanonicalDirectReviewFailureReceiptV1(StrictJourneyRuntimeDTO):
    organization_id: OrganizationRef
    team_run_id: TeamRunRef
    source_verifier_work_item_ref: TeamWorkItemRef
    stage: CanonicalDirectReviewFailureStageV1
    error_code: ReasonCode
    failure_hash: PrefixedContentHash
    status: Literal["FAILED", "CANCELLED"] = "FAILED"
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


class CanonicalDirectReviewFinalizeRequestV1(StrictJourneyRuntimeDTO):
    result: CanonicalDirectReviewRunResultV1
    result_hash: PrefixedContentHash
    idempotency_key: Reference


class CanonicalDirectReviewFinalizeReceiptV1(StrictJourneyRuntimeDTO):
    organization_id: OrganizationRef
    team_run_id: TeamRunRef
    result_hash: PrefixedContentHash
    status: Literal["COMPLETED"] = "COMPLETED"
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


__all__ = [
    "CANONICAL_DIRECT_REVIEW_AGENT_INPUT_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_PROPOSAL_RECEIPT_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_PROPOSAL_WRITE_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_RUNTIME_SCHEMA_V1",
    "CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1",
    "CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1",
    "CanonicalDirectReviewAgentEvidenceV1",
    "CanonicalDirectReviewAgentInputV1",
    "CanonicalDirectReviewAgentPredicateEvidenceV1",
    "CanonicalDirectReviewAssertionScopeV1",
    "CanonicalDirectReviewEvidenceKindV1",
    "CanonicalDirectReviewFailureReceiptV1",
    "CanonicalDirectReviewFailureRequestV1",
    "CanonicalDirectReviewFailureStageV1",
    "CanonicalDirectReviewFinalizeReceiptV1",
    "CanonicalDirectReviewFinalizeRequestV1",
    "CanonicalDirectReviewModelUsageV1",
    "CanonicalDirectReviewModelManifestV1",
    "CanonicalDirectReviewProposalReceiptV1",
    "CanonicalDirectReviewProposalWriteV1",
    "CanonicalDirectReviewRunLimitsV1",
    "CanonicalDirectReviewRunResultV1",
    "CanonicalDirectReviewSourceVerifierRunInputV1",
    "CanonicalRelatedTargetDiscoveryApplicationArtifactV1",
    "build_canonical_direct_review_agent_input_v1",
    "canonical_direct_review_evidence_index_document_v1",
    "canonical_direct_review_predicate_evidence_v1",
    "canonical_direct_review_runtime_hash_v1",
]
