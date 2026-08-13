"""Exact-ref cutover from one LIVE preparation to a BOUND CNInfo Study.

The coordinator is deliberately narrower than either operation it composes:

* it accepts one hash-closed handoff and never resolves a latest row;
* an explicitly named hypothesis from a directly superseded Mandate may be
  retired only after every explicitly enumerated old binding is STOPPED and
  backed by an APPLIED STOP command;
* it applies the frozen exact preparation through the existing hypothesis
  application service, then calls the existing CNInfo pre-I/O Study service;
* the whole sequence is one PostgreSQL transaction.

No model, Temporal, Search, SourceFetch, network, page, channel, delivery, or
customer-side operation is performed here.  The CNInfo adapter is supplied by
the production composition root and is used only by the frozen preparation
service to project its credential-free local capabilities.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, NoReturn
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    model_validator,
)

from audit.models import ActorType, AuditEvent
from market_research.cninfo_canonical_preparation import (
    CninfoCanonicalPreparationConflict,
    CninfoCanonicalPreparationRefsV1,
    prepare_cninfo_canonical_search_study_v1,
    prepare_cninfo_canonical_search_study_v2,
    prepare_cninfo_canonical_search_study_v3,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    LiveShadowStrategyDecision,
    LiveShadowStudy,
    RelatedEntityObservationAttempt,
    RelatedEntityShortNameValidationAttempt,
    RelatedTargetDiscoveryAttempt,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchOperationKind,
    SearchPageReceipt,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
    SearchRunStatus,
    ShadowQualificationDecision,
    SourceFetchAttempt,
)
from market_research.services import _database_now, search_provider_binding_fingerprint
from organizations.models import Organization
from portfolio.models import (
    OpportunityBacklogItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
)
from providers.cninfo_canonical_search import (
    CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
    CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
    CninfoCanonicalSearchProviderV1,
    build_cninfo_canonical_search_capabilities_v1,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import ProviderKind, canonical_sha256
from providers.registry import ProviderRegistrationRecord
from team_runtime.models import (
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRuntimeBinding,
)
from teams.models import ExecutionMode, GrowthMandate, MandateStatus

from .journey_contracts import Reference, canonical_payload_hash
from .live_research_exact_search_contracts import (
    ExactSearchPreparationStatusV1,
    LiveResearchExactSearchPreparationLedgerEntryV1,
    LiveResearchExactSearchPreparationRequestV1,
    LiveResearchExactStudyPlanV1,
)
from .live_research_exact_search_preparation import prepare_live_research_exact_search_v1
from .live_research_hypothesis_application import (
    LiveResearchHypothesisApplicationError,
    LiveResearchHypothesisApplicationResultV1,
    apply_live_research_exact_preparation_to_hypothesis_v1,
)
from .live_research_official_document_authority import (
    official_research_cycle_authority_from_scope_v1,
)
from .live_research_official_search import (
    LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1,
    LIVE_RESEARCH_OFFICIAL_TERMS_CONTENT_HASH_V1,
    build_live_research_official_provider_snapshot_v1,
)
from .portfolio_django_port import mandate_content_hash

LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V1 = (
    "showra.growth.live-research-hypothesis-study-handoff.v1"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V2 = (
    "showra.growth.live-research-hypothesis-study-handoff.v2"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V3 = (
    "showra.growth.live-research-hypothesis-study-handoff.v3"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V4 = (
    "showra.growth.live-research-hypothesis-study-handoff.v4"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V1 = (
    "showra.growth.live-research-hypothesis-study-handoff-build.v1"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V2 = (
    "showra.growth.live-research-hypothesis-study-handoff-build.v2"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V3 = (
    "showra.growth.live-research-hypothesis-study-handoff-build.v3"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V4 = (
    "showra.growth.live-research-hypothesis-study-handoff-build.v4"
)
LIVE_RESEARCH_STUDY_SCHEDULE_EXTENSION_SCHEMA_V2 = (
    "showra.growth.live-research-study-schedule-extension.v2"
)
LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V3 = (
    "showra.growth.live-research-study-schedule-template.v3"
)
LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V4 = (
    "showra.growth.live-research-study-schedule-template.v4"
)
LIVE_RESEARCH_HYPOTHESIS_STUDY_RECEIPT_SCHEMA_V1 = (
    "showra.growth.live-research-hypothesis-study-preparation-receipt.v1"
)
LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BUILD_SCHEMA_V1 = (
    "showra.growth.live-research-no-result-successor-build.v1"
)
LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_SCHEMA_V1 = (
    "showra.growth.live-research-no-result-successor-handoff.v1"
)
LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1 = (
    "portfolio.live_research_superseded_hypothesis_retired.v1"
)
LIVE_RESEARCH_SUPERSEDED_REASON_V1 = "MANDATE_SUPERSEDED"
LIVE_RESEARCH_BOUND_STUDY_ADMISSION_ISSUER_V1 = "showra-live-research-bound-study-v1"
LIVE_RESEARCH_EXACT_PREPARATIONS_USAGE_KEY_V1 = "live_research_exact_search_preparations_v1"
LIVE_RESEARCH_CANONICAL_STUDY_BINDING_VERSION_PREFIX_V1 = "cninfo-study-v1"
LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_POLICY_V1 = "EVIDENCE_AND_PRIVATE_PAGE_V1"
LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1 = timedelta(hours=4)

BareHash = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
PrefixedHash = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
StudyKey = Annotated[
    StrictStr,
    Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
QueryScopeTerm = Annotated[StrictStr, Field(min_length=1, max_length=160)]


class LiveResearchHypothesisStudyPreparationError(RuntimeError):
    """Stable fail-closed error for the production orchestration boundary."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> NoReturn:
    raise LiveResearchHypothesisStudyPreparationError(reason_code, message)


class SupersededRuntimeStopProofV1(BaseModel):
    """Exact STOP proof for one old binding; callers must enumerate all rows."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    runtime_binding_ref: Reference
    activation_epoch: int = Field(ge=1)
    generation: int = Field(ge=1)
    binding_stopped_at: AwareDatetime
    stop_command_ref: Reference
    stop_command_request_hash: BareHash
    stop_command_domain_revision: int = Field(ge=1)
    stop_command_applied_at: AwareDatetime


class SupersededHypothesisRetirementV1(BaseModel):
    """The only old business object the coordinator is allowed to mutate."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    predecessor_mandate_ref: Reference
    predecessor_mandate_content_hash: BareHash
    predecessor_hypothesis_ref: Reference
    predecessor_hypothesis_content_hash: PrefixedHash
    predecessor_hypothesis_version: int = Field(ge=1)
    predecessor_hypothesis_status: Literal["SELECTED", "TESTING"]
    runtime_stop_proofs: tuple[SupersededRuntimeStopProofV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def stop_proofs_are_exact_set(self) -> SupersededHypothesisRetirementV1:
        binding_refs = tuple(item.runtime_binding_ref for item in self.runtime_stop_proofs)
        command_refs = tuple(item.stop_command_ref for item in self.runtime_stop_proofs)
        if len(binding_refs) != len(set(binding_refs)) or len(command_refs) != len(
            set(command_refs)
        ):
            raise ValueError("runtime STOP proofs must have unique binding and command refs")
        return self


class LiveResearchHypothesisStudyHandoffV1(BaseModel):
    """Complete ref/hash handoff; no mutable object may be guessed by recency."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff.v1"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V1
    )
    organization_id: UUID
    actor_id: Annotated[StrictInt, Field(ge=1)]
    request_id: Annotated[StrictStr, Field(max_length=64)] = ""

    research_team_run_ref: Reference
    exact_preparation_ref: Reference
    exact_preparation_receipt_hash: BareHash
    exact_preparation_request_hash: BareHash
    product_truth_receipt_hash: BareHash
    product_truth_materialization_team_run_ref: Reference

    successor_mandate_ref: Reference
    successor_mandate_version: int = Field(ge=1)
    successor_mandate_content_hash: BareHash
    runtime_binding_ref: Reference
    runtime_activation_epoch: int = Field(ge=1)
    runtime_generation: int = Field(ge=1)

    portfolio_snapshot_ref: Reference
    portfolio_snapshot_hash: PrefixedHash
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: BareHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: BareHash
    target_account_type: StrictStr
    geographic_regions: tuple[StrictStr, ...] = Field(min_length=1, max_length=8)

    proposal_artifact_ref: Reference
    proposal_artifact_hash: BareHash
    proposal_application_ref: Reference
    proposal_application_hash: BareHash
    growth_selection_artifact_ref: Reference
    growth_selection_artifact_hash: BareHash
    growth_selection_application_ref: Reference
    growth_selection_application_hash: BareHash

    study_variant_id: Reference
    study_plan_ref: Reference
    study_plan_hash: BareHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: BareHash
    query_plan_application_ref: Reference
    query_plan_application_hash: BareHash
    risk_review_artifact_ref: Reference
    risk_review_hash: BareHash
    risk_review_application_ref: Reference
    risk_review_application_hash: BareHash

    provider_binding_ref: Reference
    provider_binding_fingerprint: PrefixedHash
    preparation_provider_admission_ref: Reference
    preparation_provider_admission_hash: PrefixedHash
    provider_registry_hash: PrefixedHash
    provider_capabilities_hash: PrefixedHash
    source_policy_hash: PrefixedHash
    network_policy_hash: PrefixedHash
    response_receipt_key_id: Reference
    response_receipt_key_version: Reference
    terms_content_hash: PrefixedHash

    study_admission_key: Annotated[
        StrictStr,
        Field(min_length=1, max_length=180, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
    ]
    study_admission_issuer_id: Annotated[
        StrictStr,
        Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
    ]
    study_admission_expires_at: AwareDatetime
    study_request_limit_per_minute: int = Field(ge=1, le=10)
    study_reservation_ttl_seconds: int = Field(ge=10, le=60)

    study_key: StudyKey
    study_admitted_at: AwareDatetime
    study_expires_at: AwareDatetime
    scheduled_for: AwareDatetime
    initial_query_strategy_hash: PrefixedHash
    superseded_lineage: SupersededHypothesisRetirementV1 | None = None
    handoff_hash: PrefixedHash

    @model_validator(mode="after")
    def handoff_is_hash_closed(self) -> LiveResearchHypothesisStudyHandoffV1:
        if len(self.geographic_regions) != len(set(self.geographic_regions)):
            raise ValueError("geographic_regions must be unique")
        if (
            not self.target_account_type
            or self.target_account_type != self.target_account_type.strip()
        ):
            raise ValueError("target_account_type must be canonical")
        if not self.study_admitted_at <= self.scheduled_for < self.study_expires_at:
            raise ValueError("Study schedule is outside its explicit window")
        if self.study_admission_expires_at < self.study_expires_at:
            raise ValueError("Study admission does not cover the explicit Study window")
        document = self.model_dump(mode="json", exclude={"handoff_hash"})
        if canonical_sha256(document) != self.handoff_hash:
            raise ValueError("hypothesis/Study handoff hash mismatch")
        return self


class LiveResearchStudyScheduleExtensionV2(BaseModel):
    """Hash-closed extension of the immutable one-round exact Study plan."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.live-research-study-schedule-extension.v2"] = (
        LIVE_RESEARCH_STUDY_SCHEDULE_EXTENSION_SCHEMA_V2
    )
    authority_ref: Reference
    base_exact_preparation_ref: Reference
    base_exact_preparation_receipt_hash: BareHash
    base_exact_preparation_request_hash: BareHash
    base_study_plan_ref: Reference
    base_study_plan_hash: BareHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: BareHash
    official_research_cycle_authority_ref: Reference
    official_research_cycle_authority_hash: BareHash
    official_research_cycle_authority_document: dict[str, object]
    query_plan_ref: Annotated[StrictStr, Field(min_length=1, max_length=256)]
    query_plan_hash: BareHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: BareHash
    query_plan_application_ref: Reference
    query_plan_application_hash: BareHash
    query_plan_application_service_version: Reference
    query_plan_application_policy_version: Reference
    risk_review_artifact_ref: Reference
    risk_review_hash: BareHash
    risk_review_application_ref: Reference
    risk_review_application_hash: BareHash
    risk_review_application_service_version: Reference
    risk_review_application_policy_version: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: BareHash
    provider_binding_ref: Reference
    provider_binding_fingerprint: PrefixedHash
    source_policy_hash: PrefixedHash
    network_policy_hash: PrefixedHash
    geographic_regions: tuple[StrictStr, ...] = Field(min_length=1, max_length=8)
    planned_round_count: Literal[2] = 2
    scheduled_rounds: tuple[AwareDatetime, AwareDatetime]
    followup_round_count: Literal[1] = 1
    followup_operation_kind: Literal["RELATED_ENTITY_OBSERVATION_BOUND_TARGET_SEARCH"] = (
        "RELATED_ENTITY_OBSERVATION_BOUND_TARGET_SEARCH"
    )
    followup_query_authority: Literal["DERIVED_FROM_COMMITTED_RELATED_ENTITY_OBSERVATION"] = (
        "DERIVED_FROM_COMMITTED_RELATED_ENTITY_OBSERVATION"
    )
    followup_region_policy: Literal["SAME_FROZEN_STUDY_REGION"] = "SAME_FROZEN_STUDY_REGION"
    followup_product_policy: Literal["SAME_FROZEN_PRODUCT_TERMS"] = "SAME_FROZEN_PRODUCT_TERMS"
    followup_provider_policy: Literal["SAME_FROZEN_OFFICIAL_PROVIDER"] = (
        "SAME_FROZEN_OFFICIAL_PROVIDER"
    )
    max_followup_pages: Literal[1] = 1
    budget_limit_micros: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0
    extension_hash: PrefixedHash

    @model_validator(mode="after")
    def extension_is_canonical(self) -> LiveResearchStudyScheduleExtensionV2:
        try:
            cycle_authority = official_research_cycle_authority_from_scope_v1(
                {"official_research_cycle": (self.official_research_cycle_authority_document)}
            )
        except ValueError as exc:
            raise ValueError("official research-cycle authority is invalid") from exc
        if (
            self.scheduled_rounds[0] >= self.scheduled_rounds[1]
            or len(self.geographic_regions) != len(set(self.geographic_regions))
            or tuple(sorted(self.scheduled_rounds)) != self.scheduled_rounds
            or cycle_authority.authority_ref != self.official_research_cycle_authority_ref
            or cycle_authority.content_hash != self.official_research_cycle_authority_hash
            or cycle_authority.max_rounds < self.planned_round_count
            or cycle_authority.max_search_calls_total < self.planned_round_count
        ):
            raise ValueError("extended Study rounds must be unique and ordered")
        if (
            canonical_sha256(self.model_dump(mode="json", exclude={"extension_hash"}))
            != self.extension_hash
        ):
            raise ValueError("Study schedule extension hash mismatch")
        return self


class LiveResearchHypothesisStudyHandoffV2(LiveResearchHypothesisStudyHandoffV1):
    """V2 freezes every Search round before the BOUND Study is created."""

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff.v2"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V2
    )
    study_schedule_extension: LiveResearchStudyScheduleExtensionV2

    @model_validator(mode="after")
    def multiround_schedule_is_hash_closed(
        self,
    ) -> LiveResearchHypothesisStudyHandoffV2:
        if (
            self.study_schedule_extension.base_exact_preparation_receipt_hash
            != self.exact_preparation_receipt_hash
            or self.study_schedule_extension.base_exact_preparation_ref
            != self.exact_preparation_ref
            or self.study_schedule_extension.base_exact_preparation_request_hash
            != self.exact_preparation_request_hash
            or self.study_schedule_extension.base_study_plan_ref != self.study_plan_ref
            or self.study_schedule_extension.base_study_plan_hash != self.study_plan_hash
            or self.study_schedule_extension.mandate_ref != self.successor_mandate_ref
            or self.study_schedule_extension.mandate_version != self.successor_mandate_version
            or self.study_schedule_extension.mandate_content_hash
            != self.successor_mandate_content_hash
            or self.study_schedule_extension.query_plan_artifact_ref != self.query_plan_artifact_ref
            or self.study_schedule_extension.query_plan_artifact_hash
            != self.query_plan_artifact_hash
            or self.study_schedule_extension.query_plan_application_ref
            != self.query_plan_application_ref
            or self.study_schedule_extension.query_plan_application_hash
            != self.query_plan_application_hash
            or self.study_schedule_extension.risk_review_artifact_ref
            != self.risk_review_artifact_ref
            or self.study_schedule_extension.risk_review_hash != self.risk_review_hash
            or self.study_schedule_extension.risk_review_application_ref
            != self.risk_review_application_ref
            or self.study_schedule_extension.risk_review_application_hash
            != self.risk_review_application_hash
            or self.study_schedule_extension.product_snapshot_ref != self.product_snapshot_ref
            or self.study_schedule_extension.product_snapshot_hash != self.product_snapshot_hash
            or self.study_schedule_extension.provider_binding_ref != self.provider_binding_ref
            or self.study_schedule_extension.provider_binding_fingerprint
            != self.provider_binding_fingerprint
            or self.study_schedule_extension.source_policy_hash != self.source_policy_hash
            or self.study_schedule_extension.network_policy_hash != self.network_policy_hash
            or self.study_schedule_extension.geographic_regions != self.geographic_regions
            or self.study_schedule_extension.scheduled_rounds[0] != self.scheduled_for
            or any(
                not self.study_admitted_at <= item < self.study_expires_at
                for item in self.study_schedule_extension.scheduled_rounds
            )
        ):
            raise ValueError("V2 Study extension does not extend its exact base plan")
        if (
            canonical_sha256(self.model_dump(mode="json", exclude={"handoff_hash"}))
            != self.handoff_hash
        ):
            raise ValueError("V2 Study handoff hash mismatch")
        return self


class LiveResearchCanonicalStudyProviderPlanV1(BaseModel):
    """Pre-I/O plan for the canonical binding created inside Study prepare.

    It deliberately contains no binding/admission UUID or fingerprint: those
    values do not exist until the atomic preparation transaction seals the
    canonical Provider registry and creates the immutable binding.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.canonical-study-provider-plan.v1"] = (
        "showra.growth.canonical-study-provider-plan.v1"
    )
    provider_id: Literal["cninfo-canonical-official-search-v1"] = (
        CNINFO_CANONICAL_SEARCH_PROVIDER_ID
    )
    provider_version: Literal["adapter-v1"] = CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION
    binding_version: Reference
    source_id: Literal["cninfo-official-disclosure"] = "cninfo-official-disclosure"
    terms_content_hash: PrefixedHash
    network_policy_hash: PrefixedHash
    provider_capabilities_hash: PrefixedHash
    provider_registry_hash: PrefixedHash
    source_policy_hash: PrefixedHash
    source_policy_set_hash: PrefixedHash
    response_receipt_key_id: Reference
    response_receipt_key_version: Reference
    geographic_regions: tuple[StrictStr, ...] = Field(min_length=1, max_length=8)
    binding_admitted_at: AwareDatetime
    binding_expires_at: AwareDatetime
    authorization_basis: Literal["PUBLIC_CORPORATE"] = "PUBLIC_CORPORATE"
    access_method: Literal["OFFICIAL_PUBLIC_API"] = "OFFICIAL_PUBLIC_API"
    operation_scope: Literal["SEARCH_ONLY"] = "SEARCH_ONLY"
    max_source_fetches: Literal[0] = 0
    budget_limit_micros: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0
    plan_hash: PrefixedHash

    @model_validator(mode="after")
    def plan_is_hash_closed(self) -> LiveResearchCanonicalStudyProviderPlanV1:
        if (
            self.binding_admitted_at >= self.binding_expires_at
            or len(self.geographic_regions) != len(set(self.geographic_regions))
            or canonical_sha256(self.model_dump(mode="json", exclude={"plan_hash"}))
            != self.plan_hash
        ):
            raise ValueError("canonical Study Provider plan is invalid")
        return self


class LiveResearchStudyScheduleTemplateV3(LiveResearchStudyScheduleExtensionV2):
    """V3 template keeps preparation lineage separate from Study authority."""

    schema_version: Literal["showra.growth.live-research-study-schedule-template.v3"] = (
        LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V3
    )
    preparation_provider_snapshot_hash: BareHash
    canonical_study_provider_plan_hash: PrefixedHash


class LiveResearchStudyScheduleTemplateV4(LiveResearchStudyScheduleTemplateV3):
    """V4 template makes the exact Agent query scope part of Study authority."""

    schema_version: Literal["showra.growth.live-research-study-schedule-template.v4"] = (
        LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V4
    )
    approved_query_plan_scope_document: dict[str, object]
    approved_query_plan_scope_hash: PrefixedHash


class LiveResearchHypothesisStudyHandoffV3(LiveResearchHypothesisStudyHandoffV2):
    """Official-bridge handoff whose canonical Provider is created atomically."""

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff.v3"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V3
    )
    preparation_provider_snapshot_hash: BareHash
    canonical_study_provider_plan: LiveResearchCanonicalStudyProviderPlanV1
    study_schedule_extension: LiveResearchStudyScheduleTemplateV3

    @model_validator(mode="after")
    def provider_lineages_are_separate_and_closed(
        self,
    ) -> LiveResearchHypothesisStudyHandoffV3:
        extension = self.study_schedule_extension
        plan = self.canonical_study_provider_plan
        if (
            extension.preparation_provider_snapshot_hash != self.preparation_provider_snapshot_hash
            or extension.canonical_study_provider_plan_hash != plan.plan_hash
            or plan.network_policy_hash == ""
            or plan.terms_content_hash != self.terms_content_hash
            or plan.geographic_regions != self.geographic_regions
            or not self.study_admitted_at <= plan.binding_admitted_at
            or plan.binding_expires_at < self.study_expires_at
            or canonical_sha256(self.model_dump(mode="json", exclude={"handoff_hash"}))
            != self.handoff_hash
        ):
            raise ValueError("V3 preparation and canonical Study lineages are invalid")
        return self


class LiveResearchApprovedQueryPlanScopeV1(BaseModel):
    """Exact six-field Agent query projection consumed by Study scope-v2."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    query_plan_ref: Annotated[StrictStr, Field(min_length=1, max_length=256)]
    query_plan_hash: BareHash
    product_terms: tuple[QueryScopeTerm, ...] = Field(min_length=1, max_length=8)
    application_terms: tuple[QueryScopeTerm, ...] = Field(min_length=1, max_length=8)
    published_after: AwareDatetime
    published_before: AwareDatetime

    @model_validator(mode="after")
    def projection_is_exact(self) -> LiveResearchApprovedQueryPlanScopeV1:
        if (
            self.published_after >= self.published_before
            or len(self.product_terms) != len(set(self.product_terms))
            or len(self.application_terms) != len(set(self.application_terms))
            or any(
                value != value.strip() or unicodedata.normalize("NFKC", value) != value
                for value in (*self.product_terms, *self.application_terms)
            )
        ):
            raise ValueError("approved query-plan scope projection is invalid")
        return self


