"""The single Activity and production Catalog port for product-truth preparation.

The production port is intentionally narrow: it resolves and revalidates the
frozen Django scope, opens only the signed Catalog read gateway, calls the
existing operational materialization service, closes the HTTP client, and
re-reads PostgreSQL to emit one ref-only receipt.  It has no imports from the
Search, SourceFetch, page, channel, or delivery provider stacks.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from temporalio import activity
from temporalio.exceptions import ApplicationError

from audit.models import AuditEvent
from organizations.models import Membership, Organization, OrganizationRole
from portfolio.http_gateway import catalog_portfolio_gateway_from_settings
from portfolio.live_operational_services import (
    MATERIALIZATION_SCHEMA,
    LiveOperationalIdempotencyConflict,
    LiveOperationalIntegrityError,
    LiveOperationalMaterializationResult,
    LiveOperationalPermissionDenied,
    LiveOperationalScopeError,
    materialize_live_operational_product_truth,
)
from portfolio.models import (
    PortfolioSnapshot,
    ProductPromotionAssessment,
    ProductPromotionStatus,
)
from team_runtime.models import TeamRun, TeamRunStatus, TeamRuntimeBinding
from teams.models import GrowthMandate

from .live_research_official_document_authority import (
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1,
    OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1,
    resolve_live_research_official_authorities_v1,
)
from .live_research_product_truth_contracts import (
    LiveResearchCatalogCallCountsV1,
    LiveResearchProductTruthAssessmentReceiptV1,
    LiveResearchProductTruthExcludedCountsV1,
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthRunInputV1,
    LiveResearchProductTruthStatusCountsV1,
    live_research_product_truth_input_hash_v1,
)
from .live_research_product_truth_names import (
    MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1,
)
from .portfolio_django_port import mandate_content_hash


class LiveResearchProductTruthBoundaryError(RuntimeError):
    """A deterministic frozen-lineage or persisted-receipt violation."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class LiveResearchProductTruthPortV1(Protocol):
    async def materialize(
        self,
        run_input: LiveResearchProductTruthRunInputV1,
    ) -> LiveResearchProductTruthReceiptV1: ...


@dataclass(frozen=True, slots=True)
class _ResolvedProductTruthScope:
    organization: Organization
    actor: _ProductTruthActorRef
    operator_authorization: str
    mandate_id: UUID
    runtime_binding_id: UUID


@dataclass(frozen=True, slots=True)
class _ProductTruthActorRef:
    """The operational service needs only the already-authorized actor PK."""

    id: object


def _uuid_ref(value: str, *, prefix: str, field: str) -> UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_REF_INVALID",
            f"{field} has the wrong namespace",
        )
    try:
        parsed = UUID(value.removeprefix(marker))
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_REF_INVALID",
            f"{field} is not a canonical UUID ref",
        ) from exc
    if value != f"{prefix}:{parsed}":
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_REF_INVALID",
            f"{field} is not canonical",
        )
    return parsed


def _mandate_id(run_input: LiveResearchProductTruthRunInputV1) -> UUID:
    marker = "growth-mandate:"
    suffix = f":v{run_input.mandate_version}"
    if not run_input.mandate_ref.startswith(marker) or not run_input.mandate_ref.endswith(suffix):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_MANDATE_REF_INVALID",
            "mandate_ref does not carry its frozen version",
        )
    body = run_input.mandate_ref[len(marker) : -len(suffix)]
    try:
        mandate_id = UUID(body)
    except (TypeError, ValueError) as exc:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_MANDATE_REF_INVALID",
            "mandate_ref does not contain a UUID",
        ) from exc
    if run_input.mandate_ref != f"growth-mandate:{mandate_id}:v{run_input.mandate_version}":
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_MANDATE_REF_INVALID",
            "mandate_ref is not canonical",
        )
    return mandate_id


def _user_id_ref(value: str, *, field: str) -> object:
    marker = "user:"
    if not value.startswith(marker):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_REF_INVALID",
            f"{field} has the wrong namespace",
        )
    body = value.removeprefix(marker)
    if body.isdigit() and body == str(int(body)) and int(body) >= 1:
        return int(body)
    try:
        parsed = UUID(body)
    except (TypeError, ValueError) as exc:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_REF_INVALID",
            f"{field} is not a canonical user primary-key ref",
        ) from exc
    if value != f"user:{parsed}":
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_REF_INVALID",
            f"{field} is not canonical",
        )
    return parsed


