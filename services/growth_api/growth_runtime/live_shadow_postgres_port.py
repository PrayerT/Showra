"""PostgreSQL Search-only LIVE Shadow ledger adapter.

This module deliberately has no socket-capable Provider.  Its conformance
network port always returns a fixed failure after validating the one-time
ledger grant, so the production-shaped Workflow can be exercised with zero
external I/O.
"""

from __future__ import annotations

import os
from datetime import datetime
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection, transaction
from temporalio.exceptions import ApplicationError

from market_research.models import (
    LiveShadowStrategyDecision,
    LiveShadowStudy,
    SearchAttempt,
    SearchExecutionGrant,
    SearchRun,
    canonical_sha256,
)
from market_research.services import (
    MarketResearchConflict,
    _reserve_production_search_attempt,
    fail_production_search_attempt,
    finalize_production_search_round,
    start_production_search_run,
)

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
    LiveSourceFetchPlanV1,
    LiveSourceFetchReceiptRefV1,
    LiveSourceFetchRequestV1,
    SearchAttemptRefV1,
    SearchExecutionGrantRefV1,
    SearchIntentRefV1,
    SearchNetworkAttemptOutcomeV1,
    SearchReceiptRefV1,
    SourceFetchAttemptRefV1,
    SourceFetchNetworkAttemptOutcomeV1,
)

LIVE_SHADOW_LEDGER_DB_ROLE = "showra_growth_live_shadow_ledger"
LEDGER_WORKER_IDENTITY_ENV = "GROWTH_LIVE_SHADOW_LEDGER_WORKER_IDENTITY"


def _uuid_ref(value: str, *, name: str) -> UUID:
    candidate = value.rsplit(":", 1)[-1]
    try:
        return UUID(candidate)
    except (TypeError, ValueError) as error:
        raise ApplicationError(
            f"{name} is not a production UUID reference",
            type="LiveShadowLineageMismatch",
            non_retryable=True,
        ) from error


def _search_intent_ref(run: SearchRun) -> str:
    return f"search-intent:{run.id}"


def _attempt_ref(attempt: SearchAttempt, grant: SearchExecutionGrant) -> SearchAttemptRefV1:
    run = attempt.search_run
    study = run.study
    return SearchAttemptRefV1(
        search_attempt_ref=str(attempt.id),
        search_intent_ref=_search_intent_ref(run),
        attempt_ordinal=attempt.attempt_ordinal,
        provider_binding_ref=str(run.provider_binding_id),
        provider_capabilities_hash=run.provider_binding.capability_hash,
        provider_registry_hash=study.provider_registry_snapshot_hash,
        source_policy_set_hash=study.source_policy_set_hash,
        network_policy_hash=study.network_policy_hash,
        query_hash=attempt.query_hash,
        request_nonce=attempt.request_nonce,
        execution_request_hash=attempt.execution_request_hash,
        reservation_hash=attempt.reservation_hash,
        reserved_at=attempt.reserved_at,
        reservation_expires_at=attempt.reservation_expires_at,
        execution_grant=SearchExecutionGrantRefV1(
            execution_grant_ref=str(grant.id),
            operation_key=grant.operation_key,
            capability_hash=grant.capability_hash,
            issued_at=grant.issued_at,
            expires_at=grant.expires_at,
        ),
    )


