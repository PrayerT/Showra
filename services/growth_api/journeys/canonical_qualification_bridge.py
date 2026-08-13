"""Fail-closed bridge from LIVE canonical qualification to standard Journey gates.

The market-research qualification ledger answers eight source-verification
questions.  It does not answer the six account-admission gates.  In
particular, a ``CANARY_CANDIDATE`` is not proof of account-level application
fit, canonical account type, or exclusion clearance.

This module keeps those boundaries explicit:

* :func:`project_canonical_qualification_to_account_decision` is pure and
  downgrades every non-verified fact to ``UNKNOWN`` before invoking the
  canonical six-gate evaluator.
* :func:`apply_canonical_qualification_to_standard_journey` revalidates the
  persisted LIVE qualification/application/evidence lineage and the separate
  immutable account-supplement ledger before using the standard Journey
  writer.  Missing or stale supplements remain ``REVIEW``; only exact facts
  can produce an ``ELIGIBLE`` Journey.

There is no Provider, model, Temporal, page, channel, or delivery call here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator, model_validator

from experiments.models import AutopilotCampaign
from market_research.models import (
    LegalEntityIdentity,
    LegalEntityOperatingStatus,
    LiveShadowLineageState,
    PredicateOutcome,
    QualificationPredicate,
    SearchRun,
    SearchRunStatus,
    ShadowQualificationDecision,
)
from market_research.services import (
    MarketResearchQualificationError,
    MarketResearchScopeError,
    validate_source_verification_application_for_decision,
)
from providers.contracts import canonical_sha256
from teams.models import ExecutionMode

from .account_decisions import (
    AccountBusinessRole,
    AccountDecisionStatus,
    AccountMatchScoreSignalsV1,
    AccountResearchDecisionV1,
    AccountResearchEvidenceV1,
    AccountResearchInputV1,
    ApplicationTechnicalFit,
    CanonicalAccountType,
    EntityIdentityStatus,
    ExclusionClassification,
    ProcurementRelationship,
    ProductFamily,
    evaluate_account_research,
)
from .canonical_account_supplements import (
    CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1,
    CanonicalAccountSupplementError,
    project_canonical_supplement_evidence,
    validate_canonical_account_supplement,
)
from .contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from .models import (
    CanonicalAccountQualificationSupplement,
    EpistemicType,
    EvidenceScope,
)
from .services import (
    JourneyCreationResult,
    _assert_campaign_fence,
    create_prospect_journey_from_decision,
)

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]
ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
_PUBLIC_OR_AUTHORIZED = frozenset({"PUBLIC_CORPORATE", "AUTHORIZED_COMMERCIAL"})


class CanonicalQualificationBridgeError(ValueError):
    """Fail-closed bridge error with a stable machine reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise CanonicalQualificationBridgeError(reason_code, message)