def _assert_mandate_official_document_authority(
    mandate: GrowthMandate,
    run_input: LiveResearchProductTruthRunInputV1,
) -> None:
    """Re-read the exact Mandate authority before and after Catalog materialization."""

    frozen = run_input.official_public_document_fetch_authority
    frozen_hash = run_input.official_public_document_fetch_authority_hash
    frozen_cycle = run_input.official_research_cycle_authority
    frozen_cycle_hash = run_input.official_research_cycle_authority_hash
    has_scope_authority = isinstance(mandate.portfolio_scope, dict) and (
        OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1 in mandate.portfolio_scope
        or OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1 in mandate.portfolio_scope
    )
    if frozen is None:
        if (
            has_scope_authority
            or frozen_hash is not None
            or frozen_cycle is not None
            or frozen_cycle_hash is not None
        ):
            raise LiveResearchProductTruthBoundaryError(
                "LIVE_PRODUCT_TRUTH_OFFICIAL_DOCUMENT_AUTHORITY_DRIFTED",
                "Mandate official-document authority is not frozen in ProductTruth input",
            )
        return
    try:
        current, current_cycle = resolve_live_research_official_authorities_v1(
            mandate.portfolio_scope
        )
    except ValueError as exc:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_OFFICIAL_DOCUMENT_AUTHORITY_INVALID",
            "Mandate official-document authority is not the closed v1 scope",
        ) from exc
    if current != frozen or current.content_hash != frozen_hash:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_OFFICIAL_DOCUMENT_AUTHORITY_DRIFTED",
            "Mandate official-document authority changed after Team authorization",
        )
    if (
        current_cycle != frozen_cycle
        or (current_cycle.content_hash if current_cycle is not None else None) != frozen_cycle_hash
    ):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_OFFICIAL_CYCLE_AUTHORITY_DRIFTED",
            "Mandate official research cycle authority changed after Team authorization",
        )


@transaction.atomic
def _resolve_product_truth_scope(
    run_input: LiveResearchProductTruthRunInputV1,
) -> _ResolvedProductTruthScope:
    organization_id = _uuid_ref(
        run_input.organization_id,
        prefix="organization",
        field="organization_id",
    )
    team_id = _uuid_ref(run_input.team_id, prefix="company-growth-team", field="team_id")
    binding_id = _uuid_ref(
        run_input.runtime_binding_id,
        prefix="runtime-binding",
        field="runtime_binding_id",
    )
    _uuid_ref(
        run_input.requesting_team_run_ref,
        prefix="team-run",
        field="requesting_team_run_ref",
    )
    mandate_id = _mandate_id(run_input)
    try:
        binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
            id=binding_id,
            organization_id=organization_id,
        )
        organization = Organization.objects.get(id=organization_id)
        mandate = GrowthMandate.objects.get(
            id=mandate_id,
            organization_id=organization_id,
        )
    except (
        Organization.DoesNotExist,
        GrowthMandate.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
    ) as exc:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_SCOPE_NOT_FOUND",
            "frozen organization, mandate, or runtime binding is unavailable",
        ) from exc

    if (
        mandate.company_growth_team_id != team_id
        or binding.team_id != team_id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.version != run_input.mandate_version
        or binding.activation_epoch != run_input.activation_epoch
        or binding.generation != run_input.binding_generation
        or mandate_content_hash(mandate) != run_input.mandate_content_hash
    ):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_FROZEN_SCOPE_DRIFTED",
            "organization/team/binding/mandate/version/hash no longer match the frozen input",
        )
    _assert_mandate_official_document_authority(mandate, run_input)

    if run_input.authorized_operator_ref is None:
        actor_id = mandate.activated_by_id
        actor_source = "Mandate activator"
        operator_authorization = "MANDATE_ACTIVATOR"
    else:
        actor_id = _user_id_ref(
            run_input.authorized_operator_ref,
            field="authorized_operator_ref",
        )
        actor_source = "explicit operator"
        operator_authorization = "AUTHORIZED_OPERATOR"
    if actor_id is None:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_OPERATOR_UNAVAILABLE",
            f"{actor_source} is unavailable",
        )
    if not Membership.objects.filter(
        organization_id=organization_id,
        user_id=actor_id,
        is_active=True,
        role__in=(OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR),
    ).exists():
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_OPERATOR_UNAUTHORIZED",
            f"{actor_source} is not an active Admin or Operator",
        )
    return _ResolvedProductTruthScope(
        organization=organization,
        actor=_ProductTruthActorRef(id=actor_id),
        operator_authorization=operator_authorization,
        mandate_id=mandate.id,
        runtime_binding_id=binding.id,
    )


