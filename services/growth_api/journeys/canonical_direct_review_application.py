"""Ref-bound SourceVerifier application for one direct-account REVIEW decision.

The caller supplies only exact row refs and hashes.  Predicate outcomes and
predicate evidence are rebuilt by the existing strict SourceVerifier Artifact
validator; this module never accepts a caller-authored predicate map.  The
only admitted result is six PASS identity/direct predicates followed by two
UNKNOWN buyer-signal predicates, with no buyer signal and no Journey or send
side effect.

The Jiangsu registry identity application remains a separately owned write
boundary.  Until its committed loader is installed, this service blocks before
qualification rather than treating an exact-operation Attempt as an identity
snapshot.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal, NoReturn, Protocol
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictStr, model_validator

from growth_runtime.canonical_direct_review_source_verifier_contracts import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1,
)
from growth_runtime.source_verifier_contracts import REFETCH_AND_VERIFY_ACCOUNT_SOURCES
from market_research.cninfo_issuer_profile_exact_operation import (
    CninfoIssuerProfileExactOperationConflict,
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    JiangsuOfficialRegistryExactOperationConflict,
    load_committed_jiangsu_official_registry_evidence_v1,
)
from market_research.models import (
    CanonicalSourceFetchV2AuthorityPin,
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    LegalEntityOperatingStatus,
    PredicateOutcome,
    QualificationLevel,
    QualificationPredicate,
    RelatedEntityObservationAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRun,
    SearchRunStatus,
    ShadowQualificationDecision,
    ShadowRecommendation,
    SourceEvidenceSnapshot,
)
from market_research.services import (
    SOURCE_VERIFICATION_QUALIFICATION_APPLICATION,
    SOURCE_VERIFICATION_QUALIFICATION_POLICY_VERSION,
    SOURCE_VERIFICATION_QUALIFICATION_SERVICE_VERSION,
    SOURCE_VERIFICATION_QUALIFICATION_TARGET,
    MarketResearchLedgerError,
    _validated_source_verification_artifact_lineage,
    evaluate_shadow_qualification,
    validate_source_verification_application_for_decision,
)
from providers.contracts import canonical_sha256
from providers.live_search_contracts import (
    LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
    LIVE_SEARCH_CONTRACT_VERSION,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

CANONICAL_DIRECT_REVIEW_HANDOFF_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-decision-handoff.v1"
)
CANONICAL_DIRECT_REVIEW_RECEIPT_SCHEMA_V1 = (
    "showra.growth.canonical-direct-review-decision-receipt.v1"
)
CANONICAL_DIRECT_REVIEW_RULE_V1 = "canonical-direct-review-decision-v1"

ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
RuntimeContentHash = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]

_DIRECT_REVIEW_PASS_PREDICATES = tuple(QualificationPredicate.values[:6])
_DIRECT_REVIEW_UNKNOWN_PREDICATES = tuple(QualificationPredicate.values[6:])
_IDENTITY_PREDICATES = tuple(QualificationPredicate.values[:3])
_DIRECT_RELATION_PREDICATES = tuple(QualificationPredicate.values[3:6])


class CanonicalDirectReviewApplicationError(ValueError):
    """Stable fail-closed conflict at the qualification application boundary."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> NoReturn:
    raise CanonicalDirectReviewApplicationError(reason_code, message)


class AppliedRegistryIdentityEvidence(Protocol):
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


class CommittedRelatedTargetDiscoveryEvidence(Protocol):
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


def _load_applied_registry_identity_evidence(
    *,
    organization_id: UUID,
    registry_attempt_id: UUID,
    source_evidence_snapshot_id: UUID,
    legal_entity_id: UUID,
) -> AppliedRegistryIdentityEvidence:
    """Lazy owner boundary; ImportError is a deliberate production BLOCK."""

    try:
        from market_research.jiangsu_registry_identity_application import (
            load_applied_jiangsu_registry_identity_evidence_v1,
        )
    except ImportError as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_IDENTITY_APPLICATION_REQUIRED",
            "the owner-backed registry identity application is not installed",
        ) from exc
    return load_applied_jiangsu_registry_identity_evidence_v1(
        organization_id=organization_id,
        registry_attempt_id=registry_attempt_id,
        source_evidence_snapshot_id=source_evidence_snapshot_id,
        legal_entity_id=legal_entity_id,
    )


def _load_related_target_discovery_evidence(
    *,
    organization_id: UUID,
    related_target_discovery_attempt_id: UUID,
    target_candidate_observation_id: UUID,
) -> CommittedRelatedTargetDiscoveryEvidence:
    try:
        from market_research.related_target_discovery_exact_operation import (
            load_committed_related_target_discovery_v1,
        )
    except ImportError as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_TARGET_DISCOVERY_REQUIRED",
            "observation-bound target discovery exact operation is not installed",
        ) from exc
    try:
        return load_committed_related_target_discovery_v1(
            organization_id=organization_id,
            related_target_discovery_attempt_id=(related_target_discovery_attempt_id),
            target_candidate_observation_id=target_candidate_observation_id,
        )
    except ValueError as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_TARGET_DISCOVERY_INVALID",
            "observation-bound target discovery receipt failed revalidation",
        ) from exc