class _StrictBridgeDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class CanonicalVerificationStateV1(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    UNKNOWN = "UNKNOWN"


class CanonicalShadowPredicateCodeV1(StrEnum):
    LEGAL_ENTITY_STATUS = "LEGAL_ENTITY_STATUS"
    REGISTRATION_IDENTITY = "REGISTRATION_IDENTITY"
    OFFICIAL_DOMAIN_OWNERSHIP = "OFFICIAL_DOMAIN_OWNERSHIP"
    DIRECT_ACCOUNT_ROLE = "DIRECT_ACCOUNT_ROLE"
    ONE_HOP_DOWNSTREAM = "ONE_HOP_DOWNSTREAM"
    MAKE_OR_BUY = "MAKE_OR_BUY"
    ACTIVE_BUYER_SIGNAL = "ACTIVE_BUYER_SIGNAL"
    SIGNAL_FRESHNESS = "SIGNAL_FRESHNESS"


class CanonicalShadowPredicateOutcomeV1(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


def _canonical_refs(values: tuple[str, ...], *, field_name: str) -> tuple[str, ...]:
    if any(not value or value != value.strip() for value in values):
        raise ValueError(f"{field_name} must contain canonical non-empty refs")
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} must contain unique refs")
    return tuple(sorted(values))


class CanonicalShadowPredicateV1(_StrictBridgeDTO):
    predicate: CanonicalShadowPredicateCodeV1
    outcome: CanonicalShadowPredicateOutcomeV1
    evidence_refs: tuple[NonEmptyText, ...] = Field(default=(), max_length=16)

    @field_validator("evidence_refs")
    @classmethod
    def canonical_evidence_refs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _canonical_refs(values, field_name="evidence_refs")

    @model_validator(mode="after")
    def pass_requires_evidence(self) -> CanonicalShadowPredicateV1:
        if self.outcome == CanonicalShadowPredicateOutcomeV1.PASS and not self.evidence_refs:
            raise ValueError("PASS shadow predicates require canonical evidence refs")
        return self


class CanonicalFactEvidenceV1(_StrictBridgeDTO):
    """Verification state for one typed fact plus its non-authoritative refs.

    UNKNOWN/UNVERIFIED facts may retain source refs for review, but the pure
    projector never lets their caller-supplied value become a gate PASS.
    """

    state: CanonicalVerificationStateV1
    evidence_refs: tuple[NonEmptyText, ...] = Field(default=(), max_length=16)

    @field_validator("evidence_refs")
    @classmethod
    def canonical_evidence_refs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _canonical_refs(values, field_name="evidence_refs")

    @model_validator(mode="after")
    def verified_requires_evidence(self) -> CanonicalFactEvidenceV1:
        if self.state == CanonicalVerificationStateV1.VERIFIED and not self.evidence_refs:
            raise ValueError("VERIFIED facts require canonical evidence refs")
        return self


class CanonicalAccountFactEvidenceV1(_StrictBridgeDTO):
    entity_identity: CanonicalFactEvidenceV1
    product_family: CanonicalFactEvidenceV1
    direct_procurement_chain: CanonicalFactEvidenceV1
    application_technical_fit: CanonicalFactEvidenceV1
    region: CanonicalFactEvidenceV1
    account_type: CanonicalFactEvidenceV1
    exclusion: CanonicalFactEvidenceV1
    mandate_scope: CanonicalFactEvidenceV1

    @model_validator(mode="after")
    def mandate_must_be_verified(self) -> CanonicalAccountFactEvidenceV1:
        if self.mandate_scope.state != CanonicalVerificationStateV1.VERIFIED:
            raise ValueError("mandate_scope must be VERIFIED")
        return self


class CanonicalQualificationProjectionV1(_StrictBridgeDTO):
    """Typed input to the pure eight-predicate -> six-gate projector."""

    schema_version: Literal["showra.growth.canonical-qualification-projection.v1"] = (
        "showra.growth.canonical-qualification-projection.v1"
    )
    qualification_decision_ref: NonEmptyText
    qualification_decision_hash: ContentHash
    source_verification_state: CanonicalVerificationStateV1
    shadow_predicates: tuple[CanonicalShadowPredicateV1, ...] = Field(
        min_length=8,
        max_length=8,
    )
    account_ref: NonEmptyText
    product_market_hypothesis_ref: NonEmptyText
    product_family: ProductFamily
    entity_identity_status: EntityIdentityStatus
    account_business_role: AccountBusinessRole
    procurement_relationship: ProcurementRelationship
    application_technical_fit: ApplicationTechnicalFit
    account_region: NonEmptyText | None
    allowed_regions: tuple[NonEmptyText, ...] = Field(min_length=1)
    blocked_regions: tuple[NonEmptyText, ...] = ()
    account_type: CanonicalAccountType
    allowed_account_types: tuple[CanonicalAccountType, ...] = Field(min_length=1)
    exclusion_classification: ExclusionClassification
    fact_evidence: CanonicalAccountFactEvidenceV1
    score_signals: AccountMatchScoreSignalsV1

    @field_validator("allowed_regions", "blocked_regions")
    @classmethod
    def canonical_regions(cls, values: tuple[str, ...], info) -> tuple[str, ...]:
        return _canonical_refs(values, field_name=info.field_name)

    @field_validator("allowed_account_types")
    @classmethod
    def canonical_account_types(
        cls,
        values: tuple[CanonicalAccountType, ...],
    ) -> tuple[CanonicalAccountType, ...]:
        if CanonicalAccountType.UNKNOWN in values:
            raise ValueError("allowed_account_types cannot contain UNKNOWN")
        if len(values) != len(set(values)):
            raise ValueError("allowed_account_types must contain unique values")
        return tuple(sorted(values, key=str))

    @model_validator(mode="after")
    def exact_shadow_shape_and_scope(self) -> CanonicalQualificationProjectionV1:
        expected = tuple(CanonicalShadowPredicateCodeV1)
        actual = tuple(item.predicate for item in self.shadow_predicates)
        if actual != expected:
            raise ValueError("shadow_predicates must contain the exact ordered eight-predicate set")
        if set(self.allowed_regions) & set(self.blocked_regions):
            raise ValueError("allowed_regions and blocked_regions cannot overlap")
        return self


def _verified(
    evidence: CanonicalFactEvidenceV1,
) -> bool:
    return evidence.state == CanonicalVerificationStateV1.VERIFIED


def project_canonical_qualification_to_account_decision(
    projection: CanonicalQualificationProjectionV1,
) -> AccountResearchDecisionV1:
    """Project canonical facts into the existing exact-six-gate evaluator.

    The eight Shadow predicates only admit the projection boundary.  They do
    not substitute for any of the six classifications.  Each classification
    is independently downgraded to UNKNOWN unless its own fact state is
    VERIFIED.
    """

    if projection.source_verification_state != CanonicalVerificationStateV1.VERIFIED:
        _fail(
            "CANONICAL_SOURCE_VERIFICATION_NOT_VERIFIED",
            "the qualification application has not been independently revalidated",
        )
    if any(
        item.outcome != CanonicalShadowPredicateOutcomeV1.PASS
        for item in projection.shadow_predicates
    ):
        _fail(
            "CANONICAL_QUALIFICATION_NOT_CANARY",
            "all exact eight canonical qualification predicates must PASS",
        )

    facts = projection.fact_evidence
    research_input = AccountResearchInputV1(
        account_ref=projection.account_ref,
        product_market_hypothesis_ref=projection.product_market_hypothesis_ref,
        product_family=(
            projection.product_family if _verified(facts.product_family) else ProductFamily.UNKNOWN
        ),
        entity_identity_status=(
            projection.entity_identity_status
            if _verified(facts.entity_identity)
            else EntityIdentityStatus.UNKNOWN
        ),
        account_business_role=(
            projection.account_business_role
            if _verified(facts.direct_procurement_chain)
            else AccountBusinessRole.UNKNOWN
        ),
        procurement_relationship=(
            projection.procurement_relationship
            if _verified(facts.direct_procurement_chain)
            else ProcurementRelationship.UNKNOWN
        ),
        application_technical_fit=(
            projection.application_technical_fit
            if _verified(facts.application_technical_fit)
            else ApplicationTechnicalFit.UNKNOWN
        ),
        account_region=projection.account_region if _verified(facts.region) else None,
        allowed_regions=projection.allowed_regions,
        blocked_regions=projection.blocked_regions,
        account_type=(
            projection.account_type
            if _verified(facts.account_type)
            else CanonicalAccountType.UNKNOWN
        ),
        allowed_account_types=projection.allowed_account_types,
        exclusion_classification=(
            projection.exclusion_classification
            if _verified(facts.exclusion)
            else ExclusionClassification.UNKNOWN
        ),
        evidence=AccountResearchEvidenceV1(
            entity_identity=facts.entity_identity.evidence_refs,
            product_family=facts.product_family.evidence_refs,
            direct_procurement_chain=facts.direct_procurement_chain.evidence_refs,
            application_technical_fit=facts.application_technical_fit.evidence_refs,
            region=facts.region.evidence_refs,
            account_type=facts.account_type.evidence_refs,
            exclusion=facts.exclusion.evidence_refs,
            mandate_scope=facts.mandate_scope.evidence_refs,
        ),
        score_signals=projection.score_signals,
    )
    return evaluate_account_research(research_input)


_MANDATE_ACCOUNT_TYPE_MAP = {
    "POWERTOOLOEM": CanonicalAccountType.POWER_TOOL_OEM,
    "电动工具OEM": CanonicalAccountType.POWER_TOOL_OEM,
    "电动工具整机厂": CanonicalAccountType.POWER_TOOL_OEM,
    "HYDRAULICEQUIPMENTOEM": CanonicalAccountType.HYDRAULIC_EQUIPMENT_OEM,
    "液压设备OEM": CanonicalAccountType.HYDRAULIC_EQUIPMENT_OEM,
    "INDUSTRIALEQUIPMENTOEM": CanonicalAccountType.INDUSTRIAL_EQUIPMENT_OEM,
    "工业设备OEM": CanonicalAccountType.INDUSTRIAL_EQUIPMENT_OEM,
    "POWDERMETALLURGYCOMPONENTMAKER": CanonicalAccountType.POWDER_METALLURGY_COMPONENT_MAKER,
    "POWDERMETALLURGYPARTSOEM": CanonicalAccountType.POWDER_METALLURGY_COMPONENT_MAKER,
    "粉末冶金零部件厂": CanonicalAccountType.POWDER_METALLURGY_COMPONENT_MAKER,
}


def _normalized_account_type_label(value: str) -> str:
    return "".join(character for character in value.upper() if character.isalnum())


def _allowed_account_types(values: object) -> tuple[CanonicalAccountType, ...]:
    if not isinstance(values, list) or not values:
        _fail(
            "CANONICAL_MANDATE_ACCOUNT_TYPES_INVALID",
            "the pinned Mandate must contain canonical allowed account types",
        )
    mapped: list[CanonicalAccountType] = []
    for value in values:
        if not isinstance(value, str) or not value or value != value.strip():
            _fail(
                "CANONICAL_MANDATE_ACCOUNT_TYPES_INVALID",
                "the pinned Mandate account-type scope is not canonical",
            )
        account_type = _MANDATE_ACCOUNT_TYPE_MAP.get(_normalized_account_type_label(value))
        if account_type is None:
            _fail(
                "CANONICAL_MANDATE_ACCOUNT_TYPE_UNMAPPED",
                "the pinned Mandate contains an unsupported account-type label",
            )
        mapped.append(account_type)
    return tuple(sorted(set(mapped), key=str))


def _canonical_regions(values: object, *, field_name: str, allow_empty: bool) -> tuple[str, ...]:
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not value or value != value.strip() for value in values
    ):
        _fail(
            "CANONICAL_MANDATE_REGION_SCOPE_INVALID",
            f"the pinned Mandate {field_name} scope is not canonical",
        )
    if not allow_empty and not values:
        _fail(
            "CANONICAL_MANDATE_REGION_SCOPE_INVALID",
            f"the pinned Mandate {field_name} scope is empty",
        )
    if len(values) != len(set(values)):
        _fail(
            "CANONICAL_MANDATE_REGION_SCOPE_INVALID",
            f"the pinned Mandate {field_name} scope contains duplicates",
        )
    return tuple(sorted(values))