def _materialization_idempotency_key(
    run_input: LiveResearchProductTruthRunInputV1,
) -> str:
    return f"live-research-product-truth:{live_research_product_truth_input_hash_v1(run_input)}"


def _materialization_operation_id(
    run_input: LiveResearchProductTruthRunInputV1,
) -> str:
    organization_id = _uuid_ref(
        run_input.organization_id,
        prefix="organization",
        field="organization_id",
    )
    digest = hashlib.sha256(_materialization_idempotency_key(run_input).encode()).hexdigest()
    return f"live-product-truth:{organization_id}:{digest}"


def _zero_customer_effects(team_run: TeamRun) -> bool:
    zero_fields = (
        "provider_calls",
        "customer_side_effects",
        "source_fetches",
        "page_publishes",
        "deliveries",
    )
    return all(team_run.usage.get(field) == 0 for field in zero_fields) and all(
        team_run.limits.get(field) == 0 for field in zero_fields
    )


@transaction.atomic
def _receipt_from_latest_materialization(
    *,
    run_input: LiveResearchProductTruthRunInputV1,
    result: LiveOperationalMaterializationResult,
) -> LiveResearchProductTruthReceiptV1:
    organization_id = _uuid_ref(
        run_input.organization_id,
        prefix="organization",
        field="organization_id",
    )
    team_id = _uuid_ref(run_input.team_id, prefix="company-growth-team", field="team_id")
    binding_id = _uuid_ref(
        run_input.runtime_binding_id,
        prefix="runtime-binding",
        field="runtime_binding_id",
    )
    mandate_id = _mandate_id(run_input)
    try:
        binding = TeamRuntimeBinding.objects.select_for_update(of=("self",)).get(
            id=binding_id,
            organization_id=organization_id,
        )
        mandate = GrowthMandate.objects.get(
            id=mandate_id,
            organization_id=organization_id,
        )
        team_run = TeamRun.objects.get(
            id=result.team_run_id,
            organization_id=organization_id,
        )
        portfolio = PortfolioSnapshot.objects.get(
            id=result.portfolio_snapshot_id,
            organization_id=organization_id,
        )
    except (
        TeamRuntimeBinding.DoesNotExist,
        GrowthMandate.DoesNotExist,
        TeamRun.DoesNotExist,
        PortfolioSnapshot.DoesNotExist,
    ) as exc:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_RECEIPT_GRAPH_MISSING",
            "materialization result refs cannot be resolved",
        ) from exc

    latest = (
        TeamRun.objects.filter(
            organization_id=organization_id,
            team_id=team_id,
            runtime_binding_id=binding_id,
            mandate_id=mandate_id,
            mandate_version=run_input.mandate_version,
            execution_mode="LIVE",
            simulation=False,
            status=TeamRunStatus.COMPLETED,
            usage__schema=MATERIALIZATION_SCHEMA,
        )
        .order_by("-completed_at", "-created_at", "-id")
        .first()
    )
    if latest is None or latest.id != team_run.id:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_NOT_LATEST_MATERIALIZATION",
            "receipt does not belong to the latest materialization for this binding and mandate",
        )

    assessments = list(
        ProductPromotionAssessment.objects.filter(
            portfolio_snapshot_id=portfolio.id,
            team_run_id=team_run.id,
            organization_id=organization_id,
            mandate_id=mandate_id,
            mandate_version=run_input.mandate_version,
            execution_mode="LIVE",
            simulation=False,
            assessment_version=1,
        ).order_by("catalog_product_id")
    )
    assessment_ids = tuple(item.id for item in assessments)
    allowed_product_ids = tuple(
        sorted(str(UUID(str(value))) for value in mandate.allowed_product_ids)
    )
    assessment_product_ids = tuple(sorted(str(item.catalog_product_id) for item in assessments))
    expected_result_refs = [
        f"portfolio-snapshot:{portfolio.id}",
        *[f"product-promotion-assessment:{item.id}" for item in assessments],
    ]
    effective_actor_id = (
        mandate.activated_by_id
        if run_input.authorized_operator_ref is None
        else _user_id_ref(
            run_input.authorized_operator_ref,
            field="authorized_operator_ref",
        )
    )
    materialization_audits = list(
        AuditEvent.objects.filter(
            organization_id=organization_id,
            execution_mode="LIVE",
            action="portfolio.live_operational_materialized",
            entity_type="TeamRun",
            entity_id=team_run.id,
        )
    )
    _assert_mandate_official_document_authority(mandate, run_input)
    if (
        binding.team_id != team_id
        or binding.mandate_id != mandate_id
        or binding.mandate_version != run_input.mandate_version
        or binding.activation_epoch != run_input.activation_epoch
        or binding.generation != run_input.binding_generation
        or mandate.company_growth_team_id != team_id
        or mandate_content_hash(mandate) != run_input.mandate_content_hash
        or team_run.team_id != team_id
        or team_run.runtime_binding_id != binding.id
        or team_run.mandate_id != mandate.id
        or team_run.mandate_version != mandate.version
        or team_run.status != TeamRunStatus.COMPLETED
        or team_run.child_workflow_id != _materialization_operation_id(run_input)
        or team_run.portfolio_snapshot_id != portfolio.id
        or portfolio.team_run_id != team_run.id
        or portfolio.indexed_product_count != result.product_count
        or len(assessments) != result.product_count
        or assessment_ids != result.assessment_ids
        or assessment_product_ids != allowed_product_ids
        or team_run.result_refs != expected_result_refs
        or not _zero_customer_effects(team_run)
        or result.customer_side_effects
        or result.source_fetch_count != 0
        or result.page_publish_count != 0
        or result.delivery_count != 0
        or len(materialization_audits) != 1
        or materialization_audits[0].actor_id != str(effective_actor_id)
    ):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_RECEIPT_LINEAGE_DRIFTED",
            "materialization graph is not one immutable zero-side-effect lineage",
        )

    observed_counts = Counter(item.status for item in assessments)
    normalized_counts = {
        ProductPromotionStatus.READY: observed_counts[ProductPromotionStatus.READY],
        ProductPromotionStatus.NOT_READY: observed_counts[ProductPromotionStatus.NOT_READY],
        ProductPromotionStatus.REVIEW_REQUIRED: observed_counts[
            ProductPromotionStatus.REVIEW_REQUIRED
        ],
    }
    if any(
        int(result.status_counts.get(status, 0)) != count
        for status, count in normalized_counts.items()
    ) or sum(int(value) for value in result.status_counts.values()) != len(assessments):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_STATUS_COUNTS_DRIFTED",
            "materialization result status counts do not match persisted assessments",
        )

    catalog_calls = team_run.usage.get("catalog_gateway_calls")
    expected_call_keys = {
        "fetch_portfolio_page",
        "fetch_product_snapshot",
        "fetch_product_evidence",
        "fetch_product_event_page",
        "total",
    }
    if not isinstance(catalog_calls, dict) or set(catalog_calls) != expected_call_keys:
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_CATALOG_ACCOUNTING_INVALID",
            "persisted Catalog call accounting is incomplete",
        )

    status_counts = LiveResearchProductTruthStatusCountsV1(
        ready=normalized_counts[ProductPromotionStatus.READY],
        not_ready=normalized_counts[ProductPromotionStatus.NOT_READY],
        review_required=normalized_counts[ProductPromotionStatus.REVIEW_REQUIRED],
    )
    admitted = status_counts.ready > 0
    return LiveResearchProductTruthReceiptV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        requesting_team_run_ref=run_input.requesting_team_run_ref,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        official_public_document_fetch_authority=(
            run_input.official_public_document_fetch_authority
        ),
        official_public_document_fetch_authority_hash=(
            run_input.official_public_document_fetch_authority_hash
        ),
        official_research_cycle_authority=(run_input.official_research_cycle_authority),
        official_research_cycle_authority_hash=(run_input.official_research_cycle_authority_hash),
        effective_operator_ref=f"user:{effective_actor_id}",
        operator_authorization=(
            "MANDATE_ACTIVATOR"
            if run_input.authorized_operator_ref is None
            else "AUTHORIZED_OPERATOR"
        ),
        materialization_team_run_ref=f"team-run:{team_run.id}",
        portfolio_snapshot_ref=f"portfolio-snapshot:{portfolio.id}",
        portfolio_snapshot_hash=portfolio.content_hash,
        assessments=tuple(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref=f"product-promotion-assessment:{item.id}",
                content_hash=item.content_hash,
                status=item.status,
            )
            for item in assessments
        ),
        status_counts=status_counts,
        excluded_counts=LiveResearchProductTruthExcludedCountsV1(
            not_ready=status_counts.not_ready,
            review_required=status_counts.review_required,
        ),
        ready_product_count=status_counts.ready,
        catalog_product_count=len(assessments),
        catalog_calls=LiveResearchCatalogCallCountsV1.model_validate(catalog_calls),
        portfolio_admitted=admitted,
        reason_codes=(
            ("LIVE_PRODUCT_TRUTH_READY",) if admitted else ("LIVE_PRODUCT_TRUTH_ZERO_READY",)
        ),
    )


