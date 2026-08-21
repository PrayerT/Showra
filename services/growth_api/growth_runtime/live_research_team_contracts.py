"""Ref-only contracts for one integrated nine-role LIVE research TeamRun.

The contracts make a role that cannot safely run visible as ``DEFER`` or
``BLOCK`` instead of silently omitting it from the company-team timeline.
They do not grant network, domain-write, page, channel, or send capability.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .journey_contracts import canonical_payload_hash
from .live_research_official_document_authority import (
    LiveOfficialResearchCycleAuthorityV1,
    OfficialPublicDocumentFetchAuthorityV1,
)
from .live_research_product_truth_contracts import LiveResearchProductTruthReceiptV1

Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ContentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ReasonCode = Annotated[
    str,
    Field(min_length=1, max_length=120, pattern=r"^[A-Z][A-Z0-9_]*$"),
]
EventType = Annotated[
    str,
    Field(min_length=1, max_length=120, pattern=r"^[A-Z][A-Z0-9_]*$"),
]


class StrictLiveResearchTeamDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class LiveResearchTeamRoleV1(StrEnum):
    PORTFOLIO_STRATEGIST = "PORTFOLIO_STRATEGIST"
    MARKET_RESEARCHER = "MARKET_RESEARCHER"
    GROWTH_LEAD = "GROWTH_LEAD"
    ACCOUNT_RESEARCHER = "ACCOUNT_RESEARCHER"
    RISK_REVIEWER = "RISK_REVIEWER"
    SOURCE_VERIFIER = "SOURCE_VERIFIER"
    EXPERIMENT_MANAGER = "EXPERIMENT_MANAGER"
    CONTENT_SPECIALIST = "CONTENT_SPECIALIST"
    ENGAGEMENT_AGENT = "ENGAGEMENT_AGENT"


# Risk review is intentionally before the first Search reservation.  Source
# verification is intentionally after discovery and before the round decision.
LIVE_RESEARCH_TEAM_ROLE_ORDER_V1 = tuple(LiveResearchTeamRoleV1)


class LiveResearchRoleDispositionV1(StrEnum):
    RUN = "RUN"
    DEFER = "DEFER"
    BLOCK = "BLOCK"


class LiveResearchBusinessDecisionV1(StrEnum):
    PROCEED = "PROCEED"
    ALLOW = "ALLOW"
    ITERATE = "ITERATE"
    STOP = "STOP"
    INCONCLUSIVE = "INCONCLUSIVE"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"
    DEFER = "DEFER"
    NO_ACTION = "NO_ACTION"


class LiveResearchTeamOutcomeV1(StrEnum):
    PROGRESSED = "PROGRESSED"
    BLOCKED = "BLOCKED"
    NOOP = "NOOP"


class LiveResearchTeamTerminalStatusV2(StrEnum):
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"


class LiveResearchTeamPersistedTerminalStatusV2(StrEnum):
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"


class LiveResearchExecutionLaneV3(StrEnum):
    """Server-resolved lane; never a caller or global-feature grant."""

    OFFICIAL_RESEARCH_EXECUTION = "OFFICIAL_RESEARCH_EXECUTION"
    EXACT_PREPARATION_ONLY = "EXACT_PREPARATION_ONLY"


class LiveResearchRoleWorkItemRefV1(StrictLiveResearchTeamDTO):
    role: LiveResearchTeamRoleV1
    work_item_ref: Reference


def _assert_complete_role_order(
    values: tuple[LiveResearchRoleWorkItemRefV1, ...]
    | tuple[LiveResearchRoleDirectiveV1, ...]
    | tuple[LiveResearchRoleTimelineEntryV1, ...],
) -> None:
    if tuple(value.role for value in values) != LIVE_RESEARCH_TEAM_ROLE_ORDER_V1:
        raise ValueError("all nine company-team roles must appear in canonical order")
    work_item_refs = tuple(value.work_item_ref for value in values)
    if len(work_item_refs) != len(set(work_item_refs)):
        raise ValueError("company-team role work item refs must be unique")


class LiveResearchRoleDirectiveV1(StrictLiveResearchTeamDTO):
    """Deterministic admission decision for whether one role may be invoked."""

    role: LiveResearchTeamRoleV1
    work_item_ref: Reference
    disposition: LiveResearchRoleDispositionV1
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    wake_event_type: EventType | None = None

    @model_validator(mode="after")
    def deferred_role_has_a_wake_event(self) -> LiveResearchRoleDirectiveV1:
        if self.disposition == LiveResearchRoleDispositionV1.DEFER:
            if self.wake_event_type is None:
                raise ValueError("DEFER requires an explicit wake event type")
        elif self.wake_event_type is not None:
            raise ValueError("only DEFER may carry a wake event type")
        return self


class LiveResearchTeamRunLimitsV1(StrictLiveResearchTeamDTO):
    max_roles: Literal[9] = 9
    max_model_requests: int = Field(default=9, ge=1, le=9)
    max_source_verifier_model_requests: int = Field(default=5, ge=1, le=5)
    max_research_provider_calls: int = Field(default=32, ge=0, le=64)
    max_customer_side_effects: Literal[0] = 0
    max_provider_sends: Literal[0] = 0
    deadline_seconds: int = Field(default=900, ge=60, le=3600)
    persistence_activity_attempts: Literal[3] = 3
    role_activity_attempts: Literal[1] = 1


class LiveResearchTeamRunInputV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-team-run-input.v1"] = (
        "showra.growth.live-research-team-run-input.v1"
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
    # Optional only for replay of histories created before the official-PDF
    # lane existed.  Every new Agent-led authorization requires the pair and
    # ProductTruth must echo the same Mandate-rooted authority.
    official_public_document_fetch_authority: OfficialPublicDocumentFetchAuthorityV1 | None = None
    official_public_document_fetch_authority_hash: ContentHash | None = None
    # Absent only for replay/one-shot Mandates created before automatic
    # multi-round discovery.  A scheduler must never ITERATE without this
    # Mandate-rooted aggregate authority and matching hash.
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1 | None = None
    official_research_cycle_authority_hash: ContentHash | None = None
    subject_ref: Reference
    subject_content_hash: ContentHash
    # The control plane creates the initial Supervisor input before Catalog I/O.
    # The Supervisor then replaces this ``None`` with the exact receipt returned
    # by its isolated product-truth child before starting WorkflowV2.
    product_truth_receipt: LiveResearchProductTruthReceiptV1 | None = None
    role_work_items: tuple[LiveResearchRoleWorkItemRefV1, ...] = Field(
        min_length=9,
        max_length=9,
    )
    limits: LiveResearchTeamRunLimitsV1 = Field(default_factory=LiveResearchTeamRunLimitsV1)

    @model_validator(mode="after")
    def complete_unique_role_work_items(self) -> LiveResearchTeamRunInputV1:
        _assert_complete_role_order(self.role_work_items)
        authority = self.official_public_document_fetch_authority
        authority_hash = self.official_public_document_fetch_authority_hash
        if (authority is None) != (authority_hash is None):
            raise ValueError("official document authority and hash must appear together")
        if authority is not None and authority.content_hash != authority_hash:
            raise ValueError("official document authority hash drifted")
        cycle_authority = self.official_research_cycle_authority
        cycle_authority_hash = self.official_research_cycle_authority_hash
        if (cycle_authority is None) != (cycle_authority_hash is None):
            raise ValueError("official research cycle authority and hash must appear together")
        if cycle_authority is not None and (
            cycle_authority.content_hash != cycle_authority_hash
            or authority is None
            or authority.max_fetches_per_search > 5
            or authority.max_fetches_per_search > cycle_authority.max_official_pdf_fetches_total
        ):
            raise ValueError("official research cycle authority crossed its document authority")
        _assert_product_truth_receipt_consistent(self)
        return self


def _assert_product_truth_receipt_consistent(
    run_input: LiveResearchTeamRunInputV1,
) -> None:
    receipt = run_input.product_truth_receipt
    if receipt is None:
        return
    authority = run_input.official_public_document_fetch_authority
    authority_hash = run_input.official_public_document_fetch_authority_hash
    cycle_authority = run_input.official_research_cycle_authority
    cycle_authority_hash = run_input.official_research_cycle_authority_hash
    if (
        receipt.organization_id != run_input.organization_id
        or receipt.team_id != run_input.team_id
        or receipt.runtime_binding_id != run_input.runtime_binding_id
        or receipt.requesting_team_run_ref != run_input.team_run_id
        or receipt.activation_epoch != run_input.activation_epoch
        or receipt.binding_generation != run_input.binding_generation
        or receipt.mandate_ref != run_input.mandate_ref
        or receipt.mandate_version != run_input.mandate_version
        or receipt.mandate_content_hash != run_input.mandate_content_hash
        or receipt.official_public_document_fetch_authority != authority
        or receipt.official_public_document_fetch_authority_hash != authority_hash
        or receipt.official_research_cycle_authority != cycle_authority
        or receipt.official_research_cycle_authority_hash != cycle_authority_hash
    ):
        raise ValueError("product-truth receipt crossed the TeamRun immutable fence")


class LiveResearchExecutionLaneRequestV3(StrictLiveResearchTeamDTO):
    """Ask PostgreSQL to resolve one lane from the immutable control graph."""

    schema_version: Literal["showra.growth.live-research-execution-lane-request.v3"] = (
        "showra.growth.live-research-execution-lane-request.v3"
    )
    run_input: LiveResearchTeamRunInputV1
    idempotency_key: Reference
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0


class LiveResearchExecutionLaneReceiptV3(StrictLiveResearchTeamDTO):
    """Hash-closed durable choice between legacy execution and preparation."""

    schema_version: Literal["showra.growth.live-research-execution-lane-receipt.v3"] = (
        "showra.growth.live-research-execution-lane-receipt.v3"
    )
    organization_id: Reference
    team_run_id: Reference
    mandate_ref: Reference
    mandate_content_hash: ContentHash
    execution_lane: LiveResearchExecutionLaneV3
    controlled_private_page_authority_ref: Reference | None = None
    controlled_private_page_authority_hash: (
        Annotated[
            str,
            Field(pattern=r"^sha256:[a-f0-9]{64}$"),
        ]
        | None
    ) = None
    lane_receipt_ref: Reference
    lane_receipt_hash: ContentHash
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    research_provider_call_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def lane_is_hash_closed(self) -> LiveResearchExecutionLaneReceiptV3:
        authority_values = (
            self.controlled_private_page_authority_ref,
            self.controlled_private_page_authority_hash,
        )
        if (self.execution_lane is LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY) != all(
            value is not None for value in authority_values
        ):
            raise ValueError("only the exact-preparation lane may carry private-page authority")
        digest = canonical_payload_hash(
            self.model_dump(mode="json", exclude={"lane_receipt_ref", "lane_receipt_hash"})
        )
        if (
            self.lane_receipt_hash != digest
            or self.lane_receipt_ref != f"live-research-execution-lane:{digest[:32]}"
        ):
            raise ValueError("execution-lane receipt hash is invalid")
        return self


class LiveResearchTeamRunAdmissionV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-team-run-admission.v1"] = (
        "showra.growth.live-research-team-run-admission.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    admitted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    role_directives: tuple[LiveResearchRoleDirectiveV1, ...] = Field(
        min_length=9,
        max_length=9,
    )
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def complete_unique_role_directives(self) -> LiveResearchTeamRunAdmissionV1:
        _assert_complete_role_order(self.role_directives)
        if not self.admitted and any(
            directive.disposition == LiveResearchRoleDispositionV1.RUN
            for directive in self.role_directives
        ):
            raise ValueError("a rejected TeamRun cannot admit any role invocation")
        return self


class LiveResearchRoleExecutionRequestV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-role-execution-request.v1"] = (
        "showra.growth.live-research-role-execution-request.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    role: LiveResearchTeamRoleV1
    work_item_ref: Reference
    role_ordinal: int = Field(ge=1, le=9)
    subject_ref: Reference
    subject_content_hash: ContentHash
    predecessor_artifact_refs: tuple[Reference, ...] = Field(default=(), max_length=8)
    predecessor_application_refs: tuple[Reference, ...] = Field(default=(), max_length=8)
    idempotency_key: Reference


class LiveResearchRoleDispositionRequestV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-role-disposition-request.v1"] = (
        "showra.growth.live-research-role-disposition-request.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    role: LiveResearchTeamRoleV1
    work_item_ref: Reference
    role_ordinal: int = Field(ge=1, le=9)
    disposition: Literal[
        LiveResearchRoleDispositionV1.DEFER,
        LiveResearchRoleDispositionV1.BLOCK,
    ]
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    wake_event_type: EventType | None = None
    idempotency_key: Reference

    @model_validator(mode="after")
    def deferred_role_has_a_wake_event(self) -> LiveResearchRoleDispositionRequestV1:
        if self.disposition == LiveResearchRoleDispositionV1.DEFER:
            if self.wake_event_type is None:
                raise ValueError("DEFER requires an explicit wake event type")
        elif self.wake_event_type is not None:
            raise ValueError("BLOCK cannot carry a wake event type")
        return self


class LiveResearchRoleTimelineEntryV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-role-timeline-entry.v1"] = (
        "showra.growth.live-research-role-timeline-entry.v1"
    )
    role: LiveResearchTeamRoleV1
    work_item_ref: Reference
    disposition: LiveResearchRoleDispositionV1
    started_ordinal: int = Field(ge=1, le=18)
    completed_ordinal: int = Field(ge=2, le=18)
    business_decision: LiveResearchBusinessDecisionV1
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    wake_event_type: EventType | None = None
    model_request_count: int = Field(ge=0, le=5)
    artifact_ref: Reference | None = None
    application_ref: Reference | None = None
    research_provider_call_count: int = Field(default=0, ge=0, le=64)
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def disposition_matches_execution_shape(self) -> LiveResearchRoleTimelineEntryV1:
        if self.completed_ordinal <= self.started_ordinal:
            raise ValueError("role completion must follow role start")
        if self.disposition == LiveResearchRoleDispositionV1.RUN:
            if (
                (
                    self.model_request_count != 1
                    if self.role != LiveResearchTeamRoleV1.SOURCE_VERIFIER
                    else not 1 <= self.model_request_count <= 5
                )
                or self.artifact_ref is None
                or self.application_ref is None
                or self.wake_event_type is not None
                or self.business_decision
                in {
                    LiveResearchBusinessDecisionV1.DEFER,
                    LiveResearchBusinessDecisionV1.NO_ACTION,
                }
            ):
                raise ValueError("RUN must carry one model request and applied Artifact refs")
        else:
            if (
                (
                    self.model_request_count != 0
                    and not (
                        self.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
                        and self.disposition == LiveResearchRoleDispositionV1.DEFER
                        and 1 <= self.model_request_count <= 5
                        and "SOURCE_VERIFIER_INITIAL_BATCH_NO_SUCCESSFUL_PROPOSAL"
                        in self.reason_codes
                    )
                )
                or self.artifact_ref is not None
                or self.application_ref is not None
                or self.research_provider_call_count != 0
            ):
                raise ValueError("DEFER/BLOCK must not fabricate Agent execution evidence")
            if self.disposition == LiveResearchRoleDispositionV1.DEFER:
                if (
                    self.business_decision != LiveResearchBusinessDecisionV1.DEFER
                    or self.wake_event_type is None
                ):
                    raise ValueError("DEFER requires a wake event and DEFER business decision")
            elif (
                self.business_decision != LiveResearchBusinessDecisionV1.BLOCK
                or self.wake_event_type is not None
            ):
                raise ValueError("BLOCK requires a BLOCK business decision and no wake event")
        return self


class LiveResearchTeamTimelineV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-team-timeline.v1"] = (
        "showra.growth.live-research-team-timeline.v1"
    )
    entries: tuple[LiveResearchRoleTimelineEntryV1, ...] = Field(
        min_length=9,
        max_length=9,
    )
    model_request_count: int = Field(ge=0, le=13)
    research_provider_call_count: int = Field(ge=0, le=64)
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def complete_ordered_and_reconciled(self) -> LiveResearchTeamTimelineV1:
        _assert_complete_role_order(self.entries)
        previous_completion = 0
        for entry in self.entries:
            if entry.started_ordinal <= previous_completion:
                raise ValueError("role timeline entries must not overlap or run out of order")
            previous_completion = entry.completed_ordinal
        if self.model_request_count != sum(entry.model_request_count for entry in self.entries):
            raise ValueError("timeline model request count does not reconcile")
        if self.research_provider_call_count != sum(
            entry.research_provider_call_count for entry in self.entries
        ):
            raise ValueError("timeline research provider call count does not reconcile")
        return self


class LiveResearchTeamRunResultV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-team-run-result.v1"] = (
        "showra.growth.live-research-team-run-result.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    admission: LiveResearchTeamRunAdmissionV1
    timeline: LiveResearchTeamTimelineV1
    outcome: LiveResearchTeamOutcomeV1
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def result_scope_and_outcome_are_consistent(self) -> LiveResearchTeamRunResultV1:
        if (
            self.admission.organization_id != self.organization_id
            or self.admission.team_run_id != self.team_run_id
        ):
            raise ValueError("admission and result must share one TeamRun scope")
        dispositions = tuple(entry.disposition for entry in self.timeline.entries)
        expected = (
            LiveResearchTeamOutcomeV1.BLOCKED
            if LiveResearchRoleDispositionV1.BLOCK in dispositions
            else LiveResearchTeamOutcomeV1.PROGRESSED
            if LiveResearchRoleDispositionV1.RUN in dispositions
            else LiveResearchTeamOutcomeV1.NOOP
        )
        # V2 distinguishes proposal work from buyer-evidence progress.  This
        # additive reason code keeps frozen V1 success histories replayable,
        # while allowing the new lane to close a fully recorded, zero-evidence
        # research cycle as NOOP rather than claiming business progress.
        if {
            "INTEGRATED_TEAM_TIMELINE_NO_BUYER_EVIDENCE",
            "BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED",
            "EXACT_SEARCH_PREPARATION_ONLY_COMPLETED",
        }.intersection(self.reason_codes):
            expected = LiveResearchTeamOutcomeV1.NOOP
        if self.outcome != expected:
            raise ValueError("TeamRun outcome does not match its role dispositions")
        return self


class LiveResearchExactPreparationCompletionRequestV3(StrictLiveResearchTeamDTO):
    """Complete a TeamRun only after its exact PREPARED ledger is durable."""

    schema_version: Literal[
        "showra.growth.live-research-exact-preparation-completion-request.v3"
    ] = "showra.growth.live-research-exact-preparation-completion-request.v3"
    run_input: LiveResearchTeamRunInputV1
    lane_receipt_ref: Reference
    lane_receipt_hash: ContentHash
    search_stage_receipt_ref: Reference
    exact_search_preparation_ref: Reference
    exact_search_preparation_hash: ContentHash
    completed_prefix: tuple[LiveResearchRoleTimelineEntryV1, ...] = Field(
        min_length=5,
        max_length=5,
    )
    idempotency_key: Reference
    research_provider_call_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def prefix_is_exactly_preparation_roles(
        self,
    ) -> LiveResearchExactPreparationCompletionRequestV3:
        if (
            tuple(entry.role for entry in self.completed_prefix)
            != (LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:5])
        ):
            raise ValueError("exact-preparation completion requires the canonical five-role prefix")
        return self


class LiveResearchTeamTerminalRequestV2(StrictLiveResearchTeamDTO):
    """Idempotent failure close requested only by the Temporal owner."""

    schema_version: Literal["showra.growth.live-research-team-terminal-request.v2"] = (
        "showra.growth.live-research-team-terminal-request.v2"
    )
    run_input: LiveResearchTeamRunInputV1
    requested_status: LiveResearchTeamTerminalStatusV2
    error_code: ReasonCode
    idempotency_key: Reference
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0


class LiveResearchTeamTerminalReceiptV2(StrictLiveResearchTeamDTO):
    """Actual PostgreSQL terminal state, including a successful late commit."""

    schema_version: Literal["showra.growth.live-research-team-terminal-receipt.v2"] = (
        "showra.growth.live-research-team-terminal-receipt.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    persisted_team_run: bool
    final_status: LiveResearchTeamPersistedTerminalStatusV2
    terminal_work_item_count: int = Field(ge=0, le=14)
    newly_terminalized: bool
    error_code: ReasonCode | None = None
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def terminal_shape_is_consistent(self) -> LiveResearchTeamTerminalReceiptV2:
        if not self.persisted_team_run and (
            self.terminal_work_item_count != 0 or self.newly_terminalized
        ):
            raise ValueError("an absent TeamRun cannot report terminalized WorkItems")
        if self.newly_terminalized and self.final_status not in {
            LiveResearchTeamPersistedTerminalStatusV2.CANCELLED,
            LiveResearchTeamPersistedTerminalStatusV2.FAILED,
            LiveResearchTeamPersistedTerminalStatusV2.TIMED_OUT,
        }:
            raise ValueError("only a cancelled or failure terminal may be newly terminalized")
        if (
            self.final_status
            in {
                LiveResearchTeamPersistedTerminalStatusV2.FAILED,
                LiveResearchTeamPersistedTerminalStatusV2.TIMED_OUT,
            }
            and self.persisted_team_run
            and self.error_code is None
        ):
            raise ValueError("a persisted failure terminal requires its error code")
        return self


__all__ = [
    "LIVE_RESEARCH_TEAM_ROLE_ORDER_V1",
    "LiveResearchBusinessDecisionV1",
    "LiveResearchExactPreparationCompletionRequestV3",
    "LiveResearchExecutionLaneReceiptV3",
    "LiveResearchExecutionLaneRequestV3",
    "LiveResearchExecutionLaneV3",
    "LiveResearchRoleDirectiveV1",
    "LiveResearchRoleDispositionRequestV1",
    "LiveResearchRoleDispositionV1",
    "LiveResearchRoleExecutionRequestV1",
    "LiveResearchRoleTimelineEntryV1",
    "LiveResearchRoleWorkItemRefV1",
    "LiveResearchTeamOutcomeV1",
    "LiveResearchTeamRoleV1",
    "LiveResearchTeamPersistedTerminalStatusV2",
    "LiveResearchTeamRunAdmissionV1",
    "LiveResearchTeamRunInputV1",
    "LiveResearchTeamRunLimitsV1",
    "LiveResearchTeamRunResultV1",
    "LiveResearchTeamTerminalReceiptV2",
    "LiveResearchTeamTerminalRequestV2",
    "LiveResearchTeamTerminalStatusV2",
    "LiveResearchTeamTimelineV1",
]
