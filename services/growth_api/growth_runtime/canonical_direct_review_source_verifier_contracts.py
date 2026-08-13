"""Receipt-typed SourceVerifier contracts for a private direct-review decision.

The legacy SourceVerifier V3 artifact can cite only ``SourceFetchAttempt``
receipts.  An owner-applied Jiangsu registry identity deliberately has a
different receipt lineage and must never be represented by a fabricated fetch
attempt.  This additive contract keeps the two receipt kinds disjoint while
preserving the existing proposal-only boundary: model output supplies semantic
statuses, deterministic code supplies every ref and hash, and no artifact can
grant qualification, page, Journey, interaction, or delivery authority.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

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
    SourceVerifierProposalStatusV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierSemanticDecisionSetV3,
    TeamWorkItemRef,
)

CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1 = (
    "showra.growth.direct-review-source-verification-artifact.v1"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1 = (
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFICATION"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_APPLICATION_SCHEMA_V1 = (
    "showra.growth.direct-review-source-verifier-application.v1"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_RECEIPT_SCHEMA_V1 = (
    "showra.growth.direct-review-source-verifier-application-receipt.v1"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1 = (
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFICATION_PROPOSAL"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1 = "SearchCandidateObservation"
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1 = (
    "canonical-direct-review-source-verifier-application-v1"
)
CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1 = (
    "canonical-direct-review-source-verifier-policy-v1"
)

PrefixedContentHash = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
UuidRefSuffix = (
    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
RegistryAttemptRef = Annotated[
    str,
    Field(pattern=rf"^jiangsu-official-registry-attempt:{UuidRefSuffix}$"),
]
IssuerProfileAttemptRef = Annotated[
    str,
    Field(pattern=rf"^cninfo-issuer-profile-attempt:{UuidRefSuffix}$"),
]
IdentityBundleRef = Annotated[
    str,
    Field(pattern=rf"^legal-entity-identity-evidence-bundle:{UuidRefSuffix}$"),
]
LegalEntityRef = Annotated[
    str,
    Field(pattern=rf"^legal-entity-identity:{UuidRefSuffix}$"),
]
SourceFetchAttemptRef = Annotated[
    str,
    Field(pattern=rf"^source-fetch-attempt:{UuidRefSuffix}$"),
]
SourceEvidenceSnapshotRef = Annotated[
    str,
    Field(pattern=rf"^source-evidence-snapshot:{UuidRefSuffix}$"),
]
SourceFetchAuthorityPinRef = Annotated[
    str,
    Field(pattern=rf"^canonical-source-fetch-v2-authority-pin:{UuidRefSuffix}$"),
]
RelatedEntityObservationRef = Annotated[
    str,
    Field(pattern=rf"^related-entity-observation-attempt:{UuidRefSuffix}$"),
]
RelatedTargetDiscoveryAttemptRef = Annotated[
    str,
    Field(pattern=rf"^related-target-discovery-attempt:{UuidRefSuffix}$"),
]
ArtifactRef = Annotated[
    str,
    Field(pattern=rf"^agent-artifact:{UuidRefSuffix}$"),
]

_IDENTITY_PREDICATES = SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3[:3]
_DIRECT_RELATION_PREDICATES = SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3[3:6]
_SIGNAL_PREDICATES = SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3[6:]


class JiangsuRegistryIdentityReceiptBindingV1(StrictJourneyRuntimeDTO):
    """One owner-applied, two-source identity bundle; never a fetch attempt."""

    receipt_kind: Literal["JIANGSU_OFFICIAL_REGISTRY"] = "JIANGSU_OFFICIAL_REGISTRY"
    registry_attempt_ref: RegistryAttemptRef
    registry_result_hash: PrefixedContentHash
    registry_document_hash: PrefixedContentHash
    registry_provider_receipt_hash: PrefixedContentHash
    registry_request_hash: PrefixedContentHash
    registry_authority_ref: Reference
    registry_authority_hash: PrefixedContentHash
    registry_source_id: Reference
    registry_source_policy_hash: PrefixedContentHash
    issuer_profile_attempt_ref: IssuerProfileAttemptRef
    issuer_profile_result_hash: PrefixedContentHash
    issuer_profile_request_hash: PrefixedContentHash
    issuer_profile_allowlist_hash: PrefixedContentHash
    identity_bundle_ref: IdentityBundleRef
    identity_bundle_hash: PrefixedContentHash
    legal_entity_ref: LegalEntityRef
    legal_entity_hash: PrefixedContentHash
    evidence_snapshot_ref: SourceEvidenceSnapshotRef
    evidence_snapshot_hash: PrefixedContentHash
    evidence_content_hash: PrefixedContentHash
    receipt_lineage_kind: Literal["JIANGSU_OFFICIAL_REGISTRY"] = "JIANGSU_OFFICIAL_REGISTRY"

    def source_refs(self) -> tuple[str, ...]:
        return (
            self.registry_attempt_ref,
            self.registry_authority_ref,
            self.issuer_profile_attempt_ref,
            self.identity_bundle_ref,
            self.legal_entity_ref,
            self.evidence_snapshot_ref,
        )


class CanonicalSourceFetchRelatedReceiptBindingV1(StrictJourneyRuntimeDTO):
    """One canonical V2 origin receipt plus an exact span observation."""

    receipt_kind: Literal["CANONICAL_SOURCE_FETCH_V2"] = "CANONICAL_SOURCE_FETCH_V2"
    source_search_run_ref: SearchRunRef
    source_search_run_query_hash: PrefixedContentHash
    source_search_run_study_scope_hash: PrefixedContentHash
    source_candidate_observation_ref: CandidateObservationRef
    source_candidate_observation_hash: PrefixedContentHash
    source_candidate_ref_set_hash: PrefixedContentHash
    source_fetch_attempt_ref: SourceFetchAttemptRef
    source_fetch_reservation_hash: PrefixedContentHash
    source_fetch_execution_request_hash: PrefixedContentHash
    source_fetch_staged_result_hash: PrefixedContentHash
    source_fetch_receipt_hash: PrefixedContentHash
    source_fetch_authority_pin_ref: SourceFetchAuthorityPinRef
    source_fetch_authority_pin_hash: PrefixedContentHash
    evidence_snapshot_ref: SourceEvidenceSnapshotRef
    evidence_snapshot_hash: PrefixedContentHash
    evidence_content_hash: PrefixedContentHash
    sanitized_content_hash: PrefixedContentHash
    text_span_set_hash: PrefixedContentHash
    span_ref: Reference
    span_text_hash: PrefixedContentHash
    related_entity_observation_ref: RelatedEntityObservationRef
    related_entity_selector_hash: PrefixedContentHash
    related_entity_result_hash: PrefixedContentHash
    related_entity_target_mention_hash: PrefixedContentHash
    related_entity_context_hash: PrefixedContentHash
    related_target_discovery_attempt_ref: RelatedTargetDiscoveryAttemptRef
    related_target_discovery_result_hash: PrefixedContentHash
    related_target_discovery_authority_hash: PrefixedContentHash
    related_target_discovery_lineage_hash: PrefixedContentHash
    target_discovery_receipt_lineage_kind: Literal["RELATED_TARGET_DISCOVERY"] = (
        "RELATED_TARGET_DISCOVERY"
    )
    receipt_lineage_kind: Literal["SOURCE_FETCH"] = "SOURCE_FETCH"

    def source_refs(self) -> tuple[str, ...]:
        return (
            self.source_search_run_ref,
            self.source_candidate_observation_ref,
            self.source_fetch_attempt_ref,
            self.source_fetch_authority_pin_ref,
            self.evidence_snapshot_ref,
            self.span_ref,
            self.related_entity_observation_ref,
            self.related_target_discovery_attempt_ref,
        )


CanonicalDirectReviewReceiptBindingV1 = Annotated[
    JiangsuRegistryIdentityReceiptBindingV1 | CanonicalSourceFetchRelatedReceiptBindingV1,
    Field(discriminator="receipt_kind"),
]


def canonical_direct_review_source_refs_v1(
    *,
    study_ref: str,
    search_run_ref: str,
    candidate_observation_ref: str,
    account_researcher_work_item_ref: str,
    source_verifier_work_item_ref: str,
    evidence_index_ref: str,
    identity_input: JiangsuRegistryIdentityReceiptBindingV1,
    direct_relation_input: CanonicalSourceFetchRelatedReceiptBindingV1,
) -> tuple[str, ...]:
    base = (
        study_ref,
        search_run_ref,
        candidate_observation_ref,
        account_researcher_work_item_ref,
        source_verifier_work_item_ref,
        evidence_index_ref,
    )
    return tuple(
        dict.fromkeys(
            (
                *base,
                *identity_input.source_refs(),
                *direct_relation_input.source_refs(),
            )
        )
    )


class CanonicalDirectReviewPredicateProposalV1(StrictJourneyRuntimeDTO):
    """One model-owned status with deterministic, receipt-typed citations."""

    predicate: SourceVerifierQualificationPredicateV3
    status: SourceVerifierProposalStatusV3
    evidence: tuple[CanonicalDirectReviewReceiptBindingV1, ...] = Field(
        default=(),
        max_length=1,
    )
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=1)

    @model_validator(mode="after")
    def status_and_receipt_kind_match_predicate(
        self,
    ) -> CanonicalDirectReviewPredicateProposalV1:
        expected_reason = SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3[self.status]
        if self.reason_codes != (expected_reason,):
            raise ValueError("predicate status and reason code disagree")
        if self.predicate in _SIGNAL_PREDICATES and (
            self.status != SourceVerifierProposalStatusV3.UNKNOWN or self.evidence
        ):
            raise ValueError("direct-review signal predicates must remain UNKNOWN")
        if self.status == SourceVerifierProposalStatusV3.UNKNOWN:
            if self.evidence:
                raise ValueError("UNKNOWN direct-review proposal cannot cite evidence")
        elif len(self.evidence) != 1:
            raise ValueError("non-UNKNOWN direct-review proposal requires one exact receipt")

        if self.predicate in _IDENTITY_PREDICATES:
            if any(
                not isinstance(item, JiangsuRegistryIdentityReceiptBindingV1)
                for item in self.evidence
            ):
                raise ValueError("identity predicates require the Jiangsu identity bundle")
        elif self.predicate in _DIRECT_RELATION_PREDICATES and any(
            not isinstance(item, CanonicalSourceFetchRelatedReceiptBindingV1)
            for item in self.evidence
        ):
            raise ValueError("direct predicates require canonical V2 related evidence")
        return self


class CanonicalDirectReviewSourceVerificationArtifactV1(StrictJourneyRuntimeDTO):
    """Proposal-only Artifact with complete receipt aggregates and zero grants."""

    schema_version: Literal["showra.growth.direct-review-source-verification-artifact.v1"] = (
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    account_researcher_work_item_ref: TeamWorkItemRef
    source_verifier_work_item_ref: TeamWorkItemRef
    study_ref: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    evidence_index_ref: Reference
    evidence_index_hash: PrefixedContentHash
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    identity_input: JiangsuRegistryIdentityReceiptBindingV1
    direct_relation_input: CanonicalSourceFetchRelatedReceiptBindingV1
    predicate_proposals: tuple[CanonicalDirectReviewPredicateProposalV1, ...] = Field(
        min_length=8,
        max_length=8,
    )
    receipt_refs: tuple[Reference, ...] = Field(max_length=6)
    evidence_snapshot_refs: tuple[SourceEvidenceSnapshotRef, ...] = Field(max_length=6)
    evidence_snapshot_hashes: tuple[PrefixedContentHash, ...] = Field(max_length=6)
    evidence_content_hashes: tuple[PrefixedContentHash, ...] = Field(max_length=6)
    reason_codes: tuple[ReasonCode, ...] = (
        "SOURCE_VERIFIER_PROPOSAL_ONLY",
        "DETERMINISTIC_APPLICATION_REQUIRED",
        "DIRECT_REVIEW_NO_BUYER_SIGNAL_AUTHORITY",
    )
    raw_document_count: Literal[0] = 0
    contact_record_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    buyer_signal_grant_count: Literal[0] = 0
    page_grant_count: Literal[0] = 0
    interaction_grant_count: Literal[0] = 0
    delivery_grant_count: Literal[0] = 0
    domain_write_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def complete_ordered_receipt_typed_proposals(
        self,
    ) -> CanonicalDirectReviewSourceVerificationArtifactV1:
        if tuple(item.predicate for item in self.predicate_proposals) != (
            SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        ):
            raise ValueError("artifact must contain all eight predicates in canonical order")
        identity_evidence = tuple(
            binding for proposal in self.predicate_proposals[:3] for binding in proposal.evidence
        )
        direct_evidence = tuple(
            binding for proposal in self.predicate_proposals[3:6] for binding in proposal.evidence
        )
        if identity_evidence and any(item != identity_evidence[0] for item in identity_evidence):
            raise ValueError("identity predicates must share one exact identity bundle")
        if direct_evidence and any(item != direct_evidence[0] for item in direct_evidence):
            raise ValueError("direct predicates must share one exact related receipt")
        if direct_evidence and (
            direct_evidence[0].source_candidate_observation_ref == self.candidate_observation_ref
        ):
            raise ValueError("related evidence source candidate must differ from target candidate")
        if any(item != self.identity_input for item in identity_evidence):
            raise ValueError("identity proposal crossed the frozen identity input")
        if any(item != self.direct_relation_input for item in direct_evidence):
            raise ValueError("direct proposal crossed the frozen related input")
        if (
            self.direct_relation_input.source_candidate_observation_ref
            == self.candidate_observation_ref
        ):
            raise ValueError("related input source candidate must differ from target candidate")
        receipt_refs = (
            *(self.identity_input.registry_attempt_ref for _ in range(3)),
            *(self.direct_relation_input.source_fetch_attempt_ref for _ in range(3)),
        )
        snapshot_refs = (
            *(self.identity_input.evidence_snapshot_ref for _ in range(3)),
            *(self.direct_relation_input.evidence_snapshot_ref for _ in range(3)),
        )
        snapshot_hashes = (
            *(self.identity_input.evidence_snapshot_hash for _ in range(3)),
            *(self.direct_relation_input.evidence_snapshot_hash for _ in range(3)),
        )
        content_hashes = (
            *(self.identity_input.evidence_content_hash for _ in range(3)),
            *(self.direct_relation_input.evidence_content_hash for _ in range(3)),
        )
        if (
            self.receipt_refs != receipt_refs
            or self.evidence_snapshot_refs != snapshot_refs
            or self.evidence_snapshot_hashes != snapshot_hashes
            or self.evidence_content_hashes != content_hashes
        ):
            raise ValueError("artifact aggregate receipt lineage differs from its proposals")
        if self.reason_codes != (
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
            "DIRECT_REVIEW_NO_BUYER_SIGNAL_AUTHORITY",
        ):
            raise ValueError("artifact must preserve the direct-review proposal-only boundary")
        return self

    def all_source_refs(self) -> tuple[str, ...]:
        return canonical_direct_review_source_refs_v1(
            study_ref=self.study_ref,
            search_run_ref=self.search_run_ref,
            candidate_observation_ref=self.candidate_observation_ref,
            account_researcher_work_item_ref=self.account_researcher_work_item_ref,
            source_verifier_work_item_ref=self.source_verifier_work_item_ref,
            evidence_index_ref=self.evidence_index_ref,
            identity_input=self.identity_input,
            direct_relation_input=self.direct_relation_input,
        )


def materialize_canonical_direct_review_source_verification_artifact_v1(
    *,
    organization_id: str,
    team_run_id: str,
    account_researcher_work_item_ref: str,
    source_verifier_work_item_ref: str,
    study_ref: str,
    candidate_observation_ref: str,
    search_run_ref: str,
    evidence_index_ref: str,
    evidence_index_hash: str,
    prompt_bundle_version: str,
    model_bundle_version: str,
    semantic_decisions: SourceVerifierSemanticDecisionSetV3,
    identity_evidence: JiangsuRegistryIdentityReceiptBindingV1,
    direct_relation_evidence: CanonicalSourceFetchRelatedReceiptBindingV1,
) -> CanonicalDirectReviewSourceVerificationArtifactV1:
    """Bind status-only model output to exact receipts without model-authored refs."""

    proposals: list[CanonicalDirectReviewPredicateProposalV1] = []
    for decision in semantic_decisions.decisions:
        expected_ordinals = (
            () if decision.status == SourceVerifierProposalStatusV3.UNKNOWN else (0,)
        )
        if decision.evidence_ordinals != expected_ordinals:
            raise ValueError("direct-review semantic decisions must cite the single frozen receipt")
        if decision.predicate in _IDENTITY_PREDICATES:
            evidence = (
                (identity_evidence,)
                if decision.status != SourceVerifierProposalStatusV3.UNKNOWN
                else ()
            )
        elif decision.predicate in _DIRECT_RELATION_PREDICATES:
            evidence = (
                (direct_relation_evidence,)
                if decision.status != SourceVerifierProposalStatusV3.UNKNOWN
                else ()
            )
        else:
            evidence = ()
        proposals.append(
            CanonicalDirectReviewPredicateProposalV1(
                predicate=decision.predicate,
                status=decision.status,
                evidence=evidence,
                reason_codes=(SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3[decision.status],),
            )
        )
    return CanonicalDirectReviewSourceVerificationArtifactV1(
        organization_id=organization_id,
        team_run_id=team_run_id,
        account_researcher_work_item_ref=account_researcher_work_item_ref,
        source_verifier_work_item_ref=source_verifier_work_item_ref,
        study_ref=study_ref,
        candidate_observation_ref=candidate_observation_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=evidence_index_hash,
        prompt_bundle_version=prompt_bundle_version,
        model_bundle_version=model_bundle_version,
        identity_input=identity_evidence,
        direct_relation_input=direct_relation_evidence,
        predicate_proposals=tuple(proposals),
        receipt_refs=(
            *(identity_evidence.registry_attempt_ref for _ in range(3)),
            *(direct_relation_evidence.source_fetch_attempt_ref for _ in range(3)),
        ),
        evidence_snapshot_refs=(
            *(identity_evidence.evidence_snapshot_ref for _ in range(3)),
            *(direct_relation_evidence.evidence_snapshot_ref for _ in range(3)),
        ),
        evidence_snapshot_hashes=(
            *(identity_evidence.evidence_snapshot_hash for _ in range(3)),
            *(direct_relation_evidence.evidence_snapshot_hash for _ in range(3)),
        ),
        evidence_content_hashes=(
            *(identity_evidence.evidence_content_hash for _ in range(3)),
            *(direct_relation_evidence.evidence_content_hash for _ in range(3)),
        ),
    )


class CanonicalDirectReviewSourceVerifierApplicationV1(StrictJourneyRuntimeDTO):
    """Exact proposal-application request; records no qualification grant."""

    schema_version: Literal["showra.growth.direct-review-source-verifier-application.v1"] = (
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_APPLICATION_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    source_verifier_work_item_ref: TeamWorkItemRef
    candidate_observation_ref: CandidateObservationRef
    artifact_ref: ArtifactRef
    artifact_content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    artifact_schema_version: Literal[
        "showra.growth.direct-review-source-verification-artifact.v1"
    ] = CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1
    application_type: Literal["CANONICAL_DIRECT_REVIEW_SOURCE_VERIFICATION_PROPOSAL"] = (
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1
    )
    target_entity_type: Literal["SearchCandidateObservation"] = (
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1
    )
    application_service_version: Literal[
        "canonical-direct-review-source-verifier-application-v1"
    ] = CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1
    policy_version: Literal["canonical-direct-review-source-verifier-policy-v1"] = (
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1
    )
    application_hash: PrefixedContentHash
    qualification_grant: Literal[False] = False
    buyer_signal_authorization: Literal["NONE"] = "NONE"
    page_authorization: Literal["NONE"] = "NONE"
    interaction_authorization: Literal["NONE"] = "NONE"
    delivery_authorization: Literal["NONE"] = "NONE"
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def application_hash_matches_exact_request(
        self,
    ) -> CanonicalDirectReviewSourceVerifierApplicationV1:
        document = self.model_dump(mode="json", exclude={"application_hash"})
        expected = f"sha256:{canonical_payload_hash(document)}"
        if self.application_hash != expected:
            raise ValueError("direct-review proposal application hash mismatch")
        return self


def build_canonical_direct_review_source_verifier_application_v1(
    *,
    organization_id: str,
    team_run_id: str,
    source_verifier_work_item_ref: str,
    candidate_observation_ref: str,
    artifact_ref: str,
    artifact_content_hash: str,
) -> CanonicalDirectReviewSourceVerifierApplicationV1:
    """Freeze the exact generic ArtifactApplication request and its hash."""

    document = {
        "schema_version": CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_APPLICATION_SCHEMA_V1,
        "organization_id": organization_id,
        "team_run_id": team_run_id,
        "source_verifier_work_item_ref": source_verifier_work_item_ref,
        "candidate_observation_ref": candidate_observation_ref,
        "artifact_ref": artifact_ref,
        "artifact_content_hash": artifact_content_hash,
        "artifact_schema_version": (CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1),
        "application_type": (CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1),
        "target_entity_type": (CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1),
        "application_service_version": (
            CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1
        ),
        "policy_version": (CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1),
        "qualification_grant": False,
        "buyer_signal_authorization": "NONE",
        "page_authorization": "NONE",
        "interaction_authorization": "NONE",
        "delivery_authorization": "NONE",
        "external_side_effect_count": 0,
    }
    return CanonicalDirectReviewSourceVerifierApplicationV1(
        **document,
        application_hash=f"sha256:{canonical_payload_hash(document)}",
    )


__all__ = [
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_APPLICATION_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1",
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_RECEIPT_SCHEMA_V1",
    "CanonicalDirectReviewPredicateProposalV1",
    "CanonicalDirectReviewSourceVerificationArtifactV1",
    "CanonicalDirectReviewSourceVerifierApplicationV1",
    "CanonicalSourceFetchRelatedReceiptBindingV1",
    "JiangsuRegistryIdentityReceiptBindingV1",
    "build_canonical_direct_review_source_verifier_application_v1",
    "canonical_direct_review_source_refs_v1",
    "materialize_canonical_direct_review_source_verification_artifact_v1",
]