class DjangoCatalogLiveResearchProductTruthPortV1:
    """Production adapter using only the configured signed Catalog read API."""

    def __init__(
        self,
        *,
        gateway_factory: Callable[[], object] = catalog_portfolio_gateway_from_settings,
    ) -> None:
        self._gateway_factory = gateway_factory

    async def materialize(
        self,
        run_input: LiveResearchProductTruthRunInputV1,
    ) -> LiveResearchProductTruthReceiptV1:
        scope = await sync_to_async(
            _resolve_product_truth_scope,
            thread_sensitive=True,
        )(run_input)
        digest = live_research_product_truth_input_hash_v1(run_input)
        idempotency_key = _materialization_idempotency_key(run_input)
        gateway = self._gateway_factory()
        try:
            result = await materialize_live_operational_product_truth(
                organization=scope.organization,
                actor=scope.actor,
                mandate_id=scope.mandate_id,
                runtime_binding_id=scope.runtime_binding_id,
                idempotency_key=idempotency_key,
                request_id=f"temporal-live-product-truth-{digest[:32]}",
                gateway=gateway,
                refresh_catalog_projection=False,
                allow_degraded_recovery=True,
            )
            # An exact service replay performs the service's full canonical DB
            # integrity audit without issuing a second Catalog call.
            replay = await materialize_live_operational_product_truth(
                organization=scope.organization,
                actor=scope.actor,
                mandate_id=scope.mandate_id,
                runtime_binding_id=scope.runtime_binding_id,
                idempotency_key=idempotency_key,
                request_id=f"temporal-live-product-truth-{digest[:32]}",
                gateway=gateway,
                refresh_catalog_projection=False,
                allow_degraded_recovery=True,
            )
            if (
                replay.team_run_id != result.team_run_id
                or replay.portfolio_snapshot_id != result.portfolio_snapshot_id
                or replay.assessment_ids != result.assessment_ids
                or replay.status_counts != result.status_counts
                or replay.product_count != result.product_count
            ):
                raise LiveResearchProductTruthBoundaryError(
                    "LIVE_PRODUCT_TRUTH_SERVICE_REPLAY_DRIFTED",
                    "operational materialization replay returned a different graph",
                )
        finally:
            close = getattr(gateway, "aclose", None)
            if close is None or not callable(close):
                raise LiveResearchProductTruthBoundaryError(
                    "LIVE_PRODUCT_TRUTH_CATALOG_CLIENT_NOT_CLOSABLE",
                    "Catalog gateway must expose an async close operation",
                )
            await close()
        return await sync_to_async(
            _receipt_from_latest_materialization,
            thread_sensitive=True,
        )(run_input=run_input, result=result)


