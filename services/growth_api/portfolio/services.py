"""Deterministic Catalog portfolio projection services.

Catalog remains the source of truth.  These services consume only the versioned
gateway contracts and commit a Growth-side read model after the complete remote read
has passed validation.  No Catalog ORM or database is reachable from this module.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal, NoReturn
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from teams.models import ExecutionMode

from .contracts import (
    CONTRACT_VERSION_V1,
    CatalogPortfolioProductV1,
    CatalogProductEventV1,
    CatalogProductSnapshotV1,
    EpistemicType,
    canonical_sha256,
    validate_catalog_product_event,
)
from .gateway import (
    CatalogPortfolioConsistencyError,
    CatalogPortfolioGateway,
    CatalogPortfolioScopeMismatch,
    fetch_verified_product_snapshot,
    scan_catalog_portfolio,
)
from .models import (
    CatalogEventReceipt,
    CatalogEventReceiptStatus,
    CatalogLinkStatus,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogPublicationStatus,
    CatalogSyncStatus,
    PortfolioReadModel,
    ProductSnapshot,
)


class CatalogPortfolioSyncError(RuntimeError):
    """Base error for fail-closed projection updates."""


class CatalogOrganizationLinkUnavailable(CatalogPortfolioSyncError):
    pass


class CatalogProjectionConflict(CatalogPortfolioConsistencyError):
    pass


class CatalogEventSnapshotMismatch(CatalogPortfolioConsistencyError):
    pass


class CatalogEventConflict(CatalogPortfolioSyncError):
    pass


class CurrentProductSnapshotUnavailable(CatalogPortfolioSyncError):
    """A frozen product snapshot cannot safely drive a current external action."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


ReconcileStatus = Literal["IDLE", "RECONCILIATION_REQUIRED"]
EventOutcome = Literal["APPLIED", "DUPLICATE", "STALE", "GAP", "CONFLICT"]


@dataclass(frozen=True, slots=True)
class CatalogOrganizationScope:
    link_id: UUID
    organization_id: UUID
    catalog_organization_id: str
    contract_version: str


@dataclass(frozen=True, slots=True)
class PortfolioReconcileResult:
    organization_id: UUID
    catalog_organization_id: str
    portfolio_cursor: str
    indexed_product_count: int
    created_count: int
    updated_count: int
    unchanged_count: int
    marked_reconcile_required_count: int
    status: ReconcileStatus


@dataclass(frozen=True, slots=True)
class CatalogEventConsumeResult:
    event_id: str
    event_cursor: int
    product_id: str
    sequence: int
    outcome: EventOutcome
    duplicate: bool = False
    reconciliation_performed: bool = False
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogEventPollResult:
    organization_id: UUID
    started_after_cursor: int
    completed_cursor: int
    observed_high_water_cursor: int
    page_count: int
    event_count: int
    applied_count: int
    duplicate_count: int
    stale_count: int
    reconciliation_count: int


@dataclass(frozen=True, slots=True)
class CurrentProductSnapshotFence:
    """Catalog-currentness facts frozen into an external-action authorization fence."""

    enforced: bool
    reason_code: str
    catalog_product_id: str
    catalog_snapshot_id: str
    catalog_snapshot_version: int
    sequence: int
    content_hash: str
    publication_status: str
    guard_function_version: str = ""
    database_checked_at: str = ""
    catalog_link_row_id: str = ""
    sync_state_id: str = ""
    projection_row_id: str = ""
    last_event_cursor: int = 0
    observed_high_water_cursor: int = 0
    poll_generation: int = 0
    last_polled_at: str = ""
    capacity_valid_until: str = ""
    sync_last_synced_at: str = ""
    sync_last_reconciled_at: str = ""

    def as_fence_payload(self) -> dict[str, object]:
        return {
            "enforced": self.enforced,
            "reason_code": self.reason_code,
            "catalog_product_id": self.catalog_product_id,
            "catalog_snapshot_id": self.catalog_snapshot_id,
            "catalog_snapshot_version": self.catalog_snapshot_version,
            "sequence": self.sequence,
            "content_hash": self.content_hash,
            "publication_status": self.publication_status,
            "guard_function_version": self.guard_function_version,
            "database_checked_at": self.database_checked_at,
            "catalog_link_row_id": self.catalog_link_row_id,
            "sync_state_id": self.sync_state_id,
            "projection_row_id": self.projection_row_id,
            "last_event_cursor": self.last_event_cursor,
            "observed_high_water_cursor": self.observed_high_water_cursor,
            "poll_generation": self.poll_generation,
            "last_polled_at": self.last_polled_at,
            "capacity_valid_until": self.capacity_valid_until,
            "sync_last_synced_at": self.sync_last_synced_at,
            "sync_last_reconciled_at": self.sync_last_reconciled_at,
        }


def _current_snapshot_error(reason_code: str, message: str) -> NoReturn:
    raise CurrentProductSnapshotUnavailable(reason_code, message)


