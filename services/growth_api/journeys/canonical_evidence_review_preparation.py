"""Exact-ref production preparation for one private evidence-review subject.

This is the only write-facing coordinator between committed canonical
qualification rows and the immutable account supplement.  Its input is a
fully hashed handoff document: the coordinator never discovers a latest
decision, registry attempt, issuer profile, identity, or Catalog snapshot.

The resulting ``EVIDENCE_REVIEW`` projection is an evidence disclosure, not a
qualification or page grant.  This module performs no Provider, model,
Temporal, Catalog HTTP, page, channel, or send I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal, NoReturn
from uuid import UUID

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator

from providers.contracts import canonical_sha256

from .canonical_account_supplements import (
    CanonicalAccountSupplementError,
    build_canonical_research_review_source_bindings,
    canonical_account_supplement_source_bindings_hash,
    materialize_canonical_account_supplement,
    project_canonical_supplement_evidence_review,
)
from .models import CanonicalSupplementStatus

CANONICAL_EVIDENCE_REVIEW_HANDOFF_SCHEMA_V1 = "showra.growth.canonical-evidence-review-handoff.v1"
CANONICAL_EVIDENCE_REVIEW_PREPARATION_RECEIPT_SCHEMA_V1 = (
    "showra.growth.canonical-evidence-review-preparation-receipt.v1"
)

ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class CanonicalEvidenceReviewPreparationError(ValueError):
    """Stable fail-closed error for the production handoff boundary."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> NoReturn:
    raise CanonicalEvidenceReviewPreparationError(reason_code, message)