_PREDICATE_SCOPE = {
    QualificationPredicate.LEGAL_ENTITY_STATUS: EvidenceScope.ENTITY_IDENTITY,
    QualificationPredicate.REGISTRATION_IDENTITY: EvidenceScope.ENTITY_IDENTITY,
    QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP: EvidenceScope.ENTITY_IDENTITY,
    QualificationPredicate.DIRECT_ACCOUNT_ROLE: EvidenceScope.DIRECT_CHAIN,
    QualificationPredicate.ONE_HOP_DOWNSTREAM: EvidenceScope.DIRECT_CHAIN,
    QualificationPredicate.MAKE_OR_BUY: EvidenceScope.MAKE_BUY,
    QualificationPredicate.ACTIVE_BUYER_SIGNAL: EvidenceScope.DEMAND,
    QualificationPredicate.SIGNAL_FRESHNESS: EvidenceScope.DEMAND,
}

_SOURCE_VERIFIER_INFERENCE_PREDICATES = frozenset(
    {
        QualificationPredicate.OFFICIAL_DOMAIN_OWNERSHIP,
        QualificationPredicate.DIRECT_ACCOUNT_ROLE,
        QualificationPredicate.ONE_HOP_DOWNSTREAM,
        QualificationPredicate.MAKE_OR_BUY,
    }
)


