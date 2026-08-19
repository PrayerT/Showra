"""PostgreSQL Search-and-SourceFetch LIVE Shadow ledger adapter.

This module deliberately has no socket-capable Provider.  Its conformance
network port always returns a fixed failure after validating the one-time
ledger grant, so the production-shaped Workflow can be exercised with zero
external I/O.  Source-fetch attempts still use the real exact-operation
ledger (reservation, network start, signed receipt commit, failure
settlement) end-to-end.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection, transaction
from temporalio.exceptions import ApplicationError

from market_research.models import (
    LiveShadowStrategyDecision,
    LiveShadowStudy,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchExecutionGrant,
    SearchProviderBinding,
    SearchRun,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    canonical_sha256,
)
from market_research.services import (
    MarketResearchConflict,
    _reserve_production_search_attempt,
    _reserve_production_source_fetch_attempt,
    begin_source_fetch_attempt_network,
    commit_source_fetch_receipt,
    fail_production_search_attempt,
    fail_production_source_fetch_attempt,
    finalize_production_search_round,
    start_production_search_run,
)
from providers.live_search_contracts import LiveSearchSourceRefV1
from providers.live_source_fetch_contracts import LiveSourceFetchProviderV1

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
    SearchExecutionGrantRefV1,
    SearchIntentRefV1,
    SearchNetworkAttemptOutcomeV1,
    SearchReceiptRefV1,
    SourceFetchAttemptRefV1,
    SourceFetchNetworkAttemptOutcomeV1,
)
from .live_shadow_encrypted_transfer import ImmutableEncryptedTransferStoreV1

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


def _assert_exact_attempt_partition(
    *,
    expected_refs: set[UUID],
    settled_refs: tuple[UUID, ...],
    successful_refs: tuple[UUID, ...],
    error_code: str,
) -> None:
    """Require every production attempt to appear in exactly one terminal bucket."""

    settled_set = set(settled_refs)
    successful_set = set(successful_refs)
    if (
        len(settled_set) != len(settled_refs)
        or len(successful_set) != len(successful_refs)
        or settled_set & successful_set
        or expected_refs != settled_set | successful_set
    ):
        raise MarketResearchConflict(error_code)


def _search_intent_ref(run: SearchRun) -> str:
    return f"search-intent:{run.id}"


def _source_fetch_intent_run_and_candidate(intent_ref: str) -> tuple[UUID, UUID]:
    parts = intent_ref.split(":")
    if len(parts) != 4 or parts[0] != "source-fetch-intent":
        raise MarketResearchConflict("LIVE_SHADOW_SOURCE_FETCH_INTENT_INVALID")
    try:
        return UUID(parts[1]), UUID(parts[2])
    except (TypeError, ValueError) as error:
        raise MarketResearchConflict("LIVE_SHADOW_SOURCE_FETCH_INTENT_INVALID") from error


def _source_fetch_attempt_ref(
    attempt: SourceFetchAttempt,
    *,
    source_fetch_policy_set_hash: str,
    network_policy_hash: str,
) -> SourceFetchAttemptRefV1:
    binding = attempt.fetch_provider_binding
    return SourceFetchAttemptRefV1(
        source_fetch_attempt_ref=str(attempt.id),
        source_fetch_intent_ref=attempt.source_fetch_intent_ref,
        attempt_ordinal=attempt.attempt_ordinal,
        fetch_provider_binding_ref=str(binding.id),
        source_document_hash=attempt.source_document_hash,
        source_locator_capability_ref=attempt.source_locator_capability_ref,
        source_locator_capability_hash=attempt.source_locator_capability_hash,
        source_policy_hash=binding.source_policy_hash,
        source_fetch_policy_set_hash=source_fetch_policy_set_hash,
        network_policy_hash=network_policy_hash,
        request_nonce=attempt.request_nonce,
        execution_request_hash=attempt.execution_request_hash,
        reservation_hash=attempt.reservation_hash,
        reserved_at=attempt.reserved_at,
        reservation_expires_at=attempt.reservation_expires_at,
    )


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
    """Independent ledger-worker adapter for the bounded LIVE Shadow slice."""

    requires_live_shadow_ledger_identity = True
    max_source_fetches = 5
    customer_write_operation_count = 0

    def __init__(
        self,
        *,
        network_worker_identity: str,
        transfer_store: ImmutableEncryptedTransferStoreV1 | None = None,
        fetch_receipt_verifier: LiveSourceFetchProviderV1 | None = None,
    ) -> None:
        self.network_worker_identity = network_worker_identity
        self.transfer_store = transfer_store
        self.fetch_receipt_verifier = fetch_receipt_verifier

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
        raise MarketResearchConflict("LEGACY_PRODUCTION_SEARCH_START_DISABLED_USE_V2")

    async def commit_search_result(
        self,
        request: LiveShadowCommitSearchRequestV1,
    ) -> SearchReceiptRefV1:
        del request
        raise ApplicationError(
            "Search result commit is unavailable in the no-socket Slice 7A conformance port",
            type="LiveShadowSearchCommitUnavailable",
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
        return await sync_to_async(self._plan_source_fetches, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _plan_source_fetches(request: LiveShadowFinalizeRequestV1) -> LiveSourceFetchPlanV1:
        """Plan at most five fetch intents from frozen candidate source refs.

        Intents are only planned when the round produced a committed search
        receipt and admitted a frozen source-fetch policy set; every intent is
        the deterministic projection of one candidate source-ref document onto
        the unique ``supports_fetch`` binding that owns its source.
        """

        organization_id = _uuid_ref(request.organization_id, name="organization_id")
        study_id = _uuid_ref(request.study_ref, name="study_ref")
        if request.search_receipt is None or request.source_fetch_policy_set_hash is None:
            return LiveSourceFetchPlanV1(
                organization_id=request.organization_id,
                study_ref=request.study_ref,
                round_ordinal=request.round_ordinal,
                search_receipt_ref=(
                    request.search_receipt.search_receipt_ref
                    if request.search_receipt is not None
                    else None
                ),
                fetch_intents=(),
                reason_codes=("NO_ADMITTED_SOURCE_FETCH_PROVIDER",),
            )
        run = SearchRun.objects.get(
            id=_uuid_ref(request.search_intent_ref, name="search_intent_ref"),
            organization_id=organization_id,
        )
        study = LiveShadowStudy.objects.get(id=study_id, organization_id=organization_id)
        if (
            run.study_id != study.id
            or run.round_number != request.round_ordinal
            or study.network_policy_hash != request.network_policy_hash
        ):
            raise MarketResearchConflict("LIVE_SHADOW_SOURCE_FETCH_LINEAGE_MISMATCH")
        fetch_bindings = list(
            SearchProviderBinding.objects.filter(
                organization_id=organization_id,
                supports_fetch=True,
            ).order_by("created_at", "id")
        )
        binding_by_source_id = {binding.source_id: binding for binding in fetch_bindings}
        candidates = list(
            SearchCandidateObservation.objects.filter(search_run=run).order_by("created_at", "id")
        )
        intents: list[LiveSourceFetchIntentRefV1] = []
        for candidate in candidates:
            if len(intents) >= 5:
                break
            intent = DjangoPostgresLiveShadowLedgerPortV1._fetch_intent_for_candidate(
                organization_id,
                run,
                study,
                candidate,
                binding_by_source_id,
                request.source_fetch_policy_set_hash,
            )
            if intent is not None:
                intents.append(intent)
        return LiveSourceFetchPlanV1(
            organization_id=request.organization_id,
            study_ref=request.study_ref,
            round_ordinal=request.round_ordinal,
            search_receipt_ref=request.search_receipt.search_receipt_ref,
            fetch_intents=tuple(intents),
            reason_codes=(
                ("SOURCE_FETCHES_PLANNED",) if intents else ("NO_ADMITTED_SOURCE_FETCH_PROVIDER",)
            ),
        )

    @staticmethod
    def _fetch_intent_for_candidate(
        organization_id: UUID,
        run: SearchRun,
        study: LiveShadowStudy,
        candidate: SearchCandidateObservation,
        binding_by_source_id: dict[str, SearchProviderBinding],
        source_fetch_policy_set_hash: str,
    ) -> LiveSourceFetchIntentRefV1 | None:
        for item in candidate.source_ref_documents:
            if not isinstance(item, dict):
                continue
            try:
                ref = LiveSearchSourceRefV1.model_validate_json(
                    json.dumps(
                        item,
                        ensure_ascii=False,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            except (TypeError, ValueError):
                continue
            binding = binding_by_source_id.get(ref.source_id)
            if binding is None:
                continue
            if (
                ref.authorization_basis.value != binding.authorization_basis
                or ref.access_method.value != binding.access_method
                or ref.terms_content_hash
                != binding.source_policy_document.get("terms_content_hash")
            ):
                continue
            source_document_hash = canonical_sha256(
                {
                    "document_id": ref.document_id,
                    "source_id": ref.source_id,
                    "source_policy_hash": binding.source_policy_hash,
                    "source_ref": ref.source_ref,
                    "source_uri": ref.source_uri,
                }
            )
            digest = hashlib.sha256(ref.source_ref.encode()).hexdigest()[:16]
            return LiveSourceFetchIntentRefV1(
                source_fetch_intent_ref=(f"source-fetch-intent:{run.id}:{candidate.id}:{digest}"),
                source_ref=ref.source_ref,
                discovery_source_ref=run.source_id,
                origin_source_ref=binding.source_id,
                source_document_hash=source_document_hash,
                source_locator_capability_ref=(
                    f"source-locator-capability:{run.id}:{candidate.id}:{digest}"
                ),
                source_locator_capability_hash=canonical_sha256(item),
                fetch_provider_binding_ref=str(binding.id),
                source_policy_hash=binding.source_policy_hash,
                source_fetch_policy_set_hash=source_fetch_policy_set_hash,
                network_policy_hash=study.network_policy_hash,
            )
        return None

    async def reserve_source_fetch_attempt(
        self, request: LiveShadowReserveSourceFetchAttemptRequestV1
    ) -> SourceFetchAttemptRefV1:
        return await sync_to_async(self._reserve_source_fetch_attempt, thread_sensitive=True)(
            request
        )

    @staticmethod
    @transaction.atomic
    def _reserve_source_fetch_attempt(
        request: LiveShadowReserveSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1:
        organization_id = _uuid_ref(request.organization_id, name="organization_id")
        run_id, candidate_id = _source_fetch_intent_run_and_candidate(
            request.fetch_intent.source_fetch_intent_ref
        )
        attempt = _reserve_production_source_fetch_attempt(
            organization_id=organization_id,
            search_run_id=run_id,
            candidate_observation_id=candidate_id,
            fetch_provider_binding_id=_uuid_ref(
                request.fetch_intent.fetch_provider_binding_ref,
                name="fetch_provider_binding_ref",
            ),
            source_fetch_intent_ref=request.fetch_intent.source_fetch_intent_ref,
            attempt_ordinal=request.attempt_ordinal,
            source_ref=request.fetch_intent.source_ref,
            source_locator_capability_ref=request.fetch_intent.source_locator_capability_ref,
            source_locator_capability_hash=request.fetch_intent.source_locator_capability_hash,
        )
        run = SearchRun.objects.select_related("study").get(id=attempt.search_run_id)
        binding = attempt.fetch_provider_binding
        if (
            run.study_id != _uuid_ref(request.study_ref, name="study_ref")
            or run.round_number != request.round_ordinal
            or attempt.source_document_hash != request.fetch_intent.source_document_hash
            or attempt.source_locator_capability_hash
            != request.fetch_intent.source_locator_capability_hash
            or binding.source_policy_hash != request.fetch_intent.source_policy_hash
            or run.study.network_policy_hash != request.fetch_intent.network_policy_hash
            or binding.source_id != request.fetch_intent.origin_source_ref
            or run.source_id != request.fetch_intent.discovery_source_ref
        ):
            raise MarketResearchConflict("LIVE_SHADOW_SOURCE_FETCH_INTENT_MISMATCH")
        return _source_fetch_attempt_ref(
            attempt,
            source_fetch_policy_set_hash=request.fetch_intent.source_fetch_policy_set_hash,
            network_policy_hash=request.fetch_intent.network_policy_hash,
        )

    async def begin_source_fetch_attempt(
        self, request: LiveShadowBeginSourceFetchAttemptRequestV1
    ) -> SourceFetchAttemptRefV1:
        return await sync_to_async(self._begin_source_fetch_attempt, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _begin_source_fetch_attempt(
        request: LiveShadowBeginSourceFetchAttemptRequestV1,
    ) -> SourceFetchAttemptRefV1:
        attempt = begin_source_fetch_attempt_network(
            organization_id=_uuid_ref(request.organization_id, name="organization_id"),
            source_fetch_attempt_id=_uuid_ref(
                request.source_fetch_attempt.source_fetch_attempt_ref,
                name="source_fetch_attempt_ref",
            ),
            network_started_at=datetime.now(UTC),
        )
        rebuilt = _source_fetch_attempt_ref(
            attempt,
            source_fetch_policy_set_hash=request.source_fetch_attempt.source_fetch_policy_set_hash,
            network_policy_hash=request.source_fetch_attempt.network_policy_hash,
        )
        if rebuilt != request.source_fetch_attempt:
            raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_LINEAGE_DRIFT")
        return rebuilt

    async def commit_source_fetch_result(
        self, request: LiveShadowCommitSourceFetchRequestV1
    ) -> LiveSourceFetchReceiptRefV1:
        if self.transfer_store is None or self.fetch_receipt_verifier is None:
            raise ApplicationError(
                "Live Shadow ledger worker lacks a transfer store and receipt verifier",
                type="LiveShadowSourceFetchCommitUnavailable",
                non_retryable=True,
            )
        return await sync_to_async(self._commit_source_fetch_result, thread_sensitive=True)(
            request,
            transfer_store=self.transfer_store,
            fetch_receipt_verifier=self.fetch_receipt_verifier,
        )

    @staticmethod
    @transaction.atomic
    def _commit_source_fetch_result(
        request: LiveShadowCommitSourceFetchRequestV1,
        *,
        transfer_store: ImmutableEncryptedTransferStoreV1,
        fetch_receipt_verifier: LiveSourceFetchProviderV1,
    ) -> LiveSourceFetchReceiptRefV1:
        evidence = commit_source_fetch_receipt(
            organization_id=_uuid_ref(request.organization_id, name="organization_id"),
            source_fetch_attempt_id=_uuid_ref(
                request.source_fetch_attempt.source_fetch_attempt_ref,
                name="source_fetch_attempt_ref",
            ),
            staged_result={
                "staged_result_ref": request.staged_result.staged_result_ref,
                "staged_result_hash": request.staged_result.staged_result_hash,
                "provider_receipt_payload_hash": (
                    request.staged_result.provider_receipt_payload_hash
                ),
                "byte_size": request.staged_result.byte_size,
            },
            transfer_store=transfer_store,
            receipt_verifier=fetch_receipt_verifier,
        )
        return LiveSourceFetchReceiptRefV1(
            source_fetch_receipt_ref=f"source-fetch-receipt:{evidence.source_fetch_attempt_id}",
            successful_attempt_ref=str(evidence.source_fetch_attempt_id),
            source_evidence_ref=str(evidence.id),
            source_document_hash=evidence.source_document_hash,
            network_attempt_count=request.source_fetch_attempt.attempt_ordinal,
        )

    async def fail_source_fetch_attempt(
        self, request: LiveShadowFailSourceFetchAttemptRequestV1
    ) -> LiveNetworkAttemptSettlementV1:
        return await sync_to_async(self._fail_source_fetch_attempt, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _fail_source_fetch_attempt(
        request: LiveShadowFailSourceFetchAttemptRequestV1,
    ) -> LiveNetworkAttemptSettlementV1:
        organization_id = _uuid_ref(request.organization_id, name="organization_id")
        attempt_id = _uuid_ref(
            request.source_fetch_attempt.source_fetch_attempt_ref,
            name="source_fetch_attempt_ref",
        )
        operation_key = (
            SourceFetchAttempt.objects.only("operation_key")
            .get(
                id=attempt_id,
                organization_id=organization_id,
            )
            .operation_key
        )
        if operation_key is None:
            raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_NOT_PRODUCTION_SHAPE")
        attempt = fail_production_source_fetch_attempt(
            organization_id=organization_id,
            operation_key=operation_key,
            status=request.status.value,
            error_code=request.reason_codes[0],
        )
        rebuilt = _source_fetch_attempt_ref(
            attempt,
            source_fetch_policy_set_hash=request.source_fetch_attempt.source_fetch_policy_set_hash,
            network_policy_hash=request.source_fetch_attempt.network_policy_hash,
        )
        if rebuilt != request.source_fetch_attempt:
            raise MarketResearchConflict("SOURCE_FETCH_ATTEMPT_LINEAGE_DRIFT")
        return LiveNetworkAttemptSettlementV1(
            organization_id=request.organization_id,
            attempt_ref=str(attempt.id),
            status=request.status,
            reason_codes=request.reason_codes,
        )

    async def finalize_round(
        self,
        request: LiveShadowFinalizeRequestV1,
    ) -> LiveShadowRoundResultV1:
        return await sync_to_async(self._finalize_round, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _finalize_round(request: LiveShadowFinalizeRequestV1) -> LiveShadowRoundResultV1:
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
        settled_search_refs = tuple(
            _uuid_ref(item.attempt_ref, name="attempt_ref")
            for item in request.search_attempt_settlements
        )
        successful_search_refs = (
            (
                _uuid_ref(
                    request.search_receipt.successful_attempt_ref,
                    name="successful_attempt_ref",
                ),
            )
            if request.search_receipt is not None
            else ()
        )
        _assert_exact_attempt_partition(
            expected_refs=expected_refs,
            settled_refs=settled_search_refs,
            successful_refs=successful_search_refs,
            error_code="SEARCH_FINALIZE_SETTLEMENT_MISMATCH",
        )
        expected_fetch_refs = set(
            SourceFetchAttempt.objects.filter(
                search_run=run,
                operation_key__isnull=False,
            ).values_list("id", flat=True)
        )
        settled_fetch_refs = tuple(
            _uuid_ref(item.attempt_ref, name="attempt_ref")
            for item in request.source_fetch_attempt_settlements
        )
        successful_fetch_refs = tuple(
            _uuid_ref(receipt.successful_attempt_ref, name="successful_attempt_ref")
            for receipt in request.source_fetch_receipts
        )
        _assert_exact_attempt_partition(
            expected_refs=expected_fetch_refs,
            settled_refs=settled_fetch_refs,
            successful_refs=successful_fetch_refs,
            error_code="SOURCE_FETCH_FINALIZE_SETTLEMENT_MISMATCH",
        )
        committed_fetch_ids = set(
            SourceFetchAttempt.objects.filter(
                search_run=run,
                status=SearchAttemptStatus.SUCCEEDED,
            ).values_list("id", flat=True)
        )
        if set(successful_fetch_refs) != committed_fetch_ids:
            raise MarketResearchConflict("SOURCE_FETCH_FINALIZE_RECEIPT_MISMATCH")
        _run, decision = finalize_production_search_round(
            organization_id=organization_id,
            search_run_id=run.id,
            error_code="SEARCH_ONLY_CONFORMANCE_FAILURE",
        )
        return DjangoPostgresLiveShadowLedgerPortV1._round_result(decision)

    @staticmethod
    def _round_result(decision: LiveShadowStrategyDecision) -> LiveShadowRoundResultV1:
        run = decision.search_run
        source_evidence_count = SourceEvidenceSnapshot.objects.filter(
            candidate_observation__search_run=run,
            fetch_receipt_verified=True,
        ).count()
        external_read_request_count = (
            run.attempts.filter(
                operation_key__isnull=False,
                network_started_at__isnull=False,
            ).count()
            + SourceFetchAttempt.objects.filter(
                search_run=run,
                network_started_at__isnull=False,
            ).count()
        )
        document = {
            "decision_hash": decision.decision_hash,
            "external_read_request_count": external_read_request_count,
            "round_number": run.round_number,
            "search_run_id": str(run.id),
            "source_evidence_count": source_evidence_count,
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
            source_evidence_count=source_evidence_count,
            external_read_request_count=external_read_request_count,
        )


class NoSocketConformanceLiveShadowNetworkPortV1:
    """Fixed failure Provider: validates grant shape and performs zero I/O."""

    customer_side_effects = False
    no_socket = True
    public_web_read_only = True
    max_source_fetches = 5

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
            temporal_activity_id,
            temporal_workflow_id,
            temporal_workflow_run_id,
            scheduled_at,
        )
        if temporal_attempt != 1:
            raise ApplicationError(
                "No-socket conformance Provider requires one admitted attempt",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )
        return SourceFetchNetworkAttemptOutcomeV1(
            status=LiveNetworkAttemptStatus.FAILED_TERMINAL,
            source_fetch_attempt_ref=request.source_fetch_attempt.source_fetch_attempt_ref,
            reason_codes=("NO_SOCKET_CONFORMANCE_PROVIDER",),
        )