def assert_live_research_product_truth_receipt_scope_v1(
    run_input: LiveResearchProductTruthRunInputV1,
    receipt: LiveResearchProductTruthReceiptV1,
) -> None:
    if (
        receipt.organization_id != run_input.organization_id
        or receipt.team_id != run_input.team_id
        or receipt.runtime_binding_id != run_input.runtime_binding_id
        or receipt.requesting_team_run_ref != run_input.requesting_team_run_ref
        or receipt.activation_epoch != run_input.activation_epoch
        or receipt.binding_generation != run_input.binding_generation
        or receipt.mandate_ref != run_input.mandate_ref
        or receipt.mandate_version != run_input.mandate_version
        or receipt.mandate_content_hash != run_input.mandate_content_hash
        or receipt.official_public_document_fetch_authority
        != run_input.official_public_document_fetch_authority
        or receipt.official_public_document_fetch_authority_hash
        != run_input.official_public_document_fetch_authority_hash
        or receipt.official_research_cycle_authority != run_input.official_research_cycle_authority
        or receipt.official_research_cycle_authority_hash
        != run_input.official_research_cycle_authority_hash
        or (
            run_input.authorized_operator_ref is None
            and receipt.operator_authorization != "MANDATE_ACTIVATOR"
        )
        or (
            run_input.authorized_operator_ref is not None
            and (
                receipt.effective_operator_ref != run_input.authorized_operator_ref
                or receipt.operator_authorization != "AUTHORIZED_OPERATOR"
            )
        )
        or receipt.customer_side_effect_count != 0
        or receipt.search_provider_call_count != 0
        or receipt.source_fetch_count != 0
        or receipt.page_publish_count != 0
        or receipt.provider_send_count != 0
        or receipt.external_write_count != 0
    ):
        raise LiveResearchProductTruthBoundaryError(
            "LIVE_PRODUCT_TRUTH_ACTIVITY_RECEIPT_DRIFTED",
            "product-truth receipt crossed its immutable LIVE scope",
        )