def _qualification_evidence_input(*, decision, entity, link) -> EvidenceObjectInputV1:
    snapshot = link.evidence_snapshot
    predicate = QualificationPredicate(link.predicate_code)
    evidence_ref = f"canonical-qualification-evidence:{decision.id}:{predicate}:{snapshot.id}"
    return EvidenceObjectInputV1(
        evidence_ref=evidence_ref,
        scope=_PREDICATE_SCOPE[predicate],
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
        retention_policy="LIVE_CANONICAL_QUALIFICATION_V1",
        language="",
        country=entity.jurisdiction,
        subject_entity_ref=f"legal-entity:{entity.id}",
        predicate=predicate,
        object_value={
            "qualification_decision_ref": f"shadow-qualification-decision:{decision.id}",
            "qualification_decision_hash": decision.decision_hash,
            "source_evidence_snapshot_ref": f"source-evidence-snapshot:{snapshot.id}",
            "source_evidence_snapshot_hash": snapshot.snapshot_hash,
            "predicate_outcome": PredicateOutcome.PASS,
        },
        epistemic_type=(
            EpistemicType.SUPPORTED_INFERENCE
            if predicate in _SOURCE_VERIFIER_INFERENCE_PREDICATES
            else EpistemicType.VERIFIED_FACT
        ),
        confidence=1.0,
        valid_until=snapshot.expires_at,
    )


def _mandate_evidence_input(campaign: AutopilotCampaign) -> EvidenceObjectInputV1:
    mandate = campaign.mandate
    document = {
        "allowed_account_types": mandate.allowed_account_types,
        "allowed_regions": mandate.allowed_regions,
        "blocked_industries": mandate.blocked_industries,
        "blocked_regions": mandate.blocked_regions,
        "mandate_id": str(mandate.id),
        "mandate_version": mandate.version,
    }
    return EvidenceObjectInputV1(
        evidence_ref=f"growth-mandate:{mandate.id}:v{mandate.version}",
        scope=EvidenceScope.DIRECT_CHAIN,
        source_type="GROWTH_MANDATE",
        source_tier="CONTROL_PLANE",
        provider_name="showra-growth-control-plane",
        provider_version="growth-mandate-v1",
        source_url=f"https://growth.showra.internal/mandates/{mandate.id}",
        canonical_url=f"https://growth.showra.internal/mandates/{mandate.id}",
        external_source_id=str(mandate.id),
        fetched_at=mandate.updated_at,
        observed_at=mandate.updated_at,
        content_hash=canonical_sha256(document),
        locator=f"mandate:{mandate.id}:v{mandate.version}",
        excerpt="",
        legal_basis="INTERNAL_CONTROL_PLANE",
        retention_policy="MANDATE_LIFETIME",
        subject_entity_ref=f"growth-mandate:{mandate.id}",
        predicate="mandate_account_scope",
        object_value=document,
        epistemic_type=EpistemicType.VERIFIED_FACT,
        confidence=1.0,
        valid_until=mandate.expires_at,
    )