class DjangoPostgresLiveShadowLedgerPortV1:
    """Independent ledger-worker adapter for the bounded Search-only slice."""

    requires_live_shadow_ledger_identity = True
    max_source_fetches = 0
    customer_write_operation_count = 0

    def __init__(self, *, network_worker_identity: str) -> None:
        self.network_worker_identity = network_worker_identity

    def assert_startup_identity(self) -> None:
        configured = os.environ.get(LEDGER_WORKER_IDENTITY_ENV, "").strip()
        if not configured or configured != self.network_worker_identity:
            raise RuntimeError("LIVE Shadow ledger worker identity is missing or mismatched")
        if connection.vendor != "postgresql":
            raise RuntimeError("production LIVE Shadow ledger worker requires PostgreSQL")
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user, session_user")
            current_user, session_user = cursor.fetchone()
        if (current_user, session_user) != (
            LIVE_SHADOW_LEDGER_DB_ROLE,
            LIVE_SHADOW_LEDGER_DB_ROLE,
        ):
            raise RuntimeError(
                "production LIVE Shadow ledger worker must directly login as its ledger role"
            )

    async def reconcile_round(
        self,
        request: LiveShadowReconcileRequestV1,
    ) -> LiveShadowReconcileReceiptV1:
        return await sync_to_async(self._reconcile_round, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _reconcile_round(
        request: LiveShadowReconcileRequestV1,
    ) -> LiveShadowReconcileReceiptV1:
        organization_id = _uuid_ref(request.organization_id, name="organization_id")
        study_id = _uuid_ref(request.study_ref, name="study_ref")
        decision = (
            LiveShadowStrategyDecision.objects.select_related("search_run", "study")
            .filter(
                organization_id=organization_id,
                study_id=study_id,
                round_number=request.round_ordinal,
            )
            .first()
        )
        if decision is None:
            return LiveShadowReconcileReceiptV1(completed=False)
        return LiveShadowReconcileReceiptV1(
            completed=True,
            result=DjangoPostgresLiveShadowLedgerPortV1._round_result(decision),
        )

    async def plan_round(self, request: LiveShadowRoundInputV1) -> LiveShadowRoundPlanV1:
        return await sync_to_async(self._plan_round, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _plan_round(request: LiveShadowRoundInputV1) -> LiveShadowRoundPlanV1:
        organization_id = _uuid_ref(request.organization_id, name="organization_id")
        study_id = _uuid_ref(request.study_ref, name="study_ref")
        if request.max_source_fetches != 0 or request.source_fetch_policy_set_hash is not None:
            raise MarketResearchConflict("LIVE_SHADOW_SOURCE_FETCH_HARD_BLOCKED")
        study = LiveShadowStudy.objects.get(id=study_id, organization_id=organization_id)
        if (
            str(study.runtime_binding_id) != request.runtime_binding_id
            or study.runtime_activation_epoch != request.activation_epoch
            or study.runtime_generation != request.binding_generation
            or study.mandate_version != request.mandate_version
            or study.budget_limit_micros != request.cost_limit_microunits
            or study.provider_registry_snapshot_hash != request.provider_registry_hash
            or study.source_policy_set_hash != request.source_policy_set_hash
            or study.network_policy_hash != request.network_policy_hash
        ):
            raise MarketResearchConflict("LIVE_SHADOW_LINEAGE_MISMATCH")
        run = start_production_search_run(
            organization_id=organization_id,
            study_id=study.id,
            round_number=request.round_ordinal,
            scheduled_for=request.scheduled_at,
        )
        return LiveShadowRoundPlanV1(
            organization_id=request.organization_id,
            study_ref=request.study_ref,
            round_ordinal=request.round_ordinal,
            search_intent=SearchIntentRefV1(
                search_intent_ref=_search_intent_ref(run),
                query_hash=run.query_hash,
                provider_binding_ref=str(run.provider_binding_id),
                provider_registry_hash=study.provider_registry_snapshot_hash,
                source_policy_set_hash=study.source_policy_set_hash,
                network_policy_hash=study.network_policy_hash,
            ),
            reason_codes=("SEARCH_ONLY_PRODUCTION_LEDGER_ADMITTED",),
        )

    async def reserve_search_attempt(
        self,
        request: LiveShadowReserveSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        return await sync_to_async(self._reserve_search_attempt, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _reserve_search_attempt(
        request: LiveShadowReserveSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        organization_id = _uuid_ref(request.organization_id, name="organization_id")
        run_id = _uuid_ref(request.search_intent.search_intent_ref, name="search_intent_ref")
        run = SearchRun.objects.select_related("study", "provider_binding").get(
            id=run_id,
            organization_id=organization_id,
        )
        if (
            run.study_id != _uuid_ref(request.study_ref, name="study_ref")
            or run.round_number != request.round_ordinal
            or request.search_intent.query_hash != run.query_hash
            or request.search_intent.provider_binding_ref != str(run.provider_binding_id)
        ):
            raise MarketResearchConflict("LIVE_SHADOW_SEARCH_INTENT_MISMATCH")
        # Slice 7A is a no-socket conformance adapter, not the LIVE issuer
        # boundary. A future LIVE control-plane handoff must use
        # reserve_production_search_dispatch and must not persist its raw token
        # in Temporal history.
        attempt, grant = _reserve_production_search_attempt(
            organization_id=organization_id,
            search_run_id=run.id,
            page_ordinal=run.page_count + 1,
            attempt_ordinal=request.attempt_ordinal,
            request_cursor=run.initial_cursor if run.page_count == 0 else run.output_cursor,
        )
        attempt.search_run = run
        grant.search_attempt = attempt
        return _attempt_ref(attempt, grant)

    async def begin_search_attempt(
        self,
        request: LiveShadowBeginSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        return await sync_to_async(self._begin_search_attempt, thread_sensitive=True)(request)

    @transaction.atomic
    def _begin_search_attempt(
        self,
        request: LiveShadowBeginSearchAttemptRequestV1,
    ) -> SearchAttemptRefV1:
        del request
        raise MarketResearchConflict("LEGACY_PRODUCTION_SEARCH_START_HARD_BLOCKED_USE_V2")

    async def commit_search_result(
        self,
        request: LiveShadowCommitSearchRequestV1,
    ) -> SearchReceiptRefV1:
        del request
        raise ApplicationError(
            "Search result commit is hard-blocked in the no-socket Slice 7A port",
            type="LiveShadowSearchCommitHardBlocked",
            non_retryable=True,
        )

    async def fail_search_attempt(
        self,
        request: LiveShadowFailSearchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1:
        return await sync_to_async(self._fail_search_attempt, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _fail_search_attempt(
        request: LiveShadowFailSearchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1:
        grant_ref = request.search_attempt.execution_grant
        if grant_ref is None:
            raise MarketResearchConflict("SEARCH_EXECUTION_GRANT_REQUIRED")
        attempt = fail_production_search_attempt(
            organization_id=_uuid_ref(request.organization_id, name="organization_id"),
            operation_key=grant_ref.operation_key,
            status=request.status.value,
            error_code=request.reason_codes[0],
        )
        if str(attempt.id) != request.search_attempt.search_attempt_ref:
            raise MarketResearchConflict("SEARCH_ATTEMPT_SETTLEMENT_LINEAGE_MISMATCH")
        return LiveNetworkAttemptSettlementV1(
            organization_id=request.organization_id,
            attempt_ref=str(attempt.id),
            status=request.status,
            reason_codes=request.reason_codes,
        )

    async def plan_source_fetches(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveSourceFetchPlanV1:
        if request.source_fetch_policy_set_hash is not None:
            raise ApplicationError(
                "SourceFetch is hard-blocked in Slice 7A",
                type="LiveShadowSourceFetchHardBlocked",
                non_retryable=True,
            )
        return LiveSourceFetchPlanV1(
            organization_id=request.organization_id,
            study_ref=request.study_ref,
            round_ordinal=request.round_ordinal,
            search_receipt_ref=None,
            fetch_intents=(),
            reason_codes=("SOURCE_FETCH_HARD_BLOCKED_SEARCH_ONLY",),
        )

    async def reserve_source_fetch_attempt(
        self, request: LiveShadowReserveSourceFetchAttemptRequestV1
    ) -> SourceFetchAttemptRefV1:
        return self._source_fetch_blocked(request)

    async def begin_source_fetch_attempt(
        self, request: LiveShadowBeginSourceFetchAttemptRequestV1
    ) -> SourceFetchAttemptRefV1:
        return self._source_fetch_blocked(request)

    async def commit_source_fetch_result(
        self, request: LiveShadowCommitSourceFetchRequestV1
    ) -> LiveSourceFetchReceiptRefV1:
        return self._source_fetch_blocked(request)

    async def fail_source_fetch_attempt(
        self, request: LiveShadowFailSourceFetchAttemptRequestV1
    ) -> LiveNetworkAttemptSettlementV1:
        return self._source_fetch_blocked(request)

    @staticmethod
    def _source_fetch_blocked(request):
        del request
        raise ApplicationError(
            "SourceFetch is hard-blocked in Slice 7A",
            type="LiveShadowSourceFetchHardBlocked",
            non_retryable=True,
        )

    async def finalize_round(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveShadowRoundResultV1:
        return await sync_to_async(self._finalize_round, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _finalize_round(request: LiveShadowFinalizeRequestV1) -> LiveShadowRoundResultV1:
        if (
            request.search_receipt is not None
            or request.source_fetch_receipts
            or request.source_fetch_attempt_settlements
            or request.source_fetch_network_attempt_count
            or request.source_fetch_policy_set_hash is not None
        ):
            raise MarketResearchConflict("SEARCH_ONLY_FINALIZE_BOUNDARY_VIOLATION")
        study_id = _uuid_ref(request.study_ref, name="study_ref")
        organization_id = _uuid_ref(request.organization_id, name="organization_id")
        run = SearchRun.objects.get(
            organization_id=organization_id,
            study_id=study_id,
            round_number=request.round_ordinal,
        )
        expected_refs = set(
            SearchAttempt.objects.filter(
                search_run=run,
                operation_key__isnull=False,
            ).values_list("id", flat=True)
        )
        if expected_refs != {
            _uuid_ref(item.attempt_ref, name="attempt_ref")
            for item in request.search_attempt_settlements
        }:
            raise MarketResearchConflict("SEARCH_FINALIZE_SETTLEMENT_MISMATCH")
        _run, decision = finalize_production_search_round(
            organization_id=organization_id,
            search_run_id=run.id,
            error_code="SEARCH_ONLY_CONFORMANCE_FAILURE",
        )
        return DjangoPostgresLiveShadowLedgerPortV1._round_result(decision)

    @staticmethod
    def _round_result(decision: LiveShadowStrategyDecision) -> LiveShadowRoundResultV1:
        run = decision.search_run
        document = {
            "decision_hash": decision.decision_hash,
            "external_read_request_count": run.attempts.filter(
                operation_key__isnull=False,
                network_started_at__isnull=False,
            ).count(),
            "round_number": run.round_number,
            "search_run_id": str(run.id),
        }
        return LiveShadowRoundResultV1(
            organization_id=str(run.organization_id),
            study_ref=str(run.study_id),
            round_ordinal=run.round_number,
            round_result_ref=f"live-shadow-result:{run.id}",
            round_result_hash=canonical_sha256(document),
            strategy_decision_ref=str(decision.id),
            strategy=LiveShadowStrategy(decision.action),
            reason_codes=tuple(decision.reason_codes),
            search_intent_ref=_search_intent_ref(run),
            candidate_count=run.candidate_count,
            net_new_candidate_count=run.candidate_count,
            source_evidence_count=0,
            external_read_request_count=document["external_read_request_count"],
        )


class NoSocketConformanceLiveShadowNetworkPortV1:
    """Fixed failure Provider: validates grant shape and performs zero I/O."""

    no_socket = True
    max_source_fetches = 0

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
        del (
            temporal_activity_id,
            temporal_workflow_id,
            temporal_workflow_run_id,
            scheduled_at,
        )
        if temporal_attempt != 1 or request.search_attempt.execution_grant is None:
            raise ApplicationError(
                "No-socket conformance Provider requires one admitted attempt",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )
        return SearchNetworkAttemptOutcomeV1(
            status=LiveNetworkAttemptStatus.FAILED_TERMINAL,
            search_attempt_ref=request.search_attempt.search_attempt_ref,
            reason_codes=("NO_SOCKET_CONFORMANCE_PROVIDER",),
        )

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
        del (
            request,
            temporal_activity_id,
            temporal_attempt,
            temporal_workflow_id,
            temporal_workflow_run_id,
            scheduled_at,
        )
        raise ApplicationError(
            "SourceFetch is hard-blocked in Slice 7A",
            type="LiveShadowSourceFetchHardBlocked",
            non_retryable=True,
        )
