"""Replay-stable contracts for Agent-led exact-search preparation.

The contracts in this module deliberately stop before any ``LiveShadowStudy``
or ``SearchRun`` write.  They freeze the accepted Agent lineage, ProductTruth
receipt, Provider/source authority, per-variant query semantics and budget into
ref/hash-only plans.  ``PREPARED`` therefore means "safe to persist as a
preparation receipt"; it never means that a Provider call or exact operation
has been admitted.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from .journey_contracts import (
    ContentHash,
    ReasonCode,
    Reference,
    StrictJourneyRuntimeDTO,
    canonical_payload_hash,
)
from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoverySourceTypeV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    QueryPlanRiskReviewV2,
    QueryTerm,
    RegionCode,
)
from .live_research_agent_contracts import Reference as AgentReference
from .live_research_product_truth_contracts import LiveResearchProductTruthReceiptV1
from .live_research_team_contracts import LiveResearchTeamRoleV1

PrefixedSha256 = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
SafeFieldName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=96,
        pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$",
    ),
]


class ExactSearchPreparationStatusV1(StrEnum):
    PREPARED = "PREPARED"
    BLOCKED = "BLOCKED"


class ExactSearchExecutionDispositionV1(StrEnum):
    BLOCKED_CONTRACT_GAP = "BLOCKED_CONTRACT_GAP"
    BLOCKED_INPUT = "BLOCKED_INPUT"


class LiveResearchAcceptedAgentStageV1(StrictJourneyRuntimeDTO):
    """DB-projected proof that one typed proposal passed its application gate."""

    schema_version: Literal["showra.growth.accepted-agent-stage.v1"] = (
        "showra.growth.accepted-agent-stage.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    work_item_ref: Reference
    role: LiveResearchTeamRoleV1
    artifact_ref: Reference
    artifact_hash: ContentHash
    application_ref: Reference
    application_hash: ContentHash
    application_service_version: Reference
    application_policy_version: Reference
    application_target_ref: Reference
    application_target_content_hash: ContentHash
    business_decision: Literal["PROCEED", "ALLOW"]


class LiveResearchExactSearchAuthorityV1(StrictJourneyRuntimeDTO):
    """Immutable Mandate/runtime/scheduling authority for one preparation."""

    schema_version: Literal["showra.growth.exact-search-authority.v1"] = (
        "showra.growth.exact-search-authority.v1"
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
    subject_ref: Reference
    subject_content_hash: ContentHash
    allowed_catalog_product_refs: tuple[Reference, ...] = Field(min_length=1, max_length=50)
    allowed_regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=32)
    allowed_account_types: tuple[str, ...] = Field(min_length=1, max_length=32)
    blocked_regions: tuple[RegionCode, ...] = Field(default=(), max_length=32)
    blocked_industries: tuple[str, ...] = Field(default=(), max_length=32)
    # A zero monetary ceiling is valid only for a zero-cost public Provider.
    # It does not relax call/page limits or authorize a paid adapter.
    total_research_budget_micros: int = Field(ge=0, le=1_000_000_000_000)
    scheduled_for: AwareDatetime
    query_published_after: AwareDatetime
    query_published_before: AwareDatetime
    mandate_expires_at: AwareDatetime | None = None
    research_only: Literal[True] = True
    allowed_channels: tuple[()] = ()
    delivery_limit: Literal[0] = 0
    customer_side_effects_enabled: Literal[False] = False

    @model_validator(mode="after")
    def frozen_scope_is_unique_and_live(self) -> LiveResearchExactSearchAuthorityV1:
        groups = (
            self.allowed_catalog_product_refs,
            self.allowed_regions,
            self.allowed_account_types,
            self.blocked_regions,
            self.blocked_industries,
        )
        if any(len(values) != len(set(values)) for values in groups):
            raise ValueError("exact-search authority sets must be unique")
        if set(self.allowed_regions) & set(self.blocked_regions):
            raise ValueError("allowed and blocked regions must be disjoint")
        if self.query_published_after >= self.query_published_before:
            raise ValueError("query publication window is invalid")
        if self.scheduled_for < self.query_published_before:
            raise ValueError("query window cannot end after its scheduled execution")
        if self.mandate_expires_at is not None and self.scheduled_for >= self.mandate_expires_at:
            raise ValueError("scheduled execution must precede Mandate expiry")
        return self


class LiveResearchExactSearchProductBindingV1(StrictJourneyRuntimeDTO):
    """Authoritative product projection missing from ProductTruth receipt V1.

    A future Django adapter must derive this DTO from the exact READY assessment
    and ProductSnapshot rows.  It is never supplied by an Agent.
    """

    schema_version: Literal["showra.growth.exact-search-product-binding.v1"] = (
        "showra.growth.exact-search-product-binding.v1"
    )
    organization_id: Reference
    materialization_team_run_ref: Reference
    portfolio_snapshot_ref: Reference
    portfolio_snapshot_hash: PrefixedSha256
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash
    readiness_status: Literal["READY"] = "READY"
    assessment_gate_content_hashes: tuple[PrefixedSha256, ...] = Field(
        default=(),
        max_length=16,
    )

    @model_validator(mode="after")
    def gate_hashes_are_unique(self) -> LiveResearchExactSearchProductBindingV1:
        if len(self.assessment_gate_content_hashes) != len(
            set(self.assessment_gate_content_hashes)
        ):
            raise ValueError("assessment gate hashes must be unique")
        return self


class LiveResearchExactSearchProviderSnapshotV1(StrictJourneyRuntimeDTO):
    """Credential-free projection of one admitted read-only Provider binding."""

    schema_version: Literal["showra.growth.exact-search-provider-snapshot.v1"] = (
        "showra.growth.exact-search-provider-snapshot.v1"
    )
    organization_id: Reference
    provider_binding_ref: Reference
    provider_binding_fingerprint: PrefixedSha256
    provider_admission_ref: Reference
    provider_admission_hash: PrefixedSha256
    provider_id: Reference
    provider_version: Reference
    binding_version: Reference
    provider_registry_hash: PrefixedSha256
    provider_capabilities_hash: PrefixedSha256
    source_id: Reference
    source_policy_set_hash: PrefixedSha256
    source_policy_hash: PrefixedSha256
    network_policy_hash: PrefixedSha256
    authorization_basis: Literal["PUBLIC_CORPORATE", "AUTHORIZED_COMMERCIAL"]
    access_method: Literal["OFFICIAL_PUBLIC_API", "AUTHORIZED_COMMERCIAL_API", "PUBLIC_WEB"]
    allowed_purposes: tuple[Reference, ...] = Field(min_length=1, max_length=12)
    prohibited_purposes: tuple[Reference, ...] = Field(min_length=1, max_length=12)
    regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=32)
    languages: tuple[Literal["zh-CN", "en"], ...] = Field(min_length=1, max_length=2)
    # SearchProviderBinding V1 has no exact mapping to AccountDiscovery source
    # classifications.  Empty means explicitly unresolved, never "all allowed".
    source_types: tuple[AccountDiscoverySourceTypeV2, ...] = Field(default=(), max_length=5)
    max_page_size: int = Field(ge=1, le=100)
    request_page_size: int = Field(ge=1, le=100)
    stage_call_limit: int = Field(ge=1, le=64)
    # A public official endpoint can have a frozen monetary cost of exactly
    # zero.  Paid Provider bindings still require a positive admission limit
    # in the Django projection and can never use zero as an unbounded value.
    stage_cost_limit_micros: int = Field(ge=0, le=200_000_000)
    max_cost_micros_per_request: int = Field(ge=0, le=100_000_000)
    admitted_at: AwareDatetime
    expires_at: AwareDatetime
    source_policy_expires_at: AwareDatetime | None = None
    response_receipt_key_id: Reference
    response_receipt_key_version: Reference
    # The binding freezes key id/version but not the public verification-key
    # digest.  None is a declared contract gap and cannot authorize execution.
    response_receipt_key_sha256: PrefixedSha256 | None = None
    operation_scope: Literal["SEARCH_ONLY"] = "SEARCH_ONLY"
    max_source_fetches: Literal[0] = 0
    persisted_personal_data: Literal[False] = False
    customer_write_operations: Literal[False] = False
    customer_side_effects: Literal[False] = False

    @model_validator(mode="after")
    def admitted_read_only_source_is_coherent(
        self,
    ) -> LiveResearchExactSearchProviderSnapshotV1:
        groups = (
            self.allowed_purposes,
            self.prohibited_purposes,
            self.regions,
            self.languages,
            self.source_types,
        )
        if any(len(values) != len(set(values)) for values in groups):
            raise ValueError("Provider authority sets must be unique")
        if set(self.allowed_purposes) & set(self.prohibited_purposes):
            raise ValueError("Provider purposes must be disjoint")
        if self.expires_at <= self.admitted_at:
            raise ValueError("Provider admission window is invalid")
        if self.request_page_size > self.max_page_size:
            raise ValueError("Provider request page size exceeds its admitted maximum")
        if (
            self.source_policy_expires_at is not None
            and self.source_policy_expires_at <= self.admitted_at
        ):
            raise ValueError("source policy must remain active after Provider admission")
        return self


class LiveResearchHypothesisMaterializationPreparationV1(StrictJourneyRuntimeDTO):
    """Everything proven today for a future ProductMarketHypothesis write."""

    schema_version: Literal["showra.growth.hypothesis-materialization-preparation.v1"] = (
        "showra.growth.hypothesis-materialization-preparation.v1"
    )
    preparation_ref: Reference
    preparation_hash: ContentHash
    proposal_artifact_ref: Reference
    proposal_artifact_hash: ContentHash
    proposal_application_ref: Reference
    proposal_application_hash: ContentHash
    proposal_application_service_version: Reference
    proposal_application_policy_version: Reference
    proposal_ref: Reference
    proposal_hash: ContentHash
    growth_selection_artifact_ref: Reference
    growth_selection_artifact_hash: ContentHash
    growth_selection_application_ref: Reference
    growth_selection_application_hash: ContentHash
    growth_selection_application_service_version: Reference
    growth_selection_application_policy_version: Reference
    growth_selection_hash: ContentHash
    product_truth_receipt_hash: ContentHash
    materialization_team_run_ref: Reference
    portfolio_snapshot_ref: Reference
    portfolio_snapshot_hash: PrefixedSha256
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash
    assessment_gate_content_hashes: tuple[PrefixedSha256, ...] = Field(
        default=(),
        max_length=16,
    )
    application_scenario: str
    downstream_industry: str
    target_account_type: str
    geographic_regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    value_chain_position: str
    value_proposition: str
    conversion_action: str
    supporting_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)
    assumption_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    risk_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    legacy_materialization_allowed: Literal[False] = False
    missing_legacy_fields: tuple[SafeFieldName, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def materialization_hash_is_exact(
        self,
    ) -> LiveResearchHypothesisMaterializationPreparationV1:
        expected = canonical_payload_hash(
            self.model_dump(
                mode="json",
                exclude={"preparation_ref", "preparation_hash"},
            )
        )
        if (
            self.preparation_hash != expected
            or self.preparation_ref != f"hypothesis-materialization-plan:{expected[:32]}"
        ):
            raise ValueError("hypothesis materialization preparation hash drifted")
        return self


class LiveResearchAccountDiscoveryExactQueryDocumentV1(StrictJourneyRuntimeDTO):
    """Lossless per-variant query intent; not yet a Provider execution DTO."""

    schema_version: Literal["showra.growth.account-discovery-exact-query.v1"] = (
        "showra.growth.account-discovery-exact-query.v1"
    )
    # AccountResearcher v2 refs allow 256 characters. Preserve the accepted
    # Agent ref exactly instead of forcing it through the older 192-char
    # Journey reference type.
    query_plan_ref: AgentReference
    query_plan_hash: ContentHash
    variant_id: AgentReference
    intent_code: ReasonCode
    selected_hypothesis_preparation_ref: Reference
    selected_hypothesis_preparation_hash: ContentHash
    product_snapshot_ref: AgentReference
    product_snapshot_hash: ContentHash
    provider_binding_ref: Reference
    provider_binding_fingerprint: PrefixedSha256
    provider_admission_ref: Reference
    provider_admission_hash: PrefixedSha256
    provider_id: Reference
    provider_version: Reference
    binding_version: Reference
    provider_registry_hash: PrefixedSha256
    provider_capabilities_hash: PrefixedSha256
    source_id: Reference
    source_policy_set_hash: PrefixedSha256
    source_policy_hash: PrefixedSha256
    network_policy_hash: PrefixedSha256
    response_receipt_key_id: Reference
    response_receipt_key_version: Reference
    response_receipt_key_sha256: PrefixedSha256 | None = None
    product_terms: tuple[QueryTerm, ...] = Field(min_length=1, max_length=8)
    application_terms: tuple[QueryTerm, ...] = Field(min_length=1, max_length=8)
    direct_account_role_terms: tuple[QueryTerm, ...] = Field(min_length=1, max_length=8)
    negative_terms: tuple[QueryTerm, ...] = Field(default=(), max_length=16)
    regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    allowed_account_types: tuple[str, ...] = Field(min_length=1, max_length=8)
    language: Literal["zh-CN", "en"]
    source_types: tuple[AccountDiscoverySourceTypeV2, ...] = Field(
        min_length=1,
        max_length=5,
    )
    published_after: AwareDatetime
    published_before: AwareDatetime
    page_size: int = Field(ge=1, le=100)
    max_pages: int = Field(ge=1, le=10)
    max_calls: int = Field(ge=1, le=20)
    max_cost_micros: int = Field(ge=0, le=100_000_000)
    cursor_strategy: Literal["FIRST_PAGE_ONLY", "FOLLOW_PROVIDER_CURSOR"]
    evidence_goal_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    stop_condition_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    deduplication_key_version: Reference
    execution_mode: Literal["LIVE"] = "LIVE"
    operation_kind: Literal["ACCOUNT_DISCOVERY"] = "ACCOUNT_DISCOVERY"
    scenario_id: Literal[None] = None
    customer_side_effects: Literal[False] = False

    @model_validator(mode="after")
    def exact_query_is_bounded(self) -> LiveResearchAccountDiscoveryExactQueryDocumentV1:
        groups = (
            self.product_terms,
            self.application_terms,
            self.direct_account_role_terms,
            self.negative_terms,
            self.regions,
            self.allowed_account_types,
            self.source_types,
            self.evidence_goal_codes,
            self.stop_condition_codes,
        )
        if any(len(values) != len(set(values)) for values in groups):
            raise ValueError("exact query sets must be unique")
        if self.published_after >= self.published_before:
            raise ValueError("exact query publication window is invalid")
        if self.max_pages > self.max_calls:
            raise ValueError("exact query pages cannot exceed calls")
        return self


class LiveResearchExactStudyPlanV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.exact-study-plan.v1"] = (
        "showra.growth.exact-study-plan.v1"
    )
    study_plan_ref: Reference
    study_plan_hash: ContentHash
    hypothesis_preparation_ref: Reference
    hypothesis_preparation_hash: ContentHash
    query_plan_ref: AgentReference
    query_plan_hash: ContentHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: ContentHash
    query_plan_application_ref: Reference
    query_plan_application_hash: ContentHash
    query_plan_application_service_version: Reference
    query_plan_application_policy_version: Reference
    risk_review_artifact_ref: Reference
    risk_review_hash: ContentHash
    risk_review_application_ref: Reference
    risk_review_application_hash: ContentHash
    risk_review_application_service_version: Reference
    risk_review_application_policy_version: Reference
    variant_id: AgentReference
    provider_binding_ref: Reference
    provider_binding_fingerprint: PrefixedSha256
    source_id: Reference
    source_policy_hash: PrefixedSha256
    network_policy_hash: PrefixedSha256
    regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    initial_query_strategy_hash: PrefixedSha256
    planned_round_count: Literal[1] = 1
    budget_limit_micros: int = Field(ge=0, le=100_000_000)
    scheduled_for: AwareDatetime
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    legacy_study_write_allowed: Literal[False] = False

    @model_validator(mode="after")
    def study_plan_hash_is_exact(self) -> LiveResearchExactStudyPlanV1:
        expected = canonical_payload_hash(
            self.model_dump(mode="json", exclude={"study_plan_ref", "study_plan_hash"})
        )
        if (
            self.study_plan_hash != expected
            or self.study_plan_ref != f"live-study-plan:{expected[:32]}"
        ):
            raise ValueError("exact Study plan hash drifted")
        return self


class LiveResearchExactSearchRunPlanV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.exact-search-run-plan.v1"] = (
        "showra.growth.exact-search-run-plan.v1"
    )
    search_run_plan_ref: Reference
    search_run_plan_hash: ContentHash
    study_plan_ref: Reference
    study_plan_hash: ContentHash
    variant_id: AgentReference
    round_number: Literal[1] = 1
    query_document: LiveResearchAccountDiscoveryExactQueryDocumentV1
    query_hash: PrefixedSha256
    query_strategy_hash: PrefixedSha256
    query_contract_version: Literal["showra.growth.account-discovery-exact-query.v1"] = (
        "showra.growth.account-discovery-exact-query.v1"
    )
    max_pages: int = Field(ge=1, le=10)
    max_calls: int = Field(ge=1, le=20)
    max_cost_micros: int = Field(ge=0, le=100_000_000)
    operation_kind: Literal["ACCOUNT_DISCOVERY"] = "ACCOUNT_DISCOVERY"
    legacy_search_run_write_allowed: Literal[False] = False

    @model_validator(mode="after")
    def search_run_plan_hash_is_exact(self) -> LiveResearchExactSearchRunPlanV1:
        if self.query_hash != f"sha256:{canonical_payload_hash(self.query_document)}":
            raise ValueError("exact SearchRun query hash drifted")
        if self.query_strategy_hash != self.query_hash:
            raise ValueError("exact SearchRun strategy hash must freeze its exact query")
        expected = canonical_payload_hash(
            self.model_dump(
                mode="json",
                exclude={"search_run_plan_ref", "search_run_plan_hash"},
            )
        )
        if (
            self.search_run_plan_hash != expected
            or self.search_run_plan_ref != f"live-search-run-plan:{expected[:32]}"
        ):
            raise ValueError("exact SearchRun plan hash drifted")
        return self


class LiveResearchExactSearchVariantPlanV1(StrictJourneyRuntimeDTO):
    variant_id: AgentReference
    study_plan: LiveResearchExactStudyPlanV1
    search_run_plan: LiveResearchExactSearchRunPlanV1

    @model_validator(mode="after")
    def exact_variant_lineage(self) -> LiveResearchExactSearchVariantPlanV1:
        if (
            self.study_plan.variant_id != self.variant_id
            or self.search_run_plan.variant_id != self.variant_id
            or self.search_run_plan.study_plan_ref != self.study_plan.study_plan_ref
            or self.search_run_plan.study_plan_hash != self.study_plan.study_plan_hash
        ):
            raise ValueError("variant, Study plan and SearchRun plan lineage differ")
        return self


class LiveResearchExactSearchContractGapV1(StrictJourneyRuntimeDTO):
    target_contract: Reference
    reason_code: ReasonCode
    required_fields: tuple[SafeFieldName, ...] = Field(min_length=1, max_length=16)


class LiveResearchExactSearchPreparationRequestV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.exact-search-preparation-request.v1"] = (
        "showra.growth.exact-search-preparation-request.v1"
    )
    idempotency_key: Reference
    authority: LiveResearchExactSearchAuthorityV1
    authority_hash: ContentHash
    product_truth_receipt: LiveResearchProductTruthReceiptV1
    product_truth_receipt_hash: ContentHash
    product_binding: LiveResearchExactSearchProductBindingV1
    product_binding_hash: ContentHash
    hypothesis_proposal: LiveHypothesisProposalV2
    hypothesis_stage: LiveResearchAcceptedAgentStageV1
    growth_lead_selection: GrowthLeadSelectionV2
    growth_lead_stage: LiveResearchAcceptedAgentStageV1
    query_plan: AccountDiscoveryQueryPlanV2
    query_plan_stage: LiveResearchAcceptedAgentStageV1
    risk_review: QueryPlanRiskReviewV2
    risk_review_stage: LiveResearchAcceptedAgentStageV1
    provider_snapshot: LiveResearchExactSearchProviderSnapshotV1
    provider_snapshot_hash: ContentHash


class LiveResearchExactSearchPreparationReceiptV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.exact-search-preparation-receipt.v1"] = (
        "showra.growth.exact-search-preparation-receipt.v1"
    )
    idempotency_key: Reference
    request_hash: ContentHash
    preparation_ref: Reference
    receipt_hash: ContentHash
    status: ExactSearchPreparationStatusV1
    execution_disposition: ExactSearchExecutionDispositionV1
    hypothesis_preparation: LiveResearchHypothesisMaterializationPreparationV1 | None = None
    variant_plans: tuple[LiveResearchExactSearchVariantPlanV1, ...] = Field(
        default=(),
        max_length=8,
    )
    contract_gaps: tuple[LiveResearchExactSearchContractGapV1, ...] = Field(
        default=(),
        max_length=12,
    )
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=16)
    preparation_frozen: Literal[True] = True
    durable_preparation_recorded: Literal[False] = False
    execution_admitted: Literal[False] = False
    hypothesis_write_count: Literal[0] = 0
    study_write_count: Literal[0] = 0
    search_run_write_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0

    @model_validator(mode="after")
    def preparation_never_implies_execution(
        self,
    ) -> LiveResearchExactSearchPreparationReceiptV1:
        if self.status is ExactSearchPreparationStatusV1.PREPARED:
            if self.hypothesis_preparation is None or not self.variant_plans:
                raise ValueError("PREPARED receipt requires hypothesis and variant plans")
            if not self.contract_gaps:
                raise ValueError("V1 preparation must expose its legacy contract gaps")
        elif self.hypothesis_preparation is not None or self.variant_plans:
            raise ValueError("BLOCKED receipt cannot carry executable-looking plans")
        expected = canonical_payload_hash(self.model_dump(mode="json", exclude={"receipt_hash"}))
        if self.receipt_hash != expected:
            raise ValueError("exact-search preparation receipt hash drifted")
        return self


class LiveResearchExactSearchPreparationLedgerEntryV1(StrictJourneyRuntimeDTO):
    """Typed TeamRun/PostgreSQL CAS entry for one pure preparation receipt."""

    schema_version: Literal["showra.growth.exact-search-preparation-ledger.v1"] = (
        "showra.growth.exact-search-preparation-ledger.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    idempotency_key: Reference
    request_hash: ContentHash
    preparation_ref: Reference
    preparation_receipt_hash: ContentHash
    preparation_receipt: LiveResearchExactSearchPreparationReceiptV1
    durable_preparation_recorded: Literal[True] = True
    execution_admitted: Literal[False] = False
    provider_call_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0

    @model_validator(mode="after")
    def immutable_receipt_identity_matches(
        self,
    ) -> LiveResearchExactSearchPreparationLedgerEntryV1:
        receipt = self.preparation_receipt
        if (
            self.idempotency_key != receipt.idempotency_key
            or self.request_hash != receipt.request_hash
            or self.preparation_ref != receipt.preparation_ref
            or self.preparation_receipt_hash != receipt.receipt_hash
        ):
            raise ValueError("durable exact-search preparation identity drifted")
        return self


__all__ = [
    "ExactSearchExecutionDispositionV1",
    "ExactSearchPreparationStatusV1",
    "LiveResearchAcceptedAgentStageV1",
    "LiveResearchAccountDiscoveryExactQueryDocumentV1",
    "LiveResearchExactSearchAuthorityV1",
    "LiveResearchExactSearchContractGapV1",
    "LiveResearchExactSearchPreparationLedgerEntryV1",
    "LiveResearchExactSearchPreparationReceiptV1",
    "LiveResearchExactSearchPreparationRequestV1",
    "LiveResearchExactSearchProductBindingV1",
    "LiveResearchExactSearchProviderSnapshotV1",
    "LiveResearchExactSearchRunPlanV1",
    "LiveResearchExactSearchVariantPlanV1",
    "LiveResearchExactStudyPlanV1",
    "LiveResearchHypothesisMaterializationPreparationV1",
]