class LiveResearchHypothesisStudyHandoffV4(LiveResearchHypothesisStudyHandoffV3):
    """V3 canonical Study with a bounded evidence-to-private-page window.

    The new outer schema is intentional: existing V3 handoffs retain their
    frozen one-hour window and byte-for-byte hash/replay behavior.
    """

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff.v4"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V4
    )
    authority_window_policy_version: Literal["EVIDENCE_AND_PRIVATE_PAGE_V1"] = (
        LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_POLICY_V1
    )
    study_schedule_extension: LiveResearchStudyScheduleTemplateV4
    approved_query_plan_scope_document: LiveResearchApprovedQueryPlanScopeV1
    approved_query_plan_scope_hash: PrefixedHash

    @model_validator(mode="after")
    def evidence_page_window_is_exact(self) -> LiveResearchHypothesisStudyHandoffV4:
        if self.study_expires_at != (self.scheduled_for + LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1):
            raise ValueError("V4 Study must carry the exact evidence/page window")
        if (
            self.approved_query_plan_scope_document.query_plan_ref
            != self.study_schedule_extension.query_plan_ref
            or self.approved_query_plan_scope_document.query_plan_hash
            != self.study_schedule_extension.query_plan_hash
            or canonical_sha256(self.approved_query_plan_scope_document.model_dump(mode="json"))
            != self.approved_query_plan_scope_hash
            or self.study_schedule_extension.approved_query_plan_scope_document
            != self.approved_query_plan_scope_document.model_dump(mode="json")
            or self.study_schedule_extension.approved_query_plan_scope_hash
            != self.approved_query_plan_scope_hash
        ):
            raise ValueError("V4 Study query scope does not match its frozen extension")
        if (
            canonical_sha256(self.model_dump(mode="json", exclude={"handoff_hash"}))
            != self.handoff_hash
        ):
            raise ValueError("V4 Study handoff hash mismatch")
        return self


class LiveResearchHypothesisStudyHandoffBuildRequestV1(BaseModel):
    """Small operator handoff used to rebuild, never hand-author, the full DTO."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff-build.v1"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V1
    )
    organization_id: UUID
    actor_id: Annotated[StrictInt, Field(ge=1)]
    research_team_run_id: UUID
    predecessor_hypothesis_id: UUID
    stop_command_ids: tuple[UUID, ...] = Field(min_length=1)
    exact_preparation_receipt_hash: BareHash | None = None
    study_variant_id: Reference | None = None
    study_plan_ref: Reference | None = None
    study_plan_hash: BareHash | None = None
    request_id: Annotated[StrictStr, Field(max_length=64)] = ""

    @model_validator(mode="after")
    def selectors_are_complete_and_unique(
        self,
    ) -> LiveResearchHypothesisStudyHandoffBuildRequestV1:
        selectors = (self.study_variant_id, self.study_plan_ref, self.study_plan_hash)
        if any(value is None for value in selectors) and not all(
            value is None for value in selectors
        ):
            raise ValueError("Study selectors must be absent or supplied as one exact triple")
        if len(self.stop_command_ids) != len(set(self.stop_command_ids)):
            raise ValueError("stop_command_ids must be unique")
        return self


class LiveResearchHypothesisStudyHandoffBuildRequestV2(
    LiveResearchHypothesisStudyHandoffBuildRequestV1
):
    """Small explicit selector plus the Pilot's exact two-round schedule."""

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff-build.v2"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V2
    )
    scheduled_rounds: tuple[AwareDatetime, AwareDatetime]

    @model_validator(mode="after")
    def scheduled_rounds_are_unique_and_ordered(
        self,
    ) -> LiveResearchHypothesisStudyHandoffBuildRequestV2:
        if (
            len(self.scheduled_rounds) != len(set(self.scheduled_rounds))
            or tuple(sorted(self.scheduled_rounds)) != self.scheduled_rounds
        ):
            raise ValueError("scheduled_rounds must be unique and ordered")
        return self


class LiveResearchHypothesisStudyHandoffBuildRequestV3(
    LiveResearchHypothesisStudyHandoffBuildRequestV2
):
    """Explicit V3 request for an official virtual preparation snapshot."""

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff-build.v3"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V3
    )


class LiveResearchHypothesisStudyHandoffBuildRequestV4(
    LiveResearchHypothesisStudyHandoffBuildRequestV3
):
    """Explicit opt-in to the bounded evidence-to-private-page authority window."""

    schema_version: Literal["showra.growth.live-research-hypothesis-study-handoff-build.v4"] = (
        LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V4
    )


class LiveResearchNoResultSuccessorBuildRequestV1(BaseModel):
    """Explicit empty-result proof selecting one immutable predecessor graph."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.live-research-no-result-successor-build.v1"] = (
        LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BUILD_SCHEMA_V1
    )
    base_build_request: LiveResearchHypothesisStudyHandoffBuildRequestV3
    predecessor_study_id: UUID
    predecessor_search_run_id: UUID
    predecessor_search_attempt_id: UUID
    predecessor_page_receipt_id: UUID
    scheduled_rounds: tuple[AwareDatetime, AwareDatetime]

    @model_validator(mode="after")
    def schedule_is_exact(self) -> LiveResearchNoResultSuccessorBuildRequestV1:
        if self.scheduled_rounds[0] >= self.scheduled_rounds[1] or self.scheduled_rounds[
            1
        ] - self.scheduled_rounds[0] > timedelta(minutes=15):
            raise ValueError("successor Study rounds must be ordered within fifteen minutes")
        return self


class LiveResearchNoResultSuccessorHandoffV1(BaseModel):
    """Hash-closed authority for one same-Mandate empty-result successor Study."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.live-research-no-result-successor-handoff.v1"] = (
        LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_SCHEMA_V1
    )
    organization_id: UUID
    base_build_request: LiveResearchHypothesisStudyHandoffBuildRequestV3
    base_handoff: LiveResearchHypothesisStudyHandoffV3
    base_handoff_hash: PrefixedHash
    research_team_run_ref: Reference
    exact_preparation_receipt_hash: BareHash
    study_variant_id: Reference
    study_plan_ref: Reference
    study_plan_hash: BareHash
    predecessor_study_ref: Reference
    predecessor_research_scope_hash: PrefixedHash
    predecessor_schedule_hash: PrefixedHash
    predecessor_multiround_authority_hash: PrefixedHash
    predecessor_search_run_ref: Reference
    predecessor_query_hash: PrefixedHash
    predecessor_search_attempt_ref: Reference
    predecessor_attempt_execution_request_hash: PrefixedHash
    predecessor_page_receipt_ref: Reference
    predecessor_page_receipt_hash: PrefixedHash
    successor_mandate_ref: Reference
    successor_mandate_version: int = Field(ge=1)
    successor_mandate_content_hash: BareHash
    runtime_binding_ref: Reference
    runtime_activation_epoch: int = Field(ge=1)
    runtime_generation: int = Field(ge=1)
    product_snapshot_ref: Reference
    product_snapshot_hash: BareHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: BareHash
    product_market_hypothesis_ref: Reference
    product_market_hypothesis_hash: PrefixedHash
    authority_window_policy_version: Literal["EVIDENCE_AND_PRIVATE_PAGE_V1"] = (
        LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_POLICY_V1
    )
    approved_query_plan_scope_document: LiveResearchApprovedQueryPlanScopeV1
    approved_query_plan_scope_hash: PrefixedHash
    canonical_study_provider_plan: LiveResearchCanonicalStudyProviderPlanV1
    study_schedule_extension: LiveResearchStudyScheduleTemplateV4
    study_admission_key: StudyKey
    study_admission_issuer_id: Reference
    study_admission_expires_at: AwareDatetime
    study_request_limit_per_minute: int = Field(ge=1, le=10)
    study_reservation_ttl_seconds: int = Field(ge=10, le=60)
    study_key: StudyKey
    study_admitted_at: AwareDatetime
    study_expires_at: AwareDatetime
    scheduled_rounds: tuple[AwareDatetime, AwareDatetime]
    initial_query_strategy_hash: PrefixedHash
    handoff_hash: PrefixedHash

    @model_validator(mode="after")
    def successor_is_hash_closed(self) -> LiveResearchNoResultSuccessorHandoffV1:
        scope_document = self.approved_query_plan_scope_document.model_dump(mode="json")
        predecessor_raw = self.predecessor_study_ref.removeprefix("live-shadow-study:")
        try:
            predecessor_id = UUID(predecessor_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("predecessor_study_ref is not a UUID ref") from exc
        if self.predecessor_study_ref != f"live-shadow-study:{predecessor_id}":
            raise ValueError("predecessor_study_ref is not canonical")
        receipt_suffix = self.predecessor_page_receipt_hash.removeprefix("sha256:")
        key_suffix = f"{predecessor_id}:{receipt_suffix}"
        expected_authority_ref = f"cninfo-no-result-successor:{key_suffix}"
        if (
            self.base_handoff.handoff_hash != self.base_handoff_hash
            or self.organization_id != self.base_handoff.organization_id
            or self.research_team_run_ref != self.base_handoff.research_team_run_ref
            or self.exact_preparation_receipt_hash
            != self.base_handoff.exact_preparation_receipt_hash
            or self.study_variant_id != self.base_handoff.study_variant_id
            or self.study_plan_ref != self.base_handoff.study_plan_ref
            or self.study_plan_hash != self.base_handoff.study_plan_hash
            or self.successor_mandate_ref != self.base_handoff.successor_mandate_ref
            or self.successor_mandate_version != self.base_handoff.successor_mandate_version
            or self.successor_mandate_content_hash
            != self.base_handoff.successor_mandate_content_hash
            or self.runtime_binding_ref != self.base_handoff.runtime_binding_ref
            or self.runtime_activation_epoch != self.base_handoff.runtime_activation_epoch
            or self.runtime_generation != self.base_handoff.runtime_generation
            or self.product_snapshot_ref != self.base_handoff.product_snapshot_ref
            or self.product_snapshot_hash != self.base_handoff.product_snapshot_hash
            or self.promotion_assessment_ref != self.base_handoff.promotion_assessment_ref
            or self.promotion_assessment_hash != self.base_handoff.promotion_assessment_hash
            or self.initial_query_strategy_hash != self.base_handoff.initial_query_strategy_hash
            or self.study_key != f"cninfo-no-result-study:{key_suffix}"
            or self.study_admission_key != f"cninfo-no-result-admission:{key_suffix}"
            or self.study_schedule_extension.authority_ref != expected_authority_ref
            or self.study_admission_issuer_id != LIVE_RESEARCH_BOUND_STUDY_ADMISSION_ISSUER_V1
            or self.study_request_limit_per_minute
            != self.base_handoff.study_request_limit_per_minute
            or self.study_reservation_ttl_seconds != 30
            or self.study_expires_at
            != self.study_admitted_at + LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1
            or self.study_admitted_at != self.scheduled_rounds[0]
            or self.scheduled_rounds != self.study_schedule_extension.scheduled_rounds
            or self.study_admission_expires_at != self.study_expires_at
            or self.canonical_study_provider_plan.binding_admitted_at != self.study_admitted_at
            or self.canonical_study_provider_plan.binding_expires_at != self.study_expires_at
            or canonical_sha256(scope_document) != self.approved_query_plan_scope_hash
            or self.study_schedule_extension.approved_query_plan_scope_document != scope_document
            or self.study_schedule_extension.approved_query_plan_scope_hash
            != self.approved_query_plan_scope_hash
            or canonical_sha256(self.model_dump(mode="json", exclude={"handoff_hash"}))
            != self.handoff_hash
        ):
            raise ValueError("no-result successor handoff is invalid")
        return self


@dataclass(frozen=True, slots=True)
class LiveResearchHypothesisStudyPreparationResultV1:
    organization_id: UUID
    handoff_hash: str
    retired_hypothesis_ref: str | None
    retired_hypothesis_content_hash: str | None
    hypothesis_ref: str
    hypothesis_content_hash: str
    hypothesis_version: int
    hypothesis_application_receipt_hash: str
    study_ref: str
    study_research_scope_hash: str
    study_schedule_hash: str
    provider_binding_ref: str
    provider_binding_fingerprint: str
    provider_admission_ref: str
    provider_admission_hash: str
    successor_mandate_ref: str
    runtime_binding_ref: str
    runtime_activation_epoch: int
    runtime_generation: int
    receipt_hash: str
    provider_call_count: int = 0
    model_request_count: int = 0
    source_fetch_count: int = 0
    search_run_write_count: int = 0
    campaign_write_count: int = 0
    journey_write_count: int = 0
    page_write_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": LIVE_RESEARCH_HYPOTHESIS_STUDY_RECEIPT_SCHEMA_V1,
            "organization_id": str(self.organization_id),
            "handoff_hash": self.handoff_hash,
            "retired_hypothesis_ref": self.retired_hypothesis_ref,
            "retired_hypothesis_content_hash": self.retired_hypothesis_content_hash,
            "hypothesis_ref": self.hypothesis_ref,
            "hypothesis_content_hash": self.hypothesis_content_hash,
            "hypothesis_version": self.hypothesis_version,
            "hypothesis_application_receipt_hash": (self.hypothesis_application_receipt_hash),
            "study_ref": self.study_ref,
            "study_research_scope_hash": self.study_research_scope_hash,
            "study_schedule_hash": self.study_schedule_hash,
            "provider_binding_ref": self.provider_binding_ref,
            "provider_binding_fingerprint": self.provider_binding_fingerprint,
            "provider_admission_ref": self.provider_admission_ref,
            "provider_admission_hash": self.provider_admission_hash,
            "successor_mandate_ref": self.successor_mandate_ref,
            "runtime_binding_ref": self.runtime_binding_ref,
            "runtime_activation_epoch": self.runtime_activation_epoch,
            "runtime_generation": self.runtime_generation,
            "provider_call_count": self.provider_call_count,
            "model_request_count": self.model_request_count,
            "source_fetch_count": self.source_fetch_count,
            "search_run_write_count": self.search_run_write_count,
            "campaign_write_count": self.campaign_write_count,
            "journey_write_count": self.journey_write_count,
            "page_write_count": self.page_write_count,
            "provider_send_count": self.provider_send_count,
            "customer_side_effect_count": self.customer_side_effect_count,
            "external_write_count": self.external_write_count,
            "receipt_hash": self.receipt_hash,
        }


@dataclass(frozen=True, slots=True)
class LiveResearchNoResultSuccessorResultV1:
    organization_id: UUID
    handoff_hash: str
    predecessor_study_ref: str
    study_ref: str
    study_research_scope_hash: str
    study_schedule_hash: str
    provider_binding_ref: str
    provider_admission_ref: str
    provider_call_count: int = 0
    model_request_count: int = 0
    network_call_count: int = 0
    source_fetch_count: int = 0
    search_run_write_count: int = 0
    page_write_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0

    def as_document(self) -> dict[str, object]:
        body = {
            "schema_version": "showra.growth.live-research-no-result-successor-receipt.v1",
            "organization_id": str(self.organization_id),
            "handoff_hash": self.handoff_hash,
            "predecessor_study_ref": self.predecessor_study_ref,
            "study_ref": self.study_ref,
            "study_research_scope_hash": self.study_research_scope_hash,
            "study_schedule_hash": self.study_schedule_hash,
            "provider_binding_ref": self.provider_binding_ref,
            "provider_admission_ref": self.provider_admission_ref,
            "provider_call_count": self.provider_call_count,
            "model_request_count": self.model_request_count,
            "network_call_count": self.network_call_count,
            "source_fetch_count": self.source_fetch_count,
            "search_run_write_count": self.search_run_write_count,
            "page_write_count": self.page_write_count,
            "provider_send_count": self.provider_send_count,
            "customer_side_effect_count": self.customer_side_effect_count,
            "external_write_count": self.external_write_count,
        }
        return {**body, "receipt_hash": canonical_sha256(body)}


def _validated_handoff(
    value: (
        LiveResearchHypothesisStudyHandoffV1
        | LiveResearchHypothesisStudyHandoffV2
        | LiveResearchHypothesisStudyHandoffV3
        | LiveResearchHypothesisStudyHandoffV4
        | Mapping[str, object]
    ),
) -> (
    LiveResearchHypothesisStudyHandoffV1
    | LiveResearchHypothesisStudyHandoffV2
    | LiveResearchHypothesisStudyHandoffV3
    | LiveResearchHypothesisStudyHandoffV4
):
    try:
        schema_version = (
            value.schema_version
            if isinstance(value, LiveResearchHypothesisStudyHandoffV1)
            else value.get("schema_version")
        )
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V4:
            return LiveResearchHypothesisStudyHandoffV4.model_validate(value)
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V3:
            return LiveResearchHypothesisStudyHandoffV3.model_validate(value)
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V2:
            return LiveResearchHypothesisStudyHandoffV2.model_validate(value)
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V1:
            return LiveResearchHypothesisStudyHandoffV1.model_validate(value)
        raise ValueError("unsupported hypothesis/Study handoff schema")
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_HYPOTHESIS_STUDY_HANDOFF_INVALID",
            "the exact-ref handoff failed its frozen schema or hash",
        ) from exc


def _uuid_ref(value: str, *, prefix: str, field: str) -> UUID:
    expected = f"{prefix}:"
    if not isinstance(value, str) or not value.startswith(expected):
        _fail("LIVE_HYPOTHESIS_STUDY_REF_INVALID", f"{field} has an invalid prefix")
    raw = value.removeprefix(expected)
    try:
        parsed = UUID(raw)
    except (AttributeError, TypeError, ValueError):
        _fail("LIVE_HYPOTHESIS_STUDY_REF_INVALID", f"{field} is not a UUID ref")
    if raw != str(parsed):
        _fail("LIVE_HYPOTHESIS_STUDY_REF_INVALID", f"{field} is not canonical")
    return parsed


def _mandate_uuid(value: str, *, version: int, field: str) -> UUID:
    prefix = "growth-mandate:"
    suffix = f":v{version}"
    if not value.startswith(prefix) or not value.endswith(suffix):
        _fail("LIVE_HYPOTHESIS_STUDY_REF_INVALID", f"{field} has an invalid versioned ref")
    raw = value[len(prefix) : -len(suffix)]
    try:
        parsed = UUID(raw)
    except (AttributeError, TypeError, ValueError):
        _fail("LIVE_HYPOTHESIS_STUDY_REF_INVALID", f"{field} is not a UUID ref")
    if raw != str(parsed):
        _fail("LIVE_HYPOTHESIS_STUDY_REF_INVALID", f"{field} is not canonical")
    return parsed


def _assert_pairs(
    pairs: tuple[tuple[object, object, str], ...],
    *,
    reason_code: str,
) -> None:
    mismatches = tuple(label for actual, expected, label in pairs if actual != expected)
    if mismatches:
        _fail(reason_code, "exact handoff mismatch: " + ", ".join(mismatches))


def _load_exact_preparation(
    *,
    team_run: TeamRun,
    preparation_receipt_hash: str | None,
    study_variant_id: str | None,
    study_plan_ref: str | None,
    study_plan_hash: str | None,
) -> tuple[
    LiveResearchExactSearchPreparationRequestV1,
    LiveResearchExactSearchPreparationLedgerEntryV1,
    LiveResearchExactStudyPlanV1,
]:
    usage = team_run.usage
    records = (
        usage.get(LIVE_RESEARCH_EXACT_PREPARATIONS_USAGE_KEY_V1)
        if isinstance(usage, dict)
        else None
    )
    if not isinstance(records, list) or not records:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PREPARATION_MISSING",
            "the explicitly named TeamRun has no exact preparation ledger",
        )
    raw_matches = []
    for record in records:
        if not isinstance(record, Mapping) or not isinstance(record.get("receipt"), Mapping):
            continue
        observed_hash = record["receipt"].get("preparation_receipt_hash")
        if preparation_receipt_hash is None or observed_hash == preparation_receipt_hash:
            raw_matches.append(record)
    if len(raw_matches) != 1:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PREPARATION_NOT_UNIQUE",
            "the receipt hash must select exactly one record on the explicit TeamRun",
        )
    record = raw_matches[0]
    if set(record) != {"idempotency_key", "receipt", "request", "request_hash"}:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PREPARATION_INVALID",
            "the exact preparation ledger shape drifted",
        )
    try:
        request = LiveResearchExactSearchPreparationRequestV1.model_validate(record["request"])
        entry = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(record["receipt"])
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_HYPOTHESIS_STUDY_PREPARATION_INVALID",
            "the exact preparation failed its strict contract",
        ) from exc
    request_hash = canonical_payload_hash(request)
    recomputed = prepare_live_research_exact_search_v1(request)
    if (
        record["idempotency_key"] != request.idempotency_key
        or record["request_hash"] != request_hash
        or entry.request_hash != request_hash
        or entry.preparation_receipt != recomputed
        or entry.preparation_receipt.status is not ExactSearchPreparationStatusV1.PREPARED
        or entry.preparation_receipt.hypothesis_preparation is None
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PREPARATION_INVALID",
            "request and receipt are not one deterministic PREPARED record",
        )
    selectors = (study_variant_id, study_plan_ref, study_plan_hash)
    if all(value is None for value in selectors):
        variants = entry.preparation_receipt.variant_plans
    elif any(value is None for value in selectors):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PLAN_SELECTOR_INCOMPLETE",
            "variant id, Study ref, and Study hash must be supplied together",
        )
    else:
        variants = tuple(
            variant
            for variant in entry.preparation_receipt.variant_plans
            if variant.variant_id == study_variant_id
            and variant.study_plan.study_plan_ref == study_plan_ref
            and variant.study_plan.study_plan_hash == study_plan_hash
        )
    if len(variants) != 1:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PLAN_NOT_UNIQUE",
            "variant/ref/hash must select exactly one frozen Study plan",
        )
    return request, entry, variants[0].study_plan