class LiveResearchProductTruthActivitiesV1:
    """Temporal adapter for the lane's only Activity."""

    def __init__(self, port: LiveResearchProductTruthPortV1) -> None:
        self._port = port

    @activity.defn(name=MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1)
    async def materialize(
        self,
        run_input: LiveResearchProductTruthRunInputV1,
    ) -> LiveResearchProductTruthReceiptV1:
        try:
            receipt = await self._port.materialize(run_input)
            assert_live_research_product_truth_receipt_scope_v1(run_input, receipt)
            return receipt
        except (
            LiveResearchProductTruthBoundaryError,
            LiveOperationalPermissionDenied,
            LiveOperationalScopeError,
            LiveOperationalIdempotencyConflict,
            LiveOperationalIntegrityError,
        ) as exc:
            error_code = getattr(exc, "error_code", type(exc).__name__)
            raise ApplicationError(
                str(exc),
                type=str(error_code),
                non_retryable=True,
            ) from exc

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.materialize,)


class InMemoryLiveResearchProductTruthPortV1:
    """Injected zero-I/O port used only by Workflow/replay tests."""

    def __init__(self, receipt: LiveResearchProductTruthReceiptV1) -> None:
        self._receipt = receipt
        self.calls: list[LiveResearchProductTruthRunInputV1] = []

    async def materialize(
        self,
        run_input: LiveResearchProductTruthRunInputV1,
    ) -> LiveResearchProductTruthReceiptV1:
        self.calls.append(run_input)
        return self._receipt


__all__ = [
    "DjangoCatalogLiveResearchProductTruthPortV1",
    "InMemoryLiveResearchProductTruthPortV1",
    "LiveResearchProductTruthActivitiesV1",
    "LiveResearchProductTruthBoundaryError",
    "LiveResearchProductTruthPortV1",
    "assert_live_research_product_truth_receipt_scope_v1",
]
