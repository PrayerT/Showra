"""Immutable, evidence-bound facts missing from canonical qualification.

The canonical eight-predicate decision is necessary but is not the standard
six-gate account decision.  This module accepts only a typed set of canonical
row references and hashes, re-reads every referenced row, and persists an
immutable versioned supplement.  It never parses free text and never derives
account type or technical fit from a hypothesis label or a Catalog product
name.  UNKNOWN and supported-inference facts remain fail-closed.

There is no Provider, model, Temporal, page, channel, or send I/O here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    field_validator,
    model_validator,
)

from market_research.cninfo_issuer_profile_exact_operation import (
    CninfoIssuerProfileExactOperationConflict,
    CommittedCninfoIssuerProfileEvidenceV1,
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    CommittedJiangsuOfficialRegistryEvidenceV1,
    JiangsuOfficialRegistryExactOperationConflict,
    load_committed_jiangsu_official_registry_evidence_v1,
)
from market_research.models import (
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    LegalEntityOperatingStatus,
    LiveShadowLineageState,
    LiveShadowStudy,
    PredicateOutcome,
    QualificationLevel,
    QualificationPredicate,
    QualificationRelatedEntityEvidenceLink,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRunStatus,
    ShadowQualificationDecision,
    ShadowRecommendation,
    SourceEvidenceSnapshot,
    live_shadow_assessment_gates_pass,
    search_provider_binding_fingerprint,
)
from market_research.related_target_discovery_exact_operation import (
    RelatedTargetDiscoveryExactOperationConflict,
    load_committed_related_target_discovery_v1,
)
from market_research.services import (
    MarketResearchQualificationError,
    MarketResearchScopeError,
    validate_source_verification_application_for_decision,
)
from providers.contracts import canonical_sha256
from team_runtime.models import RuntimeDesiredState, RuntimeObservedState
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .account_decisions import (
    AccountBusinessRole,
    ApplicationTechnicalFit,
    CanonicalAccountType,
    ExclusionClassification,
    ProcurementRelationship,
    ProductFamily,
)
from .contracts import EvidenceObjectInputV1
from .models import (
    CanonicalAccountQualificationSupplement,
    CanonicalSupplementStatus,
    EpistemicType,
    EvidenceScope,
    SuppressionEntry,
    SuppressionStatus,
)

CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1 = "canonical-account-supplement-v1"
CANONICAL_ACCOUNT_SUPPLEMENT_SCHEMA_V1 = "showra.growth.canonical-account-supplement.v1"
CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V1 = (
    "showra.growth.canonical-account-supplement-source-bindings.v1"
)
CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V2 = (
    "showra.growth.canonical-account-supplement-source-bindings.v2"
)
CANONICAL_SUPPLEMENT_RESEARCH_REVIEW_SCHEMA_V1 = (
    "showra.growth.canonical-supplement-research-review.v1"
)
CANONICAL_SUPPLEMENT_EVIDENCE_REVIEW_SCHEMA_V1 = (
    "showra.growth.canonical-supplement-evidence-review.v1"
)
CANONICAL_IDENTITY_EVIDENCE_BUNDLE_SCHEMA_V1 = "showra.growth.canonical-identity-evidence-bundle.v1"

ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
_PUBLIC_OR_AUTHORIZED = frozenset({"PUBLIC_CORPORATE", "AUTHORIZED_COMMERCIAL"})
_FACT_CODES = (
    "ACCOUNT_BUSINESS_ROLE",
    "ACCOUNT_TYPE",
    "APPLICATION_TECHNICAL_FIT",
    "EXCLUSION",
    "PROCUREMENT_RELATIONSHIP",
    "PRODUCT_FAMILY",
)
_FACT_SCOPES = {
    "ACCOUNT_BUSINESS_ROLE": EvidenceScope.DIRECT_CHAIN,
    "ACCOUNT_TYPE": EvidenceScope.DIRECT_CHAIN,
    "APPLICATION_TECHNICAL_FIT": EvidenceScope.APPLICATION,
    "EXCLUSION": EvidenceScope.DIRECT_CHAIN,
    "PROCUREMENT_RELATIONSHIP": EvidenceScope.MAKE_BUY,
    "PRODUCT_FAMILY": EvidenceScope.PRODUCT_LINE,
}
# A fact may conjunctively cite several snapshots (for example, a government
# permit plus the company's official site), but every snapshot must already be
# committed behind one of these deterministic decision predicates.  A buyer
# signal is intentionally not an application-fit predicate by itself.
_ACCOUNT_FACT_ALLOWED_PREDICATES = {
    "ACCOUNT_BUSINESS_ROLE": frozenset(
        {
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
        }
    ),
    "ACCOUNT_TYPE": frozenset(
        {
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
        }
    ),
    "APPLICATION_TECHNICAL_FIT": frozenset(
        {
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
            QualificationPredicate.MAKE_OR_BUY,
        }
    ),
    "EXCLUSION": frozenset(
        {
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
            QualificationPredicate.MAKE_OR_BUY,
        }
    ),
    "PROCUREMENT_RELATIONSHIP": frozenset({QualificationPredicate.MAKE_OR_BUY}),
}
_DIRECT_ACCOUNT_TYPES = {
    ProductFamily.INDUSTRIAL_IRON_POWDER: frozenset(
        {CanonicalAccountType.POWDER_METALLURGY_COMPONENT_MAKER}
    ),
    ProductFamily.SINTERED_GEAR: frozenset({CanonicalAccountType.POWER_TOOL_OEM}),
    ProductFamily.SINTERED_PUMP_ROTOR: frozenset({CanonicalAccountType.HYDRAULIC_EQUIPMENT_OEM}),
    ProductFamily.SINTERED_BEARING_BUSHING: frozenset(
        {CanonicalAccountType.INDUSTRIAL_EQUIPMENT_OEM}
    ),
}
_DRAWING_REVIEW_CONSTRAINTS = frozenset(
    {
        "drawing_and_operating_condition_review",
        "final_fit_confirmation",
    }
)
_PRODUCT_FAMILY_BY_CATALOG_CATEGORY = {
    "powder-metallurgy-iron-powder": ProductFamily.INDUSTRIAL_IRON_POWDER,
    "sintered-bearings-bushings": ProductFamily.SINTERED_BEARING_BUSHING,
    "sintered-pump-rotors": ProductFamily.SINTERED_PUMP_ROTOR,
    "sintered-transmission-parts": ProductFamily.SINTERED_GEAR,
    "烧结传动件": ProductFamily.SINTERED_GEAR,
    "烧结轴承件": ProductFamily.SINTERED_BEARING_BUSHING,
    "粉末冶金齿轮": ProductFamily.SINTERED_GEAR,
}


class CanonicalAccountSupplementError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise CanonicalAccountSupplementError(reason_code, message)


class _StrictDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class CanonicalSupplementFactStateV1(StrEnum):
    VERIFIED_FACT = "VERIFIED_FACT"
    SUPPORTED_INFERENCE = "SUPPORTED_INFERENCE"
    UNKNOWN = "UNKNOWN"


class CanonicalSupplementFactSourceV1(StrEnum):
    NONE = "NONE"
    PRODUCT_TRUTH = "PRODUCT_TRUTH"
    ACCOUNT_EVIDENCE = "ACCOUNT_EVIDENCE"


class CanonicalEvidenceSnapshotBindingV1(_StrictDTO):
    snapshot_id: UUID
    snapshot_hash: ContentHash


class CanonicalRelatedEntityEvidenceBindingV1(_StrictDTO):
    """Indivisible proof that an origin snapshot applies to another candidate.

    The origin snapshot is deliberately nested below the immutable application
    rather than being projected as ordinary same-entity evidence.  Revalidation
    reloads ``link_id`` and checks its complete source/target/discovery graph;
    these cached hashes make that authority visible in the supplement hash.
    """

    link_id: UUID
    application_hash: ContentHash
    predicate: StrictStr
    evidence_snapshot: CanonicalEvidenceSnapshotBindingV1
    related_target_discovery_attempt_id: UUID
    related_target_discovery_result_hash: ContentHash
    related_target_discovery_authority_hash: ContentHash
    related_target_discovery_lineage_hash: ContentHash
    target_discovery_receipt_lineage_kind: Literal["RELATED_TARGET_DISCOVERY"] = (
        "RELATED_TARGET_DISCOVERY"
    )

    @field_validator("predicate")
    @classmethod
    def direct_predicate_only(cls, value: str) -> str:
        if value not in {
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
            QualificationPredicate.MAKE_OR_BUY,
        }:
            raise ValueError("related-entity evidence is direct-predicate only")
        return value


class CanonicalIssuerProfileEvidenceBindingV1(_StrictDTO):
    """Exact issuer-origin corroboration; never registry or ACTIVE authority."""

    profile_attempt_id: UUID
    profile_result_hash: ContentHash
    profile_request_hash: ContentHash
    parent_search_attempt_id: UUID
    search_run_id: UUID
    candidate_observation_id: UUID
    candidate_observation_hash: ContentHash
    candidate_source_ref_set_hash: ContentHash
    candidate_ref: StrictStr
    allowlisted_profile_hash: ContentHash
    legal_name: StrictStr
    geographic_region: StrictStr
    official_domain: StrictStr
    captured_at: datetime
    evidence_level: Literal["ISSUER_PROFILE_ORIGIN_ONLY"] = "ISSUER_PROFILE_ORIGIN_ONLY"
    semantic_grants: tuple[()] = ()

    @field_validator(
        "candidate_ref",
        "legal_name",
        "geographic_region",
        "official_domain",
    )
    @classmethod
    def exact_nonempty_text(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("issuer-profile identity values must be exact and non-empty")
        return value


class CanonicalRegistryExactEvidenceBindingV1(_StrictDTO):
    """Exact Jiangsu registry receipt; it is not a SourceEvidenceSnapshot."""

    registry_attempt_id: UUID
    registry_result_hash: ContentHash
    registry_document_hash: ContentHash
    candidate_observation_id: UUID
    candidate_observation_hash: ContentHash
    profile_attempt_id: UUID
    profile_result_hash: ContentHash
    authority_ref: StrictStr
    authority_hash: ContentHash
    legal_name: StrictStr
    registration_identifier: StrictStr
    jurisdiction: Literal["CN-JS"] = "CN-JS"
    operating_status: Literal["ACTIVE"] = "ACTIVE"
    evidence_level: Literal["OFFICIAL_REGISTRY_RECORD"] = "OFFICIAL_REGISTRY_RECORD"
    verified_fact_codes: tuple[
        Literal["LEGAL_NAME"],
        Literal["REGISTRATION_IDENTIFIER"],
        Literal["OPERATING_STATUS"],
        Literal["JURISDICTION"],
    ] = (
        "LEGAL_NAME",
        "REGISTRATION_IDENTIFIER",
        "OPERATING_STATUS",
        "JURISDICTION",
    )
    semantic_grants: tuple[()] = ()
    official_domain: None = None

    @field_validator(
        "authority_ref",
        "legal_name",
        "registration_identifier",
    )
    @classmethod
    def exact_registry_text(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("registry exact values must be non-empty and canonical")
        return value


class CanonicalIdentityEvidenceBundleV1(_StrictDTO):
    """Field-scoped registry + issuer-profile identity conjunction.

    The registry snapshot is authoritative only for legal name, registration
    identifier, jurisdiction, and operating status.  The issuer profile is a
    separate origin-only corroborator for legal name, region, and domain.  Its
    empty semantic-grant set can never be interpreted as registry or ACTIVE
    authority.
    """

    schema_version: Literal["showra.growth.canonical-identity-evidence-bundle.v1"] = (
        CANONICAL_IDENTITY_EVIDENCE_BUNDLE_SCHEMA_V1
    )
    registry_evidence: CanonicalEvidenceSnapshotBindingV1
    registry_exact: CanonicalRegistryExactEvidenceBindingV1
    issuer_profile: CanonicalIssuerProfileEvidenceBindingV1
    registry_verified_fields: tuple[
        Literal["LEGAL_NAME"],
        Literal["REGISTRATION_IDENTIFIER"],
        Literal["JURISDICTION"],
        Literal["OPERATING_STATUS"],
    ] = (
        "LEGAL_NAME",
        "REGISTRATION_IDENTIFIER",
        "JURISDICTION",
        "OPERATING_STATUS",
    )
    issuer_profile_corroborated_fields: tuple[
        Literal["LEGAL_NAME"],
        Literal["GEOGRAPHIC_REGION"],
        Literal["OFFICIAL_DOMAIN"],
    ] = (
        "LEGAL_NAME",
        "GEOGRAPHIC_REGION",
        "OFFICIAL_DOMAIN",
    )
    bundle_hash: ContentHash

    @model_validator(mode="after")
    def hash_matches_bundle(self) -> CanonicalIdentityEvidenceBundleV1:
        if (
            canonical_sha256(self.model_dump(mode="json", exclude={"bundle_hash"}))
            != self.bundle_hash
        ):
            raise ValueError("identity evidence bundle hash mismatch")
        return self


class CanonicalCatalogEvidenceBindingV1(_StrictDTO):
    evidence_id: UUID
    content_hash: ContentHash


class CanonicalProductTruthBindingV1(_StrictDTO):
    """Exact Catalog lineage used only for the product-family classification."""

    product_snapshot_id: UUID
    product_snapshot_hash: ContentHash
    product_promotion_assessment_id: UUID
    product_promotion_assessment_hash: ContentHash
    approved_claim_refs: tuple[StrictStr, ...] = Field(min_length=1, max_length=64)
    catalog_evidence: tuple[CanonicalCatalogEvidenceBindingV1, ...] = Field(
        min_length=1,
        max_length=64,
    )
    assessment_evidence: tuple[CanonicalCatalogEvidenceBindingV1, ...] = Field(
        min_length=1,
        max_length=64,
    )

    @field_validator("approved_claim_refs")
    @classmethod
    def canonical_claim_refs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if (
            any(not value or value != value.strip() for value in values)
            or values != tuple(sorted(values))
            or len(values) != len(set(values))
        ):
            raise ValueError("approved claim refs must be sorted and unique")
        return values

    @field_validator("catalog_evidence", "assessment_evidence")
    @classmethod
    def canonical_catalog_evidence(
        cls,
        values: tuple[CanonicalCatalogEvidenceBindingV1, ...],
    ) -> tuple[CanonicalCatalogEvidenceBindingV1, ...]:
        ids = tuple(str(value.evidence_id) for value in values)
        if ids != tuple(sorted(ids)) or len(ids) != len(set(ids)):
            raise ValueError("Catalog evidence must be sorted and unique")
        return values


class CanonicalPredicateBindingV1(_StrictDTO):
    predicate: StrictStr
    outcome: Literal["PASS", "FAIL", "UNKNOWN"]
    evidence: tuple[CanonicalEvidenceSnapshotBindingV1, ...] = Field(
        default=(),
        max_length=16,
    )
    related_evidence: tuple[CanonicalRelatedEntityEvidenceBindingV1, ...] = Field(
        default=(),
        max_length=16,
        exclude_if=lambda value: not value,
    )

    @field_validator("predicate")
    @classmethod
    def known_predicate(cls, value: str) -> str:
        if value not in QualificationPredicate.values:
            raise ValueError("predicate must be canonical")
        return value

    @field_validator("evidence")
    @classmethod
    def canonical_evidence(
        cls,
        values: tuple[CanonicalEvidenceSnapshotBindingV1, ...],
    ) -> tuple[CanonicalEvidenceSnapshotBindingV1, ...]:
        ids = tuple(str(value.snapshot_id) for value in values)
        if ids != tuple(sorted(ids)) or len(ids) != len(set(ids)):
            raise ValueError("predicate evidence must be sorted and unique")
        return values

    @field_validator("related_evidence")
    @classmethod
    def canonical_related_evidence(
        cls,
        values: tuple[CanonicalRelatedEntityEvidenceBindingV1, ...],
    ) -> tuple[CanonicalRelatedEntityEvidenceBindingV1, ...]:
        ids = tuple(str(value.link_id) for value in values)
        if ids != tuple(sorted(ids)) or len(ids) != len(set(ids)):
            raise ValueError("predicate related evidence must be sorted and unique")
        return values

    @model_validator(mode="after")
    def pass_has_evidence(self) -> CanonicalPredicateBindingV1:
        if self.evidence and self.related_evidence:
            raise ValueError("one predicate cannot mix same-entity and related evidence")
        has_evidence = bool(self.evidence or self.related_evidence)
        if (self.outcome == PredicateOutcome.PASS) != has_evidence:
            raise ValueError("only PASS predicates carry supplement evidence")
        if any(item.predicate != self.predicate for item in self.related_evidence):
            raise ValueError("related evidence predicate does not match its binding")
        return self


class CanonicalSupplementFactBindingV1(_StrictDTO):
    value: StrictStr
    state: CanonicalSupplementFactStateV1
    source_kind: CanonicalSupplementFactSourceV1
    evidence: tuple[CanonicalEvidenceSnapshotBindingV1, ...] = Field(
        default=(),
        max_length=16,
    )
    related_evidence: tuple[CanonicalRelatedEntityEvidenceBindingV1, ...] = Field(
        default=(),
        max_length=16,
        exclude_if=lambda value: not value,
    )
    product_truth: CanonicalProductTruthBindingV1 | None = None

    @field_validator("evidence")
    @classmethod
    def canonical_evidence(
        cls,
        values: tuple[CanonicalEvidenceSnapshotBindingV1, ...],
    ) -> tuple[CanonicalEvidenceSnapshotBindingV1, ...]:
        ids = tuple(str(value.snapshot_id) for value in values)
        if ids != tuple(sorted(ids)) or len(ids) != len(set(ids)):
            raise ValueError("fact evidence must be sorted and unique")
        return values

    @field_validator("related_evidence")
    @classmethod
    def canonical_related_evidence(
        cls,
        values: tuple[CanonicalRelatedEntityEvidenceBindingV1, ...],
    ) -> tuple[CanonicalRelatedEntityEvidenceBindingV1, ...]:
        ids = tuple(str(value.link_id) for value in values)
        if ids != tuple(sorted(ids)) or len(ids) != len(set(ids)):
            raise ValueError("fact related evidence must be sorted and unique")
        return values

    @model_validator(mode="after")
    def state_has_exact_evidence_shape(self) -> CanonicalSupplementFactBindingV1:
        if self.state == CanonicalSupplementFactStateV1.UNKNOWN:
            if (
                self.source_kind != CanonicalSupplementFactSourceV1.NONE
                or self.evidence
                or self.related_evidence
                or self.product_truth is not None
            ):
                raise ValueError("UNKNOWN facts cannot carry a source binding")
        elif self.source_kind == CanonicalSupplementFactSourceV1.PRODUCT_TRUTH:
            if self.product_truth is None or self.evidence or self.related_evidence:
                raise ValueError("PRODUCT_TRUTH facts require only exact Catalog lineage")
        elif self.source_kind == CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE:
            if bool(self.evidence) == bool(self.related_evidence) or self.product_truth is not None:
                raise ValueError(
                    "ACCOUNT_EVIDENCE facts require exactly one canonical evidence ledger"
                )
        else:
            raise ValueError("classified facts require an authoritative source kind")
        return self


class CanonicalAccountSupplementSourceBindingsV1(_StrictDTO):
    """Caller-frozen refs; the service re-reads and compares every hash."""

    schema_version: Literal["showra.growth.canonical-account-supplement-source-bindings.v1"] = (
        CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V1
    )
    qualification_decision_id: UUID
    qualification_decision_hash: ContentHash
    live_shadow_study_id: UUID
    live_shadow_study_scope_hash: ContentHash
    candidate_observation_id: UUID
    candidate_observation_hash: ContentHash
    legal_entity_id: UUID
    legal_entity_identity_hash: ContentHash
    identity_evidence_bundle: CanonicalIdentityEvidenceBundleV1
    buyer_signal_id: UUID | None = None
    buyer_signal_hash: ContentHash | None = None
    buyer_signal_evidence: CanonicalEvidenceSnapshotBindingV1 | None = None
    product_snapshot_id: UUID
    product_snapshot_hash: ContentHash
    product_promotion_assessment_id: UUID
    product_promotion_assessment_hash: ContentHash
    product_market_hypothesis_id: UUID
    product_market_hypothesis_hash: ContentHash
    predicates: tuple[CanonicalPredicateBindingV1, ...] = Field(min_length=8, max_length=8)
    facts: dict[StrictStr, CanonicalSupplementFactBindingV1]

    @model_validator(mode="after")
    def exact_predicates_and_facts(self) -> CanonicalAccountSupplementSourceBindingsV1:
        buyer_bindings = (
            self.buyer_signal_id,
            self.buyer_signal_hash,
            self.buyer_signal_evidence,
        )
        if any(value is not None for value in buyer_bindings) and any(
            value is None for value in buyer_bindings
        ):
            raise ValueError("buyer signal bindings must be supplied together")
        if tuple(item.predicate for item in self.predicates) != tuple(
            QualificationPredicate.values
        ):
            raise ValueError("predicates must preserve the exact canonical order")
        if set(self.facts) != set(_FACT_CODES) or tuple(sorted(self.facts)) != _FACT_CODES:
            raise ValueError("facts must contain the exact canonical supplement set")
        enum_types = {
            "ACCOUNT_BUSINESS_ROLE": AccountBusinessRole,
            "ACCOUNT_TYPE": CanonicalAccountType,
            "APPLICATION_TECHNICAL_FIT": ApplicationTechnicalFit,
            "EXCLUSION": ExclusionClassification,
            "PROCUREMENT_RELATIONSHIP": ProcurementRelationship,
            "PRODUCT_FAMILY": ProductFamily,
        }
        for code, enum_type in enum_types.items():
            fact = self.facts[code]
            try:
                value = enum_type(fact.value)
            except ValueError as exc:
                raise ValueError(f"{code} value is not canonical") from exc
            if (fact.state == CanonicalSupplementFactStateV1.UNKNOWN) != (value.value == "UNKNOWN"):
                raise ValueError(f"{code} UNKNOWN state/value mismatch")
            if fact.state != CanonicalSupplementFactStateV1.UNKNOWN:
                expected_source = (
                    CanonicalSupplementFactSourceV1.PRODUCT_TRUTH
                    if code == "PRODUCT_FAMILY"
                    else CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE
                )
                if fact.source_kind != expected_source:
                    raise ValueError(f"{code} source kind is not authoritative")
        if self.schema_version == CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V1 and (
            any(item.related_evidence for item in self.predicates)
            or any(fact.related_evidence for fact in self.facts.values())
        ):
            raise ValueError("V1 source bindings cannot carry related-entity evidence")
        return self


class CanonicalAccountSupplementSourceBindingsV2(CanonicalAccountSupplementSourceBindingsV1):
    """Versioned cross-candidate extension; V1 canonical bytes remain stable."""

    schema_version: Literal["showra.growth.canonical-account-supplement-source-bindings.v2"] = (
        CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V2
    )

    @model_validator(mode="after")
    def requires_related_entity_authority(
        self,
    ) -> CanonicalAccountSupplementSourceBindingsV2:
        if not any(item.related_evidence for item in self.predicates):
            raise ValueError("V2 source bindings require related-entity evidence")
        return self


CanonicalAccountSupplementSourceBindings = (
    CanonicalAccountSupplementSourceBindingsV1 | CanonicalAccountSupplementSourceBindingsV2
)


def _parse_source_bindings(
    value: CanonicalAccountSupplementSourceBindings | dict,
) -> CanonicalAccountSupplementSourceBindings:
    raw = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    if not isinstance(raw, dict):
        raise TypeError("source bindings must be a canonical JSON object")
    schema_version = raw.get("schema_version")
    if schema_version == CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V1:
        return CanonicalAccountSupplementSourceBindingsV1.model_validate(raw)
    if schema_version == CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V2:
        return CanonicalAccountSupplementSourceBindingsV2.model_validate(raw)
    raise ValueError("unknown canonical supplement source-bindings schema")


class CanonicalSupplementResearchReviewProjectionV1(_StrictDTO):
    """Read-only REVIEW projection; never a qualification or page grant."""

    schema_version: Literal["showra.growth.canonical-supplement-research-review.v1"] = (
        CANONICAL_SUPPLEMENT_RESEARCH_REVIEW_SCHEMA_V1
    )
    supplement_id: UUID
    supplement_hash: ContentHash
    qualification_decision_id: UUID
    qualification_decision_hash: ContentHash
    study_id: UUID
    study_scope_hash: ContentHash
    legal_entity_id: UUID
    legal_entity_identity_hash: ContentHash
    product_snapshot_id: UUID
    product_snapshot_hash: ContentHash
    product_promotion_assessment_id: UUID
    product_promotion_assessment_hash: ContentHash
    product_market_hypothesis_id: UUID
    product_market_hypothesis_hash: ContentHash
    product_family: StrictStr
    account_type: StrictStr
    account_region: StrictStr
    approved_claim_refs: tuple[StrictStr, ...] = Field(min_length=1, max_length=64)
    six_gate_outcome: Literal["REVIEW"] = "REVIEW"
    application_technical_fit: Literal["UNKNOWN"] = "UNKNOWN"
    disclosure_code: Literal["DRAWING_REVIEW_REQUIRED"] = "DRAWING_REVIEW_REQUIRED"
    page_purpose: Literal["RESEARCH_REVIEW"] = "RESEARCH_REVIEW"
    qualification_grant: Literal[False] = False
    active_buyer_signal_required: Literal[False] = False
    buyer_signal_authorization: Literal["NONE"] = "NONE"
    buyer_label_authorization: Literal["NONE"] = "NONE"
    controlled_private_page_authorization: Literal["NONE"] = "NONE"
    journey_authorization: Literal["NONE"] = "NONE"
    delivery_authorization: Literal["NONE"] = "NONE"
    public_access: Literal[False] = False
    customer_side_effects: Literal[False] = False
    valid_until: datetime
    reason_codes: tuple[
        Literal["CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN"],
        Literal["DRAWING_REVIEW_REQUIRED"],
    ] = (
        "CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN",
        "DRAWING_REVIEW_REQUIRED",
    )
    projection_hash: ContentHash

    @field_validator("approved_claim_refs")
    @classmethod
    def canonical_claim_refs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if (
            values != tuple(sorted(values))
            or len(values) != len(set(values))
            or any(not value or value != value.strip() for value in values)
        ):
            raise ValueError("research-review claim refs must be sorted and unique")
        return values

    @model_validator(mode="after")
    def hash_matches_projection(self) -> CanonicalSupplementResearchReviewProjectionV1:
        document = self.model_dump(mode="json", exclude={"projection_hash"})
        document["valid_until"] = self.valid_until.isoformat()
        if canonical_sha256(document) != self.projection_hash:
            raise ValueError("research-review projection hash mismatch")
        return self


class CanonicalSupplementEvidenceReviewProjectionV1(_StrictDTO):
    """Pure three-verified/three-unknown review projection with zero grants."""

    schema_version: Literal["showra.growth.canonical-supplement-evidence-review.v1"] = (
        CANONICAL_SUPPLEMENT_EVIDENCE_REVIEW_SCHEMA_V1
    )
    supplement_id: UUID
    supplement_hash: ContentHash
    source_bindings_hash: ContentHash
    identity_evidence_bundle_hash: ContentHash
    qualification_decision_id: UUID
    qualification_decision_hash: ContentHash
    study_id: UUID
    study_scope_hash: ContentHash
    legal_entity_id: UUID
    legal_entity_identity_hash: ContentHash
    product_snapshot_id: UUID
    product_snapshot_hash: ContentHash
    product_promotion_assessment_id: UUID
    product_promotion_assessment_hash: ContentHash
    product_market_hypothesis_id: UUID
    product_market_hypothesis_hash: ContentHash
    product_family: StrictStr
    account_business_role: Literal["MANUFACTURER"] = "MANUFACTURER"
    procurement_relationship: Literal["VERIFIED_EXTERNAL_BUYER"] = "VERIFIED_EXTERNAL_BUYER"
    account_type: Literal["UNKNOWN"] = "UNKNOWN"
    application_technical_fit: Literal["UNKNOWN"] = "UNKNOWN"
    exclusion_classification: Literal["UNKNOWN"] = "UNKNOWN"
    account_region: StrictStr
    approved_claim_refs: tuple[StrictStr, ...] = Field(min_length=1, max_length=64)
    review_outcome: Literal["EVIDENCE_REVIEW"] = "EVIDENCE_REVIEW"
    verified_fact_codes: tuple[
        Literal["ACCOUNT_BUSINESS_ROLE"],
        Literal["PROCUREMENT_RELATIONSHIP"],
        Literal["PRODUCT_FAMILY"],
    ] = (
        "ACCOUNT_BUSINESS_ROLE",
        "PROCUREMENT_RELATIONSHIP",
        "PRODUCT_FAMILY",
    )
    unknown_fact_codes: tuple[
        Literal["ACCOUNT_TYPE"],
        Literal["APPLICATION_TECHNICAL_FIT"],
        Literal["EXCLUSION"],
    ] = (
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    )
    disclosure_codes: tuple[
        Literal["ACCOUNT_TYPE_UNVERIFIED"],
        Literal["DRAWING_REVIEW_REQUIRED"],
        Literal["EXCLUSION_UNVERIFIED"],
    ] = (
        "ACCOUNT_TYPE_UNVERIFIED",
        "DRAWING_REVIEW_REQUIRED",
        "EXCLUSION_UNVERIFIED",
    )
    reason_codes: tuple[
        Literal["CANONICAL_ACCOUNT_TYPE_UNKNOWN"],
        Literal["CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN"],
        Literal["CANONICAL_EXCLUSION_UNKNOWN"],
    ] = (
        "CANONICAL_ACCOUNT_TYPE_UNKNOWN",
        "CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN",
        "CANONICAL_EXCLUSION_UNKNOWN",
    )
    page_case_input: Literal["CONTROLLED_PRIVATE_EVIDENCE_REVIEW"] = (
        "CONTROLLED_PRIVATE_EVIDENCE_REVIEW"
    )
    qualification_grant: Literal[False] = False
    buyer_signal_authorization: Literal["NONE"] = "NONE"
    buyer_label_authorization: Literal["NONE"] = "NONE"
    controlled_private_page_authorization: Literal["NONE"] = "NONE"
    interaction_authorization: Literal["NONE"] = "NONE"
    journey_authorization: Literal["NONE"] = "NONE"
    delivery_authorization: Literal["NONE"] = "NONE"
    public_access: Literal[False] = False
    customer_side_effects: Literal[False] = False
    valid_until: datetime
    projection_hash: ContentHash

    @field_validator("approved_claim_refs")
    @classmethod
    def canonical_evidence_review_claim_refs(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        if (
            values != tuple(sorted(values))
            or len(values) != len(set(values))
            or any(not value or value != value.strip() for value in values)
        ):
            raise ValueError("evidence-review claim refs must be sorted and unique")
        return values

    @model_validator(mode="after")
    def hash_matches_evidence_review(
        self,
    ) -> CanonicalSupplementEvidenceReviewProjectionV1:
        document = self.model_dump(mode="json", exclude={"projection_hash"})
        document["valid_until"] = self.valid_until.isoformat()
        if canonical_sha256(document) != self.projection_hash:
            raise ValueError("evidence-review projection hash mismatch")
        return self


def canonical_account_supplement_source_bindings_hash(
    value: CanonicalAccountSupplementSourceBindings,
) -> str:
    return canonical_sha256(value.model_dump(mode="json"))


def _catalog_evidence_bindings(values: object) -> tuple[CanonicalCatalogEvidenceBindingV1, ...]:
    if not isinstance(values, list):
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_INVALID",
            "Catalog evidence refs must be a canonical list",
        )
    try:
        return tuple(
            sorted(
                (CanonicalCatalogEvidenceBindingV1.model_validate(value) for value in values),
                key=lambda value: str(value.evidence_id),
            )
        )
    except (TypeError, ValueError) as exc:
        raise CanonicalAccountSupplementError(
            "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_INVALID",
            "Catalog evidence refs failed the strict contract",
        ) from exc


def canonical_product_truth_binding(
    study: LiveShadowStudy,
) -> CanonicalProductTruthBindingV1:
    """Rebuild the exact frozen ProductSnapshot/STRICT_V2 assessment authority."""

    product = study.product_snapshot
    assessment = study.product_promotion_assessment
    if not isinstance(product.approved_claims, list):
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_INVALID",
            "ProductSnapshot approved claims are not canonical",
        )
    approved_claim_refs = tuple(
        sorted(
            {
                item["claim_id"]
                for item in product.approved_claims
                if isinstance(item, dict)
                and item.get("approval_scope") == "OUTBOUND"
                and isinstance(item.get("claim_id"), str)
                and item["claim_id"]
                and item["claim_id"] == item["claim_id"].strip()
            }
        )
    )
    if not approved_claim_refs:
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_INVALID",
            "ProductSnapshot requires at least one approved OUTBOUND claim",
        )
    return CanonicalProductTruthBindingV1(
        product_snapshot_id=product.id,
        product_snapshot_hash=product.content_hash,
        product_promotion_assessment_id=assessment.id,
        product_promotion_assessment_hash=assessment.content_hash,
        approved_claim_refs=approved_claim_refs,
        catalog_evidence=_catalog_evidence_bindings(product.evidence_refs),
        assessment_evidence=_catalog_evidence_bindings(assessment.evidence_refs),
    )


def _product_requires_drawing_review(study: LiveShadowStudy) -> bool:
    """Read exact Catalog constraint codes without interpreting prose.

    Direct-customer or supplier-chain evidence cannot close application fit
    while frozen product truth explicitly requires customer drawings or
    operating-condition review.  Malformed constraints also fail closed.
    """

    constraints = study.product_snapshot.technical_constraints
    if not isinstance(constraints, list):
        return True
    for item in constraints:
        if not isinstance(item, dict):
            return True
        if (
            item.get("key") in _DRAWING_REVIEW_CONSTRAINTS
            and item.get("epistemic_type") == "VERIFIED_FACT"
            and isinstance(item.get("evidence_ids"), list)
            and bool(item["evidence_ids"])
        ):
            return True
    return False


def _direct_review_decision_shape(decision: ShadowQualificationDecision) -> bool:
    return bool(
        decision.qualification_level == QualificationLevel.VERIFIED_DIRECT_ACCOUNT
        and decision.recommendation == ShadowRecommendation.REVIEW
        and decision.buyer_signal_id is None
        and all(
            decision.predicate_outcomes[code] == PredicateOutcome.PASS
            for code in QualificationPredicate.values[:6]
        )
        and all(
            decision.predicate_outcomes[code] == PredicateOutcome.UNKNOWN
            for code in QualificationPredicate.values[6:]
        )
    )


def _evidence_bindings_for_predicates(
    links: list,
    *predicate_codes: str,
) -> tuple[CanonicalEvidenceSnapshotBindingV1, ...]:
    snapshots = {
        link.evidence_snapshot_id: link.evidence_snapshot
        for link in links
        if link.predicate_code in predicate_codes
    }
    return tuple(
        CanonicalEvidenceSnapshotBindingV1(
            snapshot_id=snapshot_id,
            snapshot_hash=snapshots[snapshot_id].snapshot_hash,
        )
        for snapshot_id in sorted(snapshots, key=str)
    )


def _related_entity_evidence_binding(
    link: QualificationRelatedEntityEvidenceLink,
) -> CanonicalRelatedEntityEvidenceBindingV1:
    return CanonicalRelatedEntityEvidenceBindingV1(
        link_id=link.id,
        application_hash=link.application_hash,
        predicate=link.predicate_code,
        evidence_snapshot=CanonicalEvidenceSnapshotBindingV1(
            snapshot_id=link.evidence_snapshot_id,
            snapshot_hash=link.evidence_snapshot_hash,
        ),
        related_target_discovery_attempt_id=(link.related_target_discovery_attempt_id),
        related_target_discovery_result_hash=(link.related_target_discovery_result_hash),
        related_target_discovery_authority_hash=(link.related_target_discovery_authority_hash),
        related_target_discovery_lineage_hash=(link.related_target_discovery_lineage_hash),
        target_discovery_receipt_lineage_kind=(link.target_discovery_receipt_lineage_kind),
    )


def _related_evidence_bindings_for_predicates(
    links: list[QualificationRelatedEntityEvidenceLink],
    *predicate_codes: str,
) -> tuple[CanonicalRelatedEntityEvidenceBindingV1, ...]:
    selected = {link.id: link for link in links if link.predicate_code in predicate_codes}
    return tuple(
        _related_entity_evidence_binding(selected[link_id]) for link_id in sorted(selected, key=str)
    )


def _account_fact_evidence(
    *,
    links: list,
    related_links: list[QualificationRelatedEntityEvidenceLink],
    predicate_codes: tuple[str, ...],
) -> dict[str, object]:
    evidence = _evidence_bindings_for_predicates(links, *predicate_codes)
    related_evidence = _related_evidence_bindings_for_predicates(
        related_links,
        *predicate_codes,
    )
    if evidence and related_evidence:
        _fail(
            "CANONICAL_SUPPLEMENT_EVIDENCE_LEDGER_MIXED",
            "one canonical fact cannot mix same-entity and cross-candidate evidence",
        )
    return {
        "evidence": evidence,
        "related_evidence": related_evidence,
    }


def _base_research_review_facts(
    *,
    study: LiveShadowStudy,
    decision: ShadowQualificationDecision,
    links: list,
    related_links: list[QualificationRelatedEntityEvidenceLink],
) -> dict[str, CanonicalSupplementFactBindingV1]:
    """Derive only facts closed by current canonical rows.

    ACCOUNT_TYPE and EXCLUSION intentionally remain UNKNOWN until a separate
    allowlisted account-profile decision is committed.  A research plan,
    Mandate allowlist, broad issuer industry label, or absence of suppression
    is not account fact authority.
    """

    if not _direct_review_decision_shape(decision):
        _fail(
            "CANONICAL_SUPPLEMENT_RESEARCH_DECISION_NOT_DIRECT_ONLY",
            "research fact construction requires exact direct-account proof",
        )
    family = _PRODUCT_FAMILY_BY_CATALOG_CATEGORY.get(study.product_snapshot.category)
    if family is None:
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_FAMILY_UNRESOLVED",
            "Catalog category is not one exact supported product-family code",
        )
    if not _product_requires_drawing_review(study):
        _fail(
            "CANONICAL_SUPPLEMENT_DRAWING_REVIEW_CONSTRAINT_REQUIRED",
            "the current research-review builder requires exact ProductSnapshot review truth",
        )
    direct_evidence = _account_fact_evidence(
        links=links,
        related_links=related_links,
        predicate_codes=(
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
        ),
    )
    procurement_evidence = _account_fact_evidence(
        links=links,
        related_links=related_links,
        predicate_codes=(QualificationPredicate.MAKE_OR_BUY,),
    )
    if not any(direct_evidence.values()) or not any(procurement_evidence.values()):
        _fail(
            "CANONICAL_SUPPLEMENT_DIRECT_EVIDENCE_INCOMPLETE",
            "direct role and make-or-buy require their exact predicate evidence",
        )
    unknown = {
        "state": CanonicalSupplementFactStateV1.UNKNOWN,
        "source_kind": CanonicalSupplementFactSourceV1.NONE,
    }
    return {
        "ACCOUNT_BUSINESS_ROLE": CanonicalSupplementFactBindingV1(
            value=AccountBusinessRole.MANUFACTURER.value,
            state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
            source_kind=CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE,
            **direct_evidence,
        ),
        "ACCOUNT_TYPE": CanonicalSupplementFactBindingV1(
            value=CanonicalAccountType.UNKNOWN.value,
            **unknown,
        ),
        "APPLICATION_TECHNICAL_FIT": CanonicalSupplementFactBindingV1(
            value=ApplicationTechnicalFit.UNKNOWN.value,
            **unknown,
        ),
        "EXCLUSION": CanonicalSupplementFactBindingV1(
            value=ExclusionClassification.UNKNOWN.value,
            **unknown,
        ),
        "PROCUREMENT_RELATIONSHIP": CanonicalSupplementFactBindingV1(
            value=ProcurementRelationship.VERIFIED_EXTERNAL_BUYER.value,
            state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
            source_kind=CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE,
            **procurement_evidence,
        ),
        "PRODUCT_FAMILY": CanonicalSupplementFactBindingV1(
            value=family.value,
            state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
            source_kind=CanonicalSupplementFactSourceV1.PRODUCT_TRUTH,
            product_truth=canonical_product_truth_binding(study),
        ),
    }


def _normalized_account_key(decision: ShadowQualificationDecision) -> str:
    entity = decision.legal_entity
    stable_key = entity.registration_identifier or entity.official_domain
    if not stable_key:
        _fail(
            "CANONICAL_SUPPLEMENT_ENTITY_KEY_MISSING",
            "the legal entity lacks a canonical stable key",
        )
    return f"legal-entity:{entity.jurisdiction}:{stable_key}"


def _blocked_industry(*, study: LiveShadowStudy) -> bool:
    blocked = study.mandate.blocked_industries
    if not isinstance(blocked, list):
        return True
    target = study.product_market_hypothesis.downstream_industry.strip().casefold()
    return bool(target) and target in {
        value.strip().casefold() for value in blocked if isinstance(value, str)
    }


def _hypothesis_gates_pass(hypothesis) -> bool:
    gates = hypothesis.product_market_gates
    return (
        isinstance(gates, list)
        and bool(gates)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("gate_code"), str)
            and bool(item["gate_code"])
            and item.get("outcome") == "PASS"
            and item.get("reason_codes") == []
            for item in gates
        )
        and len({item["gate_code"] for item in gates}) == len(gates)
    )


def _active_suppression(*, decision: ShadowQualificationDecision) -> bool:
    return SuppressionEntry.objects.filter(
        organization_id=decision.organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
        normalized_account_key=_normalized_account_key(decision),
        status=SuppressionStatus.ACTIVE,
    ).exists()


def _locked_scope(
    *,
    organization_id: UUID,
    decision_id: UUID,
) -> tuple[LiveShadowStudy, ShadowQualificationDecision]:
    try:
        decision = (
            ShadowQualificationDecision.objects.select_for_update(of=("self",))
            .select_related(
                "legal_entity__verification_evidence__candidate_observation",
                "legal_entity__verification_evidence__source_fetch_attempt",
                "buyer_signal__candidate_observation",
                "buyer_signal__source_evidence__source_fetch_attempt",
                "search_run__study",
            )
            .get(
                id=decision_id,
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
    except ShadowQualificationDecision.DoesNotExist:
        _fail("CANONICAL_SUPPLEMENT_DECISION_NOT_FOUND", "qualification decision was not found")
    try:
        study = (
            LiveShadowStudy.objects.select_for_update(of=("self",))
            .select_related(
                "mandate__company_growth_team",
                "portfolio_snapshot",
                "product_snapshot",
                "product_promotion_assessment",
                "product_market_hypothesis",
                "runtime_binding__team",
                "search_provider_binding",
            )
            .get(
                id=decision.search_run.study_id,
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
    except LiveShadowStudy.DoesNotExist:
        _fail("CANONICAL_SUPPLEMENT_STUDY_NOT_FOUND", "LIVE Shadow Study was not found")
    decision.search_run.study = study
    return study, decision


def _snapshot_is_current_and_fetch_verified(
    snapshot: SourceEvidenceSnapshot,
    *,
    checked_at: datetime,
) -> bool:
    attempt = snapshot.source_fetch_attempt
    common = bool(
        snapshot.fetch_receipt_verified
        and not snapshot.personal_data_present
        and snapshot.authorization_basis in _PUBLIC_OR_AUTHORIZED
        and snapshot.captured_at <= checked_at
        and (snapshot.expires_at is None or snapshot.expires_at > checked_at)
    )
    if not common:
        return False
    if snapshot.receipt_lineage_kind == EvidenceReceiptLineageKind.SOURCE_FETCH:
        return bool(
            attempt is not None
            and snapshot.official_registry_attempt_id is None
            and attempt.status == SearchAttemptStatus.SUCCEEDED
            and attempt.completed_at is not None
        )
    if (
        snapshot.receipt_lineage_kind != EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY
        or attempt is not None
        or snapshot.official_registry_attempt_id is None
        or snapshot.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
    ):
        return False
    try:
        committed = load_committed_jiangsu_official_registry_evidence_v1(
            organization_id=snapshot.organization_id,
            registry_attempt_id=snapshot.official_registry_attempt_id,
        )
    except (JiangsuOfficialRegistryExactOperationConflict, ValueError):
        return False
    return bool(
        committed.candidate_observation_id == snapshot.candidate_observation_id
        and committed.registry_document_hash == snapshot.source_content_hash
        and committed.registry_document_hash == snapshot.source_document_hash
        and committed.registry_document_hash == snapshot.sanitized_content_hash
    )


def _accepted_decision_shape(decision: ShadowQualificationDecision) -> bool:
    outcomes = decision.predicate_outcomes
    if set(outcomes) != set(QualificationPredicate.values):
        return False
    first_six = tuple(QualificationPredicate.values[:6])
    signal_pair = tuple(QualificationPredicate.values[6:])
    exact_direct_only = (
        all(outcomes[code] == PredicateOutcome.PASS for code in first_six)
        and all(outcomes[code] == PredicateOutcome.UNKNOWN for code in signal_pair)
        and decision.qualification_level == QualificationLevel.VERIFIED_DIRECT_ACCOUNT
        and decision.recommendation == ShadowRecommendation.REVIEW
    )
    exact_canary = (
        all(outcomes[code] == PredicateOutcome.PASS for code in QualificationPredicate.values)
        and decision.qualification_level == QualificationLevel.ACTIVE_BUYER_SIGNAL
        and decision.recommendation == ShadowRecommendation.CANARY_CANDIDATE
        and decision.buyer_signal_id is not None
    )
    return exact_direct_only or exact_canary


def _assert_current_study_lineage(*, study: LiveShadowStudy, checked_at: datetime) -> None:
    product = study.product_snapshot
    assessment = study.product_promotion_assessment
    hypothesis = study.product_market_hypothesis
    portfolio = study.portfolio_snapshot
    provider = study.search_provider_binding
    mandate = study.mandate
    binding = study.runtime_binding
    team = binding.team
    if (
        study.lineage_state != LiveShadowLineageState.BOUND
        or study.customer_side_effects
        or assessment is None
        or hypothesis is None
        or portfolio is None
        or provider is None
        or study.research_scope_hash is None
        or canonical_sha256(study.research_scope_document) != study.research_scope_hash
        or canonical_sha256(study.schedule_document) != study.schedule_hash
        or search_provider_binding_fingerprint(provider) != study.search_provider_binding_hash
        or provider.registry_snapshot_hash != study.provider_registry_snapshot_hash
        or provider.capability_hash != study.provider_capability_hash
        or provider.source_policy_set_hash != study.source_policy_set_hash
        or provider.source_policy_hash != study.source_policy_hash
        or provider.network_policy_hash != study.network_policy_hash
        or portfolio.content_hash != study.portfolio_snapshot_hash
        or product.content_hash != study.product_snapshot_hash
        or assessment.content_hash != study.product_promotion_assessment_hash
        or assessment.status != "READY"
        or assessment.rule_bundle_version != "STRICT_V2"
        or study.readiness_rule_bundle_version != "STRICT_V2"
        or not live_shadow_assessment_gates_pass(assessment)
        or assessment.portfolio_snapshot_id != study.portfolio_snapshot_id
        or assessment.product_snapshot_id != study.product_snapshot_id
        or assessment.mandate_id != study.mandate_id
        or assessment.mandate_version != study.mandate_version
        or hypothesis.content_hash != study.product_market_hypothesis_hash
        or hypothesis.version != study.product_market_hypothesis_version
        or hypothesis.status not in {"SELECTED", "TESTING", "VALIDATED"}
        or bool(hypothesis.stale_reason_codes)
        or hypothesis.portfolio_snapshot_id != study.portfolio_snapshot_id
        or hypothesis.product_snapshot_id != study.product_snapshot_id
        or hypothesis.product_promotion_assessment_id != study.product_promotion_assessment_id
        or hypothesis.mandate_id != study.mandate_id
        or hypothesis.mandate_version != study.mandate_version
        or not _hypothesis_gates_pass(hypothesis)
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != study.mandate_version
        or mandate.effective_from > checked_at
        or (mandate.expires_at is not None and mandate.expires_at <= checked_at)
        or mandate.company_growth_team_id != team.id
        or team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != study.mandate_version
        or binding.execution_profile != "LIVE_SHADOW"
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != study.runtime_activation_epoch
        or binding.generation != study.runtime_generation
        or checked_at < study.admitted_at
        or checked_at >= study.expires_at
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_LINEAGE_INVALID",
            "the canonical decision Study no longer has current frozen product authority",
        )


def _assert_scope(
    *,
    study: LiveShadowStudy,
    decision: ShadowQualificationDecision,
    checked_at: datetime,
) -> tuple[list, list[QualificationRelatedEntityEvidenceLink], datetime]:
    run = decision.search_run
    latest_id = (
        ShadowQualificationDecision.objects.filter(
            organization_id=decision.organization_id,
            search_run_id=run.id,
            legal_entity_id=decision.legal_entity_id,
        )
        .order_by("-decision_version", "-created_at", "-id")
        .values_list("id", flat=True)
        .first()
    )
    if latest_id != decision.id:
        _fail(
            "CANONICAL_SUPPLEMENT_DECISION_SUPERSEDED",
            "only the latest canonical decision may receive a supplement",
        )
    if (
        run.status != SearchRunStatus.COMPLETED
        or run.study_id != study.id
        or not decision.shadow_only
        or decision.customer_side_effects
        or not _accepted_decision_shape(decision)
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_DECISION_NOT_READY",
            "supplements require either exact direct-account or exact eight-PASS canonical proof",
        )
    _assert_current_study_lineage(study=study, checked_at=checked_at)
    entity = decision.legal_entity
    identity_evidence = entity.verification_evidence
    if (
        not entity.legal_name.strip()
        or not entity.normalized_legal_name.strip()
        or not entity.registration_identifier
        or not entity.jurisdiction.strip()
        or not entity.official_domain
        or entity.operating_status != LegalEntityOperatingStatus.ACTIVE
        or identity_evidence.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
        or identity_evidence.candidate_observation.resolved_identity_id != entity.id
        or not _snapshot_is_current_and_fetch_verified(
            identity_evidence,
            checked_at=checked_at,
        )
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_IDENTITY_INVALID",
            "legal identity requires current fetch-verified official registry authority",
        )
    if decision.buyer_signal_id is not None:
        signal = decision.buyer_signal
        signal_evidence = signal.source_evidence
        if (
            signal.legal_entity_id != entity.id
            or signal.candidate_observation.resolved_identity_id != entity.id
            or signal_evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
            or signal_evidence.candidate_observation_id != signal.candidate_observation_id
            or not _snapshot_is_current_and_fetch_verified(
                signal_evidence,
                checked_at=checked_at,
            )
        ):
            _fail(
                "CANONICAL_SUPPLEMENT_BUYER_SIGNAL_INVALID",
                "bound buyer signals require current fetch-verified origin authority",
            )
    try:
        validate_source_verification_application_for_decision(decision=decision)
    except (MarketResearchQualificationError, MarketResearchScopeError) as exc:
        raise CanonicalAccountSupplementError(
            "CANONICAL_SUPPLEMENT_SOURCE_APPLICATION_INVALID",
            "SourceVerifier application no longer matches the canonical decision",
        ) from exc
    links = list(
        decision.evidence_links.select_related(
            "evidence_snapshot__candidate_observation",
            "evidence_snapshot__source_fetch_attempt",
        ).order_by("predicate_code", "evidence_snapshot_id")
    )
    related_links = list(
        decision.related_entity_evidence_links.select_related(
            "decision__search_run",
            "decision__legal_entity",
            "source_search_run__study",
            "source_candidate_observation__search_run",
            "target_candidate_observation__search_run",
            "evidence_snapshot__candidate_observation",
            "evidence_snapshot__source_fetch_attempt",
            "related_entity_observation",
            "related_target_discovery_attempt",
            "target_identity_bundle__issuer_profile_attempt",
        ).order_by("predicate_code", "id")
    )
    by_predicate = {code: [] for code in QualificationPredicate.values}
    related_by_predicate = {code: [] for code in QualificationPredicate.values}
    valid_until = study.expires_at
    for link in links:
        snapshot = link.evidence_snapshot
        if (
            link.predicate_code not in by_predicate
            or not _snapshot_is_current_and_fetch_verified(snapshot, checked_at=checked_at)
            or snapshot.candidate_observation.resolved_identity_id != decision.legal_entity_id
        ):
            _fail(
                "CANONICAL_SUPPLEMENT_EVIDENCE_INVALID",
                "supplement evidence is stale, unauthorized, or outside the legal entity",
            )
        by_predicate[link.predicate_code].append(link)
        if snapshot.expires_at is not None:
            valid_until = min(valid_until, snapshot.expires_at)
    for link in related_links:
        snapshot = link.evidence_snapshot
        try:
            link.full_clean()
            committed_discovery = load_committed_related_target_discovery_v1(
                organization_id=decision.organization_id,
                related_target_discovery_attempt_id=(link.related_target_discovery_attempt_id),
                target_candidate_observation_id=(link.target_candidate_observation_id),
            )
        except (
            RelatedTargetDiscoveryExactOperationConflict,
            ValidationError,
            ValueError,
        ) as exc:
            raise CanonicalAccountSupplementError(
                "CANONICAL_SUPPLEMENT_RELATED_EVIDENCE_INVALID",
                "cross-candidate evidence no longer closes its exact discovery graph",
            ) from exc
        if (
            link.predicate_code not in related_by_predicate
            or link.predicate_code
            not in {
                QualificationPredicate.DIRECT_ACCOUNT_ROLE,
                QualificationPredicate.ONE_HOP_DOWNSTREAM,
                QualificationPredicate.MAKE_OR_BUY,
            }
            or not _snapshot_is_current_and_fetch_verified(snapshot, checked_at=checked_at)
            or snapshot.candidate_observation_id != link.source_candidate_observation_id
            or link.target_candidate_observation.resolved_identity_id != decision.legal_entity_id
            or link.target_identity_bundle.legal_entity_id != decision.legal_entity_id
            or committed_discovery.related_target_discovery_attempt_id
            != link.related_target_discovery_attempt_id
            or committed_discovery.result_hash != link.related_target_discovery_result_hash
            or committed_discovery.authority_hash != link.related_target_discovery_authority_hash
            or committed_discovery.lineage_hash != link.related_target_discovery_lineage_hash
            or committed_discovery.receipt_lineage_kind
            != link.target_discovery_receipt_lineage_kind
            or committed_discovery.source_evidence_snapshot_id != snapshot.id
            or committed_discovery.source_evidence_snapshot_hash != snapshot.snapshot_hash
            or committed_discovery.related_entity_observation_id
            != link.related_entity_observation_id
            or committed_discovery.related_entity_observation_result_hash
            != link.related_entity_result_hash
        ):
            _fail(
                "CANONICAL_SUPPLEMENT_RELATED_EVIDENCE_INVALID",
                "related evidence is stale or outside its exact source-to-target graph",
            )
        related_by_predicate[link.predicate_code].append(link)
        if snapshot.expires_at is not None:
            valid_until = min(valid_until, snapshot.expires_at)
    if any(by_predicate[code] and related_by_predicate[code] for code in by_predicate):
        _fail(
            "CANONICAL_SUPPLEMENT_EVIDENCE_LEDGER_MIXED",
            "one predicate cannot mix same-entity and cross-candidate ledgers",
        )
    if any(
        (decision.predicate_outcomes[code] == PredicateOutcome.PASS)
        != bool(by_predicate[code] or related_by_predicate[code])
        for code in QualificationPredicate.values
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_EVIDENCE_INCOMPLETE",
            "only canonical PASS predicates may carry current source evidence",
        )
    if study.mandate.expires_at is not None:
        valid_until = min(valid_until, study.mandate.expires_at)
    if valid_until <= checked_at:
        _fail("CANONICAL_SUPPLEMENT_EVIDENCE_EXPIRED", "supplement evidence has expired")
    return links, related_links, valid_until


def _canonical_identity_evidence_bundle(
    *,
    decision: ShadowQualificationDecision,
    committed_profile: CommittedCninfoIssuerProfileEvidenceV1,
    committed_registry: CommittedJiangsuOfficialRegistryEvidenceV1,
) -> CanonicalIdentityEvidenceBundleV1:
    """Close field-level identity authority without merging source semantics."""

    entity = decision.legal_entity
    registry_evidence = entity.verification_evidence
    result = committed_profile.result
    registry_result = committed_registry.result
    if (
        committed_profile.organization_id != decision.organization_id
        or committed_profile.search_run_id != decision.search_run_id
        or committed_profile.resolved_identity_id != entity.id
        or committed_profile.resolved_identity_hash != entity.identity_hash
        or result.legal_name != entity.legal_name
        or result.geographic_region != entity.jurisdiction
        or result.official_domain_hint is None
        or result.official_domain_hint != entity.official_domain
        or result.evidence_level != "ISSUER_PROFILE_ORIGIN_ONLY"
        or result.semantic_grants != ()
        or committed_registry.organization_id != decision.organization_id
        or committed_registry.candidate_observation_id != committed_profile.candidate_observation_id
        or committed_registry.candidate_observation_hash
        != committed_profile.candidate_observation_hash
        or committed_registry.profile_attempt_id != committed_profile.profile_attempt_id
        or committed_registry.profile_result_hash != committed_profile.profile_result_hash
        or registry_result.legal_name != entity.legal_name
        or registry_result.registration_identifier != entity.registration_identifier
        or registry_result.jurisdiction != entity.jurisdiction
        or registry_result.operating_status != LegalEntityOperatingStatus.ACTIVE
        or registry_result.evidence_level != "OFFICIAL_REGISTRY_RECORD"
        or registry_result.semantic_grants != ()
        or registry_result.official_domain is not None
        or registry_evidence.evidence_level != EvidenceLevel.OFFICIAL_REGISTRY_RECORD
        or registry_evidence.candidate_observation.resolved_identity_id != entity.id
        or not entity.registration_identifier
        or entity.operating_status != LegalEntityOperatingStatus.ACTIVE
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_IDENTITY_BUNDLE_INVALID",
            "identity requires registry authority for name/USCC/status and a separate "
            "issuer-origin exact match for name/region/domain",
        )
    issuer_profile = CanonicalIssuerProfileEvidenceBindingV1(
        profile_attempt_id=committed_profile.profile_attempt_id,
        profile_result_hash=committed_profile.profile_result_hash,
        profile_request_hash=result.request_hash,
        parent_search_attempt_id=committed_profile.parent_search_attempt_id,
        search_run_id=committed_profile.search_run_id,
        candidate_observation_id=committed_profile.candidate_observation_id,
        candidate_observation_hash=committed_profile.candidate_observation_hash,
        candidate_source_ref_set_hash=committed_profile.candidate_source_ref_set_hash,
        candidate_ref=committed_profile.candidate_ref,
        allowlisted_profile_hash=result.allowlisted_profile_hash,
        legal_name=result.legal_name,
        geographic_region=result.geographic_region,
        official_domain=result.official_domain_hint,
        captured_at=result.captured_at,
        evidence_level=result.evidence_level,
        semantic_grants=result.semantic_grants,
    )
    registry_exact = CanonicalRegistryExactEvidenceBindingV1(
        registry_attempt_id=committed_registry.registry_attempt_id,
        registry_result_hash=committed_registry.registry_result_hash,
        registry_document_hash=committed_registry.registry_document_hash,
        candidate_observation_id=committed_registry.candidate_observation_id,
        candidate_observation_hash=committed_registry.candidate_observation_hash,
        profile_attempt_id=committed_registry.profile_attempt_id,
        profile_result_hash=committed_registry.profile_result_hash,
        authority_ref=committed_registry.authority_ref,
        authority_hash=committed_registry.authority_hash,
        legal_name=registry_result.legal_name,
        registration_identifier=registry_result.registration_identifier,
        jurisdiction=registry_result.jurisdiction,
        operating_status=registry_result.operating_status,
        evidence_level=registry_result.evidence_level,
        verified_fact_codes=registry_result.verified_fact_codes,
        semantic_grants=registry_result.semantic_grants,
        official_domain=registry_result.official_domain,
    )
    document = {
        "schema_version": CANONICAL_IDENTITY_EVIDENCE_BUNDLE_SCHEMA_V1,
        "registry_evidence": CanonicalEvidenceSnapshotBindingV1(
            snapshot_id=registry_evidence.id,
            snapshot_hash=registry_evidence.snapshot_hash,
        ).model_dump(mode="json"),
        "registry_exact": registry_exact.model_dump(mode="json"),
        "issuer_profile": issuer_profile.model_dump(mode="json"),
        "registry_verified_fields": [
            "LEGAL_NAME",
            "REGISTRATION_IDENTIFIER",
            "JURISDICTION",
            "OPERATING_STATUS",
        ],
        "issuer_profile_corroborated_fields": [
            "LEGAL_NAME",
            "GEOGRAPHIC_REGION",
            "OFFICIAL_DOMAIN",
        ],
    }
    return CanonicalIdentityEvidenceBundleV1.model_validate(
        {**document, "bundle_hash": canonical_sha256(document)}
    )


def _load_committed_issuer_profile_evidence(
    *,
    decision: ShadowQualificationDecision,
    profile_attempt_id: UUID | str,
    candidate_observation_id: UUID | str,
) -> CommittedCninfoIssuerProfileEvidenceV1:
    """Consume exact handoff refs only; never discover/latest-scan a private table."""

    try:
        return load_committed_cninfo_issuer_profile_evidence_v1(
            organization_id=decision.organization_id,
            profile_attempt_id=profile_attempt_id,
            candidate_observation_id=candidate_observation_id,
        )
    except CninfoIssuerProfileExactOperationConflict as exc:
        reason_code = (
            "CANONICAL_SUPPLEMENT_ISSUER_PROFILE_REQUIRED"
            if str(exc) == "CNINFO_ISSUER_PROFILE_COMMITTED_EVIDENCE_NOT_FOUND"
            else "CANONICAL_SUPPLEMENT_ISSUER_PROFILE_INVALID"
        )
        raise CanonicalAccountSupplementError(
            reason_code,
            "issuer-profile handoff refs failed their exact-operation consumer",
        ) from exc


def _load_committed_registry_evidence(
    *,
    decision: ShadowQualificationDecision,
    registry_attempt_id: UUID | str,
) -> CommittedJiangsuOfficialRegistryEvidenceV1:
    try:
        return load_committed_jiangsu_official_registry_evidence_v1(
            organization_id=decision.organization_id,
            registry_attempt_id=registry_attempt_id,
        )
    except JiangsuOfficialRegistryExactOperationConflict as exc:
        reason_code = (
            "CANONICAL_SUPPLEMENT_REGISTRY_EXACT_REQUIRED"
            if str(exc) == "JIANGSU_REGISTRY_COMMITTED_EVIDENCE_NOT_FOUND"
            else "CANONICAL_SUPPLEMENT_REGISTRY_EXACT_INVALID"
        )
        raise CanonicalAccountSupplementError(
            reason_code,
            "registry exact-operation handoff ref failed its frozen consumer",
        ) from exc


@transaction.atomic
def build_canonical_research_review_source_bindings(
    *,
    organization_id: UUID | str,
    decision_id: UUID | str,
    registry_attempt_id: UUID | str,
    issuer_profile_attempt_id: UUID | str,
    issuer_profile_candidate_observation_id: UUID | str,
) -> CanonicalAccountSupplementSourceBindings:
    """Build the only currently supported deterministic partial fact set.

    The builder is read-only.  It accepts only the exact registry Attempt and
    issuer-profile Attempt/Candidate refs returned by canonical operation
    handoffs (it never scans either private table for a latest/unique row),
    freezes the validated refs/hashes, and derives only Product Family, direct
    manufacturer role, and external-buy relationship.  Account type,
    application fit, and exclusion remain UNKNOWN until their own typed
    account-profile decisions exist.
    """

    organization_uuid = UUID(str(organization_id))
    decision_uuid = UUID(str(decision_id))
    study, decision = _locked_scope(
        organization_id=organization_uuid,
        decision_id=decision_uuid,
    )
    links, related_links, _valid_until = _assert_scope(
        study=study,
        decision=decision,
        checked_at=timezone.now(),
    )
    facts = _base_research_review_facts(
        study=study,
        decision=decision,
        links=links,
        related_links=related_links,
    )
    links_by_predicate: dict[str, list] = {code: [] for code in QualificationPredicate.values}
    for link in links:
        links_by_predicate[link.predicate_code].append(link)
    related_links_by_predicate: dict[str, list[QualificationRelatedEntityEvidenceLink]] = {
        code: [] for code in QualificationPredicate.values
    }
    for link in related_links:
        related_links_by_predicate[link.predicate_code].append(link)
    entity = decision.legal_entity
    identity_evidence = entity.verification_evidence
    candidate = identity_evidence.candidate_observation
    committed_profile = _load_committed_issuer_profile_evidence(
        decision=decision,
        profile_attempt_id=issuer_profile_attempt_id,
        candidate_observation_id=issuer_profile_candidate_observation_id,
    )
    committed_registry = _load_committed_registry_evidence(
        decision=decision,
        registry_attempt_id=registry_attempt_id,
    )
    identity_bundle = _canonical_identity_evidence_bundle(
        decision=decision,
        committed_profile=committed_profile,
        committed_registry=committed_registry,
    )
    assessment = study.product_promotion_assessment
    bindings_type = (
        CanonicalAccountSupplementSourceBindingsV2
        if related_links
        else CanonicalAccountSupplementSourceBindingsV1
    )
    return bindings_type(
        qualification_decision_id=decision.id,
        qualification_decision_hash=decision.decision_hash,
        live_shadow_study_id=study.id,
        live_shadow_study_scope_hash=study.research_scope_hash,
        candidate_observation_id=candidate.id,
        candidate_observation_hash=candidate.observation_hash,
        legal_entity_id=entity.id,
        legal_entity_identity_hash=entity.identity_hash,
        identity_evidence_bundle=identity_bundle,
        product_snapshot_id=study.product_snapshot_id,
        product_snapshot_hash=study.product_snapshot.content_hash,
        product_promotion_assessment_id=assessment.id,
        product_promotion_assessment_hash=assessment.content_hash,
        product_market_hypothesis_id=study.product_market_hypothesis_id,
        product_market_hypothesis_hash=study.product_market_hypothesis.content_hash,
        predicates=tuple(
            CanonicalPredicateBindingV1(
                predicate=code,
                outcome=decision.predicate_outcomes[code],
                evidence=tuple(
                    CanonicalEvidenceSnapshotBindingV1(
                        snapshot_id=link.evidence_snapshot_id,
                        snapshot_hash=link.evidence_snapshot.snapshot_hash,
                    )
                    for link in links_by_predicate[code]
                ),
                related_evidence=tuple(
                    _related_entity_evidence_binding(link)
                    for link in related_links_by_predicate[code]
                ),
            )
            for code in QualificationPredicate.values
        ),
        facts=facts,
    )


def _assert_bindings(
    *,
    study: LiveShadowStudy,
    decision: ShadowQualificationDecision,
    links: list,
    related_links: list[QualificationRelatedEntityEvidenceLink],
    bindings: CanonicalAccountSupplementSourceBindings,
) -> dict[UUID, SourceEvidenceSnapshot]:
    entity = decision.legal_entity
    signal = decision.buyer_signal
    identity_evidence = entity.verification_evidence
    assessment = study.product_promotion_assessment
    try:
        candidate = SearchCandidateObservation.objects.select_related("resolved_identity").get(
            id=bindings.candidate_observation_id,
            organization_id=decision.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            search_run_id=decision.search_run_id,
            resolved_identity_id=entity.id,
        )
    except SearchCandidateObservation.DoesNotExist:
        _fail(
            "CANONICAL_SUPPLEMENT_CANDIDATE_MISMATCH",
            "candidate ref is outside the exact decision SearchRun and legal identity",
        )
    committed_profile = _load_committed_issuer_profile_evidence(
        decision=decision,
        profile_attempt_id=(bindings.identity_evidence_bundle.issuer_profile.profile_attempt_id),
        candidate_observation_id=(
            bindings.identity_evidence_bundle.issuer_profile.candidate_observation_id
        ),
    )
    committed_registry = _load_committed_registry_evidence(
        decision=decision,
        registry_attempt_id=(bindings.identity_evidence_bundle.registry_exact.registry_attempt_id),
    )
    expected_identity_bundle = _canonical_identity_evidence_bundle(
        decision=decision,
        committed_profile=committed_profile,
        committed_registry=committed_registry,
    )
    signal_binding_matches = (
        bindings.buyer_signal_id is None
        and bindings.buyer_signal_hash is None
        and bindings.buyer_signal_evidence is None
    )
    if signal is not None:
        signal_evidence = signal.source_evidence
        signal_binding_matches = bool(
            bindings.buyer_signal_id == signal.id
            and bindings.buyer_signal_hash == signal.observation_hash
            and bindings.buyer_signal_evidence is not None
            and bindings.buyer_signal_evidence.snapshot_id == signal_evidence.id
            and bindings.buyer_signal_evidence.snapshot_hash == signal_evidence.snapshot_hash
            and signal.candidate_observation_id == candidate.id
        )
    if (
        bindings.qualification_decision_id != decision.id
        or bindings.qualification_decision_hash != decision.decision_hash
        or bindings.live_shadow_study_id != study.id
        or bindings.live_shadow_study_scope_hash != study.research_scope_hash
        or bindings.candidate_observation_id != candidate.id
        or bindings.candidate_observation_hash != candidate.observation_hash
        or candidate.resolved_identity_id != entity.id
        or bindings.legal_entity_id != entity.id
        or bindings.legal_entity_identity_hash != entity.identity_hash
        or bindings.identity_evidence_bundle != expected_identity_bundle
        or bindings.identity_evidence_bundle.registry_evidence.snapshot_id != identity_evidence.id
        or bindings.identity_evidence_bundle.registry_evidence.snapshot_hash
        != identity_evidence.snapshot_hash
        or identity_evidence.candidate_observation_id != candidate.id
        or not signal_binding_matches
        or bindings.product_snapshot_id != study.product_snapshot_id
        or bindings.product_snapshot_hash != study.product_snapshot.content_hash
        or bindings.product_promotion_assessment_id != assessment.id
        or bindings.product_promotion_assessment_hash != assessment.content_hash
        or bindings.product_market_hypothesis_id != study.product_market_hypothesis_id
        or bindings.product_market_hypothesis_hash != study.product_market_hypothesis.content_hash
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_BINDING_MISMATCH",
            "supplement refs/hashes do not match the committed canonical rows",
        )
    application_fact = bindings.facts["APPLICATION_TECHNICAL_FIT"]
    if (
        _product_requires_drawing_review(study)
        and application_fact.state != CanonicalSupplementFactStateV1.UNKNOWN
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_REQUIRES_DRAWING_REVIEW",
            "direct-customer evidence cannot close application fit while frozen "
            "ProductSnapshot truth requires drawing or operating-condition review",
        )
    if _direct_review_decision_shape(decision):
        deterministic_facts = _base_research_review_facts(
            study=study,
            decision=decision,
            links=links,
            related_links=related_links,
        )
        if bindings.facts != deterministic_facts:
            _fail(
                "CANONICAL_SUPPLEMENT_ACCOUNT_FACTS_NOT_DETERMINISTIC",
                "direct-account research facts must equal the server-built partial fact set",
            )
    links_by_predicate: dict[str, list] = {code: [] for code in QualificationPredicate.values}
    snapshots: dict[UUID, SourceEvidenceSnapshot] = {}
    for link in links:
        links_by_predicate[link.predicate_code].append(link)
        snapshots[link.evidence_snapshot_id] = link.evidence_snapshot
    related_links_by_predicate: dict[str, list[QualificationRelatedEntityEvidenceLink]] = {
        code: [] for code in QualificationPredicate.values
    }
    related_bindings_by_id: dict[UUID, CanonicalRelatedEntityEvidenceBindingV1] = {}
    for link in related_links:
        related_links_by_predicate[link.predicate_code].append(link)
        related_bindings_by_id[link.id] = _related_entity_evidence_binding(link)
        snapshots[link.evidence_snapshot_id] = link.evidence_snapshot
    for expected, actual in zip(bindings.predicates, QualificationPredicate.values, strict=True):
        linked = links_by_predicate[actual]
        related_linked = related_links_by_predicate[actual]
        expected_ids = tuple(str(item.evidence_snapshot_id) for item in linked)
        bound_ids = tuple(str(item.snapshot_id) for item in expected.evidence)
        expected_related = tuple(_related_entity_evidence_binding(link) for link in related_linked)
        if (
            expected.predicate != actual
            or expected.outcome != decision.predicate_outcomes[actual]
            or bound_ids != expected_ids
            or expected.related_evidence != expected_related
            or any(
                item.snapshot_hash != snapshots[item.snapshot_id].snapshot_hash
                for item in expected.evidence
            )
        ):
            _fail(
                "CANONICAL_SUPPLEMENT_PREDICATE_BINDING_MISMATCH",
                "supplement predicates do not exactly reproduce the decision ledger",
            )
    all_ids = set(snapshots)
    all_related_ids = set(related_bindings_by_id)
    for code, fact in bindings.facts.items():
        if code == "PRODUCT_FAMILY":
            if fact.state == CanonicalSupplementFactStateV1.UNKNOWN:
                continue
            if fact.product_truth != canonical_product_truth_binding(study):
                _fail(
                    "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_MISMATCH",
                    "product-family fact does not match frozen Catalog truth",
                )
            continue
        fact_ids = {item.snapshot_id for item in fact.evidence}
        fact_related_ids = {item.link_id for item in fact.related_evidence}
        allowed_predicates = _ACCOUNT_FACT_ALLOWED_PREDICATES[code]
        allowed_ids = {
            link.evidence_snapshot_id for link in links if link.predicate_code in allowed_predicates
        }
        allowed_related_ids = {
            link.id for link in related_links if link.predicate_code in allowed_predicates
        }
        if not fact_ids.issubset(all_ids) or not fact_ids.issubset(allowed_ids):
            _fail(
                "CANONICAL_SUPPLEMENT_FACT_EVIDENCE_OUTSIDE_DECISION",
                "supplement facts cite evidence outside their canonical predicate scope",
            )
        if not fact_related_ids.issubset(all_related_ids) or not fact_related_ids.issubset(
            allowed_related_ids
        ):
            _fail(
                "CANONICAL_SUPPLEMENT_FACT_RELATED_EVIDENCE_OUTSIDE_DECISION",
                "supplement facts cite a related application outside their predicate scope",
            )
        if any(
            item.snapshot_hash != snapshots[item.snapshot_id].snapshot_hash
            for item in fact.evidence
        ):
            _fail(
                "CANONICAL_SUPPLEMENT_FACT_EVIDENCE_HASH_MISMATCH",
                "supplement fact evidence hash changed",
            )
        if any(item != related_bindings_by_id.get(item.link_id) for item in fact.related_evidence):
            _fail(
                "CANONICAL_SUPPLEMENT_FACT_RELATED_EVIDENCE_HASH_MISMATCH",
                "supplement related-evidence application or discovery hash changed",
            )
    return snapshots


def _fact_values(bindings: CanonicalAccountSupplementSourceBindings):
    facts = bindings.facts
    return (
        ProductFamily(facts["PRODUCT_FAMILY"].value),
        AccountBusinessRole(facts["ACCOUNT_BUSINESS_ROLE"].value),
        ProcurementRelationship(facts["PROCUREMENT_RELATIONSHIP"].value),
        ApplicationTechnicalFit(facts["APPLICATION_TECHNICAL_FIT"].value),
        CanonicalAccountType(facts["ACCOUNT_TYPE"].value),
        ExclusionClassification(facts["EXCLUSION"].value),
    )


def _status_and_reasons(
    *,
    study: LiveShadowStudy,
    decision: ShadowQualificationDecision,
    bindings: CanonicalAccountSupplementSourceBindings,
) -> tuple[CanonicalSupplementStatus, list[str]]:
    family, role, procurement, application, account_type, exclusion = _fact_values(bindings)
    facts = bindings.facts
    reasons: list[str] = []
    for code in _FACT_CODES:
        state = facts[code].state
        if state == CanonicalSupplementFactStateV1.UNKNOWN:
            reasons.append(f"CANONICAL_{code}_UNKNOWN")
        elif state == CanonicalSupplementFactStateV1.SUPPORTED_INFERENCE:
            reasons.append(f"CANONICAL_{code}_NOT_VERIFIED_FACT")
    verified_application_failure = (
        application == ApplicationTechnicalFit.INCOMPATIBLE
        and facts["APPLICATION_TECHNICAL_FIT"].state == CanonicalSupplementFactStateV1.VERIFIED_FACT
    )
    verified_exclusion = (
        exclusion in {ExclusionClassification.COMPETITOR, ExclusionClassification.BLOCKLISTED}
        and facts["EXCLUSION"].state == CanonicalSupplementFactStateV1.VERIFIED_FACT
    )
    policy_block = _active_suppression(decision=decision) or _blocked_industry(study=study)
    if policy_block:
        reasons.append("CANONICAL_ACCOUNT_BLOCKED_BY_CURRENT_POLICY")
    if verified_application_failure:
        reasons.append("CANONICAL_APPLICATION_TECHNICAL_FIT_FAILED")
    if verified_exclusion:
        reasons.append(
            "CANONICAL_ACCOUNT_IS_COMPETITOR"
            if exclusion == ExclusionClassification.COMPETITOR
            else "CANONICAL_ACCOUNT_BLOCKLISTED"
        )
    all_verified = all(
        facts[code].state == CanonicalSupplementFactStateV1.VERIFIED_FACT for code in _FACT_CODES
    )
    expected_types = _DIRECT_ACCOUNT_TYPES.get(family, frozenset())
    ready = (
        all_verified
        and role == AccountBusinessRole.MANUFACTURER
        and procurement == ProcurementRelationship.VERIFIED_EXTERNAL_BUYER
        and application == ApplicationTechnicalFit.VERIFIED_COMPATIBLE
        and account_type in expected_types
        and exclusion == ExclusionClassification.CLEAR
        and not policy_block
    )
    if all_verified and not ready and not (verified_application_failure or verified_exclusion):
        if family == ProductFamily.UNKNOWN:
            reasons.append("CANONICAL_PRODUCT_FAMILY_UNKNOWN")
        if role != AccountBusinessRole.MANUFACTURER:
            reasons.append("CANONICAL_ACCOUNT_BUSINESS_ROLE_NOT_DIRECT_MANUFACTURER")
        if procurement != ProcurementRelationship.VERIFIED_EXTERNAL_BUYER:
            reasons.append("CANONICAL_PROCUREMENT_RELATIONSHIP_NOT_VERIFIED")
        if application != ApplicationTechnicalFit.VERIFIED_COMPATIBLE:
            reasons.append("CANONICAL_APPLICATION_TECHNICAL_FIT_NOT_VERIFIED")
        if account_type not in expected_types:
            reasons.append("CANONICAL_ACCOUNT_TYPE_NOT_DIRECT_FOR_PRODUCT")
        if exclusion != ExclusionClassification.CLEAR:
            reasons.append("CANONICAL_EXCLUSION_NOT_CLEAR")
    status = (
        CanonicalSupplementStatus.BLOCKED
        if verified_application_failure or verified_exclusion or policy_block
        else CanonicalSupplementStatus.READY
        if ready
        else CanonicalSupplementStatus.REVIEW
    )
    return status, sorted(set(reasons))


def _supplement_document(
    *,
    study: LiveShadowStudy,
    decision: ShadowQualificationDecision,
    bindings: CanonicalAccountSupplementSourceBindings,
    supplement_version: int,
    bindings_hash: str,
    status: CanonicalSupplementStatus,
    reasons: list[str],
    evaluated_at: datetime,
    valid_until: datetime,
) -> dict[str, object]:
    family, role, procurement, application, account_type, exclusion = _fact_values(bindings)
    assessment = study.product_promotion_assessment
    evidence_ids = sorted(
        {str(item.snapshot_id) for fact in bindings.facts.values() for item in fact.evidence}
        | {
            str(item.evidence_snapshot.snapshot_id)
            for fact in bindings.facts.values()
            for item in fact.related_evidence
        }
    )
    return {
        "account_business_role": role.value,
        "account_type": account_type.value,
        "application_technical_fit": application.value,
        "evidence_snapshot_ids": evidence_ids,
        "evaluated_at": evaluated_at.isoformat(),
        "exclusion_classification": exclusion.value,
        "product_family": family.value,
        "product_market_hypothesis_hash": study.product_market_hypothesis.content_hash,
        "product_market_hypothesis_id": str(study.product_market_hypothesis_id),
        "product_promotion_assessment_hash": assessment.content_hash,
        "product_promotion_assessment_id": str(assessment.id),
        "product_snapshot_hash": study.product_snapshot.content_hash,
        "product_snapshot_id": str(study.product_snapshot_id),
        "procurement_relationship": procurement.value,
        "qualification_decision_hash": decision.decision_hash,
        "qualification_decision_id": str(decision.id),
        "reason_codes": reasons,
        "rule_version": CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1,
        "schema_version": CANONICAL_ACCOUNT_SUPPLEMENT_SCHEMA_V1,
        "source_bindings_hash": bindings_hash,
        "status": status.value,
        "study_id": str(study.id),
        "study_scope_hash": study.research_scope_hash,
        "supplement_version": supplement_version,
        "valid_until": valid_until.isoformat(),
    }


@transaction.atomic
def materialize_canonical_account_supplement(
    *,
    organization_id: UUID | str,
    decision_id: UUID | str,
    source_bindings: CanonicalAccountSupplementSourceBindings | dict,
) -> CanonicalAccountQualificationSupplement:
    """Create/replay one immutable fact-set version after exact row revalidation."""

    try:
        bindings = _parse_source_bindings(source_bindings)
    except (TypeError, ValueError) as exc:
        raise CanonicalAccountSupplementError(
            "CANONICAL_SUPPLEMENT_BINDINGS_INVALID",
            "supplement source bindings failed the strict contract",
        ) from exc
    organization_uuid = UUID(str(organization_id))
    decision_uuid = UUID(str(decision_id))
    study, decision = _locked_scope(
        organization_id=organization_uuid,
        decision_id=decision_uuid,
    )
    evaluated_at = timezone.now()
    links, related_links, valid_until = _assert_scope(
        study=study,
        decision=decision,
        checked_at=evaluated_at,
    )
    _assert_bindings(
        study=study,
        decision=decision,
        links=links,
        related_links=related_links,
        bindings=bindings,
    )
    bindings_document = bindings.model_dump(mode="json")
    bindings_hash = canonical_sha256(bindings_document)
    existing = (
        CanonicalAccountQualificationSupplement.objects.select_for_update()
        .filter(
            qualification_decision=decision,
            study=study,
            rule_version=CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1,
            source_bindings_hash=bindings_hash,
        )
        .first()
    )
    if existing is not None:
        return validate_canonical_account_supplement(existing)
    latest_version = (
        CanonicalAccountQualificationSupplement.objects.select_for_update()
        .filter(
            qualification_decision=decision,
            study=study,
            rule_version=CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1,
        )
        .order_by("-supplement_version")
        .values_list("supplement_version", flat=True)
        .first()
        or 0
    )
    supplement_version = latest_version + 1
    status, reasons = _status_and_reasons(
        study=study,
        decision=decision,
        bindings=bindings,
    )
    document = _supplement_document(
        study=study,
        decision=decision,
        bindings=bindings,
        supplement_version=supplement_version,
        bindings_hash=bindings_hash,
        status=status,
        reasons=reasons,
        evaluated_at=evaluated_at,
        valid_until=valid_until,
    )
    family, role, procurement, application, account_type, exclusion = _fact_values(bindings)
    supplement = CanonicalAccountQualificationSupplement(
        organization_id=organization_uuid,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
        correlation_id=decision.correlation_id,
        qualification_decision=decision,
        study=study,
        product_snapshot=study.product_snapshot,
        product_promotion_assessment=study.product_promotion_assessment,
        product_market_hypothesis=study.product_market_hypothesis,
        supplement_version=supplement_version,
        product_family=family.value,
        account_business_role=role.value,
        procurement_relationship=procurement.value,
        application_technical_fit=application.value,
        account_type=account_type.value,
        exclusion_classification=exclusion.value,
        evidence_snapshot_ids=document["evidence_snapshot_ids"],
        source_bindings=bindings_document,
        source_bindings_hash=bindings_hash,
        status=status,
        reason_codes=reasons,
        rule_version=CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1,
        evaluated_at=evaluated_at,
        valid_until=valid_until,
        supplement_document=document,
        supplement_hash=canonical_sha256(document),
    )
    supplement.save()
    return supplement


def _validated_bindings(
    supplement: CanonicalAccountQualificationSupplement,
) -> CanonicalAccountSupplementSourceBindings:
    try:
        bindings = _parse_source_bindings(supplement.source_bindings)
    except (TypeError, ValueError) as exc:
        raise CanonicalAccountSupplementError(
            "CANONICAL_SUPPLEMENT_BINDINGS_INVALID",
            "persisted supplement bindings failed the strict contract",
        ) from exc
    if canonical_sha256(bindings.model_dump(mode="json")) != supplement.source_bindings_hash:
        _fail("CANONICAL_SUPPLEMENT_BINDINGS_HASH_MISMATCH", "binding hash changed")
    return bindings


@transaction.atomic
def validate_canonical_account_supplement(
    supplement: CanonicalAccountQualificationSupplement,
    *,
    expected_supplement_hash: str | None = None,
) -> CanonicalAccountQualificationSupplement:
    """Rebuild every mutable and immutable fence before the six-gate bridge."""

    locked = (
        CanonicalAccountQualificationSupplement.objects.select_for_update(of=("self",))
        .select_related(
            "qualification_decision__legal_entity__verification_evidence__candidate_observation",
            "qualification_decision__legal_entity__verification_evidence__source_fetch_attempt",
            "qualification_decision__buyer_signal__candidate_observation",
            "qualification_decision__buyer_signal__source_evidence__source_fetch_attempt",
            "qualification_decision__search_run__study__mandate",
            "qualification_decision__search_run__study__portfolio_snapshot",
            "qualification_decision__search_run__study__product_snapshot",
            "qualification_decision__search_run__study__product_promotion_assessment",
            "qualification_decision__search_run__study__product_market_hypothesis",
            "qualification_decision__search_run__study__runtime_binding__team",
            "qualification_decision__search_run__study__search_provider_binding",
            "study__mandate__company_growth_team",
            "study__portfolio_snapshot",
            "study__product_snapshot",
            "study__product_promotion_assessment",
            "study__product_market_hypothesis",
            "study__runtime_binding__team",
            "study__search_provider_binding",
            "product_snapshot",
            "product_promotion_assessment",
            "product_market_hypothesis",
        )
        .get(id=supplement.id)
    )
    if expected_supplement_hash is not None and locked.supplement_hash != expected_supplement_hash:
        _fail("CANONICAL_SUPPLEMENT_HASH_MISMATCH", "supplement hash fence changed")
    try:
        locked.full_clean()
    except Exception as exc:
        raise CanonicalAccountSupplementError(
            "CANONICAL_SUPPLEMENT_DOCUMENT_INVALID",
            "supplement canonical document no longer validates",
        ) from exc
    bindings = _validated_bindings(locked)
    checked_at = timezone.now()
    links, related_links, valid_until = _assert_scope(
        study=locked.study,
        decision=locked.qualification_decision,
        checked_at=checked_at,
    )
    _assert_bindings(
        study=locked.study,
        decision=locked.qualification_decision,
        links=links,
        related_links=related_links,
        bindings=bindings,
    )
    if checked_at >= locked.valid_until or valid_until != locked.valid_until:
        _fail(
            "CANONICAL_SUPPLEMENT_EVIDENCE_DRIFT",
            "supplement evidence validity window changed",
        )
    expected_status, expected_reasons = _status_and_reasons(
        study=locked.study,
        decision=locked.qualification_decision,
        bindings=bindings,
    )
    if locked.status != expected_status or locked.reason_codes != expected_reasons:
        _fail(
            "CANONICAL_SUPPLEMENT_POLICY_DRIFT",
            "current policy no longer agrees with the frozen supplement outcome",
        )
    return locked


def project_canonical_supplement_evidence_review(
    supplement: CanonicalAccountQualificationSupplement,
) -> CanonicalSupplementEvidenceReviewProjectionV1:
    """Project the deterministic partial ledger without granting qualification.

    This is deliberately not the stricter ``RESEARCH_REVIEW`` shape.  It
    accepts exactly the server builder's three verified facts and three
    unknown facts, exposes those gaps, and grants no page, interaction,
    Journey, buyer, public-access, or delivery authority.
    """

    validated = validate_canonical_account_supplement(
        supplement,
        expected_supplement_hash=supplement.supplement_hash,
    )
    bindings = _validated_bindings(validated)
    decision = validated.qualification_decision
    study = validated.study
    facts = bindings.facts
    exact_states = {code: facts[code].state for code in _FACT_CODES} == {
        "ACCOUNT_BUSINESS_ROLE": CanonicalSupplementFactStateV1.VERIFIED_FACT,
        "ACCOUNT_TYPE": CanonicalSupplementFactStateV1.UNKNOWN,
        "APPLICATION_TECHNICAL_FIT": CanonicalSupplementFactStateV1.UNKNOWN,
        "EXCLUSION": CanonicalSupplementFactStateV1.UNKNOWN,
        "PROCUREMENT_RELATIONSHIP": CanonicalSupplementFactStateV1.VERIFIED_FACT,
        "PRODUCT_FAMILY": CanonicalSupplementFactStateV1.VERIFIED_FACT,
    }
    family, role, procurement, application, account_type, exclusion = _fact_values(bindings)
    exact_direct_review = (
        decision.qualification_level == QualificationLevel.VERIFIED_DIRECT_ACCOUNT
        and decision.recommendation == ShadowRecommendation.REVIEW
        and decision.buyer_signal_id is None
        and all(
            decision.predicate_outcomes[code] == PredicateOutcome.PASS
            for code in QualificationPredicate.values[:6]
        )
        and all(
            decision.predicate_outcomes[code] == PredicateOutcome.UNKNOWN
            for code in QualificationPredicate.values[6:]
        )
    )
    region = study.product_market_hypothesis.geographic_region
    mandate = study.mandate
    catalog_product_id = str(study.product_snapshot.catalog_product_id)
    exact_region_and_product_scope = (
        region == decision.legal_entity.jurisdiction
        and isinstance(mandate.allowed_regions, list)
        and bool(mandate.allowed_regions)
        and all(
            isinstance(value, str) and value and value == value.strip()
            for value in mandate.allowed_regions
        )
        and len(mandate.allowed_regions) == len(set(mandate.allowed_regions))
        and region in mandate.allowed_regions
        and isinstance(mandate.blocked_regions, list)
        and region not in mandate.blocked_regions
        and isinstance(mandate.excluded_product_ids, list)
        and catalog_product_id not in mandate.excluded_product_ids
        and (
            mandate.allowed_product_ids is None
            or (
                isinstance(mandate.allowed_product_ids, list)
                and catalog_product_id in mandate.allowed_product_ids
            )
        )
    )
    if (
        validated.status != CanonicalSupplementStatus.REVIEW
        or validated.reason_codes
        != [
            "CANONICAL_ACCOUNT_TYPE_UNKNOWN",
            "CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN",
            "CANONICAL_EXCLUSION_UNKNOWN",
        ]
        or not exact_states
        or not exact_direct_review
        or role != AccountBusinessRole.MANUFACTURER
        or procurement != ProcurementRelationship.VERIFIED_EXTERNAL_BUYER
        or application != ApplicationTechnicalFit.UNKNOWN
        or account_type != CanonicalAccountType.UNKNOWN
        or exclusion != ExclusionClassification.UNKNOWN
        or family == ProductFamily.UNKNOWN
        or not _product_requires_drawing_review(study)
        or not exact_region_and_product_scope
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_EVIDENCE_REVIEW_NOT_SAFE",
            "evidence review requires the exact three-verified/three-unknown "
            "direct-account builder shape",
        )
    product_truth = facts["PRODUCT_FAMILY"].product_truth
    if product_truth is None or product_truth != canonical_product_truth_binding(study):
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_MISMATCH",
            "evidence review lost its exact ProductSnapshot authority",
        )
    document = {
        "schema_version": CANONICAL_SUPPLEMENT_EVIDENCE_REVIEW_SCHEMA_V1,
        "supplement_id": str(validated.id),
        "supplement_hash": validated.supplement_hash,
        "source_bindings_hash": validated.source_bindings_hash,
        "identity_evidence_bundle_hash": (bindings.identity_evidence_bundle.bundle_hash),
        "qualification_decision_id": str(decision.id),
        "qualification_decision_hash": decision.decision_hash,
        "study_id": str(study.id),
        "study_scope_hash": study.research_scope_hash,
        "legal_entity_id": str(decision.legal_entity_id),
        "legal_entity_identity_hash": decision.legal_entity.identity_hash,
        "product_snapshot_id": str(study.product_snapshot_id),
        "product_snapshot_hash": study.product_snapshot.content_hash,
        "product_promotion_assessment_id": str(study.product_promotion_assessment_id),
        "product_promotion_assessment_hash": (study.product_promotion_assessment.content_hash),
        "product_market_hypothesis_id": str(study.product_market_hypothesis_id),
        "product_market_hypothesis_hash": (study.product_market_hypothesis.content_hash),
        "product_family": family.value,
        "account_business_role": "MANUFACTURER",
        "procurement_relationship": "VERIFIED_EXTERNAL_BUYER",
        "account_type": "UNKNOWN",
        "application_technical_fit": "UNKNOWN",
        "exclusion_classification": "UNKNOWN",
        "account_region": region,
        "approved_claim_refs": list(product_truth.approved_claim_refs),
        "review_outcome": "EVIDENCE_REVIEW",
        "verified_fact_codes": [
            "ACCOUNT_BUSINESS_ROLE",
            "PROCUREMENT_RELATIONSHIP",
            "PRODUCT_FAMILY",
        ],
        "unknown_fact_codes": [
            "ACCOUNT_TYPE",
            "APPLICATION_TECHNICAL_FIT",
            "EXCLUSION",
        ],
        "disclosure_codes": [
            "ACCOUNT_TYPE_UNVERIFIED",
            "DRAWING_REVIEW_REQUIRED",
            "EXCLUSION_UNVERIFIED",
        ],
        "reason_codes": [
            "CANONICAL_ACCOUNT_TYPE_UNKNOWN",
            "CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN",
            "CANONICAL_EXCLUSION_UNKNOWN",
        ],
        "page_case_input": "CONTROLLED_PRIVATE_EVIDENCE_REVIEW",
        "qualification_grant": False,
        "buyer_signal_authorization": "NONE",
        "buyer_label_authorization": "NONE",
        "controlled_private_page_authorization": "NONE",
        "interaction_authorization": "NONE",
        "journey_authorization": "NONE",
        "delivery_authorization": "NONE",
        "public_access": False,
        "customer_side_effects": False,
        "valid_until": validated.valid_until.isoformat(),
    }
    return CanonicalSupplementEvidenceReviewProjectionV1.model_validate(
        {**document, "projection_hash": canonical_sha256(document)}
    )


def project_canonical_supplement_research_review(
    supplement: CanonicalAccountQualificationSupplement,
) -> CanonicalSupplementResearchReviewProjectionV1:
    """Project one fail-closed drawing-review page subject without granting it.

    This projection deliberately represents the one safe partial shape: the
    exact direct-account ledger is complete, five supplement classifications
    are VERIFIED_FACT, and application fit remains UNKNOWN.  It does not
    create a Case, page, Journey, Campaign, buyer label, or delivery authority.
    """

    validated = validate_canonical_account_supplement(
        supplement,
        expected_supplement_hash=supplement.supplement_hash,
    )
    bindings = _validated_bindings(validated)
    decision = validated.qualification_decision
    study = validated.study
    facts = bindings.facts
    exact_review_states = all(
        facts[code].state == CanonicalSupplementFactStateV1.VERIFIED_FACT
        for code in _FACT_CODES
        if code != "APPLICATION_TECHNICAL_FIT"
    ) and (facts["APPLICATION_TECHNICAL_FIT"].state == CanonicalSupplementFactStateV1.UNKNOWN)
    family, role, procurement, application, account_type, exclusion = _fact_values(bindings)
    exact_direct_review = (
        decision.qualification_level == QualificationLevel.VERIFIED_DIRECT_ACCOUNT
        and decision.recommendation == ShadowRecommendation.REVIEW
        and decision.buyer_signal_id is None
        and all(
            decision.predicate_outcomes[code] == PredicateOutcome.PASS
            for code in QualificationPredicate.values[:6]
        )
        and all(
            decision.predicate_outcomes[code] == PredicateOutcome.UNKNOWN
            for code in QualificationPredicate.values[6:]
        )
    )
    expected_types = _DIRECT_ACCOUNT_TYPES.get(family, frozenset())
    region = study.product_market_hypothesis.geographic_region
    mandate = study.mandate
    catalog_product_id = str(study.product_snapshot.catalog_product_id)
    exact_region_and_product_scope = (
        region == decision.legal_entity.jurisdiction
        and isinstance(mandate.allowed_regions, list)
        and bool(mandate.allowed_regions)
        and all(
            isinstance(value, str) and value and value == value.strip()
            for value in mandate.allowed_regions
        )
        and len(mandate.allowed_regions) == len(set(mandate.allowed_regions))
        and region in mandate.allowed_regions
        and isinstance(mandate.blocked_regions, list)
        and region not in mandate.blocked_regions
        and isinstance(mandate.excluded_product_ids, list)
        and catalog_product_id not in mandate.excluded_product_ids
        and (
            mandate.allowed_product_ids is None
            or (
                isinstance(mandate.allowed_product_ids, list)
                and catalog_product_id in mandate.allowed_product_ids
            )
        )
    )
    if (
        validated.status != CanonicalSupplementStatus.REVIEW
        or validated.reason_codes != ["CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN"]
        or not exact_review_states
        or not exact_direct_review
        or role != AccountBusinessRole.MANUFACTURER
        or procurement != ProcurementRelationship.VERIFIED_EXTERNAL_BUYER
        or application != ApplicationTechnicalFit.UNKNOWN
        or account_type not in expected_types
        or exclusion != ExclusionClassification.CLEAR
        or not exact_region_and_product_scope
    ):
        _fail(
            "CANONICAL_SUPPLEMENT_RESEARCH_REVIEW_NOT_SAFE",
            "research review requires exact direct-account proof and only application fit UNKNOWN",
        )
    product_truth = facts["PRODUCT_FAMILY"].product_truth
    if product_truth is None or product_truth != canonical_product_truth_binding(study):
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_MISMATCH",
            "research review lost its exact ProductSnapshot authority",
        )
    document = {
        "schema_version": CANONICAL_SUPPLEMENT_RESEARCH_REVIEW_SCHEMA_V1,
        "supplement_id": str(validated.id),
        "supplement_hash": validated.supplement_hash,
        "qualification_decision_id": str(decision.id),
        "qualification_decision_hash": decision.decision_hash,
        "study_id": str(study.id),
        "study_scope_hash": study.research_scope_hash,
        "legal_entity_id": str(decision.legal_entity_id),
        "legal_entity_identity_hash": decision.legal_entity.identity_hash,
        "product_snapshot_id": str(study.product_snapshot_id),
        "product_snapshot_hash": study.product_snapshot.content_hash,
        "product_promotion_assessment_id": str(study.product_promotion_assessment_id),
        "product_promotion_assessment_hash": (study.product_promotion_assessment.content_hash),
        "product_market_hypothesis_id": str(study.product_market_hypothesis_id),
        "product_market_hypothesis_hash": study.product_market_hypothesis.content_hash,
        "product_family": family.value,
        "account_type": account_type.value,
        "account_region": region,
        "approved_claim_refs": list(product_truth.approved_claim_refs),
        "six_gate_outcome": "REVIEW",
        "application_technical_fit": "UNKNOWN",
        "disclosure_code": "DRAWING_REVIEW_REQUIRED",
        "page_purpose": "RESEARCH_REVIEW",
        "qualification_grant": False,
        "active_buyer_signal_required": False,
        "buyer_signal_authorization": "NONE",
        "buyer_label_authorization": "NONE",
        "controlled_private_page_authorization": "NONE",
        "journey_authorization": "NONE",
        "delivery_authorization": "NONE",
        "public_access": False,
        "customer_side_effects": False,
        "valid_until": validated.valid_until.isoformat(),
        "reason_codes": [
            "CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN",
            "DRAWING_REVIEW_REQUIRED",
        ],
    }
    return CanonicalSupplementResearchReviewProjectionV1.model_validate(
        {
            **document,
            "projection_hash": canonical_sha256(document),
        }
    )


@dataclass(frozen=True, slots=True)
class CanonicalSupplementEvidenceProjectionV1:
    product_family_refs: tuple[str, ...]
    direct_procurement_refs: tuple[str, ...]
    application_fit_refs: tuple[str, ...]
    account_type_refs: tuple[str, ...]
    exclusion_refs: tuple[str, ...]
    evidence: tuple[EvidenceObjectInputV1, ...]


def _product_truth_evidence_input(
    *,
    supplement: CanonicalAccountQualificationSupplement,
    fact: CanonicalSupplementFactBindingV1,
) -> EvidenceObjectInputV1:
    product = supplement.product_snapshot
    assessment = supplement.product_promotion_assessment
    truth = fact.product_truth
    if truth is None or truth != canonical_product_truth_binding(supplement.study):
        _fail(
            "CANONICAL_SUPPLEMENT_PRODUCT_TRUTH_MISMATCH",
            "product-family truth binding changed before projection",
        )
    source_url = (
        f"{settings.GROWTH_CATALOG_API_BASE_URL.rstrip('/')}"
        f"/catalog/product-snapshots/{product.catalog_snapshot_id}"
    )
    return EvidenceObjectInputV1(
        evidence_ref=(
            f"canonical-account-supplement-product-truth:{supplement.id}:"
            f"PRODUCT_FAMILY:{product.id}"
        ),
        scope=EvidenceScope.PRODUCT_LINE,
        source_type="CATALOG_PRODUCT_SNAPSHOT",
        source_tier="STRICT_V2_READY",
        provider_name="showra-catalog",
        provider_version=product.contract_version,
        source_url=source_url,
        canonical_url=source_url,
        external_source_id=str(product.catalog_snapshot_id),
        fetched_at=product.created_at,
        published_at=product.catalog_created_at,
        observed_at=product.created_at,
        content_hash=product.content_hash,
        locator=f"product-snapshot:{product.id}",
        excerpt="",
        legal_basis="AUTHORIZED_COMMERCIAL",
        retention_policy="FROZEN_PRODUCT_SNAPSHOT_LIFETIME",
        language="",
        country="",
        subject_entity_ref=f"product-snapshot:{product.id}",
        predicate="canonical_account_supplement:PRODUCT_FAMILY",
        object_value={
            "approved_claim_refs": list(truth.approved_claim_refs),
            "assessment_evidence": [
                item.model_dump(mode="json") for item in truth.assessment_evidence
            ],
            "catalog_evidence": [item.model_dump(mode="json") for item in truth.catalog_evidence],
            "fact_state": fact.state.value,
            "fact_value": fact.value,
            "product_promotion_assessment_hash": assessment.content_hash,
            "product_promotion_assessment_ref": (f"product-promotion-assessment:{assessment.id}"),
            "product_snapshot_hash": product.content_hash,
            "product_snapshot_ref": f"product-snapshot:{product.id}",
            "source_bindings_hash": supplement.source_bindings_hash,
            "supplement_hash": supplement.supplement_hash,
            "supplement_ref": f"canonical-account-supplement:{supplement.id}",
        },
        epistemic_type=EpistemicType(fact.state.value),
        confidence=(1.0 if fact.state == CanonicalSupplementFactStateV1.VERIFIED_FACT else 0.75),
        valid_until=supplement.valid_until,
    )


def project_canonical_supplement_evidence(
    supplement: CanonicalAccountQualificationSupplement,
) -> CanonicalSupplementEvidenceProjectionV1:
    """Project each typed fact without changing its persisted epistemic state."""

    validated = validate_canonical_account_supplement(
        supplement,
        expected_supplement_hash=supplement.supplement_hash,
    )
    bindings = _validated_bindings(validated)
    decision = validated.qualification_decision
    snapshot_ids = {
        item.snapshot_id for fact in bindings.facts.values() for item in fact.evidence
    } | {
        item.evidence_snapshot.snapshot_id
        for fact in bindings.facts.values()
        for item in fact.related_evidence
    }
    snapshots = {
        item.id: item
        for item in SourceEvidenceSnapshot.objects.filter(id__in=snapshot_ids).order_by("id")
    }
    refs_by_fact: dict[str, list[str]] = {code: [] for code in _FACT_CODES}
    evidence_inputs: list[EvidenceObjectInputV1] = []
    for code in _FACT_CODES:
        fact = bindings.facts[code]
        if fact.state == CanonicalSupplementFactStateV1.UNKNOWN:
            continue
        if code == "PRODUCT_FAMILY":
            product_input = _product_truth_evidence_input(
                supplement=validated,
                fact=fact,
            )
            refs_by_fact[code].append(product_input.evidence_ref)
            evidence_inputs.append(product_input)
            continue
        for binding in fact.evidence:
            snapshot = snapshots.get(binding.snapshot_id)
            if snapshot is None or snapshot.snapshot_hash != binding.snapshot_hash:
                _fail(
                    "CANONICAL_SUPPLEMENT_FACT_EVIDENCE_MISSING",
                    "fact evidence disappeared or changed before projection",
                )
            evidence_ref = (
                f"canonical-account-supplement-evidence:{validated.id}:{code}:{snapshot.id}"
            )
            refs_by_fact[code].append(evidence_ref)
            evidence_inputs.append(
                EvidenceObjectInputV1(
                    evidence_ref=evidence_ref,
                    scope=_FACT_SCOPES[code],
                    source_type=snapshot.evidence_level,
                    source_tier=snapshot.evidence_level,
                    provider_name=snapshot.source_id,
                    provider_version=snapshot.source_policy_version,
                    source_url=snapshot.source_uri,
                    canonical_url=snapshot.source_uri,
                    external_source_id=snapshot.document_id,
                    fetched_at=snapshot.captured_at,
                    published_at=snapshot.published_at,
                    observed_at=snapshot.captured_at,
                    content_hash=snapshot.source_document_hash,
                    locator=snapshot.source_ref,
                    excerpt="",
                    legal_basis=snapshot.authorization_basis,
                    retention_policy="LIVE_CANONICAL_ACCOUNT_SUPPLEMENT_V1",
                    language="",
                    country=decision.legal_entity.jurisdiction,
                    subject_entity_ref=f"legal-entity:{decision.legal_entity_id}",
                    predicate=f"canonical_account_supplement:{code}",
                    object_value={
                        "fact_code": code,
                        "fact_state": fact.state.value,
                        "fact_value": fact.value,
                        "qualification_decision_hash": decision.decision_hash,
                        "source_bindings_hash": validated.source_bindings_hash,
                        "source_evidence_snapshot_hash": snapshot.snapshot_hash,
                        "source_evidence_snapshot_ref": (f"source-evidence-snapshot:{snapshot.id}"),
                        "supplement_hash": validated.supplement_hash,
                        "supplement_ref": f"canonical-account-supplement:{validated.id}",
                    },
                    epistemic_type=EpistemicType(fact.state.value),
                    confidence=(
                        1.0 if fact.state == CanonicalSupplementFactStateV1.VERIFIED_FACT else 0.75
                    ),
                    valid_until=min(
                        value
                        for value in (validated.valid_until, snapshot.expires_at)
                        if value is not None
                    ),
                )
            )
        for binding in fact.related_evidence:
            snapshot_binding = binding.evidence_snapshot
            snapshot = snapshots.get(snapshot_binding.snapshot_id)
            if snapshot is None or snapshot.snapshot_hash != snapshot_binding.snapshot_hash:
                _fail(
                    "CANONICAL_SUPPLEMENT_FACT_RELATED_EVIDENCE_MISSING",
                    "related fact evidence disappeared or changed before projection",
                )
            evidence_ref = (
                f"canonical-account-supplement-related-evidence:{validated.id}:"
                f"{code}:{binding.link_id}"
            )
            refs_by_fact[code].append(evidence_ref)
            evidence_inputs.append(
                EvidenceObjectInputV1(
                    evidence_ref=evidence_ref,
                    scope=_FACT_SCOPES[code],
                    source_type="RELATED_ENTITY_APPLICATION",
                    source_tier=snapshot.evidence_level,
                    provider_name=snapshot.source_id,
                    provider_version=snapshot.source_policy_version,
                    source_url=snapshot.source_uri,
                    canonical_url=snapshot.source_uri,
                    external_source_id=snapshot.document_id,
                    fetched_at=snapshot.captured_at,
                    published_at=snapshot.published_at,
                    observed_at=snapshot.captured_at,
                    content_hash=binding.application_hash,
                    locator=(f"qualification-related-entity-evidence-link:{binding.link_id}"),
                    excerpt="",
                    legal_basis=snapshot.authorization_basis,
                    retention_policy="LIVE_CANONICAL_ACCOUNT_SUPPLEMENT_V1",
                    language="",
                    country=decision.legal_entity.jurisdiction,
                    subject_entity_ref=f"legal-entity:{decision.legal_entity_id}",
                    predicate=f"canonical_account_supplement:{code}",
                    object_value={
                        "fact_code": code,
                        "fact_state": fact.state.value,
                        "fact_value": fact.value,
                        "qualification_decision_hash": decision.decision_hash,
                        "qualification_related_entity_evidence_link_hash": (
                            binding.application_hash
                        ),
                        "qualification_related_entity_evidence_link_ref": (
                            f"qualification-related-entity-evidence-link:{binding.link_id}"
                        ),
                        "related_target_discovery_attempt_ref": (
                            f"related-target-discovery-attempt:"
                            f"{binding.related_target_discovery_attempt_id}"
                        ),
                        "related_target_discovery_authority_hash": (
                            binding.related_target_discovery_authority_hash
                        ),
                        "related_target_discovery_lineage_hash": (
                            binding.related_target_discovery_lineage_hash
                        ),
                        "related_target_discovery_result_hash": (
                            binding.related_target_discovery_result_hash
                        ),
                        "source_bindings_hash": validated.source_bindings_hash,
                        "source_evidence_snapshot_hash": snapshot.snapshot_hash,
                        "source_evidence_snapshot_ref": (f"source-evidence-snapshot:{snapshot.id}"),
                        "supplement_hash": validated.supplement_hash,
                        "supplement_ref": (f"canonical-account-supplement:{validated.id}"),
                        "target_discovery_receipt_lineage_kind": (
                            binding.target_discovery_receipt_lineage_kind
                        ),
                    },
                    epistemic_type=EpistemicType(fact.state.value),
                    confidence=(
                        1.0 if fact.state == CanonicalSupplementFactStateV1.VERIFIED_FACT else 0.75
                    ),
                    valid_until=min(
                        value
                        for value in (validated.valid_until, snapshot.expires_at)
                        if value is not None
                    ),
                )
            )
    return CanonicalSupplementEvidenceProjectionV1(
        product_family_refs=tuple(refs_by_fact["PRODUCT_FAMILY"]),
        direct_procurement_refs=tuple(
            sorted(
                {
                    *refs_by_fact["ACCOUNT_BUSINESS_ROLE"],
                    *refs_by_fact["PROCUREMENT_RELATIONSHIP"],
                }
            )
        ),
        application_fit_refs=tuple(refs_by_fact["APPLICATION_TECHNICAL_FIT"]),
        account_type_refs=tuple(refs_by_fact["ACCOUNT_TYPE"]),
        exclusion_refs=tuple(refs_by_fact["EXCLUSION"]),
        evidence=tuple(evidence_inputs),
    )


__all__ = [
    "CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V1",
    "CANONICAL_ACCOUNT_SUPPLEMENT_BINDINGS_SCHEMA_V2",
    "CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1",
    "CANONICAL_IDENTITY_EVIDENCE_BUNDLE_SCHEMA_V1",
    "CANONICAL_SUPPLEMENT_EVIDENCE_REVIEW_SCHEMA_V1",
    "CANONICAL_SUPPLEMENT_RESEARCH_REVIEW_SCHEMA_V1",
    "CanonicalAccountSupplementError",
    "CanonicalAccountSupplementSourceBindingsV1",
    "CanonicalAccountSupplementSourceBindingsV2",
    "CanonicalCatalogEvidenceBindingV1",
    "CanonicalEvidenceSnapshotBindingV1",
    "CanonicalIdentityEvidenceBundleV1",
    "CanonicalIssuerProfileEvidenceBindingV1",
    "CanonicalPredicateBindingV1",
    "CanonicalProductTruthBindingV1",
    "CanonicalRelatedEntityEvidenceBindingV1",
    "CanonicalRegistryExactEvidenceBindingV1",
    "CanonicalSupplementEvidenceReviewProjectionV1",
    "CanonicalSupplementEvidenceProjectionV1",
    "CanonicalSupplementFactBindingV1",
    "CanonicalSupplementFactSourceV1",
    "CanonicalSupplementFactStateV1",
    "CanonicalSupplementResearchReviewProjectionV1",
    "build_canonical_research_review_source_bindings",
    "canonical_account_supplement_source_bindings_hash",
    "canonical_product_truth_binding",
    "materialize_canonical_account_supplement",
    "project_canonical_supplement_evidence",
    "project_canonical_supplement_evidence_review",
    "project_canonical_supplement_research_review",
    "validate_canonical_account_supplement",
]
