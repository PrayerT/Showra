"""Activity boundary for the dedicated, send-disabled LIVE Shadow worker."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .live_shadow_contracts import (
    LiveNetworkAttemptSettlementV1,
    LiveNetworkAttemptStatus,
    LiveShadowBeginSearchAttemptRequestV1,
    LiveShadowBeginSourceFetchAttemptRequestV1,
    LiveShadowCommitSearchRequestV1,
    LiveShadowCommitSourceFetchRequestV1,
    LiveShadowFailSearchAttemptRequestV1,
    LiveShadowFailSourceFetchAttemptRequestV1,
    LiveShadowFinalizeRequestV1,
    LiveShadowReconcileReceiptV1,
    LiveShadowReconcileRequestV1,
    LiveShadowReserveSearchAttemptRequestV1,
    LiveShadowReserveSourceFetchAttemptRequestV1,
    LiveShadowRoundInputV1,
    LiveShadowRoundPlanV1,
    LiveShadowRoundResultV1,
    LiveShadowSearchRequestV1,
    LiveShadowStrategy,
    LiveSourceFetchIntentRefV1,
    LiveSourceFetchPlanV1,
    LiveSourceFetchReceiptRefV1,
    LiveSourceFetchRequestV1,
    SearchAttemptRefV1,
    SearchIntentRefV1,
    SearchNetworkAttemptOutcomeV1,
    SearchReceiptRefV1,
    SourceFetchAttemptRefV1,
    SourceFetchNetworkAttemptOutcomeV1,
    StagedSearchResultRefV1,
    StagedSourceFetchResultRefV1,
)
from .live_shadow_names import (
    BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    BEGIN_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    COMMIT_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    COMMIT_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
    EXECUTE_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    FAIL_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    FETCH_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
    FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1,
    RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    RESERVE_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
)


class LiveShadowLedgerPortV1(Protocol):
    async def reconcile_round(
        self,
        request: LiveShadowReconcileRequestV1,
    ) -> LiveShadowReconcileReceiptV1: ...

    async def plan_round(self, request: LiveShadowRoundInputV1) -> LiveShadowRoundPlanV1: ...

    async def reserve_search_attempt(
        self,
        request: LiveShadowReserveSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1: ...

    async def begin_search_attempt(
        self,
        request: LiveShadowBeginSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1: ...

    async def commit_search_result(
        self,
        request: LiveShadowCommitSearchRequestV1,
    ) -> SearchReceiptRefV1: ...

    async def fail_search_attempt(
        self,
        request: LiveShadowFailSearchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1: ...

    async def plan_source_fetches(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveSourceFetchPlanV1: ...

    async def reserve_source_fetch_attempt(
        self,
        request: LiveShadowReserveSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1: ...

    async def begin_source_fetch_attempt(
        self,
        request: LiveShadowBeginSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1: ...

    async def commit_source_fetch_result(
        self,
        request: LiveShadowCommitSourceFetchRequestV1,
    ) -> LiveSourceFetchReceiptRefV1: ...

    async def fail_source_fetch_attempt(
        self,
        request: LiveShadowFailSourceFetchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1: ...

    async def finalize_round(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveShadowRoundResultV1: ...


class LiveShadowNetworkPortV1(Protocol):
    async def execute_search(
        self,
        request: LiveShadowSearchRequestV1,
        *,
        temporal_activity_id: str,
        temporal_attempt: int,
        temporal_workflow_id: str,
        temporal_workflow_run_id: str,
        scheduled_at: datetime,
    ) -> SearchNetworkAttemptOutcomeV1: ...

    async def fetch_source(
        self,
        request: LiveSourceFetchRequestV1,
        *,
        temporal_activity_id: str,
        temporal_attempt: int,
        temporal_workflow_id: str,
        temporal_workflow_run_id: str,
        scheduled_at: datetime,
    ) -> SourceFetchNetworkAttemptOutcomeV1: ...


class LiveShadowRuntimePortV1(
    LiveShadowLedgerPortV1,
    LiveShadowNetworkPortV1,
    Protocol,
):
    """Composite protocol retained only for in-memory test/dev bundles."""


class LiveShadowLedgerActivitiesV1:
    def __init__(self, port: LiveShadowLedgerPortV1) -> None:
        self._port = port

    @activity.defn(name=RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1)
    async def reconcile_round(
        self,
        request: LiveShadowReconcileRequestV1,
    ) -> LiveShadowReconcileReceiptV1:
        return await self._port.reconcile_round(request)

    @activity.defn(name=PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1)
    async def plan_round(self, request: LiveShadowRoundInputV1) -> LiveShadowRoundPlanV1:
        return await self._port.plan_round(request)

    @activity.defn(name=RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1)
    async def reserve_search_attempt(
        self,
        request: LiveShadowReserveSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        return await self._port.reserve_search_attempt(request)

    @activity.defn(name=BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1)
    async def begin_search_attempt(
        self,
        request: LiveShadowBeginSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        return await self._port.begin_search_attempt(request)

    @activity.defn(name=COMMIT_LIVE_SHADOW_SEARCH_ACTIVITY_V1)
    async def commit_search_result(
        self,
        request: LiveShadowCommitSearchRequestV1,
    ) -> SearchReceiptRefV1:
        return await self._port.commit_search_result(request)

    @activity.defn(name=FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1)
    async def fail_search_attempt(
        self,
        request: LiveShadowFailSearchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1:
        return await self._port.fail_search_attempt(request)

    @activity.defn(name=PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1)
    async def plan_source_fetches(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveSourceFetchPlanV1:
        return await self._port.plan_source_fetches(request)

    @activity.defn(name=RESERVE_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1)
    async def reserve_source_fetch_attempt(
        self,
        request: LiveShadowReserveSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1:
        return await self._port.reserve_source_fetch_attempt(request)

    @activity.defn(name=BEGIN_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1)
    async def begin_source_fetch_attempt(
        self,
        request: LiveShadowBeginSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1:
        return await self._port.begin_source_fetch_attempt(request)

    @activity.defn(name=COMMIT_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1)
    async def commit_source_fetch_result(
        self,
        request: LiveShadowCommitSourceFetchRequestV1,
    ) -> LiveSourceFetchReceiptRefV1:
        return await self._port.commit_source_fetch_result(request)

    @activity.defn(name=FAIL_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1)
    async def fail_source_fetch_attempt(
        self,
        request: LiveShadowFailSourceFetchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1:
        return await self._port.fail_source_fetch_attempt(request)

    @activity.defn(name=FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1)
    async def finalize_round(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveShadowRoundResultV1:
        return await self._port.finalize_round(request)

    @property
    def registered_activities(self) -> tuple[Callable[..., Awaitable[object]], ...]:
        """No-egress activities that own PostgreSQL truth transitions."""

        return (
            self.reconcile_round,
            self.plan_round,
            self.reserve_search_attempt,
            self.begin_search_attempt,
            self.commit_search_result,
            self.fail_search_attempt,
            self.plan_source_fetches,
            self.reserve_source_fetch_attempt,
            self.begin_source_fetch_attempt,
            self.commit_source_fetch_result,
            self.fail_source_fetch_attempt,
            self.finalize_round,
        )

    @property
    def search_only_registered_activities(
        self,
    ) -> tuple[Callable[..., Awaitable[object]], ...]:
        """Slice 7A surface: no commit, SourceFetch attempt, or write capability."""

        return (
            self.reconcile_round,
            self.plan_round,
            self.reserve_search_attempt,
            self.begin_search_attempt,
            self.fail_search_attempt,
            self.plan_source_fetches,
            self.finalize_round,
        )


class LiveShadowNetworkActivitiesV1:
    def __init__(self, port: LiveShadowNetworkPortV1) -> None:
        self._port = port

    @activity.defn(name=EXECUTE_LIVE_SHADOW_SEARCH_ACTIVITY_V1)
    async def execute_search(
        self,
        request: LiveShadowSearchRequestV1,
    ) -> SearchNetworkAttemptOutcomeV1:
        info = activity.info()
        if not info.workflow_id or not info.workflow_run_id:
            raise ApplicationError(
                "LIVE Shadow network Activity requires Workflow lineage",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )
        return await self._port.execute_search(
            request,
            temporal_activity_id=info.activity_id,
            temporal_attempt=info.attempt,
            temporal_workflow_id=info.workflow_id,
            temporal_workflow_run_id=info.workflow_run_id,
            scheduled_at=info.current_attempt_scheduled_time,
        )

    @activity.defn(name=FETCH_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1)
    async def fetch_source(
        self,
        request: LiveSourceFetchRequestV1,
    ) -> SourceFetchNetworkAttemptOutcomeV1:
        info = activity.info()
        if not info.workflow_id or not info.workflow_run_id:
            raise ApplicationError(
                "LIVE Shadow network Activity requires Workflow lineage",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )
        return await self._port.fetch_source(
            request,
            temporal_activity_id=info.activity_id,
            temporal_attempt=info.attempt,
            temporal_workflow_id=info.workflow_id,
            temporal_workflow_run_id=info.workflow_run_id,
            scheduled_at=info.current_attempt_scheduled_time,
        )

    @property
    def registered_activities(self) -> tuple[Callable[..., Awaitable[object]], ...]:
        """Read-only external I/O activities with no ledger-write registration."""

        return (self.execute_search, self.fetch_source)


class LiveShadowRuntimeActivitiesV1:
    """Compatibility facade for local composite-port tests only."""

    def __init__(self, port: LiveShadowRuntimePortV1) -> None:
        self._ledger = LiveShadowLedgerActivitiesV1(port)
        self._network = LiveShadowNetworkActivitiesV1(port)

    @property
    def registered_activities(self) -> tuple[Callable[..., Awaitable[object]], ...]:
        return (*self.ledger_activities, *self.network_activities)

    @property
    def ledger_activities(self) -> tuple[Callable[..., Awaitable[object]], ...]:
        return self._ledger.registered_activities

    @property
    def network_activities(self) -> tuple[Callable[..., Awaitable[object]], ...]:
        return self._network.registered_activities


def _hash(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


class InMemoryLiveShadowRuntimePortV1:
    """Deterministic test port with an immutable, signed transfer boundary."""

    customer_side_effects = False
    public_web_read_only = True
    _TRANSFER_KEY = b"showra-live-shadow-in-memory-transfer-key-v1"

    def __init__(
        self,
        *,
        transient_search_failures: int = 0,
        transient_source_fetch_failures: int = 0,
        terminal_search_failure: bool = False,
        ambiguous_search_activity_failure: bool = False,
        source_fetch_count: int = 0,
        research_path_cost_microunits: int = 0,
    ) -> None:
        if not 0 <= transient_search_failures <= 3:
            raise ValueError("transient_search_failures must be between 0 and 3")
        if not 0 <= transient_source_fetch_failures <= 3:
            raise ValueError("transient_source_fetch_failures must be between 0 and 3")
        if not 0 <= source_fetch_count <= 5:
            raise ValueError("source_fetch_count must be between 0 and 5")
        if (
            not isinstance(research_path_cost_microunits, int)
            or isinstance(research_path_cost_microunits, bool)
            or research_path_cost_microunits < 0
        ):
            raise ValueError("research_path_cost_microunits must be non-negative")
        self.transient_search_failures = transient_search_failures
        self.transient_source_fetch_failures = transient_source_fetch_failures
        self.terminal_search_failure = terminal_search_failure
        self.ambiguous_search_activity_failure = ambiguous_search_activity_failure
        self.source_fetch_count = source_fetch_count
        self.research_path_cost_microunits = research_path_cost_microunits
        self.search_activity_calls = 0
        self.fetch_activity_calls = 0
        self.search_reservation_calls = 0
        self.search_begin_calls = 0
        self.search_failure_settlement_calls = 0
        self.search_commit_calls = 0
        self.source_fetch_reservation_calls = 0
        self.source_fetch_begin_calls = 0
        self.source_fetch_failure_settlement_calls = 0
        self.source_fetch_commit_calls = 0
        self.completed_results: dict[tuple[str, int], LiveShadowRoundResultV1] = {}
        self.search_attempts: dict[str, SearchAttemptRefV1] = {}
        self.search_attempt_statuses: dict[str, str] = {}
        self.search_attempt_settlements: dict[str, LiveNetworkAttemptSettlementV1] = {}
        self.search_receipts: dict[str, SearchReceiptRefV1] = {}
        self.committed_search_staged_results: dict[str, StagedSearchResultRefV1] = {}
        self.source_fetch_attempts: dict[str, SourceFetchAttemptRefV1] = {}
        self.source_fetch_attempt_statuses: dict[str, str] = {}
        self.source_fetch_attempt_settlements: dict[str, LiveNetworkAttemptSettlementV1] = {}
        self.source_fetch_receipts: dict[str, LiveSourceFetchReceiptRefV1] = {}
        self.committed_source_staged_results: dict[str, StagedSourceFetchResultRefV1] = {}
        self.staged_search_results: dict[str, StagedSearchResultRefV1] = {}
        self.staged_source_results: dict[str, StagedSourceFetchResultRefV1] = {}
        self.transfer_tombstones: set[str] = set()
        self.maximum_active_network_calls = 0
        self._active_network_calls = 0
        self.search_scheduled_times: list[datetime] = []
        self.search_workflow_runs: list[str] = []
        self.search_temporal_attempts: list[int] = []
        self.source_fetch_temporal_attempts: list[int] = []

    async def reconcile_round(
        self,
        request: LiveShadowReconcileRequestV1,
    ) -> LiveShadowReconcileReceiptV1:
        result = self.completed_results.get((request.study_ref, request.round_ordinal))
        return LiveShadowReconcileReceiptV1(completed=result is not None, result=result)

    async def plan_round(self, request: LiveShadowRoundInputV1) -> LiveShadowRoundPlanV1:
        if self.research_path_cost_microunits > request.cost_limit_microunits:
            raise ApplicationError(
                "LIVE Shadow research path exceeds its frozen cost limit",
                type="LiveShadowBudgetRejected",
                non_retryable=True,
            )
        suffix = f"{request.study_ref}:round:{request.round_ordinal}"
        return LiveShadowRoundPlanV1(
            organization_id=request.organization_id,
            study_ref=request.study_ref,
            round_ordinal=request.round_ordinal,
            search_intent=SearchIntentRefV1(
                search_intent_ref=f"search-intent:{suffix}",
                query_hash=_hash(f"query:{suffix}"),
                provider_binding_ref="provider-binding:search-v1",
                provider_registry_hash=request.provider_registry_hash,
                source_policy_set_hash=request.source_policy_set_hash,
                network_policy_hash=request.network_policy_hash,
            ),
            reason_codes=("LIVE_SHADOW_ROUND_ADMITTED",),
        )

    async def reserve_search_attempt(
        self,
        request: LiveShadowReserveSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        self.search_reservation_calls += 1
        suffix = (
            f"{request.study_ref}:round:{request.round_ordinal}:attempt:{request.attempt_ordinal}"
        )
        attempt_ref = f"search-attempt:{suffix}"
        existing = self.search_attempts.get(attempt_ref)
        if existing is not None:
            return existing
        reserved_at = datetime.now(UTC)
        attempt = SearchAttemptRefV1(
            search_attempt_ref=attempt_ref,
            search_intent_ref=request.search_intent.search_intent_ref,
            attempt_ordinal=request.attempt_ordinal,
            provider_binding_ref=request.search_intent.provider_binding_ref,
            provider_capabilities_hash=_hash("search-provider-capabilities-v1"),
            provider_registry_hash=request.search_intent.provider_registry_hash,
            source_policy_set_hash=request.search_intent.source_policy_set_hash,
            network_policy_hash=request.search_intent.network_policy_hash,
            query_hash=request.search_intent.query_hash,
            request_nonce=_hash(f"request-nonce:{suffix}"),
            execution_request_hash=_hash(f"execution-request:{suffix}"),
            reservation_hash=_hash(f"reservation:{suffix}"),
            reserved_at=reserved_at,
            reservation_expires_at=reserved_at + timedelta(minutes=1),
        )
        self.search_attempts[attempt_ref] = attempt
        self.search_attempt_statuses[attempt_ref] = "RESERVED"
        return attempt

    async def begin_search_attempt(
        self,
        request: LiveShadowBeginSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        self.search_begin_calls += 1
        attempt_ref = request.search_attempt.search_attempt_ref
        attempt = self.search_attempts.get(attempt_ref)
        if attempt != request.search_attempt:
            raise self._lineage_error("search reservation did not reconcile")
        status = self.search_attempt_statuses[attempt_ref]
        if status not in {"RESERVED", "RUNNING"}:
            raise self._lineage_error("search attempt cannot enter the network zone")
        self.search_attempt_statuses[attempt_ref] = "RUNNING"
        return attempt

    async def execute_search(
        self,
        request: LiveShadowSearchRequestV1,
        *,
        temporal_activity_id: str,
        temporal_attempt: int,
        temporal_workflow_id: str,
        temporal_workflow_run_id: str,
        scheduled_at: datetime,
    ) -> SearchNetworkAttemptOutcomeV1:
        del temporal_activity_id, temporal_workflow_id
        if temporal_attempt != 1:
            raise self._lineage_error("network Activity retried outside the ledger loop")
        self.search_activity_calls += 1
        self.search_temporal_attempts.append(temporal_attempt)
        self.search_scheduled_times.append(scheduled_at)
        self.search_workflow_runs.append(temporal_workflow_run_id)
        self._active_network_calls += 1
        self.maximum_active_network_calls = max(
            self.maximum_active_network_calls,
            self._active_network_calls,
        )
        try:
            attempt = request.search_attempt
            if self.search_attempt_statuses.get(attempt.search_attempt_ref) != "RUNNING":
                raise self._lineage_error("search attempt was not begun by the ledger zone")
            if self.ambiguous_search_activity_failure:
                raise ApplicationError(
                    "injected ambiguous network Activity failure",
                    type="InjectedNetworkActivityFailure",
                )
            if self.terminal_search_failure:
                return SearchNetworkAttemptOutcomeV1(
                    status=LiveNetworkAttemptStatus.FAILED_TERMINAL,
                    search_attempt_ref=attempt.search_attempt_ref,
                    reason_codes=("SEARCH_PROVIDER_TERMINAL_FAILURE",),
                )
            if attempt.attempt_ordinal <= self.transient_search_failures:
                return SearchNetworkAttemptOutcomeV1(
                    status=LiveNetworkAttemptStatus.FAILED_RETRYABLE,
                    search_attempt_ref=attempt.search_attempt_ref,
                    reason_codes=("SEARCH_PROVIDER_TRANSIENT_FAILURE",),
                )
            suffix = f"{request.study_ref}:round:{request.round_ordinal}"
            staged_payload: dict[str, object] = {
                "organization_id": request.organization_id,
                "study_ref": request.study_ref,
                "round_ordinal": request.round_ordinal,
                "staged_result_ref": f"staged-search-result:{suffix}",
                "search_intent_ref": attempt.search_intent_ref,
                "successful_attempt_ref": attempt.search_attempt_ref,
                "attempt_ordinal": attempt.attempt_ordinal,
                "provider_binding_ref": attempt.provider_binding_ref,
                "provider_registry_hash": attempt.provider_registry_hash,
                "source_policy_set_hash": attempt.source_policy_set_hash,
                "network_policy_hash": attempt.network_policy_hash,
                "query_hash": attempt.query_hash,
                "request_nonce": attempt.request_nonce,
                "execution_request_hash": attempt.execution_request_hash,
                "staged_result_hash": _hash(f"staged-search:{suffix}:{attempt.attempt_ordinal}"),
                "provider_receipt_payload_hash": _hash(
                    f"provider-receipt:{suffix}:{attempt.attempt_ordinal}"
                ),
                "transfer_store_ref": "transfer-store:live-shadow-memory-v1",
                "transfer_store_key_id": "transfer-key:live-shadow-memory-v1",
                "transfer_store_key_version": "v1",
                "transfer_capability_nonce": _hash(f"transfer-nonce:{attempt.search_attempt_ref}"),
                "transfer_capability_epoch": 1,
                "created_at": scheduled_at,
                "expires_at": scheduled_at + timedelta(minutes=5),
                "byte_size": 512,
                "customer_write_operation_count": 0,
            }
            staged = StagedSearchResultRefV1(
                **staged_payload,
                transfer_capability_hmac=self._transfer_hmac(staged_payload),
            )
            self.staged_search_results[staged.staged_result_ref] = staged
            return SearchNetworkAttemptOutcomeV1(
                status=LiveNetworkAttemptStatus.SUCCEEDED,
                search_attempt_ref=attempt.search_attempt_ref,
                staged_result=staged,
                reason_codes=("SEARCH_RESULT_STAGED",),
            )
        finally:
            self._active_network_calls -= 1

    async def fail_search_attempt(
        self,
        request: LiveShadowFailSearchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1:
        self.search_failure_settlement_calls += 1
        attempt_ref = request.search_attempt.search_attempt_ref
        attempt = self.search_attempts.get(attempt_ref)
        if attempt != request.search_attempt:
            raise self._lineage_error("failed search attempt did not reconcile")
        existing = self.search_attempt_settlements.get(attempt_ref)
        if existing is not None:
            if existing.status != request.status or existing.reason_codes != request.reason_codes:
                raise self._lineage_error("search failure settlement conflicts")
            return existing
        if self.search_attempt_statuses.get(attempt_ref) != "RUNNING":
            raise self._lineage_error("only a begun search attempt can be settled")
        settlement = LiveNetworkAttemptSettlementV1(
            organization_id=request.organization_id,
            attempt_ref=attempt_ref,
            status=request.status,
            reason_codes=request.reason_codes,
        )
        self.search_attempt_settlements[attempt_ref] = settlement
        self.search_attempt_statuses[attempt_ref] = request.status.value
        return settlement

    async def commit_search_result(
        self,
        request: LiveShadowCommitSearchRequestV1,
    ) -> SearchReceiptRefV1:
        self.search_commit_calls += 1
        attempt_ref = request.search_attempt.search_attempt_ref
        existing = self.search_receipts.get(attempt_ref)
        if existing is not None:
            if self.committed_search_staged_results.get(attempt_ref) != request.staged_result:
                raise self._lineage_error(
                    "search commit replay conflict: changed its staged request"
                )
            return existing
        if self.search_attempt_statuses.get(attempt_ref) != "RUNNING":
            raise self._lineage_error("only a begun search attempt can commit")
        staged = self.staged_search_results.get(request.staged_result.staged_result_ref)
        if (
            staged != request.staged_result
            or staged.expires_at <= datetime.now(UTC)
            or not self._valid_transfer_hmac(staged)
        ):
            raise self._lineage_error(
                "staged LIVE search result failed transfer-store reconciliation"
            )
        suffix = f"{request.study_ref}:round:{request.round_ordinal}"
        receipt = SearchReceiptRefV1(
            search_receipt_ref=f"search-receipt:{suffix}",
            successful_attempt_ref=staged.successful_attempt_ref,
            provider_response_hash=_hash(f"provider:{suffix}"),
            result_set_hash=_hash(f"results:{suffix}"),
            raw_hit_count=2,
            accepted_hit_count=1,
            rejected_hit_count=1,
            network_attempt_count=request.search_attempt.attempt_ordinal,
        )
        self.search_receipts[attempt_ref] = receipt
        self.committed_search_staged_results[attempt_ref] = staged
        self.search_attempt_statuses[attempt_ref] = LiveNetworkAttemptStatus.SUCCEEDED.value
        self.staged_search_results.pop(staged.staged_result_ref)
        self.transfer_tombstones.add(staged.staged_result_ref)
        return receipt

    async def plan_source_fetches(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveSourceFetchPlanV1:
        count = (
            min(self.source_fetch_count, 5)
            if request.search_receipt is not None
            and request.source_fetch_policy_set_hash is not None
            else 0
        )
        suffix = f"{request.study_ref}:round:{request.round_ordinal}"
        return LiveSourceFetchPlanV1(
            organization_id=request.organization_id,
            study_ref=request.study_ref,
            round_ordinal=request.round_ordinal,
            search_receipt_ref=(
                request.search_receipt.search_receipt_ref
                if request.search_receipt is not None
                else None
            ),
            fetch_intents=tuple(
                LiveSourceFetchIntentRefV1(
                    source_fetch_intent_ref=f"source-fetch-intent:{suffix}:{index}",
                    source_ref=f"source-ref:{suffix}:{index}",
                    discovery_source_ref=f"discovery-source:{suffix}:{index}",
                    origin_source_ref=f"origin-source:{suffix}:{index}",
                    source_document_hash=_hash(f"source-document:{suffix}:{index}"),
                    source_locator_capability_ref=(f"source-locator-capability:{suffix}:{index}"),
                    source_locator_capability_hash=_hash(
                        f"source-locator-capability:{suffix}:{index}"
                    ),
                    fetch_provider_binding_ref="provider-binding:source-fetch-v1",
                    source_policy_hash=_hash("source-policy-v1"),
                    source_fetch_policy_set_hash=request.source_fetch_policy_set_hash,
                    network_policy_hash=request.network_policy_hash,
                )
                for index in range(1, count + 1)
            ),
            reason_codes=(
                "SOURCE_FETCHES_PLANNED" if count else "NO_ADMITTED_SOURCE_FETCH_PROVIDER",
            ),
        )

    async def reserve_source_fetch_attempt(
        self,
        request: LiveShadowReserveSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1:
        self.source_fetch_reservation_calls += 1
        suffix = f"{request.fetch_intent.source_fetch_intent_ref}:{request.attempt_ordinal}"
        attempt_ref = f"source-fetch-attempt:{suffix}"
        existing = self.source_fetch_attempts.get(attempt_ref)
        if existing is not None:
            return existing
        reserved_at = datetime.now(UTC)
        intent = request.fetch_intent
        attempt = SourceFetchAttemptRefV1(
            source_fetch_attempt_ref=attempt_ref,
            source_fetch_intent_ref=intent.source_fetch_intent_ref,
            attempt_ordinal=request.attempt_ordinal,
            fetch_provider_binding_ref=intent.fetch_provider_binding_ref,
            source_document_hash=intent.source_document_hash,
            source_locator_capability_ref=intent.source_locator_capability_ref,
            source_locator_capability_hash=intent.source_locator_capability_hash,
            source_policy_hash=intent.source_policy_hash,
            source_fetch_policy_set_hash=intent.source_fetch_policy_set_hash,
            network_policy_hash=intent.network_policy_hash,
            request_nonce=_hash(f"source-fetch-request-nonce:{suffix}"),
            execution_request_hash=_hash(f"source-fetch-execution-request:{suffix}"),
            reservation_hash=_hash(f"source-fetch-reservation:{suffix}"),
            reserved_at=reserved_at,
            reservation_expires_at=reserved_at + timedelta(minutes=1),
        )
        self.source_fetch_attempts[attempt_ref] = attempt
        self.source_fetch_attempt_statuses[attempt_ref] = "RESERVED"
        return attempt

    async def begin_source_fetch_attempt(
        self,
        request: LiveShadowBeginSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1:
        self.source_fetch_begin_calls += 1
        attempt_ref = request.source_fetch_attempt.source_fetch_attempt_ref
        attempt = self.source_fetch_attempts.get(attempt_ref)
        if attempt != request.source_fetch_attempt:
            raise self._lineage_error("source-fetch reservation did not reconcile")
        status = self.source_fetch_attempt_statuses[attempt_ref]
        if status not in {"RESERVED", "RUNNING"}:
            raise self._lineage_error("source-fetch attempt cannot enter the network zone")
        self.source_fetch_attempt_statuses[attempt_ref] = "RUNNING"
        return attempt

    async def fetch_source(
        self,
        request: LiveSourceFetchRequestV1,
        *,
        temporal_activity_id: str,
        temporal_attempt: int,
        temporal_workflow_id: str,
        temporal_workflow_run_id: str,
        scheduled_at: datetime,
    ) -> SourceFetchNetworkAttemptOutcomeV1:
        del temporal_activity_id, temporal_workflow_id, temporal_workflow_run_id
        if temporal_attempt != 1:
            raise self._lineage_error("network Activity retried outside the ledger loop")
        self.fetch_activity_calls += 1
        self.source_fetch_temporal_attempts.append(temporal_attempt)
        self._active_network_calls += 1
        self.maximum_active_network_calls = max(
            self.maximum_active_network_calls,
            self._active_network_calls,
        )
        try:
            attempt = request.source_fetch_attempt
            if (
                self.source_fetch_attempt_statuses.get(attempt.source_fetch_attempt_ref)
                != "RUNNING"
            ):
                raise self._lineage_error("source-fetch attempt was not begun by the ledger zone")
            if attempt.attempt_ordinal <= self.transient_source_fetch_failures:
                return SourceFetchNetworkAttemptOutcomeV1(
                    status=LiveNetworkAttemptStatus.FAILED_RETRYABLE,
                    source_fetch_attempt_ref=attempt.source_fetch_attempt_ref,
                    reason_codes=("SOURCE_FETCH_PROVIDER_TRANSIENT_FAILURE",),
                )
            suffix = attempt.source_fetch_intent_ref
            staged_payload: dict[str, object] = {
                "organization_id": request.organization_id,
                "study_ref": request.study_ref,
                "round_ordinal": request.round_ordinal,
                "staged_result_ref": f"staged-source-fetch-result:{suffix}",
                "source_fetch_intent_ref": attempt.source_fetch_intent_ref,
                "successful_attempt_ref": attempt.source_fetch_attempt_ref,
                "attempt_ordinal": attempt.attempt_ordinal,
                "fetch_provider_binding_ref": attempt.fetch_provider_binding_ref,
                "source_document_hash": attempt.source_document_hash,
                "source_locator_capability_hash": (attempt.source_locator_capability_hash),
                "source_policy_hash": attempt.source_policy_hash,
                "source_fetch_policy_set_hash": attempt.source_fetch_policy_set_hash,
                "network_policy_hash": attempt.network_policy_hash,
                "request_nonce": attempt.request_nonce,
                "execution_request_hash": attempt.execution_request_hash,
                "staged_result_hash": _hash(
                    f"staged-source-fetch:{suffix}:{attempt.attempt_ordinal}"
                ),
                "provider_receipt_payload_hash": _hash(
                    f"source-provider-receipt:{suffix}:{attempt.attempt_ordinal}"
                ),
                "transfer_store_ref": "transfer-store:live-shadow-memory-v1",
                "transfer_store_key_id": "transfer-key:live-shadow-memory-v1",
                "transfer_store_key_version": "v1",
                "transfer_capability_nonce": _hash(
                    f"transfer-nonce:{attempt.source_fetch_attempt_ref}"
                ),
                "transfer_capability_epoch": 1,
                "created_at": scheduled_at,
                "expires_at": scheduled_at + timedelta(minutes=5),
                "byte_size": 1_024,
                "customer_write_operation_count": 0,
            }
            staged = StagedSourceFetchResultRefV1(
                **staged_payload,
                transfer_capability_hmac=self._transfer_hmac(staged_payload),
            )
            self.staged_source_results[staged.staged_result_ref] = staged
            return SourceFetchNetworkAttemptOutcomeV1(
                status=LiveNetworkAttemptStatus.SUCCEEDED,
                source_fetch_attempt_ref=attempt.source_fetch_attempt_ref,
                staged_result=staged,
                reason_codes=("SOURCE_FETCH_RESULT_STAGED",),
            )
        finally:
            self._active_network_calls -= 1

    async def fail_source_fetch_attempt(
        self,
        request: LiveShadowFailSourceFetchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1:
        self.source_fetch_failure_settlement_calls += 1
        attempt_ref = request.source_fetch_attempt.source_fetch_attempt_ref
        attempt = self.source_fetch_attempts.get(attempt_ref)
        if attempt != request.source_fetch_attempt:
            raise self._lineage_error("failed source-fetch attempt did not reconcile")
        existing = self.source_fetch_attempt_settlements.get(attempt_ref)
        if existing is not None:
            if existing.status != request.status or existing.reason_codes != request.reason_codes:
                raise self._lineage_error("source-fetch failure settlement conflicts")
            return existing
        if self.source_fetch_attempt_statuses.get(attempt_ref) != "RUNNING":
            raise self._lineage_error("only a begun source-fetch attempt can be settled")
        settlement = LiveNetworkAttemptSettlementV1(
            organization_id=request.organization_id,
            attempt_ref=attempt_ref,
            status=request.status,
            reason_codes=request.reason_codes,
        )
        self.source_fetch_attempt_settlements[attempt_ref] = settlement
        self.source_fetch_attempt_statuses[attempt_ref] = request.status.value
        return settlement

    async def commit_source_fetch_result(
        self,
        request: LiveShadowCommitSourceFetchRequestV1,
    ) -> LiveSourceFetchReceiptRefV1:
        self.source_fetch_commit_calls += 1
        attempt_ref = request.source_fetch_attempt.source_fetch_attempt_ref
        existing = self.source_fetch_receipts.get(attempt_ref)
        if existing is not None:
            if self.committed_source_staged_results.get(attempt_ref) != request.staged_result:
                raise self._lineage_error(
                    "source-fetch commit replay conflict: changed its staged request"
                )
            return existing
        if self.source_fetch_attempt_statuses.get(attempt_ref) != "RUNNING":
            raise self._lineage_error("only a begun source-fetch attempt can commit")
        staged = self.staged_source_results.get(request.staged_result.staged_result_ref)
        if (
            staged != request.staged_result
            or staged.expires_at <= datetime.now(UTC)
            or not self._valid_transfer_hmac(staged)
        ):
            raise self._lineage_error(
                "staged source-fetch result failed transfer-store reconciliation"
            )
        suffix = request.source_fetch_attempt.source_fetch_intent_ref
        receipt = LiveSourceFetchReceiptRefV1(
            source_fetch_receipt_ref=f"source-fetch-receipt:{suffix}",
            successful_attempt_ref=staged.successful_attempt_ref,
            source_evidence_ref=f"source-evidence:{suffix}",
            source_document_hash=staged.source_document_hash,
            network_attempt_count=request.source_fetch_attempt.attempt_ordinal,
        )
        self.source_fetch_receipts[attempt_ref] = receipt
        self.committed_source_staged_results[attempt_ref] = staged
        self.source_fetch_attempt_statuses[attempt_ref] = LiveNetworkAttemptStatus.SUCCEEDED.value
        self.staged_source_results.pop(staged.staged_result_ref)
        self.transfer_tombstones.add(staged.staged_result_ref)
        return receipt

    async def finalize_round(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveShadowRoundResultV1:
        suffix = f"{request.study_ref}:round:{request.round_ordinal}"
        source_count = len(request.source_fetch_receipts)
        search_receipt = request.search_receipt
        terminal_failure = any(
            item.status
            in {
                LiveNetworkAttemptStatus.FAILED_TERMINAL,
                LiveNetworkAttemptStatus.AMBIGUOUS,
            }
            for item in (
                *request.search_attempt_settlements,
                *request.source_fetch_attempt_settlements,
            )
        )
        if terminal_failure:
            strategy = LiveShadowStrategy.STOP
            reason_codes = ("LIVE_NETWORK_ATTEMPT_TERMINAL_OR_AMBIGUOUS",)
        elif search_receipt is None:
            strategy = LiveShadowStrategy.INCONCLUSIVE
            reason_codes = ("SEARCH_ATTEMPTS_EXHAUSTED",)
        elif source_count:
            strategy = LiveShadowStrategy.ITERATE
            reason_codes = ("FETCHED_SOURCE_EVIDENCE_AVAILABLE",)
        elif request.source_fetch_network_attempt_count:
            strategy = LiveShadowStrategy.INCONCLUSIVE
            reason_codes = ("SOURCE_FETCH_ATTEMPTS_EXHAUSTED",)
        else:
            strategy = LiveShadowStrategy.INCONCLUSIVE
            reason_codes = ("SEARCH_METADATA_HINTS_ONLY",)
        result = LiveShadowRoundResultV1(
            organization_id=request.organization_id,
            study_ref=request.study_ref,
            round_ordinal=request.round_ordinal,
            round_result_ref=f"live-shadow-result:{suffix}",
            round_result_hash=_hash(f"round-result:{suffix}:{source_count}"),
            strategy_decision_ref=f"live-shadow-strategy:{suffix}",
            strategy=strategy,
            reason_codes=reason_codes,
            search_intent_ref=request.search_intent_ref,
            search_receipt_ref=(
                search_receipt.search_receipt_ref if search_receipt is not None else None
            ),
            candidate_count=(
                search_receipt.accepted_hit_count if search_receipt is not None else 0
            ),
            net_new_candidate_count=(
                search_receipt.accepted_hit_count if search_receipt is not None else 0
            ),
            source_evidence_count=source_count,
            external_read_request_count=(
                request.search_network_attempt_count + request.source_fetch_network_attempt_count
            ),
        )
        self.completed_results[(request.study_ref, request.round_ordinal)] = result
        return result

    @classmethod
    def _transfer_hmac(cls, payload: dict[str, object]) -> str:
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            default=lambda value: value.isoformat() if isinstance(value, datetime) else value,
        ).encode()
        digest = hmac.new(cls._TRANSFER_KEY, canonical, hashlib.sha256).hexdigest()
        return f"hmac-sha256:{digest}"

    @classmethod
    def _valid_transfer_hmac(
        cls,
        staged: StagedSearchResultRefV1 | StagedSourceFetchResultRefV1,
    ) -> bool:
        payload = staged.model_dump(
            mode="python",
            exclude={"transfer_capability_hmac"},
        )
        return hmac.compare_digest(
            staged.transfer_capability_hmac,
            cls._transfer_hmac(payload),
        )

    @staticmethod
    def _lineage_error(message: str) -> ApplicationError:
        return ApplicationError(
            message,
            type="LiveShadowLineageMismatch",
            non_retryable=True,
        )