def _assert_exact_handoff(
    *,
    team_run: TeamRun,
    request: LiveResearchExactSearchPreparationRequestV1,
    entry: LiveResearchExactSearchPreparationLedgerEntryV1,
    study_plan: LiveResearchExactStudyPlanV1,
    handoff: LiveResearchHypothesisStudyHandoffV1,
) -> None:
    hypothesis_plan = entry.preparation_receipt.hypothesis_preparation
    assert hypothesis_plan is not None
    authority = request.authority
    product_truth = request.product_truth_receipt
    provider = request.provider_snapshot
    _assert_pairs(
        (
            (f"team-run:{team_run.id}", handoff.research_team_run_ref, "TeamRun ref"),
            (authority.team_run_id, handoff.research_team_run_ref, "authority TeamRun"),
            (entry.preparation_ref, handoff.exact_preparation_ref, "preparation ref"),
            (
                entry.preparation_receipt_hash,
                handoff.exact_preparation_receipt_hash,
                "preparation receipt hash",
            ),
            (entry.request_hash, handoff.exact_preparation_request_hash, "request hash"),
            (
                request.product_truth_receipt_hash,
                handoff.product_truth_receipt_hash,
                "ProductTruth receipt hash",
            ),
            (
                product_truth.requesting_team_run_ref,
                handoff.research_team_run_ref,
                "ProductTruth requesting TeamRun",
            ),
            (
                product_truth.materialization_team_run_ref,
                handoff.product_truth_materialization_team_run_ref,
                "ProductTruth materialization TeamRun",
            ),
            (authority.mandate_ref, handoff.successor_mandate_ref, "successor Mandate"),
            (
                authority.mandate_version,
                handoff.successor_mandate_version,
                "successor Mandate version",
            ),
            (
                authority.mandate_content_hash,
                handoff.successor_mandate_content_hash,
                "successor Mandate hash",
            ),
            (authority.runtime_binding_id, handoff.runtime_binding_ref, "runtime binding"),
            (
                authority.activation_epoch,
                handoff.runtime_activation_epoch,
                "runtime activation epoch",
            ),
            (
                authority.binding_generation,
                handoff.runtime_generation,
                "runtime generation",
            ),
            (
                hypothesis_plan.portfolio_snapshot_ref,
                handoff.portfolio_snapshot_ref,
                "PortfolioSnapshot ref",
            ),
            (
                hypothesis_plan.portfolio_snapshot_hash,
                handoff.portfolio_snapshot_hash,
                "PortfolioSnapshot hash",
            ),
            (
                hypothesis_plan.catalog_product_ref,
                handoff.catalog_product_ref,
                "Catalog product ref",
            ),
            (
                hypothesis_plan.product_snapshot_ref,
                handoff.product_snapshot_ref,
                "ProductSnapshot ref",
            ),
            (
                hypothesis_plan.product_snapshot_hash,
                handoff.product_snapshot_hash,
                "ProductSnapshot hash",
            ),
            (
                hypothesis_plan.promotion_assessment_ref,
                handoff.promotion_assessment_ref,
                "assessment ref",
            ),
            (
                hypothesis_plan.promotion_assessment_hash,
                handoff.promotion_assessment_hash,
                "assessment hash",
            ),
            (
                hypothesis_plan.target_account_type,
                handoff.target_account_type,
                "target account type",
            ),
            (
                hypothesis_plan.geographic_regions,
                handoff.geographic_regions,
                "geographic regions",
            ),
            (
                hypothesis_plan.proposal_artifact_ref,
                handoff.proposal_artifact_ref,
                "proposal Artifact ref",
            ),
            (
                hypothesis_plan.proposal_artifact_hash,
                handoff.proposal_artifact_hash,
                "proposal Artifact hash",
            ),
            (
                hypothesis_plan.proposal_application_ref,
                handoff.proposal_application_ref,
                "proposal Application ref",
            ),
            (
                hypothesis_plan.proposal_application_hash,
                handoff.proposal_application_hash,
                "proposal Application hash",
            ),
            (
                hypothesis_plan.growth_selection_artifact_ref,
                handoff.growth_selection_artifact_ref,
                "GrowthLead Artifact ref",
            ),
            (
                hypothesis_plan.growth_selection_artifact_hash,
                handoff.growth_selection_artifact_hash,
                "GrowthLead Artifact hash",
            ),
            (
                hypothesis_plan.growth_selection_application_ref,
                handoff.growth_selection_application_ref,
                "GrowthLead Application ref",
            ),
            (
                hypothesis_plan.growth_selection_application_hash,
                handoff.growth_selection_application_hash,
                "GrowthLead Application hash",
            ),
            (
                study_plan.query_plan_artifact_ref,
                handoff.query_plan_artifact_ref,
                "query Artifact ref",
            ),
            (
                study_plan.query_plan_artifact_hash,
                handoff.query_plan_artifact_hash,
                "query Artifact hash",
            ),
            (
                study_plan.query_plan_application_ref,
                handoff.query_plan_application_ref,
                "query Application ref",
            ),
            (
                study_plan.query_plan_application_hash,
                handoff.query_plan_application_hash,
                "query Application hash",
            ),
            (
                study_plan.risk_review_artifact_ref,
                handoff.risk_review_artifact_ref,
                "risk Artifact ref",
            ),
            (study_plan.risk_review_hash, handoff.risk_review_hash, "risk Artifact hash"),
            (
                study_plan.risk_review_application_ref,
                handoff.risk_review_application_ref,
                "risk Application ref",
            ),
            (
                study_plan.risk_review_application_hash,
                handoff.risk_review_application_hash,
                "risk Application hash",
            ),
            (
                study_plan.provider_binding_ref,
                handoff.provider_binding_ref,
                "Study provider binding",
            ),
            (
                study_plan.provider_binding_fingerprint,
                handoff.provider_binding_fingerprint,
                "Study provider fingerprint",
            ),
            (provider.provider_binding_ref, handoff.provider_binding_ref, "provider binding"),
            (
                provider.provider_binding_fingerprint,
                handoff.provider_binding_fingerprint,
                "provider fingerprint",
            ),
            (
                provider.provider_admission_ref,
                handoff.preparation_provider_admission_ref,
                "provider admission",
            ),
            (
                provider.provider_admission_hash,
                handoff.preparation_provider_admission_hash,
                "provider admission hash",
            ),
            (
                provider.provider_registry_hash,
                handoff.provider_registry_hash,
                "provider registry hash",
            ),
            (
                provider.provider_capabilities_hash,
                handoff.provider_capabilities_hash,
                "provider capabilities hash",
            ),
            (provider.source_policy_hash, handoff.source_policy_hash, "source policy hash"),
            (provider.network_policy_hash, handoff.network_policy_hash, "network policy hash"),
            (
                provider.response_receipt_key_id,
                handoff.response_receipt_key_id,
                "response receipt key id",
            ),
            (
                provider.response_receipt_key_version,
                handoff.response_receipt_key_version,
                "response receipt key version",
            ),
            (study_plan.regions, handoff.geographic_regions, "Study regions"),
            (
                study_plan.initial_query_strategy_hash,
                handoff.initial_query_strategy_hash,
                "initial query strategy hash",
            ),
            (study_plan.scheduled_for, handoff.scheduled_for, "scheduled_for"),
        ),
        reason_code="LIVE_HYPOTHESIS_STUDY_HANDOFF_MISMATCH",
    )

    if isinstance(handoff, LiveResearchHypothesisStudyHandoffV2):
        extension = handoff.study_schedule_extension
        _assert_pairs(
            (
                (study_plan.query_plan_ref, extension.query_plan_ref, "V2 query plan ref"),
                (
                    study_plan.query_plan_hash,
                    extension.query_plan_hash,
                    "V2 query plan hash",
                ),
                (
                    study_plan.query_plan_artifact_ref,
                    extension.query_plan_artifact_ref,
                    "V2 query Artifact ref",
                ),
                (
                    study_plan.query_plan_artifact_hash,
                    extension.query_plan_artifact_hash,
                    "V2 query Artifact hash",
                ),
                (
                    study_plan.query_plan_application_ref,
                    extension.query_plan_application_ref,
                    "V2 query Application ref",
                ),
                (
                    study_plan.query_plan_application_hash,
                    extension.query_plan_application_hash,
                    "V2 query Application hash",
                ),
                (
                    study_plan.query_plan_application_service_version,
                    extension.query_plan_application_service_version,
                    "V2 query Application service version",
                ),
                (
                    study_plan.query_plan_application_policy_version,
                    extension.query_plan_application_policy_version,
                    "V2 query Application policy version",
                ),
                (
                    study_plan.risk_review_artifact_ref,
                    extension.risk_review_artifact_ref,
                    "V2 risk Artifact ref",
                ),
                (
                    study_plan.risk_review_hash,
                    extension.risk_review_hash,
                    "V2 risk Artifact hash",
                ),
                (
                    study_plan.risk_review_application_ref,
                    extension.risk_review_application_ref,
                    "V2 risk Application ref",
                ),
                (
                    study_plan.risk_review_application_hash,
                    extension.risk_review_application_hash,
                    "V2 risk Application hash",
                ),
                (
                    study_plan.risk_review_application_service_version,
                    extension.risk_review_application_service_version,
                    "V2 risk Application service version",
                ),
                (
                    study_plan.risk_review_application_policy_version,
                    extension.risk_review_application_policy_version,
                    "V2 risk Application policy version",
                ),
            ),
            reason_code="LIVE_HYPOTHESIS_STUDY_HANDOFF_MISMATCH",
        )
    if isinstance(handoff, LiveResearchHypothesisStudyHandoffV3):
        _assert_official_virtual_preparation_provider(
            request=request,
            handoff=handoff,
        )


def _approved_query_plan_scope_v1(
    *,
    entry: LiveResearchExactSearchPreparationLedgerEntryV1,
    study_plan: LiveResearchExactStudyPlanV1,
) -> LiveResearchApprovedQueryPlanScopeV1:
    """Project the selected Agent query into the six-field Study scope."""

    variants = tuple(
        variant
        for variant in entry.preparation_receipt.variant_plans
        if variant.study_plan == study_plan
    )
    if len(variants) != 1:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_QUERY_PLAN_NOT_UNIQUE",
            "the selected Study plan must own one exact SearchRun query",
        )
    query = variants[0].search_run_plan.query_document
    return LiveResearchApprovedQueryPlanScopeV1(
        query_plan_ref=query.query_plan_ref,
        query_plan_hash=query.query_plan_hash,
        product_terms=query.product_terms,
        application_terms=query.application_terms,
        published_after=query.published_after,
        published_before=query.published_before,
    )


def _load_provider_authority(
    *,
    handoff: LiveResearchHypothesisStudyHandoffV1,
    request: LiveResearchExactSearchPreparationRequestV1,
) -> tuple[SearchProviderBinding, SearchProviderAdmission]:
    binding_id = _uuid_ref(
        handoff.provider_binding_ref,
        prefix="search-provider-binding",
        field="provider_binding_ref",
    )
    admission_id = _uuid_ref(
        handoff.preparation_provider_admission_ref,
        prefix="search-provider-admission",
        field="provider_admission_ref",
    )
    binding = (
        SearchProviderBinding.objects.select_for_update()
        .filter(id=binding_id, organization_id=handoff.organization_id)
        .first()
    )
    admission = (
        SearchProviderAdmission.objects.select_for_update()
        .filter(id=admission_id, organization_id=handoff.organization_id)
        .first()
    )
    if binding is None or admission is None:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PROVIDER_AUTHORITY_NOT_FOUND",
            "the exact provider binding/admission refs were not found",
        )
    provider_snapshot = request.provider_snapshot
    terms_hash = binding.source_policy_document.get("terms_content_hash")
    if (
        binding.execution_mode != ExecutionMode.LIVE
        or binding.simulation
        or binding.provider_id != CNINFO_CANONICAL_SEARCH_PROVIDER_ID
        or binding.provider_version != CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION
        or search_provider_binding_fingerprint(binding) != handoff.provider_binding_fingerprint
        or binding.registry_snapshot_hash != handoff.provider_registry_hash
        or binding.capability_hash != handoff.provider_capabilities_hash
        or binding.source_policy_hash != handoff.source_policy_hash
        or binding.network_policy_hash != handoff.network_policy_hash
        or binding.response_receipt_key_id != handoff.response_receipt_key_id
        or binding.response_receipt_key_version != handoff.response_receipt_key_version
        or terms_hash != handoff.terms_content_hash
        or admission.provider_binding_id != binding.id
        or admission.execution_mode != ExecutionMode.LIVE
        or admission.simulation
        or admission.operation_scope != "SEARCH_ONLY"
        or admission.max_source_fetches != 0
        or admission.customer_side_effects
        or admission.customer_write_operations
        or admission.binding_fingerprint != handoff.provider_binding_fingerprint
        or admission.admission_hash != handoff.preparation_provider_admission_hash
        or provider_snapshot.binding_version != binding.binding_version
        or provider_snapshot.provider_id != binding.provider_id
        or provider_snapshot.provider_version != binding.provider_version
        or provider_snapshot.expires_at < handoff.study_expires_at
        or binding.expires_at is None
        or binding.expires_at < handoff.study_expires_at
        or admission.expires_at < handoff.study_expires_at
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_PROVIDER_AUTHORITY_MISMATCH",
            "the locked CNInfo binding/admission differs from the exact handoff",
        )
    return binding, admission


def _assert_official_virtual_preparation_provider(
    *,
    request: LiveResearchExactSearchPreparationRequestV1,
    handoff: LiveResearchHypothesisStudyHandoffV3 | None = None,
) -> None:
    """Rebuild the virtual bridge snapshot instead of treating it as ORM ref."""

    snapshot = request.provider_snapshot
    expected = build_live_research_official_provider_snapshot_v1(
        organization_id=request.authority.organization_id,
        regions=snapshot.regions,
        admitted_at=snapshot.admitted_at,
        expires_at=snapshot.expires_at,
        stage_call_limit=snapshot.stage_call_limit,
        receipt_key_version=snapshot.response_receipt_key_version,
        receipt_key_sha256=snapshot.response_receipt_key_sha256 or "",
    )
    if (
        snapshot != expected
        or request.provider_snapshot_hash != canonical_payload_hash(expected)
        or snapshot.provider_id != "cninfo-official-disclosure-lookup-v1"
        or snapshot.provider_version != LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1
        or not snapshot.provider_binding_ref.startswith("official-provider-binding:")
        or not snapshot.provider_admission_ref.startswith("official-provider-admission:")
        or snapshot.stage_cost_limit_micros != 0
        or snapshot.max_cost_micros_per_request != 0
        or snapshot.customer_side_effects
        or snapshot.customer_write_operations
        or snapshot.response_receipt_key_sha256 is None
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_VIRTUAL_PROVIDER_MISMATCH",
            "the exact preparation is not the frozen official virtual Provider snapshot",
        )
    if handoff is not None and (
        handoff.preparation_provider_snapshot_hash != request.provider_snapshot_hash
        or handoff.provider_binding_ref != snapshot.provider_binding_ref
        or handoff.provider_binding_fingerprint != snapshot.provider_binding_fingerprint
        or handoff.preparation_provider_admission_ref != snapshot.provider_admission_ref
        or handoff.preparation_provider_admission_hash != snapshot.provider_admission_hash
        or handoff.provider_registry_hash != snapshot.provider_registry_hash
        or handoff.provider_capabilities_hash != snapshot.provider_capabilities_hash
        or handoff.source_policy_hash != snapshot.source_policy_hash
        or handoff.network_policy_hash != snapshot.network_policy_hash
        or handoff.response_receipt_key_id != snapshot.response_receipt_key_id
        or handoff.response_receipt_key_version != snapshot.response_receipt_key_version
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_VIRTUAL_PROVIDER_MISMATCH",
            "the V3 preparation Provider lineage differs from the frozen TeamRun receipt",
        )


def _assert_canonical_study_provider_plan(
    *,
    provider: CninfoCanonicalSearchProviderV1,
    plan: LiveResearchCanonicalStudyProviderPlanV1,
) -> None:
    capabilities = provider.capabilities()
    policies = capabilities.source_policies
    if len(policies) != 1:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_CANONICAL_PROVIDER_MISMATCH",
            "the canonical Provider must expose one source policy",
        )
    policy = policies[0]
    if (
        capabilities.descriptor.provider_id != plan.provider_id
        or capabilities.descriptor.provider_version != plan.provider_version
        or capabilities.descriptor.supported_modes != (ProviderExecutionMode.LIVE,)
        or capabilities.descriptor.simulation
        or not capabilities.descriptor.network_access
        or capabilities.descriptor.customer_side_effects
        or capabilities.customer_write_operations
        or capabilities.response_receipt_key_id != plan.response_receipt_key_id
        or capabilities.response_receipt_key_version != plan.response_receipt_key_version
        or policy.source_id != plan.source_id
        or policy.terms_content_hash != plan.terms_content_hash
        or tuple(policy.regions) != plan.geographic_regions
        or policy.authorization_basis.value != plan.authorization_basis
        or policy.access_method.value != plan.access_method
        or policy.persisted_personal_data
        or provider.network_policy_hash() != plan.network_policy_hash
        or canonical_sha256(capabilities) != plan.provider_capabilities_hash
        or canonical_sha256(policy.model_dump(mode="json")) != plan.source_policy_hash
        or canonical_sha256([policy.model_dump(mode="json")]) != plan.source_policy_set_hash
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_CANONICAL_PROVIDER_MISMATCH",
            "the loaded canonical Provider differs from the hash-closed V3 plan",
        )


def _canonical_study_binding_version_v1(
    *,
    preparation_provider_snapshot_hash: str,
    study_plan_hash: str,
    terms_content_hash: str,
    network_policy_hash: str,
    provider_capabilities_hash: str,
    provider_registry_hash: str,
    source_policy_hash: str,
    source_policy_set_hash: str,
    response_receipt_key_id: str,
    response_receipt_key_version: str,
    geographic_regions: tuple[str, ...],
    binding_admitted_at: Any,
    binding_expires_at: Any,
) -> str:
    digest = canonical_sha256(
        {
            "schema_version": "showra.growth.canonical-study-binding-version.v1",
            "preparation_provider_snapshot_hash": preparation_provider_snapshot_hash,
            "study_plan_hash": study_plan_hash,
            "terms_content_hash": terms_content_hash,
            "network_policy_hash": network_policy_hash,
            "provider_capabilities_hash": provider_capabilities_hash,
            "provider_registry_hash": provider_registry_hash,
            "source_policy_hash": source_policy_hash,
            "source_policy_set_hash": source_policy_set_hash,
            "response_receipt_key_id": response_receipt_key_id,
            "response_receipt_key_version": response_receipt_key_version,
            "geographic_regions": list(geographic_regions),
            "binding_admitted_at": binding_admitted_at.isoformat(),
            "binding_expires_at": binding_expires_at.isoformat(),
        }
    )
    return f"{LIVE_RESEARCH_CANONICAL_STUDY_BINDING_VERSION_PREFIX_V1}:{digest[7:]}"


def _materialized_v2_extension_document(
    *,
    template: LiveResearchStudyScheduleTemplateV3,
    provider_binding_id: UUID,
    provider_binding_fingerprint: str,
    source_policy_hash: str,
    network_policy_hash: str,
) -> dict[str, object]:
    document = template.model_dump(
        mode="json",
        exclude={
            "extension_hash",
            "preparation_provider_snapshot_hash",
            "canonical_study_provider_plan_hash",
        },
    )
    document.update(
        {
            "schema_version": LIVE_RESEARCH_STUDY_SCHEDULE_EXTENSION_SCHEMA_V2,
            "provider_binding_ref": f"search-provider-binding:{provider_binding_id}",
            "provider_binding_fingerprint": provider_binding_fingerprint,
            "source_policy_hash": source_policy_hash,
            "network_policy_hash": network_policy_hash,
        }
    )
    return document


def _retirement_audits(
    *,
    organization_id: UUID,
    hypothesis_id: UUID,
) -> tuple[AuditEvent, ...]:
    return tuple(
        AuditEvent.objects.select_for_update().filter(
            organization_id=organization_id,
            action=LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1,
            entity_type="ProductMarketHypothesis",
            entity_id=hypothesis_id,
        )
    )


