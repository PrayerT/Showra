"""Stable production orchestration for one canonical CNInfo Search exact-op.

This is the only synchronous Pilot entry point for the narrow approved CNInfo
read.  It composes the existing production reservation/broker START chain with
the canonical signed-page sink.  Provider loading and locator-key loading
happen before reservation and fail closed; network I/O happens only after the
durable attempt is RUNNING.

The function intentionally leaves the SearchRun RUNNING after the page commit
so canonical SourceFetch can be preclaimed against its candidates before the
round is finalized.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, NoReturn
from uuid import UUID

from django.utils.dateparse import parse_datetime

from market_research.cninfo_canonical_exact_operation import (
    commit_cninfo_canonical_search_exact_operation_v1,
)
from market_research.cninfo_issuer_profile_exact_operation import (
    execute_cninfo_issuer_profile_exact_operation_v1,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    LiveShadowStudy,
    SearchAttempt,
    SearchAttemptStatus,
    SearchOperationKind,
    SearchPageReceipt,
    SearchProviderBinding,
    SearchRun,
    SearchRunStatus,
    search_provider_binding_fingerprint,
)
from market_research.production_pilot import (
    LEDGER_WORKER_IDENTITY,
    _begin_dispatch_scope,
    _run_broker_start_sequence,
)
from market_research.services import (
    MarketResearchConflict,
    _active_production_admission,
    _assert_live_shadow_preflight,
    _bound_study_queryset,
    complete_search_run,
    fail_production_search_attempt,
    load_frozen_search_execution_request,
    reserve_production_search_dispatch,
    start_production_search_run,
)
from providers.cninfo_canonical_loader import load_cninfo_canonical_search_v1
from providers.contracts import ExecutionMode
from providers.errors import safety_error
from providers.registry import ProviderRegistry, RegistryPurpose


class CninfoCanonicalOrchestrationConflict(MarketResearchConflict):
    """Stable sanitized orchestration failure."""


@dataclass(frozen=True, slots=True)
class CninfoCanonicalSearchOutcomeV1:
    organization_id: UUID
    study_id: UUID
    search_run_id: UUID
    search_attempt_id: UUID
    search_page_receipt_id: UUID
    state: str
    receipt_hash: str
    result_set_hash: str
    provider_receipt_payload_hash: str
    candidate_observation_ids: tuple[UUID, ...]
    source_locator_refs: tuple[str, ...]
    source_locator_hashes: tuple[str, ...]
    provider_call_count: int
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class CninfoCanonicalSearchPreflightV1:
    organization_id: UUID
    study_id: UUID
    provider_binding_id: UUID
    provider_admission_id: UUID
    provider_registry_snapshot_hash: str
    provider_capability_hash: str
    source_policy_hash: str
    network_policy_hash: str
    locator_key_id: str
    locator_key_version: str
    locator_rotation_epoch: int
    state: str = "READY"
    network_request_count: int = 0
    database_write_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


def _fail(code: str) -> NoReturn:
    raise CninfoCanonicalOrchestrationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _load_executable_study(
    *,
    organization_id: UUID,
    study_id: UUID,
    round_number: int,
) -> tuple[LiveShadowStudy, Any]:
    try:
        study = _bound_study_queryset().get(
            id=study_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except LiveShadowStudy.DoesNotExist:
        _fail("CNINFO_CANONICAL_STUDY_NOT_FOUND")
    if (
        not isinstance(round_number, int)
        or isinstance(round_number, bool)
        or round_number < 1
        or study.lineage_state != "BOUND"
        or study.planned_round_count < round_number
    ):
        _fail("CNINFO_CANONICAL_STUDY_NOT_EXECUTABLE")
    try:
        scheduled_for = parse_datetime(
            study.schedule_document["rounds"][round_number - 1]["scheduled_for"]
        )
    except (IndexError, KeyError, TypeError):
        scheduled_for = None
    if scheduled_for is None:
        _fail("CNINFO_CANONICAL_SCHEDULE_INVALID")
    return study, scheduled_for


def _assert_provider_registry_binding(
    *,
    binding: SearchProviderBinding,
    provider: Any,
) -> str:
    capabilities = provider.capabilities()
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=binding.network_policy_hash,
    )
    registry.register_live_search(provider)
    registry_snapshot = registry.seal()
    if len(registry_snapshot.registrations) != 1:
        _fail("CNINFO_CANONICAL_PROVIDER_BINDING_DRIFT")
    registration = registry_snapshot.registrations[0]
    if (
        registry_snapshot.content_hash != binding.registry_snapshot_hash
        or registration.provider_id != binding.provider_id
        or registration.provider_version != binding.provider_version
        or registration.capabilities_hash != binding.capability_hash
        or len(capabilities.source_policies) != 1
        or capabilities.source_policies[0].source_id != binding.source_id
    ):
        _fail("CNINFO_CANONICAL_PROVIDER_BINDING_DRIFT")
    return registry_snapshot.content_hash


def _binding_regions(binding: SearchProviderBinding) -> tuple[str, ...]:
    raw_regions = binding.source_policy_document.get("regions")
    if (
        not isinstance(raw_regions, list)
        or not raw_regions
        or any(
            not isinstance(region, str) or not region or region.strip() != region
            for region in raw_regions
        )
    ):
        _fail("CNINFO_CANONICAL_PROVIDER_BINDING_DRIFT")
    regions = tuple(raw_regions)
    if len(regions) != len(set(regions)):
        _fail("CNINFO_CANONICAL_PROVIDER_BINDING_DRIFT")
    return regions


def _bounded_locator_ttl(
    *,
    study: LiveShadowStudy,
    binding: SearchProviderBinding,
    requested: timedelta,
) -> timedelta:
    """Cap locator lifetime to the remaining frozen Study/source authority.

    The five-second margin keeps the capability inside the authority even
    though encryption/persistence obtains a fresh PostgreSQL timestamp.
    """

    if not isinstance(requested, timedelta) or requested <= timedelta(0):
        _fail("CNINFO_CANONICAL_SOURCE_LOCATOR_TTL_INVALID")
    deadlines = [study.expires_at]
    if binding.expires_at is not None:
        deadlines.append(binding.expires_at)
    if binding.source_policy_expires_at is not None:
        deadlines.append(binding.source_policy_expires_at)
    remaining = min(deadlines) - _database_clock_now() - timedelta(seconds=5)
    if remaining <= timedelta(0):
        _fail("CNINFO_CANONICAL_SOURCE_LOCATOR_AUTHORITY_EXPIRED")
    return min(requested, remaining)


def _committed_outcome(
    *,
    study: LiveShadowStudy,
    run: SearchRun,
    attempt: SearchAttempt,
    state: str,
) -> CninfoCanonicalSearchOutcomeV1:
    try:
        page = SearchPageReceipt.objects.get(search_attempt=attempt)
    except SearchPageReceipt.DoesNotExist:
        _fail("CNINFO_CANONICAL_COMMITTED_PAGE_MISSING")
    candidates = tuple(page.candidate_observations.order_by("created_at", "id"))
    locator_refs: list[str] = []
    locator_hashes: list[str] = []
    for candidate in candidates:
        locator = candidate.encrypted_source_locators.order_by(
            "source_ref",
            "rotation_ordinal",
        ).first()
        if locator is None:
            _fail("CNINFO_CANONICAL_COMMITTED_LOCATOR_MISSING")
        locator_refs.append(locator.locator_ref)
        locator_hashes.append(locator.locator_hash)
    return CninfoCanonicalSearchOutcomeV1(
        organization_id=study.organization_id,
        study_id=study.id,
        search_run_id=run.id,
        search_attempt_id=attempt.id,
        search_page_receipt_id=page.id,
        state=state,
        receipt_hash=page.receipt_hash,
        result_set_hash=page.result_set_hash,
        provider_receipt_payload_hash=page.provider_receipt_payload_hash,
        candidate_observation_ids=tuple(item.id for item in candidates),
        source_locator_refs=tuple(locator_refs),
        source_locator_hashes=tuple(locator_hashes),
        provider_call_count=0,
    )


def _settle_terminal_empty_page(
    *,
    organization_id: UUID,
    run: SearchRun,
    attempt: SearchAttempt,
) -> None:
    """Complete only a committed zero-result run with no continuation cursor."""

    page = SearchPageReceipt.objects.get(search_attempt=attempt)
    if (
        run.status == SearchRunStatus.RUNNING
        and page.candidate_count == 0
        and page.next_cursor in (None, "")
    ):
        complete_search_run(
            organization_id=organization_id,
            search_run_id=run.id,
        )


def preflight_cninfo_canonical_search_exact_operation_v1(
    *,
    organization_id: UUID | str,
    study_id: UUID | str,
    round_number: int = 1,
    environment: dict[str, str] | None = None,
    transport: Any = None,
) -> CninfoCanonicalSearchPreflightV1:
    """Read-only validation of every gate available before reservation.

    The control plane still repeats all mutable authorization checks under its
    reservation locks.  This entry point deliberately creates no SearchRun,
    Attempt, grant, quota row, or network request.
    """

    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_CANONICAL_ORGANIZATION_INVALID",
    )
    study_uuid = _uuid(study_id, code="CNINFO_CANONICAL_STUDY_INVALID")
    study, _scheduled_for = _load_executable_study(
        organization_id=organization_uuid,
        study_id=study_uuid,
        round_number=round_number,
    )
    checked_at = _database_clock_now()
    _assert_live_shadow_preflight(study, checked_at=checked_at)
    binding: SearchProviderBinding = study.search_provider_binding
    admission = _active_production_admission(
        organization_id=organization_uuid,
        provider_binding_id=binding.id,
        checked_at=checked_at,
    )
    if admission.binding_fingerprint != search_provider_binding_fingerprint(binding):
        _fail("CNINFO_CANONICAL_PROVIDER_ADMISSION_DRIFT")
    handoffs: list[Any] = []
    with load_cninfo_canonical_search_v1(
        provider_id=binding.provider_id,
        provider_version=binding.provider_version,
        response_receipt_key_id=binding.response_receipt_key_id,
        response_receipt_key_version=binding.response_receipt_key_version,
        terms_content_hash=binding.source_policy_document.get("terms_content_hash", ""),
        network_policy_hash=binding.network_policy_hash,
        regions=_binding_regions(binding),
        locator_handoff_sink=handoffs.extend,
        environment=environment,
        transport=transport,
        now=lambda: _database_clock_now(),
    ) as loaded:
        registry_hash = _assert_provider_registry_binding(
            binding=binding,
            provider=loaded.provider,
        )
        keyring = loaded.locator_keyring
        return CninfoCanonicalSearchPreflightV1(
            organization_id=organization_uuid,
            study_id=study.id,
            provider_binding_id=binding.id,
            provider_admission_id=admission.id,
            provider_registry_snapshot_hash=registry_hash,
            provider_capability_hash=binding.capability_hash,
            source_policy_hash=binding.source_policy_hash,
            network_policy_hash=binding.network_policy_hash,
            locator_key_id=keyring.key_id,
            locator_key_version=keyring.key_version,
            locator_rotation_epoch=keyring.rotation_epoch,
        )


def execute_cninfo_canonical_search_exact_operation_v1(
    *,
    organization_id: UUID | str,
    study_id: UUID | str,
    round_number: int = 1,
    environment: dict[str, str] | None = None,
    transport: Any = None,
    source_locator_ttl: timedelta = timedelta(hours=1),
) -> CninfoCanonicalSearchOutcomeV1:
    """Run one production-shaped, preclaimed CNInfo exact Search operation."""

    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_CANONICAL_ORGANIZATION_INVALID",
    )
    study_uuid = _uuid(study_id, code="CNINFO_CANONICAL_STUDY_INVALID")
    study, scheduled_for = _load_executable_study(
        organization_id=organization_uuid,
        study_id=study_uuid,
        round_number=round_number,
    )
    from growth_runtime.live_research_official_document_authority import (
        official_research_cycle_authority_from_scope_v1,
    )

    cycle_authority = official_research_cycle_authority_from_scope_v1(study.mandate.portfolio_scope)
    used_issuer_profile_calls = CninfoIssuerProfileAttempt.objects.filter(
        organization_id=organization_uuid,
        parent_search_attempt__search_run__study__mandate=study.mandate,
        parent_search_attempt__status=SearchAttemptStatus.SUCCEEDED,
        network_started_at__isnull=False,
    ).count()
    remaining_issuer_profile_calls = max(
        cycle_authority.max_issuer_verifications_total - used_issuer_profile_calls,
        0,
    )
    checked_at = _database_clock_now()
    _assert_live_shadow_preflight(study, checked_at=checked_at)
    binding: SearchProviderBinding = study.search_provider_binding
    admission = _active_production_admission(
        organization_id=organization_uuid,
        provider_binding_id=binding.id,
        checked_at=checked_at,
    )
    if admission.binding_fingerprint != search_provider_binding_fingerprint(binding):
        _fail("CNINFO_CANONICAL_PROVIDER_ADMISSION_DRIFT")
    handoffs = []
    with load_cninfo_canonical_search_v1(
        provider_id=binding.provider_id,
        provider_version=binding.provider_version,
        response_receipt_key_id=binding.response_receipt_key_id,
        response_receipt_key_version=binding.response_receipt_key_version,
        terms_content_hash=binding.source_policy_document.get("terms_content_hash", ""),
        network_policy_hash=binding.network_policy_hash,
        regions=_binding_regions(binding),
        locator_handoff_sink=handoffs.extend,
        environment=environment,
        transport=transport,
        now=lambda: _database_clock_now(),
    ) as loaded:
        provider = loaded.provider
        _assert_provider_registry_binding(binding=binding, provider=provider)

        run = SearchRun.objects.filter(
            organization_id=organization_uuid,
            study_id=study.id,
            round_number=round_number,
        ).first()
        if run is None:
            run = start_production_search_run(
                organization_id=organization_uuid,
                study_id=study.id,
                round_number=round_number,
                scheduled_for=scheduled_for,
            )
        latest = (
            SearchAttempt.objects.filter(
                organization_id=organization_uuid,
                search_run=run,
                page_ordinal=1,
                operation_kind=SearchOperationKind.BUYER_EVIDENCE_SEARCH,
            )
            .order_by("-attempt_ordinal")
            .first()
        )
        if latest is not None and latest.status == SearchAttemptStatus.SUCCEEDED:
            _settle_terminal_empty_page(
                organization_id=organization_uuid,
                run=run,
                attempt=latest,
            )
            return _committed_outcome(
                study=study,
                run=run,
                attempt=latest,
                state="ALREADY_COMMITTED",
            )
        if latest is None:
            attempt_ordinal = 1
        elif latest.status == SearchAttemptStatus.AMBIGUOUS:
            if SearchPageReceipt.objects.filter(
                organization_id=organization_uuid,
                search_attempt=latest,
            ).exists():
                _fail("CNINFO_CANONICAL_RESPONSE_RECONCILIATION_REQUIRED")
            attempt_ordinal = latest.attempt_ordinal + 1
        elif latest.status in {
            SearchAttemptStatus.FAILED_RETRYABLE,
            SearchAttemptStatus.FAILED_TERMINAL,
            SearchAttemptStatus.CANCELLED,
        }:
            attempt_ordinal = latest.attempt_ordinal + 1
        else:
            attempt_ordinal = latest.attempt_ordinal
        if attempt_ordinal > 3:
            _fail("CNINFO_CANONICAL_ATTEMPTS_EXHAUSTED")
        dispatch = reserve_production_search_dispatch(
            organization_id=organization_uuid,
            search_run_id=run.id,
            page_ordinal=1,
            attempt_ordinal=attempt_ordinal,
            request_cursor=None,
            ledger_worker_identity=LEDGER_WORKER_IDENTITY,
            operation_kind=SearchOperationKind.BUYER_EVIDENCE_SEARCH,
        )
        attempt = dispatch.attempt
        if dispatch.state == "ALREADY_COMMITTED":
            return _committed_outcome(
                study=study,
                run=run,
                attempt=attempt,
                state="ALREADY_COMMITTED",
            )
        if dispatch.state == "ALREADY_DISPATCHED":
            _fail("CNINFO_CANONICAL_DISPATCH_RESPONSE_RECONCILIATION_REQUIRED")
        if dispatch.state != "LEASE_ISSUED":
            _fail("CNINFO_CANONICAL_DISPATCH_STATE_INVALID")
        try:
            _begin_dispatch_scope(dispatch)
            _run_broker_start_sequence(attempt=attempt)
            if attempt.status != SearchAttemptStatus.RUNNING:
                _fail("CNINFO_CANONICAL_ATTEMPT_NOT_RUNNING")
            frozen = load_frozen_search_execution_request(
                organization_id=organization_uuid,
                search_attempt_id=attempt.id,
            )
            issuer_profile_call_count = 0

            def resolve_issuer_profile(execution_request, target):
                nonlocal issuer_profile_call_count
                if issuer_profile_call_count >= remaining_issuer_profile_calls:
                    raise safety_error(
                        "CNINFO_ISSUER_PROFILE_BUDGET_EXHAUSTED",
                        "the frozen research cycle has no issuer-profile calls remaining",
                    )
                issuer_profile_call_count += 1
                execution = execute_cninfo_issuer_profile_exact_operation_v1(
                    organization_id=organization_uuid,
                    parent_search_attempt_id=attempt.id,
                    execution_request=execution_request,
                    target=target,
                    provider=loaded.issuer_profile_provider,
                )
                return execution.result

            page = provider.search(
                frozen,
                issuer_profile_resolver=resolve_issuer_profile,
                issuer_profile_receipt_verifier=(loaded.issuer_profile_provider.verify_receipt),
            )
            effective_locator_ttl = _bounded_locator_ttl(
                study=study,
                binding=binding,
                requested=source_locator_ttl,
            )
            committed = commit_cninfo_canonical_search_exact_operation_v1(
                organization_id=organization_uuid,
                search_attempt_id=attempt.id,
                result_page=page,
                locator_handoffs=tuple(handoffs),
                receipt_verifier=provider,
                source_locator_encryption_key=loaded.locator_keyring.encryption_key,
                source_locator_ttl=effective_locator_ttl,
                source_locator_revocation_epoch=loaded.locator_keyring.rotation_epoch,
                actual_cost_micros=0,
            )
            if not committed.candidate_commits:
                _settle_terminal_empty_page(
                    organization_id=organization_uuid,
                    run=run,
                    attempt=attempt,
                )
        except Exception:
            attempt.refresh_from_db()
            if attempt.status == SearchAttemptStatus.RUNNING and attempt.operation_key:
                with suppress(Exception):
                    fail_production_search_attempt(
                        organization_id=organization_uuid,
                        operation_key=attempt.operation_key,
                        status=SearchAttemptStatus.AMBIGUOUS,
                        error_code="CNINFO_CANONICAL_EXECUTION_AMBIGUOUS",
                    )
            raise
        return CninfoCanonicalSearchOutcomeV1(
            organization_id=organization_uuid,
            study_id=study.id,
            search_run_id=run.id,
            search_attempt_id=attempt.id,
            search_page_receipt_id=committed.search_page_receipt_id,
            state="COMMITTED",
            receipt_hash=committed.receipt_hash,
            result_set_hash=committed.result_set_hash,
            provider_receipt_payload_hash=committed.provider_receipt_payload_hash,
            candidate_observation_ids=tuple(
                item.candidate_observation_id for item in committed.candidate_commits
            ),
            source_locator_refs=tuple(
                item.source_locator_ref for item in committed.candidate_commits
            ),
            source_locator_hashes=tuple(
                item.source_locator_hash for item in committed.candidate_commits
            ),
            provider_call_count=(
                1
                + CninfoIssuerProfileAttempt.objects.filter(
                    organization_id=organization_uuid,
                    parent_search_attempt_id=attempt.id,
                    network_started_at__isnull=False,
                ).count()
            ),
        )


def _database_clock_now():
    # Local import avoids exposing this internal clock helper as part of the
    # orchestration API while keeping Provider capture time on the DB clock.
    from market_research.services import _database_now

    return _database_now()


__all__ = [
    "CninfoCanonicalOrchestrationConflict",
    "CninfoCanonicalSearchPreflightV1",
    "CninfoCanonicalSearchOutcomeV1",
    "execute_cninfo_canonical_search_exact_operation_v1",
    "preflight_cninfo_canonical_search_exact_operation_v1",
]
