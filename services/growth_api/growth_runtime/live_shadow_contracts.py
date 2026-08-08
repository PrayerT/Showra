"""Small, ref-only DTOs for the send-disabled LIVE Shadow runtime."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .journey_contracts import ReasonCode, Reference, StrictJourneyRuntimeDTO
from .journey_contracts_v2 import Sha256Fingerprint

HmacSha256 = Annotated[str, Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$")]


class LiveShadowSupervisorStatus(StrEnum):
    STARTING = "STARTING"
    WAITING = "WAITING"
    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    COMPLETED = "COMPLETED"


class LiveShadowStrategy(StrEnum):
    ITERATE = "ITERATE"
    STOP = "STOP"
    INCONCLUSIVE = "INCONCLUSIVE"


class LiveNetworkAttemptStatus(StrEnum):
    """Terminal outcome of exactly one ledger-admitted external read."""

    SUCCEEDED = "SUCCEEDED"
    FAILED_RETRYABLE = "FAILED_RETRYABLE"
    FAILED_TERMINAL = "FAILED_TERMINAL"
    AMBIGUOUS = "AMBIGUOUS"


class LiveNetworkAttemptSettlementV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    attempt_ref: Reference
    status: Literal[
        LiveNetworkAttemptStatus.FAILED_RETRYABLE,
        LiveNetworkAttemptStatus.FAILED_TERMINAL,
        LiveNetworkAttemptStatus.AMBIGUOUS,
    ]
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)


class LiveShadowControlCommandV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-control.v1"] = (
        "showra.growth.live-shadow-control.v1"
    )
    command_id: Reference
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)


class LiveShadowRoundResultV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-round-result.v1"] = (
        "showra.growth.live-shadow-round-result.v1"
    )
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    round_result_ref: Reference
    round_result_hash: Sha256Fingerprint
    strategy_decision_ref: Reference
    strategy: LiveShadowStrategy
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=16)
    search_intent_ref: Reference
    search_receipt_ref: Reference | None = None
    candidate_count: int = Field(ge=0, le=10_000)
    net_new_candidate_count: int = Field(ge=0, le=10_000)
    source_evidence_count: int = Field(ge=0, le=100)
    external_read_request_count: int = Field(ge=0, le=100)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0


class LiveShadowCheckpointV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-checkpoint.v1"] = (
        "showra.growth.live-shadow-checkpoint.v1"
    )
    next_round_ordinal: int = Field(default=1, ge=1, le=4)
    continuation_count: int = Field(default=0, ge=0, le=2)
    completed_round_count: int = Field(default=0, ge=0, le=3)
    last_completed_at: AwareDatetime | None = None
    last_round_result_ref: Reference | None = None
    last_round_result_hash: Sha256Fingerprint | None = None
    last_strategy: LiveShadowStrategy | None = None
    last_applied_revision: int = Field(default=0, ge=0)
    seen_command_ids: tuple[Reference, ...] = Field(default=(), max_length=64)
    duplicate_command_count: int = Field(default=0, ge=0)
    rejected_command_count: int = Field(default=0, ge=0)
    pause_requested: bool = False
    external_read_request_count: int = Field(default=0, ge=0, le=300)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0

    @model_validator(mode="after")
    def consistent_progress(self) -> LiveShadowCheckpointV1:
        if self.completed_round_count != self.next_round_ordinal - 1:
            raise ValueError("completed rounds must immediately precede next round")
        result_fields = (
            self.last_completed_at,
            self.last_round_result_ref,
            self.last_round_result_hash,
            self.last_strategy,
        )
        if self.completed_round_count == 0 and any(value is not None for value in result_fields):
            raise ValueError("empty checkpoint cannot carry a round result")
        if self.completed_round_count > 0 and not all(value is not None for value in result_fields):
            raise ValueError("completed checkpoint requires complete result lineage")
        if self.continuation_count != min(self.completed_round_count, 2):
            raise ValueError("each non-final round must Continue-As-New exactly once")
        return self


class LiveShadowSupervisorInputV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-supervisor-input.v1"] = (
        "showra.growth.live-shadow-supervisor-input.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    study_ref: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=0)
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    scenario_id: Literal[None] = None
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_hash: Sha256Fingerprint
    product_snapshot_ref: Reference
    catalog_snapshot_id: Reference
    catalog_snapshot_version: int = Field(ge=1)
    catalog_snapshot_hash: Sha256Fingerprint
    hypothesis_ref: Reference
    hypothesis_hash: Sha256Fingerprint
    provider_registry_hash: Sha256Fingerprint
    source_policy_set_hash: Sha256Fingerprint
    source_fetch_policy_set_hash: Sha256Fingerprint | None = None
    network_policy_hash: Sha256Fingerprint
    round_schedule: tuple[AwareDatetime, AwareDatetime, AwareDatetime]
    minimum_round_spacing_seconds: int = Field(default=86_400, ge=60, le=604_800)
    request_hard_limit: int = Field(default=18, ge=3, le=100)
    cost_limit_microunits: int = Field(default=1_000_000, ge=0, le=1_000_000_000)
    max_source_fetches_per_round: int = Field(default=0, ge=0, le=5)
    checkpoint: LiveShadowCheckpointV1 = Field(default_factory=LiveShadowCheckpointV1)

    @field_validator("round_schedule")
    @classmethod
    def three_strict_utc_rounds(
        cls,
        value: tuple[datetime, datetime, datetime],
    ) -> tuple[datetime, datetime, datetime]:
        if any(item.utcoffset() != timedelta(0) for item in value):
            raise ValueError("round schedule must use explicit UTC timestamps")
        if not value[0] < value[1] < value[2]:
            raise ValueError("round schedule must be strictly increasing")
        return value

    @model_validator(mode="after")
    def checkpoint_matches_input(self) -> LiveShadowSupervisorInputV1:
        if self.checkpoint.last_applied_revision > self.domain_revision:
            raise ValueError("checkpoint revision exceeds Supervisor input revision")
        if (self.max_source_fetches_per_round > 0) != (
            self.source_fetch_policy_set_hash is not None
        ):
            raise ValueError(
                "source fetch capacity and frozen source-fetch policy must appear together"
            )
        return self


class LiveShadowRoundInputV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-round-input.v1"] = (
        "showra.growth.live-shadow-round-input.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    scheduled_at: AwareDatetime
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=0)
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    scenario_id: Literal[None] = None
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_hash: Sha256Fingerprint
    product_snapshot_ref: Reference
    catalog_snapshot_id: Reference
    catalog_snapshot_version: int = Field(ge=1)
    catalog_snapshot_hash: Sha256Fingerprint
    hypothesis_ref: Reference
    hypothesis_hash: Sha256Fingerprint
    provider_registry_hash: Sha256Fingerprint
    source_policy_set_hash: Sha256Fingerprint
    source_fetch_policy_set_hash: Sha256Fingerprint | None = None
    network_policy_hash: Sha256Fingerprint
    request_hard_limit: int = Field(ge=1, le=100)
    cost_limit_microunits: int = Field(ge=0, le=1_000_000_000)
    max_source_fetches: int = Field(ge=0, le=5)

    @model_validator(mode="after")
    def source_fetch_policy_matches_capacity(self) -> LiveShadowRoundInputV1:
        if (self.max_source_fetches > 0) != (self.source_fetch_policy_set_hash is not None):
            raise ValueError(
                "source fetch capacity and frozen source-fetch policy must appear together"
            )
        return self


class SearchIntentRefV1(StrictJourneyRuntimeDTO):
    search_intent_ref: Reference
    query_hash: Sha256Fingerprint
    provider_binding_ref: Reference
    provider_registry_hash: Sha256Fingerprint
    source_policy_set_hash: Sha256Fingerprint
    network_policy_hash: Sha256Fingerprint


class LiveShadowRoundPlanV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-round-plan.v1"] = (
        "showra.growth.live-shadow-round-plan.v1"
    )
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_intent: SearchIntentRefV1
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    customer_write_operation_count: Literal[0] = 0


class LiveShadowReserveSearchAttemptRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_intent: SearchIntentRefV1
    attempt_ordinal: int = Field(ge=1, le=3)


class SearchExecutionGrantRefV1(StrictJourneyRuntimeDTO):
    execution_grant_ref: Reference
    operation_key: Reference
    capability_hash: Sha256Fingerprint
    issued_at: AwareDatetime
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def lifetime_is_positive(self) -> SearchExecutionGrantRefV1:
        if self.expires_at <= self.issued_at:
            raise ValueError("search execution grant must expire after issue")
        return self


class SearchAttemptRefV1(StrictJourneyRuntimeDTO):
    """Frozen, quota-reserved request that the network zone may execute once."""

    search_attempt_ref: Reference
    search_intent_ref: Reference
    attempt_ordinal: int = Field(ge=1, le=3)
    provider_binding_ref: Reference
    provider_capabilities_hash: Sha256Fingerprint
    provider_registry_hash: Sha256Fingerprint
    source_policy_set_hash: Sha256Fingerprint
    network_policy_hash: Sha256Fingerprint
    query_hash: Sha256Fingerprint
    request_nonce: Sha256Fingerprint
    execution_request_hash: Sha256Fingerprint
    reservation_hash: Sha256Fingerprint
    reserved_at: AwareDatetime
    reservation_expires_at: AwareDatetime
    execution_grant: SearchExecutionGrantRefV1 | None = None

    @model_validator(mode="after")
    def reservation_window_is_positive(self) -> SearchAttemptRefV1:
        if self.reservation_expires_at <= self.reserved_at:
            raise ValueError("search attempt reservation must expire after it is created")
        if self.execution_grant is not None and (
            self.execution_grant.expires_at > self.reservation_expires_at
        ):
            raise ValueError("search execution grant cannot outlive its reservation")
        return self


class LiveShadowBeginSearchAttemptRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_attempt: SearchAttemptRefV1


class LiveShadowSearchRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_attempt: SearchAttemptRefV1


class StagedSearchResultRefV1(StrictJourneyRuntimeDTO):
    """Reference to a bounded signed Provider page in the isolated transfer store."""

    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    staged_result_ref: Reference
    search_intent_ref: Reference
    successful_attempt_ref: Reference
    attempt_ordinal: int = Field(ge=1, le=3)
    provider_binding_ref: Reference
    provider_registry_hash: Sha256Fingerprint
    source_policy_set_hash: Sha256Fingerprint
    network_policy_hash: Sha256Fingerprint
    query_hash: Sha256Fingerprint
    request_nonce: Sha256Fingerprint
    execution_request_hash: Sha256Fingerprint
    staged_result_hash: Sha256Fingerprint
    provider_receipt_payload_hash: Sha256Fingerprint
    transfer_store_ref: Reference
    transfer_store_key_id: Reference
    transfer_store_key_version: Reference
    transfer_capability_nonce: Sha256Fingerprint
    transfer_capability_epoch: int = Field(ge=1)
    transfer_capability_hmac: HmacSha256
    created_at: AwareDatetime
    expires_at: AwareDatetime
    byte_size: int = Field(ge=1, le=2_000_000)
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_transfer_lifetime(self) -> StagedSearchResultRefV1:
        if self.expires_at <= self.created_at:
            raise ValueError("staged search result must expire after creation")
        if self.expires_at - self.created_at > timedelta(minutes=10):
            raise ValueError("staged search result lifetime cannot exceed ten minutes")
        return self


class SearchNetworkAttemptOutcomeV1(StrictJourneyRuntimeDTO):
    status: LiveNetworkAttemptStatus
    search_attempt_ref: Reference
    staged_result: StagedSearchResultRefV1 | None = None
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def outcome_shape_matches_status(self) -> SearchNetworkAttemptOutcomeV1:
        if self.status is LiveNetworkAttemptStatus.SUCCEEDED:
            if self.staged_result is None:
                raise ValueError("successful search attempt requires a staged result")
            if self.staged_result.successful_attempt_ref != self.search_attempt_ref:
                raise ValueError("search outcome must bind its staged attempt")
        elif self.staged_result is not None:
            raise ValueError("failed search attempt cannot carry a staged result")
        if self.status is LiveNetworkAttemptStatus.AMBIGUOUS:
            raise ValueError("network Activity exceptions, not Provider results, are ambiguous")
        return self


class LiveShadowFailSearchAttemptRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_attempt: SearchAttemptRefV1
    status: Literal[
        LiveNetworkAttemptStatus.FAILED_RETRYABLE,
        LiveNetworkAttemptStatus.FAILED_TERMINAL,
        LiveNetworkAttemptStatus.AMBIGUOUS,
    ]
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)


class LiveShadowCommitSearchRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_attempt: SearchAttemptRefV1
    staged_result: StagedSearchResultRefV1

    @model_validator(mode="after")
    def staged_result_matches_intent(self) -> LiveShadowCommitSearchRequestV1:
        staged = self.staged_result
        attempt = self.search_attempt
        if (
            staged.organization_id != self.organization_id
            or staged.study_ref != self.study_ref
            or staged.round_ordinal != self.round_ordinal
            or staged.search_intent_ref != attempt.search_intent_ref
            or staged.successful_attempt_ref != attempt.search_attempt_ref
            or staged.attempt_ordinal != attempt.attempt_ordinal
            or staged.provider_binding_ref != attempt.provider_binding_ref
            or staged.provider_registry_hash != attempt.provider_registry_hash
            or staged.source_policy_set_hash != attempt.source_policy_set_hash
            or staged.network_policy_hash != attempt.network_policy_hash
            or staged.query_hash != attempt.query_hash
            or staged.request_nonce != attempt.request_nonce
            or staged.execution_request_hash != attempt.execution_request_hash
        ):
            raise ValueError("staged search result crossed its frozen attempt boundary")
        return self


class SearchReceiptRefV1(StrictJourneyRuntimeDTO):
    search_receipt_ref: Reference
    successful_attempt_ref: Reference
    provider_response_hash: Sha256Fingerprint
    result_set_hash: Sha256Fingerprint
    raw_hit_count: int = Field(ge=0, le=10_000)
    accepted_hit_count: int = Field(ge=0, le=10_000)
    rejected_hit_count: int = Field(ge=0, le=10_000)
    network_attempt_count: int = Field(ge=1, le=3)
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def hit_counts_balance(self) -> SearchReceiptRefV1:
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            raise ValueError("raw hits must equal accepted plus rejected")
        return self


class LiveSourceFetchIntentRefV1(StrictJourneyRuntimeDTO):
    source_fetch_intent_ref: Reference
    source_ref: Reference
    discovery_source_ref: Reference
    origin_source_ref: Reference
    source_document_hash: Sha256Fingerprint
    source_locator_capability_ref: Reference
    source_locator_capability_hash: Sha256Fingerprint
    fetch_provider_binding_ref: Reference
    source_policy_hash: Sha256Fingerprint
    source_fetch_policy_set_hash: Sha256Fingerprint
    network_policy_hash: Sha256Fingerprint


class LiveSourceFetchPlanV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-source-fetch-plan.v1"] = (
        "showra.growth.live-source-fetch-plan.v1"
    )
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_receipt_ref: Reference | None = None
    fetch_intents: tuple[LiveSourceFetchIntentRefV1, ...] = Field(default=(), max_length=5)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def failed_search_cannot_plan_fetches(self) -> LiveSourceFetchPlanV1:
        if self.search_receipt_ref is None and self.fetch_intents:
            raise ValueError("source fetches require a committed search receipt")
        return self


class LiveShadowReserveSourceFetchAttemptRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    fetch_intent: LiveSourceFetchIntentRefV1
    attempt_ordinal: int = Field(ge=1, le=3)


class SourceFetchAttemptRefV1(StrictJourneyRuntimeDTO):
    source_fetch_attempt_ref: Reference
    source_fetch_intent_ref: Reference
    attempt_ordinal: int = Field(ge=1, le=3)
    fetch_provider_binding_ref: Reference
    source_document_hash: Sha256Fingerprint
    source_locator_capability_ref: Reference
    source_locator_capability_hash: Sha256Fingerprint
    source_policy_hash: Sha256Fingerprint
    source_fetch_policy_set_hash: Sha256Fingerprint
    network_policy_hash: Sha256Fingerprint
    request_nonce: Sha256Fingerprint
    execution_request_hash: Sha256Fingerprint
    reservation_hash: Sha256Fingerprint
    reserved_at: AwareDatetime
    reservation_expires_at: AwareDatetime

    @model_validator(mode="after")
    def reservation_window_is_positive(self) -> SourceFetchAttemptRefV1:
        if self.reservation_expires_at <= self.reserved_at:
            raise ValueError("source-fetch reservation must expire after it is created")
        return self


class LiveShadowBeginSourceFetchAttemptRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    source_fetch_attempt: SourceFetchAttemptRefV1


class LiveSourceFetchRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    source_fetch_attempt: SourceFetchAttemptRefV1


class StagedSourceFetchResultRefV1(StrictJourneyRuntimeDTO):
    """Reference to a signed source snapshot in the isolated transfer store."""

    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    staged_result_ref: Reference
    source_fetch_intent_ref: Reference
    successful_attempt_ref: Reference
    attempt_ordinal: int = Field(ge=1, le=3)
    fetch_provider_binding_ref: Reference
    source_document_hash: Sha256Fingerprint
    source_locator_capability_hash: Sha256Fingerprint
    source_policy_hash: Sha256Fingerprint
    source_fetch_policy_set_hash: Sha256Fingerprint
    network_policy_hash: Sha256Fingerprint
    request_nonce: Sha256Fingerprint
    execution_request_hash: Sha256Fingerprint
    staged_result_hash: Sha256Fingerprint
    provider_receipt_payload_hash: Sha256Fingerprint
    transfer_store_ref: Reference
    transfer_store_key_id: Reference
    transfer_store_key_version: Reference
    transfer_capability_nonce: Sha256Fingerprint
    transfer_capability_epoch: int = Field(ge=1)
    transfer_capability_hmac: HmacSha256
    created_at: AwareDatetime
    expires_at: AwareDatetime
    byte_size: int = Field(ge=1, le=2_000_000)
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_transfer_lifetime(self) -> StagedSourceFetchResultRefV1:
        if self.expires_at <= self.created_at:
            raise ValueError("staged source result must expire after creation")
        if self.expires_at - self.created_at > timedelta(minutes=10):
            raise ValueError("staged source result lifetime cannot exceed ten minutes")
        return self


class SourceFetchNetworkAttemptOutcomeV1(StrictJourneyRuntimeDTO):
    status: LiveNetworkAttemptStatus
    source_fetch_attempt_ref: Reference
    staged_result: StagedSourceFetchResultRefV1 | None = None
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def outcome_shape_matches_status(self) -> SourceFetchNetworkAttemptOutcomeV1:
        if self.status is LiveNetworkAttemptStatus.SUCCEEDED:
            if self.staged_result is None:
                raise ValueError("successful source-fetch attempt requires a staged result")
            if self.staged_result.successful_attempt_ref != self.source_fetch_attempt_ref:
                raise ValueError("source-fetch outcome must bind its staged attempt")
        elif self.staged_result is not None:
            raise ValueError("failed source-fetch attempt cannot carry a staged result")
        if self.status is LiveNetworkAttemptStatus.AMBIGUOUS:
            raise ValueError("network Activity exceptions, not Provider results, are ambiguous")
        return self


class LiveShadowFailSourceFetchAttemptRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    source_fetch_attempt: SourceFetchAttemptRefV1
    status: Literal[
        LiveNetworkAttemptStatus.FAILED_RETRYABLE,
        LiveNetworkAttemptStatus.FAILED_TERMINAL,
        LiveNetworkAttemptStatus.AMBIGUOUS,
    ]
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=4)


class LiveShadowCommitSourceFetchRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    source_fetch_attempt: SourceFetchAttemptRefV1
    staged_result: StagedSourceFetchResultRefV1

    @model_validator(mode="after")
    def staged_result_matches_intent(self) -> LiveShadowCommitSourceFetchRequestV1:
        staged = self.staged_result
        attempt = self.source_fetch_attempt
        if (
            staged.organization_id != self.organization_id
            or staged.study_ref != self.study_ref
            or staged.round_ordinal != self.round_ordinal
            or staged.source_fetch_intent_ref != attempt.source_fetch_intent_ref
            or staged.successful_attempt_ref != attempt.source_fetch_attempt_ref
            or staged.attempt_ordinal != attempt.attempt_ordinal
            or staged.fetch_provider_binding_ref != attempt.fetch_provider_binding_ref
            or staged.source_document_hash != attempt.source_document_hash
            or staged.source_locator_capability_hash != attempt.source_locator_capability_hash
            or staged.source_policy_hash != attempt.source_policy_hash
            or staged.source_fetch_policy_set_hash != attempt.source_fetch_policy_set_hash
            or staged.network_policy_hash != attempt.network_policy_hash
            or staged.request_nonce != attempt.request_nonce
            or staged.execution_request_hash != attempt.execution_request_hash
        ):
            raise ValueError("staged source result crossed its frozen attempt boundary")
        return self


class LiveSourceFetchReceiptRefV1(StrictJourneyRuntimeDTO):
    source_fetch_receipt_ref: Reference
    successful_attempt_ref: Reference
    source_evidence_ref: Reference
    source_document_hash: Sha256Fingerprint
    network_attempt_count: int = Field(ge=1, le=3)
    customer_write_operation_count: Literal[0] = 0


class LiveShadowFinalizeRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)
    search_intent_ref: Reference
    search_receipt: SearchReceiptRefV1 | None = None
    search_attempt_settlements: tuple[LiveNetworkAttemptSettlementV1, ...] = Field(
        default=(),
        max_length=3,
    )
    search_network_attempt_count: int = Field(ge=1, le=3)
    source_fetch_policy_set_hash: Sha256Fingerprint | None = None
    network_policy_hash: Sha256Fingerprint
    source_fetch_receipts: tuple[LiveSourceFetchReceiptRefV1, ...] = Field(
        default=(),
        max_length=5,
    )
    source_fetch_attempt_settlements: tuple[LiveNetworkAttemptSettlementV1, ...] = Field(
        default=(),
        max_length=15,
    )
    source_fetch_network_attempt_count: int = Field(default=0, ge=0, le=15)

    @model_validator(mode="after")
    def attempts_and_receipts_balance(self) -> LiveShadowFinalizeRequestV1:
        if self.search_receipt is None:
            if self.search_network_attempt_count != len(self.search_attempt_settlements):
                raise ValueError("failed search must settle every network attempt")
            if self.source_fetch_receipts or self.source_fetch_network_attempt_count:
                raise ValueError("source fetches require a successful search")
        elif (
            self.search_receipt.network_attempt_count != self.search_network_attempt_count
            or len(self.search_attempt_settlements) + 1 != self.search_network_attempt_count
        ):
            raise ValueError("search receipt and failed attempt settlements must balance")
        if self.source_fetch_network_attempt_count != (
            len(self.source_fetch_receipts) + len(self.source_fetch_attempt_settlements)
        ):
            raise ValueError("every source-fetch network attempt must be settled exactly once")
        attempt_refs = tuple(
            item.attempt_ref
            for item in (
                *self.search_attempt_settlements,
                *self.source_fetch_attempt_settlements,
            )
        )
        if len(attempt_refs) != len(set(attempt_refs)):
            raise ValueError("attempt settlements must be unique")
        return self


class LiveShadowReconcileRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    study_ref: Reference
    round_ordinal: int = Field(ge=1, le=3)


class LiveShadowReconcileReceiptV1(StrictJourneyRuntimeDTO):
    completed: bool
    result: LiveShadowRoundResultV1 | None = None

    @model_validator(mode="after")
    def completed_requires_result(self) -> LiveShadowReconcileReceiptV1:
        if self.completed != (self.result is not None):
            raise ValueError("reconciliation completion and result must agree")
        return self


class LiveShadowSupervisorSnapshotV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-supervisor-snapshot.v1"] = (
        "showra.growth.live-shadow-supervisor-snapshot.v1"
    )
    organization_id: Reference | None = None
    study_ref: Reference | None = None
    status: LiveShadowSupervisorStatus
    workflow_run_id: Reference | None = None
    next_round_ordinal: int = Field(ge=1, le=4)
    completed_round_count: int = Field(ge=0, le=3)
    continuation_count: int = Field(ge=0, le=2)
    active_child_workflow_id: Reference | None = None
    pause_requested: bool
    stop_requested: bool
    duplicate_command_count: int = Field(ge=0)
    rejected_command_count: int = Field(ge=0)
    last_applied_revision: int = Field(ge=0)
    last_strategy: LiveShadowStrategy | None = None
    external_read_request_count: int = Field(ge=0, le=300)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0


class LiveShadowSupervisorResultV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-shadow-supervisor-result.v1"] = (
        "showra.growth.live-shadow-supervisor-result.v1"
    )
    organization_id: Reference
    study_ref: Reference
    final_status: Literal["COMPLETED", "STOPPED"]
    completed_round_count: int = Field(ge=0, le=3)
    continuation_count: int = Field(ge=0, le=2)
    last_round_result_ref: Reference | None = None
    last_round_result_hash: Sha256Fingerprint | None = None
    last_strategy: LiveShadowStrategy | None = None
    external_read_request_count: int = Field(ge=0, le=300)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