def _retire_superseded_lineage(
    *,
    organization: Organization,
    actor: Any,
    successor_mandate: GrowthMandate,
    handoff: LiveResearchHypothesisStudyHandoffV1,
) -> ProductMarketHypothesis | None:
    proof = handoff.superseded_lineage
    if proof is None:
        return None
    predecessor_version_text = proof.predecessor_mandate_ref.rsplit(":v", 1)[-1]
    try:
        predecessor_version = int(predecessor_version_text)
    except (TypeError, ValueError):
        _fail(
            "LIVE_HYPOTHESIS_RETIREMENT_REF_INVALID",
            "predecessor Mandate ref has no canonical version",
        )
    predecessor_id = _mandate_uuid(
        proof.predecessor_mandate_ref,
        version=predecessor_version,
        field="predecessor_mandate_ref",
    )
    hypothesis_id = _uuid_ref(
        proof.predecessor_hypothesis_ref,
        prefix="product-market-hypothesis",
        field="predecessor_hypothesis_ref",
    )
    predecessor = (
        GrowthMandate.objects.select_for_update()
        .filter(id=predecessor_id, organization=organization)
        .first()
    )
    hypothesis = (
        ProductMarketHypothesis.objects.select_for_update()
        .filter(id=hypothesis_id, organization=organization)
        .first()
    )
    if predecessor is None or hypothesis is None:
        _fail(
            "LIVE_HYPOTHESIS_RETIREMENT_LINEAGE_NOT_FOUND",
            "the explicit predecessor Mandate/Hypothesis was not found",
        )
    if (
        predecessor.status != MandateStatus.SUPERSEDED
        or successor_mandate.status != MandateStatus.ACTIVE
        or successor_mandate.supersedes_id != predecessor.id
        or successor_mandate.version <= predecessor.version
        or predecessor.organization_id != organization.id
        or predecessor.company_growth_team_id != successor_mandate.company_growth_team_id
        or predecessor.execution_mode != ExecutionMode.LIVE
        or successor_mandate.execution_mode != ExecutionMode.LIVE
        or mandate_content_hash(predecessor) != proof.predecessor_mandate_content_hash
        or hypothesis.team_id != successor_mandate.company_growth_team_id
        or hypothesis.mandate_id != predecessor.id
        or hypothesis.mandate_version != predecessor.version
        or hypothesis.execution_mode != ExecutionMode.LIVE
        or hypothesis.simulation
        or hypothesis.scenario_id is not None
        or hypothesis.content_hash != proof.predecessor_hypothesis_content_hash
        or hypothesis.version != proof.predecessor_hypothesis_version
    ):
        _fail(
            "LIVE_HYPOTHESIS_RETIREMENT_LINEAGE_MISMATCH",
            "only the direct, exact superseded LIVE lineage can be retired",
        )

    bindings = tuple(
        TeamRuntimeBinding.objects.select_for_update()
        .filter(
            organization=organization,
            team_id=successor_mandate.company_growth_team_id,
            mandate=predecessor,
            mandate_version=predecessor.version,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        .order_by("activation_epoch", "id")
    )
    proof_by_binding_id = {
        _uuid_ref(
            item.runtime_binding_ref,
            prefix="runtime-binding",
            field="retirement.runtime_binding_ref",
        ): item
        for item in proof.runtime_stop_proofs
    }
    if not bindings or {item.id for item in bindings} != set(proof_by_binding_id):
        _fail(
            "LIVE_HYPOTHESIS_RETIREMENT_STOP_SET_MISMATCH",
            "the handoff must enumerate every old runtime binding exactly once",
        )
    for binding in bindings:
        stop = proof_by_binding_id[binding.id]
        command_id = _uuid_ref(
            stop.stop_command_ref,
            prefix="runtime-command",
            field="retirement.stop_command_ref",
        )
        command = (
            RuntimeCommand.objects.select_for_update()
            .filter(id=command_id, organization=organization)
            .first()
        )
        if (
            command is None
            or binding.desired_state != RuntimeDesiredState.STOPPED
            or binding.observed_state != RuntimeObservedState.STOPPED
            or binding.stopped_at is None
            or binding.stopped_at != stop.binding_stopped_at
            or binding.activation_epoch != stop.activation_epoch
            or binding.generation != stop.generation
            or command.team_id != binding.team_id
            or command.runtime_binding_id != binding.id
            or command.command_type != RuntimeCommandType.STOP
            or command.status != RuntimeCommandStatus.APPLIED
            or command.target_generation != binding.generation
            or command.expected_state != RuntimeObservedState.STOPPED
            or command.request_hash != stop.stop_command_request_hash
            or command.domain_revision != stop.stop_command_domain_revision
            or command.applied_at is None
            or command.applied_at != stop.stop_command_applied_at
            or command.execution_mode != ExecutionMode.LIVE
            or command.simulation
        ):
            _fail(
                "LIVE_HYPOTHESIS_RETIREMENT_STOP_PROOF_INVALID",
                "one old binding lacks its exact APPLIED STOP proof",
            )

    audits = _retirement_audits(
        organization_id=organization.id,
        hypothesis_id=hypothesis.id,
    )
    exact_audits = tuple(
        row
        for row in audits
        if isinstance(row.after, dict)
        and row.after.get("handoff_hash") == handoff.handoff_hash
        and row.after.get("successor_mandate_ref") == handoff.successor_mandate_ref
    )
    if hypothesis.status == ProductMarketHypothesisStatus.STALE:
        if (
            LIVE_RESEARCH_SUPERSEDED_REASON_V1 not in hypothesis.stale_reason_codes
            or len(audits) != 1
            or len(exact_audits) != 1
        ):
            _fail(
                "LIVE_HYPOTHESIS_RETIREMENT_REPLAY_INVALID",
                "a stale predecessor can only replay its own exact retirement audit",
            )
        backlog = (
            OpportunityBacklogItem.objects.select_for_update().filter(hypothesis=hypothesis).first()
        )
        if backlog is not None and (
            LIVE_RESEARCH_SUPERSEDED_REASON_V1 not in backlog.blocked_reason_codes
        ):
            _fail(
                "LIVE_HYPOTHESIS_RETIREMENT_REPLAY_INVALID",
                "the predecessor backlog retirement reason drifted",
            )
        return hypothesis
    if (
        hypothesis.status != proof.predecessor_hypothesis_status
        or hypothesis.status
        not in {
            ProductMarketHypothesisStatus.SELECTED,
            ProductMarketHypothesisStatus.TESTING,
        }
        or audits
    ):
        _fail(
            "LIVE_HYPOTHESIS_RETIREMENT_STATE_INVALID",
            "the predecessor must still own the exact SELECTED/TESTING state",
        )

    before = {
        "status": hypothesis.status,
        "stale_reason_codes": list(hypothesis.stale_reason_codes),
    }
    hypothesis.status = ProductMarketHypothesisStatus.STALE
    hypothesis.stale_reason_codes = list(
        dict.fromkeys((*hypothesis.stale_reason_codes, LIVE_RESEARCH_SUPERSEDED_REASON_V1))
    )
    hypothesis.save(update_fields=["status", "stale_reason_codes", "updated_at"])
    backlog = (
        OpportunityBacklogItem.objects.select_for_update().filter(hypothesis=hypothesis).first()
    )
    if backlog is not None and (
        LIVE_RESEARCH_SUPERSEDED_REASON_V1 not in backlog.blocked_reason_codes
    ):
        backlog.blocked_reason_codes = [
            *backlog.blocked_reason_codes,
            LIVE_RESEARCH_SUPERSEDED_REASON_V1,
        ]
        backlog.save(update_fields=["blocked_reason_codes", "updated_at"])
    AuditEvent.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor.id),
        action=LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1,
        entity_type="ProductMarketHypothesis",
        entity_id=hypothesis.id,
        before=before,
        after={
            "schema_version": "showra.growth.superseded-hypothesis-retirement.v1",
            "handoff_hash": handoff.handoff_hash,
            "predecessor_mandate_ref": proof.predecessor_mandate_ref,
            "successor_mandate_ref": handoff.successor_mandate_ref,
            "status": ProductMarketHypothesisStatus.STALE,
            "stale_reason_codes": hypothesis.stale_reason_codes,
            "runtime_stop_proof_count": len(bindings),
            "customer_side_effects": False,
        },
        request_id=handoff.request_id,
    )
    return hypothesis


def _assert_application_result(
    *,
    result: LiveResearchHypothesisApplicationResultV1,
    handoff: LiveResearchHypothesisStudyHandoffV1,
    entry: LiveResearchExactSearchPreparationLedgerEntryV1,
) -> None:
    receipt = result.receipt
    hypothesis = result.hypothesis
    if (
        receipt.research_team_run_ref != handoff.research_team_run_ref
        or receipt.exact_preparation_ref != handoff.exact_preparation_ref
        or receipt.exact_preparation_receipt_hash != handoff.exact_preparation_receipt_hash
        or receipt.exact_preparation_request_hash != handoff.exact_preparation_request_hash
        or receipt.proposal_artifact_ref != handoff.proposal_artifact_ref
        or receipt.proposal_application_ref != handoff.proposal_application_ref
        or receipt.growth_selection_artifact_ref != handoff.growth_selection_artifact_ref
        or receipt.growth_selection_application_ref != handoff.growth_selection_application_ref
        or receipt.hypothesis_ref != f"product-market-hypothesis:{hypothesis.id}"
        or receipt.hypothesis_content_hash != hypothesis.content_hash
        or hypothesis.status != ProductMarketHypothesisStatus.SELECTED
        or hypothesis.mandate_id
        != _mandate_uuid(
            handoff.successor_mandate_ref,
            version=handoff.successor_mandate_version,
            field="successor_mandate_ref",
        )
        or hypothesis.mandate_version != handoff.successor_mandate_version
        or hypothesis.target_account_type != handoff.target_account_type
        or hypothesis.geographic_region not in handoff.geographic_regions
        or entry.preparation_receipt.hypothesis_preparation is None
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_APPLICATION_MISMATCH",
            "the applied Hypothesis does not match the frozen exact handoff",
        )


def _assert_study_result(
    *,
    result: CninfoCanonicalPreparationRefsV1,
    application: LiveResearchHypothesisApplicationResultV1,
    handoff: LiveResearchHypothesisStudyHandoffV1,
) -> None:
    study_admission = (
        SearchProviderAdmission.objects.select_for_update()
        .filter(
            id=result.provider_admission_id,
            organization_id=handoff.organization_id,
        )
        .first()
    )
    study_row = (
        LiveShadowStudy.objects.select_for_update()
        .filter(id=result.study_id, organization_id=handoff.organization_id)
        .first()
    )
    study_binding = (
        SearchProviderBinding.objects.select_for_update()
        .filter(id=result.provider_binding_id, organization_id=handoff.organization_id)
        .first()
    )
    expected_extension_document: dict[str, object] = {}
    expected_extension_hash = ""
    expected_round_count = 1
    expected_provider_binding_id: UUID | None = None
    expected_provider_fingerprint = handoff.provider_binding_fingerprint
    expected_registry_hash = handoff.provider_registry_hash
    expected_capabilities_hash = handoff.provider_capabilities_hash
    expected_source_policy_hash = handoff.source_policy_hash
    expected_network_policy_hash = handoff.network_policy_hash
    if isinstance(handoff, LiveResearchHypothesisStudyHandoffV3):
        if study_binding is None:
            _fail(
                "LIVE_HYPOTHESIS_STUDY_RESULT_MISMATCH",
                "the canonical Study binding is missing",
            )
        expected_provider_binding_id = study_binding.id
        expected_provider_fingerprint = search_provider_binding_fingerprint(study_binding)
        plan = handoff.canonical_study_provider_plan
        expected_registry_hash = plan.provider_registry_hash
        expected_capabilities_hash = plan.provider_capabilities_hash
        expected_source_policy_hash = plan.source_policy_hash
        expected_network_policy_hash = plan.network_policy_hash
        expected_extension_document = _materialized_v2_extension_document(
            template=handoff.study_schedule_extension,
            provider_binding_id=study_binding.id,
            provider_binding_fingerprint=expected_provider_fingerprint,
            source_policy_hash=expected_source_policy_hash,
            network_policy_hash=expected_network_policy_hash,
        )
        expected_extension_hash = canonical_sha256(expected_extension_document)
        expected_round_count = 2
    elif isinstance(handoff, LiveResearchHypothesisStudyHandoffV2):
        expected_extension_document = handoff.study_schedule_extension.model_dump(
            mode="json",
            exclude={"extension_hash"},
        )
        expected_extension_hash = handoff.study_schedule_extension.extension_hash
        expected_round_count = 2
        expected_provider_binding_id = _uuid_ref(
            handoff.provider_binding_ref,
            prefix="search-provider-binding",
            field="provider_binding_ref",
        )
    else:
        expected_provider_binding_id = _uuid_ref(
            handoff.provider_binding_ref,
            prefix="search-provider-binding",
            field="provider_binding_ref",
        )
    v3_binding_mismatch = False
    if isinstance(handoff, LiveResearchHypothesisStudyHandoffV3):
        plan = handoff.canonical_study_provider_plan
        v3_binding_mismatch = any(
            (
                study_binding.provider_id != plan.provider_id,
                study_binding.provider_version != plan.provider_version,
                study_binding.binding_version != plan.binding_version,
                study_binding.source_id != plan.source_id,
                study_binding.source_policy_document.get("terms_content_hash")
                != plan.terms_content_hash,
                study_binding.source_policy_hash != plan.source_policy_hash,
                study_binding.source_policy_set_hash != plan.source_policy_set_hash,
                study_binding.capability_hash != plan.provider_capabilities_hash,
                study_binding.registry_snapshot_hash != plan.provider_registry_hash,
                study_binding.network_policy_hash != plan.network_policy_hash,
                study_binding.response_receipt_key_id != plan.response_receipt_key_id,
                study_binding.response_receipt_key_version != plan.response_receipt_key_version,
                study_binding.admitted_at != plan.binding_admitted_at,
                study_binding.expires_at != plan.binding_expires_at,
                study_binding.execution_mode != ExecutionMode.LIVE,
                study_binding.simulation,
                study_binding.customer_side_effects,
                study_binding.customer_write_operations,
                study_binding.persisted_personal_data,
            )
        )
    if (
        study_admission is None
        or study_row is None
        or study_binding is None
        or v3_binding_mismatch
        or result.organization_id != handoff.organization_id
        or result.provider_binding_id != expected_provider_binding_id
        or result.provider_binding_fingerprint != expected_provider_fingerprint
        or result.provider_registry_hash != expected_registry_hash
        or result.provider_capabilities_hash != expected_capabilities_hash
        or result.source_policy_hash != expected_source_policy_hash
        or result.network_policy_hash != expected_network_policy_hash
        or study_admission.provider_binding_id != result.provider_binding_id
        or study_admission.admission_key != handoff.study_admission_key
        or study_admission.issuer_id != handoff.study_admission_issuer_id
        or study_admission.expires_at != handoff.study_admission_expires_at
        or study_admission.request_limit_per_minute != handoff.study_request_limit_per_minute
        or study_admission.reservation_ttl_seconds != handoff.study_reservation_ttl_seconds
        or study_admission.cost_limit_micros_per_minute != 0
        or study_admission.max_cost_micros_per_request != 0
        or study_admission.max_source_fetches != 0
        or study_admission.customer_side_effects
        or study_admission.customer_write_operations
        or result.provider_admission_hash != study_admission.admission_hash
        or result.study_key != handoff.study_key
        or result.study_planned_round_count != expected_round_count
        or result.study_multiround_authority_hash != expected_extension_hash
        or study_row.planned_round_count != expected_round_count
        or study_row.multiround_authority_document != expected_extension_document
        or study_row.multiround_authority_hash != expected_extension_hash
        or result.product_market_hypothesis_id != application.hypothesis.id
        or result.product_market_hypothesis_hash != application.hypothesis.content_hash
        or result.mandate_id
        != _mandate_uuid(
            handoff.successor_mandate_ref,
            version=handoff.successor_mandate_version,
            field="successor_mandate_ref",
        )
        or result.mandate_version != handoff.successor_mandate_version
        or result.runtime_binding_id
        != _uuid_ref(
            handoff.runtime_binding_ref,
            prefix="runtime-binding",
            field="runtime_binding_ref",
        )
        or result.runtime_activation_epoch != handoff.runtime_activation_epoch
        or result.runtime_generation != handoff.runtime_generation
        or any(
            (
                result.provider_call_count,
                result.source_fetch_count,
                result.customer_side_effect_count,
                result.external_write_count,
            )
        )
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_RESULT_MISMATCH",
            "the BOUND Study result crossed the exact handoff",
        )


def _validated_build_request(
    value: (
        LiveResearchHypothesisStudyHandoffBuildRequestV1
        | LiveResearchHypothesisStudyHandoffBuildRequestV2
        | LiveResearchHypothesisStudyHandoffBuildRequestV3
        | LiveResearchHypothesisStudyHandoffBuildRequestV4
        | Mapping[str, object]
    ),
) -> (
    LiveResearchHypothesisStudyHandoffBuildRequestV1
    | LiveResearchHypothesisStudyHandoffBuildRequestV2
    | LiveResearchHypothesisStudyHandoffBuildRequestV3
    | LiveResearchHypothesisStudyHandoffBuildRequestV4
):
    try:
        schema_version = (
            value.schema_version
            if isinstance(value, LiveResearchHypothesisStudyHandoffBuildRequestV1)
            else value.get("schema_version")
        )
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V4:
            return LiveResearchHypothesisStudyHandoffBuildRequestV4.model_validate(value)
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V3:
            return LiveResearchHypothesisStudyHandoffBuildRequestV3.model_validate(value)
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V2:
            return LiveResearchHypothesisStudyHandoffBuildRequestV2.model_validate(value)
        if schema_version == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V1:
            return LiveResearchHypothesisStudyHandoffBuildRequestV1.model_validate(value)
        raise ValueError("unsupported hypothesis/Study build schema")
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_HYPOTHESIS_STUDY_BUILD_INPUT_INVALID",
            "the small explicit build request failed its strict contract",
        ) from exc