def _ordered_refs(values: list[str]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


def _verified_official_website(value: str | None) -> str:
    """Return one absolute HTTPS representation of the verified domain or empty."""

    if not value or value != value.strip() or any(character.isspace() for character in value):
        return ""
    candidate = value if "://" in value else f"https://{value}"
    parsed = urlsplit(candidate)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return ""
    return urlunsplit(("https", parsed.netloc, parsed.path or "/", "", ""))


@dataclass(frozen=True, slots=True)
class CanonicalQualificationStandardPreviewV1:
    """Read-only materialization plan shared by the trigger and writer."""

    projection: CanonicalQualificationProjectionV1
    decision: AccountResearchDecisionV1
    account: JourneyAccountInputV1
    evidence: tuple[EvidenceObjectInputV1, ...]
    supplement_id: UUID | None = None
    supplement_hash: str | None = None

    @property
    def status(self) -> AccountDecisionStatus:
        return self.decision.status


@transaction.atomic
def preview_canonical_qualification_standard_decision(
    *,
    organization_id: UUID | str,
    campaign_id: UUID | str,
    search_run_id: UUID | str,
    legal_entity_id: UUID | str,
    expected_decision_id: UUID | str | None = None,
    expected_decision_hash: str | None = None,
    expected_supplement_id: UUID | str | None = None,
    expected_supplement_hash: str | None = None,
) -> CanonicalQualificationStandardPreviewV1:
    """Build a standard exact-six plan without writing any Journey records.

    The supplement is selected only from the immutable deterministic ledger;
    callers cannot supply classifications or evidence.  Missing supplements
    leave their facts UNKNOWN.  If an expected supplement binding is supplied,
    both id and hash must match before any Journey write can occur.
    """

    if (expected_decision_id is None) != (expected_decision_hash is None):
        _fail(
            "CANONICAL_EXPECTED_DECISION_BINDING_INCOMPLETE",
            "expected decision id and hash must be supplied together",
        )
    expected_decision_uuid: UUID | None = None
    if expected_decision_id is not None:
        try:
            expected_decision_uuid = UUID(str(expected_decision_id))
        except (TypeError, ValueError) as error:
            raise CanonicalQualificationBridgeError(
                "CANONICAL_EXPECTED_DECISION_ID_INVALID",
                "expected decision id must be a UUID",
            ) from error
        if not isinstance(expected_decision_hash, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}",
            expected_decision_hash,
        ):
            _fail(
                "CANONICAL_EXPECTED_DECISION_HASH_INVALID",
                "expected decision hash must be canonical sha256",
            )

    if (expected_supplement_id is None) != (expected_supplement_hash is None):
        _fail(
            "CANONICAL_EXPECTED_SUPPLEMENT_BINDING_INCOMPLETE",
            "expected supplement id and hash must be supplied together",
        )
    expected_supplement_uuid: UUID | None = None
    if expected_supplement_id is not None:
        try:
            expected_supplement_uuid = UUID(str(expected_supplement_id))
        except (TypeError, ValueError) as error:
            raise CanonicalQualificationBridgeError(
                "CANONICAL_EXPECTED_SUPPLEMENT_ID_INVALID",
                "expected supplement id must be a UUID",
            ) from error
        if not isinstance(expected_supplement_hash, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}",
            expected_supplement_hash,
        ):
            _fail(
                "CANONICAL_EXPECTED_SUPPLEMENT_HASH_INVALID",
                "expected supplement hash must be canonical sha256",
            )

    try:
        campaign = (
            AutopilotCampaign.objects.select_for_update(
                of=("self", "team", "mandate", "hypothesis", "runtime_binding")
            )
            .select_related(
                "team",
                "mandate",
                "hypothesis",
                "product_snapshot",
                "runtime_binding",
                "experiment",
                "growth_program",
            )
            .get(id=campaign_id, organization_id=organization_id)
        )
    except AutopilotCampaign.DoesNotExist:
        _fail("CANONICAL_BRIDGE_CAMPAIGN_NOT_FOUND", "Campaign was not found")
    _assert_campaign_fence(campaign)

    try:
        run = (
            SearchRun.objects.select_for_update(of=("self", "study"))
            .select_related(
                "study",
                "study__mandate",
                "study__portfolio_snapshot",
                "study__product_market_hypothesis",
                "study__product_promotion_assessment",
                "study__product_snapshot",
                "study__runtime_binding",
                "study__search_provider_binding",
            )
            .get(id=search_run_id, organization_id=organization_id)
        )
    except SearchRun.DoesNotExist:
        _fail("CANONICAL_BRIDGE_SEARCH_RUN_NOT_FOUND", "Search run was not found")
    if (
        run.execution_mode != ExecutionMode.LIVE
        or run.simulation
        or run.status != SearchRunStatus.COMPLETED
        or run.completed_at is None
    ):
        _fail(
            "CANONICAL_BRIDGE_RUN_NOT_COMPLETED",
            "the bridge requires one completed non-simulation LIVE search run",
        )

    try:
        entity = LegalEntityIdentity.objects.select_for_update().get(
            id=legal_entity_id,
            organization_id=organization_id,
        )
    except LegalEntityIdentity.DoesNotExist:
        _fail("CANONICAL_BRIDGE_ENTITY_NOT_FOUND", "Legal entity was not found")
    if not run.candidate_observations.filter(resolved_identity=entity).exists():
        _fail(
            "CANONICAL_BRIDGE_ENTITY_OUTSIDE_RUN",
            "the legal entity is not resolved inside the search run",
        )

    study = run.study
    now = timezone.now()
    if (
        campaign.execution_mode != ExecutionMode.LIVE
        or campaign.simulation
        or study.lineage_state != LiveShadowLineageState.BOUND
        or campaign.mandate_id != study.mandate_id
        or campaign.mandate_version != study.mandate_version
        or campaign.hypothesis_id != study.product_market_hypothesis_id
        or campaign.product_snapshot_id != study.product_snapshot_id
        or campaign.runtime_binding_id != study.runtime_binding_id
        or campaign.activation_epoch != study.runtime_activation_epoch
        or campaign.binding_generation != study.runtime_generation
        or study.runtime_binding.activation_epoch != study.runtime_activation_epoch
        or study.runtime_binding.generation != study.runtime_generation
        or study.product_snapshot.content_hash != study.product_snapshot_hash
        or now < study.admitted_at
        or now >= study.expires_at
    ):
        _fail(
            "CANONICAL_BRIDGE_CAMPAIGN_LINEAGE_MISMATCH",
            "Campaign and canonical qualification do not share one current LIVE lineage",
        )

    decision = (
        ShadowQualificationDecision.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            search_run=run,
            legal_entity=entity,
        )
        .order_by("-decision_version", "-created_at", "-id")
        .first()
    )
    if decision is None:
        _fail(
            "CANONICAL_QUALIFICATION_DECISION_REQUIRED",
            "no canonical qualification decision exists for this entity",
        )
    if expected_decision_uuid is not None and (
        decision.id != expected_decision_uuid or decision.decision_hash != expected_decision_hash
    ):
        _fail(
            "CANONICAL_EXPECTED_DECISION_MISMATCH",
            "the latest canonical decision does not match the coordinator fence",
        )
    expected_shadow_codes = set(QualificationPredicate.values)
    if (
        decision.recommendation != "CANARY_CANDIDATE"
        or decision.qualification_level != "ACTIVE_BUYER_SIGNAL"
        or not decision.shadow_only
        or decision.customer_side_effects
        or set(decision.predicate_outcomes) != expected_shadow_codes
        or any(outcome != PredicateOutcome.PASS for outcome in decision.predicate_outcomes.values())
    ):
        _fail(
            "CANONICAL_QUALIFICATION_NOT_CANARY",
            "only an exact eight-PASS canonical CANARY decision reaches Journey review",
        )
    try:
        validate_source_verification_application_for_decision(decision=decision)
    except (MarketResearchQualificationError, MarketResearchScopeError) as exc:
        raise CanonicalQualificationBridgeError(
            "CANONICAL_SOURCE_VERIFICATION_APPLICATION_INVALID",
            "the SourceVerifier application or its evidence lineage is invalid",
        ) from exc

    links = list(
        decision.evidence_links.select_related("evidence_snapshot__candidate_observation").order_by(
            "predicate_code", "evidence_snapshot_id"
        )
    )
    links_by_predicate = {code: [] for code in QualificationPredicate.values}
    for link in links:
        snapshot = link.evidence_snapshot
        if (
            link.predicate_code not in links_by_predicate
            or not snapshot.fetch_receipt_verified
            or snapshot.personal_data_present
            or snapshot.authorization_basis not in _PUBLIC_OR_AUTHORIZED
            or snapshot.captured_at > now
            or (snapshot.expires_at is not None and snapshot.expires_at <= now)
            or snapshot.candidate_observation.resolved_identity_id != entity.id
        ):
            _fail(
                "CANONICAL_QUALIFICATION_EVIDENCE_INVALID",
                "qualification evidence is missing, stale, or outside the legal entity",
            )
        links_by_predicate[link.predicate_code].append(link)
    if any(not values for values in links_by_predicate.values()):
        _fail(
            "CANONICAL_QUALIFICATION_EVIDENCE_INCOMPLETE",
            "every PASS shadow predicate requires canonical evidence",
        )

    evidence_inputs = tuple(
        _qualification_evidence_input(decision=decision, entity=entity, link=link) for link in links
    )
    evidence_ref_by_predicate = {
        code: _ordered_refs(
            [
                f"canonical-qualification-evidence:{decision.id}:{code}:{link.evidence_snapshot_id}"
                for link in predicate_links
            ]
        )
        for code, predicate_links in links_by_predicate.items()
    }
    mandate_evidence = _mandate_evidence_input(campaign)

    supplement = (
        CanonicalAccountQualificationSupplement.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            qualification_decision=decision,
            study=study,
            rule_version=CANONICAL_ACCOUNT_SUPPLEMENT_RULE_V1,
        )
        .order_by("-supplement_version", "-created_at", "-id")
        .first()
    )
    if expected_supplement_uuid is not None and (
        supplement is None
        or supplement.id != expected_supplement_uuid
        or supplement.supplement_hash != expected_supplement_hash
    ):
        _fail(
            "CANONICAL_EXPECTED_SUPPLEMENT_MISMATCH",
            "the deterministic supplement does not match the coordinator fence",
        )
    supplement_evidence = None
    if supplement is not None:
        try:
            supplement = validate_canonical_account_supplement(
                supplement,
                expected_supplement_hash=supplement.supplement_hash,
            )
            supplement_evidence = project_canonical_supplement_evidence(supplement)
        except CanonicalAccountSupplementError as exc:
            raise CanonicalQualificationBridgeError(
                exc.reason_code,
                "the canonical account supplement is invalid or stale",
            ) from exc

    identity_refs = _ordered_refs(
        [
            *evidence_ref_by_predicate[QualificationPredicate.LEGAL_ENTITY_STATUS],
            *evidence_ref_by_predicate[QualificationPredicate.REGISTRATION_IDENTITY],
        ]
    )
    direct_review_refs = _ordered_refs(
        [
            *evidence_ref_by_predicate[QualificationPredicate.DIRECT_ACCOUNT_ROLE],
            *evidence_ref_by_predicate[QualificationPredicate.ONE_HOP_DOWNSTREAM],
            *evidence_ref_by_predicate[QualificationPredicate.MAKE_OR_BUY],
        ]
    )
    if supplement_evidence is not None:
        fact_states = {
            code: value["state"] for code, value in supplement.source_bindings["facts"].items()
        }

        def supplement_state(code: str) -> CanonicalVerificationStateV1:
            return {
                EpistemicType.VERIFIED_FACT: CanonicalVerificationStateV1.VERIFIED,
                EpistemicType.SUPPORTED_INFERENCE: CanonicalVerificationStateV1.UNVERIFIED,
                EpistemicType.UNKNOWN: CanonicalVerificationStateV1.UNKNOWN,
            }[fact_states[code]]

        product_family = ProductFamily(supplement.product_family)
        account_business_role = AccountBusinessRole(supplement.account_business_role)
        procurement_relationship = ProcurementRelationship(supplement.procurement_relationship)
        application_technical_fit = ApplicationTechnicalFit(supplement.application_technical_fit)
        canonical_account_type = CanonicalAccountType(supplement.account_type)
        exclusion_classification = ExclusionClassification(supplement.exclusion_classification)
        product_family_fact = CanonicalFactEvidenceV1(
            state=supplement_state("PRODUCT_FAMILY"),
            evidence_refs=supplement_evidence.product_family_refs,
        )
        direct_chain_fact = CanonicalFactEvidenceV1(
            state=(
                CanonicalVerificationStateV1.VERIFIED
                if supplement_state("ACCOUNT_BUSINESS_ROLE")
                == CanonicalVerificationStateV1.VERIFIED
                and supplement_state("PROCUREMENT_RELATIONSHIP")
                == CanonicalVerificationStateV1.VERIFIED
                else CanonicalVerificationStateV1.UNVERIFIED
                if supplement_state("ACCOUNT_BUSINESS_ROLE")
                == CanonicalVerificationStateV1.UNVERIFIED
                or supplement_state("PROCUREMENT_RELATIONSHIP")
                == CanonicalVerificationStateV1.UNVERIFIED
                else CanonicalVerificationStateV1.UNKNOWN
            ),
            evidence_refs=supplement_evidence.direct_procurement_refs,
        )
        application_fit_fact = CanonicalFactEvidenceV1(
            state=supplement_state("APPLICATION_TECHNICAL_FIT"),
            evidence_refs=supplement_evidence.application_fit_refs,
        )
        account_type_fact = CanonicalFactEvidenceV1(
            state=supplement_state("ACCOUNT_TYPE"),
            evidence_refs=supplement_evidence.account_type_refs,
        )
        exclusion_fact = CanonicalFactEvidenceV1(
            state=supplement_state("EXCLUSION"),
            evidence_refs=supplement_evidence.exclusion_refs,
        )
    else:
        product_family = ProductFamily.UNKNOWN
        account_business_role = AccountBusinessRole.UNKNOWN
        procurement_relationship = ProcurementRelationship.UNKNOWN
        application_technical_fit = ApplicationTechnicalFit.UNKNOWN
        canonical_account_type = CanonicalAccountType.UNKNOWN
        exclusion_classification = ExclusionClassification.UNKNOWN
        product_family_fact = CanonicalFactEvidenceV1(
            state=CanonicalVerificationStateV1.UNKNOWN,
            evidence_refs=(),
        )
        direct_chain_fact = CanonicalFactEvidenceV1(
            state=CanonicalVerificationStateV1.UNKNOWN,
            evidence_refs=direct_review_refs,
        )
        application_fit_fact = CanonicalFactEvidenceV1(
            state=CanonicalVerificationStateV1.UNKNOWN,
            evidence_refs=(),
        )
        account_type_fact = CanonicalFactEvidenceV1(
            state=CanonicalVerificationStateV1.UNKNOWN,
            evidence_refs=(),
        )
        exclusion_fact = CanonicalFactEvidenceV1(
            state=CanonicalVerificationStateV1.UNKNOWN,
            evidence_refs=(),
        )
    allowed_regions = _canonical_regions(
        campaign.mandate.allowed_regions,
        field_name="allowed_regions",
        allow_empty=False,
    )
    blocked_regions = _canonical_regions(
        campaign.mandate.blocked_regions,
        field_name="blocked_regions",
        allow_empty=True,
    )
    stable_key = entity.registration_identifier or entity.official_domain
    if not stable_key or entity.operating_status != LegalEntityOperatingStatus.ACTIVE:
        _fail(
            "CANONICAL_ENTITY_NOT_VERIFIED_ACTIVE",
            "the canonical entity lacks an active stable identity",
        )
    normalized_account_key = f"legal-entity:{entity.jurisdiction}:{stable_key}"
    account_ref = f"account:{normalized_account_key}"
    hypothesis_ref = f"hypothesis:{campaign.hypothesis_id}:v{campaign.hypothesis.version}"
    shadow_predicates = tuple(
        CanonicalShadowPredicateV1(
            predicate=CanonicalShadowPredicateCodeV1(code),
            outcome=CanonicalShadowPredicateOutcomeV1.PASS,
            evidence_refs=evidence_ref_by_predicate[code],
        )
        for code in QualificationPredicate.values
    )
    projection = CanonicalQualificationProjectionV1(
        qualification_decision_ref=f"shadow-qualification-decision:{decision.id}",
        qualification_decision_hash=decision.decision_hash,
        source_verification_state=CanonicalVerificationStateV1.VERIFIED,
        shadow_predicates=shadow_predicates,
        account_ref=account_ref,
        product_market_hypothesis_ref=hypothesis_ref,
        product_family=product_family,
        entity_identity_status=EntityIdentityStatus.VERIFIED_ACTIVE,
        account_business_role=account_business_role,
        procurement_relationship=procurement_relationship,
        application_technical_fit=application_technical_fit,
        account_region=entity.jurisdiction,
        allowed_regions=allowed_regions,
        blocked_regions=blocked_regions,
        account_type=canonical_account_type,
        allowed_account_types=_allowed_account_types(campaign.mandate.allowed_account_types),
        exclusion_classification=exclusion_classification,
        fact_evidence=CanonicalAccountFactEvidenceV1(
            entity_identity=CanonicalFactEvidenceV1(
                state=CanonicalVerificationStateV1.VERIFIED,
                evidence_refs=identity_refs,
            ),
            product_family=product_family_fact,
            direct_procurement_chain=direct_chain_fact,
            application_technical_fit=application_fit_fact,
            region=CanonicalFactEvidenceV1(
                state=CanonicalVerificationStateV1.VERIFIED,
                evidence_refs=identity_refs,
            ),
            account_type=account_type_fact,
            exclusion=exclusion_fact,
            mandate_scope=CanonicalFactEvidenceV1(
                state=CanonicalVerificationStateV1.VERIFIED,
                evidence_refs=(mandate_evidence.evidence_ref,),
            ),
        ),
        score_signals=AccountMatchScoreSignalsV1(
            product_fit=0,
            demand_signal=0,
            signal_freshness=0,
            account_value=0,
            reachability=0,
        ),
    )
    six_gate_decision = project_canonical_qualification_to_account_decision(projection)

    account = JourneyAccountInputV1(
        normalized_account_key=normalized_account_key,
        legal_entity_key=f"legal-entity:{entity.id}",
        legal_name=entity.legal_name,
        geographic_region=entity.jurisdiction,
        account_type=canonical_account_type,
        downstream_industry=(
            campaign.hypothesis.downstream_industry if supplement is not None else "UNKNOWN"
        ),
        website=_verified_official_website(entity.official_domain),
        provider_result_ref=f"shadow-qualification-decision:{decision.id}",
        provider_version=decision.rule_version,
        discovered_at=decision.evaluated_at,
        source_labels=tuple(
            sorted(
                {
                    "OFFICIAL_REGISTRY",
                    *(link.evidence_snapshot.authorization_basis for link in links),
                }
            )
        ),
    )
    return CanonicalQualificationStandardPreviewV1(
        projection=projection,
        decision=six_gate_decision,
        account=account,
        evidence=(
            *evidence_inputs,
            *(supplement_evidence.evidence if supplement_evidence is not None else ()),
            mandate_evidence,
        ),
        supplement_id=supplement.id if supplement is not None else None,
        supplement_hash=supplement.supplement_hash if supplement is not None else None,
    )


