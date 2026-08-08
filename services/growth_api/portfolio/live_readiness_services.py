"""Controlled real-Catalog materialization for pre-Mandate product readiness.

This application service performs only the Catalog HTTP reads needed to reconcile,
drain events, and freeze deterministic STRICT_V2 product-truth pre-assessments.  It
does not import or invoke Search, SourceFetch, Page, Channel, Event, Agent, Temporal,
MarketExperiment, TeamRun, or delivery code.  A READY result has no authorization
effect and is intentionally ineligible for a LIVE Shadow Study.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn
from uuid import UUID

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils.dateparse import parse_datetime

from audit.models import ActorType, AuditEvent
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from teams.models import ExecutionMode

from .contracts import (
    CatalogPortfolioProductV1,
    CatalogProductSnapshotV1,
    canonical_json_bytes,
    canonical_sha256,
    product_snapshot_hash_document,
)
from .gateway import CatalogPortfolioGateway, fetch_verified_product_snapshot
from .live_readiness_documents import (
    build_live_assessment_document,
    build_live_gate_document,
    build_live_portfolio_snapshot_document,
    build_live_readiness_scope_document,
)
from .models import (
    MAX_CATALOG_HASH_CANONICAL_BYTES,
    AuthorizationEffect,
    CatalogLinkStatus,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    LivePortfolioSnapshot,
    LivePortfolioSnapshotItem,
    LiveProductPromotionAssessment,
    LiveProductPromotionGateResult,
    LiveProductSnapshot,
    LiveReadinessRun,
    LiveReadinessRunStatus,
    PortfolioReadModel,
)
from .readiness import (
    PromotionReadinessStatus,
    ReadinessContext,
    ReadinessDecision,
    ReadinessRuleBundle,
    evaluate_full_readiness,
    evaluate_index_readiness,
)
from .services import poll_catalog_product_events, reconcile_catalog_portfolio

READINESS_SCOPE_SCHEMA = "live-readiness-scope-v1"
READINESS_RESERVATION_SCHEMA = "live-readiness-reservation-v1"
READINESS_RULE_BUNDLE = ReadinessRuleBundle.STRICT_V2
CATALOG_POLL_LEASE = timedelta(minutes=5)
RESERVATION_TTL = timedelta(minutes=5)
ALLOWED_ROLES = frozenset({OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR})
APPLICATION_EVALUATION_TRANSACTION_SENTINEL = 1


class LiveReadinessMaterializationError(RuntimeError):
    error_code = "LIVE_READINESS_MATERIALIZATION_ERROR"


class LiveReadinessPermissionDenied(LiveReadinessMaterializationError):
    error_code = "LIVE_READINESS_OPERATOR_REQUIRED"


class LiveReadinessIdempotencyConflict(LiveReadinessMaterializationError):
    error_code = "LIVE_READINESS_IDEMPOTENCY_CONFLICT"


class LiveReadinessInProgress(LiveReadinessMaterializationError):
    error_code = "LIVE_READINESS_IN_PROGRESS"

    def __init__(self, run_id: UUID) -> None:
        self.run_id = run_id
        super().__init__(f"Readiness materialization {run_id} is already running")


class LiveReadinessCatalogNotReady(LiveReadinessMaterializationError):
    error_code = "LIVE_READINESS_CATALOG_NOT_READY"


class LiveReadinessStale(LiveReadinessMaterializationError):
    error_code = "LIVE_READINESS_RESERVATION_STALE"


class LiveReadinessIntegrityError(LiveReadinessMaterializationError):
    error_code = "LIVE_READINESS_LEDGER_INTEGRITY_ERROR"


@dataclass(frozen=True, slots=True)
class LiveReadinessMaterializationResult:
    run_id: UUID
    portfolio_snapshot_id: UUID
    assessment_ids: tuple[UUID, ...]
    status_counts: dict[str, int]
    product_count: int
    full_snapshot_count: int
    gate_result_count: int
    created: bool
    assessment_kind: str = "PRE_MANDATE"
    authorization_effect: str = AuthorizationEffect.NONE
    eligible_for_live_study: bool = False


@dataclass(frozen=True, slots=True)
class _RunLease:
    run_id: UUID
    generation: int
    completed_replay: bool


@dataclass(frozen=True, slots=True)
class _ReservedPortfolio:
    run_id: UUID
    generation: int
    catalog_organization_id: str
    products: tuple[CatalogPortfolioProductV1, ...]
    index_decisions: tuple[ReadinessDecision, ...]
    reservation_hash: str


def _fail_catalog(message: str) -> NoReturn:
    raise LiveReadinessCatalogNotReady(message)


def _database_now() -> datetime:
    """Use the database clock for every lease and readiness evaluation."""

    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT clock_timestamp()")
        elif connection.vendor == "sqlite":
            cursor.execute("SELECT STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'now')")
        else:
            cursor.execute("SELECT CURRENT_TIMESTAMP")
        value = cursor.fetchone()[0]
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = parse_datetime(str(value))
    if parsed is None:
        raise LiveReadinessCatalogNotReady("Database returned an invalid current timestamp")
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _canonical_ids(values: Sequence[UUID | str]) -> list[str]:
    try:
        normalized = sorted(str(UUID(str(value))) for value in values)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("product_ids must contain UUID values") from exc
    if not 1 <= len(normalized) <= 50:
        raise ValueError("product_ids must select between 1 and 50 products")
    if len(normalized) != len(set(normalized)):
        raise ValueError("product_ids must be unique")
    return normalized


def _canonical_regions(values: Sequence[str]) -> list[str]:
    if not values or any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError("allowed_regions must contain non-empty strings")
    normalized = sorted({value.strip() for value in values})
    if len(normalized) != len(values):
        raise ValueError("allowed_regions must be unique")
    return normalized


def _scope_document(*, product_ids: list[str], allowed_regions: list[str]) -> dict[str, Any]:
    return build_live_readiness_scope_document(
        requested_product_ids=product_ids,
        allowed_regions=allowed_regions,
    )


def _request_document(*, scope_document: dict[str, Any]) -> dict[str, Any]:
    return {
        "operation": "portfolio.materialize-live-readiness.v1",
        "scope": scope_document,
        "rule_bundle": READINESS_RULE_BUNDLE.value,
    }


def _require_operator(*, organization: Organization, actor) -> None:
    if actor is None or not getattr(actor, "is_authenticated", False):
        raise LiveReadinessPermissionDenied("An authenticated Growth operator is required")
    membership = (
        Membership.objects.select_related("organization")
        .filter(
            organization_id=organization.id,
            user_id=actor.id,
            is_active=True,
            role__in=ALLOWED_ROLES,
        )
        .first()
    )
    if membership is None:
        raise LiveReadinessPermissionDenied("Actor is not an active Admin or Operator")
    if (
        membership.organization.status != OrganizationStatus.ACTIVE
        or membership.organization.type != OrganizationType.SUPPLIER
    ):
        raise LiveReadinessPermissionDenied("Readiness requires an active supplier organization")


def _require_completion_authorization(
    *,
    run: LiveReadinessRun,
    actor_id: int | UUID | str,
) -> None:
    """Revalidate current authority at the publication linearization point.

    A lease acquired while the requester was authorized is not authority to publish
    after a mid-flight membership revocation or supplier suspension.  Read current
    rows inside the final transaction rather than trusting the caller's cached
    Organization/User objects.
    """

    if str(run.requested_by_id) != str(actor_id):
        raise LiveReadinessPermissionDenied("Readiness completion actor changed")
    # Completion extends the shared lock order with authorization rows:
    # Catalog link -> sync state -> projections -> run -> organization -> membership.
    # Holding both rows through commit makes revoke/suspend and completion serialize.
    organization = Organization.objects.select_for_update().filter(id=run.organization_id).first()
    if (
        organization is None
        or organization.status != OrganizationStatus.ACTIVE
        or organization.type != OrganizationType.SUPPLIER
    ):
        raise LiveReadinessPermissionDenied(
            "Readiness completion requires an active supplier organization"
        )
    membership = (
        Membership.objects.select_for_update()
        .filter(
            organization_id=run.organization_id,
            user_id=run.requested_by_id,
        )
        .first()
    )
    if membership is None or not membership.is_active or membership.role not in ALLOWED_ROLES:
        raise LiveReadinessPermissionDenied(
            "Readiness completion requires a current Admin or Operator"
        )


@transaction.atomic
def _begin_run(
    *,
    organization: Organization,
    actor,
    idempotency_key: str,
    product_ids: list[str],
    allowed_regions: list[str],
) -> _RunLease:
    _require_operator(organization=organization, actor=actor)
    link = (
        CatalogOrganizationLink.objects.select_for_update()
        .filter(
            organization_id=organization.id,
            status=CatalogLinkStatus.ACTIVE,
            contract_version="1.0",
        )
        .first()
    )
    if link is None:
        _fail_catalog("Organization has no active Catalog 1.0 link")

    scope_document = _scope_document(
        product_ids=product_ids,
        allowed_regions=allowed_regions,
    )
    request_hash = canonical_sha256(_request_document(scope_document=scope_document))
    run = (
        LiveReadinessRun.objects.select_for_update()
        .filter(organization_id=organization.id, idempotency_key=idempotency_key)
        .first()
    )
    if run is not None:
        if run.request_hash != request_hash:
            raise LiveReadinessIdempotencyConflict(
                "Idempotency-Key is already bound to a different readiness request"
            )
        if run.status == LiveReadinessRunStatus.COMPLETED:
            return _RunLease(
                run_id=run.id,
                generation=run.attempt_generation,
                completed_replay=True,
            )
        if run.status == LiveReadinessRunStatus.RUNNING:
            raise LiveReadinessInProgress(run.id)
        run.attempt_generation += 1
        run.status = LiveReadinessRunStatus.RUNNING
        run.reservation_document = {}
        run.reservation_hash = ""
        run.reservation_expires_at = None
        run.catalog_cursor = ""
        run.completed_event_cursor = 0
        run.observed_high_water_cursor = 0
        run.evaluated_at = None
        run.evaluation_transaction_id = None
        run.result_counts = {}
        run.last_error_code = ""
        run.completed_at = None
        run.started_at = _database_now()
        run.save()
        return _RunLease(
            run_id=run.id,
            generation=run.attempt_generation,
            completed_replay=False,
        )

    now = _database_now()
    run = LiveReadinessRun(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        authorization_effect=AuthorizationEffect.NONE,
        catalog_organization_link=link,
        requested_by=actor,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        requested_product_ids=product_ids,
        allowed_regions=allowed_regions,
        scope_document=scope_document,
        scope_hash=canonical_sha256(scope_document),
        rule_bundle_version=READINESS_RULE_BUNDLE.value,
        eligible_for_live_study=False,
        provider_access_allowed=False,
        customer_side_effects_allowed=False,
        source_fetch_allowed=False,
        delivery_limit=0,
        budget_limit=0,
        status=LiveReadinessRunStatus.RUNNING,
        attempt_generation=1,
        started_at=now,
    )
    run.save()
    return _RunLease(run_id=run.id, generation=1, completed_replay=False)


def _index_contract(row: PortfolioReadModel) -> CatalogPortfolioProductV1:
    return CatalogPortfolioProductV1.model_validate(
        {
            "product_id": str(row.catalog_product_id),
            "snapshot_id": str(row.catalog_snapshot_id),
            "snapshot_version": row.catalog_snapshot_version,
            "sequence": row.sequence,
            "name": row.product_name,
            "model_number": row.model_number,
            "category": row.category,
            "status": row.publication_status,
            "claim_summary": row.claim_summary,
            "commercial_summary": row.commercial_summary,
            "capacity_status": row.capacity_status,
            "certification_summary": row.certification_summary,
            "asset_summary": row.asset_summary,
            "content_hash": row.content_hash,
            "updated_at": row.catalog_updated_at.isoformat().replace("+00:00", "Z"),
        }
    )


def _validate_sync_fence(
    *,
    link: CatalogOrganizationLink,
    state: CatalogPortfolioSyncState,
    rows: Sequence[PortfolioReadModel],
    now: datetime,
) -> None:
    if (
        link.status != CatalogLinkStatus.ACTIVE
        or link.contract_version != "1.0"
        or state.catalog_organization_link_id != link.id
        or state.organization_id != link.organization_id
    ):
        _fail_catalog("Catalog link or sync-state scope changed")
    if (
        state.status != CatalogSyncStatus.IDLE
        or bool(state.last_error_code)
        or state.last_synced_at is None
        or state.last_reconciled_at is None
        or not state.portfolio_cursor
    ):
        _fail_catalog("Catalog projection is not fully reconciled")
    if state.last_event_cursor != state.observed_high_water_cursor:
        _fail_catalog("Catalog event feed has not been drained to its high-water mark")
    if (
        state.last_polled_at is None
        or state.last_polled_at > now
        or state.last_polled_at < now - CATALOG_POLL_LEASE
    ):
        _fail_catalog("Catalog event-poll lease is missing, future-dated, or stale")
    if PortfolioReadModel.objects.filter(
        organization_id=link.organization_id,
        reconcile_required=True,
    ).exists():
        _fail_catalog("Catalog contains unresolved projection reconciliation work")
    if any(
        row.organization_id != link.organization_id
        or row.catalog_organization_link_id != link.id
        or row.reconcile_required
        for row in rows
    ):
        _fail_catalog("Selected product projection has invalid Catalog lineage")


def _locked_catalog_graph(
    *, run_id: UUID, generation: int
) -> tuple[
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    list[PortfolioReadModel],
    LiveReadinessRun,
    datetime,
]:
    # Shared lock order: Catalog link -> sync state -> projections (UUID order) -> run.
    run_scope = LiveReadinessRun.objects.only(
        "id", "organization_id", "catalog_organization_link_id", "requested_product_ids"
    ).get(id=run_id)
    link = CatalogOrganizationLink.objects.select_for_update().get(
        id=run_scope.catalog_organization_link_id
    )
    state = CatalogPortfolioSyncState.objects.select_for_update().get(
        organization_id=run_scope.organization_id,
        catalog_organization_link_id=link.id,
    )
    rows = list(
        PortfolioReadModel.objects.select_for_update()
        .filter(
            organization_id=run_scope.organization_id,
            catalog_product_id__in=run_scope.requested_product_ids,
        )
        .order_by("catalog_product_id")
    )
    run = LiveReadinessRun.objects.select_for_update().get(id=run_id)
    if run.attempt_generation != generation or run.status != LiveReadinessRunStatus.RUNNING:
        raise LiveReadinessStale("Readiness attempt generation is no longer current")
    if len(rows) != len(run.requested_product_ids) or {
        str(row.catalog_product_id) for row in rows
    } != set(run.requested_product_ids):
        _fail_catalog("One or more requested Catalog products are absent from the projection")
    now = _database_now()
    _validate_sync_fence(link=link, state=state, rows=rows, now=now)
    return link, state, rows, run, now


@transaction.atomic
def _reserve_current_portfolio(
    *,
    run_id: UUID,
    generation: int,
    predecessor_reservation_hash: str = "",
) -> _ReservedPortfolio:
    link, state, rows, run, now = _locked_catalog_graph(
        run_id=run_id,
        generation=generation,
    )
    if predecessor_reservation_hash:
        if (
            run.reservation_hash != predecessor_reservation_hash
            or canonical_sha256(run.reservation_document) != predecessor_reservation_hash
        ):
            raise LiveReadinessStale("Fetch reservation changed before the second event drain")
        predecessor = run.reservation_document
        unchanged_fence = {
            "portfolio_cursor": state.portfolio_cursor,
            "last_event_cursor": state.last_event_cursor,
            "observed_high_water_cursor": state.observed_high_water_cursor,
        }
        if any(predecessor.get(key) != value for key, value in unchanged_fence.items()):
            raise LiveReadinessStale("Catalog advanced while full snapshots were being fetched")
        current_products = [
            {
                "projection_row_id": str(row.id),
                "catalog_product_id": str(row.catalog_product_id),
                "catalog_snapshot_id": str(row.catalog_snapshot_id),
                "catalog_snapshot_version": row.catalog_snapshot_version,
                "sequence": row.sequence,
                "index_content_hash": row.content_hash,
            }
            for row in rows
        ]
        if predecessor.get("products") != current_products:
            raise LiveReadinessStale("Catalog product identity changed during full-snapshot fetch")
    products = tuple(_index_contract(row) for row in rows)
    context = ReadinessContext(
        allowed_regions=frozenset(run.allowed_regions),
        rule_bundle=READINESS_RULE_BUNDLE,
        evaluated_at=now,
    )
    decisions = tuple(evaluate_index_readiness(product, context=context) for product in products)
    expires_at = now + RESERVATION_TTL
    reservation_document = {
        "schema": READINESS_RESERVATION_SCHEMA,
        "run_id": str(run.id),
        "organization_id": str(run.organization_id),
        "catalog_organization_link_id": str(link.id),
        "catalog_organization_id": str(link.catalog_organization_id),
        "sync_state_id": str(state.id),
        "portfolio_cursor": state.portfolio_cursor,
        "last_event_cursor": state.last_event_cursor,
        "observed_high_water_cursor": state.observed_high_water_cursor,
        "poll_generation": state.poll_generation,
        "last_polled_at": state.last_polled_at.isoformat(),
        "reserved_at": now.isoformat(),
        "reservation_expires_at": expires_at.isoformat(),
        "scope_hash": run.scope_hash,
        "rule_bundle": READINESS_RULE_BUNDLE.value,
        "products": [
            {
                "projection_row_id": str(row.id),
                "catalog_product_id": str(row.catalog_product_id),
                "catalog_snapshot_id": str(row.catalog_snapshot_id),
                "catalog_snapshot_version": row.catalog_snapshot_version,
                "sequence": row.sequence,
                "index_content_hash": row.content_hash,
            }
            for row in rows
        ],
        "authorization_effect": AuthorizationEffect.NONE,
        "eligible_for_live_study": False,
    }
    run.reservation_document = reservation_document
    run.reservation_hash = canonical_sha256(reservation_document)
    run.reservation_expires_at = expires_at
    run.save()
    return _ReservedPortfolio(
        run_id=run.id,
        generation=generation,
        catalog_organization_id=str(link.catalog_organization_id),
        products=products,
        index_decisions=decisions,
        reservation_hash=run.reservation_hash,
    )


def _terminal_gates(decision: ReadinessDecision):
    if decision.stage.value == "INDEX" and decision.status == PromotionReadinessStatus.NOT_READY:
        return tuple(gate for gate in decision.gates if gate.outcome.value == "FAIL")
    return decision.gates


def _unique_reasons(decision: ReadinessDecision) -> list[str]:
    return list(
        dict.fromkeys(code for gate in _terminal_gates(decision) for code in gate.reason_codes)
    )


def _assert_reservation_current(
    *,
    run: LiveReadinessRun,
    link: CatalogOrganizationLink,
    state: CatalogPortfolioSyncState,
    rows: Sequence[PortfolioReadModel],
    now: datetime,
    expected_reservation_hash: str,
) -> None:
    if (
        not run.reservation_document
        or run.reservation_hash != expected_reservation_hash
        or canonical_sha256(run.reservation_document) != expected_reservation_hash
        or run.reservation_expires_at is None
        or run.reservation_expires_at <= now
    ):
        raise LiveReadinessStale("Readiness reservation is absent, changed, or expired")
    reservation = run.reservation_document
    expected_scalars = {
        "catalog_organization_link_id": str(link.id),
        "sync_state_id": str(state.id),
        "portfolio_cursor": state.portfolio_cursor,
        "last_event_cursor": state.last_event_cursor,
        "observed_high_water_cursor": state.observed_high_water_cursor,
        "poll_generation": state.poll_generation,
        "scope_hash": run.scope_hash,
        "rule_bundle": READINESS_RULE_BUNDLE.value,
        "authorization_effect": AuthorizationEffect.NONE,
        "eligible_for_live_study": False,
    }
    if any(reservation.get(key) != value for key, value in expected_scalars.items()):
        raise LiveReadinessStale("Catalog sync fence changed after snapshot reservation")
    expected_products = [
        {
            "projection_row_id": str(row.id),
            "catalog_product_id": str(row.catalog_product_id),
            "catalog_snapshot_id": str(row.catalog_snapshot_id),
            "catalog_snapshot_version": row.catalog_snapshot_version,
            "sequence": row.sequence,
            "index_content_hash": row.content_hash,
        }
        for row in rows
    ]
    if reservation.get("products") != expected_products:
        raise LiveReadinessStale("Catalog product identity changed while fetching snapshots")


def _freeze_run_evaluated_at(run: LiveReadinessRun) -> datetime:
    """Freeze one DB-issued evaluation instant inside the final transaction.

    PostgreSQL's BEFORE trigger replaces the provisional value with
    ``clock_timestamp()``.  SQLite service tests retain the value sampled from its
    own database clock.  Refreshing is mandatory before any decision or canonical
    document is produced.
    """

    if run.evaluated_at is not None:
        raise LiveReadinessStale("Readiness evaluation time is already frozen")
    provisional_database_time = _database_now()
    if (
        not run.reservation_document
        or run.reservation_expires_at is None
        or run.reservation_expires_at <= provisional_database_time
    ):
        raise LiveReadinessStale("Readiness reservation expired before evaluation freeze")
    run.evaluated_at = provisional_database_time
    run.evaluation_transaction_id = APPLICATION_EVALUATION_TRANSACTION_SENTINEL
    run.save(
        update_fields=[
            "evaluated_at",
            "evaluation_transaction_id",
            "updated_at",
        ]
    )
    run.refresh_from_db(fields=["evaluated_at", "evaluation_transaction_id"])
    if run.evaluated_at is None or run.evaluation_transaction_id is None:
        raise LiveReadinessIntegrityError("Database did not freeze readiness evaluation time")
    return run.evaluated_at


def _persist_product_snapshot(
    *,
    organization: Organization,
    run: LiveReadinessRun,
    portfolio_snapshot: LivePortfolioSnapshot,
    item: LivePortfolioSnapshotItem,
    document: CatalogProductSnapshotV1,
) -> LiveProductSnapshot:
    payload = document.model_dump(mode="json")
    catalog_hash_canonical_json = canonical_json_bytes(
        product_snapshot_hash_document(document)
    ).decode("utf-8")
    if len(catalog_hash_canonical_json.encode("utf-8")) > MAX_CATALOG_HASH_CANONICAL_BYTES:
        raise LiveReadinessCatalogNotReady(
            "Catalog ProductSnapshot canonical hash document exceeds the readiness limit"
        )
    catalog_created_at = parse_datetime(document.created_at)
    if catalog_created_at is None:
        raise LiveReadinessCatalogNotReady("Catalog ProductSnapshot created_at is invalid")
    snapshot = LiveProductSnapshot(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=run.correlation_id,
        authorization_effect=AuthorizationEffect.NONE,
        portfolio_snapshot=portfolio_snapshot,
        portfolio_snapshot_item=item,
        catalog_product_id=UUID(document.catalog_product_id),
        catalog_snapshot_id=UUID(document.snapshot_id),
        catalog_snapshot_version=document.snapshot_version,
        sequence=document.sequence,
        contract_version=document.contract_version,
        publication_status=document.publication_status.value,
        product_name=document.product_name,
        model_number=document.model_number,
        category=document.category,
        facts=payload["facts"],
        approved_claims=payload["approved_claims"],
        applications=payload["applications"],
        technical_constraints=payload["technical_constraints"],
        commercial_constraints=payload["commercial_constraints"],
        capacity_snapshot=payload["capacity_snapshot"],
        certification_snapshot=payload["certification_snapshot"],
        asset_summary=payload["asset_summary"],
        cta_capabilities=payload["cta_capabilities"],
        evidence_refs=payload["evidence_refs"],
        catalog_source_document=payload,
        catalog_hash_canonical_json=catalog_hash_canonical_json,
        catalog_content_hash=document.content_hash,
        content_hash=document.content_hash,
        catalog_created_at=catalog_created_at,
    )
    snapshot.save()
    return snapshot


@transaction.atomic
def _finalize_materialization(
    *,
    organization_id: UUID,
    actor_id: int | UUID | str,
    request_id: str,
    reserved: _ReservedPortfolio,
    fetched_snapshots: dict[str, CatalogProductSnapshotV1],
) -> LiveReadinessMaterializationResult:
    link, state, rows, run, reservation_checked_at = _locked_catalog_graph(
        run_id=reserved.run_id,
        generation=reserved.generation,
    )
    _assert_reservation_current(
        run=run,
        link=link,
        state=state,
        rows=rows,
        now=reservation_checked_at,
        expected_reservation_hash=reserved.reservation_hash,
    )
    if run.organization_id != organization_id:
        raise LiveReadinessPermissionDenied("Readiness run organization changed")
    _require_completion_authorization(run=run, actor_id=actor_id)
    evaluated_at = _freeze_run_evaluated_at(run)

    row_by_product = {str(row.catalog_product_id): row for row in rows}
    products = tuple(_index_contract(row) for row in rows)
    context = ReadinessContext(
        allowed_regions=frozenset(run.allowed_regions),
        rule_bundle=READINESS_RULE_BUNDLE,
        evaluated_at=evaluated_at,
    )
    decisions: dict[str, ReadinessDecision] = {}
    for product in products:
        index_decision = evaluate_index_readiness(product, context=context)
        if index_decision.requires_full_snapshot:
            document = fetched_snapshots.get(product.product_id)
            if document is None:
                raise LiveReadinessStale("A required full ProductSnapshot was not fetched")
            if (
                document.snapshot_id != product.snapshot_id
                or document.snapshot_version != product.snapshot_version
                or document.sequence != product.sequence
                or document.content_hash != product.content_hash
            ):
                raise LiveReadinessStale("Fetched ProductSnapshot no longer matches the index")
            decisions[product.product_id] = evaluate_full_readiness(document, context=context)
        else:
            decisions[product.product_id] = index_decision

    product_index = [product.model_dump(mode="json") for product in products]
    portfolio_document = build_live_portfolio_snapshot_document(
        readiness_run_id=str(run.id),
        organization_id=str(run.organization_id),
        catalog_organization_link_id=str(link.id),
        catalog_cursor=state.portfolio_cursor,
        completed_event_cursor=state.last_event_cursor,
        observed_high_water_cursor=state.observed_high_water_cursor,
        scope_hash=run.scope_hash,
        reservation_hash=run.reservation_hash,
        evaluated_at=evaluated_at.isoformat(),
        product_index=product_index,
    )
    portfolio_snapshot = LivePortfolioSnapshot(
        organization_id=run.organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=run.correlation_id,
        authorization_effect=AuthorizationEffect.NONE,
        readiness_run=run,
        catalog_organization_link=link,
        catalog_cursor=state.portfolio_cursor,
        completed_event_cursor=state.last_event_cursor,
        observed_high_water_cursor=state.observed_high_water_cursor,
        product_index=product_index,
        indexed_product_count=len(products),
        evaluated_at=evaluated_at,
        canonical_document=portfolio_document,
        content_hash=canonical_sha256(portfolio_document),
        source_versions={
            "catalog_contract": link.contract_version,
            "readiness_rule_bundle": READINESS_RULE_BUNDLE.value,
            "scope_schema": READINESS_SCOPE_SCHEMA,
            "reservation_schema": READINESS_RESERVATION_SCHEMA,
        },
    )
    portfolio_snapshot.save()

    items: dict[str, LivePortfolioSnapshotItem] = {}
    for ordinal, product in enumerate(products, start=1):
        row = row_by_product[product.product_id]
        item = LivePortfolioSnapshotItem(
            organization_id=run.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=run.correlation_id,
            authorization_effect=AuthorizationEffect.NONE,
            portfolio_snapshot=portfolio_snapshot,
            source_read_model=row,
            ordinal=ordinal,
            catalog_product_id=row.catalog_product_id,
            catalog_snapshot_id=row.catalog_snapshot_id,
            catalog_snapshot_version=row.catalog_snapshot_version,
            sequence=row.sequence,
            product_name=row.product_name,
            model_number=row.model_number,
            category=row.category,
            publication_status=row.publication_status,
            claim_summary=row.claim_summary,
            commercial_summary=row.commercial_summary,
            capacity_status=row.capacity_status,
            certification_summary=row.certification_summary,
            asset_summary=row.asset_summary,
            index_content_hash=row.content_hash,
        )
        item.save()
        items[product.product_id] = item

    assessments: list[LiveProductPromotionAssessment] = []
    gate_count = 0
    full_snapshot_count = 0
    for product in products:
        document = fetched_snapshots.get(product.product_id)
        full_snapshot = None
        if document is not None:
            full_snapshot = _persist_product_snapshot(
                organization=run.organization,
                run=run,
                portfolio_snapshot=portfolio_snapshot,
                item=items[product.product_id],
                document=document,
            )
            full_snapshot_count += 1
        decision = decisions[product.product_id]
        evidence_refs = list(full_snapshot.evidence_refs) if full_snapshot else []
        gates: list[LiveProductPromotionGateResult] = []
        for ordinal, gate in enumerate(_terminal_gates(decision), start=1):
            gate_document = build_live_gate_document(
                run_id=str(run.id),
                portfolio_snapshot_hash=portfolio_snapshot.content_hash,
                scope_hash=run.scope_hash,
                catalog_product_id=product.product_id,
                catalog_snapshot_id=product.snapshot_id,
                catalog_snapshot_version=product.snapshot_version,
                index_content_hash=product.content_hash,
                product_snapshot_hash=(
                    full_snapshot.content_hash if full_snapshot is not None else None
                ),
                assessment_version=1,
                ordinal=ordinal,
                stage=decision.stage.value,
                gate_code=gate.gate_code,
                outcome=gate.outcome.value,
                reason_codes=gate.reason_codes,
                evaluated_at=evaluated_at.isoformat(),
            )
            result = LiveProductPromotionGateResult(
                organization_id=run.organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                correlation_id=run.correlation_id,
                authorization_effect=AuthorizationEffect.NONE,
                readiness_run=run,
                portfolio_snapshot=portfolio_snapshot,
                catalog_product_id=UUID(product.product_id),
                catalog_snapshot_id=UUID(product.snapshot_id),
                catalog_snapshot_version=product.snapshot_version,
                index_content_hash=product.content_hash,
                product_snapshot=full_snapshot,
                assessment_version=1,
                ordinal=ordinal,
                stage=decision.stage.value,
                gate_code=gate.gate_code,
                outcome=gate.outcome.value,
                reason_codes=list(gate.reason_codes),
                evidence_refs=evidence_refs,
                rule_bundle_version=READINESS_RULE_BUNDLE.value,
                evaluated_at=evaluated_at,
                canonical_document=gate_document,
                content_hash=canonical_sha256(gate_document),
            )
            result.save()
            gates.append(result)
        assessment_document = build_live_assessment_document(
            run_id=str(run.id),
            portfolio_snapshot_hash=portfolio_snapshot.content_hash,
            scope_hash=run.scope_hash,
            catalog_product_id=product.product_id,
            catalog_snapshot_id=product.snapshot_id,
            catalog_snapshot_version=product.snapshot_version,
            index_content_hash=product.content_hash,
            product_snapshot_hash=(
                full_snapshot.content_hash if full_snapshot is not None else None
            ),
            assessment_version=1,
            gate_hashes=[gate.content_hash for gate in gates],
            status=decision.status.value,
            reason_codes=_unique_reasons(decision),
            evaluated_at=evaluated_at.isoformat(),
        )
        assessment = LiveProductPromotionAssessment(
            organization_id=run.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=run.correlation_id,
            authorization_effect=AuthorizationEffect.NONE,
            readiness_run=run,
            portfolio_snapshot=portfolio_snapshot,
            catalog_product_id=UUID(product.product_id),
            catalog_snapshot_id=UUID(product.snapshot_id),
            catalog_snapshot_version=product.snapshot_version,
            index_content_hash=product.content_hash,
            product_snapshot=full_snapshot,
            assessment_version=1,
            gate_result_ids=[str(gate.id) for gate in gates],
            status=decision.status.value,
            reason_codes=_unique_reasons(decision),
            evidence_refs=evidence_refs,
            rule_bundle_version=READINESS_RULE_BUNDLE.value,
            evaluated_at=evaluated_at,
            eligible_for_live_study=False,
            canonical_document=assessment_document,
            content_hash=canonical_sha256(assessment_document),
        )
        assessment.save()
        assessments.append(assessment)
        gate_count += len(gates)

    status_counts = Counter(assessment.status for assessment in assessments)
    run.catalog_cursor = state.portfolio_cursor
    run.completed_event_cursor = state.last_event_cursor
    run.observed_high_water_cursor = state.observed_high_water_cursor
    run.evaluated_at = evaluated_at
    run.result_counts = {
        "products": len(products),
        "full_snapshots": full_snapshot_count,
        "gates": gate_count,
        "assessments": len(assessments),
        "by_status": dict(status_counts),
    }
    run.last_error_code = ""
    run.status = LiveReadinessRunStatus.COMPLETED
    run.completed_at = evaluated_at
    run.save()
    AuditEvent.objects.create(
        organization_id=run.organization_id,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor_id),
        action="portfolio.live_readiness_materialized",
        entity_type="LiveReadinessRun",
        entity_id=run.id,
        before=None,
        after={
            "assessment_kind": "PRE_MANDATE",
            "authorization_effect": AuthorizationEffect.NONE,
            "eligible_for_live_study": False,
            "rule_bundle": READINESS_RULE_BUNDLE.value,
            "portfolio_snapshot_id": str(portfolio_snapshot.id),
            "portfolio_snapshot_hash": portfolio_snapshot.content_hash,
            "evaluation_transaction_fenced": run.evaluation_transaction_id is not None,
            "result_counts": run.result_counts,
        },
        request_id=request_id,
    )
    return LiveReadinessMaterializationResult(
        run_id=run.id,
        portfolio_snapshot_id=portfolio_snapshot.id,
        assessment_ids=tuple(assessment.id for assessment in assessments),
        status_counts=dict(status_counts),
        product_count=len(products),
        full_snapshot_count=full_snapshot_count,
        gate_result_count=gate_count,
        created=True,
    )


@transaction.atomic
def _mark_terminal_failure(
    *,
    run_id: UUID,
    generation: int,
    actor_id: int | UUID | str,
    request_id: str,
    error_code: str,
    stale: bool,
) -> None:
    scope = LiveReadinessRun.objects.only(
        "catalog_organization_link_id",
        "organization_id",
        "requested_product_ids",
    ).get(id=run_id)
    # Keep the shared ordering even for terminal telemetry updates.
    CatalogOrganizationLink.objects.select_for_update().get(id=scope.catalog_organization_link_id)
    CatalogPortfolioSyncState.objects.select_for_update().filter(
        organization_id=scope.organization_id,
        catalog_organization_link_id=scope.catalog_organization_link_id,
    ).first()
    list(
        PortfolioReadModel.objects.select_for_update()
        .filter(
            organization_id=scope.organization_id,
            catalog_product_id__in=scope.requested_product_ids,
        )
        .order_by("catalog_product_id")
        .values_list("id", flat=True)
    )
    run = LiveReadinessRun.objects.select_for_update().get(id=run_id)
    if run.attempt_generation != generation or run.status == LiveReadinessRunStatus.COMPLETED:
        return
    run.status = LiveReadinessRunStatus.STALE if stale else LiveReadinessRunStatus.FAILED
    run.last_error_code = error_code[:120]
    run.completed_at = None
    run.save()
    AuditEvent.objects.create(
        organization_id=run.organization_id,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor_id),
        action="portfolio.live_readiness_failed",
        entity_type="LiveReadinessRun",
        entity_id=run.id,
        before=None,
        after={
            "assessment_kind": "PRE_MANDATE",
            "authorization_effect": AuthorizationEffect.NONE,
            "eligible_for_live_study": False,
            "error_code": error_code[:120],
            "stale": stale,
        },
        request_id=request_id,
    )


def _completed_result(run_id: UUID) -> LiveReadinessMaterializationResult:
    run = LiveReadinessRun.objects.get(id=run_id, status=LiveReadinessRunStatus.COMPLETED)
    snapshot = run.portfolio_snapshot
    assessments = list(run.assessments.order_by("catalog_product_id"))
    # An idempotent replay is also an integrity read, not blind trust in historical
    # hashes.  Re-run every model-level canonical/lineage invariant before returning.
    try:
        run.full_clean()
        snapshot.full_clean()
        for item in snapshot.items.order_by("ordinal"):
            item.full_clean()
        for product_snapshot in snapshot.product_snapshots.order_by("catalog_product_id"):
            product_snapshot.full_clean()
        for gate in run.gate_results.order_by("catalog_product_id", "ordinal"):
            gate.full_clean()
        for assessment in assessments:
            assessment.full_clean()
    except ValidationError as exc:
        raise LiveReadinessIntegrityError(
            "Persisted readiness ledger failed canonical replay validation"
        ) from exc
    return LiveReadinessMaterializationResult(
        run_id=run.id,
        portfolio_snapshot_id=snapshot.id,
        assessment_ids=tuple(assessment.id for assessment in assessments),
        status_counts=dict(run.result_counts.get("by_status", {})),
        product_count=int(run.result_counts.get("products", len(assessments))),
        full_snapshot_count=int(run.result_counts.get("full_snapshots", 0)),
        gate_result_count=int(run.result_counts.get("gates", 0)),
        created=False,
    )


def _get_catalog_link_for_run(run_id: UUID) -> CatalogOrganizationLink:
    return CatalogOrganizationLink.objects.get(
        id=LiveReadinessRun.objects.values_list(
            "catalog_organization_link_id",
            flat=True,
        ).get(id=run_id)
    )


async def materialize_live_portfolio_readiness(
    *,
    organization: Organization,
    actor,
    idempotency_key: str,
    product_ids: Sequence[UUID | str],
    allowed_regions: Sequence[str],
    request_id: str,
    gateway: CatalogPortfolioGateway,
) -> LiveReadinessMaterializationResult:
    """Reconcile, drain, fetch, and atomically freeze 1-50 real product pre-assessments."""

    normalized_ids = _canonical_ids(product_ids)
    normalized_regions = _canonical_regions(allowed_regions)
    lease = await sync_to_async(_begin_run, thread_sensitive=True)(
        organization=organization,
        actor=actor,
        idempotency_key=idempotency_key,
        product_ids=normalized_ids,
        allowed_regions=normalized_regions,
    )
    if lease.completed_replay:
        return await sync_to_async(_completed_result, thread_sensitive=True)(lease.run_id)

    try:
        link = await sync_to_async(_get_catalog_link_for_run, thread_sensitive=True)(lease.run_id)
        await reconcile_catalog_portfolio(
            catalog_organization_link=link,
            gateway=gateway,
        )
        await poll_catalog_product_events(
            catalog_organization_link=link,
            gateway=gateway,
            project_team_wake=False,
        )
        reserved = await sync_to_async(_reserve_current_portfolio, thread_sensitive=True)(
            run_id=lease.run_id,
            generation=lease.generation,
        )
        fetched: dict[str, CatalogProductSnapshotV1] = {}
        for product, decision in zip(
            reserved.products,
            reserved.index_decisions,
            strict=True,
        ):
            if not decision.requires_full_snapshot:
                continue
            document = await fetch_verified_product_snapshot(
                gateway,
                catalog_organization_id=reserved.catalog_organization_id,
                snapshot_id=product.snapshot_id,
                expected_content_hash=product.content_hash,
                expected_product_id=product.product_id,
            )
            if (
                document.snapshot_version != product.snapshot_version
                or document.sequence != product.sequence
            ):
                raise LiveReadinessStale(
                    "Catalog ProductSnapshot version or sequence changed during fetch"
                )
            fetched[product.product_id] = document
        # Close the HTTP-fetch TOCTOU window.  A second complete event drain occurs
        # outside any database transaction, then a fresh reservation is allowed only
        # when the portfolio cursor, event high-water and every selected identity are
        # unchanged.  The refreshed poll generation is subsequently frozen and
        # rechecked by the final transaction.
        await poll_catalog_product_events(
            catalog_organization_link=link,
            gateway=gateway,
            project_team_wake=False,
        )
        reserved = await sync_to_async(_reserve_current_portfolio, thread_sensitive=True)(
            run_id=lease.run_id,
            generation=lease.generation,
            predecessor_reservation_hash=reserved.reservation_hash,
        )
        return await sync_to_async(_finalize_materialization, thread_sensitive=True)(
            organization_id=organization.id,
            actor_id=actor.id,
            request_id=request_id,
            reserved=reserved,
            fetched_snapshots=fetched,
        )
    except Exception as exc:
        error_code = getattr(exc, "error_code", type(exc).__name__.upper())
        with suppress(Exception):
            await sync_to_async(_mark_terminal_failure, thread_sensitive=True)(
                run_id=lease.run_id,
                generation=lease.generation,
                actor_id=actor.id,
                request_id=request_id,
                error_code=error_code,
                stale=isinstance(exc, LiveReadinessStale),
            )
        raise


def get_live_readiness_run_for_operator(
    *,
    organization: Organization,
    actor,
    run_id: UUID | str,
) -> LiveReadinessRun:
    _require_operator(organization=organization, actor=actor)
    run = (
        LiveReadinessRun.objects.filter(organization_id=organization.id)
        .select_related("portfolio_snapshot")
        .prefetch_related("assessments", "gate_results")
        .get(id=run_id)
    )
    gates_by_id = {str(gate.id): gate for gate in run.gate_results.all()}
    for assessment in run.assessments.all():
        assessment.api_gate_results = tuple(
            gates_by_id[str(gate_id)]
            for gate_id in assessment.gate_result_ids
            if str(gate_id) in gates_by_id
        )
    return run