@transaction.atomic
def _build_live_research_hypothesis_study_handoff(
    *,
    request: (
        LiveResearchHypothesisStudyHandoffBuildRequestV1
        | LiveResearchHypothesisStudyHandoffBuildRequestV2
        | LiveResearchHypothesisStudyHandoffBuildRequestV3
        | LiveResearchHypothesisStudyHandoffBuildRequestV4
        | Mapping[str, object]
    ),
) -> (
    LiveResearchHypothesisStudyHandoffV1
    | LiveResearchHypothesisStudyHandoffV2
    | LiveResearchHypothesisStudyHandoffV3
    | LiveResearchHypothesisStudyHandoffV4
):
    """Read and lock one explicit graph, then project its full hash-closed handoff.

    The function performs no write and never chooses a row by recency.  An
    omitted preparation/Study selector is accepted only when the explicitly
    named TeamRun contains exactly one deterministic candidate.
    """

    build = _validated_build_request(request)
    organization = Organization.objects.select_for_update().filter(id=build.organization_id).first()
    actor = get_user_model().objects.filter(id=build.actor_id).first()
    team_run = (
        TeamRun.objects.select_for_update()
        .select_related("team", "mandate", "runtime_binding")
        .filter(
            id=build.research_team_run_id,
            organization_id=build.organization_id,
        )
        .first()
    )
    if organization is None or actor is None or team_run is None:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_SUBJECT_NOT_FOUND",
            "organization, actor, or explicit TeamRun was not found",
        )
    exact_request, entry, study_plan = _load_exact_preparation(
        team_run=team_run,
        preparation_receipt_hash=build.exact_preparation_receipt_hash,
        study_variant_id=build.study_variant_id,
        study_plan_ref=build.study_plan_ref,
        study_plan_hash=build.study_plan_hash,
    )
    hypothesis_plan = entry.preparation_receipt.hypothesis_preparation
    assert hypothesis_plan is not None
    variants = tuple(
        variant
        for variant in entry.preparation_receipt.variant_plans
        if variant.study_plan == study_plan
    )
    if len(variants) != 1:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_PLAN_NOT_UNIQUE",
            "the selected Study plan has no unique variant",
        )
    variant = variants[0]
    if (
        exact_request.risk_review.decision.value != "ALLOW"
        or variant.variant_id not in exact_request.risk_review.reviewed_variant_ids
        or variant.variant_id in exact_request.risk_review.blocked_variant_ids
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_EXTENSION_RISK_NOT_ALLOWED",
            "the V2 follow-up capacity requires the exact ALLOW risk application",
        )
    authority = exact_request.authority
    successor = (
        GrowthMandate.objects.select_for_update()
        .filter(id=team_run.mandate_id, organization=organization)
        .first()
    )
    predecessor_hypothesis = (
        ProductMarketHypothesis.objects.select_for_update()
        .select_related("mandate")
        .filter(
            id=build.predecessor_hypothesis_id,
            organization=organization,
        )
        .first()
    )
    if successor is None or predecessor_hypothesis is None:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_LINEAGE_NOT_FOUND",
            "successor Mandate or predecessor Hypothesis was not found",
        )
    predecessor = predecessor_hypothesis.mandate
    if (
        successor.status != MandateStatus.ACTIVE
        or successor.supersedes_id != predecessor.id
        or predecessor.status != MandateStatus.SUPERSEDED
        or successor.company_growth_team_id != predecessor_hypothesis.team_id
        or successor.version <= predecessor.version
        or authority.mandate_ref != f"growth-mandate:{successor.id}:v{successor.version}"
        or authority.mandate_content_hash != mandate_content_hash(successor)
        or authority.runtime_binding_id != f"runtime-binding:{team_run.runtime_binding_id}"
        or authority.team_run_id != f"team-run:{team_run.id}"
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
        or team_run.scenario_id is not None
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_LINEAGE_MISMATCH",
            "the explicit TeamRun is not the direct ACTIVE successor of the predecessor",
        )

    bindings = tuple(
        TeamRuntimeBinding.objects.select_for_update()
        .filter(
            organization=organization,
            team_id=successor.company_growth_team_id,
            mandate=predecessor,
            mandate_version=predecessor.version,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        .order_by("activation_epoch", "id")
    )
    commands = tuple(
        RuntimeCommand.objects.select_for_update(of=("self",))
        .filter(
            id__in=build.stop_command_ids,
            organization=organization,
        )
        .order_by("runtime_binding__activation_epoch", "id")
    )
    command_by_binding = {
        command.runtime_binding_id: command
        for command in commands
        if command.runtime_binding_id is not None
    }
    if (
        not bindings
        or len(commands) != len(build.stop_command_ids)
        or len(command_by_binding) != len(commands)
        or {binding.id for binding in bindings} != set(command_by_binding)
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_STOP_SET_MISMATCH",
            "explicit STOP command ids must cover every predecessor binding exactly once",
        )
    stop_proofs: list[dict[str, object]] = []
    for binding in bindings:
        command = command_by_binding[binding.id]
        if (
            binding.desired_state != RuntimeDesiredState.STOPPED
            or binding.observed_state != RuntimeObservedState.STOPPED
            or binding.stopped_at is None
            or command.command_type != RuntimeCommandType.STOP
            or command.status != RuntimeCommandStatus.APPLIED
            or command.runtime_binding_id != binding.id
            or command.target_generation != binding.generation
            or command.expected_state != RuntimeObservedState.STOPPED
            or command.applied_at is None
            or command.execution_mode != ExecutionMode.LIVE
            or command.simulation
        ):
            _fail(
                "LIVE_HYPOTHESIS_STUDY_BUILD_STOP_PROOF_INVALID",
                "one explicit predecessor STOP command is not fully applied",
            )
        stop_proofs.append(
            {
                "runtime_binding_ref": f"runtime-binding:{binding.id}",
                "activation_epoch": binding.activation_epoch,
                "generation": binding.generation,
                "binding_stopped_at": binding.stopped_at,
                "stop_command_ref": f"runtime-command:{command.id}",
                "stop_command_request_hash": command.request_hash,
                "stop_command_domain_revision": command.domain_revision,
                "stop_command_applied_at": command.applied_at,
            }
        )

    prior_status = predecessor_hypothesis.status
    retirement_audit: AuditEvent | None = None
    if prior_status == ProductMarketHypothesisStatus.STALE:
        audits = _retirement_audits(
            organization_id=organization.id,
            hypothesis_id=predecessor_hypothesis.id,
        )
        matching = tuple(
            row
            for row in audits
            if isinstance(row.before, dict)
            and row.before.get("status")
            in {
                ProductMarketHypothesisStatus.SELECTED,
                ProductMarketHypothesisStatus.TESTING,
            }
            and isinstance(row.after, dict)
            and row.after.get("successor_mandate_ref") == authority.mandate_ref
        )
        if len(audits) != 1 or len(matching) != 1:
            _fail(
                "LIVE_HYPOTHESIS_STUDY_BUILD_RETIREMENT_REPLAY_INVALID",
                "a stale predecessor lacks its unique exact retirement audit",
            )
        retirement_audit = matching[0]
        prior_status = retirement_audit.before["status"]
    elif prior_status not in {
        ProductMarketHypothesisStatus.SELECTED,
        ProductMarketHypothesisStatus.TESTING,
    }:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_RETIREMENT_STATE_INVALID",
            "the predecessor does not own a retireable selection",
        )

    provider_snapshot = exact_request.provider_snapshot
    try:
        cycle_authority = official_research_cycle_authority_from_scope_v1(successor.portfolio_scope)
    except ValueError as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_HYPOTHESIS_STUDY_BUILD_OFFICIAL_CYCLE_AUTHORITY_INVALID",
            "the successor Mandate lacks its exact official research-cycle authority",
        ) from exc
    if cycle_authority.max_rounds < 2 or cycle_authority.max_search_calls_total < 2:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_OFFICIAL_CYCLE_BUDGET_EXCEEDED",
            "the successor Mandate does not authorize two official Search rounds",
        )
    canonical_provider_plan: LiveResearchCanonicalStudyProviderPlanV1 | None = None
    if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV3):
        _assert_official_virtual_preparation_provider(request=exact_request)
        terms_content_hash = LIVE_RESEARCH_OFFICIAL_TERMS_CONTENT_HASH_V1
    else:
        binding_id = _uuid_ref(
            provider_snapshot.provider_binding_ref,
            prefix="search-provider-binding",
            field="provider_snapshot.provider_binding_ref",
        )
        admission_id = _uuid_ref(
            provider_snapshot.provider_admission_ref,
            prefix="search-provider-admission",
            field="provider_snapshot.provider_admission_ref",
        )
        provider_binding = (
            SearchProviderBinding.objects.select_for_update()
            .filter(id=binding_id, organization=organization)
            .first()
        )
        preparation_admission = (
            SearchProviderAdmission.objects.select_for_update()
            .filter(id=admission_id, organization=organization)
            .first()
        )
        if provider_binding is None or preparation_admission is None:
            _fail(
                "LIVE_HYPOTHESIS_STUDY_BUILD_PROVIDER_NOT_FOUND",
                "the exact preparation provider authority was not found",
            )
        terms_content_hash = provider_binding.source_policy_document.get("terms_content_hash")
        if (
            not isinstance(terms_content_hash, str)
            or preparation_admission.provider_binding_id != provider_binding.id
            or search_provider_binding_fingerprint(provider_binding)
            != provider_snapshot.provider_binding_fingerprint
            or preparation_admission.admission_hash != provider_snapshot.provider_admission_hash
        ):
            _fail(
                "LIVE_HYPOTHESIS_STUDY_BUILD_PROVIDER_MISMATCH",
                "the exact preparation provider authority drifted",
            )
    requested_study_expires_at = study_plan.scheduled_for + (
        LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1
        if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV4)
        else timedelta(hours=1)
    )
    window_ceilings = [
        requested_study_expires_at,
        provider_snapshot.expires_at,
    ]
    if successor.expires_at is not None:
        window_ceilings.append(successor.expires_at)
    study_expires_at = min(window_ceilings)
    if study_expires_at <= study_plan.scheduled_for:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_WINDOW_EXPIRED",
            "the frozen Study plan no longer has a positive authority window",
        )
    if (
        isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV4)
        and study_expires_at != requested_study_expires_at
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_EVIDENCE_PAGE_WINDOW_INSUFFICIENT",
            "Provider and Mandate authority must cover the full four-hour evidence/page window",
        )
    if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV3):
        canonical_capabilities = build_cninfo_canonical_search_capabilities_v1(
            response_receipt_key_id=provider_snapshot.response_receipt_key_id,
            response_receipt_key_version=provider_snapshot.response_receipt_key_version,
            terms_content_hash=terms_content_hash,
            regions=hypothesis_plan.geographic_regions,
        )
        canonical_policy_document = canonical_capabilities.source_policies[0].model_dump(
            mode="json"
        )
        canonical_capabilities_hash = canonical_sha256(canonical_capabilities)
        canonical_source_policy_hash = canonical_sha256(canonical_policy_document)
        canonical_source_policy_set_hash = canonical_sha256([canonical_policy_document])
        canonical_registration = ProviderRegistrationRecord(
            provider_id=CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
            provider_version=CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
            provider_kind=ProviderKind.SEARCH,
            capabilities_hash=canonical_capabilities_hash,
        )
        canonical_registry_hash = canonical_sha256(
            {
                "execution_mode": "LIVE",
                "live_send_enabled": False,
                "sealed": True,
                "registrations": [canonical_registration.model_dump(mode="json")],
                "registry_purpose": "LIVE_SHADOW_READ_ONLY",
                "source_policy_set_hash": canonical_source_policy_set_hash,
                "source_fetch_policy_set_hash": None,
                "source_fetch_admission_set_hash": None,
                "network_policy_hash": provider_snapshot.network_policy_hash,
            }
        )
        binding_version = _canonical_study_binding_version_v1(
            preparation_provider_snapshot_hash=exact_request.provider_snapshot_hash,
            study_plan_hash=study_plan.study_plan_hash,
            terms_content_hash=terms_content_hash,
            network_policy_hash=provider_snapshot.network_policy_hash,
            provider_capabilities_hash=canonical_capabilities_hash,
            provider_registry_hash=canonical_registry_hash,
            source_policy_hash=canonical_source_policy_hash,
            source_policy_set_hash=canonical_source_policy_set_hash,
            response_receipt_key_id=provider_snapshot.response_receipt_key_id,
            response_receipt_key_version=provider_snapshot.response_receipt_key_version,
            geographic_regions=hypothesis_plan.geographic_regions,
            binding_admitted_at=study_plan.scheduled_for,
            binding_expires_at=study_expires_at,
        )
        plan_document: dict[str, object] = {
            "schema_version": "showra.growth.canonical-study-provider-plan.v1",
            "provider_id": CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
            "provider_version": CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
            "binding_version": binding_version,
            "source_id": "cninfo-official-disclosure",
            "terms_content_hash": terms_content_hash,
            "network_policy_hash": provider_snapshot.network_policy_hash,
            "provider_capabilities_hash": canonical_capabilities_hash,
            "provider_registry_hash": canonical_registry_hash,
            "source_policy_hash": canonical_source_policy_hash,
            "source_policy_set_hash": canonical_source_policy_set_hash,
            "response_receipt_key_id": provider_snapshot.response_receipt_key_id,
            "response_receipt_key_version": provider_snapshot.response_receipt_key_version,
            "geographic_regions": hypothesis_plan.geographic_regions,
            "binding_admitted_at": study_plan.scheduled_for,
            "binding_expires_at": study_expires_at,
            "authorization_basis": "PUBLIC_CORPORATE",
            "access_method": "OFFICIAL_PUBLIC_API",
            "operation_scope": "SEARCH_ONLY",
            "max_source_fetches": 0,
            "budget_limit_micros": 0,
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }
        plan_document["plan_hash"] = canonical_sha256(plan_document)
        canonical_provider_plan = LiveResearchCanonicalStudyProviderPlanV1.model_validate(
            plan_document
        )
    scheduled_rounds = (
        build.scheduled_rounds
        if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV2)
        else (study_plan.scheduled_for,)
    )
    if scheduled_rounds[0] != study_plan.scheduled_for or any(
        not study_plan.scheduled_for <= scheduled_for < study_expires_at
        for scheduled_for in scheduled_rounds
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_SCHEDULE_MISMATCH",
            "the explicit rounds must begin at the frozen Study plan and stay in-window",
        )
    suffix = f"{entry.preparation_receipt_hash[:16]}:{study_plan.study_plan_hash[:16]}"
    document: dict[str, object] = {
        "schema_version": (
            LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V4
            if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV4)
            else (
                LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V3
                if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV3)
                else (
                    LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V2
                    if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV2)
                    else LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V1
                )
            )
        ),
        "organization_id": str(organization.id),
        "actor_id": actor.id,
        "request_id": build.request_id,
        "research_team_run_ref": f"team-run:{team_run.id}",
        "exact_preparation_ref": entry.preparation_ref,
        "exact_preparation_receipt_hash": entry.preparation_receipt_hash,
        "exact_preparation_request_hash": entry.request_hash,
        "product_truth_receipt_hash": exact_request.product_truth_receipt_hash,
        "product_truth_materialization_team_run_ref": (
            exact_request.product_truth_receipt.materialization_team_run_ref
        ),
        "successor_mandate_ref": authority.mandate_ref,
        "successor_mandate_version": authority.mandate_version,
        "successor_mandate_content_hash": authority.mandate_content_hash,
        "runtime_binding_ref": authority.runtime_binding_id,
        "runtime_activation_epoch": authority.activation_epoch,
        "runtime_generation": authority.binding_generation,
        "portfolio_snapshot_ref": hypothesis_plan.portfolio_snapshot_ref,
        "portfolio_snapshot_hash": hypothesis_plan.portfolio_snapshot_hash,
        "catalog_product_ref": hypothesis_plan.catalog_product_ref,
        "product_snapshot_ref": hypothesis_plan.product_snapshot_ref,
        "product_snapshot_hash": hypothesis_plan.product_snapshot_hash,
        "promotion_assessment_ref": hypothesis_plan.promotion_assessment_ref,
        "promotion_assessment_hash": hypothesis_plan.promotion_assessment_hash,
        "target_account_type": hypothesis_plan.target_account_type,
        "geographic_regions": hypothesis_plan.geographic_regions,
        "proposal_artifact_ref": hypothesis_plan.proposal_artifact_ref,
        "proposal_artifact_hash": hypothesis_plan.proposal_artifact_hash,
        "proposal_application_ref": hypothesis_plan.proposal_application_ref,
        "proposal_application_hash": hypothesis_plan.proposal_application_hash,
        "growth_selection_artifact_ref": (hypothesis_plan.growth_selection_artifact_ref),
        "growth_selection_artifact_hash": (hypothesis_plan.growth_selection_artifact_hash),
        "growth_selection_application_ref": (hypothesis_plan.growth_selection_application_ref),
        "growth_selection_application_hash": (hypothesis_plan.growth_selection_application_hash),
        "study_variant_id": variant.variant_id,
        "study_plan_ref": study_plan.study_plan_ref,
        "study_plan_hash": study_plan.study_plan_hash,
        "query_plan_artifact_ref": study_plan.query_plan_artifact_ref,
        "query_plan_artifact_hash": study_plan.query_plan_artifact_hash,
        "query_plan_application_ref": study_plan.query_plan_application_ref,
        "query_plan_application_hash": study_plan.query_plan_application_hash,
        "risk_review_artifact_ref": study_plan.risk_review_artifact_ref,
        "risk_review_hash": study_plan.risk_review_hash,
        "risk_review_application_ref": study_plan.risk_review_application_ref,
        "risk_review_application_hash": study_plan.risk_review_application_hash,
        "provider_binding_ref": provider_snapshot.provider_binding_ref,
        "provider_binding_fingerprint": provider_snapshot.provider_binding_fingerprint,
        "preparation_provider_admission_ref": (provider_snapshot.provider_admission_ref),
        "preparation_provider_admission_hash": (provider_snapshot.provider_admission_hash),
        "provider_registry_hash": provider_snapshot.provider_registry_hash,
        "provider_capabilities_hash": provider_snapshot.provider_capabilities_hash,
        "source_policy_hash": provider_snapshot.source_policy_hash,
        "network_policy_hash": provider_snapshot.network_policy_hash,
        "response_receipt_key_id": provider_snapshot.response_receipt_key_id,
        "response_receipt_key_version": provider_snapshot.response_receipt_key_version,
        "terms_content_hash": terms_content_hash,
        "study_admission_key": f"cninfo-bound-study-admission:{team_run.id}:{suffix}",
        "study_admission_issuer_id": LIVE_RESEARCH_BOUND_STUDY_ADMISSION_ISSUER_V1,
        "study_admission_expires_at": study_expires_at,
        "study_request_limit_per_minute": min(
            provider_snapshot.stage_call_limit,
            10,
        ),
        "study_reservation_ttl_seconds": 30,
        "study_key": f"cninfo-bound-study:{team_run.id}:{suffix}",
        "study_admitted_at": study_plan.scheduled_for,
        "study_expires_at": study_expires_at,
        "scheduled_for": study_plan.scheduled_for,
        "initial_query_strategy_hash": study_plan.initial_query_strategy_hash,
        "superseded_lineage": {
            "predecessor_mandate_ref": (f"growth-mandate:{predecessor.id}:v{predecessor.version}"),
            "predecessor_mandate_content_hash": mandate_content_hash(predecessor),
            "predecessor_hypothesis_ref": (
                f"product-market-hypothesis:{predecessor_hypothesis.id}"
            ),
            "predecessor_hypothesis_content_hash": predecessor_hypothesis.content_hash,
            "predecessor_hypothesis_version": predecessor_hypothesis.version,
            "predecessor_hypothesis_status": prior_status,
            "runtime_stop_proofs": stop_proofs,
        },
    }
    if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV3):
        assert canonical_provider_plan is not None
        document["preparation_provider_snapshot_hash"] = exact_request.provider_snapshot_hash
        document["canonical_study_provider_plan"] = canonical_provider_plan.model_dump(mode="json")
    if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV4):
        document["authority_window_policy_version"] = LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_POLICY_V1
        approved_scope = _approved_query_plan_scope_v1(
            entry=entry,
            study_plan=study_plan,
        )
        approved_scope_document = approved_scope.model_dump(mode="json")
        document["approved_query_plan_scope_document"] = approved_scope_document
        document["approved_query_plan_scope_hash"] = canonical_sha256(approved_scope_document)
    if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV2):
        extension_document: dict[str, object] = {
            "schema_version": (
                LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V4
                if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV4)
                else (
                    LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V3
                    if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV3)
                    else LIVE_RESEARCH_STUDY_SCHEDULE_EXTENSION_SCHEMA_V2
                )
            ),
            "authority_ref": (
                f"cninfo-multiround-authority:{team_run.id}:{study_plan.study_plan_hash[:16]}"
            ),
            "base_exact_preparation_ref": entry.preparation_ref,
            "base_exact_preparation_receipt_hash": entry.preparation_receipt_hash,
            "base_exact_preparation_request_hash": entry.request_hash,
            "base_study_plan_ref": study_plan.study_plan_ref,
            "base_study_plan_hash": study_plan.study_plan_hash,
            "mandate_ref": authority.mandate_ref,
            "mandate_version": authority.mandate_version,
            "mandate_content_hash": authority.mandate_content_hash,
            "official_research_cycle_authority_ref": cycle_authority.authority_ref,
            "official_research_cycle_authority_hash": cycle_authority.content_hash,
            "official_research_cycle_authority_document": cycle_authority.model_dump(mode="json"),
            "query_plan_ref": study_plan.query_plan_ref,
            "query_plan_hash": study_plan.query_plan_hash,
            "query_plan_artifact_ref": study_plan.query_plan_artifact_ref,
            "query_plan_artifact_hash": study_plan.query_plan_artifact_hash,
            "query_plan_application_ref": study_plan.query_plan_application_ref,
            "query_plan_application_hash": study_plan.query_plan_application_hash,
            "query_plan_application_service_version": (
                study_plan.query_plan_application_service_version
            ),
            "query_plan_application_policy_version": (
                study_plan.query_plan_application_policy_version
            ),
            "risk_review_artifact_ref": study_plan.risk_review_artifact_ref,
            "risk_review_hash": study_plan.risk_review_hash,
            "risk_review_application_ref": study_plan.risk_review_application_ref,
            "risk_review_application_hash": study_plan.risk_review_application_hash,
            "risk_review_application_service_version": (
                study_plan.risk_review_application_service_version
            ),
            "risk_review_application_policy_version": (
                study_plan.risk_review_application_policy_version
            ),
            "product_snapshot_ref": hypothesis_plan.product_snapshot_ref,
            "product_snapshot_hash": hypothesis_plan.product_snapshot_hash,
            "provider_binding_ref": provider_snapshot.provider_binding_ref,
            "provider_binding_fingerprint": (provider_snapshot.provider_binding_fingerprint),
            "source_policy_hash": provider_snapshot.source_policy_hash,
            "network_policy_hash": provider_snapshot.network_policy_hash,
            "geographic_regions": hypothesis_plan.geographic_regions,
            "planned_round_count": 2,
            "scheduled_rounds": scheduled_rounds,
            "followup_round_count": 1,
            "followup_operation_kind": ("RELATED_ENTITY_OBSERVATION_BOUND_TARGET_SEARCH"),
            "followup_query_authority": ("DERIVED_FROM_COMMITTED_RELATED_ENTITY_OBSERVATION"),
            "followup_region_policy": "SAME_FROZEN_STUDY_REGION",
            "followup_product_policy": "SAME_FROZEN_PRODUCT_TERMS",
            "followup_provider_policy": "SAME_FROZEN_OFFICIAL_PROVIDER",
            "max_followup_pages": 1,
            "budget_limit_micros": 0,
            "customer_side_effect_count": 0,
            "external_write_count": 0,
        }
        if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV3):
            assert canonical_provider_plan is not None
            extension_document["preparation_provider_snapshot_hash"] = (
                exact_request.provider_snapshot_hash
            )
            extension_document["canonical_study_provider_plan_hash"] = (
                canonical_provider_plan.plan_hash
            )
        if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV4):
            extension_document["approved_query_plan_scope_document"] = document[
                "approved_query_plan_scope_document"
            ]
            extension_document["approved_query_plan_scope_hash"] = document[
                "approved_query_plan_scope_hash"
            ]
        extension_document["extension_hash"] = canonical_sha256(extension_document)
        document["study_schedule_extension"] = extension_document
    document["handoff_hash"] = canonical_sha256(document)
    handoff = (
        LiveResearchHypothesisStudyHandoffV4.model_validate(document)
        if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV4)
        else (
            LiveResearchHypothesisStudyHandoffV3.model_validate(document)
            if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV3)
            else (
                LiveResearchHypothesisStudyHandoffV2.model_validate(document)
                if isinstance(build, LiveResearchHypothesisStudyHandoffBuildRequestV2)
                else LiveResearchHypothesisStudyHandoffV1.model_validate(document)
            )
        )
    )
    if (
        retirement_audit is not None
        and retirement_audit.after.get("handoff_hash") != handoff.handoff_hash
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_RETIREMENT_REPLAY_INVALID",
            "the rebuilt handoff differs from the committed retirement audit",
        )
    return handoff


def build_live_research_hypothesis_study_handoff_v1(
    *,
    request: LiveResearchHypothesisStudyHandoffBuildRequestV1 | Mapping[str, object],
) -> LiveResearchHypothesisStudyHandoffV1:
    """Build the legacy-compatible one-round frozen handoff."""

    handoff = _build_live_research_hypothesis_study_handoff(request=request)
    if not isinstance(handoff, LiveResearchHypothesisStudyHandoffV1) or isinstance(
        handoff,
        LiveResearchHypothesisStudyHandoffV2,
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_SCHEMA_MISMATCH",
            "the V1 builder accepts only a V1 build request",
        )
    return handoff


def build_live_research_hypothesis_study_handoff_v2(
    *,
    request: LiveResearchHypothesisStudyHandoffBuildRequestV2 | Mapping[str, object],
) -> LiveResearchHypothesisStudyHandoffV2:
    """Build the exact source-plus-one-follow-up handoff before Study creation."""

    handoff = _build_live_research_hypothesis_study_handoff(request=request)
    if not isinstance(handoff, LiveResearchHypothesisStudyHandoffV2) or isinstance(
        handoff,
        LiveResearchHypothesisStudyHandoffV3,
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_SCHEMA_MISMATCH",
            "the V2 builder accepts only a V2 build request",
        )
    return handoff


def build_live_research_hypothesis_study_handoff_v3(
    *,
    request: LiveResearchHypothesisStudyHandoffBuildRequestV3 | Mapping[str, object],
) -> LiveResearchHypothesisStudyHandoffV3:
    """Build a V3 official-preparation → canonical-Study split handoff."""

    handoff = _build_live_research_hypothesis_study_handoff(request=request)
    if not isinstance(handoff, LiveResearchHypothesisStudyHandoffV3) or isinstance(
        handoff,
        LiveResearchHypothesisStudyHandoffV4,
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_SCHEMA_MISMATCH",
            "the V3 builder accepts only a V3 build request",
        )
    return handoff


def build_live_research_hypothesis_study_handoff_v4(
    *,
    request: LiveResearchHypothesisStudyHandoffBuildRequestV4 | Mapping[str, object],
) -> LiveResearchHypothesisStudyHandoffV4:
    """Build the bounded evidence-to-private-page canonical Study handoff."""

    handoff = _build_live_research_hypothesis_study_handoff(request=request)
    if not isinstance(handoff, LiveResearchHypothesisStudyHandoffV4):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_BUILD_SCHEMA_MISMATCH",
            "the V4 builder accepts only a V4 build request",
        )
    return handoff


def _locked_empty_predecessor(
    *,
    organization_id: UUID,
    study_id: UUID,
    search_run_id: UUID,
    search_attempt_id: UUID,
    page_receipt_id: UUID,
) -> tuple[LiveShadowStudy, SearchRun, SearchAttempt, SearchPageReceipt]:
    study = (
        LiveShadowStudy.objects.select_for_update(of=("self",))
        .select_related(
            "mandate",
            "runtime_binding__team",
            "product_snapshot",
            "product_promotion_assessment",
            "product_market_hypothesis",
            "search_provider_binding",
        )
        .filter(id=study_id, organization_id=organization_id)
        .first()
    )
    run = (
        SearchRun.objects.select_for_update()
        .filter(id=search_run_id, organization_id=organization_id, study_id=study_id)
        .first()
    )
    attempt = (
        SearchAttempt.objects.select_for_update()
        .filter(
            id=search_attempt_id,
            organization_id=organization_id,
            search_run_id=search_run_id,
        )
        .first()
    )
    page = (
        SearchPageReceipt.objects.select_for_update()
        .filter(
            id=page_receipt_id,
            organization_id=organization_id,
            search_run_id=search_run_id,
            search_attempt_id=search_attempt_id,
        )
        .first()
    )
    if study is None or run is None or attempt is None or page is None:
        _fail(
            "LIVE_RESEARCH_NO_RESULT_PREDECESSOR_NOT_FOUND",
            "the explicit predecessor Study/run/attempt/page graph was not found",
        )
    issuer_profiles = tuple(
        CninfoIssuerProfileAttempt.objects.select_for_update().filter(
            parent_search_attempt__search_run__study=study
        )
    )
    scope_version = study.research_scope_document.get("schema_version")
    scope_projection = {
        field: study.research_scope_document.get(field)
        for field in (
            "query_plan_ref",
            "query_plan_hash",
            "product_terms",
            "application_terms",
            "published_after",
            "published_before",
        )
    }
    authority = study.multiround_authority_document or {}
    if (
        study.lineage_state != "BOUND"
        or run.round_number != 1
        or run.query_contract_version != "live-search-contract-v1"
        or run.status != SearchRunStatus.COMPLETED
        or run.completed_at is None
        or run.candidate_count != 0
        or run.page_count != 1
        or run.output_cursor not in {None, ""}
        or attempt.status != SearchAttemptStatus.SUCCEEDED
        or attempt.operation_kind != SearchOperationKind.BUYER_EVIDENCE_SEARCH
        or attempt.operation_key is None
        or attempt.provider_admission_id is None
        or attempt.reservation_expires_at is None
        or attempt.completed_at is None
        or attempt.ledger_completed_at is None
        or page.page_ordinal != 1
        or page.candidate_count != 0
        or page.accepted_hit_count != 0
        or page.next_cursor not in {None, ""}
        or page.provider_receipt_verified_at < page.captured_at
        or scope_version
        not in {
            "live-shadow-research-scope-v1",
            "live-shadow-research-scope-v2",
        }
        or (
            scope_version == "live-shadow-research-scope-v1"
            and (
                "approved_query_plan_scope_document" in authority
                or "approved_query_plan_scope_hash" in authority
            )
        )
        or (
            scope_version == "live-shadow-research-scope-v2"
            and (
                authority.get("approved_query_plan_scope_document") != scope_projection
                or authority.get("approved_query_plan_scope_hash")
                != canonical_sha256(scope_projection)
            )
        )
        or SearchRun.objects.filter(study=study).exclude(id=run.id).exists()
        or SearchAttempt.objects.filter(search_run=run).exclude(id=attempt.id).exists()
        or SearchPageReceipt.objects.filter(search_run=run).exclude(id=page.id).exists()
        or SearchCandidateObservation.objects.filter(search_run__study=study).exists()
        or SourceFetchAttempt.objects.filter(search_run__study=study).exists()
        or ShadowQualificationDecision.objects.filter(search_run__study=study).exists()
        or LiveShadowStrategyDecision.objects.filter(study=study).exists()
        or RelatedEntityObservationAttempt.objects.filter(
            source_candidate_observation__search_run__study=study
        ).exists()
        or RelatedEntityShortNameValidationAttempt.objects.filter(study=study).exists()
        or RelatedTargetDiscoveryAttempt.objects.filter(study=study).exists()
        or any(
            item.status
            not in {
                SearchAttemptStatus.SUCCEEDED,
                SearchAttemptStatus.FAILED_TERMINAL,
                SearchAttemptStatus.CANCELLED,
            }
            for item in issuer_profiles
        )
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_PREDECESSOR_NOT_EMPTY_TERMINAL",
            "successor requires one expired BOUND Study with one committed empty first page",
        )
    return study, run, attempt, page


