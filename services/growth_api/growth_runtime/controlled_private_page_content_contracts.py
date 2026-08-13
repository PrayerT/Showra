"""Case-bound, ref-only ContentSpecialist contracts for controlled previews.

The model owns four enum/ordinal choices only.  All text, Claim, evidence,
authority, disclosure and zero-effect values are projected and hydrated by
deterministic code.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .controlled_private_page_model_manifest import (
    ControlledPrivatePageModelManifestV1,
    controlled_private_page_model_manifest_hash_v1,
    controlled_private_page_model_manifest_ref_v1,
)
from .live_page_content_contracts import (
    CTA_CAPABILITY_BY_INTENT_V1,
    ApprovedLandingClaimProjectionV1,
    LandingCTACapabilityCodeV1,
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    ProductCapacityStatusV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from .live_research_agent_contracts import LiveResearchAgentLineageV2

Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ContentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ReasonCode = Annotated[
    str,
    Field(min_length=1, max_length=120, pattern=r"^[A-Z][A-Z0-9_]*$"),
]
BoundedText = Annotated[str, Field(min_length=1, max_length=240)]
ControlledPrivatePageAdmissionClassV1 = Literal[
    "RESEARCH_REVIEW",
    "EVIDENCE_REVIEW",
]
ControlledPrivatePageUnknownGateCodeV1 = Literal[
    "ACCOUNT_TYPE",
    "APPLICATION_TECHNICAL_FIT",
    "EXCLUSION",
]
ControlledPrivatePageDisclosureRefV1 = Literal[
    "controlled-private-page-disclosure:research-review:zh-CN:v1",
    "controlled-private-page-disclosure:evidence-review:zh-CN:v1",
]


def _expected_unknown_gate_codes(
    admission_class: ControlledPrivatePageAdmissionClassV1,
) -> tuple[ControlledPrivatePageUnknownGateCodeV1, ...]:
    if admission_class == "RESEARCH_REVIEW":
        return ("APPLICATION_TECHNICAL_FIT",)
    return ("ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION")


def _expected_disclosure_ref(
    admission_class: ControlledPrivatePageAdmissionClassV1,
) -> ControlledPrivatePageDisclosureRefV1:
    if admission_class == "RESEARCH_REVIEW":
        return "controlled-private-page-disclosure:research-review:zh-CN:v1"
    return "controlled-private-page-disclosure:evidence-review:zh-CN:v1"


class _StrictDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ControlledPrivatePageContentInputV1(_StrictDTO):
    """Deterministic ProductSnapshot/private-review projection."""

    schema_version: Literal["showra.growth.controlled-private-page-content-input.v1"] = (
        "showra.growth.controlled-private-page-content-input.v1"
    )
    lineage: LiveResearchAgentLineageV2
    page_case_ref: Reference
    page_case_version: Literal[1] = 1
    page_case_content_hash: ContentHash
    qualification_projection_ref: Reference
    qualification_projection_hash: ContentHash
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    product_name: BoundedText
    product_category: BoundedText
    official_registry_identity: Literal["VERIFIED"] = "VERIFIED"
    account_region: BoundedText
    account_type: BoundedText
    verified_product_facts: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    supported_product_inferences: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    technical_constraint_facts: tuple[BoundedText, ...] = Field(min_length=1, max_length=8)
    capacity_status: ProductCapacityStatusV1
    approved_claims: tuple[ApprovedLandingClaimProjectionV1, ...] = Field(
        min_length=1,
        max_length=4,
    )
    account_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=4)
    unknown_codes: tuple[ControlledPrivatePageUnknownGateCodeV1, ...] = (
        "APPLICATION_TECHNICAL_FIT",
    )
    admission_class: ControlledPrivatePageAdmissionClassV1 = "RESEARCH_REVIEW"
    application_fit_gate_outcome: Literal["UNKNOWN"] = "UNKNOWN"
    disclosure_code: Literal["DRAWING_REVIEW_REQUIRED"] = "DRAWING_REVIEW_REQUIRED"
    fixed_disclosure_ref: ControlledPrivatePageDisclosureRefV1 = (
        "controlled-private-page-disclosure:research-review:zh-CN:v1"
    )
    allowed_page_emphases: tuple[PageEmphasisV1, ...] = (
        PageEmphasisV1.DFM_REVIEW,
        PageEmphasisV1.EVIDENCE_TRACEABILITY,
    )
    allowed_cta_intents: tuple[LandingCTAIntentV1, ...] = (LandingCTAIntentV1.DRAWING_REVIEW,)
    allowed_cta_capability_codes: tuple[LandingCTACapabilityCodeV1, ...] = (
        LandingCTACapabilityCodeV1.DRAWING_REVIEW_SUPPORTED,
    )
    allowed_unknown_disclosures: tuple[UnknownDisclosureV1, ...] = (
        UnknownDisclosureV1.EXPLICIT_BOTH,
    )
    interaction_authorization: Literal["NONE"] = "NONE"
    buyer_label_authorization: Literal["NONE"] = "NONE"
    delivery_authorization: Literal["NONE"] = "NONE"
    public_access: Literal[False] = False
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0

    @model_validator(mode="after")
    def exact_review_projection(self) -> ControlledPrivatePageContentInputV1:
        if not self.verified_product_facts and not self.supported_product_inferences:
            raise ValueError("content input requires typed ProductSnapshot knowledge")
        if set(self.verified_product_facts).intersection(self.supported_product_inferences):
            raise ValueError("verified and inferred ProductSnapshot knowledge overlap")
        if tuple(item.ordinal for item in self.approved_claims) != tuple(
            range(1, len(self.approved_claims) + 1)
        ):
            raise ValueError("Claim ordinals must be contiguous")
        if tuple(sorted(item.claim_ref for item in self.approved_claims)) != tuple(
            item.claim_ref for item in self.approved_claims
        ):
            raise ValueError("Claim cards must use canonical ref order")
        if set(self.allowed_cta_capability_codes) != {
            CTA_CAPABILITY_BY_INTENT_V1[value] for value in self.allowed_cta_intents
        }:
            raise ValueError("CTA allowlist is inconsistent")
        if self.unknown_codes != _expected_unknown_gate_codes(self.admission_class):
            raise ValueError("unknown gates do not match the private-page admission")
        if self.fixed_disclosure_ref != _expected_disclosure_ref(self.admission_class):
            raise ValueError("fixed disclosure does not match the private-page admission")
        return self


class ControlledPrivatePageSemanticProposalV1(_StrictDTO):
    schema_version: Literal["showra.growth.controlled-private-page-semantic-plan.v1"] = (
        "showra.growth.controlled-private-page-semantic-plan.v1"
    )
    lineage: LiveResearchAgentLineageV2
    proposal_ref: Reference
    content_input_hash: ContentHash
    page_case_ref: Reference
    page_case_version: Literal[1] = 1
    page_case_content_hash: ContentHash
    qualification_projection_ref: Reference
    qualification_projection_hash: ContentHash
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    selected_claim_refs: tuple[Reference, ...] = Field(min_length=1, max_length=4)
    selected_claim_content_hashes: tuple[ContentHash, ...] = Field(min_length=1, max_length=4)
    selected_claim_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)
    account_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=4)
    admission_class: ControlledPrivatePageAdmissionClassV1
    page_emphasis: PageEmphasisV1
    cta_intent: LandingCTAIntentV1
    selected_cta_capability_code: LandingCTACapabilityCodeV1
    unknown_disclosure: UnknownDisclosureV1
    capacity_status: ProductCapacityStatusV1
    unknown_codes: tuple[ControlledPrivatePageUnknownGateCodeV1, ...]
    disclosure_code: Literal["DRAWING_REVIEW_REQUIRED"] = "DRAWING_REVIEW_REQUIRED"
    fixed_disclosure_ref: ControlledPrivatePageDisclosureRefV1
    requires_deterministic_hydration: Literal[True] = True
    interaction_authorization: Literal["NONE"] = "NONE"
    buyer_label_authorization: Literal["NONE"] = "NONE"
    delivery_authorization: Literal["NONE"] = "NONE"
    public_access: Literal[False] = False
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def proposal_is_bounded(self) -> ControlledPrivatePageSemanticProposalV1:
        if len(self.selected_claim_refs) != len(self.selected_claim_content_hashes):
            raise ValueError("selected Claim refs/hashes do not align")
        if self.selected_cta_capability_code != CTA_CAPABILITY_BY_INTENT_V1[self.cta_intent]:
            raise ValueError("selected CTA capability is inconsistent")
        for values in (
            self.selected_claim_refs,
            self.selected_claim_content_hashes,
            self.selected_claim_evidence_refs,
            self.account_evidence_refs,
            self.unknown_codes,
        ):
            if len(values) != len(set(values)):
                raise ValueError("semantic plan values must be unique")
        if self.unknown_codes != _expected_unknown_gate_codes(self.admission_class):
            raise ValueError("semantic plan unknown gates crossed its admission")
        if self.fixed_disclosure_ref != _expected_disclosure_ref(self.admission_class):
            raise ValueError("semantic plan disclosure crossed its admission")
        return self


class ControlledPrivatePageContentRunInputV1(_StrictDTO):
    schema_version: Literal["showra.growth.controlled-private-page-content-run.v1"] = (
        "showra.growth.controlled-private-page-content-run.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    work_item_ref: Reference
    workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["LIVE"] = "LIVE"
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    page_case_ref: Reference
    page_case_version: Literal[1] = 1
    page_case_content_hash: ContentHash
    qualification_projection_ref: Reference
    qualification_projection_hash: ContentHash
    admission_class: ControlledPrivatePageAdmissionClassV1 = "RESEARCH_REVIEW"
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    model_manifest: ControlledPrivatePageModelManifestV1
    model_manifest_hash: ContentHash
    toolset_version: Literal["no-tools-v1"] = "no-tools-v1"
    policy_bundle_version: Reference
    model_request_limit: Literal[1] = 1
    tool_call_limit: Literal[0] = 0
    page_provider_call_limit: Literal[4] = 4
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0

    @model_validator(mode="after")
    def exact_model_manifest(self) -> ControlledPrivatePageContentRunInputV1:
        manifest = self.model_manifest
        if (
            controlled_private_page_model_manifest_hash_v1(manifest) != self.model_manifest_hash
            or self.model_bundle_version
            != controlled_private_page_model_manifest_ref_v1(self.model_manifest_hash)
            or self.prompt_bundle_version != manifest.prompt_bundle_version
            or self.policy_bundle_version != manifest.policy_bundle_version
            or self.toolset_version != manifest.toolset_version
            or self.model_request_limit != manifest.model_request_limit
            or self.tool_call_limit != manifest.tool_call_limit
        ):
            raise ValueError("controlled-page model manifest does not match its run")
        return self


class ControlledPrivatePageProposalWriteV1(_StrictDTO):
    run_input: ControlledPrivatePageContentRunInputV1
    proposal: ControlledPrivatePageSemanticProposalV1
    proposal_hash: ContentHash
    model_request_count: Literal[1] = 1
    tool_call_count: Literal[0] = 0

    @model_validator(mode="after")
    def write_matches_run(self) -> ControlledPrivatePageProposalWriteV1:
        if canonical_live_page_content_hash(self.proposal) != self.proposal_hash:
            raise ValueError("proposal hash mismatch")
        run = self.run_input
        proposal = self.proposal
        expected = (
            (proposal.page_case_ref, run.page_case_ref),
            (proposal.page_case_version, run.page_case_version),
            (proposal.page_case_content_hash, run.page_case_content_hash),
            (proposal.qualification_projection_ref, run.qualification_projection_ref),
            (proposal.qualification_projection_hash, run.qualification_projection_hash),
            (proposal.admission_class, run.admission_class),
            (proposal.product_snapshot_ref, run.product_snapshot_ref),
            (proposal.product_snapshot_hash, run.product_snapshot_hash),
        )
        if any(actual != frozen for actual, frozen in expected):
            raise ValueError("proposal crossed its PageCase run")
        return self


class ControlledPrivatePageProposalReceiptV1(_StrictDTO):
    organization_id: Reference
    team_run_id: Reference
    work_item_ref: Reference
    page_case_ref: Reference
    page_case_version: Literal[1]
    proposal_ref: Reference
    proposal_hash: ContentHash
    artifact_ref: Reference
    artifact_content_hash: ContentHash
    application_ref: Reference
    application_content_hash: ContentHash
    target_entity_type: Literal["ControlledPrivatePageCase"] = "ControlledPrivatePageCase"
    status: Literal["ACCEPTED_PLAN_RECORDED"] = "ACCEPTED_PLAN_RECORDED"
    created: bool
    page_provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


class ControlledPrivatePageMaterializationRequestV1(_StrictDTO):
    run_input: ControlledPrivatePageContentRunInputV1
    plan_receipt: ControlledPrivatePageProposalReceiptV1
    public_access_requested: Literal[False] = False
    page_provider_call_limit: Literal[4] = 4
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0

    @model_validator(mode="after")
    def accepted_plan_matches_run(self) -> ControlledPrivatePageMaterializationRequestV1:
        run = self.run_input
        receipt = self.plan_receipt
        if (
            receipt.organization_id != run.organization_id
            or receipt.team_run_id != run.team_run_id
            or receipt.work_item_ref != run.work_item_ref
            or receipt.page_case_ref != run.page_case_ref
            or receipt.page_case_version != run.page_case_version
        ):
            raise ValueError("accepted plan receipt crossed its PageCase run")
        return self


class ControlledPrivatePageMaterializationReceiptV1(_StrictDTO):
    organization_id: Reference
    team_run_id: Reference
    page_case_ref: Reference
    plan_artifact_ref: Reference
    plan_artifact_hash: ContentHash
    plan_application_ref: Reference
    plan_application_hash: ContentHash
    preview_version_ref: Reference
    provider_page_version_ref: Reference
    content_hash: Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
    status: Literal["READY"] = "READY"
    public_access: Literal[False] = False
    delivery_authorization: Literal["NONE"] = "NONE"
    buyer_label_authorization: Literal["NONE"] = "NONE"
    interaction_authorization: Literal["NONE"] = "NONE"
    provider_call_count: int = Field(ge=0, le=3)
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    created: bool


class ControlledPrivatePageContentRunResultV1(_StrictDTO):
    run_input: ControlledPrivatePageContentRunInputV1
    plan_receipt: ControlledPrivatePageProposalReceiptV1
    page_receipt: ControlledPrivatePageMaterializationReceiptV1
    model_request_count: Literal[1] = 1
    tool_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def result_is_one_case(self) -> ControlledPrivatePageContentRunResultV1:
        if (
            self.plan_receipt.page_case_ref != self.run_input.page_case_ref
            or self.page_receipt.page_case_ref != self.run_input.page_case_ref
            or self.page_receipt.plan_artifact_ref != self.plan_receipt.artifact_ref
            or self.page_receipt.plan_application_ref != self.plan_receipt.application_ref
        ):
            raise ValueError("content/page receipts crossed PageCase scope")
        return self


class ControlledPrivatePageContentFailureRequestV1(_StrictDTO):
    run_input: ControlledPrivatePageContentRunInputV1
    stage: Literal[
        "LOAD_INPUT",
        "MODEL",
        "PERSIST_PLAN",
        "MATERIALIZE_PAGE",
        "WORKFLOW_CANCELLED",
    ]
    error_code: ReasonCode


class ControlledPrivatePageContentFailureReceiptV1(_StrictDTO):
    organization_id: Reference
    team_run_id: Reference
    page_case_ref: Reference
    status: Literal["FAILED"] = "FAILED"
    error_code: ReasonCode
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


def hydrate_controlled_private_page_proposal_v1(
    content_input: ControlledPrivatePageContentInputV1,
    decision: LandingSemanticDecisionV1,
) -> ControlledPrivatePageSemanticProposalV1:
    if decision.page_emphasis not in content_input.allowed_page_emphases:
        raise ValueError("page emphasis is outside the frozen allowlist")
    if decision.cta_intent not in content_input.allowed_cta_intents:
        raise ValueError("CTA intent is outside the frozen allowlist")
    if decision.unknown_disclosure not in content_input.allowed_unknown_disclosures:
        raise ValueError("unknown disclosure is outside the frozen allowlist")
    by_ordinal = {item.ordinal: item for item in content_input.approved_claims}
    try:
        selected = tuple(by_ordinal[value] for value in decision.selected_claim_ordinals)
    except KeyError as exc:
        raise ValueError("selected Claim ordinal is outside the frozen projection") from exc
    input_hash = canonical_live_page_content_hash(content_input)
    decision_hash = canonical_live_page_content_hash(decision)
    proposal_ref = f"controlled-page-plan:{input_hash[:16]}{decision_hash[:16]}"
    return ControlledPrivatePageSemanticProposalV1(
        lineage=content_input.lineage,
        proposal_ref=proposal_ref,
        content_input_hash=input_hash,
        page_case_ref=content_input.page_case_ref,
        page_case_version=content_input.page_case_version,
        page_case_content_hash=content_input.page_case_content_hash,
        qualification_projection_ref=content_input.qualification_projection_ref,
        qualification_projection_hash=content_input.qualification_projection_hash,
        product_snapshot_ref=content_input.product_snapshot_ref,
        product_snapshot_hash=content_input.product_snapshot_hash,
        selected_claim_refs=tuple(item.claim_ref for item in selected),
        selected_claim_content_hashes=tuple(item.claim_content_hash for item in selected),
        selected_claim_evidence_refs=tuple(
            dict.fromkeys(ref for item in selected for ref in item.evidence_refs)
        ),
        account_evidence_refs=content_input.account_evidence_refs,
        admission_class=content_input.admission_class,
        page_emphasis=decision.page_emphasis,
        cta_intent=decision.cta_intent,
        selected_cta_capability_code=CTA_CAPABILITY_BY_INTENT_V1[decision.cta_intent],
        unknown_disclosure=decision.unknown_disclosure,
        capacity_status=content_input.capacity_status,
        unknown_codes=content_input.unknown_codes,
        fixed_disclosure_ref=content_input.fixed_disclosure_ref,
    )


__all__ = [
    "ControlledPrivatePageAdmissionClassV1",
    "ControlledPrivatePageContentInputV1",
    "ControlledPrivatePageContentFailureReceiptV1",
    "ControlledPrivatePageContentFailureRequestV1",
    "ControlledPrivatePageContentRunInputV1",
    "ControlledPrivatePageContentRunResultV1",
    "ControlledPrivatePageMaterializationReceiptV1",
    "ControlledPrivatePageMaterializationRequestV1",
    "ControlledPrivatePageProposalReceiptV1",
    "ControlledPrivatePageProposalWriteV1",
    "ControlledPrivatePageSemanticProposalV1",
    "ControlledPrivatePageUnknownGateCodeV1",
    "hydrate_controlled_private_page_proposal_v1",
]
