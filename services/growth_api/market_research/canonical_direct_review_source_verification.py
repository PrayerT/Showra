"""Strict DB validator for the receipt-typed direct-review SourceVerifier Artifact.

This validator is additive to the legacy V3 validator.  It accepts an official
registry receipt only through the owner-applied identity bundle, and accepts a
canonical source-fetch receipt only through its V2 authority pin, immutable
snapshot span, and deterministic related-entity observation.  It never maps a
registry receipt to a fabricated ``SourceFetchAttempt``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NoReturn, Protocol
from uuid import UUID

from django.core.exceptions import ValidationError

from growth_runtime.canonical_direct_review_source_verifier_contracts import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1,
    CanonicalDirectReviewSourceVerificationArtifactV1,
    CanonicalSourceFetchRelatedReceiptBindingV1,
    JiangsuRegistryIdentityReceiptBindingV1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1,
    CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1,
    CanonicalRelatedTargetDiscoveryApplicationArtifactV1,
)
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.source_verifier_contracts import (
    REFETCH_AND_VERIFY_ACCOUNT_SOURCES,
    SourceVerifierProposalStatusV3,
)
from market_research.cninfo_issuer_profile_exact_operation import (
    CninfoIssuerProfileExactOperationConflict,
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    JiangsuOfficialRegistryExactOperationConflict,
    load_committed_jiangsu_official_registry_evidence_v1,
)
from market_research.models import (
    EMPTY_SHA256,
    CanonicalSourceFetchV2AuthorityPin,
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    PredicateOutcome,
    RelatedEntityObservationAttempt,
    RelatedEntityRelationType,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRun,
    SearchRunStatus,
    SourceEvidenceSnapshot,
)
from market_research.related_entity_observation_exact_operation import (
    RelatedEntityObservationExactOperationConflict,
    load_committed_related_entity_observation_v1,
)
from providers.live_search_contracts import LIVE_SEARCH_CONTRACT_VERSION
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    EpistemicClassification,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode


class CanonicalDirectReviewSourceVerificationError(ValueError):
    """Stable fail-closed reason at the additive Artifact boundary."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> NoReturn:
    raise CanonicalDirectReviewSourceVerificationError(reason_code, message)


class AppliedRegistryIdentityEvidenceV1(Protocol):
    organization_id: UUID
    registry_attempt_id: UUID
    registry_result_hash: str
    registry_document_hash: str
    profile_attempt_id: UUID
    profile_result_hash: str
    candidate_observation_id: UUID
    candidate_observation_hash: str
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    legal_entity_id: UUID
    legal_entity_identity_hash: str
    identity_bundle_id: UUID
    identity_bundle_hash: str
    receipt_lineage_kind: str
    official_domain_profile_hash: str


class CommittedRelatedTargetDiscoveryV1(Protocol):
    organization_id: UUID
    related_target_discovery_attempt_id: UUID
    receipt_ref: str
    result_hash: str
    authority_hash: str
    lineage_hash: str
    related_entity_observation_id: UUID
    related_entity_observation_result_hash: str
    source_study_id: UUID
    source_search_run_id: UUID
    source_search_run_query_hash: str
    source_candidate_observation_id: UUID
    source_candidate_observation_hash: str
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    source_text_span_set_hash: str
    source_span_ref: str
    source_span_text_hash: str
    target_search_run_id: UUID
    target_search_run_query_hash: str
    target_candidate_observation_id: UUID
    target_candidate_observation_hash: str
    target_profile_attempt_id: UUID
    target_profile_result_hash: str
    target_profile_allowlist_hash: str
    legal_name: str
    geographic_region: str
    official_domain_hint: str
    customer_side_effect_count: int
    external_write_count: int


@dataclass(frozen=True, slots=True)
class ValidatedCanonicalDirectReviewRelatedEvidenceV1:
    """Frozen cross-candidate evidence projection for one direct predicate."""

    source_search_run_id: UUID
    source_search_run_query_hash: str
    source_search_run_study_scope_hash: str
    source_candidate_observation_id: UUID
    source_candidate_observation_hash: str
    source_candidate_ref_set_hash: str
    target_candidate_observation_id: UUID
    target_candidate_observation_hash: str
    target_identity_bundle_id: UUID
    target_identity_bundle_hash: str
    evidence_snapshot_id: UUID
    evidence_snapshot_hash: str
    evidence_content_hash: str
    evidence_text_span_set_hash: str
    related_entity_observation_id: UUID
    related_entity_result_hash: str
    related_entity_target_mention_hash: str
    related_target_discovery_attempt_id: UUID
    related_target_discovery_result_hash: str
    related_target_discovery_authority_hash: str
    related_target_discovery_lineage_hash: str


@dataclass(frozen=True, slots=True)
class ValidatedCanonicalDirectReviewSourceVerificationV1:
    artifact: AgentArtifact
    predicate_outcomes: dict[str, str]
    evidence_by_predicate: dict[str, tuple[UUID, ...]]
    related_evidence_by_predicate: dict[
        str,
        ValidatedCanonicalDirectReviewRelatedEvidenceV1,
    ]


def _uuid_ref(value: str, *, prefix: str, reason_code: str) -> UUID:
    marker = f"{prefix}:"
    if not isinstance(value, str) or not value.startswith(marker):
        _fail(reason_code, f"expected one {prefix} ref")
    try:
        parsed = UUID(value.removeprefix(marker))
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            reason_code,
            f"{prefix} ref does not contain a UUID",
        ) from exc
    if value != f"{prefix}:{parsed}":
        _fail(reason_code, f"{prefix} ref is not canonical")
    return parsed