def _search_admission_matches_exact_authority(
    *,
    admission: SearchProviderAdmission,
    admission_key: str,
    issuer_id: str,
    expires_at: datetime,
    request_limit_per_minute: int,
    reservation_ttl_seconds: int,
    binding_fingerprint: str,
) -> bool:
    expected_document = {
        "admission_key": admission_key,
        "admission_version": 1,
        "binding_fingerprint": binding_fingerprint,
        "cost_limit_micros_per_minute": 0,
        "customer_side_effects": False,
        "customer_write_operations": False,
        "expires_at": expires_at.isoformat(),
        "issuer_id": issuer_id,
        "max_cost_micros_per_request": 0,
        "max_source_fetches": 0,
        "operation_scope": "SEARCH_ONLY",
        "organization_id": str(admission.organization_id),
        "provider_binding_id": str(admission.provider_binding_id),
        "request_limit_per_minute": request_limit_per_minute,
        "reservation_ttl_seconds": reservation_ttl_seconds,
    }
    return (
        admission.admission_key == admission_key
        and admission.admission_version == 1
        and admission.issuer_id == issuer_id
        and admission.operation_scope == "SEARCH_ONLY"
        and admission.max_source_fetches == 0
        and admission.request_limit_per_minute == request_limit_per_minute
        and admission.cost_limit_micros_per_minute == 0
        and admission.max_cost_micros_per_request == 0
        and admission.reservation_ttl_seconds == reservation_ttl_seconds
        and admission.binding_fingerprint == binding_fingerprint
        and admission.expires_at == expires_at
        and not admission.customer_side_effects
        and not admission.customer_write_operations
        and admission.admission_document == expected_document
        and admission.admission_hash == canonical_sha256(expected_document)
    )


def _committed_no_result_successor_replay(
    *,
    handoff: LiveResearchNoResultSuccessorHandoffV1,
) -> LiveResearchNoResultSuccessorResultV1 | None:
    """Return an exact immutable replay without reopening current-time gates."""

    successor = (
        LiveShadowStudy.objects.select_for_update(of=("self",))
        .select_related(
            "mandate",
            "runtime_binding",
            "product_snapshot",
            "product_promotion_assessment",
            "product_market_hypothesis",
            "search_provider_binding",
        )
        .filter(organization_id=handoff.organization_id, study_key=handoff.study_key)
        .first()
    )
    if successor is None:
        return None
    binding = successor.search_provider_binding
    admissions = tuple(
        SearchProviderAdmission.objects.select_for_update().filter(
            organization_id=handoff.organization_id,
            provider_binding=binding,
            admission_key=handoff.study_admission_key,
        )
    )
    plan = handoff.canonical_study_provider_plan
    expected_authority = (
        _materialized_v2_extension_document(
            template=handoff.study_schedule_extension,
            provider_binding_id=binding.id,
            provider_binding_fingerprint=search_provider_binding_fingerprint(binding),
            source_policy_hash=binding.source_policy_hash,
            network_policy_hash=binding.network_policy_hash,
        )
        if binding is not None
        else None
    )
    scope_projection = handoff.approved_query_plan_scope_document.model_dump(mode="json")
    expected_scope = {
        "schema_version": "live-shadow-research-scope-v2",
        "hypothesis_ref": str(successor.product_market_hypothesis_id),
        "product_snapshot_ref": str(successor.product_snapshot_id),
        "application_scenario": successor.product_market_hypothesis.application_scenario,
        "target_account_type": successor.product_market_hypothesis.target_account_type,
        "geographic_regions": [successor.product_market_hypothesis.geographic_region],
        "source_id": binding.source_id if binding is not None else "",
        "research_purpose": "buyer-evidence-research",
        **scope_projection,
    }
    expected_schedule = {
        "rounds": [
            {"round_number": index, "scheduled_for": value.isoformat()}
            for index, value in enumerate(handoff.scheduled_rounds, start=1)
        ]
    }
    admission = admissions[0] if len(admissions) == 1 else None
    if (
        binding is None
        or admission is None
        or successor.lineage_state != "BOUND"
        or successor.admitted_at != handoff.study_admitted_at
        or successor.expires_at != handoff.study_expires_at
        or successor.planned_round_count != 2
        or successor.schedule_document != expected_schedule
        or successor.schedule_hash != canonical_sha256(expected_schedule)
        or successor.multiround_authority_document != expected_authority
        or successor.multiround_authority_hash != canonical_sha256(expected_authority)
        or successor.research_scope_document != expected_scope
        or successor.research_scope_hash != canonical_sha256(expected_scope)
        or successor.initial_query_strategy_hash != handoff.initial_query_strategy_hash
        or successor.mandate_id
        != _mandate_uuid(
            handoff.successor_mandate_ref,
            version=handoff.successor_mandate_version,
            field="successor_mandate_ref",
        )
        or successor.mandate_version != handoff.successor_mandate_version
        or successor.runtime_binding_id
        != _uuid_ref(
            handoff.runtime_binding_ref,
            prefix="runtime-binding",
            field="runtime_binding_ref",
        )
        or successor.runtime_activation_epoch != handoff.runtime_activation_epoch
        or successor.runtime_generation != handoff.runtime_generation
        or successor.product_snapshot_hash.removeprefix("sha256:") != handoff.product_snapshot_hash
        or successor.product_promotion_assessment_hash.removeprefix("sha256:")
        != handoff.promotion_assessment_hash
        or f"product-market-hypothesis:{successor.product_market_hypothesis_id}"
        != handoff.product_market_hypothesis_ref
        or successor.product_market_hypothesis_hash != handoff.product_market_hypothesis_hash
        or binding.binding_version != plan.binding_version
        or binding.admitted_at != plan.binding_admitted_at
        or binding.expires_at != plan.binding_expires_at
        or binding.registry_snapshot_hash != plan.provider_registry_hash
        or binding.capability_hash != plan.provider_capabilities_hash
        or binding.source_policy_hash != plan.source_policy_hash
        or binding.source_policy_set_hash != plan.source_policy_set_hash
        or binding.network_policy_hash != plan.network_policy_hash
        or binding.response_receipt_key_id != plan.response_receipt_key_id
        or binding.response_receipt_key_version != plan.response_receipt_key_version
        or not _search_admission_matches_exact_authority(
            admission=admission,
            admission_key=handoff.study_admission_key,
            issuer_id=handoff.study_admission_issuer_id,
            expires_at=handoff.study_admission_expires_at,
            request_limit_per_minute=handoff.study_request_limit_per_minute,
            reservation_ttl_seconds=handoff.study_reservation_ttl_seconds,
            binding_fingerprint=search_provider_binding_fingerprint(binding),
        )
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_REPLAY_CONFLICT",
            "the deterministic successor key is already bound to different authority",
        )
    return LiveResearchNoResultSuccessorResultV1(
        organization_id=handoff.organization_id,
        handoff_hash=handoff.handoff_hash,
        predecessor_study_ref=handoff.predecessor_study_ref,
        study_ref=f"live-shadow-study:{successor.id}",
        study_research_scope_hash=successor.research_scope_hash,
        study_schedule_hash=successor.schedule_hash,
        provider_binding_ref=f"search-provider-binding:{binding.id}",
        provider_admission_ref=f"search-provider-admission:{admission.id}",
    )


def _assert_no_result_replay_predecessor(
    *,
    handoff: LiveResearchNoResultSuccessorHandoffV1,
    base: LiveResearchHypothesisStudyHandoffV3,
    predecessor: LiveShadowStudy,
    run: SearchRun,
    attempt: SearchAttempt,
    page: SearchPageReceipt,
) -> None:
    binding = predecessor.search_provider_binding
    expected_authority = (
        _materialized_v2_extension_document(
            template=base.study_schedule_extension,
            provider_binding_id=binding.id,
            provider_binding_fingerprint=search_provider_binding_fingerprint(binding),
            source_policy_hash=binding.source_policy_hash,
            network_policy_hash=binding.network_policy_hash,
        )
        if binding is not None
        else None
    )
    admissions = tuple(
        SearchProviderAdmission.objects.select_for_update().filter(
            organization_id=handoff.organization_id,
            provider_binding=binding,
            admission_key=base.study_admission_key,
        )
    )
    profiles = tuple(
        CninfoIssuerProfileAttempt.objects.select_for_update().filter(
            parent_search_attempt__search_run__study=predecessor
        )
    )
    if (
        binding is None
        or len(admissions) != 1
        or not _search_admission_matches_exact_authority(
            admission=admissions[0],
            admission_key=base.study_admission_key,
            issuer_id=base.study_admission_issuer_id,
            expires_at=base.study_admission_expires_at,
            request_limit_per_minute=base.study_request_limit_per_minute,
            reservation_ttl_seconds=base.study_reservation_ttl_seconds,
            binding_fingerprint=search_provider_binding_fingerprint(binding),
        )
        or attempt.provider_admission_id != admissions[0].id
        or any(item.provider_admission_id != admissions[0].id for item in profiles)
        or predecessor.study_key != base.study_key
        or predecessor.admitted_at != base.study_admitted_at
        or predecessor.expires_at != base.study_expires_at
        or predecessor.expires_at > handoff.study_admitted_at
        or predecessor.research_scope_hash != handoff.predecessor_research_scope_hash
        or predecessor.schedule_hash != handoff.predecessor_schedule_hash
        or predecessor.multiround_authority_document != expected_authority
        or predecessor.multiround_authority_hash != handoff.predecessor_multiround_authority_hash
        or predecessor.multiround_authority_hash != canonical_sha256(expected_authority)
        or run.query_hash != handoff.predecessor_query_hash
        or attempt.execution_request_hash != handoff.predecessor_attempt_execution_request_hash
        or page.receipt_hash != handoff.predecessor_page_receipt_hash
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_REPLAY_PREDECESSOR_DRIFT",
            "the committed successor no longer has its exact empty predecessor proof",
        )


@transaction.atomic
def build_live_research_no_result_successor_study_v1(
    *,
    request: LiveResearchNoResultSuccessorBuildRequestV1 | Mapping[str, object],
) -> LiveResearchNoResultSuccessorHandoffV1:
    """Check-only builder for one same-Mandate empty-result successor Study."""

    try:
        build = LiveResearchNoResultSuccessorBuildRequestV1.model_validate(request)
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BUILD_INVALID",
            "the explicit no-result successor request is invalid",
        ) from exc
    base = build_live_research_hypothesis_study_handoff_v3(request=build.base_build_request)
    study, run, attempt, page = _locked_empty_predecessor(
        organization_id=base.organization_id,
        study_id=build.predecessor_study_id,
        search_run_id=build.predecessor_search_run_id,
        search_attempt_id=build.predecessor_search_attempt_id,
        page_receipt_id=build.predecessor_page_receipt_id,
    )
    successor_suffix = f"{study.id}:{page.receipt_hash.removeprefix('sha256:')}"
    expected_successor_key = f"cninfo-no-result-study:{successor_suffix}"
    committed_successor_exists = LiveShadowStudy.objects.filter(
        organization_id=base.organization_id,
        study_key=expected_successor_key,
    ).exists()
    team_run_id = _uuid_ref(
        base.research_team_run_ref,
        prefix="team-run",
        field="research_team_run_ref",
    )
    team_run = (
        TeamRun.objects.select_for_update(of=("self",))
        .select_related("mandate", "runtime_binding")
        .filter(id=team_run_id, organization_id=base.organization_id)
        .first()
    )
    if team_run is None or team_run.status != "COMPLETED":
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_TEAM_RUN_INVALID",
            "the exact source TeamRun must remain COMPLETED",
        )
    exact_request, entry, study_plan = _load_exact_preparation(
        team_run=team_run,
        preparation_receipt_hash=base.exact_preparation_receipt_hash,
        study_variant_id=base.study_variant_id,
        study_plan_ref=base.study_plan_ref,
        study_plan_hash=base.study_plan_hash,
    )
    retirement = base.superseded_lineage
    assert retirement is not None
    canonical_stop_command_ids = tuple(
        _uuid_ref(
            proof.stop_command_ref,
            prefix="runtime-command",
            field="stop_command_ref",
        )
        for proof in retirement.runtime_stop_proofs
    )
    retirement_audits = _retirement_audits(
        organization_id=base.organization_id,
        hypothesis_id=build.base_build_request.predecessor_hypothesis_id,
    )
    if len(retirement_audits) != 1:
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BASE_AUDIT_INVALID",
            "the predecessor V3 retirement must have one durable audit",
        )
    retirement_audit = retirement_audits[0]
    try:
        canonical_actor_id = int(retirement_audit.actor_id)
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BASE_AUDIT_INVALID",
            "the predecessor V3 retirement actor is not canonical",
        ) from exc
    canonical_base_build_request = LiveResearchHypothesisStudyHandoffBuildRequestV3.model_validate(
        {
            **build.base_build_request.model_dump(mode="python"),
            "actor_id": canonical_actor_id,
            "request_id": retirement_audit.request_id,
            "stop_command_ids": canonical_stop_command_ids,
            "exact_preparation_receipt_hash": entry.preparation_receipt_hash,
            "study_variant_id": base.study_variant_id,
            "study_plan_ref": study_plan.study_plan_ref,
            "study_plan_hash": study_plan.study_plan_hash,
            "scheduled_rounds": base.study_schedule_extension.scheduled_rounds,
        }
    )
    canonical_base = build_live_research_hypothesis_study_handoff_v3(
        request=canonical_base_build_request
    )
    if (
        not isinstance(retirement_audit.after, dict)
        or retirement_audit.after.get("handoff_hash") != canonical_base.handoff_hash
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BASE_NONCANONICAL",
            "resolved exact refs do not reproduce the durable predecessor V3 audit",
        )
    base = canonical_base
    _assert_exact_handoff(
        team_run=team_run,
        request=exact_request,
        entry=entry,
        study_plan=study_plan,
        handoff=base,
    )
    scope = _approved_query_plan_scope_v1(entry=entry, study_plan=study_plan)
    scope_document = scope.model_dump(mode="json")
    scope_hash = canonical_sha256(scope_document)
    predecessor_scope_v2 = (
        study.research_scope_document.get("schema_version") == "live-shadow-research-scope-v2"
    )
    mandate = study.mandate
    runtime = study.runtime_binding
    hypothesis = study.product_market_hypothesis
    predecessor_binding = study.search_provider_binding
    predecessor_plan = base.canonical_study_provider_plan
    expected_predecessor_authority = (
        _materialized_v2_extension_document(
            template=base.study_schedule_extension,
            provider_binding_id=predecessor_binding.id,
            provider_binding_fingerprint=search_provider_binding_fingerprint(predecessor_binding),
            source_policy_hash=predecessor_binding.source_policy_hash,
            network_policy_hash=predecessor_binding.network_policy_hash,
        )
        if predecessor_binding is not None
        else None
    )
    predecessor_admissions = tuple(
        SearchProviderAdmission.objects.select_for_update().filter(
            organization_id=base.organization_id,
            provider_binding=predecessor_binding,
            **(
                {"id": attempt.provider_admission_id}
                if predecessor_scope_v2
                else {"admission_key": base.study_admission_key}
            ),
        )
    )
    predecessor_profiles = tuple(
        CninfoIssuerProfileAttempt.objects.select_for_update().filter(
            parent_search_attempt__search_run__study=study
        )
    )
    predecessor_authority = study.multiround_authority_document or {}
    base_extension = base.study_schedule_extension
    predecessor_scope_projection = {
        field: study.research_scope_document.get(field) for field in scope_document
    }
    scope_v2_authority_matches = (
        predecessor_scope_v2
        and predecessor_scope_projection == scope_document
        and study.multiround_authority_hash == canonical_sha256(predecessor_authority)
        and predecessor_authority.get("base_exact_preparation_ref") == base.exact_preparation_ref
        and predecessor_authority.get("base_exact_preparation_receipt_hash")
        == base.exact_preparation_receipt_hash
        and predecessor_authority.get("base_exact_preparation_request_hash")
        == base.exact_preparation_request_hash
        and predecessor_authority.get("base_study_plan_ref") == base.study_plan_ref
        and predecessor_authority.get("base_study_plan_hash") == base.study_plan_hash
        and predecessor_authority.get("mandate_ref") == base.successor_mandate_ref
        and predecessor_authority.get("mandate_version") == base.successor_mandate_version
        and predecessor_authority.get("mandate_content_hash") == base.successor_mandate_content_hash
        and predecessor_authority.get("query_plan_ref") == base_extension.query_plan_ref
        and predecessor_authority.get("query_plan_hash") == base_extension.query_plan_hash
        and predecessor_authority.get("query_plan_artifact_ref")
        == base_extension.query_plan_artifact_ref
        and predecessor_authority.get("query_plan_artifact_hash")
        == base_extension.query_plan_artifact_hash
        and predecessor_authority.get("query_plan_application_ref")
        == base_extension.query_plan_application_ref
        and predecessor_authority.get("query_plan_application_hash")
        == base_extension.query_plan_application_hash
        and predecessor_authority.get("risk_review_artifact_ref")
        == base_extension.risk_review_artifact_ref
        and predecessor_authority.get("risk_review_hash") == base_extension.risk_review_hash
        and predecessor_authority.get("risk_review_application_ref")
        == base_extension.risk_review_application_ref
        and predecessor_authority.get("risk_review_application_hash")
        == base_extension.risk_review_application_hash
        and predecessor_authority.get("approved_query_plan_scope_document") == scope_document
        and predecessor_authority.get("approved_query_plan_scope_hash") == scope_hash
        and predecessor_binding is not None
        and predecessor_authority.get("provider_binding_ref")
        == f"search-provider-binding:{predecessor_binding.id}"
        and predecessor_authority.get("provider_binding_fingerprint")
        == search_provider_binding_fingerprint(predecessor_binding)
        and predecessor_authority.get("source_policy_hash")
        == predecessor_binding.source_policy_hash
        and predecessor_authority.get("network_policy_hash")
        == predecessor_binding.network_policy_hash
    )
    now = None if committed_successor_exists else _database_now()
    if (
        (
            not predecessor_scope_v2
            and (
                study.study_key != base.study_key
                or study.admitted_at != base.study_admitted_at
                or study.expires_at != base.study_expires_at
                or study.multiround_authority_document != expected_predecessor_authority
                or study.multiround_authority_hash
                != canonical_sha256(expected_predecessor_authority)
                or predecessor_binding.binding_version != predecessor_plan.binding_version
                or predecessor_binding.admitted_at != predecessor_plan.binding_admitted_at
                or predecessor_binding.expires_at != predecessor_plan.binding_expires_at
            )
        )
        or (predecessor_scope_v2 and not scope_v2_authority_matches)
        or study.product_snapshot_hash.removeprefix("sha256:") != base.product_snapshot_hash
        or study.product_promotion_assessment.content_hash.removeprefix("sha256:")
        != base.promotion_assessment_hash
        or predecessor_binding is None
        or len(predecessor_admissions) != 1
        or attempt.provider_admission_id != predecessor_admissions[0].id
        or any(
            item.provider_admission_id != predecessor_admissions[0].id
            for item in predecessor_profiles
        )
        or study.search_provider_binding_hash
        != search_provider_binding_fingerprint(predecessor_binding)
        or predecessor_binding.registry_snapshot_hash != predecessor_plan.provider_registry_hash
        or predecessor_binding.capability_hash != predecessor_plan.provider_capabilities_hash
        or predecessor_binding.source_policy_hash != predecessor_plan.source_policy_hash
        or predecessor_binding.source_policy_set_hash != predecessor_plan.source_policy_set_hash
        or predecessor_binding.network_policy_hash != predecessor_plan.network_policy_hash
        or not _search_admission_matches_exact_authority(
            admission=predecessor_admissions[0],
            admission_key=(
                predecessor_admissions[0].admission_key
                if predecessor_scope_v2
                else base.study_admission_key
            ),
            issuer_id=LIVE_RESEARCH_BOUND_STUDY_ADMISSION_ISSUER_V1,
            expires_at=(
                study.expires_at if predecessor_scope_v2 else base.study_admission_expires_at
            ),
            request_limit_per_minute=base.study_request_limit_per_minute,
            reservation_ttl_seconds=base.study_reservation_ttl_seconds,
            binding_fingerprint=search_provider_binding_fingerprint(predecessor_binding),
        )
        or (
            not committed_successor_exists
            and not predecessor_scope_v2
            and (now is None or study.expires_at > now)
        )
        or mandate.version != base.successor_mandate_version
        or mandate_content_hash(mandate) != base.successor_mandate_content_hash
        or runtime.id
        != _uuid_ref(
            base.runtime_binding_ref,
            prefix="runtime-binding",
            field="runtime_binding_ref",
        )
        or runtime.activation_epoch != base.runtime_activation_epoch
        or runtime.generation != base.runtime_generation
        or (
            not committed_successor_exists
            and (
                mandate.status != MandateStatus.ACTIVE
                or runtime.desired_state != RuntimeDesiredState.RUNNING
                or runtime.observed_state != RuntimeObservedState.RUNNING
                or runtime.team.active_runtime_binding_id != runtime.id
            )
        )
        or run.query_strategy_hash != study.initial_query_strategy_hash
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_LINEAGE_DRIFT",
            "predecessor Study and current ACTIVE lineage no longer match the V3 handoff",
        )
    admitted_at = build.scheduled_rounds[0]
    expires_at = admitted_at + LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1
    comparison_now = now if now is not None else study.expires_at
    if not committed_successor_exists and (
        admitted_at < comparison_now or admitted_at > comparison_now + timedelta(minutes=5)
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_SCHEDULE_INVALID",
            "the new first round must be scheduled within the next five minutes",
        )
    if (
        not committed_successor_exists
        and mandate.expires_at is not None
        and mandate.expires_at < expires_at
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_WINDOW_INSUFFICIENT",
            "the current Mandate does not cover the full four-hour successor window",
        )
    cycle_authority = official_research_cycle_authority_from_scope_v1(mandate.portfolio_scope)
    consumed_search_calls = SearchRun.objects.filter(
        organization_id=base.organization_id,
        study__mandate=mandate,
    ).count()
    other_active_studies = tuple(
        LiveShadowStudy.objects.select_for_update()
        .filter(
            organization_id=base.organization_id,
            mandate=mandate,
            lineage_state="BOUND",
            expires_at__gt=comparison_now,
        )
        .exclude(id=study.id)
        .exclude(study_key=expected_successor_key)
    )
    outstanding_search_calls = sum(
        max(
            item.planned_round_count - SearchRun.objects.filter(study=item).count(),
            0,
        )
        for item in other_active_studies
    )
    consumed_documents = (
        SearchPageReceipt.objects.filter(search_run__study__mandate=mandate).aggregate(
            total=Sum("raw_hit_count")
        )["total"]
        or 0
    )
    consumed_profiles = CninfoIssuerProfileAttempt.objects.filter(
        parent_search_attempt__search_run__study__mandate=mandate
    ).count()
    consumed_fetches = SourceFetchAttempt.objects.filter(search_run__study__mandate=mandate).count()
    historical_model_downstream_exists = (
        SearchCandidateObservation.objects.filter(search_run__study__mandate=mandate).exists()
        or SourceFetchAttempt.objects.filter(search_run__study__mandate=mandate).exists()
        or ShadowQualificationDecision.objects.filter(search_run__study__mandate=mandate).exists()
        or RelatedTargetDiscoveryAttempt.objects.filter(study__mandate=mandate).exists()
    )
    selected_variants = tuple(
        item for item in entry.preparation_receipt.variant_plans if item.study_plan == study_plan
    )
    if len(selected_variants) != 1:
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_PLAN_NOT_UNIQUE",
            "the successor requires one exact frozen SearchRun plan",
        )
    frozen_run_plan = selected_variants[0].search_run_plan
    required_search_calls = 1 if predecessor_scope_v2 else 2
    proposed_document_capacity = frozen_run_plan.query_document.page_size * required_search_calls
    proposed_issuer_capacity = (
        min(frozen_run_plan.query_document.page_size, 5) * required_search_calls
    )
    if not committed_successor_exists and (
        consumed_search_calls + outstanding_search_calls + required_search_calls
        > cycle_authority.max_search_calls_total
        or frozen_run_plan.max_pages != 1
        or frozen_run_plan.max_calls != 1
        or exact_request.provider_snapshot.stage_call_limit != 1
        or (
            not predecessor_scope_v2
            and (
                consumed_documents + proposed_document_capacity
                > cycle_authority.max_documents_total
                or consumed_profiles + proposed_issuer_capacity
                > cycle_authority.max_issuer_verifications_total
                or consumed_fetches + proposed_issuer_capacity
                > cycle_authority.max_official_pdf_fetches_total
                or proposed_issuer_capacity
                > cycle_authority.max_source_verifier_model_requests_total
            )
        )
        or historical_model_downstream_exists
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_CYCLE_BUDGET_EXCEEDED",
            "the same-Mandate successor would exceed the frozen Search-call budget",
        )
    base_plan = base.canonical_study_provider_plan
    binding_version = _canonical_study_binding_version_v1(
        preparation_provider_snapshot_hash=base.preparation_provider_snapshot_hash,
        study_plan_hash=study_plan.study_plan_hash,
        terms_content_hash=base_plan.terms_content_hash,
        network_policy_hash=base_plan.network_policy_hash,
        provider_capabilities_hash=base_plan.provider_capabilities_hash,
        provider_registry_hash=base_plan.provider_registry_hash,
        source_policy_hash=base_plan.source_policy_hash,
        source_policy_set_hash=base_plan.source_policy_set_hash,
        response_receipt_key_id=base_plan.response_receipt_key_id,
        response_receipt_key_version=base_plan.response_receipt_key_version,
        geographic_regions=base_plan.geographic_regions,
        binding_admitted_at=admitted_at,
        binding_expires_at=expires_at,
    )
    plan_document = base_plan.model_dump(mode="json", exclude={"plan_hash"})
    plan_document.update(
        {
            "binding_version": binding_version,
            "binding_admitted_at": admitted_at,
            "binding_expires_at": expires_at,
        }
    )
    plan_document["plan_hash"] = canonical_sha256(plan_document)
    plan = LiveResearchCanonicalStudyProviderPlanV1.model_validate(plan_document)
    extension_document = base.study_schedule_extension.model_dump(
        mode="json",
        exclude={"extension_hash"},
    )
    extension_document.update(
        {
            "schema_version": LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V4,
            "authority_ref": (
                f"cninfo-no-result-successor:{study.id}:{page.receipt_hash.removeprefix('sha256:')}"
            ),
            "scheduled_rounds": build.scheduled_rounds,
            "canonical_study_provider_plan_hash": plan.plan_hash,
            "approved_query_plan_scope_document": scope_document,
            "approved_query_plan_scope_hash": scope_hash,
        }
    )
    extension_document["extension_hash"] = canonical_sha256(extension_document)
    extension = LiveResearchStudyScheduleTemplateV4.model_validate(extension_document)
    suffix = successor_suffix
    body: dict[str, object] = {
        "schema_version": LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_SCHEMA_V1,
        "organization_id": str(base.organization_id),
        "base_build_request": canonical_base_build_request.model_dump(mode="json"),
        "base_handoff": base.model_dump(mode="json"),
        "base_handoff_hash": base.handoff_hash,
        "research_team_run_ref": base.research_team_run_ref,
        "exact_preparation_receipt_hash": base.exact_preparation_receipt_hash,
        "study_variant_id": base.study_variant_id,
        "study_plan_ref": base.study_plan_ref,
        "study_plan_hash": base.study_plan_hash,
        "predecessor_study_ref": f"live-shadow-study:{study.id}",
        "predecessor_research_scope_hash": study.research_scope_hash,
        "predecessor_schedule_hash": study.schedule_hash,
        "predecessor_multiround_authority_hash": study.multiround_authority_hash,
        "predecessor_search_run_ref": f"search-run:{run.id}",
        "predecessor_query_hash": run.query_hash,
        "predecessor_search_attempt_ref": f"search-attempt:{attempt.id}",
        "predecessor_attempt_execution_request_hash": attempt.execution_request_hash,
        "predecessor_page_receipt_ref": f"search-page-receipt:{page.id}",
        "predecessor_page_receipt_hash": page.receipt_hash,
        "successor_mandate_ref": base.successor_mandate_ref,
        "successor_mandate_version": base.successor_mandate_version,
        "successor_mandate_content_hash": base.successor_mandate_content_hash,
        "runtime_binding_ref": base.runtime_binding_ref,
        "runtime_activation_epoch": base.runtime_activation_epoch,
        "runtime_generation": base.runtime_generation,
        "product_snapshot_ref": base.product_snapshot_ref,
        "product_snapshot_hash": base.product_snapshot_hash,
        "promotion_assessment_ref": base.promotion_assessment_ref,
        "promotion_assessment_hash": base.promotion_assessment_hash,
        "product_market_hypothesis_ref": f"product-market-hypothesis:{hypothesis.id}",
        "product_market_hypothesis_hash": hypothesis.content_hash,
        "authority_window_policy_version": LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_POLICY_V1,
        "approved_query_plan_scope_document": scope_document,
        "approved_query_plan_scope_hash": scope_hash,
        "canonical_study_provider_plan": plan.model_dump(mode="json"),
        "study_schedule_extension": extension.model_dump(mode="json"),
        "study_admission_key": f"cninfo-no-result-admission:{suffix}",
        "study_admission_issuer_id": LIVE_RESEARCH_BOUND_STUDY_ADMISSION_ISSUER_V1,
        "study_admission_expires_at": expires_at,
        "study_request_limit_per_minute": min(exact_request.provider_snapshot.stage_call_limit, 10),
        "study_reservation_ttl_seconds": 30,
        "study_key": f"cninfo-no-result-study:{suffix}",
        "study_admitted_at": admitted_at,
        "study_expires_at": expires_at,
        "scheduled_rounds": build.scheduled_rounds,
        "initial_query_strategy_hash": study_plan.initial_query_strategy_hash,
    }
    body["handoff_hash"] = canonical_sha256(body)
    rebuilt = LiveResearchNoResultSuccessorHandoffV1.model_validate(body)
    if committed_successor_exists:
        replay = _committed_no_result_successor_replay(handoff=rebuilt)
        if replay is None:
            _fail(
                "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_REPLAY_LOST",
                "the deterministic committed successor disappeared while rebuilding",
            )
        _assert_no_result_replay_predecessor(
            handoff=rebuilt,
            base=base,
            predecessor=study,
            run=run,
            attempt=attempt,
            page=page,
        )
    return rebuilt


