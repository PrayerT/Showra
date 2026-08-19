"""Mandate-bound LIVE product-truth materialization for a zero-send runtime.

Unlike :mod:`portfolio.live_readiness_services`, this service creates the standard
operational Portfolio/Product/Assessment lineage consumed by a LIVE Shadow Study.
It deliberately does not accept a pre-Mandate run reference and re-reads the
current Catalog contract before every first execution.  The only external I/O is
the signed, versioned Catalog HTTP boundary; Search, SourceFetch, Page, Channel,
Temporal and customer-side providers are not imported or invoked here.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils.dateparse import parse_datetime

from audit.models import ActorType, AuditEvent
from growth_runtime.live_research_official_document_authority import (
    assert_controlled_private_page_mandate_limits_v1,
    resolve_controlled_private_page_authority_v1,
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from team_runtime.models import (
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
)
from teams.live_shadow_services import LIVE_SHADOW_RESEARCH_SCOPE
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

from .contracts import (
    CatalogPortfolioProductV1,
    CatalogProductSnapshotV1,
    canonical_sha256,
)
from .gateway import CatalogPortfolioGateway, fetch_verified_product_snapshot
from .models import (
    CatalogLinkStatus,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    PortfolioReadModel,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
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

MATERIALIZATION_SCHEMA = "live-operational-materialization-v1"
RULE_BUNDLE = ReadinessRuleBundle.STRICT_V2
CATALOG_POLL_LEASE = timedelta(minutes=5)
RUN_DEADLINE = timedelta(minutes=10)
IDEMPOTENCY_LEASE = timedelta(minutes=15)
MATERIALIZATION_OPERATION = "LIVE_OPERATIONAL_PRODUCT_TRUTH_V1"
CATALOG_GATEWAY_OPERATIONS = (
    "fetch_portfolio_page",
    "fetch_product_snapshot",
    "fetch_product_evidence",
    "fetch_product_event_page",
)
ALLOWED_ROLES = frozenset({OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR})
ALLOWED_BINDING_STATES = frozenset(
    {
        RuntimeObservedState.PROVISIONED,
        RuntimeObservedState.STARTING,
        RuntimeObservedState.RUNNING,
    }
)


class LiveOperationalMaterializationError(RuntimeError):
    error_code = "LIVE_OPERATIONAL_MATERIALIZATION_ERROR"


class LiveOperationalPermissionDenied(LiveOperationalMaterializationError):
    error_code = "LIVE_OPERATIONAL_OPERATOR_REQUIRED"


class LiveOperationalScopeError(LiveOperationalMaterializationError):
    error_code = "LIVE_OPERATIONAL_SCOPE_INVALID"


class LiveOperationalCatalogStale(LiveOperationalMaterializationError):
    error_code = "LIVE_OPERATIONAL_CATALOG_STALE"


class LiveOperationalIdempotencyConflict(LiveOperationalMaterializationError):
    error_code = "LIVE_OPERATIONAL_IDEMPOTENCY_CONFLICT"


class LiveOperationalInProgress(LiveOperationalMaterializationError):
    error_code = "LIVE_OPERATIONAL_IN_PROGRESS"


class LiveOperationalIntegrityError(LiveOperationalMaterializationError):
    error_code = "LIVE_OPERATIONAL_INTEGRITY_ERROR"


@dataclass(frozen=True, slots=True)
class LiveOperationalMaterializationResult:
    team_run_id: UUID
    portfolio_snapshot_id: UUID
    assessment_ids: tuple[UUID, ...]
    status_counts: Mapping[str, int]
    product_count: int
    full_snapshot_count: int
    gate_result_count: int
    created: bool
    customer_side_effects: bool = False
    source_fetch_count: int = 0
    page_publish_count: int = 0
    delivery_count: int = 0


@dataclass(frozen=True, slots=True)
class _FrozenCatalogFence:
    organization_id: UUID
    catalog_link_id: UUID
    catalog_organization_id: str
    portfolio_cursor: str
    last_event_cursor: int
    observed_high_water_cursor: int
    poll_generation: int
    products: tuple[CatalogPortfolioProductV1, ...]
    index_decisions: tuple[ReadinessDecision, ...]
    request_hash: str
    fence_hash: str


@dataclass(frozen=True, slots=True)
class _ClaimedOperation:
    mandate_id: UUID
    binding_id: UUID
    operation_id: str
    request_hash: str
    request_document: Mapping[str, Any]
    claim_started_at: datetime
    replay: LiveOperationalMaterializationResult | None


class _CountingCatalogGateway:
    """Count only Catalog contract calls; it never changes gateway semantics."""

    def __init__(self, gateway: CatalogPortfolioGateway) -> None:
        self._gateway = gateway
        self._calls: Counter[str] = Counter()

    async def fetch_portfolio_page(self, **kwargs):
        self._calls["fetch_portfolio_page"] += 1
        return await self._gateway.fetch_portfolio_page(**kwargs)

    async def fetch_product_snapshot(self, **kwargs):
        self._calls["fetch_product_snapshot"] += 1
        return await self._gateway.fetch_product_snapshot(**kwargs)

    async def fetch_product_evidence(self, **kwargs):
        self._calls["fetch_product_evidence"] += 1
        return await self._gateway.fetch_product_evidence(**kwargs)

    async def fetch_product_event_page(self, **kwargs):
        self._calls["fetch_product_event_page"] += 1
        return await self._gateway.fetch_product_event_page(**kwargs)

    def snapshot(self) -> dict[str, int]:
        result = {operation: self._calls[operation] for operation in CATALOG_GATEWAY_OPERATIONS}
        result["total"] = sum(result.values())
        return result


def _database_now() -> datetime:
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT clock_timestamp()")
        elif connection.vendor == "sqlite":
            cursor.execute("SELECT STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'now')")
        else:  # pragma: no cover - defensive portability
            cursor.execute("SELECT CURRENT_TIMESTAMP")
        value = cursor.fetchone()[0]
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = parse_datetime(str(value))
    if parsed is None:
        raise LiveOperationalIntegrityError("database clock returned an invalid timestamp")
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _canonical_idempotency_key(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 128:
        raise ValueError("idempotency_key must be a canonical non-empty string up to 128 chars")
    return value


def _operation_id(*, organization_id: UUID, idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
    return f"live-product-truth:{organization_id}:{digest}"


def _strict_uuid_list(value: object, *, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= 50:
        raise LiveOperationalScopeError(f"{field} must contain between 1 and 50 UUIDs")
    try:
        normalized = tuple(str(UUID(str(item))) for item in value)
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveOperationalScopeError(f"{field} contains an invalid UUID") from exc
    if tuple(sorted(normalized)) != normalized or len(set(normalized)) != len(normalized):
        raise LiveOperationalScopeError(f"{field} must be unique and canonically sorted")
    return normalized


def _strict_string_list(value: object, *, field: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(item, str) or not item or item != item.strip() for item in value)
    ):
        raise LiveOperationalScopeError(f"{field} must contain canonical non-empty strings")
    normalized = tuple(value)
    if tuple(sorted(normalized)) != normalized or len(set(normalized)) != len(normalized):
        raise LiveOperationalScopeError(f"{field} must be unique and canonically sorted")
    return normalized


def _require_operator(
    *,
    organization_id: UUID,
    actor_id: object,
    lock: bool = False,
) -> None:
    organizations = Organization.objects
    memberships = Membership.objects
    if lock:
        organizations = organizations.select_for_update()
        memberships = memberships.select_for_update()
    organization = organizations.filter(id=organization_id).first()
    if (
        organization is None
        or organization.status != OrganizationStatus.ACTIVE
        or organization.type != OrganizationType.SUPPLIER
    ):
        raise LiveOperationalPermissionDenied("an active supplier organization is required")
    if (
        actor_id is None
        or not memberships.filter(
            organization_id=organization_id,
            user_id=actor_id,
            is_active=True,
            role__in=ALLOWED_ROLES,
        ).exists()
    ):
        raise LiveOperationalPermissionDenied("an active Admin or Operator is required")


def _read_scope_queryset(queryset, *, lock: bool):
    """Lock control-plane reads only when the caller owns that write surface.

    The mode-scoped LIVE Worker deliberately has no UPDATE privilege on
    Organization, Membership, Mandate, Team, or Catalog projection rows.  Its
    serialization fence is the writable RuntimeBinding/IdempotencyRecord pair;
    the independently refreshed Catalog projection is re-read and hash-compared
    before commit.  Owner-backed API calls keep the stronger row locks.
    """

    return queryset.select_for_update() if lock else queryset


def _assert_research_only_mandate(mandate: GrowthMandate, *, checked_at: datetime) -> None:
    product_ids = _strict_uuid_list(mandate.allowed_product_ids, field="allowed_product_ids")
    _strict_string_list(mandate.allowed_regions, field="allowed_regions")
    _strict_string_list(mandate.allowed_account_types, field="allowed_account_types")
    scope = mandate.portfolio_scope
    private_page_authority = None
    if not isinstance(scope, dict):
        raise LiveOperationalScopeError("mandate does not freeze the research-only boundary")
    if scope != LIVE_SHADOW_RESEARCH_SCOPE:
        try:
            resolve_live_research_official_authorities_v1(scope)
            private_page_authority = resolve_controlled_private_page_authority_v1(scope)
        except ValueError as exc:
            raise LiveOperationalScopeError(
                "mandate does not freeze the research-only boundary"
            ) from exc
    if (
        mandate.execution_mode != ExecutionMode.LIVE
        or mandate.status != MandateStatus.ACTIVE
        or mandate.activated_at is None
        or mandate.effective_from > checked_at
        or (mandate.expires_at is not None and mandate.expires_at <= checked_at)
        or mandate.allowed_channels != []
        or mandate.max_followups != 0
        or mandate.program_budget_cap != 0
        or mandate.max_active_programs != 0
        or mandate.allow_auto_promote
        or set(product_ids) & set(_strict_uuid_list_or_empty(mandate.excluded_product_ids))
    ):
        raise LiveOperationalScopeError("mandate is not an active zero-side-effect LIVE mandate")
    if private_page_authority is None:
        if (
            mandate.daily_delivery_limit != 0
            or mandate.experiment_budget_cap != 0
            or mandate.max_active_experiments != 0
            or mandate.allow_auto_create_experiment
        ):
            raise LiveOperationalScopeError(
                "mandate is not an active zero-side-effect LIVE mandate"
            )
        return
    try:
        assert_controlled_private_page_mandate_limits_v1(
            private_page_authority,
            allowed_regions=mandate.allowed_regions,
            allowed_account_types=mandate.allowed_account_types,
            allowed_channels=mandate.allowed_channels,
            daily_delivery_limit=mandate.daily_delivery_limit,
            total_budget=mandate.total_budget,
            max_followups=mandate.max_followups,
            allowed_claim_policy=mandate.allowed_claim_policy,
            allow_auto_create_experiment=mandate.allow_auto_create_experiment,
            allow_auto_promote=mandate.allow_auto_promote,
            max_active_experiments=mandate.max_active_experiments,
            max_active_programs=mandate.max_active_programs,
            experiment_budget_cap=mandate.experiment_budget_cap,
            program_budget_cap=mandate.program_budget_cap,
        )
    except ValueError as exc:
        raise LiveOperationalScopeError(
            "mandate private-page quota drifted from its zero-send authority"
        ) from exc


def _strict_uuid_list_or_empty(value: object) -> tuple[str, ...]:
    if value == []:
        return ()
    return _strict_uuid_list(value, field="excluded_product_ids")


def _assert_binding_scope(
    binding: TeamRuntimeBinding,
    *,
    mandate: GrowthMandate,
    checked_at: datetime,
    allow_degraded_recovery: bool = False,
) -> None:
    _assert_research_only_mandate(mandate, checked_at=checked_at)
    team = binding.team
    agent_led_degraded_recovery = (
        allow_degraded_recovery
        and binding.observed_state == RuntimeObservedState.DEGRADED
        and binding.desired_state == RuntimeDesiredState.RUNNING
        and binding.task_queue == LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
        and team.agent_roster_version == COMPANY_GROWTH_ROSTER_VERSION_V2
        and team.status == TeamStatus.DEGRADED
    )
    observed_state_allowed = (
        binding.observed_state in ALLOWED_BINDING_STATES or agent_led_degraded_recovery
    )
    team_status_allowed = team.status == TeamStatus.ACTIVE or agent_led_degraded_recovery
    if (
        binding.organization_id != mandate.organization_id
        or binding.team_id != mandate.company_growth_team_id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.execution_mode != ExecutionMode.LIVE
        or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
        or binding.simulation
        or binding.scenario_id is not None
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or not observed_state_allowed
        or not team_status_allowed
        or team.active_runtime_binding_id != binding.id
    ):
        raise LiveOperationalScopeError("runtime is not the active zero-send LIVE_SHADOW binding")


def _request_document(*, mandate: GrowthMandate, binding: TeamRuntimeBinding) -> dict[str, Any]:
    return {
        "schema": MATERIALIZATION_SCHEMA,
        "organization_id": str(mandate.organization_id),
        "team_id": str(mandate.company_growth_team_id),
        "mandate_id": str(mandate.id),
        "mandate_version": mandate.version,
        "mandate_scope": {
            "portfolio_scope": mandate.portfolio_scope,
            "allowed_product_ids": mandate.allowed_product_ids,
            "excluded_product_ids": mandate.excluded_product_ids,
            "allowed_regions": mandate.allowed_regions,
            "blocked_regions": mandate.blocked_regions,
            "blocked_industries": mandate.blocked_industries,
            "allowed_account_types": mandate.allowed_account_types,
            "allowed_channels": mandate.allowed_channels,
            "daily_delivery_limit": mandate.daily_delivery_limit,
            "total_budget": str(mandate.total_budget),
            "budget_period": mandate.budget_period,
            "max_followups": mandate.max_followups,
            "allowed_claim_policy": mandate.allowed_claim_policy,
            "handoff_rules": mandate.handoff_rules,
            "allow_auto_create_experiment": mandate.allow_auto_create_experiment,
            "allow_auto_promote": mandate.allow_auto_promote,
            "max_active_experiments": mandate.max_active_experiments,
            "max_active_programs": mandate.max_active_programs,
            "experiment_budget_cap": str(mandate.experiment_budget_cap),
            "program_budget_cap": str(mandate.program_budget_cap),
            "effective_from": mandate.effective_from.isoformat(),
            "expires_at": mandate.expires_at.isoformat() if mandate.expires_at else None,
            "activated_at": mandate.activated_at.isoformat() if mandate.activated_at else None,
        },
        "runtime_binding_id": str(binding.id),
        "runtime_activation_epoch": binding.activation_epoch,
        "runtime_generation": binding.generation,
        "product_ids": list(
            _strict_uuid_list(
                mandate.allowed_product_ids,
                field="allowed_product_ids",
            )
        ),
        "allowed_regions": list(
            _strict_string_list(mandate.allowed_regions, field="allowed_regions")
        ),
        "rule_bundle": RULE_BUNDLE.value,
        "customer_side_effects": False,
        "source_fetch_count": 0,
        "page_publish_count": 0,
        "delivery_count": 0,
    }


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


def _assert_sync_state(
    *,
    link: CatalogOrganizationLink,
    state: CatalogPortfolioSyncState,
    rows: Sequence[PortfolioReadModel],
    checked_at: datetime,
) -> None:
    if (
        link.status != CatalogLinkStatus.ACTIVE
        or link.contract_version != "1.0"
        or state.catalog_organization_link_id != link.id
        or state.organization_id != link.organization_id
        or state.status != CatalogSyncStatus.IDLE
        or state.last_error_code
        or not state.portfolio_cursor
        or state.last_synced_at is None
        or state.last_reconciled_at is None
        or state.last_event_cursor != state.observed_high_water_cursor
        or state.last_polled_at is None
        or state.last_polled_at > checked_at
        or state.last_polled_at < checked_at - CATALOG_POLL_LEASE
        or any(
            row.organization_id != link.organization_id
            or row.catalog_organization_link_id != link.id
            or row.reconcile_required
            for row in rows
        )
        or PortfolioReadModel.objects.filter(
            organization_id=link.organization_id,
            reconcile_required=True,
        ).exists()
    ):
        raise LiveOperationalCatalogStale("Catalog projection is not fully current")


def _fence_document(
    *,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    link: CatalogOrganizationLink,
    state: CatalogPortfolioSyncState,
    products: Sequence[CatalogPortfolioProductV1],
) -> dict[str, Any]:
    return {
        "schema": "live-operational-catalog-fence-v1",
        "request_hash": canonical_sha256(_request_document(mandate=mandate, binding=binding)),
        "catalog_organization_link_id": str(link.id),
        "catalog_organization_id": str(link.catalog_organization_id),
        "portfolio_cursor": state.portfolio_cursor,
        "last_event_cursor": state.last_event_cursor,
        "observed_high_water_cursor": state.observed_high_water_cursor,
        "poll_generation": state.poll_generation,
        "products": [product.model_dump(mode="json") for product in products],
    }


@transaction.atomic
def _freeze_catalog_fence(
    *,
    organization_id: UUID,
    actor_id: object,
    mandate_id: UUID,
    binding_id: UUID,
    expected_request_hash: str,
    lock_read_only_rows: bool,
    allow_degraded_recovery: bool,
) -> _FrozenCatalogFence:
    _require_operator(
        organization_id=organization_id,
        actor_id=actor_id,
        lock=lock_read_only_rows,
    )
    checked_at = _database_now()
    binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
        id=binding_id,
        organization_id=organization_id,
    )
    mandate = _read_scope_queryset(
        GrowthMandate.objects,
        lock=lock_read_only_rows,
    ).get(
        id=mandate_id,
        organization_id=organization_id,
    )
    locked_team = _read_scope_queryset(
        CompanyGrowthTeam.objects,
        lock=lock_read_only_rows,
    ).get(id=binding.team_id)
    binding._state.fields_cache["team"] = locked_team
    _assert_binding_scope(
        binding,
        mandate=mandate,
        checked_at=checked_at,
        allow_degraded_recovery=allow_degraded_recovery,
    )
    current_request_hash = canonical_sha256(_request_document(mandate=mandate, binding=binding))
    if current_request_hash != expected_request_hash:
        raise LiveOperationalIdempotencyConflict(
            "LIVE mandate or runtime binding changed during Catalog materialization"
        )
    product_ids = _strict_uuid_list(mandate.allowed_product_ids, field="allowed_product_ids")
    link = _read_scope_queryset(
        CatalogOrganizationLink.objects,
        lock=lock_read_only_rows,
    ).get(
        organization_id=organization_id,
        status=CatalogLinkStatus.ACTIVE,
        contract_version="1.0",
    )
    state = _read_scope_queryset(
        CatalogPortfolioSyncState.objects,
        lock=lock_read_only_rows,
    ).get(
        organization_id=organization_id,
        catalog_organization_link=link,
    )
    rows = list(
        _read_scope_queryset(
            PortfolioReadModel.objects,
            lock=lock_read_only_rows,
        )
        .filter(organization_id=organization_id, catalog_product_id__in=product_ids)
        .order_by("catalog_product_id")
    )
    if len(rows) != len(product_ids) or {str(row.catalog_product_id) for row in rows} != set(
        product_ids
    ):
        raise LiveOperationalCatalogStale("mandate product scope is absent from Catalog projection")
    _assert_sync_state(link=link, state=state, rows=rows, checked_at=checked_at)
    products = tuple(_index_contract(row) for row in rows)
    context = ReadinessContext(
        excluded_product_ids=frozenset(_strict_uuid_list_or_empty(mandate.excluded_product_ids)),
        allowed_regions=frozenset(mandate.allowed_regions),
        has_simulation_override=False,
        rule_bundle=RULE_BUNDLE,
        evaluated_at=checked_at,
    )
    decisions = tuple(evaluate_index_readiness(product, context=context) for product in products)
    document = _fence_document(
        mandate=mandate,
        binding=binding,
        link=link,
        state=state,
        products=products,
    )
    return _FrozenCatalogFence(
        organization_id=organization_id,
        catalog_link_id=link.id,
        catalog_organization_id=str(link.catalog_organization_id),
        portfolio_cursor=state.portfolio_cursor,
        last_event_cursor=state.last_event_cursor,
        observed_high_water_cursor=state.observed_high_water_cursor,
        poll_generation=state.poll_generation,
        products=products,
        index_decisions=decisions,
        request_hash=current_request_hash,
        fence_hash=canonical_sha256(document),
    )


def _terminal_gates(decision: ReadinessDecision):
    if decision.stage.value == "INDEX" and decision.status is PromotionReadinessStatus.NOT_READY:
        return tuple(gate for gate in decision.gates if gate.outcome.value == "FAIL")
    return decision.gates


def _assert_second_drain_preserved_identity(
    *,
    initial: _FrozenCatalogFence,
    refreshed: _FrozenCatalogFence,
) -> None:
    if (
        refreshed.organization_id != initial.organization_id
        or refreshed.catalog_link_id != initial.catalog_link_id
        or refreshed.catalog_organization_id != initial.catalog_organization_id
        or refreshed.request_hash != initial.request_hash
        or refreshed.products != initial.products
    ):
        raise LiveOperationalCatalogStale(
            "Catalog advanced while current ProductSnapshots were being fetched"
        )


def _reason_codes(decision: ReadinessDecision) -> list[str]:
    return list(
        dict.fromkeys(code for gate in _terminal_gates(decision) for code in gate.reason_codes)
    )


def _portfolio_document(
    *,
    request_hash: str,
    fence: _FrozenCatalogFence,
    evaluated_at: datetime,
) -> dict[str, Any]:
    return {
        "schema": "live-operational-portfolio-snapshot-v1",
        "request_hash": request_hash,
        "catalog_organization_id": fence.catalog_organization_id,
        "catalog_cursor": fence.portfolio_cursor,
        "last_event_cursor": fence.last_event_cursor,
        "observed_high_water_cursor": fence.observed_high_water_cursor,
        "fence_hash": fence.fence_hash,
        "evaluated_at": evaluated_at.isoformat(),
        "rule_bundle": RULE_BUNDLE.value,
        "product_index": [product.model_dump(mode="json") for product in fence.products],
    }


def _gate_document(
    *,
    team_run: TeamRun,
    portfolio_snapshot: PortfolioSnapshot,
    product: CatalogPortfolioProductV1,
    product_snapshot: ProductSnapshot | None,
    decision: ReadinessDecision,
    ordinal: int,
    evaluated_at: datetime,
) -> dict[str, Any]:
    gate = _terminal_gates(decision)[ordinal - 1]
    return {
        "schema": "live-operational-promotion-gate-v1",
        "team_run_id": str(team_run.id),
        "mandate_id": str(team_run.mandate_id),
        "mandate_version": team_run.mandate_version,
        "portfolio_snapshot_id": str(portfolio_snapshot.id),
        "catalog_product_id": product.product_id,
        "catalog_snapshot_id": product.snapshot_id,
        "catalog_snapshot_version": product.snapshot_version,
        "index_content_hash": product.content_hash,
        "product_snapshot_id": str(product_snapshot.id) if product_snapshot else None,
        "assessment_version": 1,
        "ordinal": ordinal,
        "stage": decision.stage.value,
        "gate_code": gate.gate_code,
        "outcome": gate.outcome.value,
        "reason_codes": list(gate.reason_codes),
        "rule_bundle": RULE_BUNDLE.value,
        "evaluated_at": evaluated_at.isoformat(),
    }


def _assessment_document(
    *,
    team_run: TeamRun,
    portfolio_snapshot: PortfolioSnapshot,
    product: CatalogPortfolioProductV1,
    product_snapshot: ProductSnapshot | None,
    decision: ReadinessDecision,
    gate_hashes: Sequence[str],
    evaluated_at: datetime,
) -> dict[str, Any]:
    return {
        "schema": "live-operational-promotion-assessment-v1",
        "team_run_id": str(team_run.id),
        "mandate_id": str(team_run.mandate_id),
        "mandate_version": team_run.mandate_version,
        "portfolio_snapshot_id": str(portfolio_snapshot.id),
        "catalog_product_id": product.product_id,
        "catalog_snapshot_id": product.snapshot_id,
        "catalog_snapshot_version": product.snapshot_version,
        "index_content_hash": product.content_hash,
        "product_snapshot_id": str(product_snapshot.id) if product_snapshot else None,
        "assessment_version": 1,
        "gate_hashes": list(gate_hashes),
        "status": decision.status.value,
        "reason_codes": _reason_codes(decision),
        "rule_bundle": RULE_BUNDLE.value,
        "evaluated_at": evaluated_at.isoformat(),
    }


def _stored_gate_document(
    *,
    gate: ProductPromotionGateResult,
    evaluated_at: datetime,
) -> dict[str, Any]:
    return {
        "schema": "live-operational-promotion-gate-v1",
        "team_run_id": str(gate.team_run_id),
        "mandate_id": str(gate.mandate_id),
        "mandate_version": gate.mandate_version,
        "portfolio_snapshot_id": str(gate.portfolio_snapshot_id),
        "catalog_product_id": str(gate.catalog_product_id),
        "catalog_snapshot_id": str(gate.catalog_snapshot_id),
        "catalog_snapshot_version": gate.catalog_snapshot_version,
        "index_content_hash": gate.index_content_hash,
        "product_snapshot_id": str(gate.product_snapshot_id) if gate.product_snapshot_id else None,
        "assessment_version": gate.assessment_version,
        "ordinal": gate.ordinal,
        "stage": gate.stage,
        "gate_code": gate.gate_code,
        "outcome": gate.outcome,
        "reason_codes": gate.reason_codes,
        "rule_bundle": gate.rule_bundle_version,
        "evaluated_at": evaluated_at.isoformat(),
    }


def _stored_assessment_document(
    *,
    assessment: ProductPromotionAssessment,
    gate_hashes: Sequence[str],
    evaluated_at: datetime,
) -> dict[str, Any]:
    return {
        "schema": "live-operational-promotion-assessment-v1",
        "team_run_id": str(assessment.team_run_id),
        "mandate_id": str(assessment.mandate_id),
        "mandate_version": assessment.mandate_version,
        "portfolio_snapshot_id": str(assessment.portfolio_snapshot_id),
        "catalog_product_id": str(assessment.catalog_product_id),
        "catalog_snapshot_id": str(assessment.catalog_snapshot_id),
        "catalog_snapshot_version": assessment.catalog_snapshot_version,
        "index_content_hash": assessment.index_content_hash,
        "product_snapshot_id": (
            str(assessment.product_snapshot_id) if assessment.product_snapshot_id else None
        ),
        "assessment_version": assessment.assessment_version,
        "gate_hashes": list(gate_hashes),
        "status": assessment.status,
        "reason_codes": assessment.reason_codes,
        "rule_bundle": assessment.rule_bundle_version,
        "evaluated_at": evaluated_at.isoformat(),
    }


def _persist_product_snapshot(
    *,
    team_run: TeamRun,
    portfolio_snapshot: PortfolioSnapshot,
    item: PortfolioSnapshotItem,
    document: CatalogProductSnapshotV1,
) -> ProductSnapshot:
    payload = document.model_dump(mode="json")
    created_at = parse_datetime(document.created_at)
    if created_at is None or created_at.tzinfo is None:
        raise LiveOperationalIntegrityError("Catalog ProductSnapshot created_at is invalid")
    snapshot = ProductSnapshot(
        organization_id=team_run.organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario=None,
        correlation_id=team_run.correlation_id,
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
        catalog_content_hash=document.content_hash,
        simulation_override=None,
        content_hash=document.content_hash,
        catalog_created_at=created_at,
    )
    snapshot.save()
    return snapshot


def _assert_fence_unchanged(
    *,
    fence: _FrozenCatalogFence,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    link: CatalogOrganizationLink,
    state: CatalogPortfolioSyncState,
    rows: Sequence[PortfolioReadModel],
    checked_at: datetime,
    allow_degraded_recovery: bool,
) -> None:
    _assert_binding_scope(
        binding,
        mandate=mandate,
        checked_at=checked_at,
        allow_degraded_recovery=allow_degraded_recovery,
    )
    _assert_sync_state(link=link, state=state, rows=rows, checked_at=checked_at)
    products = tuple(_index_contract(row) for row in rows)
    document = _fence_document(
        mandate=mandate,
        binding=binding,
        link=link,
        state=state,
        products=products,
    )
    current_request_hash = canonical_sha256(_request_document(mandate=mandate, binding=binding))
    if (
        link.id != fence.catalog_link_id
        or str(link.catalog_organization_id) != fence.catalog_organization_id
        or state.portfolio_cursor != fence.portfolio_cursor
        or state.last_event_cursor != fence.last_event_cursor
        or state.observed_high_water_cursor != fence.observed_high_water_cursor
        or state.poll_generation < fence.poll_generation
        or products != fence.products
        or current_request_hash != fence.request_hash
        or canonical_sha256(document) != fence.fence_hash
    ):
        raise LiveOperationalCatalogStale("Catalog or LIVE mandate lineage changed during fetch")


def _existing_result(
    *,
    organization_id: UUID,
    operation_id: str,
    request_hash: str,
) -> LiveOperationalMaterializationResult | None:
    team_run = TeamRun.objects.filter(
        organization_id=organization_id,
        child_workflow_id=operation_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
    ).first()
    if team_run is None:
        return None
    if team_run.usage.get("request_hash") != request_hash:
        raise LiveOperationalIdempotencyConflict("idempotency key is bound to another request")
    if team_run.status != TeamRunStatus.COMPLETED or team_run.portfolio_snapshot_id is None:
        raise LiveOperationalIntegrityError("persisted materialization is not terminal")
    try:
        team_run.full_clean()
        snapshot = PortfolioSnapshot.objects.get(
            id=team_run.portfolio_snapshot_id,
            team_run=team_run,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        snapshot.full_clean()
        items = list(snapshot.items.order_by("ordinal"))
        product_snapshots = list(snapshot.product_snapshots.order_by("catalog_product_id"))
        for product_snapshot in product_snapshots:
            product_snapshot.full_clean()
        gates = list(
            snapshot.product_promotion_gate_results.filter(assessment_version=1).order_by(
                "catalog_product_id", "ordinal"
            )
        )
        for gate in gates:
            gate.full_clean()
        assessments = list(
            snapshot.product_promotion_assessments.filter(assessment_version=1).order_by(
                "catalog_product_id"
            )
        )
        for assessment in assessments:
            assessment.full_clean()
    except (PortfolioSnapshot.DoesNotExist, ValidationError) as exc:
        raise LiveOperationalIntegrityError("persisted LIVE product truth failed replay") from exc
    evaluated_at = parse_datetime(str(team_run.usage.get("evaluated_at", "")))
    portfolio_document = team_run.usage.get("portfolio_document")
    request_document = team_run.usage.get("request")
    if (
        evaluated_at is None
        or evaluated_at.tzinfo is None
        or not isinstance(request_document, dict)
        or canonical_sha256(request_document) != request_hash
        or not isinstance(portfolio_document, dict)
        or portfolio_document.get("request_hash") != request_hash
        or portfolio_document.get("catalog_cursor") != snapshot.catalog_cursor
        or portfolio_document.get("product_index") != snapshot.product_index
        or portfolio_document.get("evaluated_at") != evaluated_at.isoformat()
        or portfolio_document.get("rule_bundle") != RULE_BUNDLE.value
        or canonical_sha256(portfolio_document) != snapshot.content_hash
    ):
        raise LiveOperationalIntegrityError("persisted portfolio canonical document drifted")
    try:
        frozen_products = tuple(
            CatalogPortfolioProductV1.model_validate(document)
            for document in snapshot.product_index
        )
    except (TypeError, ValueError) as exc:
        raise LiveOperationalIntegrityError("persisted product index is invalid") from exc
    if (
        snapshot.indexed_product_count != len(frozen_products)
        or len(items) != len(frozen_products)
        or [item.ordinal for item in items] != list(range(1, len(items) + 1))
    ):
        raise LiveOperationalIntegrityError("persisted portfolio item cardinality drifted")
    for item, product in zip(items, frozen_products, strict=True):
        expected_scalar = {
            "catalog_snapshot_version": product.snapshot_version,
            "sequence": product.sequence,
            "product_name": product.name,
            "model_number": product.model_number,
            "category": product.category,
            "publication_status": product.status.value,
            "capacity_status": product.capacity_status.value,
            "index_content_hash": product.content_hash,
        }
        expected_json = {
            "claim_summary": product.claim_summary.model_dump(mode="json"),
            "commercial_summary": product.commercial_summary.model_dump(mode="json"),
            "certification_summary": list(product.certification_summary),
            "asset_summary": product.asset_summary.model_dump(mode="json"),
        }
        if (
            item.portfolio_snapshot_id != snapshot.id
            or item.organization_id != organization_id
            or item.execution_mode != ExecutionMode.LIVE
            or item.simulation
            or item.scenario_id is not None
            or str(item.catalog_product_id) != product.product_id
            or str(item.catalog_snapshot_id) != product.snapshot_id
            or any(getattr(item, field) != value for field, value in expected_scalar.items())
            or any(getattr(item, field) != value for field, value in expected_json.items())
        ):
            raise LiveOperationalIntegrityError("persisted frozen portfolio item drifted")
    item_product_ids = {item.catalog_product_id for item in items}
    if (
        len(assessments) != len(items)
        or {assessment.catalog_product_id for assessment in assessments} != item_product_ids
    ):
        raise LiveOperationalIntegrityError("persisted v1 assessment cardinality drifted")
    gates_by_id = {gate.id: gate for gate in gates}
    referenced_gate_ids: set[UUID] = set()
    for assessment in assessments:
        try:
            ordered_gates = [
                gates_by_id[UUID(str(gate_id))] for gate_id in assessment.gate_result_ids
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveOperationalIntegrityError(
                "persisted assessment gate lineage drifted"
            ) from exc
        gate_hashes: list[str] = []
        for gate in ordered_gates:
            expected_hash = canonical_sha256(
                _stored_gate_document(gate=gate, evaluated_at=evaluated_at)
            )
            if gate.content_hash != expected_hash:
                raise LiveOperationalIntegrityError("persisted gate canonical hash drifted")
            referenced_gate_ids.add(gate.id)
            gate_hashes.append(expected_hash)
        expected_assessment_hash = canonical_sha256(
            _stored_assessment_document(
                assessment=assessment,
                gate_hashes=gate_hashes,
                evaluated_at=evaluated_at,
            )
        )
        if assessment.content_hash != expected_assessment_hash:
            raise LiveOperationalIntegrityError("persisted assessment canonical hash drifted")
    if referenced_gate_ids != set(gates_by_id):
        raise LiveOperationalIntegrityError("persisted gate set contains unreferenced rows")
    referenced_product_snapshot_ids = {
        assessment.product_snapshot_id
        for assessment in assessments
        if assessment.product_snapshot_id is not None
    }
    if referenced_product_snapshot_ids != {row.id for row in product_snapshots}:
        raise LiveOperationalIntegrityError("persisted ProductSnapshot lineage drifted")
    expected_result_refs = [
        f"portfolio-snapshot:{snapshot.id}",
        *[f"product-promotion-assessment:{assessment.id}" for assessment in assessments],
    ]
    if team_run.result_refs != expected_result_refs:
        raise LiveOperationalIntegrityError("persisted TeamRun result refs drifted")
    counts = Counter(assessment.status for assessment in assessments)
    catalog_gateway_calls = team_run.usage.get("catalog_gateway_calls")
    expected_call_keys = {*CATALOG_GATEWAY_OPERATIONS, "total"}
    if (
        not isinstance(catalog_gateway_calls, dict)
        or set(catalog_gateway_calls) != expected_call_keys
        or any(
            type(catalog_gateway_calls[operation]) is not int
            or catalog_gateway_calls[operation] < 0
            for operation in CATALOG_GATEWAY_OPERATIONS
        )
        or type(catalog_gateway_calls.get("total")) is not int
        or catalog_gateway_calls["total"] < 0
        or catalog_gateway_calls["total"]
        != sum(catalog_gateway_calls[operation] for operation in CATALOG_GATEWAY_OPERATIONS)
    ):
        raise LiveOperationalIntegrityError("persisted Catalog call accounting drifted")
    zero_effect_fields = (
        "provider_calls",
        "customer_side_effects",
        "source_fetches",
        "page_publishes",
        "deliveries",
    )
    if (
        team_run.usage.get("schema") != MATERIALIZATION_SCHEMA
        or team_run.usage.get("catalog_fence_hash")
        != snapshot.source_versions.get("catalog_fence_hash")
        or team_run.limits.get("catalog_gateway_calls") != catalog_gateway_calls
        or any(team_run.usage.get(field) != 0 for field in zero_effect_fields)
        or any(team_run.limits.get(field) != 0 for field in zero_effect_fields)
    ):
        raise LiveOperationalIntegrityError("persisted TeamRun safety accounting drifted")
    audits = list(
        AuditEvent.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            action="portfolio.live_operational_materialized",
            entity_type="TeamRun",
            entity_id=team_run.id,
        )
    )
    expected_counts = {
        "products": len(items),
        "full_snapshots": len(product_snapshots),
        "gates": len(gates),
        "assessments": len(assessments),
        "by_status": dict(counts),
    }
    if len(audits) != 1 or not isinstance(audits[0].after, dict):
        raise LiveOperationalIntegrityError("persisted materialization audit cardinality drifted")
    audit_after = audits[0].after
    if (
        audit_after.get("schema") != MATERIALIZATION_SCHEMA
        or audit_after.get("mandate_id") != str(team_run.mandate_id)
        or audit_after.get("mandate_version") != team_run.mandate_version
        or audit_after.get("runtime_binding_id") != str(team_run.runtime_binding_id)
        or audit_after.get("portfolio_snapshot_id") != str(snapshot.id)
        or audit_after.get("portfolio_snapshot_hash") != snapshot.content_hash
        or audit_after.get("result_counts") != expected_counts
        or audit_after.get("provider_calls") != 0
        or audit_after.get("catalog_gateway_calls") != catalog_gateway_calls
        or audit_after.get("customer_side_effects") != 0
        or audit_after.get("source_fetches") != 0
        or audit_after.get("page_publishes") != 0
        or audit_after.get("deliveries") != 0
    ):
        raise LiveOperationalIntegrityError("persisted materialization audit drifted")
    return LiveOperationalMaterializationResult(
        team_run_id=team_run.id,
        portfolio_snapshot_id=snapshot.id,
        assessment_ids=tuple(assessment.id for assessment in assessments),
        status_counts=dict(counts),
        product_count=len(items),
        full_snapshot_count=len(product_snapshots),
        gate_result_count=len(gates),
        created=False,
    )


@transaction.atomic
def _finalize(
    *,
    organization_id: UUID,
    actor_id: object,
    request_id: str,
    mandate_id: UUID,
    binding_id: UUID,
    operation_id: str,
    request_hash: str,
    request_document: Mapping[str, Any],
    claim_started_at: datetime,
    fence: _FrozenCatalogFence,
    fetched: Mapping[str, CatalogProductSnapshotV1],
    catalog_gateway_calls: Mapping[str, int],
    lock_read_only_rows: bool,
    allow_degraded_recovery: bool,
) -> LiveOperationalMaterializationResult:
    _require_operator(
        organization_id=organization_id,
        actor_id=actor_id,
        lock=lock_read_only_rows,
    )
    binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
        id=binding_id,
        organization_id=organization_id,
    )
    mandate = _read_scope_queryset(
        GrowthMandate.objects,
        lock=lock_read_only_rows,
    ).get(
        id=mandate_id,
        organization_id=organization_id,
    )
    locked_team = _read_scope_queryset(
        CompanyGrowthTeam.objects,
        lock=lock_read_only_rows,
    ).get(id=binding.team_id)
    binding._state.fields_cache["team"] = locked_team
    record = IdempotencyRecord.objects.select_for_update().get(
        organization_id=organization_id,
        logical_operation_id=operation_id,
    )
    if (
        record.operation_type != MATERIALIZATION_OPERATION
        or record.request_hash != request_hash
        or record.status != IdempotencyStatus.IN_PROGRESS
        or record.started_at != claim_started_at
        or record.target_entity_id is not None
        or record.execution_mode != ExecutionMode.LIVE
        or record.simulation
        or record.scenario_id is not None
    ):
        raise LiveOperationalIdempotencyConflict("materialization claim is no longer current")
    if (
        canonical_sha256(dict(request_document)) != request_hash
        or canonical_sha256(_request_document(mandate=mandate, binding=binding)) != request_hash
        or fence.request_hash != request_hash
    ):
        raise LiveOperationalIdempotencyConflict(
            "LIVE mandate or runtime binding changed before materialization commit"
        )
    link = _read_scope_queryset(
        CatalogOrganizationLink.objects,
        lock=lock_read_only_rows,
    ).get(id=fence.catalog_link_id)
    state = _read_scope_queryset(
        CatalogPortfolioSyncState.objects,
        lock=lock_read_only_rows,
    ).get(
        organization_id=organization_id,
        catalog_organization_link=link,
    )
    rows = list(
        _read_scope_queryset(
            PortfolioReadModel.objects,
            lock=lock_read_only_rows,
        )
        .filter(
            organization_id=organization_id,
            catalog_product_id__in=[product.product_id for product in fence.products],
        )
        .order_by("catalog_product_id")
    )
    evaluated_at = _database_now()
    _assert_fence_unchanged(
        fence=fence,
        mandate=mandate,
        binding=binding,
        link=link,
        state=state,
        rows=rows,
        checked_at=evaluated_at,
        allow_degraded_recovery=allow_degraded_recovery,
    )
    context = ReadinessContext(
        excluded_product_ids=frozenset(_strict_uuid_list_or_empty(mandate.excluded_product_ids)),
        allowed_regions=frozenset(mandate.allowed_regions),
        has_simulation_override=False,
        rule_bundle=RULE_BUNDLE,
        evaluated_at=evaluated_at,
    )
    decisions: dict[str, ReadinessDecision] = {}
    for product in fence.products:
        index_decision = evaluate_index_readiness(product, context=context)
        if index_decision.requires_full_snapshot:
            document = fetched.get(product.product_id)
            if document is None:
                raise LiveOperationalCatalogStale("required current ProductSnapshot is missing")
            if (
                document.catalog_product_id != product.product_id
                or document.snapshot_id != product.snapshot_id
                or document.snapshot_version != product.snapshot_version
                or document.sequence != product.sequence
                or document.content_hash != product.content_hash
            ):
                raise LiveOperationalCatalogStale("fetched ProductSnapshot no longer matches index")
            decisions[product.product_id] = evaluate_full_readiness(document, context=context)
        else:
            decisions[product.product_id] = index_decision

    portfolio_document = _portfolio_document(
        request_hash=request_hash,
        fence=fence,
        evaluated_at=evaluated_at,
    )
    team_run = TeamRun(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
        correlation_id=binding.correlation_id,
        team_id=binding.team_id,
        runtime_binding=binding,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=mandate,
        mandate_version=mandate.version,
        input_cursor=state.portfolio_cursor,
        limits={
            "product_count": len(fence.products),
            "provider_calls": 0,
            "catalog_gateway_calls": dict(catalog_gateway_calls),
            "customer_side_effects": 0,
            "source_fetches": 0,
            "page_publishes": 0,
            "deliveries": 0,
        },
        status=TeamRunStatus.RUNNING,
        outcome="",
        child_workflow_id=operation_id,
        child_workflow_run_id="",
        usage={
            "schema": MATERIALIZATION_SCHEMA,
            "request_hash": request_hash,
            "request": dict(request_document),
            "catalog_fence_hash": fence.fence_hash,
            "evaluated_at": evaluated_at.isoformat(),
            "portfolio_document": portfolio_document,
            "provider_calls": 0,
            "catalog_gateway_calls": dict(catalog_gateway_calls),
            "customer_side_effects": 0,
            "source_fetches": 0,
            "page_publishes": 0,
            "deliveries": 0,
        },
        result_refs=[],
        error_code="",
        deadline_at=evaluated_at + RUN_DEADLINE,
        started_at=evaluated_at,
    )
    team_run.full_clean()
    team_run.save()
    product_index = [product.model_dump(mode="json") for product in fence.products]
    portfolio = PortfolioSnapshot(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario=None,
        correlation_id=team_run.correlation_id,
        team_run=team_run,
        catalog_organization_link=link,
        catalog_cursor=state.portfolio_cursor,
        product_index=product_index,
        indexed_product_count=len(product_index),
        content_hash=canonical_sha256(portfolio_document),
        source_versions={
            "catalog_contract": link.contract_version,
            "readiness_rule_bundle": RULE_BUNDLE.value,
            "materialization_schema": MATERIALIZATION_SCHEMA,
            "catalog_fence_hash": fence.fence_hash,
            "evaluated_at": evaluated_at.isoformat(),
        },
    )
    portfolio.save()
    row_by_id = {str(row.catalog_product_id): row for row in rows}
    items: dict[str, PortfolioSnapshotItem] = {}
    for ordinal, product in enumerate(fence.products, start=1):
        row = row_by_id[product.product_id]
        item = PortfolioSnapshotItem(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario=None,
            correlation_id=team_run.correlation_id,
            portfolio_snapshot=portfolio,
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

    assessments: list[ProductPromotionAssessment] = []
    full_snapshot_count = 0
    gate_count = 0
    for product in fence.products:
        document = fetched.get(product.product_id)
        product_snapshot = None
        if document is not None:
            product_snapshot = _persist_product_snapshot(
                team_run=team_run,
                portfolio_snapshot=portfolio,
                item=items[product.product_id],
                document=document,
            )
            full_snapshot_count += 1
        decision = decisions[product.product_id]
        evidence_refs = list(product_snapshot.evidence_refs) if product_snapshot else []
        gates: list[ProductPromotionGateResult] = []
        for ordinal, gate in enumerate(_terminal_gates(decision), start=1):
            gate_document = _gate_document(
                team_run=team_run,
                portfolio_snapshot=portfolio,
                product=product,
                product_snapshot=product_snapshot,
                decision=decision,
                ordinal=ordinal,
                evaluated_at=evaluated_at,
            )
            gate_row = ProductPromotionGateResult(
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario=None,
                correlation_id=team_run.correlation_id,
                team_run=team_run,
                mandate=mandate,
                mandate_version=mandate.version,
                portfolio_snapshot=portfolio,
                catalog_product_id=UUID(product.product_id),
                catalog_snapshot_id=UUID(product.snapshot_id),
                catalog_snapshot_version=product.snapshot_version,
                index_content_hash=product.content_hash,
                product_snapshot=product_snapshot,
                assessment_version=1,
                ordinal=ordinal,
                stage=decision.stage.value,
                gate_code=gate.gate_code,
                outcome=gate.outcome.value,
                reason_codes=list(gate.reason_codes),
                evidence_refs=evidence_refs,
                source_artifact_ids=[],
                rule_bundle_version=RULE_BUNDLE.value,
                content_hash=canonical_sha256(gate_document),
            )
            gate_row.save()
            gates.append(gate_row)
        assessment_document = _assessment_document(
            team_run=team_run,
            portfolio_snapshot=portfolio,
            product=product,
            product_snapshot=product_snapshot,
            decision=decision,
            gate_hashes=[gate.content_hash for gate in gates],
            evaluated_at=evaluated_at,
        )
        assessment = ProductPromotionAssessment(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario=None,
            correlation_id=team_run.correlation_id,
            team_run=team_run,
            mandate=mandate,
            mandate_version=mandate.version,
            portfolio_snapshot=portfolio,
            catalog_product_id=UUID(product.product_id),
            catalog_snapshot_id=UUID(product.snapshot_id),
            catalog_snapshot_version=product.snapshot_version,
            index_content_hash=product.content_hash,
            product_snapshot=product_snapshot,
            assessment_version=1,
            gate_result_ids=[str(gate.id) for gate in gates],
            status=decision.status.value,
            reason_codes=_reason_codes(decision),
            evidence_refs=evidence_refs,
            source_artifact_ids=[],
            rule_bundle_version=RULE_BUNDLE.value,
            content_hash=canonical_sha256(assessment_document),
        )
        assessment.save()
        assessments.append(assessment)
        gate_count += len(gates)

    status_counts = Counter(assessment.status for assessment in assessments)
    team_run.portfolio_snapshot_id = portfolio.id
    team_run.status = TeamRunStatus.COMPLETED
    team_run.outcome = TeamRunOutcome.PROGRESSED
    team_run.result_refs = [
        f"portfolio-snapshot:{portfolio.id}",
        *[f"product-promotion-assessment:{assessment.id}" for assessment in assessments],
    ]
    team_run.completed_at = evaluated_at
    team_run.full_clean()
    team_run.save(
        update_fields=[
            "portfolio_snapshot_id",
            "status",
            "outcome",
            "result_refs",
            "completed_at",
            "updated_at",
        ]
    )
    AuditEvent.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor_id),
        action="portfolio.live_operational_materialized",
        entity_type="TeamRun",
        entity_id=team_run.id,
        before=None,
        after={
            "schema": MATERIALIZATION_SCHEMA,
            "mandate_id": str(mandate.id),
            "mandate_version": mandate.version,
            "runtime_binding_id": str(binding.id),
            "portfolio_snapshot_id": str(portfolio.id),
            "portfolio_snapshot_hash": portfolio.content_hash,
            "result_counts": {
                "products": len(fence.products),
                "full_snapshots": full_snapshot_count,
                "gates": gate_count,
                "assessments": len(assessments),
                "by_status": dict(status_counts),
            },
            "provider_calls": 0,
            "catalog_gateway_calls": dict(catalog_gateway_calls),
            "customer_side_effects": 0,
            "source_fetches": 0,
            "page_publishes": 0,
            "deliveries": 0,
        },
        request_id=request_id,
    )
    record.status = IdempotencyStatus.SUCCEEDED
    record.target_entity_id = team_run.id
    record.result_ref = f"team-run:{team_run.id}"
    record.error_code = ""
    record.completed_at = evaluated_at
    record.save(
        update_fields=[
            "status",
            "target_entity_id",
            "result_ref",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )
    return LiveOperationalMaterializationResult(
        team_run_id=team_run.id,
        portfolio_snapshot_id=portfolio.id,
        assessment_ids=tuple(assessment.id for assessment in assessments),
        status_counts=dict(status_counts),
        product_count=len(fence.products),
        full_snapshot_count=full_snapshot_count,
        gate_result_count=gate_count,
        created=True,
    )


def _get_catalog_link(*, organization_id: UUID) -> CatalogOrganizationLink:
    try:
        return CatalogOrganizationLink.objects.get(
            organization_id=organization_id,
            status=CatalogLinkStatus.ACTIVE,
            contract_version="1.0",
        )
    except CatalogOrganizationLink.DoesNotExist as exc:
        raise LiveOperationalCatalogStale("organization has no active Catalog 1.0 link") from exc


@transaction.atomic
def _claim_operation(
    *,
    organization: Organization,
    actor,
    mandate_id: UUID | str,
    binding_id: UUID | str,
    idempotency_key: str,
    lock_read_only_rows: bool,
    allow_degraded_recovery: bool,
) -> _ClaimedOperation:
    actor_id = getattr(actor, "id", None)
    _require_operator(
        organization_id=organization.id,
        actor_id=actor_id,
        lock=lock_read_only_rows,
    )
    try:
        binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
            id=binding_id,
            organization_id=organization.id,
        )
        mandate = _read_scope_queryset(
            GrowthMandate.objects,
            lock=lock_read_only_rows,
        ).get(
            id=mandate_id,
            organization_id=organization.id,
        )
    except (GrowthMandate.DoesNotExist, TeamRuntimeBinding.DoesNotExist) as exc:
        raise LiveOperationalScopeError(
            "mandate or runtime binding is unavailable in this organization"
        ) from exc
    locked_team = _read_scope_queryset(
        CompanyGrowthTeam.objects,
        lock=lock_read_only_rows,
    ).get(id=binding.team_id)
    binding._state.fields_cache["team"] = locked_team
    checked_at = _database_now()
    request = _request_document(mandate=mandate, binding=binding)
    request_hash = canonical_sha256(request)
    normalized_key = _canonical_idempotency_key(idempotency_key)
    operation = _operation_id(
        organization_id=organization.id,
        idempotency_key=normalized_key,
    )
    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(organization_id=organization.id, idempotency_key=normalized_key)
        .first()
    )
    if record is None:
        _assert_binding_scope(
            binding,
            mandate=mandate,
            checked_at=checked_at,
            allow_degraded_recovery=allow_degraded_recovery,
        )
        record = IdempotencyRecord.objects.create(
            organization_id=organization.id,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=binding.correlation_id,
            simulation=False,
            scenario_id=None,
            logical_operation_id=operation,
            action_version=1,
            idempotency_key=normalized_key,
            operation_type=MATERIALIZATION_OPERATION,
            target_entity_type="TeamRun",
            target_entity_id=None,
            request_hash=request_hash,
            status=IdempotencyStatus.IN_PROGRESS,
            result_ref="",
            error_code="",
            started_at=checked_at,
            completed_at=None,
            expires_at=checked_at + IDEMPOTENCY_LEASE,
        )
        return _ClaimedOperation(
            mandate_id=mandate.id,
            binding_id=binding.id,
            operation_id=operation,
            request_hash=request_hash,
            request_document=request,
            claim_started_at=checked_at,
            replay=None,
        )
    if (
        record.logical_operation_id != operation
        or record.action_version != 1
        or record.operation_type != MATERIALIZATION_OPERATION
        or record.target_entity_type != "TeamRun"
        or record.request_hash != request_hash
        or record.execution_mode != ExecutionMode.LIVE
        or record.simulation
        or record.scenario_id is not None
    ):
        raise LiveOperationalIdempotencyConflict("idempotency key is bound to another request")
    if record.status == IdempotencyStatus.SUCCEEDED:
        replay = _existing_result(
            organization_id=organization.id,
            operation_id=operation,
            request_hash=request_hash,
        )
        if (
            replay is None
            or record.target_entity_id != replay.team_run_id
            or record.result_ref != f"team-run:{replay.team_run_id}"
        ):
            raise LiveOperationalIntegrityError("idempotency result does not match TeamRun")
        return _ClaimedOperation(
            mandate_id=mandate.id,
            binding_id=binding.id,
            operation_id=operation,
            request_hash=request_hash,
            request_document=request,
            claim_started_at=record.started_at,
            replay=replay,
        )
    _assert_binding_scope(
        binding,
        mandate=mandate,
        checked_at=checked_at,
        allow_degraded_recovery=allow_degraded_recovery,
    )
    if (
        record.status == IdempotencyStatus.IN_PROGRESS
        and record.expires_at is not None
        and record.expires_at > checked_at
    ):
        raise LiveOperationalInProgress("materialization for this idempotency key is in progress")
    record.status = IdempotencyStatus.IN_PROGRESS
    record.target_entity_id = None
    record.result_ref = ""
    record.error_code = ""
    record.started_at = checked_at
    record.completed_at = None
    record.expires_at = checked_at + IDEMPOTENCY_LEASE
    record.save(
        update_fields=[
            "status",
            "target_entity_id",
            "result_ref",
            "error_code",
            "started_at",
            "completed_at",
            "expires_at",
            "updated_at",
        ]
    )
    return _ClaimedOperation(
        mandate_id=mandate.id,
        binding_id=binding.id,
        operation_id=operation,
        request_hash=request_hash,
        request_document=request,
        claim_started_at=checked_at,
        replay=None,
    )


@transaction.atomic
def _mark_operation_failed(
    *,
    organization_id: UUID,
    operation_id: str,
    request_hash: str,
    claim_started_at: datetime,
    exc,
) -> None:
    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            logical_operation_id=operation_id,
            request_hash=request_hash,
            started_at=claim_started_at,
            operation_type=MATERIALIZATION_OPERATION,
            status=IdempotencyStatus.IN_PROGRESS,
        )
        .first()
    )
    if record is None:
        return
    completed_at = _database_now()
    record.status = IdempotencyStatus.FAILED
    record.error_code = str(getattr(exc, "error_code", type(exc).__name__))[:120]
    record.completed_at = completed_at
    record.save(update_fields=["status", "error_code", "completed_at", "updated_at"])


async def materialize_live_operational_product_truth(
    *,
    organization: Organization,
    actor,
    mandate_id: UUID | str,
    runtime_binding_id: UUID | str,
    idempotency_key: str,
    request_id: str,
    gateway: CatalogPortfolioGateway,
    refresh_catalog_projection: bool = True,
    allow_degraded_recovery: bool = False,
) -> LiveOperationalMaterializationResult:
    """Create a fresh standard LIVE product-truth graph with zero customer effects."""

    claimed = await sync_to_async(
        _claim_operation,
        thread_sensitive=True,
    )(
        organization=organization,
        actor=actor,
        mandate_id=mandate_id,
        binding_id=runtime_binding_id,
        idempotency_key=idempotency_key,
        lock_read_only_rows=refresh_catalog_projection,
        allow_degraded_recovery=allow_degraded_recovery,
    )
    if claimed.replay is not None:
        return claimed.replay
    counted_gateway = _CountingCatalogGateway(gateway)
    try:
        link = await sync_to_async(_get_catalog_link, thread_sensitive=True)(
            organization_id=organization.id
        )
        if refresh_catalog_projection:
            await reconcile_catalog_portfolio(
                catalog_organization_link=link,
                gateway=counted_gateway,
            )
            await poll_catalog_product_events(
                catalog_organization_link=link,
                gateway=counted_gateway,
                project_team_wake=False,
            )
        fence = await sync_to_async(_freeze_catalog_fence, thread_sensitive=True)(
            organization_id=organization.id,
            actor_id=actor.id,
            mandate_id=claimed.mandate_id,
            binding_id=claimed.binding_id,
            expected_request_hash=claimed.request_hash,
            lock_read_only_rows=refresh_catalog_projection,
            allow_degraded_recovery=allow_degraded_recovery,
        )
        fetched: dict[str, CatalogProductSnapshotV1] = {}
        for product, decision in zip(fence.products, fence.index_decisions, strict=True):
            if not decision.requires_full_snapshot:
                continue
            fetched[product.product_id] = await fetch_verified_product_snapshot(
                counted_gateway,
                catalog_organization_id=fence.catalog_organization_id,
                snapshot_id=product.snapshot_id,
                expected_content_hash=product.content_hash,
                expected_product_id=product.product_id,
            )
        if refresh_catalog_projection:
            await poll_catalog_product_events(
                catalog_organization_link=link,
                gateway=counted_gateway,
                project_team_wake=False,
            )
        refreshed_fence = await sync_to_async(_freeze_catalog_fence, thread_sensitive=True)(
            organization_id=organization.id,
            actor_id=actor.id,
            mandate_id=claimed.mandate_id,
            binding_id=claimed.binding_id,
            expected_request_hash=claimed.request_hash,
            lock_read_only_rows=refresh_catalog_projection,
            allow_degraded_recovery=allow_degraded_recovery,
        )
        _assert_second_drain_preserved_identity(initial=fence, refreshed=refreshed_fence)
        return await sync_to_async(_finalize, thread_sensitive=True)(
            organization_id=organization.id,
            actor_id=actor.id,
            request_id=request_id,
            mandate_id=claimed.mandate_id,
            binding_id=claimed.binding_id,
            operation_id=claimed.operation_id,
            request_hash=claimed.request_hash,
            request_document=claimed.request_document,
            claim_started_at=claimed.claim_started_at,
            fence=refreshed_fence,
            fetched=fetched,
            catalog_gateway_calls=counted_gateway.snapshot(),
            lock_read_only_rows=refresh_catalog_projection,
            allow_degraded_recovery=allow_degraded_recovery,
        )
    except BaseException as exc:
        with suppress(Exception):
            await sync_to_async(_mark_operation_failed, thread_sensitive=True)(
                organization_id=organization.id,
                operation_id=claimed.operation_id,
                request_hash=claimed.request_hash,
                claim_started_at=claimed.claim_started_at,
                exc=exc,
            )
        raise


__all__ = [
    "LiveOperationalCatalogStale",
    "LiveOperationalIdempotencyConflict",
    "LiveOperationalInProgress",
    "LiveOperationalIntegrityError",
    "LiveOperationalMaterializationError",
    "LiveOperationalMaterializationResult",
    "LiveOperationalPermissionDenied",
    "LiveOperationalScopeError",
    "materialize_live_operational_product_truth",
]