class CanonicalEvidenceReviewSupplementHandoffV1(BaseModel):
    """Complete caller-held refs/hashes; no field may be resolved by discovery."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.canonical-evidence-review-handoff.v1"] = (
        CANONICAL_EVIDENCE_REVIEW_HANDOFF_SCHEMA_V1
    )
    organization_id: UUID
    qualification_decision_id: UUID
    qualification_decision_hash: ContentHash
    live_shadow_study_id: UUID
    live_shadow_study_scope_hash: ContentHash
    candidate_observation_id: UUID
    candidate_observation_hash: ContentHash
    legal_entity_id: UUID
    legal_entity_identity_hash: ContentHash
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
    product_snapshot_id: UUID
    product_snapshot_hash: ContentHash
    product_promotion_assessment_id: UUID
    product_promotion_assessment_hash: ContentHash
    product_market_hypothesis_id: UUID
    product_market_hypothesis_hash: ContentHash
    handoff_hash: ContentHash

    @model_validator(mode="after")
    def hash_matches_handoff(self) -> CanonicalEvidenceReviewSupplementHandoffV1:
        document = self.model_dump(mode="json", exclude={"handoff_hash"})
        if canonical_sha256(document) != self.handoff_hash:
            raise ValueError("canonical evidence-review handoff hash mismatch")
        return self


@dataclass(frozen=True, slots=True)
class CanonicalEvidenceReviewPreparationResultV1:
    organization_id: UUID
    qualification_decision_id: UUID
    qualification_decision_hash: str
    supplement_id: UUID
    supplement_hash: str
    supplement_status: str
    source_bindings_hash: str
    identity_evidence_bundle_hash: str
    qualification_projection_hash: str
    handoff_hash: str
    receipt_hash: str
    qualification_grant: bool = False
    buyer_signal_authorization: str = "NONE"
    page_authorization: str = "NONE"
    interaction_authorization: str = "NONE"
    journey_authorization: str = "NONE"
    delivery_authorization: str = "NONE"
    public_access: bool = False
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": CANONICAL_EVIDENCE_REVIEW_PREPARATION_RECEIPT_SCHEMA_V1,
            "organization_id": str(self.organization_id),
            "qualification_decision_id": str(self.qualification_decision_id),
            "qualification_decision_hash": self.qualification_decision_hash,
            "supplement_id": str(self.supplement_id),
            "supplement_hash": self.supplement_hash,
            "supplement_status": self.supplement_status,
            "source_bindings_hash": self.source_bindings_hash,
            "identity_evidence_bundle_hash": self.identity_evidence_bundle_hash,
            "qualification_projection_hash": self.qualification_projection_hash,
            "handoff_hash": self.handoff_hash,
            "qualification_grant": self.qualification_grant,
            "buyer_signal_authorization": self.buyer_signal_authorization,
            "page_authorization": self.page_authorization,
            "interaction_authorization": self.interaction_authorization,
            "journey_authorization": self.journey_authorization,
            "delivery_authorization": self.delivery_authorization,
            "public_access": self.public_access,
            "provider_call_count": self.provider_call_count,
            "provider_send_count": self.provider_send_count,
            "customer_side_effect_count": self.customer_side_effect_count,
            "receipt_hash": self.receipt_hash,
        }


def _validated_handoff(
    value: CanonicalEvidenceReviewSupplementHandoffV1 | dict[str, object],
) -> CanonicalEvidenceReviewSupplementHandoffV1:
    try:
        return CanonicalEvidenceReviewSupplementHandoffV1.model_validate(value)
    except (TypeError, ValueError) as exc:
        raise CanonicalEvidenceReviewPreparationError(
            "CANONICAL_EVIDENCE_REVIEW_HANDOFF_INVALID",
            "the exact-ref handoff failed its frozen schema or hash",
        ) from exc


def _assert_exact_handoff(
    *,
    handoff: CanonicalEvidenceReviewSupplementHandoffV1,
    bindings,
) -> None:
    identity = bindings.identity_evidence_bundle
    registry = identity.registry_exact
    profile = identity.issuer_profile
    registry_snapshot = identity.registry_evidence
    expected_pairs = (
        (
            bindings.qualification_decision_id,
            handoff.qualification_decision_id,
            "qualification decision id",
        ),
        (
            bindings.qualification_decision_hash,
            handoff.qualification_decision_hash,
            "qualification decision hash",
        ),
        (bindings.live_shadow_study_id, handoff.live_shadow_study_id, "study id"),
        (
            bindings.live_shadow_study_scope_hash,
            handoff.live_shadow_study_scope_hash,
            "study scope hash",
        ),
        (
            bindings.candidate_observation_id,
            handoff.candidate_observation_id,
            "candidate observation id",
        ),
        (
            bindings.candidate_observation_hash,
            handoff.candidate_observation_hash,
            "candidate observation hash",
        ),
        (bindings.legal_entity_id, handoff.legal_entity_id, "legal entity id"),
        (
            bindings.legal_entity_identity_hash,
            handoff.legal_entity_identity_hash,
            "legal entity identity hash",
        ),
        (
            registry_snapshot.snapshot_id,
            handoff.registry_evidence_snapshot_id,
            "registry SourceEvidenceSnapshot id",
        ),
        (
            registry_snapshot.snapshot_hash,
            handoff.registry_evidence_snapshot_hash,
            "registry SourceEvidenceSnapshot hash",
        ),
        (registry.registry_attempt_id, handoff.registry_attempt_id, "registry attempt id"),
        (
            registry.registry_result_hash,
            handoff.registry_result_hash,
            "registry result hash",
        ),
        (
            registry.registry_document_hash,
            handoff.registry_document_hash,
            "registry document hash",
        ),
        (
            registry.authority_hash,
            handoff.registry_authority_hash,
            "registry authority hash",
        ),
        (
            profile.profile_attempt_id,
            handoff.issuer_profile_attempt_id,
            "issuer-profile attempt id",
        ),
        (
            profile.profile_result_hash,
            handoff.issuer_profile_result_hash,
            "issuer-profile result hash",
        ),
        (
            profile.profile_request_hash,
            handoff.issuer_profile_request_hash,
            "issuer-profile request hash",
        ),
        (
            profile.allowlisted_profile_hash,
            handoff.issuer_profile_allowlisted_hash,
            "issuer-profile allowlist hash",
        ),
        (
            bindings.product_snapshot_id,
            handoff.product_snapshot_id,
            "ProductSnapshot id",
        ),
        (
            bindings.product_snapshot_hash,
            handoff.product_snapshot_hash,
            "ProductSnapshot hash",
        ),
        (
            bindings.product_promotion_assessment_id,
            handoff.product_promotion_assessment_id,
            "ProductPromotionAssessment id",
        ),
        (
            bindings.product_promotion_assessment_hash,
            handoff.product_promotion_assessment_hash,
            "ProductPromotionAssessment hash",
        ),
        (
            bindings.product_market_hypothesis_id,
            handoff.product_market_hypothesis_id,
            "ProductMarketHypothesis id",
        ),
        (
            bindings.product_market_hypothesis_hash,
            handoff.product_market_hypothesis_hash,
            "ProductMarketHypothesis hash",
        ),
    )
    mismatches = tuple(label for actual, expected, label in expected_pairs if actual != expected)
    if mismatches:
        _fail(
            "CANONICAL_EVIDENCE_REVIEW_HANDOFF_MISMATCH",
            "committed rows differ from the exact handoff: " + ", ".join(mismatches),
        )


@transaction.atomic
def build_canonical_evidence_review_supplement_handoff_v1(
    *,
    organization_id: UUID | str,
    qualification_decision_id: UUID | str,
    qualification_decision_hash: str,
    registry_attempt_id: UUID | str,
    issuer_profile_attempt_id: UUID | str,
    candidate_observation_id: UUID | str,
) -> CanonicalEvidenceReviewSupplementHandoffV1:
    """Rebuild the complete handoff from explicit durable receipt identifiers.

    Callers cannot submit facts, predicate outcomes, evidence text, Product
    refs, or identity hashes.  The server derives those values from the exact
    immutable decision/Study and owner-backed registry/profile consumers.
    """

    try:
        bindings = build_canonical_research_review_source_bindings(
            organization_id=organization_id,
            decision_id=qualification_decision_id,
            registry_attempt_id=registry_attempt_id,
            issuer_profile_attempt_id=issuer_profile_attempt_id,
            issuer_profile_candidate_observation_id=candidate_observation_id,
        )
    except CanonicalAccountSupplementError as exc:
        raise CanonicalEvidenceReviewPreparationError(
            exc.reason_code,
            "canonical evidence-review handoff construction failed closed",
        ) from exc
    except (TypeError, ValueError) as exc:
        raise CanonicalEvidenceReviewPreparationError(
            "CANONICAL_EVIDENCE_REVIEW_RECEIPT_IDS_INVALID",
            "explicit decision/registry/profile/candidate identifiers are invalid",
        ) from exc
    try:
        expected_decision_id = UUID(str(qualification_decision_id))
        expected_candidate_id = UUID(str(candidate_observation_id))
    except (TypeError, ValueError) as exc:
        raise CanonicalEvidenceReviewPreparationError(
            "CANONICAL_EVIDENCE_REVIEW_RECEIPT_IDS_INVALID",
            "explicit decision or candidate identifier is invalid",
        ) from exc
    if (
        bindings.qualification_decision_id != expected_decision_id
        or bindings.qualification_decision_hash != qualification_decision_hash
        or bindings.candidate_observation_id != expected_candidate_id
    ):
        _fail(
            "CANONICAL_EVIDENCE_REVIEW_DECISION_RECEIPT_MISMATCH",
            "the committed decision/candidate differs from the explicit receipt",
        )
    identity = bindings.identity_evidence_bundle
    registry = identity.registry_exact
    profile = identity.issuer_profile
    registry_snapshot = identity.registry_evidence
    document = {
        "schema_version": CANONICAL_EVIDENCE_REVIEW_HANDOFF_SCHEMA_V1,
        "organization_id": str(UUID(str(organization_id))),
        "qualification_decision_id": str(bindings.qualification_decision_id),
        "qualification_decision_hash": bindings.qualification_decision_hash,
        "live_shadow_study_id": str(bindings.live_shadow_study_id),
        "live_shadow_study_scope_hash": bindings.live_shadow_study_scope_hash,
        "candidate_observation_id": str(bindings.candidate_observation_id),
        "candidate_observation_hash": bindings.candidate_observation_hash,
        "legal_entity_id": str(bindings.legal_entity_id),
        "legal_entity_identity_hash": bindings.legal_entity_identity_hash,
        "registry_evidence_snapshot_id": str(registry_snapshot.snapshot_id),
        "registry_evidence_snapshot_hash": registry_snapshot.snapshot_hash,
        "registry_attempt_id": str(registry.registry_attempt_id),
        "registry_result_hash": registry.registry_result_hash,
        "registry_document_hash": registry.registry_document_hash,
        "registry_authority_hash": registry.authority_hash,
        "issuer_profile_attempt_id": str(profile.profile_attempt_id),
        "issuer_profile_result_hash": profile.profile_result_hash,
        "issuer_profile_request_hash": profile.profile_request_hash,
        "issuer_profile_allowlisted_hash": profile.allowlisted_profile_hash,
        "product_snapshot_id": str(bindings.product_snapshot_id),
        "product_snapshot_hash": bindings.product_snapshot_hash,
        "product_promotion_assessment_id": str(bindings.product_promotion_assessment_id),
        "product_promotion_assessment_hash": (bindings.product_promotion_assessment_hash),
        "product_market_hypothesis_id": str(bindings.product_market_hypothesis_id),
        "product_market_hypothesis_hash": bindings.product_market_hypothesis_hash,
    }
    return CanonicalEvidenceReviewSupplementHandoffV1.model_validate(
        {**document, "handoff_hash": canonical_sha256(document)}
    )


@transaction.atomic
def prepare_canonical_evidence_review_supplement(
    *,
    handoff: CanonicalEvidenceReviewSupplementHandoffV1 | dict[str, object],
) -> CanonicalEvidenceReviewPreparationResultV1:
    """Build, persist, and project one exact three-verified/three-unknown ledger."""

    validated_handoff = _validated_handoff(handoff)
    try:
        bindings = build_canonical_research_review_source_bindings(
            organization_id=validated_handoff.organization_id,
            decision_id=validated_handoff.qualification_decision_id,
            registry_attempt_id=validated_handoff.registry_attempt_id,
            issuer_profile_attempt_id=validated_handoff.issuer_profile_attempt_id,
            issuer_profile_candidate_observation_id=(validated_handoff.candidate_observation_id),
        )
        _assert_exact_handoff(handoff=validated_handoff, bindings=bindings)
        supplement = materialize_canonical_account_supplement(
            organization_id=validated_handoff.organization_id,
            decision_id=validated_handoff.qualification_decision_id,
            source_bindings=bindings,
        )
        projection = project_canonical_supplement_evidence_review(supplement)
    except CanonicalEvidenceReviewPreparationError:
        raise
    except CanonicalAccountSupplementError as exc:
        raise CanonicalEvidenceReviewPreparationError(
            exc.reason_code,
            "canonical supplement preparation failed closed",
        ) from exc

    if supplement.status != CanonicalSupplementStatus.REVIEW:
        _fail(
            "CANONICAL_EVIDENCE_REVIEW_STATUS_INVALID",
            "the prepared supplement is not the exact REVIEW-only shape",
        )
    bindings_hash = canonical_account_supplement_source_bindings_hash(bindings)
    if supplement.source_bindings_hash != bindings_hash:
        _fail(
            "CANONICAL_EVIDENCE_REVIEW_BINDINGS_HASH_MISMATCH",
            "the persisted supplement does not match the prepared bindings",
        )
    receipt_document = {
        "schema_version": CANONICAL_EVIDENCE_REVIEW_PREPARATION_RECEIPT_SCHEMA_V1,
        "organization_id": str(validated_handoff.organization_id),
        "qualification_decision_id": str(bindings.qualification_decision_id),
        "qualification_decision_hash": bindings.qualification_decision_hash,
        "supplement_id": str(supplement.id),
        "supplement_hash": supplement.supplement_hash,
        "supplement_status": supplement.status,
        "source_bindings_hash": supplement.source_bindings_hash,
        "identity_evidence_bundle_hash": (bindings.identity_evidence_bundle.bundle_hash),
        "qualification_projection_hash": projection.projection_hash,
        "handoff_hash": validated_handoff.handoff_hash,
        "qualification_grant": False,
        "buyer_signal_authorization": "NONE",
        "page_authorization": "NONE",
        "interaction_authorization": "NONE",
        "journey_authorization": "NONE",
        "delivery_authorization": "NONE",
        "public_access": False,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    return CanonicalEvidenceReviewPreparationResultV1(
        organization_id=validated_handoff.organization_id,
        qualification_decision_id=bindings.qualification_decision_id,
        qualification_decision_hash=bindings.qualification_decision_hash,
        supplement_id=supplement.id,
        supplement_hash=supplement.supplement_hash,
        supplement_status=supplement.status,
        source_bindings_hash=supplement.source_bindings_hash,
        identity_evidence_bundle_hash=bindings.identity_evidence_bundle.bundle_hash,
        qualification_projection_hash=projection.projection_hash,
        handoff_hash=validated_handoff.handoff_hash,
        receipt_hash=canonical_sha256(receipt_document),
    )


__all__ = [
    "CANONICAL_EVIDENCE_REVIEW_HANDOFF_SCHEMA_V1",
    "CANONICAL_EVIDENCE_REVIEW_PREPARATION_RECEIPT_SCHEMA_V1",
    "CanonicalEvidenceReviewPreparationError",
    "CanonicalEvidenceReviewPreparationResultV1",
    "CanonicalEvidenceReviewSupplementHandoffV1",
    "build_canonical_evidence_review_supplement_handoff_v1",
    "prepare_canonical_evidence_review_supplement",
]