@transaction.atomic
def check_live_research_no_result_successor_study_v1(
    *,
    handoff: LiveResearchNoResultSuccessorHandoffV1 | Mapping[str, object],
    provider: CninfoCanonicalSearchProviderV1,
) -> LiveResearchNoResultSuccessorHandoffV1:
    """Read-only provider preflight for the refs-built successor authority."""

    try:
        validated = LiveResearchNoResultSuccessorHandoffV1.model_validate(handoff)
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_INVALID",
            "the no-result successor handoff failed its strict contract",
        ) from exc
    rebuilt = build_live_research_no_result_successor_study_v1(
        request=LiveResearchNoResultSuccessorBuildRequestV1(
            base_build_request=validated.base_build_request,
            predecessor_study_id=_uuid_ref(
                validated.predecessor_study_ref,
                prefix="live-shadow-study",
                field="predecessor_study_ref",
            ),
            predecessor_search_run_id=_uuid_ref(
                validated.predecessor_search_run_ref,
                prefix="search-run",
                field="predecessor_search_run_ref",
            ),
            predecessor_search_attempt_id=_uuid_ref(
                validated.predecessor_search_attempt_ref,
                prefix="search-attempt",
                field="predecessor_search_attempt_ref",
            ),
            predecessor_page_receipt_id=_uuid_ref(
                validated.predecessor_page_receipt_ref,
                prefix="search-page-receipt",
                field="predecessor_page_receipt_ref",
            ),
            scheduled_rounds=validated.scheduled_rounds,
        )
    )
    if rebuilt != validated:
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_CHECK_MISMATCH",
            "the check-only handoff is not the current exact reconstruction",
        )
    _assert_canonical_study_provider_plan(
        provider=provider,
        plan=validated.canonical_study_provider_plan,
    )
    return validated


@transaction.atomic
def prepare_live_research_no_result_successor_study_v1(
    *,
    handoff: LiveResearchNoResultSuccessorHandoffV1 | Mapping[str, object],
    provider: CninfoCanonicalSearchProviderV1,
) -> LiveResearchNoResultSuccessorResultV1:
    """Apply one frozen empty-result successor without mutating its predecessor."""

    try:
        validated = LiveResearchNoResultSuccessorHandoffV1.model_validate(handoff)
    except (TypeError, ValueError) as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_INVALID",
            "the no-result successor handoff failed its strict hash-closed contract",
        ) from exc
    study_id = _uuid_ref(
        validated.predecessor_study_ref,
        prefix="live-shadow-study",
        field="predecessor_study_ref",
    )
    run_id = _uuid_ref(
        validated.predecessor_search_run_ref,
        prefix="search-run",
        field="predecessor_search_run_ref",
    )
    attempt_id = _uuid_ref(
        validated.predecessor_search_attempt_ref,
        prefix="search-attempt",
        field="predecessor_search_attempt_ref",
    )
    page_id = _uuid_ref(
        validated.predecessor_page_receipt_ref,
        prefix="search-page-receipt",
        field="predecessor_page_receipt_ref",
    )
    rebuilt_base = build_live_research_hypothesis_study_handoff_v3(
        request=validated.base_build_request
    )
    if rebuilt_base != validated.base_handoff:
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BASE_MISMATCH",
            "the predecessor V3 handoff is not its exact persisted-graph reconstruction",
        )
    has_committed_successor = LiveShadowStudy.objects.filter(
        organization_id=validated.organization_id,
        study_key=validated.study_key,
    ).exists()
    if has_committed_successor:
        predecessor, run, attempt, page = _locked_empty_predecessor(
            organization_id=validated.organization_id,
            study_id=study_id,
            search_run_id=run_id,
            search_attempt_id=attempt_id,
            page_receipt_id=page_id,
        )
        committed_replay = _committed_no_result_successor_replay(handoff=validated)
        if committed_replay is None:
            _fail(
                "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_REPLAY_LOST",
                "the deterministic committed successor disappeared while locked",
            )
        _assert_no_result_replay_predecessor(
            handoff=validated,
            base=rebuilt_base,
            predecessor=predecessor,
            run=run,
            attempt=attempt,
            page=page,
        )
        return committed_replay
    rebuilt_handoff = build_live_research_no_result_successor_study_v1(
        request=LiveResearchNoResultSuccessorBuildRequestV1(
            base_build_request=validated.base_build_request,
            predecessor_study_id=study_id,
            predecessor_search_run_id=run_id,
            predecessor_search_attempt_id=attempt_id,
            predecessor_page_receipt_id=page_id,
            scheduled_rounds=validated.scheduled_rounds,
        )
    )
    if rebuilt_handoff != validated:
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_MISMATCH",
            "the successor handoff is not the exact server-rebuilt authority",
        )
    predecessor, run, attempt, page = _locked_empty_predecessor(
        organization_id=validated.organization_id,
        study_id=study_id,
        search_run_id=run_id,
        search_attempt_id=attempt_id,
        page_receipt_id=page_id,
    )
    team_run_id = _uuid_ref(
        validated.research_team_run_ref,
        prefix="team-run",
        field="research_team_run_ref",
    )
    team_run = (
        TeamRun.objects.select_for_update(of=("self",))
        .select_related("mandate", "runtime_binding")
        .filter(id=team_run_id, organization_id=validated.organization_id)
        .first()
    )
    if team_run is None or team_run.status != "COMPLETED":
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_TEAM_RUN_INVALID",
            "the exact source TeamRun must remain COMPLETED",
        )
    exact_request, entry, study_plan = _load_exact_preparation(
        team_run=team_run,
        preparation_receipt_hash=validated.exact_preparation_receipt_hash,
        study_variant_id=validated.study_variant_id,
        study_plan_ref=validated.study_plan_ref,
        study_plan_hash=validated.study_plan_hash,
    )
    base = validated.base_handoff
    _assert_exact_handoff(
        team_run=team_run,
        request=exact_request,
        entry=entry,
        study_plan=study_plan,
        handoff=base,
    )
    rebuilt_scope = _approved_query_plan_scope_v1(entry=entry, study_plan=study_plan)
    rebuilt_scope_document = rebuilt_scope.model_dump(mode="json")
    mandate = predecessor.mandate
    runtime = predecessor.runtime_binding
    hypothesis = predecessor.product_market_hypothesis
    plan = validated.canonical_study_provider_plan
    predecessor_binding = predecessor.search_provider_binding
    predecessor_scope_v2 = (
        predecessor.research_scope_document.get("schema_version") == "live-shadow-research-scope-v2"
    )
    predecessor_admissions = tuple(
        SearchProviderAdmission.objects.select_for_update().filter(
            organization_id=validated.organization_id,
            provider_binding=predecessor_binding,
            **(
                {"id": attempt.provider_admission_id}
                if predecessor_scope_v2
                else {"admission_key": base.study_admission_key}
            ),
        )
    )
    predecessor_plan = base.canonical_study_provider_plan
    expected_predecessor_authority = (
        _materialized_v2_extension_document(
            template=base.study_schedule_extension,
            provider_binding_id=predecessor_binding.id,
            provider_binding_fingerprint=search_provider_binding_fingerprint(predecessor_binding),
            source_policy_hash=predecessor_binding.source_policy_hash,
            network_policy_hash=predecessor_binding.network_policy_hash,
        )
        if predecessor_binding is not None
        else None
    )
    expected_binding_version = _canonical_study_binding_version_v1(
        preparation_provider_snapshot_hash=exact_request.provider_snapshot_hash,
        study_plan_hash=study_plan.study_plan_hash,
        terms_content_hash=plan.terms_content_hash,
        network_policy_hash=plan.network_policy_hash,
        provider_capabilities_hash=plan.provider_capabilities_hash,
        provider_registry_hash=plan.provider_registry_hash,
        source_policy_hash=plan.source_policy_hash,
        source_policy_set_hash=plan.source_policy_set_hash,
        response_receipt_key_id=plan.response_receipt_key_id,
        response_receipt_key_version=plan.response_receipt_key_version,
        geographic_regions=plan.geographic_regions,
        binding_admitted_at=plan.binding_admitted_at,
        binding_expires_at=plan.binding_expires_at,
    )
    cycle_authority = official_research_cycle_authority_from_scope_v1(mandate.portfolio_scope)
    consumed_search_calls = SearchRun.objects.filter(
        organization_id=validated.organization_id,
        study__mandate=mandate,
    ).count()
    apply_now = _database_now()
    if (
        predecessor.research_scope_hash != validated.predecessor_research_scope_hash
        or validated.base_handoff_hash != base.handoff_hash
        or (
            not predecessor_scope_v2
            and (
                predecessor.study_key != base.study_key
                or predecessor.admitted_at != base.study_admitted_at
                or predecessor.expires_at != base.study_expires_at
                or predecessor.multiround_authority_document != expected_predecessor_authority
                or predecessor.multiround_authority_hash
                != canonical_sha256(expected_predecessor_authority)
                or predecessor_binding.binding_version != predecessor_plan.binding_version
                or predecessor_binding.admitted_at != predecessor_plan.binding_admitted_at
                or predecessor_binding.expires_at != predecessor_plan.binding_expires_at
            )
        )
        or predecessor.schedule_hash != validated.predecessor_schedule_hash
        or predecessor.multiround_authority_hash != validated.predecessor_multiround_authority_hash
        or run.query_hash != validated.predecessor_query_hash
        or attempt.execution_request_hash != validated.predecessor_attempt_execution_request_hash
        or page.receipt_hash != validated.predecessor_page_receipt_hash
        or predecessor_binding is None
        or len(predecessor_admissions) != 1
        or predecessor.search_provider_binding_hash
        != search_provider_binding_fingerprint(predecessor_binding)
        or predecessor_binding.registry_snapshot_hash != predecessor_plan.provider_registry_hash
        or predecessor_binding.capability_hash != predecessor_plan.provider_capabilities_hash
        or predecessor_binding.source_policy_hash != predecessor_plan.source_policy_hash
        or predecessor_binding.source_policy_set_hash != predecessor_plan.source_policy_set_hash
        or predecessor_binding.network_policy_hash != predecessor_plan.network_policy_hash
        or not _search_admission_matches_exact_authority(
            admission=predecessor_admissions[0],
            admission_key=(
                predecessor_admissions[0].admission_key
                if predecessor_scope_v2
                else base.study_admission_key
            ),
            issuer_id=LIVE_RESEARCH_BOUND_STUDY_ADMISSION_ISSUER_V1,
            expires_at=(
                predecessor.expires_at if predecessor_scope_v2 else base.study_admission_expires_at
            ),
            request_limit_per_minute=base.study_request_limit_per_minute,
            reservation_ttl_seconds=base.study_reservation_ttl_seconds,
            binding_fingerprint=search_provider_binding_fingerprint(predecessor_binding),
        )
        or validated.approved_query_plan_scope_document != rebuilt_scope
        or validated.approved_query_plan_scope_hash != canonical_sha256(rebuilt_scope_document)
        or exact_request.authority.mandate_ref != validated.successor_mandate_ref
        or exact_request.authority.mandate_version != validated.successor_mandate_version
        or exact_request.authority.mandate_content_hash != validated.successor_mandate_content_hash
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != validated.successor_mandate_version
        or mandate_content_hash(mandate) != validated.successor_mandate_content_hash
        or runtime.id
        != _uuid_ref(
            validated.runtime_binding_ref,
            prefix="runtime-binding",
            field="runtime_binding_ref",
        )
        or runtime.desired_state != RuntimeDesiredState.RUNNING
        or runtime.observed_state != RuntimeObservedState.RUNNING
        or runtime.activation_epoch != validated.runtime_activation_epoch
        or runtime.generation != validated.runtime_generation
        or runtime.team.active_runtime_binding_id != runtime.id
        or predecessor.product_snapshot_hash.removeprefix("sha256:")
        != validated.product_snapshot_hash
        or predecessor.product_promotion_assessment.content_hash.removeprefix("sha256:")
        != validated.promotion_assessment_hash
        or f"product-market-hypothesis:{hypothesis.id}" != validated.product_market_hypothesis_ref
        or hypothesis.content_hash != validated.product_market_hypothesis_hash
        or hypothesis.status != ProductMarketHypothesisStatus.SELECTED
        or validated.study_admitted_at < apply_now
        or validated.study_admitted_at > apply_now + timedelta(minutes=5)
        or validated.study_expires_at <= apply_now
        or consumed_search_calls + (1 if predecessor_scope_v2 else 2)
        > cycle_authority.max_search_calls_total
        or plan.binding_version != expected_binding_version
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_LINEAGE_DRIFT",
            "the empty predecessor, exact query, or current runtime lineage drifted",
        )
    _assert_canonical_study_provider_plan(provider=provider, plan=plan)
    try:
        result = prepare_cninfo_canonical_search_study_v3(
            organization_id=validated.organization_id,
            provider=provider,
            binding_version=plan.binding_version,
            binding_admitted_at=plan.binding_admitted_at,
            binding_expires_at=plan.binding_expires_at,
            admission_key=validated.study_admission_key,
            admission_issuer_id=validated.study_admission_issuer_id,
            admission_expires_at=validated.study_admission_expires_at,
            study_key=validated.study_key,
            study_admitted_at=validated.study_admitted_at,
            study_expires_at=validated.study_expires_at,
            scheduled_rounds=validated.scheduled_rounds,
            multiround_authority_template_document=(
                validated.study_schedule_extension.model_dump(
                    mode="json",
                    exclude={"extension_hash"},
                )
            ),
            multiround_authority_template_hash=(validated.study_schedule_extension.extension_hash),
            approved_query_plan_scope=rebuilt_scope_document,
            initial_query_strategy_hash=validated.initial_query_strategy_hash,
            product_snapshot_id=predecessor.product_snapshot_id,
            product_snapshot_hash=predecessor.product_snapshot_hash,
            product_promotion_assessment_id=(predecessor.product_promotion_assessment_id),
            product_promotion_assessment_hash=(
                predecessor.product_promotion_assessment.content_hash
            ),
            product_market_hypothesis_id=hypothesis.id,
            product_market_hypothesis_hash=hypothesis.content_hash,
            mandate_id=mandate.id,
            mandate_version=mandate.version,
            runtime_binding_id=runtime.id,
            runtime_activation_epoch=runtime.activation_epoch,
            runtime_generation=runtime.generation,
            request_limit_per_minute=validated.study_request_limit_per_minute,
            reservation_ttl_seconds=validated.study_reservation_ttl_seconds,
            budget_limit_micros=0,
        )
    except CninfoCanonicalPreparationConflict as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            str(exc),
            "the no-result successor Study preparation failed closed",
        ) from exc
    successor = LiveShadowStudy.objects.select_for_update().get(id=result.study_id)
    if (
        successor.id == predecessor.id
        or successor.mandate_id != predecessor.mandate_id
        or successor.runtime_binding_id != predecessor.runtime_binding_id
        or successor.product_snapshot_id != predecessor.product_snapshot_id
        or successor.product_market_hypothesis_id != predecessor.product_market_hypothesis_id
        or successor.research_scope_document.get("schema_version")
        != "live-shadow-research-scope-v2"
        or result.provider_registry_hash != plan.provider_registry_hash
        or result.provider_capabilities_hash != plan.provider_capabilities_hash
        or result.source_policy_hash != plan.source_policy_hash
        or result.network_policy_hash != plan.network_policy_hash
        or any(
            (
                result.provider_call_count,
                result.source_fetch_count,
                result.customer_side_effect_count,
                result.external_write_count,
            )
        )
    ):
        _fail(
            "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_RESULT_MISMATCH",
            "the successor Study crossed its frozen zero-I/O lineage",
        )
    return LiveResearchNoResultSuccessorResultV1(
        organization_id=validated.organization_id,
        handoff_hash=validated.handoff_hash,
        predecessor_study_ref=validated.predecessor_study_ref,
        study_ref=f"live-shadow-study:{successor.id}",
        study_research_scope_hash=successor.research_scope_hash,
        study_schedule_hash=successor.schedule_hash,
        provider_binding_ref=f"search-provider-binding:{result.provider_binding_id}",
        provider_admission_ref=f"search-provider-admission:{result.provider_admission_id}",
    )


