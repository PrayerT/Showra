"""Ref-only DTOs for the roster v2 SourceVerifier WorkItem.

Discovery and verification are two independent, auditable WorkItems.  The
SourceVerifier receives only candidate refs and opaque source locators; it
must independently re-fetch sources and must not restate a Search snippet as
verification.  Its Artifact may only contain attempt/receipt/snapshot refs,
hashes, predicate proposals and reason codes - never raw candidate documents,
snippets, contact details or VERIFIED_* grants.

Legal-entity and qualification conclusions belong exclusively to deterministic
application services driven by verified receipts.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .journey_contracts import (
    ContentHash,
    ReasonCode,
    Reference,
    StrictJourneyRuntimeDTO,
    canonical_payload_hash,
)

REFETCH_AND_VERIFY_ACCOUNT_SOURCES = "REFETCH_AND_VERIFY_ACCOUNT_SOURCES"
SOURCE_VERIFICATION = "SOURCE_VERIFICATION"

CandidateObservationRef = Annotated[
    str,
    Field(
        pattern=(
            r"^search-candidate-observation:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
SearchRunRef = Annotated[
    str,
    Field(
        pattern=(
            r"^search-run:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
TeamWorkItemRef = Annotated[
    str,
    Field(
        pattern=(
            r"^team-work-item:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
SourceFetchAttemptRef = Annotated[
    str,
    Field(
        pattern=(
            r"^source-fetch-attempt:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]
SourceEvidenceSnapshotRef = Annotated[
    str,
    Field(
        pattern=(
            r"^source-evidence-snapshot:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        )
    ),
]


class SourceVerifierWorkItemInputV2(StrictJourneyRuntimeDTO):
    """Control-plane input for one REFETCH_AND_VERIFY_ACCOUNT_SOURCES WorkItem.

    Only refs and opaque locators cross this boundary.  No candidate text,
    snippet or contact data is carried here.
    """

    schema_version: Literal["showra.growth.source-verifier-work-item.v2"] = (
        "showra.growth.source-verifier-work-item.v2"
    )
    organization_id: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    account_researcher_work_item_ref: TeamWorkItemRef
    source_locator_refs: tuple[Reference, ...]
    source_policy_version: str
    max_attempts: int = Field(default=3, ge=1, le=5)
    deadline_seconds: int = Field(default=300, ge=60, le=900)


class SourceVerifierPredicateProposalV2(StrictJourneyRuntimeDTO):
    """Per-predicate proposal from the verifier agent.

    ``status`` is only a proposal: final predicate values are computed
    deterministically by the qualification gate from verified receipts.
    """

    predicate: Literal[
        "LEGAL_ENTITY_IDENTITY",
        "DIRECT_ACCOUNT_RELATIONSHIP",
        "CHANNEL_AVAILABILITY",
    ]
    status: Literal["SUPPORTED", "UNKNOWN", "CONFLICTED"]
    reason_codes: tuple[ReasonCode, ...] = ()


class SourceVerificationArtifactV2(StrictJourneyRuntimeDTO):
    """Artifact written by the SourceVerifier WorkItem.

    Contains only refs, hashes, predicate proposals and reason codes.
    """

    schema_version: Literal["showra.growth.source-verification-artifact.v2"] = (
        "showra.growth.source-verification-artifact.v2"
    )
    organization_id: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    source_fetch_attempt_refs: tuple[SourceFetchAttemptRef, ...]
    evidence_snapshot_refs: tuple[SourceEvidenceSnapshotRef, ...]
    evidence_content_hashes: tuple[ContentHash, ...]
    predicate_proposals: tuple[SourceVerifierPredicateProposalV2, ...]
    reason_codes: tuple[ReasonCode, ...] = ()


class SourceVerifierQualificationPredicateV3(StrEnum):
    """Runtime copy of the eight deterministic qualification predicates.

    The runtime package deliberately does not import the Django model enum.
    Keeping the complete, ordered set here makes omission fail validation
    before an Artifact can reach an application service.
    """

    LEGAL_ENTITY_STATUS = "LEGAL_ENTITY_STATUS"
    REGISTRATION_IDENTITY = "REGISTRATION_IDENTITY"
    OFFICIAL_DOMAIN_OWNERSHIP = "OFFICIAL_DOMAIN_OWNERSHIP"
    DIRECT_ACCOUNT_ROLE = "DIRECT_ACCOUNT_ROLE"
    ONE_HOP_DOWNSTREAM = "ONE_HOP_DOWNSTREAM"
    MAKE_OR_BUY = "MAKE_OR_BUY"
    ACTIVE_BUYER_SIGNAL = "ACTIVE_BUYER_SIGNAL"
    SIGNAL_FRESHNESS = "SIGNAL_FRESHNESS"


SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3 = tuple(SourceVerifierQualificationPredicateV3)


class SourceVerifierEvidenceStatusV3(StrEnum):
    """Status already assigned by the deterministic evidence-index builder."""

    SUPPORTS = "SUPPORTS"
    REFUTES = "REFUTES"
    CONFLICTED = "CONFLICTED"
    UNKNOWN = "UNKNOWN"


class SourceVerifierProposalStatusV3(StrEnum):
    """Non-authoritative Agent proposal; never a qualification grant."""

    SUPPORTED = "SUPPORTED"
    REFUTED = "REFUTED"
    CONFLICTED = "CONFLICTED"
    UNKNOWN = "UNKNOWN"


SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3 = {
    SourceVerifierProposalStatusV3.SUPPORTED: "FETCH_VERIFIED_EVIDENCE_SUPPORTS",
    SourceVerifierProposalStatusV3.REFUTED: "FETCH_VERIFIED_EVIDENCE_REFUTES",
    SourceVerifierProposalStatusV3.CONFLICTED: "FETCH_VERIFIED_EVIDENCE_CONFLICTED",
    SourceVerifierProposalStatusV3.UNKNOWN: "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
}


class SourceVerifierApplicationStatusV3(StrEnum):
    """Receipt status for the proposal-application boundary.

    ``PROPOSAL_RECORDED`` means only that the deterministic application port
    accepted an evidence-backed proposal for later domain evaluation.  It is
    not a legal-entity or buyer qualification decision.
    """

    PROPOSAL_RECORDED = "PROPOSAL_RECORDED"
    REJECTED_NO_FETCH_VERIFIED_EVIDENCE = "REJECTED_NO_FETCH_VERIFIED_EVIDENCE"


class SourceVerifierRunLimitsV3(StrictJourneyRuntimeDTO):
    max_candidates: Literal[1] = 1
    max_agent_turns: Literal[1] = 1
    max_model_requests: Literal[1] = 1
    max_tool_calls: Literal[0] = 0
    per_agent_input_tokens: int = Field(default=8192, ge=256, le=8192)
    per_agent_output_tokens: int = Field(default=4096, ge=256, le=4096)
    per_agent_total_tokens: int = Field(default=12288, ge=512, le=12288)
    deadline_seconds: int = Field(default=120, ge=30, le=300)
    # LIVE SourceVerifier is a one-shot child: an Activity completion loss must
    # not create a second provider/model attempt under a nominal one-request
    # budget. Idempotent persistence recovery is handled by the parent ledger.
    activity_attempts: int = Field(default=1, ge=1, le=5)

    @model_validator(mode="after")
    def total_token_budget_matches_component_ceilings(self) -> SourceVerifierRunLimitsV3:
        if not (
            max(self.per_agent_input_tokens, self.per_agent_output_tokens)
            <= self.per_agent_total_tokens
            <= self.per_agent_input_tokens + self.per_agent_output_tokens
        ):
            raise ValueError("total token limit must be bounded by input/output ceilings")
        return self


class SourceVerifierRunInputV3(StrictJourneyRuntimeDTO):
    """One-candidate LIVE verifier input containing only refs and hashes.

    Source documents, snippets, names, contact data and locator values cannot
    be represented.  The evidence index is loaded independently by an
    Activity after admission.
    """

    schema_version: Literal["showra.growth.source-verifier-run-input.v3"] = (
        "showra.growth.source-verifier-run-input.v3"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SOURCE_VERIFICATION"] = "LIVE_SOURCE_VERIFICATION"
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    study_ref: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    account_researcher_work_item_ref: TeamWorkItemRef
    source_verifier_work_item_ref: TeamWorkItemRef
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    source_policy_set_ref: Reference
    source_policy_set_hash: ContentHash
    prompt_bundle_version: Reference = "source-verifier-prompts-v3"
    model_bundle_version: Reference
    limits: SourceVerifierRunLimitsV3 = Field(default_factory=SourceVerifierRunLimitsV3)
    customer_side_effects_enabled: Literal[False] = False

    @model_validator(mode="after")
    def discovery_and_verification_work_items_are_separate(self) -> SourceVerifierRunInputV3:
        if self.account_researcher_work_item_ref == self.source_verifier_work_item_ref:
            raise ValueError("AccountResearcher and SourceVerifier WorkItems must be distinct")
        return self


class SourceVerifierRunAdmissionV3(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.source-verifier-run-admission.v3"] = (
        "showra.growth.source-verifier-run-admission.v3"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    study_ref: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    account_researcher_work_item_ref: TeamWorkItemRef
    source_verifier_work_item_ref: TeamWorkItemRef
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    source_policy_set_ref: Reference
    source_policy_set_hash: ContentHash
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    admitted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0


class SourceVerifierOfficialEvidenceExcerptV3(StrictJourneyRuntimeDTO):
    """A bounded official-source excerpt bound to one verified fetch receipt.

    This is the only source text that may cross the Agent boundary.  It is an
    excerpt, not a document body, and it carries an independent official-source
    verification ref.  ``receipt_bound_excerpt_hash`` is checked by the parent
    evidence ref because that model owns the fetch/snapshot/receipt lineage.
    """

    schema_version: Literal["showra.growth.source-verifier-official-excerpt.v3"] = (
        "showra.growth.source-verifier-official-excerpt.v3"
    )
    excerpt_ref: Reference
    excerpt_location: str = Field(min_length=1, max_length=128)
    excerpt_text: str = Field(min_length=1, max_length=800)
    official_source_verification_ref: Reference
    official_source_verification_hash: ContentHash
    official_source_verifier_version: Reference
    official_source_verified: Literal[True] = True
    receipt_bound_excerpt_hash: ContentHash

    @field_validator("excerpt_location", "excerpt_text")
    @classmethod
    def bounded_text_is_canonical(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("official evidence excerpt fields must be stripped")
        if any(ord(character) < 32 and character not in "\n\t" for character in value):
            raise ValueError("official evidence excerpts cannot contain control characters")
        return value


def source_verifier_receipt_bound_excerpt_hash_v3(
    *,
    source_fetch_attempt_ref: str,
    evidence_snapshot_ref: str,
    evidence_content_hash: str,
    provider_receipt_payload_hash: str,
    receipt_verification_hash: str,
    excerpt: SourceVerifierOfficialEvidenceExcerptV3,
) -> str:
    """Bind an official excerpt to the exact fetched and verified snapshot."""

    return canonical_payload_hash(
        {
            "schema_version": "showra.growth.source-verifier-receipt-bound-excerpt.v3",
            "source_fetch_attempt_ref": source_fetch_attempt_ref,
            "evidence_snapshot_ref": evidence_snapshot_ref,
            "evidence_content_hash": evidence_content_hash,
            "provider_receipt_payload_hash": provider_receipt_payload_hash,
            "receipt_verification_hash": receipt_verification_hash,
            "excerpt_ref": excerpt.excerpt_ref,
            "excerpt_location": excerpt.excerpt_location,
            "excerpt_text": excerpt.excerpt_text,
            "official_source_verification_ref": excerpt.official_source_verification_ref,
            "official_source_verification_hash": excerpt.official_source_verification_hash,
            "official_source_verifier_version": excerpt.official_source_verifier_version,
            "official_source_verified": excerpt.official_source_verified,
        }
    )


class SourceVerifierEvidenceRefV3(StrictJourneyRuntimeDTO):
    """A receipt-verified snapshot ref with an optional bounded official excerpt."""

    source_fetch_attempt_ref: SourceFetchAttemptRef
    evidence_snapshot_ref: SourceEvidenceSnapshotRef
    evidence_content_hash: ContentHash
    provider_binding_ref: Reference
    provider_config_hash: ContentHash
    source_policy_hash: ContentHash
    provider_receipt_ref: Reference
    provider_receipt_payload_hash: ContentHash
    receipt_verification_ref: Reference
    receipt_verification_hash: ContentHash
    receipt_verifier_version: Reference
    receipt_verified_at: AwareDatetime
    fetch_receipt_verified: Literal[True] = True
    official_excerpt: SourceVerifierOfficialEvidenceExcerptV3 | None = None

    @model_validator(mode="after")
    def official_excerpt_is_bound_to_verified_receipt(self) -> SourceVerifierEvidenceRefV3:
        if self.official_excerpt is None:
            return self
        expected_hash = source_verifier_receipt_bound_excerpt_hash_v3(
            source_fetch_attempt_ref=self.source_fetch_attempt_ref,
            evidence_snapshot_ref=self.evidence_snapshot_ref,
            evidence_content_hash=self.evidence_content_hash,
            provider_receipt_payload_hash=self.provider_receipt_payload_hash,
            receipt_verification_hash=self.receipt_verification_hash,
            excerpt=self.official_excerpt,
        )
        if self.official_excerpt.receipt_bound_excerpt_hash != expected_hash:
            raise ValueError("official evidence excerpt is not bound to its verified receipt")
        return self


class SourceVerifierPredicateEvidenceIndexV3(StrictJourneyRuntimeDTO):
    predicate: SourceVerifierQualificationPredicateV3
    evidence_status: SourceVerifierEvidenceStatusV3
    evidence: tuple[SourceVerifierEvidenceRefV3, ...] = Field(default=(), max_length=12)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def non_unknown_status_requires_evidence(self) -> SourceVerifierPredicateEvidenceIndexV3:
        refs = tuple(item.evidence_snapshot_ref for item in self.evidence)
        if len(refs) != len(set(refs)):
            raise ValueError("predicate evidence snapshot refs must be unique")
        if self.evidence_status != SourceVerifierEvidenceStatusV3.UNKNOWN and not self.evidence:
            raise ValueError("a non-UNKNOWN evidence status requires receipt-verified evidence")
        return self


def source_verifier_evidence_index_hash_v3(
    *,
    organization_id: str,
    candidate_observation_ref: str,
    search_run_ref: str,
    evidence_index_ref: str,
    source_policy_set_ref: str,
    source_policy_set_hash: str,
    predicate_evidence: tuple[SourceVerifierPredicateEvidenceIndexV3, ...],
    reason_codes: tuple[str, ...],
) -> str:
    """Hash the complete evidence-index identity, policy and predicate payload."""

    return canonical_payload_hash(
        {
            "schema_version": "showra.growth.source-verifier-evidence-index.v3",
            "organization_id": organization_id,
            "candidate_observation_ref": candidate_observation_ref,
            "search_run_ref": search_run_ref,
            "evidence_index_ref": evidence_index_ref,
            "source_policy_set_ref": source_policy_set_ref,
            "source_policy_set_hash": source_policy_set_hash,
            "predicate_evidence": [item.model_dump(mode="json") for item in predicate_evidence],
            "reason_codes": list(reason_codes),
        }
    )


class SourceVerifierEvidenceIndexV3(StrictJourneyRuntimeDTO):
    """Bounded semantic index prepared outside the Agent model request."""

    schema_version: Literal["showra.growth.source-verifier-evidence-index.v3"] = (
        "showra.growth.source-verifier-evidence-index.v3"
    )
    organization_id: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    source_policy_set_ref: Reference
    source_policy_set_hash: ContentHash
    predicate_evidence: tuple[SourceVerifierPredicateEvidenceIndexV3, ...] = Field(
        min_length=8,
        max_length=8,
    )
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    raw_document_count: Literal[0] = 0
    contact_record_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def complete_ordered_predicate_index(self) -> SourceVerifierEvidenceIndexV3:
        predicates = tuple(item.predicate for item in self.predicate_evidence)
        if predicates != SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3:
            raise ValueError("evidence index must contain the ordered complete predicate set")
        expected_hash = source_verifier_evidence_index_hash_v3(
            organization_id=self.organization_id,
            candidate_observation_ref=self.candidate_observation_ref,
            search_run_ref=self.search_run_ref,
            evidence_index_ref=self.evidence_index_ref,
            source_policy_set_ref=self.source_policy_set_ref,
            source_policy_set_hash=self.source_policy_set_hash,
            predicate_evidence=self.predicate_evidence,
            reason_codes=self.reason_codes,
        )
        if self.evidence_index_hash != expected_hash:
            raise ValueError("evidence index hash does not match its predicate entries")
        return self


class SourceVerifierAgentPredicateEvidenceV3(StrictJourneyRuntimeDTO):
    """Status-free official evidence made visible to the verifier model."""

    predicate: SourceVerifierQualificationPredicateV3
    evidence: tuple[SourceVerifierEvidenceRefV3, ...] = Field(default=(), max_length=12)

    @model_validator(mode="after")
    def only_official_excerpts_are_model_visible(self) -> SourceVerifierAgentPredicateEvidenceV3:
        if any(item.official_excerpt is None for item in self.evidence):
            raise ValueError("Agent-visible evidence must carry a verified official excerpt")
        return self


class SourceVerifierAgentEvidenceIndexV3(StrictJourneyRuntimeDTO):
    """A status-free semantic view of the hash-bound evidence index.

    Upstream ``evidence_status`` and reason codes are intentionally absent, so
    the SourceVerifier model must form its own proposal from official excerpts.
    """

    schema_version: Literal["showra.growth.source-verifier-agent-evidence-index.v3"] = (
        "showra.growth.source-verifier-agent-evidence-index.v3"
    )
    organization_id: Reference
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    source_policy_set_ref: Reference
    source_policy_set_hash: ContentHash
    predicate_evidence: tuple[SourceVerifierAgentPredicateEvidenceV3, ...] = Field(
        min_length=8,
        max_length=8,
    )

    @model_validator(mode="after")
    def complete_bounded_semantic_view(self) -> SourceVerifierAgentEvidenceIndexV3:
        predicates = tuple(item.predicate for item in self.predicate_evidence)
        if predicates != SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3:
            raise ValueError("Agent evidence must contain the ordered complete predicate set")
        excerpts = tuple(
            evidence.official_excerpt
            for item in self.predicate_evidence
            for evidence in item.evidence
        )
        if len(excerpts) > 16:
            raise ValueError("Agent evidence exceeds the bounded excerpt count")
        if sum(len(excerpt.excerpt_text) for excerpt in excerpts if excerpt is not None) > 6400:
            raise ValueError("Agent evidence exceeds the bounded excerpt text size")
        return self


def source_verifier_agent_evidence_index_v3(
    evidence_index: SourceVerifierEvidenceIndexV3,
) -> SourceVerifierAgentEvidenceIndexV3:
    """Remove upstream semantic statuses/reasons before the model request."""

    return SourceVerifierAgentEvidenceIndexV3(
        organization_id=evidence_index.organization_id,
        candidate_observation_ref=evidence_index.candidate_observation_ref,
        search_run_ref=evidence_index.search_run_ref,
        evidence_index_ref=evidence_index.evidence_index_ref,
        evidence_index_hash=evidence_index.evidence_index_hash,
        source_policy_set_ref=evidence_index.source_policy_set_ref,
        source_policy_set_hash=evidence_index.source_policy_set_hash,
        predicate_evidence=tuple(
            SourceVerifierAgentPredicateEvidenceV3(
                predicate=item.predicate,
                evidence=tuple(
                    evidence for evidence in item.evidence if evidence.official_excerpt is not None
                ),
            )
            for item in evidence_index.predicate_evidence
        ),
    )


class SourceVerifierAgentInputV3(StrictJourneyRuntimeDTO):
    """Only receipt-bound official excerpts, refs and hashes reach the Agent."""

    schema_version: Literal["showra.growth.source-verifier-agent-input.v3"] = (
        "showra.growth.source-verifier-agent-input.v3"
    )
    organization_id: Reference
    team_run_id: Reference
    source_verifier_work_item_ref: TeamWorkItemRef
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    evidence_index: SourceVerifierAgentEvidenceIndexV3
    allowed_reason_codes: tuple[ReasonCode, ...] = Field(min_length=4, max_length=8)


class SourceVerifierSemanticPredicateDecisionV3(StrictJourneyRuntimeDTO):
    """One model-owned semantic judgment with local, non-secret evidence ordinals."""

    predicate: SourceVerifierQualificationPredicateV3
    status: SourceVerifierProposalStatusV3
    evidence_ordinals: tuple[int, ...] = Field(
        max_length=12,
        description=(
            "仅引用当前 predicate 输入 evidence 数组的零基序号，必须严格递增且不重复。"
            "UNKNOWN 必须为空数组；其他状态至少一个序号。禁止输出 ref、hash 或占位值。"
        ),
    )

    @model_validator(mode="after")
    def semantic_status_has_bounded_citations(
        self,
    ) -> SourceVerifierSemanticPredicateDecisionV3:
        if any(value < 0 or value > 11 for value in self.evidence_ordinals):
            raise ValueError("semantic evidence ordinal is outside the bounded predicate input")
        if tuple(sorted(set(self.evidence_ordinals))) != self.evidence_ordinals:
            raise ValueError("semantic evidence ordinals must be unique and strictly ordered")
        if self.status == SourceVerifierProposalStatusV3.UNKNOWN:
            if self.evidence_ordinals:
                raise ValueError("UNKNOWN semantic decision cannot cite evidence")
        elif not self.evidence_ordinals:
            raise ValueError("non-UNKNOWN semantic decision requires evidence ordinal")
        return self


class SourceVerifierSemanticDecisionSetV3(StrictJourneyRuntimeDTO):
    """Complete model output; deterministic code owns every ref/hash/reason code."""

    schema_version: Literal["showra.growth.source-verifier-semantic-decisions.v3"] = (
        "showra.growth.source-verifier-semantic-decisions.v3"
    )
    decisions: tuple[SourceVerifierSemanticPredicateDecisionV3, ...] = Field(
        min_length=8,
        max_length=8,
    )

    @model_validator(mode="after")
    def decisions_cover_the_fixed_predicate_order(self) -> SourceVerifierSemanticDecisionSetV3:
        if tuple(item.predicate for item in self.decisions) != (
            SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        ):
            raise ValueError("semantic decisions must contain all eight predicates in order")
        return self


def materialize_source_verification_artifact_v3(
    *,
    agent_input: SourceVerifierAgentInputV3,
    semantic_decisions: SourceVerifierSemanticDecisionSetV3,
) -> SourceVerificationArtifactV3:
    """Bind model semantics to exact receipt lineage without model-authored identifiers."""

    proposals: list[SourceVerifierPredicateProposalV3] = []
    aggregate_attempts: list[str] = []
    aggregate_snapshots: list[str] = []
    aggregate_hashes: list[str] = []
    for decision, predicate_input in zip(
        semantic_decisions.decisions,
        agent_input.evidence_index.predicate_evidence,
        strict=True,
    ):
        if decision.predicate != predicate_input.predicate:
            raise ValueError("semantic decision predicate does not match its evidence input")
        try:
            selected = tuple(
                predicate_input.evidence[index] for index in decision.evidence_ordinals
            )
        except IndexError as exc:
            raise ValueError(
                "semantic decision cited evidence outside its predicate input"
            ) from exc
        if any(item.official_excerpt is None for item in selected):
            raise ValueError("semantic decision cited evidence without an official excerpt")
        attempts = tuple(item.source_fetch_attempt_ref for item in selected)
        snapshots = tuple(item.evidence_snapshot_ref for item in selected)
        hashes = tuple(item.evidence_content_hash for item in selected)
        reason_code = SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3[decision.status]
        if reason_code not in agent_input.allowed_reason_codes:
            raise ValueError("semantic decision reason code is outside the frozen allowlist")
        proposals.append(
            SourceVerifierPredicateProposalV3(
                predicate=decision.predicate,
                status=decision.status,
                source_fetch_attempt_refs=attempts,
                evidence_snapshot_refs=snapshots,
                evidence_content_hashes=hashes,
                reason_codes=(reason_code,),
            )
        )
        aggregate_attempts.extend(attempts)
        aggregate_snapshots.extend(snapshots)
        aggregate_hashes.extend(hashes)
    top_level_reasons = (
        "SOURCE_VERIFIER_PROPOSAL_ONLY",
        "DETERMINISTIC_APPLICATION_REQUIRED",
    )
    if any(code not in agent_input.allowed_reason_codes for code in top_level_reasons):
        raise ValueError("artifact reason code is outside the frozen allowlist")
    return SourceVerificationArtifactV3(
        organization_id=agent_input.organization_id,
        team_run_id=agent_input.team_run_id,
        source_verifier_work_item_ref=agent_input.source_verifier_work_item_ref,
        candidate_observation_ref=agent_input.candidate_observation_ref,
        search_run_ref=agent_input.search_run_ref,
        evidence_index_ref=agent_input.evidence_index.evidence_index_ref,
        evidence_index_hash=agent_input.evidence_index.evidence_index_hash,
        prompt_bundle_version=agent_input.prompt_bundle_version,
        model_bundle_version=agent_input.model_bundle_version,
        source_fetch_attempt_refs=tuple(aggregate_attempts),
        evidence_snapshot_refs=tuple(aggregate_snapshots),
        evidence_content_hashes=tuple(aggregate_hashes),
        predicate_proposals=tuple(proposals),
        reason_codes=top_level_reasons,
    )


class SourceVerifierPredicateProposalV3(StrictJourneyRuntimeDTO):
    """One evidence-bound, non-authoritative qualification proposal."""

    predicate: SourceVerifierQualificationPredicateV3
    status: SourceVerifierProposalStatusV3
    source_fetch_attempt_refs: tuple[SourceFetchAttemptRef, ...] = Field(
        default=(),
        max_length=12,
    )
    evidence_snapshot_refs: tuple[SourceEvidenceSnapshotRef, ...] = Field(
        default=(),
        max_length=12,
    )
    evidence_content_hashes: tuple[ContentHash, ...] = Field(default=(), max_length=12)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def evidence_lineage_is_complete(self) -> SourceVerifierPredicateProposalV3:
        lengths = {
            len(self.source_fetch_attempt_refs),
            len(self.evidence_snapshot_refs),
            len(self.evidence_content_hashes),
        }
        if len(lengths) != 1:
            raise ValueError("attempt, snapshot and evidence hash tuples must align")
        if len(set(self.evidence_snapshot_refs)) != len(self.evidence_snapshot_refs):
            raise ValueError("predicate proposal evidence refs must be unique")
        if self.status != SourceVerifierProposalStatusV3.UNKNOWN and not (
            self.evidence_snapshot_refs
        ):
            raise ValueError("a non-UNKNOWN proposal requires receipt-verified evidence refs")
        expected_reasons = (SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3[self.status],)
        if self.reason_codes != expected_reasons:
            raise ValueError("predicate proposal reason code must match its exact status")
        return self


class SourceVerificationArtifactV3(StrictJourneyRuntimeDTO):
    """SourceVerifier output: proposals and provenance, never verified facts."""

    schema_version: Literal["showra.growth.source-verification-artifact.v3"] = (
        "showra.growth.source-verification-artifact.v3"
    )
    organization_id: Reference
    team_run_id: Reference
    source_verifier_work_item_ref: TeamWorkItemRef
    candidate_observation_ref: CandidateObservationRef
    search_run_ref: SearchRunRef
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    source_fetch_attempt_refs: tuple[SourceFetchAttemptRef, ...] = Field(
        max_length=96,
        description=(
            "必填；按 predicate_proposals 顺序拼接每项 source_fetch_attempt_refs，"
            "没有引用时必须输出空数组。"
        ),
    )
    evidence_snapshot_refs: tuple[SourceEvidenceSnapshotRef, ...] = Field(
        max_length=96,
        description=(
            "必填；按 predicate_proposals 顺序拼接每项 evidence_snapshot_refs，"
            "没有引用时必须输出空数组。"
        ),
    )
    evidence_content_hashes: tuple[ContentHash, ...] = Field(
        max_length=96,
        description=(
            "必填；按 predicate_proposals 顺序拼接每项 evidence_content_hashes，"
            "没有引用时必须输出空数组。"
        ),
    )
    predicate_proposals: tuple[SourceVerifierPredicateProposalV3, ...] = Field(
        min_length=8,
        max_length=8,
    )
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    raw_document_count: Literal[0] = 0
    contact_record_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    domain_write_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def complete_ordered_evidence_bound_proposals(self) -> SourceVerificationArtifactV3:
        predicates = tuple(item.predicate for item in self.predicate_proposals)
        if predicates != SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3:
            raise ValueError("artifact must contain the ordered complete predicate set")
        attempts = tuple(
            ref for item in self.predicate_proposals for ref in item.source_fetch_attempt_refs
        )
        snapshots = tuple(
            ref for item in self.predicate_proposals for ref in item.evidence_snapshot_refs
        )
        hashes = tuple(
            value for item in self.predicate_proposals for value in item.evidence_content_hashes
        )
        if (
            self.source_fetch_attempt_refs != attempts
            or self.evidence_snapshot_refs != snapshots
            or self.evidence_content_hashes != hashes
        ):
            raise ValueError("artifact aggregate evidence lineage must equal its proposals")
        if self.reason_codes != (
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
        ):
            raise ValueError("artifact reason codes must preserve the proposal-only boundary")
        return self


def assert_source_verifier_artifact_evidence_boundary_v3(
    artifact: SourceVerificationArtifactV3,
    evidence_index: SourceVerifierEvidenceIndexV3,
) -> None:
    """Validate proposal lineage without replacing the Agent's semantic judgment.

    The deterministic boundary checks identity, complete predicate coverage,
    exact status/reason pairing and that every cited tuple belongs to the same
    predicate's receipt-bound official evidence.  It deliberately does *not*
    compare proposal status with the upstream evidence-index status.
    """

    if (
        artifact.organization_id != evidence_index.organization_id
        or artifact.candidate_observation_ref != evidence_index.candidate_observation_ref
        or artifact.search_run_ref != evidence_index.search_run_ref
        or artifact.evidence_index_ref != evidence_index.evidence_index_ref
        or artifact.evidence_index_hash != evidence_index.evidence_index_hash
    ):
        raise ValueError("artifact evidence-index lineage does not match")

    for proposal, indexed in zip(
        artifact.predicate_proposals,
        evidence_index.predicate_evidence,
        strict=True,
    ):
        if proposal.predicate != indexed.predicate:
            raise ValueError("artifact predicate order does not match the evidence index")
        expected_reasons = (SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3[proposal.status],)
        if proposal.reason_codes != expected_reasons:
            raise ValueError("artifact proposal status and reason code disagree")

        eligible_lineage = tuple(
            (
                item.source_fetch_attempt_ref,
                item.evidence_snapshot_ref,
                item.evidence_content_hash,
            )
            for item in indexed.evidence
            if item.official_excerpt is not None
        )
        proposed_lineage = tuple(
            zip(
                proposal.source_fetch_attempt_refs,
                proposal.evidence_snapshot_refs,
                proposal.evidence_content_hashes,
                strict=True,
            )
        )
        if any(item not in eligible_lineage for item in proposed_lineage):
            raise ValueError("artifact cites evidence outside its official input excerpts")
        proposed_set = set(proposed_lineage)
        canonical_subset = tuple(item for item in eligible_lineage if item in proposed_set)
        if proposed_lineage != canonical_subset:
            raise ValueError("artifact evidence citations must preserve canonical input order")


class SourceVerificationArtifactWriteV3(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.source-verification-artifact-write.v3"] = (
        "showra.growth.source-verification-artifact-write.v3"
    )
    organization_id: Reference
    team_id: Reference
    team_run_id: Reference
    source_verifier_work_item_ref: TeamWorkItemRef
    candidate_observation_ref: CandidateObservationRef
    structured_output: SourceVerificationArtifactV3
    content_hash: ContentHash
    idempotency_key: Reference
    domain_write_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def output_matches_envelope(self) -> SourceVerificationArtifactWriteV3:
        output = self.structured_output
        if (
            output.organization_id != self.organization_id
            or output.team_run_id != self.team_run_id
            or output.source_verifier_work_item_ref != self.source_verifier_work_item_ref
            or output.candidate_observation_ref != self.candidate_observation_ref
            or canonical_payload_hash(output) != self.content_hash
        ):
            raise ValueError("source verification output does not match its write envelope")
        return self


class SourceVerificationArtifactRefV3(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.source-verification-artifact-ref.v3"] = (
        "showra.growth.source-verification-artifact-ref.v3"
    )
    organization_id: Reference
    team_run_id: Reference
    source_verifier_work_item_ref: TeamWorkItemRef
    candidate_observation_ref: CandidateObservationRef
    artifact_ref: Reference
    content_hash: ContentHash
    persisted: Literal[True] = True
    domain_write_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0


class SourceVerifierApplicationRequestV3(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.source-verifier-application-request.v3"] = (
        "showra.growth.source-verifier-application-request.v3"
    )
    organization_id: Reference
    team_run_id: Reference
    candidate_observation_ref: CandidateObservationRef
    artifact_ref: Reference
    artifact_content_hash: ContentHash
    idempotency_key: Reference


class SourceVerifierApplicationReceiptV3(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.source-verifier-application-receipt.v3"] = (
        "showra.growth.source-verifier-application-receipt.v3"
    )
    organization_id: Reference
    team_run_id: Reference
    candidate_observation_ref: CandidateObservationRef
    artifact_ref: Reference
    artifact_content_hash: ContentHash
    application_ref: Reference
    status: SourceVerifierApplicationStatusV3
    proposal_application_recorded: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    qualification_grant_count: Literal[0] = 0
    domain_write_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def application_status_matches_recorded_flag(self) -> SourceVerifierApplicationReceiptV3:
        expected = self.status == SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
        if self.proposal_application_recorded != expected:
            raise ValueError("application status and recorded flag disagree")
        return self


class SourceVerifierAgentUsageV3(StrictJourneyRuntimeDTO):
    requests: Literal[1] = 1
    input_tokens: int = Field(ge=0, le=8192)
    output_tokens: int = Field(ge=0, le=4096)
    total_tokens: int = Field(ge=0, le=12288)
    tool_calls: Literal[0] = 0

    @model_validator(mode="after")
    def total_matches_input_and_output(self) -> SourceVerifierAgentUsageV3:
        if self.total_tokens != self.input_tokens + self.output_tokens:
            raise ValueError("SourceVerifier total tokens must equal input plus output")
        return self


class SourceVerifierRunResultV3(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.source-verifier-run-result.v3"] = (
        "showra.growth.source-verifier-run-result.v3"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SOURCE_VERIFICATION"] = "LIVE_SOURCE_VERIFICATION"
    candidate_observation_ref: CandidateObservationRef
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    admission: SourceVerifierRunAdmissionV3
    artifact_ref: SourceVerificationArtifactRefV3 | None = None
    application_receipt: SourceVerifierApplicationReceiptV3 | None = None
    usage: SourceVerifierAgentUsageV3 | None = None
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def result_shape_matches_admission(self) -> SourceVerifierRunResultV3:
        downstream = (self.artifact_ref, self.application_receipt, self.usage)
        if self.admission.admitted:
            if any(value is None for value in downstream):
                raise ValueError(
                    "an admitted run requires artifact, application and usage receipts"
                )
        elif any(value is not None for value in downstream):
            raise ValueError("a blocked run cannot carry downstream receipts")
        return self