class CanonicalDirectReviewDecisionHandoffV1(BaseModel):
    """Complete exact refs for one cross-candidate qualification application."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.canonical-direct-review-decision-handoff.v1"] = (
        CANONICAL_DIRECT_REVIEW_HANDOFF_SCHEMA_V1
    )
    organization_id: UUID
    evaluated_at: AwareDatetime
    search_run_id: UUID
    search_run_query_hash: ContentHash
    live_shadow_study_id: UUID
    live_shadow_study_scope_hash: ContentHash
    candidate_observation_id: UUID
    candidate_observation_hash: ContentHash
    candidate_source_ref_set_hash: ContentHash
    source_search_run_id: UUID
    source_search_run_query_hash: ContentHash
    source_search_run_study_scope_hash: ContentHash
    source_candidate_observation_id: UUID
    source_candidate_observation_hash: ContentHash
    source_candidate_ref_set_hash: ContentHash
    legal_entity_id: UUID
    legal_entity_identity_hash: ContentHash
    identity_bundle_id: UUID
    identity_bundle_hash: ContentHash
    identity_receipt_lineage_kind: Literal["JIANGSU_OFFICIAL_REGISTRY"]
    identity_official_domain_profile_hash: ContentHash
    registry_evidence_snapshot_id: UUID
    registry_evidence_snapshot_hash: ContentHash
    registry_attempt_id: UUID
    registry_result_hash: ContentHash
    registry_document_hash: ContentHash
    registry_authority_hash: ContentHash
    issuer_profile_attempt_id: UUID
    issuer_profile_result_hash: ContentHash
    issuer_profile_request_hash: ContentHash
    issuer_profile_allowlisted_hash: ContentHash
    origin_source_fetch_attempt_id: UUID
    origin_source_fetch_reservation_hash: ContentHash
    origin_source_fetch_execution_request_hash: ContentHash
    origin_source_fetch_staged_result_hash: ContentHash
    origin_source_fetch_receipt_hash: ContentHash
    origin_source_fetch_authority_pin_id: UUID
    origin_source_fetch_authority_pin_hash: ContentHash
    origin_evidence_snapshot_id: UUID
    origin_evidence_snapshot_hash: ContentHash
    origin_source_content_hash: ContentHash
    origin_sanitized_content_hash: ContentHash
    origin_text_span_set_hash: ContentHash
    origin_span_ref: StrictStr
    origin_span_text_hash: ContentHash
    related_entity_observation_id: UUID
    related_entity_selector_hash: ContentHash
    related_entity_result_hash: ContentHash
    related_entity_target_mention_hash: ContentHash
    related_entity_context_hash: ContentHash
    related_target_discovery_attempt_id: UUID
    related_target_discovery_result_hash: ContentHash
    related_target_discovery_authority_hash: ContentHash
    related_target_discovery_lineage_hash: ContentHash
    target_discovery_receipt_lineage_kind: Literal["RELATED_TARGET_DISCOVERY"]
    source_verifier_team_run_id: UUID
    source_verifier_team_run_fence_hash: ContentHash
    account_researcher_work_item_id: UUID
    account_researcher_work_item_fence_hash: ContentHash
    source_verifier_work_item_id: UUID
    source_verifier_work_item_fence_hash: ContentHash
    source_verifier_artifact_id: UUID
    source_verifier_artifact_content_hash: RuntimeContentHash
    source_verifier_proposal_application_id: UUID
    source_verifier_proposal_application_fence_hash: ContentHash
    handoff_hash: ContentHash

    @model_validator(mode="after")
    def hash_matches_handoff(self) -> CanonicalDirectReviewDecisionHandoffV1:
        document = self.model_dump(mode="json", exclude={"handoff_hash"})
        document["evaluated_at"] = self.evaluated_at.isoformat()
        if canonical_sha256(document) != self.handoff_hash:
            raise ValueError("canonical direct-review handoff hash mismatch")
        return self


@dataclass(frozen=True, slots=True)
class CanonicalDirectReviewDecisionResultV1:
    organization_id: UUID
    search_run_id: UUID
    candidate_observation_id: UUID
    legal_entity_id: UUID
    source_verifier_artifact_id: UUID
    source_verifier_artifact_content_hash: str
    qualification_decision_id: UUID
    qualification_decision_hash: str
    qualification_decision_input_hash: str
    qualification_application_id: UUID
    qualification_application_fence_hash: str
    handoff_hash: str
    replayed: bool
    receipt_hash: str
    qualification_level: str = "VERIFIED_DIRECT_ACCOUNT"
    recommendation: str = "REVIEW"
    buyer_signal_id: None = None
    qualification_grant: bool = False
    buyer_signal_authorization: str = "NONE"
    page_authorization: str = "NONE"
    journey_authorization: str = "NONE"
    delivery_authorization: str = "NONE"
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": CANONICAL_DIRECT_REVIEW_RECEIPT_SCHEMA_V1,
            "organization_id": str(self.organization_id),
            "search_run_id": str(self.search_run_id),
            "candidate_observation_id": str(self.candidate_observation_id),
            "legal_entity_id": str(self.legal_entity_id),
            "source_verifier_artifact_id": str(self.source_verifier_artifact_id),
            "source_verifier_artifact_content_hash": (self.source_verifier_artifact_content_hash),
            "qualification_decision_id": str(self.qualification_decision_id),
            "qualification_decision_hash": self.qualification_decision_hash,
            "qualification_decision_input_hash": self.qualification_decision_input_hash,
            "qualification_application_id": str(self.qualification_application_id),
            "qualification_application_fence_hash": (self.qualification_application_fence_hash),
            "handoff_hash": self.handoff_hash,
            "replayed": self.replayed,
            "qualification_level": self.qualification_level,
            "recommendation": self.recommendation,
            "buyer_signal_id": self.buyer_signal_id,
            "qualification_grant": self.qualification_grant,
            "buyer_signal_authorization": self.buyer_signal_authorization,
            "page_authorization": self.page_authorization,
            "journey_authorization": self.journey_authorization,
            "delivery_authorization": self.delivery_authorization,
            "provider_call_count": self.provider_call_count,
            "provider_send_count": self.provider_send_count,
            "customer_side_effect_count": self.customer_side_effect_count,
            "receipt_hash": self.receipt_hash,
        }


def canonical_team_run_qualification_fence_hash(team_run: TeamRun) -> str:
    return canonical_sha256(
        {
            "schema_version": "showra.growth.source-verifier-team-run-fence.v1",
            "organization_id": str(team_run.organization_id),
            "team_run_id": str(team_run.id),
            "team_id": str(team_run.team_id),
            "runtime_binding_id": str(team_run.runtime_binding_id),
            "mandate_id": str(team_run.mandate_id),
            "mandate_version": team_run.mandate_version,
            "execution_mode": team_run.execution_mode,
            "simulation": team_run.simulation,
            "correlation_id": str(team_run.correlation_id),
            "status": team_run.status,
            "deadline_at": team_run.deadline_at.isoformat(),
            "child_workflow_id": team_run.child_workflow_id,
        }
    )


def canonical_work_item_qualification_fence_hash(work_item: TeamWorkItem) -> str:
    return canonical_sha256(
        {
            "schema_version": "showra.growth.source-verifier-work-item-fence.v1",
            "organization_id": str(work_item.organization_id),
            "work_item_id": str(work_item.id),
            "team_run_id": str(work_item.team_run_id),
            "parent_work_item_id": (
                str(work_item.parent_work_item_id) if work_item.parent_work_item_id else None
            ),
            "assigned_role": work_item.assigned_role,
            "work_type": work_item.work_type,
            "subject_type": work_item.subject_type,
            "subject_id": str(work_item.subject_id),
            "input_refs": work_item.input_refs,
            "required_artifact_schema": work_item.required_artifact_schema,
            "idempotency_key": work_item.idempotency_key,
            "status": work_item.status,
            "attempt_count": work_item.attempt_count,
            "max_attempts": work_item.max_attempts,
            "deadline_at": work_item.deadline_at.isoformat(),
            "agent_definition_version": work_item.agent_definition_version,
            "prompt_version": work_item.prompt_version,
            "model_snapshot": work_item.model_snapshot,
            "toolset_version": work_item.toolset_version,
            "output_artifact_ids": work_item.output_artifact_ids,
        }
    )


def canonical_artifact_application_fence_hash(
    application: ArtifactApplication,
) -> str:
    return canonical_sha256(
        {
            "schema_version": "showra.growth.artifact-application-fence.v1",
            "organization_id": str(application.organization_id),
            "artifact_application_id": str(application.id),
            "artifact_id": str(application.artifact_id),
            "execution_mode": application.execution_mode,
            "simulation": application.simulation,
            "correlation_id": str(application.correlation_id),
            "application_type": application.application_type,
            "target_entity_type": application.target_entity_type,
            "target_entity_id": str(application.target_entity_id),
            "target_version": application.target_version,
            "application_service_version": application.application_service_version,
            "policy_version": application.policy_version,
            "applied_at": application.applied_at.isoformat(),
        }
    )


def _validated_handoff(
    value: CanonicalDirectReviewDecisionHandoffV1 | dict[str, object],
) -> CanonicalDirectReviewDecisionHandoffV1:
    try:
        return CanonicalDirectReviewDecisionHandoffV1.model_validate(value)
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_HANDOFF_INVALID",
            "the exact SourceVerifier/decision handoff failed its schema or hash",
        ) from exc


def _normalized_uuid(value: UUID | str, *, reason_code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise CanonicalDirectReviewApplicationError(
            reason_code,
            "an explicit receipt reference is not a canonical UUID",
        ) from exc


@transaction.atomic
def build_canonical_direct_review_decision_handoff_v1(
    *,
    organization_id: UUID | str,
    evaluated_at: datetime,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    registry_attempt_id: UUID | str,
    issuer_profile_attempt_id: UUID | str,
    identity_bundle_id: UUID | str,
    registry_evidence_snapshot_id: UUID | str,
    legal_entity_id: UUID | str,
    source_search_run_id: UUID | str,
    source_candidate_observation_id: UUID | str,
    origin_source_fetch_attempt_id: UUID | str,
    origin_source_fetch_authority_pin_id: UUID | str,
    origin_evidence_snapshot_id: UUID | str,
    related_entity_observation_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    source_verifier_team_run_id: UUID | str,
    account_researcher_work_item_id: UUID | str,
    source_verifier_work_item_id: UUID | str,
    source_verifier_artifact_id: UUID | str,
    source_verifier_proposal_application_id: UUID | str,
) -> CanonicalDirectReviewDecisionHandoffV1:
    """Rebuild one handoff from explicit receipt IDs; never scan for latest rows."""

    ids = {
        key: _normalized_uuid(value, reason_code="CANONICAL_DIRECT_REVIEW_REF_INVALID")
        for key, value in {
            "organization_id": organization_id,
            "search_run_id": search_run_id,
            "candidate_observation_id": candidate_observation_id,
            "registry_attempt_id": registry_attempt_id,
            "issuer_profile_attempt_id": issuer_profile_attempt_id,
            "identity_bundle_id": identity_bundle_id,
            "registry_evidence_snapshot_id": registry_evidence_snapshot_id,
            "legal_entity_id": legal_entity_id,
            "source_search_run_id": source_search_run_id,
            "source_candidate_observation_id": source_candidate_observation_id,
            "origin_source_fetch_attempt_id": origin_source_fetch_attempt_id,
            "origin_source_fetch_authority_pin_id": (origin_source_fetch_authority_pin_id),
            "origin_evidence_snapshot_id": origin_evidence_snapshot_id,
            "related_entity_observation_id": related_entity_observation_id,
            "related_target_discovery_attempt_id": (related_target_discovery_attempt_id),
            "source_verifier_team_run_id": source_verifier_team_run_id,
            "account_researcher_work_item_id": account_researcher_work_item_id,
            "source_verifier_work_item_id": source_verifier_work_item_id,
            "source_verifier_artifact_id": source_verifier_artifact_id,
            "source_verifier_proposal_application_id": (source_verifier_proposal_application_id),
        }.items()
    }
    organization_uuid = ids["organization_id"]
    try:
        run = (
            SearchRun.objects.select_for_update()
            .select_related("study")
            .get(
                id=ids["search_run_id"],
                organization_id=organization_uuid,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=ids["candidate_observation_id"],
            organization_id=organization_uuid,
            search_run=run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_run = (
            SearchRun.objects.select_for_update()
            .select_related("study")
            .get(
                id=ids["source_search_run_id"],
                organization_id=organization_uuid,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        source_candidate = SearchCandidateObservation.objects.select_for_update().get(
            id=ids["source_candidate_observation_id"],
            organization_id=organization_uuid,
            search_run=source_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        entity = LegalEntityIdentity.objects.select_for_update().get(
            id=ids["legal_entity_id"],
            organization_id=organization_uuid,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        identity_bundle = LegalEntityIdentityEvidenceBundle.objects.select_for_update().get(
            id=ids["identity_bundle_id"],
            organization_id=organization_uuid,
            candidate_observation=candidate,
            legal_entity=entity,
            registry_attempt_id=ids["registry_attempt_id"],
            issuer_profile_attempt_id=ids["issuer_profile_attempt_id"],
            registry_snapshot_id=ids["registry_evidence_snapshot_id"],
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        registry_snapshot = SourceEvidenceSnapshot.objects.select_for_update().get(
            id=ids["registry_evidence_snapshot_id"],
            organization_id=organization_uuid,
            candidate_observation=candidate,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        origin_snapshot = (
            SourceEvidenceSnapshot.objects.select_for_update()
            .select_related("source_fetch_attempt")
            .get(
                id=ids["origin_evidence_snapshot_id"],
                organization_id=organization_uuid,
                candidate_observation=source_candidate,
                source_fetch_attempt_id=ids["origin_source_fetch_attempt_id"],
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        authority_pin = CanonicalSourceFetchV2AuthorityPin.objects.select_for_update().get(
            id=ids["origin_source_fetch_authority_pin_id"],
            organization_id=organization_uuid,
            source_fetch_attempt_id=ids["origin_source_fetch_attempt_id"],
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        related = RelatedEntityObservationAttempt.objects.select_for_update().get(
            id=ids["related_entity_observation_id"],
            organization_id=organization_uuid,
            source_candidate_observation=source_candidate,
            source_evidence_snapshot=origin_snapshot,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        team_run = TeamRun.objects.select_for_update().get(
            id=ids["source_verifier_team_run_id"],
            organization_id=organization_uuid,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        account_item = TeamWorkItem.objects.select_for_update().get(
            id=ids["account_researcher_work_item_id"],
            organization_id=organization_uuid,
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_item = TeamWorkItem.objects.select_for_update().get(
            id=ids["source_verifier_work_item_id"],
            organization_id=organization_uuid,
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        artifact = AgentArtifact.objects.select_for_update().get(
            id=ids["source_verifier_artifact_id"],
            organization_id=organization_uuid,
            team_run=team_run,
            work_item=source_item,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        proposal_application = ArtifactApplication.objects.select_for_update().get(
            id=ids["source_verifier_proposal_application_id"],
            organization_id=organization_uuid,
            artifact=artifact,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchRun.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        LegalEntityIdentity.DoesNotExist,
        LegalEntityIdentityEvidenceBundle.DoesNotExist,
        SourceEvidenceSnapshot.DoesNotExist,
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        RelatedEntityObservationAttempt.DoesNotExist,
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
        AgentArtifact.DoesNotExist,
        ArtifactApplication.DoesNotExist,
    ) as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_BUILD_GRAPH_NOT_FOUND",
            "an explicit production receipt ID is absent or outside the organization",
        ) from exc
    attempt = origin_snapshot.source_fetch_attempt
    if attempt is None:
        _fail(
            "CANONICAL_DIRECT_REVIEW_BUILD_SOURCE_FETCH_REQUIRED",
            "origin snapshot lost its canonical SourceFetchAttempt",
        )
    applied_identity = _load_applied_registry_identity_evidence(
        organization_id=organization_uuid,
        registry_attempt_id=ids["registry_attempt_id"],
        source_evidence_snapshot_id=registry_snapshot.id,
        legal_entity_id=entity.id,
    )
    if applied_identity.identity_bundle_id != identity_bundle.id:
        _fail(
            "CANONICAL_DIRECT_REVIEW_BUILD_IDENTITY_BUNDLE_MISMATCH",
            "explicit identity bundle does not equal the owner-applied receipt",
        )
    profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=organization_uuid,
        profile_attempt_id=ids["issuer_profile_attempt_id"],
        candidate_observation_id=candidate.id,
    )
    registry = load_committed_jiangsu_official_registry_evidence_v1(
        organization_id=organization_uuid,
        registry_attempt_id=ids["registry_attempt_id"],
    )
    target_discovery = _load_related_target_discovery_evidence(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=(ids["related_target_discovery_attempt_id"]),
        target_candidate_observation_id=candidate.id,
    )
    span_matches = tuple(
        item
        for item in origin_snapshot.text_span_documents
        if isinstance(item, dict) and item.get("span_ref") == related.span_ref
    )
    if len(span_matches) != 1 or not isinstance(span_matches[0].get("text_hash"), str):
        _fail(
            "CANONICAL_DIRECT_REVIEW_BUILD_SPAN_INVALID",
            "related observation does not resolve to one exact source span",
        )
    document = {
        "schema_version": CANONICAL_DIRECT_REVIEW_HANDOFF_SCHEMA_V1,
        "organization_id": str(organization_uuid),
        "evaluated_at": evaluated_at.isoformat(),
        "search_run_id": str(run.id),
        "search_run_query_hash": run.query_hash,
        "live_shadow_study_id": str(run.study_id),
        "live_shadow_study_scope_hash": run.study.research_scope_hash,
        "candidate_observation_id": str(candidate.id),
        "candidate_observation_hash": candidate.observation_hash,
        "candidate_source_ref_set_hash": candidate.source_ref_set_hash,
        "source_search_run_id": str(source_run.id),
        "source_search_run_query_hash": source_run.query_hash,
        "source_search_run_study_scope_hash": source_run.study.research_scope_hash,
        "source_candidate_observation_id": str(source_candidate.id),
        "source_candidate_observation_hash": source_candidate.observation_hash,
        "source_candidate_ref_set_hash": source_candidate.source_ref_set_hash,
        "legal_entity_id": str(entity.id),
        "legal_entity_identity_hash": entity.identity_hash,
        "identity_bundle_id": str(identity_bundle.id),
        "identity_bundle_hash": identity_bundle.application_hash,
        "identity_receipt_lineage_kind": applied_identity.receipt_lineage_kind,
        "identity_official_domain_profile_hash": (applied_identity.official_domain_profile_hash),
        "registry_evidence_snapshot_id": str(registry_snapshot.id),
        "registry_evidence_snapshot_hash": registry_snapshot.snapshot_hash,
        "registry_attempt_id": str(registry.registry_attempt_id),
        "registry_result_hash": registry.registry_result_hash,
        "registry_document_hash": registry.registry_document_hash,
        "registry_authority_hash": registry.authority_hash,
        "issuer_profile_attempt_id": str(profile.profile_attempt_id),
        "issuer_profile_result_hash": profile.profile_result_hash,
        "issuer_profile_request_hash": profile.result.request_hash,
        "issuer_profile_allowlisted_hash": profile.result.allowlisted_profile_hash,
        "origin_source_fetch_attempt_id": str(attempt.id),
        "origin_source_fetch_reservation_hash": attempt.reservation_hash,
        "origin_source_fetch_execution_request_hash": attempt.execution_request_hash,
        "origin_source_fetch_staged_result_hash": attempt.staged_result_hash,
        "origin_source_fetch_receipt_hash": attempt.provider_receipt_payload_hash,
        "origin_source_fetch_authority_pin_id": str(authority_pin.id),
        "origin_source_fetch_authority_pin_hash": authority_pin.authority_pin_hash,
        "origin_evidence_snapshot_id": str(origin_snapshot.id),
        "origin_evidence_snapshot_hash": origin_snapshot.snapshot_hash,
        "origin_source_content_hash": origin_snapshot.source_content_hash,
        "origin_sanitized_content_hash": origin_snapshot.sanitized_content_hash,
        "origin_text_span_set_hash": origin_snapshot.text_span_set_hash,
        "origin_span_ref": related.span_ref,
        "origin_span_text_hash": span_matches[0]["text_hash"],
        "related_entity_observation_id": str(related.id),
        "related_entity_selector_hash": related.selector_hash,
        "related_entity_result_hash": related.result_hash,
        "related_entity_target_mention_hash": related.target_mention_hash,
        "related_entity_context_hash": related.relation_context_hash,
        "related_target_discovery_attempt_id": str(
            target_discovery.related_target_discovery_attempt_id
        ),
        "related_target_discovery_result_hash": target_discovery.result_hash,
        "related_target_discovery_authority_hash": target_discovery.authority_hash,
        "related_target_discovery_lineage_hash": target_discovery.lineage_hash,
        "target_discovery_receipt_lineage_kind": "RELATED_TARGET_DISCOVERY",
        "source_verifier_team_run_id": str(team_run.id),
        "source_verifier_team_run_fence_hash": (
            canonical_team_run_qualification_fence_hash(team_run)
        ),
        "account_researcher_work_item_id": str(account_item.id),
        "account_researcher_work_item_fence_hash": (
            canonical_work_item_qualification_fence_hash(account_item)
        ),
        "source_verifier_work_item_id": str(source_item.id),
        "source_verifier_work_item_fence_hash": (
            canonical_work_item_qualification_fence_hash(source_item)
        ),
        "source_verifier_artifact_id": str(artifact.id),
        "source_verifier_artifact_content_hash": artifact.content_hash,
        "source_verifier_proposal_application_id": str(proposal_application.id),
        "source_verifier_proposal_application_fence_hash": (
            canonical_artifact_application_fence_hash(proposal_application)
        ),
    }
    handoff = CanonicalDirectReviewDecisionHandoffV1.model_validate(
        {**document, "handoff_hash": canonical_sha256(document)}
    )
    _assert_exact_graph(handoff=handoff, graph=_load_exact_graph(handoff))
    return handoff


def _assert_direct_review_lineage_shape(
    *,
    predicate_outcomes: Mapping[str, str],
    evidence_by_predicate: Mapping[str, Sequence[UUID]],
    registry_snapshot_id: UUID,
    origin_snapshot_id: UUID,
) -> None:
    if tuple(predicate_outcomes) != tuple(QualificationPredicate.values):
        _fail(
            "CANONICAL_DIRECT_REVIEW_PREDICATE_SET_INVALID",
            "SourceVerifier lineage omitted or reordered a qualification predicate",
        )
    if any(
        predicate_outcomes[code] != PredicateOutcome.PASS for code in _DIRECT_REVIEW_PASS_PREDICATES
    ) or any(
        predicate_outcomes[code] != PredicateOutcome.UNKNOWN
        for code in _DIRECT_REVIEW_UNKNOWN_PREDICATES
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_PREDICATE_SHAPE_INVALID",
            "only first-six PASS and final-two UNKNOWN is admitted",
        )
    expected = {
        **{code: (registry_snapshot_id,) for code in _IDENTITY_PREDICATES},
        **{code: (origin_snapshot_id,) for code in _DIRECT_RELATION_PREDICATES},
        **{code: () for code in _DIRECT_REVIEW_UNKNOWN_PREDICATES},
    }
    if {
        code: tuple(evidence_by_predicate.get(code, ())) for code in QualificationPredicate.values
    } != expected:
        _fail(
            "CANONICAL_DIRECT_REVIEW_EVIDENCE_SHAPE_INVALID",
            "predicate evidence is not the exact identity/origin two-snapshot set",
        )


def _assert_model_valid(instance, *, reason_code: str) -> None:
    try:
        instance.full_clean()
    except ValidationError as exc:
        raise CanonicalDirectReviewApplicationError(
            reason_code,
            "a committed handoff row no longer passes its canonical model contract",
        ) from exc


def _load_exact_graph(
    handoff: CanonicalDirectReviewDecisionHandoffV1,
) -> tuple[
    SearchRun,
    SearchCandidateObservation,
    SearchRun,
    SearchCandidateObservation,
    LegalEntityIdentity,
    SourceEvidenceSnapshot,
    SourceEvidenceSnapshot,
    RelatedEntityObservationAttempt,
    TeamRun,
    TeamWorkItem,
    TeamWorkItem,
    AgentArtifact,
    ArtifactApplication,
]:
    try:
        run = (
            SearchRun.objects.select_for_update(of=("self",))
            .select_related("study")
            .get(
                id=handoff.search_run_id,
                organization_id=handoff.organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        candidate = SearchCandidateObservation.objects.select_for_update(of=("self",)).get(
            id=handoff.candidate_observation_id,
            organization_id=handoff.organization_id,
            search_run=run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_run = (
            SearchRun.objects.select_for_update(of=("self",))
            .select_related("study")
            .get(
                id=handoff.source_search_run_id,
                organization_id=handoff.organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        source_candidate = SearchCandidateObservation.objects.select_for_update(of=("self",)).get(
            id=handoff.source_candidate_observation_id,
            organization_id=handoff.organization_id,
            search_run=source_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        entity = LegalEntityIdentity.objects.select_for_update(of=("self",)).get(
            id=handoff.legal_entity_id,
            organization_id=handoff.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        registry_snapshot = (
            SourceEvidenceSnapshot.objects.select_for_update(of=("self",))
            .select_related("source_fetch_attempt")
            .get(
                id=handoff.registry_evidence_snapshot_id,
                organization_id=handoff.organization_id,
                candidate_observation=candidate,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        origin_snapshot = (
            SourceEvidenceSnapshot.objects.select_for_update(of=("self",))
            .select_related("source_fetch_attempt")
            .get(
                id=handoff.origin_evidence_snapshot_id,
                organization_id=handoff.organization_id,
                candidate_observation=source_candidate,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
        related = RelatedEntityObservationAttempt.objects.select_for_update(of=("self",)).get(
            id=handoff.related_entity_observation_id,
            organization_id=handoff.organization_id,
            source_candidate_observation=source_candidate,
            source_evidence_snapshot=origin_snapshot,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        team_run = TeamRun.objects.select_for_update(of=("self",)).get(
            id=handoff.source_verifier_team_run_id,
            organization_id=handoff.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        account_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
            id=handoff.account_researcher_work_item_id,
            organization_id=handoff.organization_id,
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        source_item = TeamWorkItem.objects.select_for_update(of=("self",)).get(
            id=handoff.source_verifier_work_item_id,
            organization_id=handoff.organization_id,
            team_run=team_run,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        artifact = AgentArtifact.objects.select_for_update(of=("self",)).get(
            id=handoff.source_verifier_artifact_id,
            organization_id=handoff.organization_id,
            team_run=team_run,
            work_item=source_item,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        proposal_application = ArtifactApplication.objects.select_for_update(of=("self",)).get(
            id=handoff.source_verifier_proposal_application_id,
            organization_id=handoff.organization_id,
            artifact=artifact,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchRun.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        LegalEntityIdentity.DoesNotExist,
        SourceEvidenceSnapshot.DoesNotExist,
        RelatedEntityObservationAttempt.DoesNotExist,
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
        AgentArtifact.DoesNotExist,
        ArtifactApplication.DoesNotExist,
    ) as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_EXACT_GRAPH_NOT_FOUND",
            "one exact handoff row is absent or outside the organization/lineage",
        ) from exc
    return (
        run,
        candidate,
        source_run,
        source_candidate,
        entity,
        registry_snapshot,
        origin_snapshot,
        related,
        team_run,
        account_item,
        source_item,
        artifact,
        proposal_application,
    )


def _assert_identity_application(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1,
    candidate: SearchCandidateObservation,
    entity: LegalEntityIdentity,
    registry_snapshot: SourceEvidenceSnapshot,
) -> None:
    try:
        applied = _load_applied_registry_identity_evidence(
            organization_id=handoff.organization_id,
            registry_attempt_id=handoff.registry_attempt_id,
            source_evidence_snapshot_id=handoff.registry_evidence_snapshot_id,
            legal_entity_id=handoff.legal_entity_id,
        )
        profile = load_committed_cninfo_issuer_profile_evidence_v1(
            organization_id=handoff.organization_id,
            profile_attempt_id=handoff.issuer_profile_attempt_id,
            candidate_observation_id=handoff.candidate_observation_id,
        )
        registry = load_committed_jiangsu_official_registry_evidence_v1(
            organization_id=handoff.organization_id,
            registry_attempt_id=handoff.registry_attempt_id,
        )
    except CanonicalDirectReviewApplicationError:
        raise
    except (
        CninfoIssuerProfileExactOperationConflict,
        JiangsuOfficialRegistryExactOperationConflict,
    ) as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_IDENTITY_EXACT_EVIDENCE_INVALID",
            "registry/profile exact evidence failed its frozen consumer",
        ) from exc
    applied_values = {
        "organization_id": handoff.organization_id,
        "registry_attempt_id": handoff.registry_attempt_id,
        "registry_result_hash": handoff.registry_result_hash,
        "registry_document_hash": handoff.registry_document_hash,
        "profile_attempt_id": handoff.issuer_profile_attempt_id,
        "profile_result_hash": handoff.issuer_profile_result_hash,
        "candidate_observation_id": handoff.candidate_observation_id,
        "candidate_observation_hash": handoff.candidate_observation_hash,
        "source_evidence_snapshot_id": handoff.registry_evidence_snapshot_id,
        "source_evidence_snapshot_hash": handoff.registry_evidence_snapshot_hash,
        "legal_entity_id": handoff.legal_entity_id,
        "legal_entity_identity_hash": handoff.legal_entity_identity_hash,
        "identity_bundle_id": handoff.identity_bundle_id,
        "identity_bundle_hash": handoff.identity_bundle_hash,
        "receipt_lineage_kind": handoff.identity_receipt_lineage_kind,
        "official_domain_profile_hash": (handoff.identity_official_domain_profile_hash),
    }
    if any(getattr(applied, key, None) != value for key, value in applied_values.items()):
        _fail(
            "CANONICAL_DIRECT_REVIEW_IDENTITY_APPLICATION_MISMATCH",
            "identity application does not equal the explicit handoff refs/hashes",
        )
    if (
        profile.organization_id != handoff.organization_id
        or profile.profile_attempt_id != handoff.issuer_profile_attempt_id
        or profile.profile_result_hash != handoff.issuer_profile_result_hash
        or profile.candidate_observation_id != candidate.id
        or profile.candidate_observation_hash != candidate.observation_hash
        or profile.result.request_hash != handoff.issuer_profile_request_hash
        or profile.result.allowlisted_profile_hash != handoff.issuer_profile_allowlisted_hash
        or handoff.identity_official_domain_profile_hash != handoff.issuer_profile_allowlisted_hash
        or profile.resolved_identity_id != entity.id
        or profile.resolved_identity_hash != entity.identity_hash
        or profile.result.legal_name != entity.legal_name
        or profile.result.geographic_region != entity.jurisdiction
        or profile.result.official_domain_hint != entity.official_domain
        or profile.result.captured_at > handoff.evaluated_at
        or profile.result.evidence_level != "ISSUER_PROFILE_ORIGIN_ONLY"
        or profile.result.semantic_grants != ()
        or registry.organization_id != handoff.organization_id
        or registry.registry_attempt_id != handoff.registry_attempt_id
        or registry.registry_result_hash != handoff.registry_result_hash
        or registry.registry_document_hash != handoff.registry_document_hash
        or registry.candidate_observation_id != candidate.id
        or registry.candidate_observation_hash != candidate.observation_hash
        or registry.profile_attempt_id != profile.profile_attempt_id
        or registry.profile_result_hash != profile.profile_result_hash
        or registry.authority_hash != handoff.registry_authority_hash
        or registry.result.legal_name != entity.legal_name
        or registry.result.registration_identifier != entity.registration_identifier
        or registry.result.jurisdiction != entity.jurisdiction
        or registry.result.operating_status != LegalEntityOperatingStatus.ACTIVE
        or registry.result.evidence_level != "OFFICIAL_REGISTRY_RECORD"
        or registry.result.semantic_grants != ()
        or registry.result.official_domain is not None
        or entity.verification_evidence_id != registry_snapshot.id
        or entity.verified_at > handoff.evaluated_at
        or entity.operating_status != LegalEntityOperatingStatus.ACTIVE
        or registry_snapshot.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
        or not registry_snapshot.fetch_receipt_verified
        or registry_snapshot.personal_data_present
        or registry_snapshot.receipt_lineage_kind
        != EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY
        or registry_snapshot.official_registry_attempt_id != handoff.registry_attempt_id
        or registry_snapshot.source_fetch_attempt_id is not None
        or registry_snapshot.captured_at > handoff.evaluated_at
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_IDENTITY_EVIDENCE_MISMATCH",
            "field-scoped registry/profile evidence does not close the applied identity",
        )


def _assert_origin_and_related_observation(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1,
    target_run: SearchRun,
    target_candidate: SearchCandidateObservation,
    target_entity: LegalEntityIdentity,
    source_run: SearchRun,
    source_candidate: SearchCandidateObservation,
    origin_snapshot: SourceEvidenceSnapshot,
    related: RelatedEntityObservationAttempt,
) -> None:
    attempt = origin_snapshot.source_fetch_attempt
    if attempt is None:
        _fail(
            "CANONICAL_DIRECT_REVIEW_V2_ORIGIN_REQUIRED",
            "origin evidence has no SourceFetchAttempt",
        )
    try:
        authority_pin = CanonicalSourceFetchV2AuthorityPin.objects.select_for_update(
            of=("self",)
        ).get(
            source_fetch_attempt=attempt,
            organization_id=handoff.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except CanonicalSourceFetchV2AuthorityPin.DoesNotExist as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_V2_AUTHORITY_PIN_REQUIRED",
            "origin snapshot is not a canonical V2 source-fetch commit",
        ) from exc
    _assert_model_valid(
        attempt,
        reason_code="CANONICAL_DIRECT_REVIEW_V2_FETCH_ATTEMPT_INVALID",
    )
    _assert_model_valid(
        authority_pin,
        reason_code="CANONICAL_DIRECT_REVIEW_V2_AUTHORITY_PIN_INVALID",
    )
    span_matches = tuple(
        item
        for item in origin_snapshot.text_span_documents
        if isinstance(item, dict) and item.get("span_ref") == handoff.origin_span_ref
    )
    target_discovery = _load_related_target_discovery_evidence(
        organization_id=handoff.organization_id,
        related_target_discovery_attempt_id=(handoff.related_target_discovery_attempt_id),
        target_candidate_observation_id=target_candidate.id,
    )
    if (
        attempt.id != handoff.origin_source_fetch_attempt_id
        or source_run.id != handoff.source_search_run_id
        or source_run.status != SearchRunStatus.COMPLETED
        or source_run.query_contract_version != LIVE_SEARCH_CONTRACT_VERSION
        or source_run.query_hash != handoff.source_search_run_query_hash
        or source_run.study.research_scope_hash != handoff.source_search_run_study_scope_hash
        or source_run.study_id != target_run.study_id
        or source_run.mandate_id != target_run.mandate_id
        or source_run.mandate_version != target_run.mandate_version
        or source_run.runtime_binding_id != target_run.runtime_binding_id
        or source_run.runtime_activation_epoch != target_run.runtime_activation_epoch
        or source_run.runtime_generation != target_run.runtime_generation
        or source_candidate.id != handoff.source_candidate_observation_id
        or source_candidate.id == target_candidate.id
        or source_candidate.observation_hash != handoff.source_candidate_observation_hash
        or source_candidate.source_ref_set_hash != handoff.source_candidate_ref_set_hash
        or attempt.search_run_id != source_run.id
        or attempt.candidate_observation_id != source_candidate.id
        or attempt.status != SearchAttemptStatus.SUCCEEDED
        or attempt.operation_key is None
        or attempt.provider_admission_id is None
        or attempt.ledger_completed_at is None
        or attempt.reservation_hash != handoff.origin_source_fetch_reservation_hash
        or attempt.execution_request_hash != handoff.origin_source_fetch_execution_request_hash
        or attempt.staged_result_hash != handoff.origin_source_fetch_staged_result_hash
        or attempt.provider_receipt_payload_hash != handoff.origin_source_fetch_receipt_hash
        or authority_pin.id != handoff.origin_source_fetch_authority_pin_id
        or authority_pin.authority_pin_hash != handoff.origin_source_fetch_authority_pin_hash
        or origin_snapshot.snapshot_hash != handoff.origin_evidence_snapshot_hash
        or origin_snapshot.source_content_hash != handoff.origin_source_content_hash
        or origin_snapshot.sanitized_content_hash != handoff.origin_sanitized_content_hash
        or origin_snapshot.text_span_set_hash != handoff.origin_text_span_set_hash
        or origin_snapshot.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
        or origin_snapshot.receipt_lineage_kind != EvidenceReceiptLineageKind.SOURCE_FETCH
        or origin_snapshot.official_registry_attempt_id is not None
        or not origin_snapshot.fetch_receipt_verified
        or origin_snapshot.personal_data_present
        or origin_snapshot.captured_at > handoff.evaluated_at
        or len(span_matches) != 1
        or span_matches[0].get("text_hash") != handoff.origin_span_text_hash
        or related.status != SearchAttemptStatus.SUCCEEDED
        or related.completed_at is None
        or related.completed_at > handoff.evaluated_at
        or related.source_evidence_snapshot_id != origin_snapshot.id
        or related.source_candidate_observation_id != source_candidate.id
        or related.span_ref != handoff.origin_span_ref
        or related.source_snapshot_hash != origin_snapshot.snapshot_hash
        or related.source_sanitized_content_hash != origin_snapshot.sanitized_content_hash
        or related.source_text_span_set_hash != origin_snapshot.text_span_set_hash
        or related.selector_hash != handoff.related_entity_selector_hash
        or related.result_hash != handoff.related_entity_result_hash
        or related.target_mention_hash != handoff.related_entity_target_mention_hash
        or related.relation_context_hash != handoff.related_entity_context_hash
        or related.result_document.get("qualification_grants") != []
        or related.customer_side_effects
        or related.customer_write_operations
        or target_discovery.organization_id != handoff.organization_id
        or target_discovery.related_target_discovery_attempt_id
        != handoff.related_target_discovery_attempt_id
        or target_discovery.receipt_ref
        != f"related-target-discovery-attempt:{handoff.related_target_discovery_attempt_id}"
        or target_discovery.result_hash != handoff.related_target_discovery_result_hash
        or target_discovery.authority_hash != handoff.related_target_discovery_authority_hash
        or target_discovery.lineage_hash != handoff.related_target_discovery_lineage_hash
        or target_discovery.related_entity_observation_id != related.id
        or target_discovery.related_entity_observation_result_hash != related.result_hash
        or target_discovery.source_study_id != source_run.study_id
        or target_discovery.source_search_run_id != source_run.id
        or target_discovery.source_search_run_query_hash != source_run.query_hash
        or target_discovery.source_candidate_observation_id != source_candidate.id
        or target_discovery.source_candidate_observation_hash != source_candidate.observation_hash
        or target_discovery.source_evidence_snapshot_id != origin_snapshot.id
        or target_discovery.source_evidence_snapshot_hash != origin_snapshot.snapshot_hash
        or target_discovery.source_text_span_set_hash != origin_snapshot.text_span_set_hash
        or target_discovery.source_span_ref != handoff.origin_span_ref
        or target_discovery.source_span_text_hash != handoff.origin_span_text_hash
        or target_discovery.target_search_run_id != target_run.id
        or target_discovery.target_search_run_query_hash != target_run.query_hash
        or target_discovery.target_candidate_observation_id != target_candidate.id
        or target_discovery.target_candidate_observation_hash != target_candidate.observation_hash
        or target_discovery.target_profile_attempt_id != handoff.issuer_profile_attempt_id
        or target_discovery.target_profile_result_hash != handoff.issuer_profile_result_hash
        or target_discovery.target_profile_allowlist_hash != handoff.issuer_profile_allowlisted_hash
        or target_discovery.legal_name != target_entity.legal_name
        or target_discovery.geographic_region != target_entity.jurisdiction
        or target_discovery.official_domain_hint != target_entity.official_domain
        or handoff.target_discovery_receipt_lineage_kind != "RELATED_TARGET_DISCOVERY"
        or target_discovery.customer_side_effect_count
        or target_discovery.external_write_count
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_V2_RELATED_EVIDENCE_MISMATCH",
            "V2 origin span or exact related-entity observation drifted",
        )


def _assert_runtime_artifact_graph(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1,
    run: SearchRun,
    candidate: SearchCandidateObservation,
    related: RelatedEntityObservationAttempt,
    team_run: TeamRun,
    account_item: TeamWorkItem,
    source_item: TeamWorkItem,
    artifact: AgentArtifact,
    proposal_application: ArtifactApplication,
) -> None:
    required_source_refs = {
        f"source-fetch-attempt:{handoff.origin_source_fetch_attempt_id}",
        f"source-evidence-snapshot:{handoff.origin_evidence_snapshot_id}",
        f"related-entity-observation-attempt:{related.id}",
        (f"related-target-discovery-attempt:{handoff.related_target_discovery_attempt_id}"),
        handoff.origin_span_ref,
    }
    if (
        team_run.id != handoff.source_verifier_team_run_id
        or canonical_team_run_qualification_fence_hash(team_run)
        != handoff.source_verifier_team_run_fence_hash
        or team_run.runtime_binding_id != run.runtime_binding_id
        or team_run.mandate_id != run.mandate_id
        or team_run.mandate_version != run.mandate_version
        or team_run.correlation_id != run.correlation_id
        or team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}
        or account_item.id != handoff.account_researcher_work_item_id
        or canonical_work_item_qualification_fence_hash(account_item)
        != handoff.account_researcher_work_item_fence_hash
        or account_item.assigned_role != AgentRole.ACCOUNT_RESEARCHER
        or account_item.subject_id != candidate.id
        or account_item.status != TeamWorkItemStatus.SUCCEEDED
        or source_item.id != handoff.source_verifier_work_item_id
        or canonical_work_item_qualification_fence_hash(source_item)
        != handoff.source_verifier_work_item_fence_hash
        or source_item.assigned_role != AgentRole.SOURCE_VERIFIER
        or source_item.work_type != REFETCH_AND_VERIFY_ACCOUNT_SOURCES
        or source_item.subject_type != "SEARCH_CANDIDATE_OBSERVATION"
        or source_item.subject_id != candidate.id
        or source_item.status != TeamWorkItemStatus.SUCCEEDED
        or source_item.output_artifact_ids != [str(artifact.id)]
        or artifact.id != handoff.source_verifier_artifact_id
        or artifact.content_hash != handoff.source_verifier_artifact_content_hash
        or artifact.producer_role != AgentRole.SOURCE_VERIFIER
        or artifact.artifact_type != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1
        or artifact.schema_version != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE
        or artifact.created_at > handoff.evaluated_at
        or not required_source_refs.issubset(set(artifact.source_refs))
        or proposal_application.id != handoff.source_verifier_proposal_application_id
        or canonical_artifact_application_fence_hash(proposal_application)
        != handoff.source_verifier_proposal_application_fence_hash
        or proposal_application.application_type
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1
        or proposal_application.target_entity_type
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1
        or proposal_application.target_entity_id != candidate.id
        or proposal_application.target_version != 1
        or proposal_application.application_service_version
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1
        or proposal_application.policy_version
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1
        or proposal_application.applied_at > handoff.evaluated_at
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_GRAPH_MISMATCH",
            "TeamRun/WorkItem/Artifact/proposal application refs or hashes drifted",
        )


def _assert_exact_graph(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1,
    graph: tuple,
) -> None:
    (
        run,
        candidate,
        source_run,
        source_candidate,
        entity,
        registry_snapshot,
        origin_snapshot,
        related,
        team_run,
        account_item,
        source_item,
        artifact,
        proposal_application,
    ) = graph
    for instance, reason_code in (
        (run, "CANONICAL_DIRECT_REVIEW_SEARCH_RUN_INVALID"),
        (candidate, "CANONICAL_DIRECT_REVIEW_CANDIDATE_INVALID"),
        (source_run, "CANONICAL_DIRECT_REVIEW_SOURCE_SEARCH_RUN_INVALID"),
        (source_candidate, "CANONICAL_DIRECT_REVIEW_SOURCE_CANDIDATE_INVALID"),
        (entity, "CANONICAL_DIRECT_REVIEW_IDENTITY_INVALID"),
        (registry_snapshot, "CANONICAL_DIRECT_REVIEW_REGISTRY_SNAPSHOT_INVALID"),
        (origin_snapshot, "CANONICAL_DIRECT_REVIEW_ORIGIN_SNAPSHOT_INVALID"),
        (related, "CANONICAL_DIRECT_REVIEW_RELATED_OBSERVATION_INVALID"),
    ):
        _assert_model_valid(instance, reason_code=reason_code)
    if (
        run.status != SearchRunStatus.COMPLETED
        or run.query_contract_version != LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1
        or run.query_hash != handoff.search_run_query_hash
        or run.study_id != handoff.live_shadow_study_id
        or run.study.research_scope_hash != handoff.live_shadow_study_scope_hash
        or candidate.observation_hash != handoff.candidate_observation_hash
        or candidate.source_ref_set_hash != handoff.candidate_source_ref_set_hash
        or candidate.resolved_identity_id != entity.id
        or entity.identity_hash != handoff.legal_entity_identity_hash
        or registry_snapshot.snapshot_hash != handoff.registry_evidence_snapshot_hash
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_SEARCH_IDENTITY_SCOPE_MISMATCH",
            "SearchRun/Candidate/identity refs or hashes differ from the v8 handoff",
        )
    _assert_identity_application(
        handoff=handoff,
        candidate=candidate,
        entity=entity,
        registry_snapshot=registry_snapshot,
    )
    _assert_origin_and_related_observation(
        handoff=handoff,
        target_run=run,
        target_candidate=candidate,
        target_entity=entity,
        source_run=source_run,
        source_candidate=source_candidate,
        origin_snapshot=origin_snapshot,
        related=related,
    )
    _assert_runtime_artifact_graph(
        handoff=handoff,
        run=run,
        candidate=candidate,
        related=related,
        team_run=team_run,
        account_item=account_item,
        source_item=source_item,
        artifact=artifact,
        proposal_application=proposal_application,
    )


def _existing_qualification_application(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1,
    artifact: AgentArtifact,
) -> tuple[ArtifactApplication, ShadowQualificationDecision] | None:
    applications = list(
        ArtifactApplication.objects.select_for_update(of=("self",))
        .filter(
            organization_id=handoff.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            artifact=artifact,
            application_type=SOURCE_VERIFICATION_QUALIFICATION_APPLICATION,
            target_entity_type=SOURCE_VERIFICATION_QUALIFICATION_TARGET,
        )
        .order_by("id")[:2]
    )
    if len(applications) > 1:
        _fail(
            "CANONICAL_DIRECT_REVIEW_QUALIFICATION_APPLICATION_AMBIGUOUS",
            "one SourceVerifier Artifact was applied to more than one decision",
        )
    if not applications:
        return None
    application = applications[0]
    try:
        decision = ShadowQualificationDecision.objects.select_for_update(of=("self",)).get(
            id=application.target_entity_id,
            organization_id=handoff.organization_id,
            search_run_id=handoff.search_run_id,
            legal_entity_id=handoff.legal_entity_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except ShadowQualificationDecision.DoesNotExist as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_REPLAY_DECISION_INVALID",
            "the exact qualification application target is absent or out of scope",
        ) from exc
    return application, decision


def _assert_decision_result(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1,
    decision: ShadowQualificationDecision,
    qualification_application: ArtifactApplication,
    artifact: AgentArtifact,
) -> None:
    if (
        decision.search_run_id != handoff.search_run_id
        or decision.legal_entity_id != handoff.legal_entity_id
        or decision.buyer_signal_id is not None
        or decision.rule_version != CANONICAL_DIRECT_REVIEW_RULE_V1
        or decision.evaluated_at != handoff.evaluated_at
        or decision.qualification_level != QualificationLevel.VERIFIED_DIRECT_ACCOUNT
        or decision.recommendation != ShadowRecommendation.REVIEW
        or not decision.shadow_only
        or decision.customer_side_effects
        or qualification_application.artifact_id != artifact.id
        or qualification_application.target_entity_id != decision.id
        or qualification_application.target_version != decision.decision_version
        or qualification_application.application_service_version
        != SOURCE_VERIFICATION_QUALIFICATION_SERVICE_VERSION
        or qualification_application.policy_version
        != SOURCE_VERIFICATION_QUALIFICATION_POLICY_VERSION
    ):
        _fail(
            "CANONICAL_DIRECT_REVIEW_DECISION_RESULT_INVALID",
            "qualification decision/application is not the exact REVIEW-only result",
        )
    try:
        validate_source_verification_application_for_decision(decision=decision)
    except MarketResearchLedgerError as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_DECISION_REVALIDATION_FAILED",
            "SourceVerifier qualification application no longer revalidates",
        ) from exc


def _result(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1,
    decision: ShadowQualificationDecision,
    application: ArtifactApplication,
    replayed: bool,
) -> CanonicalDirectReviewDecisionResultV1:
    application_hash = canonical_artifact_application_fence_hash(application)
    receipt_document = {
        "schema_version": CANONICAL_DIRECT_REVIEW_RECEIPT_SCHEMA_V1,
        "organization_id": str(handoff.organization_id),
        "search_run_id": str(handoff.search_run_id),
        "candidate_observation_id": str(handoff.candidate_observation_id),
        "legal_entity_id": str(handoff.legal_entity_id),
        "source_verifier_artifact_id": str(handoff.source_verifier_artifact_id),
        "source_verifier_artifact_content_hash": (handoff.source_verifier_artifact_content_hash),
        "qualification_decision_id": str(decision.id),
        "qualification_decision_hash": decision.decision_hash,
        "qualification_decision_input_hash": decision.decision_input_hash,
        "qualification_application_id": str(application.id),
        "qualification_application_fence_hash": application_hash,
        "handoff_hash": handoff.handoff_hash,
        "qualification_level": "VERIFIED_DIRECT_ACCOUNT",
        "recommendation": "REVIEW",
        "buyer_signal_id": None,
        "qualification_grant": False,
        "buyer_signal_authorization": "NONE",
        "page_authorization": "NONE",
        "journey_authorization": "NONE",
        "delivery_authorization": "NONE",
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    return CanonicalDirectReviewDecisionResultV1(
        organization_id=handoff.organization_id,
        search_run_id=handoff.search_run_id,
        candidate_observation_id=handoff.candidate_observation_id,
        legal_entity_id=handoff.legal_entity_id,
        source_verifier_artifact_id=handoff.source_verifier_artifact_id,
        source_verifier_artifact_content_hash=(handoff.source_verifier_artifact_content_hash),
        qualification_decision_id=decision.id,
        qualification_decision_hash=decision.decision_hash,
        qualification_decision_input_hash=decision.decision_input_hash,
        qualification_application_id=application.id,
        qualification_application_fence_hash=application_hash,
        handoff_hash=handoff.handoff_hash,
        replayed=replayed,
        receipt_hash=canonical_sha256(receipt_document),
    )


@transaction.atomic
def apply_canonical_direct_review_decision(
    *,
    handoff: CanonicalDirectReviewDecisionHandoffV1 | dict[str, object],
) -> CanonicalDirectReviewDecisionResultV1:
    """Apply exactly one Artifact-derived direct REVIEW; never buyer/send authority."""

    validated_handoff = _validated_handoff(handoff)
    graph = _load_exact_graph(validated_handoff)
    _assert_exact_graph(handoff=validated_handoff, graph=graph)
    (
        run,
        _candidate,
        _source_run,
        _source_candidate,
        entity,
        registry_snapshot,
        origin_snapshot,
        _related,
        _team_run,
        _account_item,
        _source_item,
        artifact,
        _proposal_application,
    ) = graph
    try:
        lineage = _validated_source_verification_artifact_lineage(
            organization_id=validated_handoff.organization_id,
            run=run,
            entity=entity,
            artifact_id=artifact.id,
            evaluated_at=validated_handoff.evaluated_at,
        )
    except MarketResearchLedgerError as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_ARTIFACT_VALIDATION_FAILED",
            "strict SourceVerifier Artifact validation failed",
        ) from exc
    _assert_direct_review_lineage_shape(
        predicate_outcomes=lineage.predicate_outcomes,
        evidence_by_predicate=lineage.evidence_by_predicate,
        registry_snapshot_id=registry_snapshot.id,
        origin_snapshot_id=origin_snapshot.id,
    )
    existing = _existing_qualification_application(
        handoff=validated_handoff,
        artifact=artifact,
    )
    if existing is not None:
        application, decision = existing
        _assert_decision_result(
            handoff=validated_handoff,
            decision=decision,
            qualification_application=application,
            artifact=artifact,
        )
        return _result(
            handoff=validated_handoff,
            decision=decision,
            application=application,
            replayed=True,
        )
    try:
        decision = evaluate_shadow_qualification(
            organization_id=validated_handoff.organization_id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            predicate_outcomes=lineage.predicate_outcomes,
            evidence_by_predicate=lineage.evidence_by_predicate,
            rule_version=CANONICAL_DIRECT_REVIEW_RULE_V1,
            evaluated_at=validated_handoff.evaluated_at,
            buyer_signal_id=None,
            source_verification_artifact_id=artifact.id,
        )
        application = ArtifactApplication.objects.select_for_update(of=("self",)).get(
            organization_id=validated_handoff.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            artifact=artifact,
            application_type=SOURCE_VERIFICATION_QUALIFICATION_APPLICATION,
            target_entity_type=SOURCE_VERIFICATION_QUALIFICATION_TARGET,
            target_entity_id=decision.id,
            target_version=decision.decision_version,
        )
    except (ArtifactApplication.DoesNotExist, MarketResearchLedgerError) as exc:
        raise CanonicalDirectReviewApplicationError(
            "CANONICAL_DIRECT_REVIEW_DECISION_APPLICATION_FAILED",
            "deterministic qualification application failed closed",
        ) from exc
    _assert_decision_result(
        handoff=validated_handoff,
        decision=decision,
        qualification_application=application,
        artifact=artifact,
    )
    return _result(
        handoff=validated_handoff,
        decision=decision,
        application=application,
        replayed=False,
    )


__all__ = [
    "CANONICAL_DIRECT_REVIEW_HANDOFF_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_RECEIPT_SCHEMA_V1",
    "CANONICAL_DIRECT_REVIEW_RULE_V1",
    "CanonicalDirectReviewApplicationError",
    "CanonicalDirectReviewDecisionHandoffV1",
    "CanonicalDirectReviewDecisionResultV1",
    "apply_canonical_direct_review_decision",
    "build_canonical_direct_review_decision_handoff_v1",
    "canonical_artifact_application_fence_hash",
    "canonical_team_run_qualification_fence_hash",
    "canonical_work_item_qualification_fence_hash",
]