@transaction.atomic
def _prepare_live_research_hypothesis_study(
    *,
    handoff: (
        LiveResearchHypothesisStudyHandoffV1
        | LiveResearchHypothesisStudyHandoffV2
        | LiveResearchHypothesisStudyHandoffV3
        | LiveResearchHypothesisStudyHandoffV4
        | Mapping[str, object]
    ),
    provider: CninfoCanonicalSearchProviderV1,
) -> LiveResearchHypothesisStudyPreparationResultV1:
    """Retire one explicit old selection, select v8 lineage, and create Study."""

    validated = _validated_handoff(handoff)
    run_id = _uuid_ref(
        validated.research_team_run_ref,
        prefix="team-run",
        field="research_team_run_ref",
    )
    organization = (
        Organization.objects.select_for_update().filter(id=validated.organization_id).first()
    )
    actor = get_user_model().objects.filter(id=validated.actor_id).first()
    team_run = (
        TeamRun.objects.select_for_update()
        .select_related("team", "mandate", "runtime_binding")
        .filter(id=run_id, organization_id=validated.organization_id)
        .first()
    )
    if organization is None or actor is None or team_run is None:
        _fail(
            "LIVE_HYPOTHESIS_STUDY_SUBJECT_NOT_FOUND",
            "organization, actor, or explicit TeamRun was not found",
        )
    request, entry, study_plan = _load_exact_preparation(
        team_run=team_run,
        preparation_receipt_hash=validated.exact_preparation_receipt_hash,
        study_variant_id=validated.study_variant_id,
        study_plan_ref=validated.study_plan_ref,
        study_plan_hash=validated.study_plan_hash,
    )
    _assert_exact_handoff(
        team_run=team_run,
        request=request,
        entry=entry,
        study_plan=study_plan,
        handoff=validated,
    )
    if isinstance(validated, LiveResearchHypothesisStudyHandoffV4):
        rebuilt_scope = _approved_query_plan_scope_v1(
            entry=entry,
            study_plan=study_plan,
        )
        rebuilt_scope_document = rebuilt_scope.model_dump(mode="json")
        if (
            validated.approved_query_plan_scope_document != rebuilt_scope
            or validated.approved_query_plan_scope_hash != canonical_sha256(rebuilt_scope_document)
        ):
            _fail(
                "LIVE_HYPOTHESIS_STUDY_QUERY_PLAN_SCOPE_DRIFT",
                "the approved Study query scope no longer matches the accepted exact query",
            )
    successor_id = _mandate_uuid(
        validated.successor_mandate_ref,
        version=validated.successor_mandate_version,
        field="successor_mandate_ref",
    )
    successor = (
        GrowthMandate.objects.select_for_update()
        .filter(id=successor_id, organization=organization)
        .first()
    )
    if (
        successor is None
        or successor.status != MandateStatus.ACTIVE
        or successor.version != validated.successor_mandate_version
        or mandate_content_hash(successor) != validated.successor_mandate_content_hash
        or team_run.mandate_id != successor.id
        or team_run.mandate_version != successor.version
        or team_run.runtime_binding_id
        != _uuid_ref(
            validated.runtime_binding_ref,
            prefix="runtime-binding",
            field="runtime_binding_ref",
        )
        or team_run.execution_mode != ExecutionMode.LIVE
        or team_run.simulation
        or team_run.scenario_id is not None
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_SUCCESSOR_LINEAGE_INVALID",
            "the exact TeamRun is not the current ACTIVE successor lineage",
        )
    canonical_plan: LiveResearchCanonicalStudyProviderPlanV1 | None = None
    binding: SearchProviderBinding | None = None
    if isinstance(validated, LiveResearchHypothesisStudyHandoffV3):
        _assert_official_virtual_preparation_provider(
            request=request,
            handoff=validated,
        )
        canonical_plan = validated.canonical_study_provider_plan
        expected_study_expires_at = study_plan.scheduled_for + (
            LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1
            if isinstance(validated, LiveResearchHypothesisStudyHandoffV4)
            else timedelta(hours=1)
        )
        expected_window_ceilings = [
            expected_study_expires_at,
            request.provider_snapshot.expires_at,
        ]
        if successor.expires_at is not None:
            expected_window_ceilings.append(successor.expires_at)
        expected_study_expires_at = min(expected_window_ceilings)
        if (
            isinstance(validated, LiveResearchHypothesisStudyHandoffV4)
            and expected_study_expires_at
            != study_plan.scheduled_for + LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1
        ):
            _fail(
                "LIVE_HYPOTHESIS_STUDY_EVIDENCE_PAGE_WINDOW_INSUFFICIENT",
                "current Provider and Mandate authority no longer covers the frozen window",
            )
        expected_binding_version = _canonical_study_binding_version_v1(
            preparation_provider_snapshot_hash=request.provider_snapshot_hash,
            study_plan_hash=study_plan.study_plan_hash,
            terms_content_hash=canonical_plan.terms_content_hash,
            network_policy_hash=canonical_plan.network_policy_hash,
            provider_capabilities_hash=canonical_plan.provider_capabilities_hash,
            provider_registry_hash=canonical_plan.provider_registry_hash,
            source_policy_hash=canonical_plan.source_policy_hash,
            source_policy_set_hash=canonical_plan.source_policy_set_hash,
            response_receipt_key_id=canonical_plan.response_receipt_key_id,
            response_receipt_key_version=canonical_plan.response_receipt_key_version,
            geographic_regions=canonical_plan.geographic_regions,
            binding_admitted_at=canonical_plan.binding_admitted_at,
            binding_expires_at=canonical_plan.binding_expires_at,
        )
        if (
            canonical_plan.terms_content_hash != LIVE_RESEARCH_OFFICIAL_TERMS_CONTENT_HASH_V1
            or canonical_plan.network_policy_hash != request.provider_snapshot.network_policy_hash
            or canonical_plan.response_receipt_key_id
            != request.provider_snapshot.response_receipt_key_id
            or canonical_plan.response_receipt_key_version
            != request.provider_snapshot.response_receipt_key_version
            or canonical_plan.binding_admitted_at != validated.study_admitted_at
            or canonical_plan.binding_expires_at != validated.study_expires_at
            or canonical_plan.binding_expires_at > request.provider_snapshot.expires_at
            or canonical_plan.geographic_regions != validated.geographic_regions
            or validated.study_admitted_at != study_plan.scheduled_for
            or validated.scheduled_for != study_plan.scheduled_for
            or validated.study_expires_at != expected_study_expires_at
            or canonical_plan.binding_admitted_at != study_plan.scheduled_for
            or canonical_plan.binding_expires_at != expected_study_expires_at
            or canonical_plan.binding_version != expected_binding_version
            or validated.study_admission_expires_at != validated.study_expires_at
            or validated.study_request_limit_per_minute
            != min(request.provider_snapshot.stage_call_limit, 10)
            or validated.study_reservation_ttl_seconds != 30
            or validated.study_admission_issuer_id != LIVE_RESEARCH_BOUND_STUDY_ADMISSION_ISSUER_V1
            or validated.study_admission_key
            != (
                f"cninfo-bound-study-admission:{team_run.id}:"
                f"{entry.preparation_receipt_hash[:16]}:{study_plan.study_plan_hash[:16]}"
            )
            or validated.study_key
            != (
                f"cninfo-bound-study:{team_run.id}:"
                f"{entry.preparation_receipt_hash[:16]}:{study_plan.study_plan_hash[:16]}"
            )
        ):
            _fail(
                "LIVE_HYPOTHESIS_STUDY_CANONICAL_PROVIDER_PLAN_DRIFT",
                "the canonical Study plan is not rooted in the exact preparation",
            )
        _assert_canonical_study_provider_plan(provider=provider, plan=canonical_plan)
    else:
        binding, _preparation_admission = _load_provider_authority(
            handoff=validated,
            request=request,
        )
    retired = _retire_superseded_lineage(
        organization=organization,
        actor=actor,
        successor_mandate=successor,
        handoff=validated,
    )
    try:
        application = apply_live_research_exact_preparation_to_hypothesis_v1(
            organization=organization,
            actor=actor,
            research_team_run_id=team_run.id,
            preparation_receipt_hash=validated.exact_preparation_receipt_hash,
            request_id=validated.request_id,
        )
        _assert_application_result(
            result=application,
            handoff=validated,
            entry=entry,
        )
        study_kwargs: dict[str, object] = {
            "organization_id": organization.id,
            "provider": provider,
            "binding_version": (
                canonical_plan.binding_version
                if canonical_plan is not None
                else binding.binding_version
            ),
            "binding_admitted_at": (
                canonical_plan.binding_admitted_at
                if canonical_plan is not None
                else binding.admitted_at
            ),
            "binding_expires_at": (
                canonical_plan.binding_expires_at
                if canonical_plan is not None
                else binding.expires_at
            ),
            "admission_key": validated.study_admission_key,
            "admission_issuer_id": validated.study_admission_issuer_id,
            "admission_expires_at": validated.study_admission_expires_at,
            "study_key": validated.study_key,
            "study_admitted_at": validated.study_admitted_at,
            "study_expires_at": validated.study_expires_at,
            "initial_query_strategy_hash": validated.initial_query_strategy_hash,
            "product_snapshot_id": application.hypothesis.product_snapshot_id,
            "product_snapshot_hash": application.hypothesis.product_snapshot.content_hash,
            "product_promotion_assessment_id": (
                application.hypothesis.product_promotion_assessment_id
            ),
            "product_promotion_assessment_hash": (
                application.hypothesis.product_promotion_assessment.content_hash
            ),
            "product_market_hypothesis_id": application.hypothesis.id,
            "product_market_hypothesis_hash": application.hypothesis.content_hash,
            "mandate_id": successor.id,
            "mandate_version": successor.version,
            "runtime_binding_id": team_run.runtime_binding_id,
            "runtime_activation_epoch": validated.runtime_activation_epoch,
            "runtime_generation": validated.runtime_generation,
            "request_limit_per_minute": validated.study_request_limit_per_minute,
            "reservation_ttl_seconds": validated.study_reservation_ttl_seconds,
            "budget_limit_micros": 0,
        }
        if isinstance(validated, LiveResearchHypothesisStudyHandoffV3):
            extension = validated.study_schedule_extension
            study = prepare_cninfo_canonical_search_study_v3(
                **study_kwargs,
                scheduled_rounds=extension.scheduled_rounds,
                approved_query_plan_scope=(
                    validated.approved_query_plan_scope_document.model_dump(mode="json")
                    if isinstance(validated, LiveResearchHypothesisStudyHandoffV4)
                    else None
                ),
                multiround_authority_template_document=extension.model_dump(
                    mode="json",
                    exclude={"extension_hash"},
                ),
                multiround_authority_template_hash=extension.extension_hash,
            )
        elif isinstance(validated, LiveResearchHypothesisStudyHandoffV2):
            extension = validated.study_schedule_extension
            study = prepare_cninfo_canonical_search_study_v2(
                **study_kwargs,
                scheduled_rounds=extension.scheduled_rounds,
                multiround_authority_document=extension.model_dump(
                    mode="json",
                    exclude={"extension_hash"},
                ),
                multiround_authority_hash=extension.extension_hash,
            )
        else:
            study = prepare_cninfo_canonical_search_study_v1(
                **study_kwargs,
                scheduled_for=validated.scheduled_for,
            )
        _assert_study_result(
            result=study,
            application=application,
            handoff=validated,
        )
    except LiveResearchHypothesisStudyPreparationError:
        raise
    except LiveResearchHypothesisApplicationError as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            exc.reason_code,
            "the exact Hypothesis application failed closed",
        ) from exc
    except CninfoCanonicalPreparationConflict as exc:
        raise LiveResearchHypothesisStudyPreparationError(
            str(exc),
            "the zero-I/O CNInfo Study preparation failed closed",
        ) from exc

    body = {
        "schema_version": LIVE_RESEARCH_HYPOTHESIS_STUDY_RECEIPT_SCHEMA_V1,
        "organization_id": str(organization.id),
        "handoff_hash": validated.handoff_hash,
        "retired_hypothesis_ref": (
            f"product-market-hypothesis:{retired.id}" if retired is not None else None
        ),
        "retired_hypothesis_content_hash": (retired.content_hash if retired is not None else None),
        "hypothesis_ref": f"product-market-hypothesis:{application.hypothesis.id}",
        "hypothesis_content_hash": application.hypothesis.content_hash,
        "hypothesis_version": application.hypothesis.version,
        "hypothesis_application_receipt_hash": application.receipt.receipt_hash,
        "study_ref": f"live-shadow-study:{study.study_id}",
        "study_research_scope_hash": study.study_research_scope_hash,
        "study_schedule_hash": study.study_schedule_hash,
        "provider_binding_ref": f"search-provider-binding:{study.provider_binding_id}",
        "provider_binding_fingerprint": study.provider_binding_fingerprint,
        "provider_admission_ref": f"search-provider-admission:{study.provider_admission_id}",
        "provider_admission_hash": study.provider_admission_hash,
        "successor_mandate_ref": validated.successor_mandate_ref,
        "runtime_binding_ref": validated.runtime_binding_ref,
        "runtime_activation_epoch": validated.runtime_activation_epoch,
        "runtime_generation": validated.runtime_generation,
        "provider_call_count": 0,
        "model_request_count": 0,
        "source_fetch_count": 0,
        "search_run_write_count": 0,
        "campaign_write_count": 0,
        "journey_write_count": 0,
        "page_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    return LiveResearchHypothesisStudyPreparationResultV1(
        organization_id=organization.id,
        handoff_hash=validated.handoff_hash,
        retired_hypothesis_ref=body["retired_hypothesis_ref"],
        retired_hypothesis_content_hash=body["retired_hypothesis_content_hash"],
        hypothesis_ref=body["hypothesis_ref"],
        hypothesis_content_hash=application.hypothesis.content_hash,
        hypothesis_version=application.hypothesis.version,
        hypothesis_application_receipt_hash=application.receipt.receipt_hash,
        study_ref=body["study_ref"],
        study_research_scope_hash=study.study_research_scope_hash,
        study_schedule_hash=study.study_schedule_hash,
        provider_binding_ref=body["provider_binding_ref"],
        provider_binding_fingerprint=study.provider_binding_fingerprint,
        provider_admission_ref=body["provider_admission_ref"],
        provider_admission_hash=study.provider_admission_hash,
        successor_mandate_ref=validated.successor_mandate_ref,
        runtime_binding_ref=validated.runtime_binding_ref,
        runtime_activation_epoch=validated.runtime_activation_epoch,
        runtime_generation=validated.runtime_generation,
        receipt_hash=canonical_sha256(body),
    )


def prepare_live_research_hypothesis_study_v1(
    *,
    handoff: LiveResearchHypothesisStudyHandoffV1 | Mapping[str, object],
    provider: CninfoCanonicalSearchProviderV1,
) -> LiveResearchHypothesisStudyPreparationResultV1:
    """Apply one legacy-compatible single-round handoff."""

    validated = _validated_handoff(handoff)
    if isinstance(validated, LiveResearchHypothesisStudyHandoffV2):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_MISMATCH",
            "the V1 preparation entry point accepts only a V1 handoff",
        )
    return _prepare_live_research_hypothesis_study(
        handoff=validated,
        provider=provider,
    )


def prepare_live_research_hypothesis_study_v2(
    *,
    handoff: LiveResearchHypothesisStudyHandoffV2 | Mapping[str, object],
    provider: CninfoCanonicalSearchProviderV1,
) -> LiveResearchHypothesisStudyPreparationResultV1:
    """Apply one explicit source-plus-one-follow-up handoff."""

    validated = _validated_handoff(handoff)
    if not isinstance(validated, LiveResearchHypothesisStudyHandoffV2) or isinstance(
        validated,
        LiveResearchHypothesisStudyHandoffV3,
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_MISMATCH",
            "the V2 preparation entry point accepts only a V2 handoff",
        )
    return _prepare_live_research_hypothesis_study(
        handoff=validated,
        provider=provider,
    )


def prepare_live_research_hypothesis_study_v3(
    *,
    handoff: LiveResearchHypothesisStudyHandoffV3 | Mapping[str, object],
    provider: CninfoCanonicalSearchProviderV1,
) -> LiveResearchHypothesisStudyPreparationResultV1:
    """Apply a virtual-preparation/canonical-Study split handoff."""

    validated = _validated_handoff(handoff)
    if not isinstance(validated, LiveResearchHypothesisStudyHandoffV3) or isinstance(
        validated,
        LiveResearchHypothesisStudyHandoffV4,
    ):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_MISMATCH",
            "the V3 preparation entry point accepts only a V3 handoff",
        )
    return _prepare_live_research_hypothesis_study(
        handoff=validated,
        provider=provider,
    )


def prepare_live_research_hypothesis_study_v4(
    *,
    handoff: LiveResearchHypothesisStudyHandoffV4 | Mapping[str, object],
    provider: CninfoCanonicalSearchProviderV1,
) -> LiveResearchHypothesisStudyPreparationResultV1:
    """Apply a V3 canonical Study with the bounded evidence/page window."""

    validated = _validated_handoff(handoff)
    if not isinstance(validated, LiveResearchHypothesisStudyHandoffV4):
        _fail(
            "LIVE_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_MISMATCH",
            "the V4 preparation entry point accepts only a V4 handoff",
        )
    return _prepare_live_research_hypothesis_study(
        handoff=validated,
        provider=provider,
    )


__all__ = [
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V1",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V2",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V3",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_BUILD_SCHEMA_V4",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V1",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V2",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V3",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V4",
    "LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_POLICY_V1",
    "LIVE_RESEARCH_EVIDENCE_PAGE_WINDOW_V1",
    "LIVE_RESEARCH_STUDY_SCHEDULE_EXTENSION_SCHEMA_V2",
    "LIVE_RESEARCH_STUDY_SCHEDULE_TEMPLATE_SCHEMA_V4",
    "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BUILD_SCHEMA_V1",
    "LIVE_RESEARCH_NO_RESULT_SUCCESSOR_HANDOFF_SCHEMA_V1",
    "LIVE_RESEARCH_HYPOTHESIS_STUDY_RECEIPT_SCHEMA_V1",
    "LIVE_RESEARCH_SUPERSEDED_HYPOTHESIS_RETIREMENT_AUDIT_V1",
    "LiveResearchHypothesisStudyHandoffBuildRequestV1",
    "LiveResearchHypothesisStudyHandoffBuildRequestV2",
    "LiveResearchHypothesisStudyHandoffBuildRequestV3",
    "LiveResearchHypothesisStudyHandoffBuildRequestV4",
    "LiveResearchHypothesisStudyHandoffV1",
    "LiveResearchHypothesisStudyHandoffV2",
    "LiveResearchHypothesisStudyHandoffV3",
    "LiveResearchHypothesisStudyHandoffV4",
    "LiveResearchHypothesisStudyPreparationError",
    "LiveResearchHypothesisStudyPreparationResultV1",
    "LiveResearchApprovedQueryPlanScopeV1",
    "LiveResearchNoResultSuccessorBuildRequestV1",
    "LiveResearchNoResultSuccessorHandoffV1",
    "LiveResearchNoResultSuccessorResultV1",
    "LiveResearchStudyScheduleExtensionV2",
    "LiveResearchStudyScheduleTemplateV4",
    "SupersededHypothesisRetirementV1",
    "SupersededRuntimeStopProofV1",
    "build_live_research_hypothesis_study_handoff_v1",
    "build_live_research_hypothesis_study_handoff_v2",
    "build_live_research_hypothesis_study_handoff_v3",
    "build_live_research_hypothesis_study_handoff_v4",
    "build_live_research_no_result_successor_study_v1",
    "prepare_live_research_hypothesis_study_v1",
    "prepare_live_research_hypothesis_study_v2",
    "prepare_live_research_hypothesis_study_v3",
    "prepare_live_research_hypothesis_study_v4",
    "prepare_live_research_no_result_successor_study_v1",
]
