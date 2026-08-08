"""Deterministic fresh-environment bootstrap for the SINTERA acceptance chain.

The frozen Catalog projection is acceptance input, not a replacement for the
production Catalog HTTP/event integration.  This module exists so the formal
PostgreSQL path and the networkless complementary path share one strict,
idempotent bootstrap instead of relying on manual legacy Slice commands.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from growth_runtime.management.commands.run_sintera_slice2_team_run import (
    run_sintera_slice2_team_run,
)
from journeys.slice3_scenario import build_sintera_slice3_provider_bundle
from organizations.models import Organization, OrganizationStatus, OrganizationType
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    DEFAULT_ORGANIZATION_NAME,
    FixtureDocuments,
    load_sintera_slice2_fixture,
    run_sintera_slice2_acceptance,
)
from portfolio.models import (
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    PortfolioReadModel,
)
from team_runtime.models import ExecutionProfile, TeamRun, TeamRuntimeBinding
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus


class SinteraBootstrapError(ValueError):
    """The frozen acceptance prerequisite is absent, partial, or drifted."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise SinteraBootstrapError(reason_code, message)


def _aware_datetime(value: Any, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        _fail("SINTERA_BOOTSTRAP_FIXTURE_INVALID", f"{field} is not an ISO datetime")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _fail("SINTERA_BOOTSTRAP_FIXTURE_INVALID", f"{field} must be timezone-aware")
    return parsed


def _expected_projection_row(
    *,
    catalog_link: CatalogOrganizationLink,
    frozen: Any,
) -> dict[str, Any]:
    index = frozen.index
    try:
        return {
            "catalog_organization_link_id": catalog_link.id,
            "catalog_product_id": UUID(str(index.product_id)),
            "catalog_snapshot_id": UUID(str(index.snapshot_id)),
            "catalog_snapshot_version": int(index.snapshot_version),
            "sequence": int(index.sequence),
            "contract_version": "1.0",
            "product_name": index.name,
            "model_number": index.model_number,
            "category": index.category,
            "publication_status": index.status,
            "claim_summary": index.claim_summary.model_dump(mode="json"),
            "commercial_summary": index.commercial_summary.model_dump(mode="json"),
            "capacity_status": index.capacity_status,
            "certification_summary": list(index.certification_summary),
            "asset_summary": index.asset_summary.model_dump(mode="json"),
            "content_hash": index.content_hash,
            "catalog_updated_at": _aware_datetime(
                index.updated_at, field="catalog.products[].index.updated_at"
            ),
        }
    except (AttributeError, TypeError, ValueError) as exc:
        _fail("SINTERA_BOOTSTRAP_FIXTURE_INVALID", f"Catalog product index drifted: {exc}")


def _load_fixture(fixture_dir: Path) -> FixtureDocuments:
    try:
        return load_sintera_slice2_fixture(fixture_dir)
    except Exception as exc:
        # The canonical loader validates all four documents, their hashes, and
        # their cross-document lineage.  Normalize that public boundary to one
        # stable bootstrap reason code without weakening the original message.
        _fail("SINTERA_BOOTSTRAP_FIXTURE_INVALID", str(exc))


@transaction.atomic
def project_frozen_sintera_catalog(
    *,
    organization_slug: str,
    fixture_dir: Path,
) -> Organization:
    """Create or strictly verify the frozen 50-product Catalog read model."""

    fixture = _load_fixture(fixture_dir)
    manifest = fixture.manifest
    catalog = fixture.catalog
    products = catalog.products
    if manifest.product_count != 50 or catalog.product_count != 50 or len(products) != 50:
        _fail(
            "SINTERA_BOOTSTRAP_FIXTURE_INVALID",
            "frozen Catalog fixture must contain exactly 50 products",
        )
    try:
        catalog_organization_id = UUID(str(manifest.catalog_organization_id))
        portfolio_cursor = str(manifest.catalog_portfolio_cursor)
    except (AttributeError, TypeError, ValueError) as exc:
        _fail("SINTERA_BOOTSTRAP_FIXTURE_INVALID", f"manifest lineage is malformed: {exc}")

    organization, _ = Organization.objects.get_or_create(
        slug=organization_slug,
        defaults={
            "name": DEFAULT_ORGANIZATION_NAME,
            "type": OrganizationType.SUPPLIER,
            "status": OrganizationStatus.ACTIVE,
        },
    )
    if (
        organization.type != OrganizationType.SUPPLIER
        or organization.status != OrganizationStatus.ACTIVE
    ):
        _fail(
            "SINTERA_BOOTSTRAP_ORGANIZATION_INVALID",
            "acceptance organization must be an active supplier",
        )

    catalog_link, _ = CatalogOrganizationLink.objects.get_or_create(
        organization=organization,
        defaults={"catalog_organization_id": catalog_organization_id},
    )
    if catalog_link.catalog_organization_id != catalog_organization_id:
        _fail(
            "SINTERA_BOOTSTRAP_CATALOG_LINK_DRIFTED",
            "Catalog organization link differs from the frozen manifest",
        )

    sync_state, _ = CatalogPortfolioSyncState.objects.get_or_create(
        organization=organization,
        defaults={
            "catalog_organization_link": catalog_link,
            "portfolio_cursor": portfolio_cursor,
            "indexed_product_count": 50,
            "status": CatalogSyncStatus.IDLE,
            "last_reconciled_at": timezone.now(),
        },
    )
    if (
        sync_state.catalog_organization_link_id != catalog_link.id
        or sync_state.portfolio_cursor != portfolio_cursor
        or sync_state.indexed_product_count != 50
        or sync_state.status != CatalogSyncStatus.IDLE
    ):
        _fail(
            "SINTERA_BOOTSTRAP_SYNC_STATE_DRIFTED",
            "Catalog sync receipt differs from the frozen manifest",
        )

    expected_rows = [
        _expected_projection_row(catalog_link=catalog_link, frozen=frozen) for frozen in products
    ]
    stored_rows = list(PortfolioReadModel.objects.filter(organization=organization))
    if not stored_rows:
        PortfolioReadModel.objects.bulk_create(
            [PortfolioReadModel(organization=organization, **row) for row in expected_rows]
        )
        stored_rows = list(PortfolioReadModel.objects.filter(organization=organization))

    expected_by_product = {row["catalog_product_id"]: row for row in expected_rows}
    stored_by_product = {row.catalog_product_id: row for row in stored_rows}
    if set(stored_by_product) != set(expected_by_product):
        _fail(
            "SINTERA_BOOTSTRAP_PROJECTION_DRIFTED",
            "Catalog projection does not contain the exact frozen 50 products",
        )
    for product_id, expected in expected_by_product.items():
        stored = stored_by_product[product_id]
        if any(getattr(stored, field) != value for field, value in expected.items()):
            _fail(
                "SINTERA_BOOTSTRAP_PROJECTION_DRIFTED",
                f"Catalog projection drifted for product {product_id}",
            )
    return organization


def ensure_sintera_slice2_temporal_prerequisite(
    *,
    organization_slug: str,
    fixture_dir: Path,
    timeout_seconds: int,
) -> None:
    """Reach or verify the legacy completed Portfolio boundary needed by Slice 3.

    Fresh and interrupted pre-upgrade databases are resumed.  Once the
    versioned Slice 3+ binding exists, the legacy setup is never recreated.
    """

    organization = project_frozen_sintera_catalog(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
    )
    team = CompanyGrowthTeam.objects.filter(organization=organization).first()
    if team is None:
        run_sintera_slice2_acceptance(
            organization_slug=organization_slug,
            organization_name=DEFAULT_ORGANIZATION_NAME,
            fixture_dir=fixture_dir,
            mandate_effective_from=(
                build_sintera_slice3_provider_bundle().fixture.origin - timedelta(days=1)
            ),
        )
        team = CompanyGrowthTeam.objects.get(organization=organization)

    binding = None
    if team.active_runtime_binding_id is not None:
        binding = (
            TeamRuntimeBinding.objects.select_related("mandate")
            .filter(
                id=team.active_runtime_binding_id,
                team=team,
            )
            .first()
        )
    if binding is None:
        if GrowthMandate.objects.filter(company_growth_team=team).exists():
            _fail(
                "SINTERA_BOOTSTRAP_PARTIAL_RUNTIME",
                "existing team has Mandates but no active runtime binding",
            )
        run_sintera_slice2_acceptance(
            organization_slug=organization_slug,
            organization_name=DEFAULT_ORGANIZATION_NAME,
            fixture_dir=fixture_dir,
            mandate_effective_from=(
                build_sintera_slice3_provider_bundle().fixture.origin - timedelta(days=1)
            ),
        )
        team.refresh_from_db()
        binding = TeamRuntimeBinding.objects.select_related("mandate").get(
            id=team.active_runtime_binding_id,
            team=team,
        )

    mandate = binding.mandate
    if (
        binding.execution_mode != ExecutionMode.DRY_RUN
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or mandate.status != MandateStatus.ACTIVE
    ):
        _fail(
            "SINTERA_BOOTSTRAP_RUNTIME_DRIFTED",
            "active runtime is not the frozen DRY_RUN OFFLINE_REPLAY lineage",
        )

    if binding.activation_epoch >= 2 and mandate.allow_auto_promote:
        return
    if binding.activation_epoch != 1 or mandate.allow_auto_promote:
        _fail(
            "SINTERA_BOOTSTRAP_LEGACY_LINEAGE_DRIFTED",
            "pre-upgrade runtime does not match the legacy Slice 2 boundary",
        )

    child_workflow_id = f"growth-team-run:portfolio-scan:{binding.id}:v1"
    legacy_team_run = TeamRun.objects.filter(
        runtime_binding=binding,
        child_workflow_id=child_workflow_id,
    ).first()
    if legacy_team_run is None:
        run_sintera_slice2_acceptance(
            organization_slug=organization_slug,
            organization_name=DEFAULT_ORGANIZATION_NAME,
            fixture_dir=fixture_dir,
            mandate_effective_from=(
                build_sintera_slice3_provider_bundle().fixture.origin - timedelta(days=1)
            ),
        )

    portfolio = run_sintera_slice2_team_run(
        organization_slug=organization_slug,
        timeout_seconds=timeout_seconds,
    )
    if portfolio.get("product_count") != 50 or portfolio.get("external_side_effect_count") != 0:
        _fail(
            "SINTERA_BOOTSTRAP_PORTFOLIO_INCOMPLETE",
            "legacy Portfolio TeamRun did not complete 50 products with zero effects",
        )
