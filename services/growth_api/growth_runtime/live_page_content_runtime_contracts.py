"""Replay-stable contracts for the proposal-only LIVE page-content lane.

This module is deliberately free of Django imports so Temporal Workflows may
import every DTO without initializing the ORM.  The run input contains only
stable references, hashes, versions, and bounded execution metadata; product,
account, and evidence text is loaded by a Django Activity into the separate
``ContentResearchInputV1`` model boundary.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .live_page_content_contracts import (
    LandingSemanticProposalV1,
    canonical_live_page_content_hash,
)

Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ContentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
FailureCode = Annotated[
    str,
    Field(min_length=1, max_length=120, pattern=r"^[A-Z][A-Z0-9_]*$"),
]
IdempotencyKey = Annotated[
    str,
    Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]


class StrictLivePageContentRuntimeDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class LivePageContentRunInputV1(StrictLivePageContentRuntimeDTO):
    """Immutable ref-only fence for one Journey-pinned ContentSpecialist run."""

    schema_version: Literal["showra.growth.live-page-content-run-input.v1"] = (
        "showra.growth.live-page-content-run-input.v1"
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
    journey_ref: Reference
    journey_version: int = Field(ge=1)
    journey_content_hash: ContentHash
    qualification_snapshot_ref: Reference
    qualification_snapshot_hash: ContentHash
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash
    prompt_bundle_version: Reference = "live-page-content-prompts-v1"
    model_bundle_version: Reference = "live-page-content-model-bundle-v1"
    toolset_version: Literal["no-tools-v1"] = "no-tools-v1"
    policy_bundle_version: Reference = "live-page-content-application-policy-v1"
    template_version: Reference = "sintera-pm-dfm-v1"
    page_validity_days: int = Field(default=14, ge=1, le=30)
    page_action_version: Literal[1] = 1
    deadline_seconds: int = Field(default=180, ge=30, le=600)
    model_request_limit: Literal[1] = 1
    research_provider_call_limit: Literal[0] = 0
    # create + publish + validate are the successful path.  One additional
    # call is reserved exclusively for fail-closed compensation via disable.
    page_provider_call_limit: Literal[4] = 4
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0


class LivePageContentRunPreparationV1(StrictLivePageContentRuntimeDTO):
    schema_version: Literal["showra.growth.live-page-content-run-preparation.v1"] = (
        "showra.growth.live-page-content-run-preparation.v1"
    )
    run_input: LivePageContentRunInputV1
    created: bool
    work_item_count: Literal[1] = 1
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


class LivePageContentModelUsageV1(StrictLivePageContentRuntimeDTO):
    requests: Literal[1] = 1
    input_tokens: int = Field(ge=0, le=16_384)
    output_tokens: int = Field(ge=0, le=4_096)
    total_tokens: int = Field(ge=0, le=20_480)
    tool_calls: Literal[0] = 0

    @model_validator(mode="after")
    def total_reconciles(self) -> LivePageContentModelUsageV1:
        if self.total_tokens != self.input_tokens + self.output_tokens:
            raise ValueError("total_tokens must equal input_tokens plus output_tokens")
        return self


class LandingProposalWriteV1(StrictLivePageContentRuntimeDTO):
    """One model result presented to the deterministic proposal application."""

    schema_version: Literal["showra.growth.landing-proposal-write.v1"] = (
        "showra.growth.landing-proposal-write.v1"
    )
    run_input: LivePageContentRunInputV1
    proposal: LandingSemanticProposalV1
    proposal_hash: ContentHash
    model_usage: LivePageContentModelUsageV1
    idempotency_key: IdempotencyKey
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def proposal_matches_frozen_run(self) -> LandingProposalWriteV1:
        run = self.run_input
        proposal = self.proposal
        if canonical_live_page_content_hash(proposal) != self.proposal_hash:
            raise ValueError("proposal_hash does not match the typed proposal")
        expected = (
            (proposal.lineage.organization_id, run.organization_id),
            (proposal.lineage.team_run_id, run.team_run_id),
            (proposal.lineage.work_item_ref, run.work_item_ref),
            (proposal.lineage.mandate_ref, run.mandate_ref),
            (proposal.lineage.mandate_content_hash, run.mandate_content_hash),
            (proposal.lineage.subject_ref, run.journey_ref),
            (proposal.lineage.subject_content_hash, run.journey_content_hash),
            (proposal.lineage.prompt_bundle_version, run.prompt_bundle_version),
            (proposal.lineage.model_bundle_version, run.model_bundle_version),
            (proposal.lineage.toolset_version, run.toolset_version),
            (proposal.lineage.policy_bundle_version, run.policy_bundle_version),
            (proposal.journey_ref, run.journey_ref),
            (proposal.journey_version, run.journey_version),
            (proposal.journey_content_hash, run.journey_content_hash),
            (proposal.qualification_snapshot_ref, run.qualification_snapshot_ref),
            (proposal.qualification_snapshot_hash, run.qualification_snapshot_hash),
            (proposal.catalog_product_ref, run.catalog_product_ref),
            (proposal.product_snapshot_ref, run.product_snapshot_ref),
            (proposal.product_snapshot_hash, run.product_snapshot_hash),
            (proposal.promotion_assessment_ref, run.promotion_assessment_ref),
            (proposal.promotion_assessment_hash, run.promotion_assessment_hash),
        )
        if any(actual != frozen for actual, frozen in expected):
            raise ValueError("landing proposal crossed its frozen run scope")
        return self


class LandingProposalApplicationReceiptV1(StrictLivePageContentRuntimeDTO):
    schema_version: Literal["showra.growth.landing-proposal-application-receipt.v1"] = (
        "showra.growth.landing-proposal-application-receipt.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    work_item_ref: Reference
    journey_ref: Reference
    journey_version: int = Field(ge=1)
    proposal_ref: Reference
    proposal_hash: ContentHash
    artifact_ref: Reference
    artifact_content_hash: ContentHash
    application_ref: Reference
    application_content_hash: ContentHash
    target_entity_type: Literal["ProspectJourney"] = "ProspectJourney"
    target_version: int = Field(ge=1)
    status: Literal["PROPOSAL_RECORDED"] = "PROPOSAL_RECORDED"
    proposal_only: Literal[True] = True
    created: bool
    domain_write_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def target_and_artifact_are_aligned(self) -> LandingProposalApplicationReceiptV1:
        if self.target_version != self.journey_version:
            raise ValueError("application target version must equal the frozen Journey version")
        if self.artifact_content_hash != self.proposal_hash:
            raise ValueError("artifact content hash must equal the proposal hash")
        return self


class LivePageContentMaterializationActionV1(StrEnum):
    MATERIALIZE_PRIVATE_PAGE = "MATERIALIZE_PRIVATE_PAGE"


class LivePageContentMaterializationRequestV1(StrictLivePageContentRuntimeDTO):
    """Authority-free request for the later deterministic page application service."""

    schema_version: Literal["showra.growth.live-page-content-materialization-request.v1"] = (
        "showra.growth.live-page-content-materialization-request.v1"
    )
    run_input: LivePageContentRunInputV1
    proposal_ref: Reference
    proposal_hash: ContentHash
    artifact_ref: Reference
    artifact_content_hash: ContentHash
    application_ref: Reference
    application_content_hash: ContentHash
    template_version: Reference
    expires_at: AwareDatetime
    logical_operation_ref: Reference
    action: Literal[LivePageContentMaterializationActionV1.MATERIALIZE_PRIVATE_PAGE] = (
        LivePageContentMaterializationActionV1.MATERIALIZE_PRIVATE_PAGE
    )
    action_version: int = Field(default=1, ge=1)
    idempotency_key: IdempotencyKey
    public_access_requested: Literal[False] = False
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def materialization_is_bound_to_proposal(self) -> LivePageContentMaterializationRequestV1:
        if self.artifact_content_hash != self.proposal_hash:
            raise ValueError("materialization Artifact must carry the proposal hash")
        return self


class LivePageContentMaterializationReceiptV1(StrictLivePageContentRuntimeDTO):
    schema_version: Literal["showra.growth.live-page-content-materialization-receipt.v1"] = (
        "showra.growth.live-page-content-materialization-receipt.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    journey_ref: Reference
    journey_version: int = Field(ge=1)
    proposal_hash: ContentHash
    application_ref: Reference
    application_content_hash: ContentHash
    page_ref: Reference
    page_version: int = Field(ge=1)
    page_content_hash: ContentHash
    expires_at: AwareDatetime
    private_access: Literal[True] = True
    public_access: Literal[False] = False
    created: bool
    provider_call_count: int = Field(ge=0, le=3)
    external_write_count: int = Field(ge=0, le=1)
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def counts_match_materialization(self) -> LivePageContentMaterializationReceiptV1:
        # Counts describe the complete idempotent logical operation, not the
        # current Activity invocation.  A Temporal response-loss retry reads
        # the already-committed page without another Provider call, but the
        # run ledger must still retain the original 3 calls / 1 external page.
        if (self.provider_call_count, self.external_write_count) != (3, 1):
            raise ValueError("ready page receipt must retain full operation totals")
        return self


class LivePageContentRunStatusV1(StrEnum):
    PRIVATE_PAGE_READY = "PRIVATE_PAGE_READY"


class LivePageContentRunResultV1(StrictLivePageContentRuntimeDTO):
    schema_version: Literal["showra.growth.live-page-content-run-result.v1"] = (
        "showra.growth.live-page-content-run-result.v1"
    )
    run_input: LivePageContentRunInputV1
    application_receipt: LandingProposalApplicationReceiptV1
    materialization_receipt: LivePageContentMaterializationReceiptV1
    model_usage: LivePageContentModelUsageV1
    status: Literal[LivePageContentRunStatusV1.PRIVATE_PAGE_READY] = (
        LivePageContentRunStatusV1.PRIVATE_PAGE_READY
    )
    provider_call_count: int = Field(ge=0, le=3)
    external_write_count: int = Field(ge=0, le=1)
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def receipts_share_one_run(self) -> LivePageContentRunResultV1:
        run = self.run_input
        application = self.application_receipt
        page = self.materialization_receipt
        if any(
            (
                application.organization_id != run.organization_id,
                application.team_run_id != run.team_run_id,
                application.work_item_ref != run.work_item_ref,
                application.journey_ref != run.journey_ref,
                application.journey_version != run.journey_version,
                page.organization_id != run.organization_id,
                page.team_run_id != run.team_run_id,
                page.journey_ref != run.journey_ref,
                page.proposal_hash != application.proposal_hash,
                page.application_ref != application.application_ref,
                page.application_content_hash != application.application_content_hash,
                self.provider_call_count != page.provider_call_count,
                self.external_write_count != page.external_write_count,
            )
        ):
            raise ValueError("page-content result receipts crossed the frozen run scope")
        return self


class LivePageContentFinalizeRequestV1(StrictLivePageContentRuntimeDTO):
    schema_version: Literal["showra.growth.live-page-content-finalize-request.v1"] = (
        "showra.growth.live-page-content-finalize-request.v1"
    )
    result: LivePageContentRunResultV1
    result_hash: ContentHash
    idempotency_key: IdempotencyKey

    @model_validator(mode="after")
    def result_hash_matches(self) -> LivePageContentFinalizeRequestV1:
        if canonical_live_page_content_hash(self.result) != self.result_hash:
            raise ValueError("result_hash does not match the typed run result")
        return self


class LivePageContentFinalizeReceiptV1(StrictLivePageContentRuntimeDTO):
    schema_version: Literal["showra.growth.live-page-content-finalize-receipt.v1"] = (
        "showra.growth.live-page-content-finalize-receipt.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    status: Literal["COMPLETED"] = "COMPLETED"
    result_hash: ContentHash
    created: bool
    provider_call_count: int = Field(ge=0, le=3)
    external_write_count: int = Field(ge=0, le=1)
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0


class LivePageContentFailureStageV1(StrEnum):
    LOAD_RESEARCH_INPUT = "LOAD_RESEARCH_INPUT"
    CONTENT_MODEL = "CONTENT_MODEL"
    PERSIST_PROPOSAL = "PERSIST_PROPOSAL"
    MATERIALIZE_PRIVATE_PAGE = "MATERIALIZE_PRIVATE_PAGE"
    FINALIZE_RUN = "FINALIZE_RUN"
    WORKFLOW_DEADLINE = "WORKFLOW_DEADLINE"


class LivePageContentFailureRequestV1(StrictLivePageContentRuntimeDTO):
    """Deterministic terminal request for a non-cancellation run failure."""

    schema_version: Literal["showra.growth.live-page-content-failure-request.v1"] = (
        "showra.growth.live-page-content-failure-request.v1"
    )
    run_input: LivePageContentRunInputV1
    stage: LivePageContentFailureStageV1
    error_code: FailureCode
    failure_hash: ContentHash
    idempotency_key: IdempotencyKey
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def failure_hash_matches(self) -> LivePageContentFailureRequestV1:
        expected = canonical_live_page_content_hash(
            {
                "run_input": self.run_input.model_dump(mode="json"),
                "stage": self.stage,
                "error_code": self.error_code,
            }
        )
        if self.failure_hash != expected:
            raise ValueError("failure_hash does not match the terminal failure")
        return self


class LivePageContentFailureReceiptV1(StrictLivePageContentRuntimeDTO):
    schema_version: Literal["showra.growth.live-page-content-failure-receipt.v1"] = (
        "showra.growth.live-page-content-failure-receipt.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    stage: LivePageContentFailureStageV1
    error_code: FailureCode
    failure_hash: ContentHash
    status: Literal["FAILED"] = "FAILED"
    created: bool
    provider_call_count: int = Field(ge=0, le=4)
    provider_call_count_exact: bool = True
    external_write_count: int = Field(ge=0, le=1)
    external_write_outcome_unknown: bool = False
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def ambiguous_counts_are_conservative(self) -> LivePageContentFailureReceiptV1:
        pre_io_stages = {
            LivePageContentFailureStageV1.LOAD_RESEARCH_INPUT,
            LivePageContentFailureStageV1.CONTENT_MODEL,
            LivePageContentFailureStageV1.PERSIST_PROPOSAL,
        }
        if self.stage in pre_io_stages and any(
            (
                self.provider_call_count != 0,
                not self.provider_call_count_exact,
                self.external_write_count != 0,
                self.external_write_outcome_unknown,
            )
        ):
            raise ValueError("pre-I/O failure cannot report page Provider ambiguity")
        if self.external_write_outcome_unknown and self.external_write_count != 0:
            raise ValueError("unknown external write outcome cannot be counted as durable")
        return self


def canonical_live_page_content_runtime_hash(
    value: BaseModel | dict[str, object],
) -> str:
    return canonical_live_page_content_hash(value)


__all__ = [
    "LandingProposalApplicationReceiptV1",
    "LandingProposalWriteV1",
    "LivePageContentFinalizeReceiptV1",
    "LivePageContentFinalizeRequestV1",
    "LivePageContentFailureReceiptV1",
    "LivePageContentFailureRequestV1",
    "LivePageContentFailureStageV1",
    "LivePageContentMaterializationActionV1",
    "LivePageContentMaterializationReceiptV1",
    "LivePageContentMaterializationRequestV1",
    "LivePageContentModelUsageV1",
    "LivePageContentRunInputV1",
    "LivePageContentRunPreparationV1",
    "LivePageContentRunResultV1",
    "LivePageContentRunStatusV1",
    "canonical_live_page_content_runtime_hash",
]