def _model_valid(instance: Any, *, reason_code: str) -> None:
    try:
        instance.full_clean()
    except ValidationError as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            reason_code,
            "a committed row no longer passes its immutable model contract",
        ) from exc


def _load_applied_identity(
    *,
    organization_id: UUID,
    registry_attempt_id: UUID,
    source_evidence_snapshot_id: UUID,
    legal_entity_id: UUID,
) -> AppliedRegistryIdentityEvidenceV1:
    try:
        from market_research.jiangsu_registry_identity_application import (
            load_applied_jiangsu_registry_identity_evidence_v1,
        )
    except ImportError as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_IDENTITY_APPLICATION_REQUIRED",
            "owner-backed Jiangsu identity application is not installed",
        ) from exc
    try:
        return load_applied_jiangsu_registry_identity_evidence_v1(
            organization_id=organization_id,
            registry_attempt_id=registry_attempt_id,
            source_evidence_snapshot_id=source_evidence_snapshot_id,
            legal_entity_id=legal_entity_id,
        )
    except ValueError as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_IDENTITY_APPLICATION_INVALID",
            "owner-backed Jiangsu identity evidence failed revalidation",
        ) from exc


def _load_related_target_discovery(
    *,
    organization_id: UUID,
    related_target_discovery_attempt_id: UUID,
    target_candidate_observation_id: UUID,
) -> CommittedRelatedTargetDiscoveryV1:
    try:
        from market_research.related_target_discovery_exact_operation import (
            load_committed_related_target_discovery_v1,
        )
    except ImportError as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_TARGET_DISCOVERY_RECEIPT_REQUIRED",
            "observation-bound target discovery exact operation is not installed",
        ) from exc
    try:
        return load_committed_related_target_discovery_v1(
            organization_id=organization_id,
            related_target_discovery_attempt_id=(related_target_discovery_attempt_id),
            target_candidate_observation_id=target_candidate_observation_id,
        )
    except ValueError as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_TARGET_DISCOVERY_RECEIPT_INVALID",
            "observation-bound target discovery receipt failed revalidation",
        ) from exc