def _postgres_current_product_snapshot_fence(
    product_snapshot: ProductSnapshot,
    *,
    expected_link_id: UUID,
) -> CurrentProductSnapshotFence:
    if product_snapshot.pk is None:
        _current_snapshot_error(
            "LIVE_CURRENT_SNAPSHOT_REQUIRES_PERSISTED_PRODUCT_SNAPSHOT",
            "the frozen LIVE product snapshot must be persisted",
        )
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, true)",
                [str(product_snapshot.organization_id)],
            )
            cursor.execute(
                "SELECT public.growth_current_product_snapshot_guard(%s, %s, %s)",
                [
                    str(product_snapshot.pk),
                    str(product_snapshot.organization_id),
                    str(expected_link_id),
                ],
            )
            row = cursor.fetchone()
    except DatabaseError as error:
        cause = error.__cause__
        sqlstate = str(getattr(cause, "sqlstate", "") or getattr(cause, "pgcode", "") or "")
        reason_code = {
            "55P03": "CATALOG_CURRENT_SNAPSHOT_GUARD_LOCK_TIMEOUT",
            "57014": "CATALOG_CURRENT_SNAPSHOT_GUARD_STATEMENT_TIMEOUT",
        }.get(sqlstate, "CATALOG_CURRENT_SNAPSHOT_GUARD_DATABASE_ERROR")
        raise CurrentProductSnapshotUnavailable(
            reason_code,
            "the PostgreSQL current-snapshot guard could not complete safely",
        ) from error
    payload = row[0] if row else None
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            payload = None
    if not isinstance(payload, Mapping):
        _current_snapshot_error(
            "CATALOG_CURRENT_SNAPSHOT_GUARD_INVALID",
            "the PostgreSQL current-snapshot guard returned an invalid result",
        )
    reason_code = str(payload.get("reason_code", ""))
    if reason_code != "CATALOG_CURRENT_SNAPSHOT_CONFIRMED":
        _current_snapshot_error(
            reason_code or "CATALOG_CURRENT_SNAPSHOT_GUARD_INVALID",
            "the frozen LIVE product is not safe for a new external action",
        )
    try:
        return CurrentProductSnapshotFence(
            enforced=True,
            reason_code=reason_code,
            catalog_product_id=str(payload["catalog_product_id"]),
            catalog_snapshot_id=str(payload["catalog_snapshot_id"]),
            catalog_snapshot_version=int(payload["catalog_snapshot_version"]),
            sequence=int(payload["sequence"]),
            content_hash=str(payload["content_hash"]),
            publication_status=str(payload["publication_status"]),
            guard_function_version=str(payload["guard_function_version"]),
            database_checked_at=str(payload["database_checked_at"]),
            catalog_link_row_id=str(payload["catalog_link_row_id"]),
            sync_state_id=str(payload["sync_state_id"]),
            projection_row_id=str(payload["projection_row_id"]),
            last_event_cursor=int(payload["last_event_cursor"]),
            observed_high_water_cursor=int(payload["observed_high_water_cursor"]),
            poll_generation=int(payload["poll_generation"]),
            last_polled_at=str(payload["last_polled_at"]),
            capacity_valid_until=str(payload["capacity_valid_until"]),
            sync_last_synced_at=str(payload["sync_last_synced_at"]),
            sync_last_reconciled_at=str(payload["sync_last_reconciled_at"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise CurrentProductSnapshotUnavailable(
            "CATALOG_CURRENT_SNAPSHOT_GUARD_INVALID",
            "the PostgreSQL current-snapshot guard omitted required fence fields",
        ) from error


def require_current_product_snapshot(
    product_snapshot: ProductSnapshot,
    *,
    lock: bool = False,
) -> CurrentProductSnapshotFence:
    """Fail closed unless a non-simulated action still uses Catalog's current product.

    A frozen snapshot remains valid historical lineage, but it is not automatically safe
    for a new external action after Catalog publishes, pauses, archives, or revokes a newer
    version.  This guard compares the frozen Catalog identity against Growth's current
    verified projection and also requires a healthy, fully reconciled synchronization
    state.  Callers at a side-effect linearization point pass ``lock=True`` so an event or
    reconciliation cannot change those rows until the caller commits.

    Production-equivalent DRY_RUN scenarios intentionally retain their frozen manifest and
    optional simulation override.  They must never depend on a live Catalog projection at
    replay time, so that exact context is explicitly bypassed.
    """

    execution_mode = getattr(product_snapshot, "execution_mode", None)
    simulation = bool(getattr(product_snapshot, "simulation", False))
    if execution_mode == ExecutionMode.DRY_RUN and simulation:
        return CurrentProductSnapshotFence(
            enforced=False,
            reason_code="DRY_RUN_FROZEN_SNAPSHOT",
            catalog_product_id=str(product_snapshot.catalog_product_id),
            catalog_snapshot_id=str(product_snapshot.catalog_snapshot_id),
            catalog_snapshot_version=product_snapshot.catalog_snapshot_version,
            sequence=product_snapshot.sequence,
            content_hash=product_snapshot.catalog_content_hash,
            publication_status=product_snapshot.publication_status,
        )

    if lock and not transaction.get_connection().in_atomic_block:
        _current_snapshot_error(
            "CURRENT_PRODUCT_SNAPSHOT_GUARD_REQUIRES_TRANSACTION",
            "a locked current-snapshot check requires an active database transaction",
        )

    if execution_mode == ExecutionMode.LIVE:
        if not isinstance(product_snapshot, ProductSnapshot) or product_snapshot.pk is None:
            _current_snapshot_error(
                "LIVE_CURRENT_SNAPSHOT_REQUIRES_PERSISTED_PRODUCT_SNAPSHOT",
                "LIVE currentness checks require one persisted ProductSnapshot model",
            )
        if connection.vendor != "postgresql":
            _current_snapshot_error(
                "LIVE_CURRENT_SNAPSHOT_REQUIRES_POSTGRESQL",
                "LIVE currentness checks require the PostgreSQL locking guard",
            )
        if simulation or product_snapshot.scenario_id is not None:
            _current_snapshot_error(
                "CATALOG_PRODUCT_SNAPSHOT_SCOPE_MISMATCH",
                "LIVE currentness checks reject simulated or scenario-bound products",
            )
        expected_link_id = product_snapshot.portfolio_snapshot.catalog_organization_link_id
        if lock:
            return _postgres_current_product_snapshot_fence(
                product_snapshot,
                expected_link_id=expected_link_id,
            )
        # Early preflight checks use the same row-locking function in their own short
        # transaction.  The linearization point must call again with lock=True and keep
        # the locks until PREPARED -> SUBMITTED commits.
        with transaction.atomic():
            return _postgres_current_product_snapshot_fence(
                product_snapshot,
                expected_link_id=expected_link_id,
            )

    expected_link_id = product_snapshot.portfolio_snapshot.catalog_organization_link_id
    link_queryset = CatalogOrganizationLink.objects.only(
        "id",
        "organization_id",
        "contract_version",
        "status",
    )
    state_queryset = CatalogPortfolioSyncState.objects.only(
        "id",
        "organization_id",
        "catalog_organization_link_id",
        "contract_version",
        "status",
        "last_synced_at",
        "last_reconciled_at",
        "last_error_code",
        "last_event_cursor",
        "observed_high_water_cursor",
        "poll_generation",
        "last_polled_at",
    )
    projection_queryset = PortfolioReadModel.objects.only(
        "id",
        "organization_id",
        "catalog_organization_link_id",
        "catalog_product_id",
        "catalog_snapshot_id",
        "catalog_snapshot_version",
        "sequence",
        "contract_version",
        "publication_status",
        "content_hash",
        "reconcile_required",
    )
    if lock:
        # Match portfolio reconciliation's link -> sync state -> product row lock order.
        link_queryset = link_queryset.select_for_update()
        state_queryset = state_queryset.select_for_update()
        projection_queryset = projection_queryset.select_for_update()

    try:
        link = link_queryset.get(
            id=expected_link_id,
            organization_id=product_snapshot.organization_id,
        )
    except CatalogOrganizationLink.DoesNotExist:
        _current_snapshot_error(
            "CATALOG_LINK_NOT_CURRENT",
            "the frozen snapshot's Catalog organization link is unavailable",
        )
    if (
        link.status != CatalogLinkStatus.ACTIVE
        or link.contract_version != product_snapshot.contract_version
    ):
        _current_snapshot_error(
            "CATALOG_LINK_NOT_CURRENT",
            "the Catalog organization link is disabled or uses another contract version",
        )

    try:
        sync_state = state_queryset.get(organization_id=product_snapshot.organization_id)
    except CatalogPortfolioSyncState.DoesNotExist:
        _current_snapshot_error(
            "CATALOG_SYNC_NOT_HEALTHY",
            "the Catalog portfolio has no synchronization state",
        )
    if (
        sync_state.catalog_organization_link_id != link.id
        or sync_state.contract_version != product_snapshot.contract_version
        or sync_state.status != CatalogSyncStatus.IDLE
        or sync_state.last_synced_at is None
        or sync_state.last_reconciled_at is None
        or bool(sync_state.last_error_code)
    ):
        _current_snapshot_error(
            "CATALOG_SYNC_NOT_HEALTHY",
            "the Catalog portfolio projection is not fully reconciled and healthy",
        )
    if sync_state.observed_high_water_cursor != sync_state.last_event_cursor:
        _current_snapshot_error(
            "CATALOG_EVENT_HIGH_WATER_NOT_CURRENT",
            "the last successful Catalog event poll did not reach the durable cursor",
        )
    if sync_state.last_polled_at is None:
        _current_snapshot_error(
            "CATALOG_EVENT_POLL_LEASE_MISSING",
            "the Catalog event feed has no successful currentness lease",
        )

    try:
        current = projection_queryset.get(
            organization_id=product_snapshot.organization_id,
            catalog_product_id=product_snapshot.catalog_product_id,
        )
    except PortfolioReadModel.DoesNotExist:
        _current_snapshot_error(
            "CATALOG_PRODUCT_PROJECTION_MISSING",
            "the frozen product is absent from the current Catalog projection",
        )
    if current.catalog_organization_link_id != link.id:
        _current_snapshot_error(
            "CATALOG_PRODUCT_PROJECTION_SCOPE_MISMATCH",
            "the current product projection belongs to another Catalog link",
        )
    if current.reconcile_required:
        _current_snapshot_error(
            "CATALOG_PRODUCT_RECONCILIATION_REQUIRED",
            "the current product projection requires reconciliation",
        )
    expected_identity = (
        str(product_snapshot.catalog_snapshot_id),
        product_snapshot.catalog_snapshot_version,
        product_snapshot.sequence,
        product_snapshot.contract_version,
        product_snapshot.publication_status,
        product_snapshot.catalog_content_hash,
    )
    current_identity = (
        str(current.catalog_snapshot_id),
        current.catalog_snapshot_version,
        current.sequence,
        current.contract_version,
        current.publication_status,
        current.content_hash,
    )
    if current_identity != expected_identity:
        _current_snapshot_error(
            "CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT",
            "the frozen product identity differs from the current Catalog projection",
        )
    if current.publication_status != CatalogPublicationStatus.PUBLISHED:
        _current_snapshot_error(
            "CATALOG_PRODUCT_NOT_PUBLISHED",
            "the current product is not published for new external actions",
        )

    return CurrentProductSnapshotFence(
        enforced=True,
        reason_code="CATALOG_CURRENT_SNAPSHOT_CONFIRMED",
        catalog_product_id=str(current.catalog_product_id),
        catalog_snapshot_id=str(current.catalog_snapshot_id),
        catalog_snapshot_version=current.catalog_snapshot_version,
        sequence=current.sequence,
        content_hash=current.content_hash,
        publication_status=current.publication_status,
        guard_function_version="growth-current-product-snapshot-guard.non-live-v2",
        database_checked_at=timezone.now().isoformat(),
        catalog_link_row_id=str(link.id),
        sync_state_id=str(sync_state.id),
        projection_row_id=str(current.id),
        last_event_cursor=sync_state.last_event_cursor,
        observed_high_water_cursor=sync_state.observed_high_water_cursor,
        poll_generation=sync_state.poll_generation,
        last_polled_at=sync_state.last_polled_at.isoformat(),
        sync_last_synced_at=sync_state.last_synced_at.isoformat(),
        sync_last_reconciled_at=sync_state.last_reconciled_at.isoformat(),
    )


def _error_code(error: Exception) -> str:
    return type(error).__name__[:80]


def _parse_catalog_datetime(value: str):
    parsed = parse_datetime(value)
    if parsed is None or not timezone.is_aware(parsed):
        raise CatalogPortfolioConsistencyError(
            "Catalog returned a timestamp that cannot be stored as an aware datetime"
        )
    return parsed


def _index_projection_values(product: CatalogPortfolioProductV1) -> dict[str, Any]:
    return {
        "catalog_snapshot_id": product.snapshot_id,
        "catalog_snapshot_version": product.snapshot_version,
        "sequence": product.sequence,
        "contract_version": CONTRACT_VERSION_V1,
        "product_name": product.name,
        "model_number": product.model_number,
        "category": product.category,
        "publication_status": product.status.value,
        "claim_summary": product.claim_summary.model_dump(mode="json"),
        "commercial_summary": product.commercial_summary.model_dump(mode="json"),
        "capacity_status": product.capacity_status.value,
        "certification_summary": list(product.certification_summary),
        "asset_summary": product.asset_summary.model_dump(mode="json"),
        "content_hash": product.content_hash,
        "catalog_updated_at": _parse_catalog_datetime(product.updated_at),
        "reconcile_required": False,
    }


def _commercial_summary_from_snapshot(snapshot: CatalogProductSnapshotV1) -> dict[str, Any]:
    commercial = snapshot.commercial_constraints
    required = {"allowed_regions", "moq", "lead_time_days", "constraints_known"}
    if not required.issubset(commercial):
        raise CatalogEventSnapshotMismatch(
            "Catalog ProductSnapshot cannot be projected to the portfolio commercial summary"
        )
    allowed_regions = commercial["allowed_regions"]
    moq = commercial["moq"]
    lead_time_days = commercial["lead_time_days"]
    constraints_known = commercial["constraints_known"]
    if (
        not isinstance(allowed_regions, list)
        or any(not isinstance(item, str) for item in allowed_regions)
        or len(allowed_regions) != len(set(allowed_regions))
        or (moq is not None and (type(moq) is not int or moq < 0))
        or (lead_time_days is not None and (type(lead_time_days) is not int or lead_time_days < 0))
        or type(constraints_known) is not bool
    ):
        raise CatalogEventSnapshotMismatch(
            "Catalog ProductSnapshot contains an invalid portfolio commercial summary"
        )
    return {
        "allowed_regions": allowed_regions,
        "moq": moq,
        "lead_time_days": lead_time_days,
        "constraints_known": constraints_known,
    }


def _snapshot_projection_values(snapshot: CatalogProductSnapshotV1) -> dict[str, Any]:
    commercial_summary = _commercial_summary_from_snapshot(snapshot)
    certifications = snapshot.certification_snapshot.get("certifications", [])
    if (
        not isinstance(certifications, list)
        or any(not isinstance(item, str) for item in certifications)
        or len(certifications) != len(set(certifications))
    ):
        raise CatalogEventSnapshotMismatch(
            "Catalog ProductSnapshot contains an invalid certification summary"
        )
    critical_unknown_count = sum(
        item.epistemic_type == EpistemicType.UNKNOWN
        for item in (
            *snapshot.facts,
            *snapshot.applications,
            *snapshot.technical_constraints,
        )
    )
    if not commercial_summary["constraints_known"]:
        critical_unknown_count += 1
    if snapshot.capacity_snapshot["status"] == "UNKNOWN":
        critical_unknown_count += 1
    return {
        "catalog_snapshot_id": snapshot.snapshot_id,
        "catalog_snapshot_version": snapshot.snapshot_version,
        "sequence": snapshot.sequence,
        "contract_version": snapshot.contract_version,
        "product_name": snapshot.product_name,
        "model_number": snapshot.model_number,
        "category": snapshot.category,
        "publication_status": snapshot.publication_status.value,
        "claim_summary": {
            "approved_count": len(snapshot.approved_claims),
            "critical_unknown_count": critical_unknown_count,
        },
        "commercial_summary": commercial_summary,
        "capacity_status": str(snapshot.capacity_snapshot["status"]),
        "certification_summary": certifications,
        "asset_summary": snapshot.asset_summary.model_dump(mode="json"),
        "content_hash": snapshot.content_hash,
        "catalog_updated_at": _parse_catalog_datetime(snapshot.created_at),
        "reconcile_required": False,
    }


def _load_catalog_scope(link_id: UUID) -> CatalogOrganizationScope:
    try:
        link = CatalogOrganizationLink.objects.only(
            "id",
            "organization_id",
            "catalog_organization_id",
            "contract_version",
            "status",
        ).get(pk=link_id)
    except CatalogOrganizationLink.DoesNotExist as error:
        raise CatalogOrganizationLinkUnavailable(
            "Catalog organization link does not exist"
        ) from error
    if link.status != CatalogLinkStatus.ACTIVE:
        raise CatalogOrganizationLinkUnavailable("Catalog organization link is disabled")
    if link.contract_version != CONTRACT_VERSION_V1:
        raise CatalogOrganizationLinkUnavailable("Catalog organization link version is unsupported")
    return CatalogOrganizationScope(
        link_id=link.id,
        organization_id=link.organization_id,
        catalog_organization_id=str(link.catalog_organization_id),
        contract_version=link.contract_version,
    )


def _locked_link_and_state(scope: CatalogOrganizationScope):
    link = CatalogOrganizationLink.objects.select_for_update().get(pk=scope.link_id)
    if (
        link.status != CatalogLinkStatus.ACTIVE
        or link.organization_id != scope.organization_id
        or str(link.catalog_organization_id) != scope.catalog_organization_id
        or link.contract_version != scope.contract_version
    ):
        raise CatalogOrganizationLinkUnavailable("Catalog organization link changed during sync")
    state, _ = CatalogPortfolioSyncState.objects.select_for_update().get_or_create(
        organization_id=scope.organization_id,
        defaults={
            "catalog_organization_link": link,
            "contract_version": scope.contract_version,
        },
    )
    if state.catalog_organization_link_id != link.id:
        raise CatalogOrganizationLinkUnavailable("Catalog sync state belongs to another link")
    return link, state


@transaction.atomic
def _apply_full_reconcile(scope: CatalogOrganizationScope, scan) -> PortfolioReconcileResult:
    link, state = _locked_link_and_state(scope)
    current_rows = {
        str(row.catalog_product_id): row
        for row in PortfolioReadModel.objects.select_for_update()
        .filter(organization_id=scope.organization_id)
        .order_by("catalog_product_id")
    }
    incoming_ids = {item.product_id for item in scan.products}
    now = timezone.now()
    created_count = 0
    updated_count = 0
    unchanged_count = 0

    for product in scan.products:
        values = _index_projection_values(product)
        current = current_rows.get(product.product_id)
        if current is None:
            PortfolioReadModel.objects.create(
                organization_id=scope.organization_id,
                catalog_organization_link=link,
                catalog_product_id=product.product_id,
                **values,
            )
            created_count += 1
            continue
        if current.catalog_organization_link_id != link.id:
            raise CatalogProjectionConflict("Portfolio row belongs to another Catalog link")
        if current.sequence > product.sequence:
            raise CatalogProjectionConflict(
                "Catalog full scan is older than the current product projection"
            )
        if current.sequence == product.sequence and (
            str(current.catalog_snapshot_id) != product.snapshot_id
            or current.catalog_snapshot_version != product.snapshot_version
            or current.content_hash != product.content_hash
        ):
            raise CatalogProjectionConflict(
                "Catalog returned conflicting identities for one product sequence"
            )
        changed = any(getattr(current, field) != value for field, value in values.items())
        if changed:
            PortfolioReadModel.objects.filter(pk=current.pk).update(
                **values,
                updated_at=now,
            )
            updated_count += 1
        else:
            unchanged_count += 1

    missing_published_rows = [
        row
        for product_id, row in current_rows.items()
        if product_id not in incoming_ids
        and row.publication_status == CatalogPublicationStatus.PUBLISHED
    ]
    marked_count = sum(not row.reconcile_required for row in missing_published_rows)
    if missing_published_rows:
        PortfolioReadModel.objects.filter(pk__in=[row.pk for row in missing_published_rows]).update(
            reconcile_required=True, updated_at=now
        )

    reconciliation_required = PortfolioReadModel.objects.filter(
        organization_id=scope.organization_id,
        reconcile_required=True,
    ).exists()
    state.contract_version = scope.contract_version
    state.portfolio_cursor = scan.portfolio_cursor
    state.indexed_product_count = scan.indexed_product_count
    state.status = (
        CatalogSyncStatus.RECONCILIATION_REQUIRED
        if reconciliation_required
        else CatalogSyncStatus.IDLE
    )
    state.last_synced_at = now
    state.last_reconciled_at = now
    state.last_error_code = (
        "PUBLISHED_PRODUCT_MISSING_FROM_INDEX" if reconciliation_required else ""
    )
    state.save(
        update_fields=[
            "contract_version",
            "portfolio_cursor",
            "indexed_product_count",
            "status",
            "last_synced_at",
            "last_reconciled_at",
            "last_error_code",
            "updated_at",
        ]
    )
    CatalogOrganizationLink.objects.filter(pk=link.pk).update(
        last_verified_at=now,
        updated_at=now,
    )
    return PortfolioReconcileResult(
        organization_id=scope.organization_id,
        catalog_organization_id=scope.catalog_organization_id,
        portfolio_cursor=scan.portfolio_cursor,
        indexed_product_count=scan.indexed_product_count,
        created_count=created_count,
        updated_count=updated_count,
        unchanged_count=unchanged_count,
        marked_reconcile_required_count=marked_count,
        status=state.status,
    )


@transaction.atomic
def _record_reconcile_failure(scope: CatalogOrganizationScope, error_code: str) -> None:
    _, state = _locked_link_and_state(scope)
    state.status = CatalogSyncStatus.FAILED
    state.last_error_code = error_code
    state.save(update_fields=["status", "last_error_code", "updated_at"])


async def reconcile_catalog_portfolio(
    *,
    catalog_organization_link: CatalogOrganizationLink,
    gateway: CatalogPortfolioGateway,
    page_size: int = 100,
    max_pages: int = 10_000,
) -> PortfolioReconcileResult:
    """Replace the usable light projection only after one complete pinned scan validates."""

    if catalog_organization_link.pk is None:
        raise CatalogOrganizationLinkUnavailable("Catalog organization link must be persisted")
    scope = await sync_to_async(_load_catalog_scope, thread_sensitive=True)(
        catalog_organization_link.pk
    )
    try:
        scan = await scan_catalog_portfolio(
            gateway,
            catalog_organization_id=scope.catalog_organization_id,
            page_size=page_size,
            max_pages=max_pages,
        )
        return await sync_to_async(_apply_full_reconcile, thread_sensitive=True)(scope, scan)
    except Exception as error:
        with suppress(Exception):
            await sync_to_async(_record_reconcile_failure, thread_sensitive=True)(
                scope,
                _error_code(error),
            )
        # Never replace the boundary/integrity failure with telemetry persistence.
        raise


def _event_receipt_values(
    *,
    scope: CatalogOrganizationScope,
    event: CatalogProductEventV1,
    payload_hash: str,
) -> dict[str, Any]:
    return {
        "organization_id": scope.organization_id,
        "catalog_organization_link_id": scope.link_id,
        "event_cursor": event.event_cursor,
        "event_type": event.event_type.value,
        "catalog_product_id": event.product_id,
        "catalog_snapshot_id": event.snapshot_id,
        "catalog_snapshot_version": event.snapshot_version,
        "sequence": event.sequence,
        "payload_hash": payload_hash,
    }


def _set_receipt_status(
    receipt: CatalogEventReceipt,
    *,
    status: str,
    reason_codes: tuple[str, ...],
    applied_at=None,
) -> None:
    receipt.status = status
    receipt.reason_codes = list(reason_codes)
    receipt.applied_at = applied_at
    receipt.save(update_fields=["status", "reason_codes", "applied_at", "updated_at"])


def _set_sync_state_from_projection(state: CatalogPortfolioSyncState, *, now) -> None:
    reconciliation_required = PortfolioReadModel.objects.filter(
        organization_id=state.organization_id,
        reconcile_required=True,
    ).exists()
    state.status = (
        CatalogSyncStatus.RECONCILIATION_REQUIRED
        if reconciliation_required
        else CatalogSyncStatus.IDLE
    )
    state.last_error_code = (
        "PRODUCT_PROJECTION_RECONCILIATION_REQUIRED" if reconciliation_required else ""
    )
    state.last_synced_at = now


_RECONCILE_RECOVERABLE_RECEIPT_STATUSES = frozenset(
    {
        CatalogEventReceiptStatus.GAP,
        CatalogEventReceiptStatus.FAILED,
        # Older code could transition a GAP receipt to STALE after reconciliation
        # without advancing the durable cursor.  Keep that state recoverable too.
        CatalogEventReceiptStatus.STALE,
    }
)


def _full_reconcile_covers_receipt(
    *,
    state: CatalogPortfolioSyncState,
    receipt: CatalogEventReceipt,
    current: PortfolioReadModel | None,
) -> bool:
    """Prove that a later full scan superseded one unresolved event.

    Advancing a global event cursor over a gap is only safe once a full portfolio
    reconciliation completed after the event was observed and the affected product
    projection is strictly newer than the event.  The ``created_at`` fallback repairs
    legacy GAP receipts that were changed to STALE immediately after reconciliation;
    that transition updated ``updated_at`` and otherwise erased the ordering proof.
    """

    if (
        receipt.status not in _RECONCILE_RECOVERABLE_RECEIPT_STATUSES
        or receipt.event_cursor <= state.last_event_cursor
        or state.last_reconciled_at is None
        or state.status != CatalogSyncStatus.IDLE
        or current is None
        or current.sequence <= receipt.sequence
        or current.reconcile_required
    ):
        return False
    observed_at = (
        receipt.created_at
        if receipt.status == CatalogEventReceiptStatus.STALE
        else receipt.updated_at
    )
    return state.last_reconciled_at >= observed_at


def _resolve_reconcile_covered_receipt(
    *,
    state: CatalogPortfolioSyncState,
    receipt: CatalogEventReceipt,
    event: CatalogProductEventV1,
    now,
) -> CatalogEventConsumeResult:
    reasons = ("STALE_PRODUCT_SEQUENCE", "RESOLVED_AFTER_FULL_RECONCILE")
    _set_receipt_status(
        receipt,
        status=CatalogEventReceiptStatus.STALE,
        reason_codes=reasons,
        applied_at=now,
    )
    state.last_event_cursor = max(state.last_event_cursor, receipt.event_cursor)
    _set_sync_state_from_projection(state, now=now)
    state.save(
        update_fields=[
            "last_event_cursor",
            "status",
            "last_error_code",
            "last_synced_at",
            "updated_at",
        ]
    )
    return _event_result(event, outcome="STALE", reason_codes=reasons)


def _event_result(
    event: CatalogProductEventV1,
    *,
    outcome: EventOutcome,
    duplicate: bool = False,
    reconciliation_performed: bool = False,
    reason_codes: tuple[str, ...] = (),
) -> CatalogEventConsumeResult:
    return CatalogEventConsumeResult(
        event_id=event.event_id,
        event_cursor=event.event_cursor,
        product_id=event.product_id,
        sequence=event.sequence,
        outcome=outcome,
        duplicate=duplicate,
        reconciliation_performed=reconciliation_performed,
        reason_codes=reason_codes,
    )


def _record_catalog_team_wake(
    *,
    scope: CatalogOrganizationScope,
    event: CatalogProductEventV1,
    receipt: CatalogEventReceipt,
) -> None:
    """Persist the team wake in the same transaction as an APPLIED receipt."""

    from team_runtime.catalog_event_services import record_applied_catalog_team_event

    occurred_at = parse_datetime(event.occurred_at)
    if occurred_at is None:
        raise CatalogPortfolioConsistencyError("Catalog event occurred_at is invalid")
    record_applied_catalog_team_event(
        organization_id=scope.organization_id,
        source_event_id=UUID(event.event_id),
        event_type=event.event_type.value,
        product_id=UUID(event.product_id),
        payload_ref=f"catalog-event-receipt:{receipt.id}",
        occurred_at=occurred_at,
    )


@transaction.atomic
def _inspect_existing_receipt(
    scope: CatalogOrganizationScope,
    event: CatalogProductEventV1,
    payload_hash: str,
    *,
    project_team_wake: bool = True,
) -> CatalogEventConsumeResult | None:
    _, state = _locked_link_and_state(scope)
    receipt = (
        CatalogEventReceipt.objects.select_for_update().filter(event_id=event.event_id).first()
    )
    if receipt is None:
        return None
    if (
        receipt.organization_id != scope.organization_id
        or receipt.catalog_organization_link_id != scope.link_id
        or receipt.payload_hash != payload_hash
    ):
        if (
            receipt.organization_id == scope.organization_id
            and receipt.catalog_organization_link_id == scope.link_id
        ):
            now = timezone.now()
            current = (
                PortfolioReadModel.objects.select_for_update()
                .filter(
                    organization_id=scope.organization_id,
                    catalog_product_id=receipt.catalog_product_id,
                )
                .first()
            )
            _mark_event_conflict(
                state=state,
                receipt=receipt,
                current=current,
                reason_codes=("EVENT_ID_PAYLOAD_CONFLICT",),
                now=now,
            )
        return _event_result(
            event,
            outcome="CONFLICT",
            reason_codes=("EVENT_ID_PAYLOAD_CONFLICT",),
        )
    if receipt.status == CatalogEventReceiptStatus.CONFLICT:
        return _event_result(
            event,
            outcome="CONFLICT",
            reason_codes=tuple(receipt.reason_codes),
        )
    if receipt.status == CatalogEventReceiptStatus.DEAD_LETTER:
        return _event_result(
            event,
            outcome="CONFLICT",
            reason_codes=("EVENT_DEAD_LETTER_REQUIRES_MANUAL_REPLAY",),
        )
    if receipt.status in _RECONCILE_RECOVERABLE_RECEIPT_STATUSES:
        current = (
            PortfolioReadModel.objects.select_for_update()
            .filter(
                organization_id=scope.organization_id,
                catalog_product_id=receipt.catalog_product_id,
            )
            .first()
        )
        if _full_reconcile_covers_receipt(
            state=state,
            receipt=receipt,
            current=current,
        ):
            return _resolve_reconcile_covered_receipt(
                state=state,
                receipt=receipt,
                event=event,
                now=timezone.now(),
            )
    if receipt.status in {
        CatalogEventReceiptStatus.APPLIED,
        CatalogEventReceiptStatus.DUPLICATE,
        CatalogEventReceiptStatus.STALE,
    }:
        if project_team_wake and receipt.status in {
            CatalogEventReceiptStatus.APPLIED,
            CatalogEventReceiptStatus.DUPLICATE,
        }:
            _record_catalog_team_wake(scope=scope, event=event, receipt=receipt)
        return _event_result(
            event,
            outcome="DUPLICATE",
            duplicate=True,
            reason_codes=("EVENT_IDEMPOTENT_REPLAY",),
        )
    return None


def _validate_event_snapshot(
    *,
    scope: CatalogOrganizationScope,
    event: CatalogProductEventV1,
    snapshot: CatalogProductSnapshotV1,
) -> dict[str, Any]:
    if (
        snapshot.catalog_organization_id != scope.catalog_organization_id
        or snapshot.catalog_product_id != event.product_id
        or snapshot.snapshot_id != event.snapshot_id
        or snapshot.snapshot_version != event.snapshot_version
        or snapshot.sequence != event.sequence
    ):
        raise CatalogEventSnapshotMismatch(
            "Catalog event and ProductSnapshot identities do not match"
        )
    declared_snapshot_id = event.payload.get("snapshot_id")
    if declared_snapshot_id is not None and declared_snapshot_id != snapshot.snapshot_id:
        raise CatalogEventSnapshotMismatch(
            "Catalog event payload snapshot_id does not match ProductSnapshot"
        )
    declared_hash = event.payload.get("content_hash")
    if declared_hash is not None and declared_hash != snapshot.content_hash:
        raise CatalogEventSnapshotMismatch(
            "Catalog event payload content_hash does not match ProductSnapshot"
        )
    declared_status = event.payload.get("publication_status")
    if declared_status is not None and declared_status != snapshot.publication_status.value:
        raise CatalogEventSnapshotMismatch(
            "Catalog event payload publication status does not match ProductSnapshot"
        )
    if event.event_type.value == "PRODUCT_ARCHIVED" and (
        snapshot.publication_status.value != CatalogPublicationStatus.ARCHIVED
    ):
        raise CatalogEventSnapshotMismatch("PRODUCT_ARCHIVED must reference an archived snapshot")
    if event.event_type.value == "PRODUCT_PUBLISHED" and (
        snapshot.publication_status.value != CatalogPublicationStatus.PUBLISHED
    ):
        raise CatalogEventSnapshotMismatch("PRODUCT_PUBLISHED must reference a published snapshot")
    return _snapshot_projection_values(snapshot)


def _mark_event_conflict(
    *,
    state: CatalogPortfolioSyncState,
    receipt: CatalogEventReceipt,
    current: PortfolioReadModel | None,
    reason_codes: tuple[str, ...],
    now,
) -> None:
    _set_receipt_status(
        receipt,
        status=CatalogEventReceiptStatus.CONFLICT,
        reason_codes=reason_codes,
    )
    if current is not None:
        PortfolioReadModel.objects.filter(pk=current.pk).update(
            reconcile_required=True,
            updated_at=now,
        )
    state.status = CatalogSyncStatus.RECONCILIATION_REQUIRED
    state.last_error_code = reason_codes[0]
    state.save(update_fields=["status", "last_error_code", "updated_at"])


@transaction.atomic
def _apply_verified_event(
    scope: CatalogOrganizationScope,
    event: CatalogProductEventV1,
    payload_hash: str,
    projection_values: dict[str, Any],
    *,
    allow_gap_after_reconcile: bool,
    project_team_wake: bool = True,
) -> CatalogEventConsumeResult:
    link, state = _locked_link_and_state(scope)
    now = timezone.now()
    CatalogOrganizationLink.objects.filter(pk=link.pk).update(
        last_verified_at=now,
        updated_at=now,
    )
    receipt = (
        CatalogEventReceipt.objects.select_for_update().filter(event_id=event.event_id).first()
    )
    if receipt is not None and (
        receipt.organization_id != scope.organization_id
        or receipt.catalog_organization_link_id != link.id
        or receipt.payload_hash != payload_hash
    ):
        if receipt.organization_id == scope.organization_id:
            current = (
                PortfolioReadModel.objects.select_for_update()
                .filter(
                    organization_id=scope.organization_id,
                    catalog_product_id=receipt.catalog_product_id,
                )
                .first()
            )
            _mark_event_conflict(
                state=state,
                receipt=receipt,
                current=current,
                reason_codes=("EVENT_ID_PAYLOAD_CONFLICT",),
                now=now,
            )
        return _event_result(
            event,
            outcome="CONFLICT",
            reason_codes=("EVENT_ID_PAYLOAD_CONFLICT",),
        )
    if receipt is None:
        receipt = CatalogEventReceipt.objects.create(
            event_id=event.event_id,
            status=CatalogEventReceiptStatus.RECEIVED,
            reason_codes=[],
            **_event_receipt_values(scope=scope, event=event, payload_hash=payload_hash),
        )
    elif receipt.status in {
        CatalogEventReceiptStatus.APPLIED,
        CatalogEventReceiptStatus.DUPLICATE,
        CatalogEventReceiptStatus.STALE,
    }:
        return _event_result(
            event,
            outcome="DUPLICATE",
            duplicate=True,
            reason_codes=("EVENT_IDEMPOTENT_REPLAY",),
        )
    elif receipt.status == CatalogEventReceiptStatus.CONFLICT:
        return _event_result(
            event,
            outcome="CONFLICT",
            reason_codes=tuple(receipt.reason_codes),
        )
    elif receipt.status == CatalogEventReceiptStatus.DEAD_LETTER:
        return _event_result(
            event,
            outcome="CONFLICT",
            reason_codes=("EVENT_DEAD_LETTER_REQUIRES_MANUAL_REPLAY",),
        )

    current = (
        PortfolioReadModel.objects.select_for_update()
        .filter(
            organization_id=scope.organization_id,
            catalog_product_id=event.product_id,
        )
        .first()
    )
    cursor_owner = (
        CatalogEventReceipt.objects.select_for_update()
        .filter(organization_id=scope.organization_id, event_cursor=event.event_cursor)
        .exclude(pk=receipt.pk)
        .first()
    )
    if cursor_owner is not None:
        reasons = ("EVENT_CURSOR_CONFLICT",)
        _mark_event_conflict(
            state=state,
            receipt=receipt,
            current=current,
            reason_codes=reasons,
            now=now,
        )
        return _event_result(event, outcome="CONFLICT", reason_codes=reasons)

    if event.event_cursor < state.last_event_cursor:
        reasons = ("STALE_EVENT_CURSOR",)
        _set_receipt_status(
            receipt,
            status=CatalogEventReceiptStatus.STALE,
            reason_codes=reasons,
            applied_at=now,
        )
        return _event_result(event, outcome="STALE", reason_codes=reasons)
    if event.event_cursor == state.last_event_cursor and not allow_gap_after_reconcile:
        reasons = ("EVENT_CURSOR_ALREADY_PROCESSED",)
        _mark_event_conflict(
            state=state,
            receipt=receipt,
            current=current,
            reason_codes=reasons,
            now=now,
        )
        return _event_result(event, outcome="CONFLICT", reason_codes=reasons)

    if current is not None and current.sequence > event.sequence:
        resolved_after_reconcile = _full_reconcile_covers_receipt(
            state=state,
            receipt=receipt,
            current=current,
        )
        reasons = (
            ("STALE_PRODUCT_SEQUENCE", "RESOLVED_AFTER_FULL_RECONCILE")
            if resolved_after_reconcile
            else ("STALE_PRODUCT_SEQUENCE",)
        )
        _set_receipt_status(
            receipt,
            status=CatalogEventReceiptStatus.STALE,
            reason_codes=reasons,
            applied_at=now,
        )
        if resolved_after_reconcile or event.event_cursor == state.last_event_cursor + 1:
            state.last_event_cursor = max(state.last_event_cursor, event.event_cursor)
            _set_sync_state_from_projection(state, now=now)
            state.save(
                update_fields=[
                    "last_event_cursor",
                    "status",
                    "last_error_code",
                    "last_synced_at",
                    "updated_at",
                ]
            )
        return _event_result(event, outcome="STALE", reason_codes=reasons)

    if (
        current is not None
        and current.sequence == event.sequence
        and (
            str(current.catalog_snapshot_id) != event.snapshot_id
            or current.catalog_snapshot_version != event.snapshot_version
            or current.content_hash != projection_values["content_hash"]
        )
    ):
        reasons = ("PRODUCT_SEQUENCE_CONFLICT",)
        _mark_event_conflict(
            state=state,
            receipt=receipt,
            current=current,
            reason_codes=reasons,
            now=now,
        )
        return _event_result(event, outcome="CONFLICT", reason_codes=reasons)

    global_gap = event.event_cursor > state.last_event_cursor + 1
    product_gap = current is not None and event.sequence > current.sequence + 1
    if (global_gap or product_gap) and not allow_gap_after_reconcile:
        reasons = tuple(
            code
            for condition, code in (
                (global_gap, "EVENT_CURSOR_GAP"),
                (product_gap, "PRODUCT_SEQUENCE_GAP"),
            )
            if condition
        )
        _set_receipt_status(
            receipt,
            status=CatalogEventReceiptStatus.GAP,
            reason_codes=reasons,
        )
        if current is not None:
            PortfolioReadModel.objects.filter(pk=current.pk).update(
                reconcile_required=True,
                updated_at=now,
            )
        state.status = CatalogSyncStatus.RECONCILIATION_REQUIRED
        state.last_error_code = reasons[0]
        state.save(update_fields=["status", "last_error_code", "updated_at"])
        return _event_result(event, outcome="GAP", reason_codes=reasons)

    if current is None:
        PortfolioReadModel.objects.create(
            organization_id=scope.organization_id,
            catalog_organization_link=link,
            catalog_product_id=event.product_id,
            **projection_values,
        )
    else:
        PortfolioReadModel.objects.filter(pk=current.pk).update(
            **projection_values,
            updated_at=now,
        )
    reasons = (
        ("RESOLVED_AFTER_FULL_RECONCILE",) if allow_gap_after_reconcile else ("EVENT_APPLIED",)
    )
    _set_receipt_status(
        receipt,
        status=CatalogEventReceiptStatus.APPLIED,
        reason_codes=reasons,
        applied_at=now,
    )
    if project_team_wake:
        _record_catalog_team_wake(scope=scope, event=event, receipt=receipt)
    state.last_event_cursor = max(state.last_event_cursor, event.event_cursor)
    _set_sync_state_from_projection(state, now=now)
    state.save(
        update_fields=[
            "last_event_cursor",
            "status",
            "last_error_code",
            "last_synced_at",
            "updated_at",
        ]
    )
    return _event_result(event, outcome="APPLIED", reason_codes=reasons)


@transaction.atomic
def _record_event_failure(
    scope: CatalogOrganizationScope,
    event: CatalogProductEventV1,
    payload_hash: str,
    error_code: str,
) -> None:
    _, state = _locked_link_and_state(scope)
    receipt = (
        CatalogEventReceipt.objects.select_for_update().filter(event_id=event.event_id).first()
    )
    if receipt is None:
        CatalogEventReceipt.objects.create(
            event_id=event.event_id,
            status=CatalogEventReceiptStatus.FAILED,
            reason_codes=[error_code],
            **_event_receipt_values(scope=scope, event=event, payload_hash=payload_hash),
        )
    elif receipt.payload_hash == payload_hash and receipt.status not in {
        CatalogEventReceiptStatus.APPLIED,
        CatalogEventReceiptStatus.DUPLICATE,
        CatalogEventReceiptStatus.STALE,
        CatalogEventReceiptStatus.GAP,
        CatalogEventReceiptStatus.CONFLICT,
        CatalogEventReceiptStatus.DEAD_LETTER,
    }:
        _set_receipt_status(
            receipt,
            status=CatalogEventReceiptStatus.FAILED,
            reason_codes=(error_code,),
        )
    PortfolioReadModel.objects.filter(
        organization_id=scope.organization_id,
        catalog_product_id=event.product_id,
    ).update(reconcile_required=True, updated_at=timezone.now())
    state.status = CatalogSyncStatus.FAILED
    state.last_error_code = error_code
    state.save(update_fields=["status", "last_error_code", "updated_at"])


async def consume_catalog_product_event(
    *,
    catalog_organization_link: CatalogOrganizationLink,
    event: CatalogProductEventV1 | Mapping[str, Any] | str | bytes,
    gateway: CatalogPortfolioGateway,
    reconcile_on_gap: bool = True,
    reconcile_page_size: int = 100,
    project_team_wake: bool = True,
) -> CatalogEventConsumeResult:
    """Idempotently refresh one product projection from a verified Catalog event.

    A sequence/cursor gap is persisted before a full light-index reconciliation.  The
    event's one immutable ProductSnapshot is then applied, which also handles archived
    products that are intentionally absent from the default PUBLISHED index.
    """

    if catalog_organization_link.pk is None:
        raise CatalogOrganizationLinkUnavailable("Catalog organization link must be persisted")
    parsed_event = validate_catalog_product_event(event)
    payload_hash = canonical_sha256(parsed_event)
    scope = await sync_to_async(_load_catalog_scope, thread_sensitive=True)(
        catalog_organization_link.pk
    )
    if parsed_event.organization_id != scope.catalog_organization_id:
        raise CatalogPortfolioScopeMismatch("Catalog event belongs to a different organization")

    existing = await sync_to_async(_inspect_existing_receipt, thread_sensitive=True)(
        scope,
        parsed_event,
        payload_hash,
        project_team_wake=project_team_wake,
    )
    if existing is not None:
        if existing.outcome == "CONFLICT":
            raise CatalogEventConflict(existing.reason_codes[0])
        return existing

    try:
        expected_hash = parsed_event.payload.get("content_hash")
        if not isinstance(expected_hash, str):
            expected_hash = None
        snapshot = await fetch_verified_product_snapshot(
            gateway,
            catalog_organization_id=scope.catalog_organization_id,
            snapshot_id=parsed_event.snapshot_id,
            expected_content_hash=expected_hash,
            expected_product_id=parsed_event.product_id,
        )
        projection_values = _validate_event_snapshot(
            scope=scope,
            event=parsed_event,
            snapshot=snapshot,
        )
    except Exception as error:
        with suppress(Exception):
            await sync_to_async(_record_event_failure, thread_sensitive=True)(
                scope,
                parsed_event,
                payload_hash,
                _error_code(error),
            )
        raise

    result = await sync_to_async(_apply_verified_event, thread_sensitive=True)(
        scope,
        parsed_event,
        payload_hash,
        projection_values,
        allow_gap_after_reconcile=False,
        project_team_wake=project_team_wake,
    )
    if result.outcome == "CONFLICT":
        raise CatalogEventConflict(result.reason_codes[0])
    if result.outcome != "GAP" or not reconcile_on_gap:
        return result

    await reconcile_catalog_portfolio(
        catalog_organization_link=catalog_organization_link,
        gateway=gateway,
        page_size=reconcile_page_size,
    )
    resolved = await sync_to_async(_apply_verified_event, thread_sensitive=True)(
        scope,
        parsed_event,
        payload_hash,
        projection_values,
        allow_gap_after_reconcile=True,
        project_team_wake=project_team_wake,
    )
    if resolved.outcome == "CONFLICT":
        raise CatalogEventConflict(resolved.reason_codes[0])
    return CatalogEventConsumeResult(
        event_id=resolved.event_id,
        event_cursor=resolved.event_cursor,
        product_id=resolved.product_id,
        sequence=resolved.sequence,
        outcome=resolved.outcome,
        duplicate=resolved.duplicate,
        reconciliation_performed=True,
        reason_codes=resolved.reason_codes,
    )


def _load_event_cursor(scope: CatalogOrganizationScope) -> int:
    try:
        state = CatalogPortfolioSyncState.objects.only(
            "catalog_organization_link_id",
            "last_event_cursor",
        ).get(organization_id=scope.organization_id)
    except CatalogPortfolioSyncState.DoesNotExist as error:
        raise CatalogOrganizationLinkUnavailable(
            "Catalog portfolio must be reconciled before polling events"
        ) from error
    if state.catalog_organization_link_id != scope.link_id:
        raise CatalogOrganizationLinkUnavailable("Catalog sync state belongs to another link")
    return state.last_event_cursor


@transaction.atomic
def _begin_event_poll(scope: CatalogOrganizationScope) -> tuple[int, int]:
    """Invalidate the currentness lease before any remote feed read.

    A crash, cancellation, pagination failure, or upstream error therefore leaves LIVE
    external actions fail closed until a complete poll reaches the observed high water.
    """

    link = CatalogOrganizationLink.objects.select_for_update().get(pk=scope.link_id)
    if (
        link.status != CatalogLinkStatus.ACTIVE
        or link.organization_id != scope.organization_id
        or str(link.catalog_organization_id) != scope.catalog_organization_id
        or link.contract_version != scope.contract_version
    ):
        raise CatalogOrganizationLinkUnavailable("Catalog organization link changed during poll")
    try:
        state = CatalogPortfolioSyncState.objects.select_for_update().get(
            organization_id=scope.organization_id,
            catalog_organization_link=link,
        )
    except CatalogPortfolioSyncState.DoesNotExist as error:
        raise CatalogOrganizationLinkUnavailable(
            "Catalog portfolio must be reconciled before polling events"
        ) from error
    if state.last_synced_at is None or state.last_reconciled_at is None:
        raise CatalogOrganizationLinkUnavailable(
            "Catalog portfolio must be reconciled before polling events"
        )
    state.poll_generation += 1
    state.last_polled_at = None
    state.save(update_fields=["poll_generation", "last_polled_at", "updated_at"])
    return state.last_event_cursor, state.poll_generation


@transaction.atomic
def _complete_event_poll(
    scope: CatalogOrganizationScope,
    *,
    poll_generation: int,
    completed_cursor: int,
    observed_high_water_cursor: int,
) -> int:
    """Atomically grant a short DB-clock currentness lease after a full drain."""

    _, state = _locked_link_and_state(scope)
    if state.poll_generation != poll_generation:
        raise CatalogPortfolioConsistencyError(
            "Catalog event poll generation was superseded by a newer attempt"
        )
    if completed_cursor != observed_high_water_cursor:
        raise CatalogPortfolioConsistencyError(
            "Catalog event poll did not drain its observed high-water cursor"
        )
    if state.last_event_cursor != completed_cursor:
        raise CatalogPortfolioConsistencyError(
            "Catalog event cursor changed before the poll lease could be committed"
        )
    if (
        state.status != CatalogSyncStatus.IDLE
        or state.last_synced_at is None
        or state.last_reconciled_at is None
        or bool(state.last_error_code)
        or PortfolioReadModel.objects.filter(
            organization_id=scope.organization_id,
            reconcile_required=True,
        ).exists()
    ):
        raise CatalogPortfolioConsistencyError(
            "Catalog event poll cannot lease an unhealthy projection"
        )
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            database_now = cursor.fetchone()[0]
    elif connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("SELECT STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'now')")
            raw_database_now = cursor.fetchone()[0]
        database_now = parse_datetime(str(raw_database_now))
        if database_now is None:
            raise CatalogPortfolioConsistencyError("Catalog event poll database clock is invalid")
    else:
        database_now = timezone.now()
    state.observed_high_water_cursor = observed_high_water_cursor
    state.last_polled_at = database_now
    state.save(
        update_fields=[
            "observed_high_water_cursor",
            "last_polled_at",
            "updated_at",
        ]
    )
    return state.last_event_cursor


def invalidate_catalog_event_poll_lease(
    *,
    catalog_organization_link: CatalogOrganizationLink,
) -> None:
    """Fail closed before a caller constructs network/gateway resources."""

    if catalog_organization_link.pk is None:
        raise CatalogOrganizationLinkUnavailable("Catalog organization link must be persisted")
    scope = _load_catalog_scope(catalog_organization_link.pk)
    _begin_event_poll(scope)


async def poll_catalog_product_events(
    *,
    catalog_organization_link: CatalogOrganizationLink,
    gateway: CatalogPortfolioGateway,
    page_size: int = 100,
    max_pages: int = 100,
    reconcile_on_gap: bool = True,
    project_team_wake: bool = True,
) -> CatalogEventPollResult:
    """Drain the ordered Catalog event feed from the durable Growth cursor."""

    if type(page_size) is not int or not 1 <= page_size <= 500:
        raise ValueError("page_size must be between 1 and 500")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max_pages must be positive")
    if catalog_organization_link.pk is None:
        raise CatalogOrganizationLinkUnavailable("Catalog organization link must be persisted")
    scope = await sync_to_async(_load_catalog_scope, thread_sensitive=True)(
        catalog_organization_link.pk
    )
    started_after_cursor, poll_generation = await sync_to_async(
        _begin_event_poll,
        thread_sensitive=True,
    )(scope)
    after_cursor = started_after_cursor
    observed_high_water = started_after_cursor
    page_count = 0
    event_count = 0
    outcome_counts = {"APPLIED": 0, "DUPLICATE": 0, "STALE": 0}
    reconciliation_count = 0

    while True:
        if page_count >= max_pages:
            raise CatalogPortfolioConsistencyError(
                "Catalog product event pagination exceeded max_pages"
            )
        page = await gateway.fetch_product_event_page(
            catalog_organization_id=scope.catalog_organization_id,
            after_cursor=after_cursor,
            limit=page_size,
        )
        page_count += 1
        if page.catalog_organization_id != scope.catalog_organization_id:
            raise CatalogPortfolioScopeMismatch(
                "Catalog event page belongs to a different organization"
            )
        if page.after_cursor != after_cursor:
            raise CatalogPortfolioConsistencyError(
                "Catalog event page does not match requested cursor"
            )
        observed_high_water = max(observed_high_water, page.last_event_cursor)
        for event in page.events:
            result = await consume_catalog_product_event(
                catalog_organization_link=catalog_organization_link,
                event=event,
                gateway=gateway,
                reconcile_on_gap=reconcile_on_gap,
                project_team_wake=project_team_wake,
            )
            event_count += 1
            if result.outcome in outcome_counts:
                outcome_counts[result.outcome] += 1
            if result.reconciliation_performed:
                reconciliation_count += 1
            after_cursor = max(after_cursor, result.event_cursor)
        if page.next_cursor is None:
            break
        if not page.events or page.next_cursor != page.events[-1].event_cursor:
            raise CatalogPortfolioConsistencyError(
                "Catalog event page returned an invalid continuation cursor"
            )
        if page.next_cursor <= after_cursor and page.next_cursor != after_cursor:
            raise CatalogPortfolioConsistencyError("Catalog event cursor regressed")
        after_cursor = page.next_cursor

    completed_cursor = await sync_to_async(
        _load_event_cursor,
        thread_sensitive=True,
    )(scope)
    completed_cursor = await sync_to_async(
        _complete_event_poll,
        thread_sensitive=True,
    )(
        scope,
        poll_generation=poll_generation,
        completed_cursor=completed_cursor,
        observed_high_water_cursor=observed_high_water,
    )
    return CatalogEventPollResult(
        organization_id=scope.organization_id,
        started_after_cursor=started_after_cursor,
        completed_cursor=completed_cursor,
        observed_high_water_cursor=observed_high_water,
        page_count=page_count,
        event_count=event_count,
        applied_count=outcome_counts["APPLIED"],
        duplicate_count=outcome_counts["DUPLICATE"],
        stale_count=outcome_counts["STALE"],
        reconciliation_count=reconciliation_count,
    )
