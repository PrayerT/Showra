"""Closed contracts for an automatic continuation discovery round.

The initial nine-role TeamRun owns product selection, query generation, and
risk review.  A continuation round is deliberately narrower: it reuses those
accepted immutable inputs, executes one different window of the same official
query, and records unverified issuer evidence.  It cannot run proposal Agents,
load Catalog product truth, grant qualification, create a Journey, or contact
any customer.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, model_validator

from providers.contracts import canonical_sha256

from .journey_contracts import canonical_payload_hash
from .live_research_official_batch import LiveResearchOfficialBatchExecutionResultV2
from .live_research_official_document_authority import (
    LiveOfficialResearchCycleAuthorityV1,
)
from .live_research_official_search import LiveResearchOfficialSearchExecutionRequestV1
from .live_research_round_planning import (
    LiveResearchCycleDecisionV2,
    LiveResearchCyclePlanV2,
    LiveResearchRoundPlanV2,
    LiveResearchRoundSnapshotV2,
    LiveResearchSourceVerifierTerminalV2,
)
from .live_research_team_contracts import (
    ContentHash,
    Reference,
    StrictLiveResearchTeamDTO,
)
from .source_verifier_contracts import (
    SourceVerifierApplicationStatusV3,
    SourceVerifierRunInputV3,
    SourceVerifierRunResultV3,
)

DISCOVERY_ROUND_SOURCE_VERIFIER_ADMISSIONS_USAGE_KEY_V2 = (
    "live_research_discovery_round_source_verifier_admissions_v2"
)
DISCOVERY_ROUND_SOURCE_VERIFIER_ARTIFACTS_USAGE_KEY_V2 = (
    "live_research_discovery_round_source_verifier_artifacts_v2"
)
DISCOVERY_ROUND_SOURCE_VERIFIER_APPLICATIONS_USAGE_KEY_V2 = (
    "live_research_discovery_round_source_verifier_applications_v2"
)


class LiveResearchDiscoveryRoundStatusV2(StrEnum):
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"


class LiveResearchDiscoveryRoundSourceVerifierPlanV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-round-source-verifier-plan.v2"] = (
        "showra.growth.live-research-round-source-verifier-plan.v2"
    )
    issuer_key_ref: Reference
    issuer_terminal_result_ref: Reference
    issuer_terminal_result_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    run_input: SourceVerifierRunInputV3
    run_input_ref: Reference
    run_input_hash: ContentHash
    plan_ref: Reference
    plan_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")

    @model_validator(mode="after")
    def plan_is_hash_bound(self) -> Self:
        if (
            self.run_input.candidate_observation_ref == self.run_input.evidence_index_ref
            or self.run_input.evidence_index_ref != self.evidence_index_ref
            or self.run_input.evidence_index_hash != self.evidence_index_hash
            or canonical_payload_hash(self.run_input) != self.run_input_hash
            or self.run_input_ref != f"source-verifier-run-input:{self.run_input_hash[:32]}"
        ):
            raise ValueError("round SourceVerifier plan crossed its evidence input")
        body = self.model_dump(mode="json", exclude={"plan_ref", "plan_hash"})
        expected = canonical_sha256(body)
        if self.plan_hash != expected or self.plan_ref != (
            f"round-source-verifier-plan:{expected[7:39]}"
        ):
            raise ValueError("round SourceVerifier plan hash drifted")
        return self


def assert_live_research_discovery_source_verifier_result_v2(
    *,
    plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    result: SourceVerifierRunResultV3,
) -> None:
    """Reject any child receipt that is not the exact proposal-only closure.

    The same deterministic assertion is used at both the Workflow boundary and
    immediately before the Django port persists a successful terminal.  This
    keeps a forged child result from becoming authoritative merely because it
    is structurally valid as a standalone SourceVerifier result.
    """

    child_input = plan.run_input
    if (
        result.organization_id != child_input.organization_id
        or result.team_id != child_input.team_id
        or result.runtime_binding_id != child_input.runtime_binding_id
        or result.team_run_id != child_input.team_run_id
        or result.activation_epoch != child_input.activation_epoch
        or result.binding_generation != child_input.binding_generation
        or result.execution_mode != child_input.execution_mode
        or result.execution_profile != child_input.execution_profile
        or result.candidate_observation_ref != child_input.candidate_observation_ref
        or result.evidence_index_ref != child_input.evidence_index_ref
        or result.evidence_index_hash != child_input.evidence_index_hash
        or result.prompt_bundle_version != child_input.prompt_bundle_version
        or result.model_bundle_version != child_input.model_bundle_version
        or result.provider_call_count != 0
        or result.external_side_effect_count != 0
    ):
        raise ValueError("SourceVerifier child crossed immutable round scope")

    admission = result.admission
    if (
        not admission.admitted
        or admission.organization_id != child_input.organization_id
        or admission.team_id != child_input.team_id
        or admission.runtime_binding_id != child_input.runtime_binding_id
        or admission.team_run_id != child_input.team_run_id
        or admission.activation_epoch != child_input.activation_epoch
        or admission.binding_generation != child_input.binding_generation
        or admission.mandate_ref != child_input.mandate_ref
        or admission.mandate_version != child_input.mandate_version
        or admission.mandate_content_hash != child_input.mandate_content_hash
        or admission.study_ref != child_input.study_ref
        or admission.candidate_observation_ref != child_input.candidate_observation_ref
        or admission.search_run_ref != child_input.search_run_ref
        or admission.account_researcher_work_item_ref
        != child_input.account_researcher_work_item_ref
        or admission.source_verifier_work_item_ref != child_input.source_verifier_work_item_ref
        or admission.evidence_index_ref != child_input.evidence_index_ref
        or admission.evidence_index_hash != child_input.evidence_index_hash
        or admission.source_policy_set_ref != child_input.source_policy_set_ref
        or admission.source_policy_set_hash != child_input.source_policy_set_hash
        or admission.prompt_bundle_version != child_input.prompt_bundle_version
        or admission.model_bundle_version != child_input.model_bundle_version
        or admission.provider_call_count != 0
        or admission.external_side_effect_count != 0
    ):
        raise ValueError("SourceVerifier admission crossed immutable round scope")

    artifact = result.artifact_ref
    application = result.application_receipt
    usage = result.usage
    if artifact is None or application is None or usage is None:
        raise ValueError("successful SourceVerifier result lacks its receipts")
    if (
        artifact.organization_id != child_input.organization_id
        or artifact.team_run_id != child_input.team_run_id
        or artifact.source_verifier_work_item_ref != child_input.source_verifier_work_item_ref
        or artifact.candidate_observation_ref != child_input.candidate_observation_ref
        or not artifact.persisted
        or artifact.domain_write_count != 0
        or artifact.external_side_effect_count != 0
        or application.organization_id != child_input.organization_id
        or application.team_run_id != child_input.team_run_id
        or application.candidate_observation_ref != child_input.candidate_observation_ref
        or application.artifact_ref != artifact.artifact_ref
        or application.artifact_content_hash != artifact.content_hash
        or application.status != SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED
        or not application.proposal_application_recorded
        or application.qualification_grant_count != 0
        or application.domain_write_count != 0
        or application.external_side_effect_count != 0
        or usage.requests != 1
        or usage.tool_calls != 0
    ):
        raise ValueError("SourceVerifier child crossed proposal-only boundary")


class LiveResearchDiscoveryRoundBatchReceiptV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-discovery-round-batch-receipt.v2"] = (
        "showra.growth.live-research-discovery-round-batch-receipt.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    research_cycle_ref: Reference
    round_number: int = Field(ge=1, le=3)
    batch_result_ref: Reference
    batch_result_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    batch_result: LiveResearchOfficialBatchExecutionResultV2
    source_verifier_plans: tuple[LiveResearchDiscoveryRoundSourceVerifierPlanV2, ...] = Field(
        default=(), max_length=5
    )
    search_provider_call_count: Literal[1] = 1
    proposal_model_request_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0
    receipt_ref: Reference
    receipt_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")

    @model_validator(mode="after")
    def receipt_is_hash_bound(self) -> Self:
        if (
            self.batch_result.request.organization_id != self.organization_id
            or self.batch_result.request.team_run_id != self.team_run_id
            or self.batch_result.result_hash != self.batch_result_hash
            or self.batch_result_ref != f"official-batch-result:{self.batch_result_hash[7:39]}"
            or len({item.issuer_key_ref for item in self.source_verifier_plans})
            != len(self.source_verifier_plans)
        ):
            raise ValueError("discovery-round batch receipt crossed its result")
        body = self.model_dump(mode="json", exclude={"receipt_ref", "receipt_hash"})
        expected = canonical_sha256(body)
        if self.receipt_hash != expected or self.receipt_ref != (
            f"discovery-round-batch-receipt:{expected[7:39]}"
        ):
            raise ValueError("discovery-round batch receipt hash drifted")
        return self


class LiveResearchDiscoveryRoundSourceVerifierClaimV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-round-source-verifier-claim.v2"] = (
        "showra.growth.live-research-round-source-verifier-claim.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    issuer_key_ref: Reference
    plan_ref: Reference
    plan_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    state: Literal["BEGUN"] = "BEGUN"
    model_request_limit: Literal[1] = 1
    claim_ref: Reference
    claim_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")

    @model_validator(mode="after")
    def claim_is_hash_bound(self) -> Self:
        body = self.model_dump(mode="json", exclude={"claim_ref", "claim_hash"})
        expected = canonical_sha256(body)
        if self.claim_hash != expected or self.claim_ref != (
            f"round-source-verifier-claim:{expected[7:39]}"
        ):
            raise ValueError("round SourceVerifier claim hash drifted")
        return self


def assert_live_research_discovery_source_verifier_settlement_v2(
    *,
    batch: LiveResearchDiscoveryRoundBatchReceiptV2,
    claims: tuple[LiveResearchDiscoveryRoundSourceVerifierClaimV2, ...],
    terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...],
) -> None:
    """Bind every claim and terminal to its exact batch plan and evidence."""

    plans = batch.source_verifier_plans
    if not (len(plans) == len(claims) == len(terminals)):
        raise ValueError("SourceVerifier settlement cardinality drifted")
    issuer_terminals = {
        item.issuer_key.issuer_key_ref: item for item in batch.batch_result.issuer_terminal_results
    }
    for plan, claim, terminal in zip(plans, claims, terminals, strict=True):
        issuer_terminal = issuer_terminals.get(plan.issuer_key_ref)
        evidence = None if issuer_terminal is None else issuer_terminal.official_evidence
        if (
            issuer_terminal is None
            or evidence is None
            or plan.issuer_terminal_result_ref
            != f"official-issuer-terminal:{issuer_terminal.result_hash[7:39]}"
            or plan.issuer_terminal_result_hash != issuer_terminal.result_hash
            or plan.evidence_index_ref != evidence.evidence_index.evidence_index_ref
            or plan.evidence_index_hash != evidence.evidence_index.evidence_index_hash
            or claim.organization_id != batch.organization_id
            or claim.team_run_id != batch.team_run_id
            or claim.issuer_key_ref != plan.issuer_key_ref
            or claim.plan_ref != plan.plan_ref
            or claim.plan_hash != plan.plan_hash
            or claim.state != "BEGUN"
            or claim.model_request_limit != 1
            or terminal.issuer_key_ref != plan.issuer_key_ref
            or terminal.run_input_ref != plan.run_input_ref
            or terminal.run_input_hash != plan.run_input_hash
            or terminal.evidence_index_ref != plan.evidence_index_ref
            or terminal.evidence_index_hash != plan.evidence_index_hash
            or terminal.model_request_count != 1
        ):
            raise ValueError("SourceVerifier settlement crossed its exact batch plan")


class LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2(StrictLiveResearchTeamDTO):
    schema_version: Literal[
        "showra.growth.live-research-round-source-verifier-terminal-request.v2"
    ] = "showra.growth.live-research-round-source-verifier-terminal-request.v2"
    plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2
    claim: LiveResearchDiscoveryRoundSourceVerifierClaimV2
    state: Literal["SUCCEEDED", "FAILED", "UNKNOWN"]
    source_verifier_result: SourceVerifierRunResultV3 | None = None
    model_request_count: Literal[1] = 1
    failure_code: Reference | None = None

    @model_validator(mode="after")
    def terminal_shape_is_atomic(self) -> Self:
        if (
            self.claim.issuer_key_ref != self.plan.issuer_key_ref
            or self.claim.plan_ref != self.plan.plan_ref
            or self.claim.plan_hash != self.plan.plan_hash
        ):
            raise ValueError("SourceVerifier terminal crossed its pre-I/O claim")
        if self.state == "SUCCEEDED":
            result = self.source_verifier_result
            if result is None or self.failure_code is not None:
                raise ValueError("successful SourceVerifier terminal lacks its exact result")
            assert_live_research_discovery_source_verifier_result_v2(
                plan=self.plan,
                result=result,
            )
        elif self.source_verifier_result is not None or self.failure_code is None:
            raise ValueError("failed SourceVerifier terminal must be fail closed")
        return self


class LiveResearchDiscoveryRoundFinalizeRequestV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-discovery-round-finalize-request.v2"] = (
        "showra.growth.live-research-discovery-round-finalize-request.v2"
    )
    run_input: LiveResearchDiscoveryRoundRunInputV2
    batch_receipt: LiveResearchDiscoveryRoundBatchReceiptV2
    source_verifier_terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...] = Field(
        default=(), max_length=5
    )

    @model_validator(mode="after")
    def all_plans_are_terminal(self) -> Self:
        if self.batch_receipt.team_run_id != self.run_input.team_run_id or tuple(
            item.issuer_key_ref for item in self.batch_receipt.source_verifier_plans
        ) != tuple(item.issuer_key_ref for item in self.source_verifier_terminals):
            raise ValueError("discovery round cannot finalize before every verifier terminal")
        return self


class LiveResearchDiscoveryRoundLimitsV2(StrictLiveResearchTeamDTO):
    max_search_provider_calls: Literal[1] = 1
    max_documents: Literal[10] = 10
    max_issuer_verifications: int = Field(default=5, ge=1, le=5)
    max_official_pdf_fetches: int = Field(default=5, ge=1, le=5)
    max_proposal_model_requests: Literal[0] = 0
    max_source_verifier_model_requests: int = Field(default=5, ge=0, le=5)
    max_customer_side_effects: Literal[0] = 0
    max_external_writes: Literal[0] = 0
    deadline_seconds: int = Field(default=600, ge=60, le=900)
    network_activity_attempts: Literal[1] = 1
    persistence_activity_attempts: Literal[3] = 3

    @model_validator(mode="after")
    def one_fetch_slot_per_issuer(self) -> LiveResearchDiscoveryRoundLimitsV2:
        if self.max_issuer_verifications != self.max_official_pdf_fetches:
            raise ValueError("each continuation issuer requires exactly one PDF slot")
        if self.max_source_verifier_model_requests > self.max_issuer_verifications:
            raise ValueError("SourceVerifier requests cannot exceed selected issuers")
        return self


class LiveResearchDiscoveryRoundRunInputV2(StrictLiveResearchTeamDTO):
    """Ref-bounded input for one post-initial discovery TeamRun.

    ``source_execution_request`` is the accepted first-round request.  The
    Activity may only replace its TeamRun ref and inclusive date window with
    the values frozen in ``round_plan``; query terms, regions, Provider and
    both document authorities remain byte-for-byte unchanged.
    """

    schema_version: Literal["showra.growth.live-research-discovery-round-input.v2"] = (
        "showra.growth.live-research-discovery-round-input.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1
    official_research_cycle_authority_hash: ContentHash
    research_cycle_plan: LiveResearchCyclePlanV2
    completed_round_snapshots: tuple[LiveResearchRoundSnapshotV2, ...] = Field(
        min_length=1,
        max_length=2,
    )
    round_plan: LiveResearchRoundPlanV2
    source_team_run_ref: Reference
    source_team_run_result_ref: Reference
    source_team_run_result_hash: ContentHash
    source_query_plan_artifact_ref: Reference
    source_query_plan_artifact_hash: ContentHash
    source_risk_review_artifact_ref: Reference
    source_risk_review_artifact_hash: ContentHash
    source_verifier_prompt_bundle_version: Reference = "source-verifier-prompts-v3"
    source_verifier_model_bundle_version: Reference = "live-research-team-model-bundle-v1"
    source_execution_request: LiveResearchOfficialSearchExecutionRequestV1
    excluded_issuer_key_refs: tuple[Reference, ...] = Field(default=(), max_length=30)
    limits: LiveResearchDiscoveryRoundLimitsV2 = Field(
        default_factory=LiveResearchDiscoveryRoundLimitsV2
    )

    @model_validator(mode="after")
    def continuation_is_rooted_in_the_initial_accepted_search(
        self,
    ) -> LiveResearchDiscoveryRoundRunInputV2:
        if (
            self.official_research_cycle_authority.content_hash
            != self.official_research_cycle_authority_hash
        ):
            raise ValueError("official research cycle authority hash drifted")
        if self.source_execution_request.organization_id != self.organization_id:
            raise ValueError("source Search request crossed the organization fence")
        if self.source_execution_request.team_run_id != self.source_team_run_ref:
            raise ValueError("source Search request crossed the initial TeamRun fence")
        if (
            self.source_execution_request.query_plan_artifact_ref
            != self.source_query_plan_artifact_ref
            or self.source_execution_request.query_plan_artifact_hash
            != self.source_query_plan_artifact_hash
        ):
            raise ValueError("source QueryPlan lineage drifted")
        if len(self.excluded_issuer_key_refs) != len(set(self.excluded_issuer_key_refs)):
            raise ValueError("excluded issuer refs must be unique")
        if any(
            not value.startswith("cninfo-unverified-issuer:")
            for value in self.excluded_issuer_key_refs
        ):
            raise ValueError("continuation exclusions must be unverified CNInfo issuer keys")
        plan = self.round_plan
        snapshots = self.completed_round_snapshots
        if (
            self.research_cycle_plan.research_cycle_ref != plan.research_cycle_ref
            or self.research_cycle_plan.research_cycle_hash != plan.research_cycle_hash
            or self.research_cycle_plan.cycle_plan_hash != plan.cycle_plan_hash
            or plan.round_number != len(snapshots) + 1
            or tuple(item.round_number for item in snapshots) != tuple(range(1, plan.round_number))
            or any(
                item.research_cycle_ref != plan.research_cycle_ref
                or item.research_cycle_hash != plan.research_cycle_hash
                or item.cycle_plan_hash != plan.cycle_plan_hash
                for item in snapshots
            )
            or tuple(sorted(self.excluded_issuer_key_refs)) != plan.excluded_issuer_key_refs
            or self.source_execution_request.official_research_cycle_authority
            != self.official_research_cycle_authority
            or self.source_execution_request.official_research_cycle_authority_hash
            != self.official_research_cycle_authority_hash
            or plan.lineage.source_team_run_ref != self.source_team_run_ref
            or plan.lineage.query_plan_artifact_ref != self.source_query_plan_artifact_ref
            or plan.lineage.query_plan_artifact_hash != self.source_query_plan_artifact_hash
            or plan.lineage.risk_review_artifact_ref != self.source_risk_review_artifact_ref
            or plan.lineage.risk_review_artifact_hash != self.source_risk_review_artifact_hash
            or self.source_execution_request.query_plan.plan_ref != plan.lineage.query_plan_ref
            or self.source_execution_request.query_plan_artifact_hash
            != plan.lineage.query_plan_hash
        ):
            raise ValueError("continuation input crossed its frozen research cycle")
        return self


class LiveResearchDiscoveryRoundResultV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-discovery-round-result.v2"] = (
        "showra.growth.live-research-discovery-round-result.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    research_cycle_ref: Reference
    round_number: int = Field(ge=2, le=3)
    status: Literal[LiveResearchDiscoveryRoundStatusV2.COMPLETED] = (
        LiveResearchDiscoveryRoundStatusV2.COMPLETED
    )
    outcome: Literal["NOOP"] = "NOOP"
    round_snapshot: LiveResearchRoundSnapshotV2
    cycle_decision: LiveResearchCycleDecisionV2
    source_verifier_terminals: tuple[LiveResearchSourceVerifierTerminalV2, ...] = Field(
        default=(),
        max_length=5,
    )
    result_ref: Reference
    result_hash: ContentHash
    search_provider_call_count: Literal[1] = 1
    proposal_model_request_count: Literal[0] = 0
    source_verifier_model_request_count: int = Field(ge=0, le=5)
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    page_write_count: Literal[0] = 0
    channel_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def result_is_fully_settled(self) -> LiveResearchDiscoveryRoundResultV2:
        snapshot = self.round_snapshot
        if (
            snapshot.research_cycle_ref != self.research_cycle_ref
            or snapshot.round_number != self.round_number
            or snapshot.team_run_ref != self.team_run_id
            or snapshot.source_verifier_terminals != self.source_verifier_terminals
            or snapshot.source_verifier_model_request_count
            != self.source_verifier_model_request_count
            or self.source_verifier_model_request_count
            != sum(item.model_request_count for item in self.source_verifier_terminals)
        ):
            raise ValueError("continuation result was emitted before all verifier terminals")
        body = self.model_dump(mode="json", exclude={"result_ref", "result_hash"})
        expected = canonical_sha256(body).removeprefix("sha256:")
        if (
            self.result_hash != expected
            or self.result_ref != f"discovery-round-result:{expected[:32]}"
        ):
            raise ValueError("continuation result hash drifted")
        return self


class LiveResearchDiscoveryRoundTerminalRequestV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-discovery-round-terminal-request.v2"] = (
        "showra.growth.live-research-discovery-round-terminal-request.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    requested_status: Literal[
        LiveResearchDiscoveryRoundStatusV2.FAILED,
        LiveResearchDiscoveryRoundStatusV2.TIMED_OUT,
    ]
    reason_code: Reference


class LiveResearchDiscoveryRoundTerminalReceiptV2(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-discovery-round-terminal-receipt.v2"] = (
        "showra.growth.live-research-discovery-round-terminal-receipt.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    final_status: Literal[
        LiveResearchDiscoveryRoundStatusV2.FAILED,
        LiveResearchDiscoveryRoundStatusV2.TIMED_OUT,
    ]
    attempt_state: Literal["FAILED", "UNKNOWN"]
    reason_code: Reference


__all__ = [
    "LiveResearchDiscoveryRoundBatchReceiptV2",
    "LiveResearchDiscoveryRoundFinalizeRequestV2",
    "LiveResearchDiscoveryRoundLimitsV2",
    "LiveResearchDiscoveryRoundResultV2",
    "LiveResearchDiscoveryRoundRunInputV2",
    "LiveResearchDiscoveryRoundSourceVerifierClaimV2",
    "LiveResearchDiscoveryRoundSourceVerifierPlanV2",
    "LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2",
    "LiveResearchDiscoveryRoundStatusV2",
    "LiveResearchDiscoveryRoundTerminalReceiptV2",
    "LiveResearchDiscoveryRoundTerminalRequestV2",
]