def _identity_binding_rows(
    *,
    organization_id: UUID,
    candidate: SearchCandidateObservation,
    entity: LegalEntityIdentity,
    binding: JiangsuRegistryIdentityReceiptBindingV1,
    evaluated_at: datetime,
) -> SourceEvidenceSnapshot:
    registry_attempt_id = _uuid_ref(
        binding.registry_attempt_ref,
        prefix="jiangsu-official-registry-attempt",
        reason_code="DIRECT_REVIEW_REGISTRY_ATTEMPT_REF_INVALID",
    )
    profile_attempt_id = _uuid_ref(
        binding.issuer_profile_attempt_ref,
        prefix="cninfo-issuer-profile-attempt",
        reason_code="DIRECT_REVIEW_PROFILE_ATTEMPT_REF_INVALID",
    )
    bundle_id = _uuid_ref(
        binding.identity_bundle_ref,
        prefix="legal-entity-identity-evidence-bundle",
        reason_code="DIRECT_REVIEW_IDENTITY_BUNDLE_REF_INVALID",
    )
    entity_id = _uuid_ref(
        binding.legal_entity_ref,
        prefix="legal-entity-identity",
        reason_code="DIRECT_REVIEW_LEGAL_ENTITY_REF_INVALID",
    )
    snapshot_id = _uuid_ref(
        binding.evidence_snapshot_ref,
        prefix="source-evidence-snapshot",
        reason_code="DIRECT_REVIEW_REGISTRY_SNAPSHOT_REF_INVALID",
    )
    if entity_id != entity.id:
        _fail(
            "DIRECT_REVIEW_LEGAL_ENTITY_REF_MISMATCH",
            "identity binding crossed the evaluated legal entity",
        )
    try:
        snapshot = SourceEvidenceSnapshot.objects.select_for_update(of=("self",)).get(
            id=snapshot_id,
            organization_id=organization_id,
            candidate_observation=candidate,
            official_registry_attempt_id=registry_attempt_id,
            source_fetch_attempt__isnull=True,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        bundle = (
            LegalEntityIdentityEvidenceBundle.objects.select_for_update(of=("self",))
            .select_related(
                "candidate_observation",
                "legal_entity",
                "registry_snapshot",
                "registry_attempt",
                "issuer_profile_attempt",
            )
            .get(
                id=bundle_id,
                organization_id=organization_id,
                candidate_observation=candidate,
                legal_entity=entity,
                registry_snapshot=snapshot,
                registry_attempt_id=registry_attempt_id,
                issuer_profile_attempt_id=profile_attempt_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
    except (
        SourceEvidenceSnapshot.DoesNotExist,
        LegalEntityIdentityEvidenceBundle.DoesNotExist,
    ) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_IDENTITY_ROWS_NOT_FOUND",
            "identity receipt rows are absent or outside the candidate scope",
        ) from exc
    registry_attempt = snapshot.official_registry_attempt
    if registry_attempt is None:
        _fail(
            "DIRECT_REVIEW_REGISTRY_ATTEMPT_REQUIRED",
            "registry snapshot lost its official exact-operation receipt",
        )
    try:
        applied = _load_applied_identity(
            organization_id=organization_id,
            registry_attempt_id=registry_attempt_id,
            source_evidence_snapshot_id=snapshot.id,
            legal_entity_id=entity.id,
        )
        registry = load_committed_jiangsu_official_registry_evidence_v1(
            organization_id=organization_id,
            registry_attempt_id=registry_attempt_id,
        )
        profile = load_committed_cninfo_issuer_profile_evidence_v1(
            organization_id=organization_id,
            profile_attempt_id=profile_attempt_id,
            candidate_observation_id=candidate.id,
        )
    except CanonicalDirectReviewSourceVerificationError:
        raise
    except (
        JiangsuOfficialRegistryExactOperationConflict,
        CninfoIssuerProfileExactOperationConflict,
    ) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_IDENTITY_EXACT_RECEIPT_INVALID",
            "registry/profile exact consumer rejected the bound receipt",
        ) from exc

    applied_values: Mapping[str, object] = {
        "organization_id": organization_id,
        "registry_attempt_id": registry_attempt_id,
        "registry_result_hash": binding.registry_result_hash,
        "registry_document_hash": binding.registry_document_hash,
        "profile_attempt_id": profile_attempt_id,
        "profile_result_hash": binding.issuer_profile_result_hash,
        "candidate_observation_id": candidate.id,
        "candidate_observation_hash": candidate.observation_hash,
        "source_evidence_snapshot_id": snapshot.id,
        "source_evidence_snapshot_hash": binding.evidence_snapshot_hash,
        "legal_entity_id": entity.id,
        "legal_entity_identity_hash": binding.legal_entity_hash,
        "identity_bundle_id": bundle.id,
        "identity_bundle_hash": binding.identity_bundle_hash,
        "receipt_lineage_kind": "JIANGSU_OFFICIAL_REGISTRY",
        "official_domain_profile_hash": binding.issuer_profile_allowlist_hash,
    }
    if any(getattr(applied, key, None) != value for key, value in applied_values.items()):
        _fail(
            "DIRECT_REVIEW_IDENTITY_APPLICATION_MISMATCH",
            "owner identity application differs from Artifact refs or hashes",
        )
    for instance, reason_code in (
        (registry_attempt, "DIRECT_REVIEW_REGISTRY_ATTEMPT_INVALID"),
        (snapshot, "DIRECT_REVIEW_REGISTRY_SNAPSHOT_INVALID"),
        (bundle, "DIRECT_REVIEW_IDENTITY_BUNDLE_INVALID"),
        (entity, "DIRECT_REVIEW_LEGAL_ENTITY_INVALID"),
    ):
        _model_valid(instance, reason_code=reason_code)
    if (
        binding.receipt_lineage_kind != "JIANGSU_OFFICIAL_REGISTRY"
        or registry_attempt.id != registry_attempt_id
        or registry_attempt.organization_id != organization_id
        or registry_attempt.candidate_observation_id != candidate.id
        or registry_attempt.issuer_profile_attempt_id != profile_attempt_id
        or registry_attempt.status != SearchAttemptStatus.SUCCEEDED
        or registry_attempt.completed_at is None
        or registry_attempt.completed_at > evaluated_at
        or not registry_attempt.provider_receipt_verified
        or registry_attempt.result_hash != binding.registry_result_hash
        or registry_attempt.registry_document_hash != binding.registry_document_hash
        or registry_attempt.provider_receipt_payload_hash != binding.registry_provider_receipt_hash
        or registry_attempt.request_hash != binding.registry_request_hash
        or registry_attempt.authority_ref != binding.registry_authority_ref
        or registry_attempt.authority_hash != binding.registry_authority_hash
        or registry_attempt.source_id != binding.registry_source_id
        or registry_attempt.source_policy_hash != binding.registry_source_policy_hash
        or registry_attempt.customer_side_effects
        or registry_attempt.customer_write_operations
        or registry.registry_result_hash != binding.registry_result_hash
        or registry.registry_document_hash != binding.registry_document_hash
        or registry.authority_hash != binding.registry_authority_hash
        or registry.profile_attempt_id != profile_attempt_id
        or registry.profile_result_hash != binding.issuer_profile_result_hash
        or registry.candidate_observation_id != candidate.id
        or registry.candidate_observation_hash != candidate.observation_hash
        or profile.profile_result_hash != binding.issuer_profile_result_hash
        or profile.result.request_hash != binding.issuer_profile_request_hash
        or profile.result.allowlisted_profile_hash != binding.issuer_profile_allowlist_hash
        or profile.candidate_observation_id != candidate.id
        or profile.candidate_observation_hash != candidate.observation_hash
        or profile.result.semantic_grants != ()
        or registry.result.semantic_grants != ()
        or snapshot.receipt_lineage_kind != EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY
        or snapshot.official_registry_attempt_id != registry_attempt_id
        or snapshot.source_fetch_attempt_id is not None
        or snapshot.snapshot_hash != binding.evidence_snapshot_hash
        or snapshot.source_content_hash != binding.evidence_content_hash
        or snapshot.source_content_hash != binding.registry_document_hash
        or snapshot.source_document_hash != binding.registry_document_hash
        or snapshot.sanitized_content_hash != binding.registry_document_hash
        or snapshot.text_span_documents != []
        or snapshot.text_span_set_hash != EMPTY_SHA256
        or snapshot.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
        or not snapshot.fetch_receipt_verified
        or snapshot.personal_data_present
        or snapshot.captured_at > evaluated_at
        or (snapshot.expires_at is not None and snapshot.expires_at <= evaluated_at)
        or bundle.application_hash != binding.identity_bundle_hash
        or bundle.registry_result_hash != binding.registry_result_hash
        or bundle.registry_document_hash != binding.registry_document_hash
        or bundle.issuer_profile_result_hash != binding.issuer_profile_result_hash
        or bundle.issuer_profile_allowlist_hash != binding.issuer_profile_allowlist_hash
        or bundle.registry_snapshot_hash != binding.evidence_snapshot_hash
        or bundle.legal_entity_hash != binding.legal_entity_hash
        or bundle.applied_at > evaluated_at
        or bundle.customer_side_effects
        or bundle.customer_write_operations
        or entity.identity_hash != binding.legal_entity_hash
        or entity.verification_evidence_id != snapshot.id
        or candidate.resolved_identity_id != entity.id
        or profile.result.legal_name != entity.legal_name
        or profile.result.geographic_region != entity.jurisdiction
        or profile.result.official_domain_hint != entity.official_domain
        or registry.result.legal_name != entity.legal_name
        or registry.result.registration_identifier != entity.registration_identifier
        or registry.result.jurisdiction != entity.jurisdiction
        or registry.result.operating_status != entity.operating_status
        or registry.result.captured_at > evaluated_at
        or profile.result.captured_at > evaluated_at
    ):
        _fail(
            "DIRECT_REVIEW_IDENTITY_RECEIPT_MISMATCH",
            "registry/profile/bundle/snapshot identity lineage drifted",
        )
    return snapshot


def _source_fetch_binding_rows(
    *,
    organization_id: UUID,
    target_run: SearchRun,
    target_candidate: SearchCandidateObservation,
    target_entity: LegalEntityIdentity,
    target_identity_binding: JiangsuRegistryIdentityReceiptBindingV1,
    binding: CanonicalSourceFetchRelatedReceiptBindingV1,
    evaluated_at: datetime,
) -> tuple[
    SourceEvidenceSnapshot,
    ValidatedCanonicalDirectReviewRelatedEvidenceV1,
]:
    source_run_id = _uuid_ref(
        binding.source_search_run_ref,
        prefix="search-run",
        reason_code="DIRECT_REVIEW_SOURCE_SEARCH_RUN_REF_INVALID",
    )
    source_candidate_id = _uuid_ref(
        binding.source_candidate_observation_ref,
        prefix="search-candidate-observation",
        reason_code="DIRECT_REVIEW_SOURCE_CANDIDATE_REF_INVALID",
    )
    attempt_id = _uuid_ref(
        binding.source_fetch_attempt_ref,
        prefix="source-fetch-attempt",
        reason_code="DIRECT_REVIEW_SOURCE_FETCH_ATTEMPT_REF_INVALID",
    )
    authority_pin_id = _uuid_ref(
        binding.source_fetch_authority_pin_ref,
        prefix="canonical-source-fetch-v2-authority-pin",
        reason_code="DIRECT_REVIEW_SOURCE_FETCH_PIN_REF_INVALID",
    )
    snapshot_id = _uuid_ref(
        binding.evidence_snapshot_ref,
        prefix="source-evidence-snapshot",
        reason_code="DIRECT_REVIEW_ORIGIN_SNAPSHOT_REF_INVALID",
    )
    related_id = _uuid_ref(
        binding.related_entity_observation_ref,
        prefix="related-entity-observation-attempt",
        reason_code="DIRECT_REVIEW_RELATED_OBSERVATION_REF_INVALID",
    )
    target_discovery_id = _uuid_ref(
        binding.related_target_discovery_attempt_ref,
        prefix="related-target-discovery-attempt",
        reason_code="DIRECT_REVIEW_TARGET_DISCOVERY_REF_INVALID",
    )
    try:
        source_run = (
            SearchRun.objects.select_for_update(of=("self",))
            .select_related("study")
            .get(
                id=source_run_id,
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        source_candidate = SearchCandidateObservation.objects.select_for_update(of=("self",)).get(
            id=source_candidate_id,
            organization_id=organization_id,
            search_run=source_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        snapshot = (
            SourceEvidenceSnapshot.objects.select_for_update(of=("self",))
            .select_related("source_fetch_attempt")
            .get(
                id=snapshot_id,
                organization_id=organization_id,
                candidate_observation=source_candidate,
                source_fetch_attempt_id=attempt_id,
                official_registry_attempt__isnull=True,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        authority_pin = CanonicalSourceFetchV2AuthorityPin.objects.select_for_update(
            of=("self",)
        ).get(
            id=authority_pin_id,
            organization_id=organization_id,
            source_fetch_attempt_id=attempt_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        related = RelatedEntityObservationAttempt.objects.select_for_update(of=("self",)).get(
            id=related_id,
            organization_id=organization_id,
            source_candidate_observation=source_candidate,
            source_evidence_snapshot=snapshot,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchRun.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        SourceEvidenceSnapshot.DoesNotExist,
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        RelatedEntityObservationAttempt.DoesNotExist,
    ) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_SOURCE_FETCH_ROWS_NOT_FOUND",
            "canonical V2 origin rows are absent or outside the candidate scope",
        ) from exc
    attempt = snapshot.source_fetch_attempt
    if attempt is None:
        _fail(
            "DIRECT_REVIEW_SOURCE_FETCH_ATTEMPT_REQUIRED",
            "canonical V2 snapshot has no source-fetch attempt",
        )
    for instance, reason_code in (
        (source_run, "DIRECT_REVIEW_SOURCE_SEARCH_RUN_INVALID"),
        (source_candidate, "DIRECT_REVIEW_SOURCE_CANDIDATE_INVALID"),
        (attempt, "DIRECT_REVIEW_SOURCE_FETCH_ATTEMPT_INVALID"),
        (authority_pin, "DIRECT_REVIEW_SOURCE_FETCH_PIN_INVALID"),
        (snapshot, "DIRECT_REVIEW_ORIGIN_SNAPSHOT_INVALID"),
        (related, "DIRECT_REVIEW_RELATED_OBSERVATION_INVALID"),
    ):
        _model_valid(instance, reason_code=reason_code)
    span_matches = tuple(
        item
        for item in snapshot.text_span_documents
        if isinstance(item, dict) and item.get("span_ref") == binding.span_ref
    )
    try:
        committed_related = load_committed_related_entity_observation_v1(
            organization_id=organization_id,
            observation_attempt_id=related.id,
        )
        target_profile = load_committed_cninfo_issuer_profile_evidence_v1(
            organization_id=organization_id,
            profile_attempt_id=_uuid_ref(
                target_identity_binding.issuer_profile_attempt_ref,
                prefix="cninfo-issuer-profile-attempt",
                reason_code="DIRECT_REVIEW_TARGET_PROFILE_REF_INVALID",
            ),
            candidate_observation_id=target_candidate.id,
        )
        target_discovery = _load_related_target_discovery(
            organization_id=organization_id,
            related_target_discovery_attempt_id=target_discovery_id,
            target_candidate_observation_id=target_candidate.id,
        )
    except CanonicalDirectReviewSourceVerificationError:
        raise
    except (
        RelatedEntityObservationExactOperationConflict,
        CninfoIssuerProfileExactOperationConflict,
    ) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_RELATED_TARGET_APPLICATION_INVALID",
            "related observation or target profile failed exact revalidation",
        ) from exc
    target_name_matches = (
        related.target_name_kind == "FULL_LEGAL_NAME"
        and related.target_mention == target_entity.legal_name
        and related.target_mention == target_profile.result.legal_name
    ) or (
        related.target_name_kind == "DISCLOSED_NAME"
        and bool(target_profile.result.security_short_name)
        and related.target_mention == target_profile.result.security_short_name
    )
    if (
        binding.receipt_lineage_kind != "SOURCE_FETCH"
        or source_run.id != source_run_id
        or source_run.status != SearchRunStatus.COMPLETED
        or source_run.query_contract_version != LIVE_SEARCH_CONTRACT_VERSION
        or source_run.query_hash != binding.source_search_run_query_hash
        or source_run.study.research_scope_hash != binding.source_search_run_study_scope_hash
        or source_run.study_id != target_run.study_id
        or source_run.mandate_id != target_run.mandate_id
        or source_run.mandate_version != target_run.mandate_version
        or source_run.runtime_binding_id != target_run.runtime_binding_id
        or source_run.runtime_activation_epoch != target_run.runtime_activation_epoch
        or source_run.runtime_generation != target_run.runtime_generation
        or source_candidate.id != source_candidate_id
        or source_candidate.id == target_candidate.id
        or source_candidate.observation_hash != binding.source_candidate_observation_hash
        or source_candidate.source_ref_set_hash != binding.source_candidate_ref_set_hash
        or attempt.id != attempt_id
        or attempt.search_run_id != source_run.id
        or attempt.candidate_observation_id != source_candidate.id
        or attempt.status != SearchAttemptStatus.SUCCEEDED
        or attempt.operation_key is None
        or attempt.provider_admission_id is None
        or attempt.ledger_completed_at is None
        or attempt.ledger_completed_at > evaluated_at
        or attempt.reservation_hash != binding.source_fetch_reservation_hash
        or attempt.execution_request_hash != binding.source_fetch_execution_request_hash
        or attempt.staged_result_hash != binding.source_fetch_staged_result_hash
        or attempt.provider_receipt_payload_hash != binding.source_fetch_receipt_hash
        or authority_pin.source_fetch_attempt_id != attempt.id
        or authority_pin.authority_pin_hash != binding.source_fetch_authority_pin_hash
        or authority_pin.customer_side_effects
        or authority_pin.customer_write_operations
        or snapshot.receipt_lineage_kind != EvidenceReceiptLineageKind.SOURCE_FETCH
        or snapshot.source_fetch_attempt_id != attempt.id
        or snapshot.official_registry_attempt_id is not None
        or snapshot.snapshot_hash != binding.evidence_snapshot_hash
        or snapshot.source_content_hash != binding.evidence_content_hash
        or snapshot.sanitized_content_hash != binding.sanitized_content_hash
        or snapshot.text_span_set_hash != binding.text_span_set_hash
        or snapshot.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
        or not snapshot.fetch_receipt_verified
        or snapshot.personal_data_present
        or snapshot.captured_at > evaluated_at
        or (snapshot.expires_at is not None and snapshot.expires_at <= evaluated_at)
        or len(span_matches) != 1
        or span_matches[0].get("text_hash") != binding.span_text_hash
        or related.status != SearchAttemptStatus.SUCCEEDED
        or related.completed_at is None
        or related.completed_at > evaluated_at
        or related.source_candidate_observation_id != source_candidate.id
        or related.source_evidence_snapshot_id != snapshot.id
        or related.relation_type != RelatedEntityRelationType.DIRECT_CUSTOMER
        or related.span_ref != binding.span_ref
        or related.source_snapshot_hash != snapshot.snapshot_hash
        or related.source_sanitized_content_hash != snapshot.sanitized_content_hash
        or related.source_text_span_set_hash != snapshot.text_span_set_hash
        or related.selector_hash != binding.related_entity_selector_hash
        or related.result_hash != binding.related_entity_result_hash
        or related.target_mention_hash != binding.related_entity_target_mention_hash
        or related.relation_context_hash != binding.related_entity_context_hash
        or related.result_document.get("qualification_grants") != []
        or committed_related.source_candidate_observation_id != source_candidate.id
        or committed_related.source_candidate_observation_hash != source_candidate.observation_hash
        or committed_related.source_evidence_snapshot_id != snapshot.id
        or committed_related.observation_result_hash != related.result_hash
        or committed_related.result.target_mention != related.target_mention
        or committed_related.result.target_name_kind != related.target_name_kind
        or target_discovery.organization_id != organization_id
        or target_discovery.related_target_discovery_attempt_id != target_discovery_id
        or target_discovery.receipt_ref != f"related-target-discovery-attempt:{target_discovery_id}"
        or target_discovery.result_hash != binding.related_target_discovery_result_hash
        or target_discovery.authority_hash != binding.related_target_discovery_authority_hash
        or target_discovery.lineage_hash != binding.related_target_discovery_lineage_hash
        or target_discovery.related_entity_observation_id != related.id
        or target_discovery.related_entity_observation_result_hash != related.result_hash
        or target_discovery.source_study_id != source_run.study_id
        or target_discovery.source_search_run_id != source_run.id
        or target_discovery.source_search_run_query_hash != source_run.query_hash
        or target_discovery.source_candidate_observation_id != source_candidate.id
        or target_discovery.source_candidate_observation_hash != source_candidate.observation_hash
        or target_discovery.source_evidence_snapshot_id != snapshot.id
        or target_discovery.source_evidence_snapshot_hash != snapshot.snapshot_hash
        or target_discovery.source_text_span_set_hash != snapshot.text_span_set_hash
        or target_discovery.source_span_ref != binding.span_ref
        or target_discovery.source_span_text_hash != binding.span_text_hash
        or target_discovery.target_search_run_id != target_run.id
        or target_discovery.target_search_run_query_hash != target_run.query_hash
        or target_discovery.target_candidate_observation_id != target_candidate.id
        or target_discovery.target_candidate_observation_hash != target_candidate.observation_hash
        or target_discovery.target_profile_attempt_id != target_profile.profile_attempt_id
        or target_discovery.target_profile_result_hash != target_profile.profile_result_hash
        or target_discovery.target_profile_allowlist_hash
        != target_profile.result.allowlisted_profile_hash
        or target_discovery.legal_name != target_profile.result.legal_name
        or target_discovery.geographic_region != target_profile.result.geographic_region
        or target_discovery.official_domain_hint != target_profile.result.official_domain_hint
        or target_discovery.customer_side_effect_count
        or target_discovery.external_write_count
        or not target_name_matches
        or target_profile.profile_result_hash != target_identity_binding.issuer_profile_result_hash
        or target_profile.result.allowlisted_profile_hash
        != target_identity_binding.issuer_profile_allowlist_hash
        or target_profile.resolved_identity_id != target_entity.id
        or target_candidate.resolved_identity_id != target_entity.id
        or related.customer_side_effects
        or related.customer_write_operations
    ):
        _fail(
            "DIRECT_REVIEW_SOURCE_FETCH_RECEIPT_MISMATCH",
            "canonical V2 receipt/snapshot/span/related observation drifted",
        )
    return (
        snapshot,
        ValidatedCanonicalDirectReviewRelatedEvidenceV1(
            source_search_run_id=source_run.id,
            source_search_run_query_hash=source_run.query_hash,
            source_search_run_study_scope_hash=source_run.study.research_scope_hash,
            source_candidate_observation_id=source_candidate.id,
            source_candidate_observation_hash=source_candidate.observation_hash,
            source_candidate_ref_set_hash=source_candidate.source_ref_set_hash,
            target_candidate_observation_id=target_candidate.id,
            target_candidate_observation_hash=target_candidate.observation_hash,
            target_identity_bundle_id=_uuid_ref(
                target_identity_binding.identity_bundle_ref,
                prefix="legal-entity-identity-evidence-bundle",
                reason_code="DIRECT_REVIEW_TARGET_IDENTITY_BUNDLE_REF_INVALID",
            ),
            target_identity_bundle_hash=target_identity_binding.identity_bundle_hash,
            evidence_snapshot_id=snapshot.id,
            evidence_snapshot_hash=snapshot.snapshot_hash,
            evidence_content_hash=snapshot.source_content_hash,
            evidence_text_span_set_hash=snapshot.text_span_set_hash,
            related_entity_observation_id=related.id,
            related_entity_result_hash=related.result_hash,
            related_entity_target_mention_hash=related.target_mention_hash,
            related_target_discovery_attempt_id=target_discovery_id,
            related_target_discovery_result_hash=(binding.related_target_discovery_result_hash),
            related_target_discovery_authority_hash=(
                binding.related_target_discovery_authority_hash
            ),
            related_target_discovery_lineage_hash=(binding.related_target_discovery_lineage_hash),
        ),
    )


def _runtime_lineage(
    *,
    organization_id: UUID,
    run: SearchRun,
    entity: LegalEntityIdentity,
    artifact: AgentArtifact,
    payload: CanonicalDirectReviewSourceVerificationArtifactV1,
    evaluated_at: datetime,
) -> SearchCandidateObservation:
    source_item = artifact.work_item
    team_run = source_item.team_run
    candidate_id = _uuid_ref(
        payload.candidate_observation_ref,
        prefix="search-candidate-observation",
        reason_code="DIRECT_REVIEW_CANDIDATE_REF_INVALID",
    )
    search_run_id = _uuid_ref(
        payload.search_run_ref,
        prefix="search-run",
        reason_code="DIRECT_REVIEW_SEARCH_RUN_REF_INVALID",
    )
    source_item_id = _uuid_ref(
        payload.source_verifier_work_item_ref,
        prefix="team-work-item",
        reason_code="DIRECT_REVIEW_SOURCE_WORK_ITEM_REF_INVALID",
    )
    account_item_id = _uuid_ref(
        payload.account_researcher_work_item_ref,
        prefix="team-work-item",
        reason_code="DIRECT_REVIEW_ACCOUNT_WORK_ITEM_REF_INVALID",
    )
    try:
        candidate = SearchCandidateObservation.objects.select_for_update(of=("self",)).get(
            id=candidate_id,
            organization_id=organization_id,
            search_run=run,
            resolved_identity=entity,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        account_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
            id=account_item_id,
            organization_id=organization_id,
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchCandidateObservation.DoesNotExist,
        TeamWorkItem.DoesNotExist,
    ) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_RUNTIME_ROWS_NOT_FOUND",
            "candidate or AccountResearcher parent is absent from the TeamRun",
        ) from exc
    account_artifacts = tuple(
        AgentArtifact.objects.select_for_update(of=("self",)).filter(
            id__in=account_item.output_artifact_ids,
            organization_id=organization_id,
            team_run=team_run,
            work_item=account_item,
            producer_role=AgentRole.ACCOUNT_RESEARCHER,
            status=AgentArtifactStatus.ACCEPTED,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    )
    if len(account_artifacts) != 1:
        _fail(
            "DIRECT_REVIEW_ACCOUNT_DISCOVERY_APPLICATION_REQUIRED",
            "the target Candidate requires one deterministic discovery application",
        )
    account_artifact = account_artifacts[0]
    try:
        account_payload = CanonicalRelatedTargetDiscoveryApplicationArtifactV1.model_validate(
            account_artifact.structured_payload
        )
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_ACCOUNT_DISCOVERY_APPLICATION_INVALID",
            "the deterministic target-discovery application payload is invalid",
        ) from exc
    identity_binding = payload.identity_input
    direct_binding = payload.direct_relation_input
    if not isinstance(identity_binding, JiangsuRegistryIdentityReceiptBindingV1) or not isinstance(
        direct_binding,
        CanonicalSourceFetchRelatedReceiptBindingV1,
    ):
        _fail(
            "DIRECT_REVIEW_ACCOUNT_DISCOVERY_BINDING_INVALID",
            "the proposal lost its typed identity or target-discovery receipt",
        )
    expected_account_values = {
        "organization_id": f"organization:{organization_id}",
        "team_run_id": f"team-run:{team_run.id}",
        "account_researcher_work_item_ref": f"team-work-item:{account_item.id}",
        "study_ref": f"live-shadow-study:{run.study_id}",
        "source_search_run_ref": direct_binding.source_search_run_ref,
        "source_candidate_observation_ref": direct_binding.source_candidate_observation_ref,
        "target_search_run_ref": f"search-run:{run.id}",
        "target_candidate_observation_ref": payload.candidate_observation_ref,
        "related_entity_observation_ref": direct_binding.related_entity_observation_ref,
        "related_entity_observation_result_hash": direct_binding.related_entity_result_hash,
        "related_target_discovery_attempt_ref": (
            direct_binding.related_target_discovery_attempt_ref
        ),
        "related_target_discovery_result_hash": (
            direct_binding.related_target_discovery_result_hash
        ),
        "related_target_discovery_authority_hash": (
            direct_binding.related_target_discovery_authority_hash
        ),
        "related_target_discovery_lineage_hash": (
            direct_binding.related_target_discovery_lineage_hash
        ),
        "target_profile_attempt_ref": identity_binding.issuer_profile_attempt_ref,
        "target_profile_result_hash": identity_binding.issuer_profile_result_hash,
        "target_profile_allowlist_hash": identity_binding.issuer_profile_allowlist_hash,
        "target_identity_bundle_ref": identity_binding.identity_bundle_ref,
        "target_identity_bundle_hash": identity_binding.identity_bundle_hash,
        "target_legal_entity_ref": identity_binding.legal_entity_ref,
        "target_legal_entity_hash": identity_binding.legal_entity_hash,
    }
    if (
        any(
            getattr(account_payload, key) != value for key, value in expected_account_values.items()
        )
        or account_artifact.artifact_type
        != CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1
        or account_artifact.schema_version
        != CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1
        or account_artifact.epistemic_classification != EpistemicClassification.VERIFIED_FACT
        or account_artifact.model_snapshot != "no-model-request-v1"
        or account_artifact.prompt_version != "deterministic-target-discovery-application-v1"
        or account_artifact.toolset_version != "no-tools-v1"
        or account_artifact.content_hash != canonical_payload_hash(account_payload)
        or account_artifact.source_refs != list(account_payload.source_refs())
        or account_artifact.evidence_refs
        or account_artifact.reason_codes != list(account_payload.reason_codes)
    ):
        _fail(
            "DIRECT_REVIEW_ACCOUNT_DISCOVERY_APPLICATION_MISMATCH",
            "the deterministic target-discovery application drifted from exact receipts",
        )
    expected_input_refs = list(
        ref for ref in payload.all_source_refs() if ref != payload.source_verifier_work_item_ref
    )
    if (
        artifact.organization_id != organization_id
        or artifact.execution_mode != ExecutionMode.LIVE
        or artifact.simulation
        or artifact.scenario_id is not None
        or artifact.correlation_id != run.correlation_id
        or artifact.team_run_id != team_run.id
        or artifact.work_item_id != source_item.id
        or artifact.producer_role != AgentRole.SOURCE_VERIFIER
        or artifact.artifact_type != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1
        or artifact.schema_version != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE
        or artifact.created_at > evaluated_at
        or artifact.content_hash != canonical_payload_hash(payload)
        or artifact.model_snapshot != payload.model_bundle_version
        or artifact.prompt_version != payload.prompt_bundle_version
        or artifact.model_snapshot != source_item.model_snapshot
        or artifact.prompt_version != source_item.prompt_version
        or artifact.toolset_version != source_item.toolset_version
        or artifact.reason_codes != list(payload.reason_codes)
        or artifact.evidence_refs != list(payload.evidence_snapshot_refs)
        or artifact.source_refs != list(payload.all_source_refs())
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
        or team_run.scenario_id is not None
        or team_run.correlation_id != run.correlation_id
        or team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
        or team_run.runtime_binding_id != run.runtime_binding_id
        or team_run.mandate_id != run.mandate_id
        or team_run.mandate_version != run.mandate_version
        or source_item.id != source_item_id
        or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
        or source_item.work_type != REFETCH_AND_VERIFY_ACCOUNT_SOURCES
        or source_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or source_item.subject_id != candidate.id
        or source_item.parent_work_item_id != account_item.id
        or source_item.status != TeamWorkItemStatus.SUCCEEDED
        or source_item.output_artifact_ids != [str(artifact.id)]
        or source_item.required_artifact_schema
        != {"schema_version": (CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1)}
        or source_item.input_refs != expected_input_refs
        or account_item.assigned_role != AgentRole.ACCOUNT_RESEARCHER
        or account_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or account_item.subject_id != candidate.id
        or account_item.status != TeamWorkItemStatus.SUCCEEDED
        or len(account_item.output_artifact_ids) != 1
        or account_artifacts[0].created_at > evaluated_at
        or search_run_id != run.id
        or payload.organization_id != str(organization_id)
        or payload.team_run_id != str(team_run.id)
        or payload.study_ref != f"live-shadow-study:{run.study_id}"
    ):
        _fail(
            "DIRECT_REVIEW_SOURCE_VERIFIER_RUNTIME_LINEAGE_INVALID",
            "TeamRun/WorkItems/Artifact exact lineage drifted",
        )
    return candidate


def validate_canonical_direct_review_source_verification_artifact_v1(
    *,
    organization_id: UUID,
    run: SearchRun,
    entity: LegalEntityIdentity,
    artifact: AgentArtifact,
    evaluated_at: datetime,
) -> ValidatedCanonicalDirectReviewSourceVerificationV1:
    """Rebuild one direct-review proposal exclusively from committed receipts."""

    try:
        payload = CanonicalDirectReviewSourceVerificationArtifactV1.model_validate(
            artifact.structured_payload
        )
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewSourceVerificationError(
            "DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_PAYLOAD_INVALID",
            "receipt-typed SourceVerifier payload failed its frozen contract",
        ) from exc
    candidate = _runtime_lineage(
        organization_id=organization_id,
        run=run,
        entity=entity,
        artifact=artifact,
        payload=payload,
        evaluated_at=evaluated_at,
    )
    identity_bindings = tuple(
        binding for proposal in payload.predicate_proposals[:3] for binding in proposal.evidence
    )
    direct_bindings = tuple(
        binding for proposal in payload.predicate_proposals[3:6] for binding in proposal.evidence
    )
    if identity_bindings and any(item != identity_bindings[0] for item in identity_bindings):
        _fail(
            "DIRECT_REVIEW_IDENTITY_BINDING_NOT_UNIQUE",
            "identity predicates cited different owner-applied bundles",
        )
    if direct_bindings and any(item != direct_bindings[0] for item in direct_bindings):
        _fail(
            "DIRECT_REVIEW_SOURCE_FETCH_BINDING_NOT_UNIQUE",
            "direct predicates cited different canonical origin receipts",
        )
    identity_binding = payload.identity_input
    direct_binding = payload.direct_relation_input
    identity_snapshot = _identity_binding_rows(
        organization_id=organization_id,
        candidate=candidate,
        entity=entity,
        binding=identity_binding,
        evaluated_at=evaluated_at,
    )
    direct_snapshot, direct_related_evidence = _source_fetch_binding_rows(
        organization_id=organization_id,
        target_run=run,
        target_candidate=candidate,
        target_entity=entity,
        target_identity_binding=identity_binding,
        binding=direct_binding,
        evaluated_at=evaluated_at,
    )

    outcome_by_status = {
        SourceVerifierProposalStatusV3.SUPPORTED: PredicateOutcome.PASS,
        SourceVerifierProposalStatusV3.REFUTED: PredicateOutcome.FAIL,
        SourceVerifierProposalStatusV3.CONFLICTED: PredicateOutcome.UNKNOWN,
        SourceVerifierProposalStatusV3.UNKNOWN: PredicateOutcome.UNKNOWN,
    }
    predicate_outcomes: dict[str, str] = {}
    evidence_by_predicate: dict[str, tuple[UUID, ...]] = {}
    related_evidence_by_predicate: dict[
        str,
        ValidatedCanonicalDirectReviewRelatedEvidenceV1,
    ] = {}
    for index, proposal in enumerate(payload.predicate_proposals):
        code = proposal.predicate.value
        predicate_outcomes[code] = outcome_by_status[proposal.status]
        if not proposal.evidence:
            evidence_by_predicate[code] = ()
        elif index < 3 and identity_snapshot is not None:
            evidence_by_predicate[code] = (identity_snapshot.id,)
        elif index < 6 and direct_snapshot is not None:
            evidence_by_predicate[code] = (direct_snapshot.id,)
            if direct_related_evidence is None:
                _fail(
                    "DIRECT_REVIEW_RELATED_EVIDENCE_PROJECTION_REQUIRED",
                    "direct predicate lost its cross-candidate projection",
                )
            related_evidence_by_predicate[code] = direct_related_evidence
        else:
            _fail(
                "DIRECT_REVIEW_PREDICATE_EVIDENCE_MAPPING_INVALID",
                "proposal evidence could not be mapped to its typed receipt",
            )
    return ValidatedCanonicalDirectReviewSourceVerificationV1(
        artifact=artifact,
        predicate_outcomes=predicate_outcomes,
        evidence_by_predicate=evidence_by_predicate,
        related_evidence_by_predicate=related_evidence_by_predicate,
    )


__all__ = [
    "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1",
    "CanonicalDirectReviewSourceVerificationError",
    "ValidatedCanonicalDirectReviewRelatedEvidenceV1",
    "ValidatedCanonicalDirectReviewSourceVerificationV1",
    "validate_canonical_direct_review_source_verification_artifact_v1",
]