@transaction.atomic
def apply_canonical_qualification_to_standard_journey(
    *,
    organization_id: UUID | str,
    campaign_id: UUID | str,
    search_run_id: UUID | str,
    legal_entity_id: UUID | str,
    expected_decision_id: UUID | str | None = None,
    expected_decision_hash: str | None = None,
    expected_supplement_id: UUID | str | None = None,
    expected_supplement_hash: str | None = None,
    request_id: str = "",
) -> JourneyCreationResult:
    """Create/replay the exact standard Journey frozen by the read-only preview.

    Automatic callers must preflight and call this only for ELIGIBLE previews.
    A deliberate manual review workflow may use it to persist the current
    REVIEW plan and Handoff without creating a page or any customer effect.
    """

    preview = preview_canonical_qualification_standard_decision(
        organization_id=organization_id,
        campaign_id=campaign_id,
        search_run_id=search_run_id,
        legal_entity_id=legal_entity_id,
        expected_decision_id=expected_decision_id,
        expected_decision_hash=expected_decision_hash,
        expected_supplement_id=expected_supplement_id,
        expected_supplement_hash=expected_supplement_hash,
    )
    return create_prospect_journey_from_decision(
        organization_id=UUID(str(organization_id)),
        campaign_id=UUID(str(campaign_id)),
        account=preview.account,
        decision=preview.decision,
        evidence=preview.evidence,
        request_id=request_id,
    )


__all__ = [
    "CanonicalAccountFactEvidenceV1",
    "CanonicalFactEvidenceV1",
    "CanonicalQualificationBridgeError",
    "CanonicalQualificationProjectionV1",
    "CanonicalQualificationStandardPreviewV1",
    "CanonicalShadowPredicateCodeV1",
    "CanonicalShadowPredicateOutcomeV1",
    "CanonicalShadowPredicateV1",
    "CanonicalVerificationStateV1",
    "apply_canonical_qualification_to_standard_journey",
    "preview_canonical_qualification_standard_decision",
    "project_canonical_qualification_to_account_decision",
]
