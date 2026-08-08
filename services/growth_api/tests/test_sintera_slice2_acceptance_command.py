from __future__ import annotations

import json
import shutil
from datetime import timedelta
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from organizations.models import Organization
from portfolio.models import (
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    OpportunityBacklogItem,
    PortfolioReadModel,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
    SimulationScenario,
)
from team_runtime.models import (
    AgentRole,
    ExecutionProfile,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus

pytestmark = pytest.mark.django_db

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "portfolio" / "sintera_slice2_v1"


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def _project_frozen_catalog(*, slug: str = "sintera-acceptance") -> Organization:
    manifest = _load("portfolio-manifest.v1.json")
    catalog = _load("catalog-fixture.v1.json")
    organization = Organization.objects.create(name="SINTERA", slug=slug)
    catalog_link = CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=manifest["catalog_organization_id"],
    )
    CatalogPortfolioSyncState.objects.create(
        organization=organization,
        catalog_organization_link=catalog_link,
        portfolio_cursor=manifest["catalog_portfolio_cursor"],
        indexed_product_count=50,
        status=CatalogSyncStatus.IDLE,
        last_reconciled_at=timezone.now(),
    )
    for frozen in catalog["products"]:
        product = frozen["index"]
        PortfolioReadModel.objects.create(
            organization=organization,
            catalog_organization_link=catalog_link,
            catalog_product_id=product["product_id"],
            catalog_snapshot_id=product["snapshot_id"],
            catalog_snapshot_version=product["snapshot_version"],
            sequence=product["sequence"],
            contract_version="1.0",
            product_name=product["name"],
            model_number=product["model_number"],
            category=product["category"],
            publication_status=product["status"],
            claim_summary=product["claim_summary"],
            commercial_summary=product["commercial_summary"],
            capacity_status=product["capacity_status"],
            certification_summary=product["certification_summary"],
            asset_summary=product["asset_summary"],
            content_hash=product["content_hash"],
            catalog_updated_at=product["updated_at"],
        )
    return organization


def _run_command(*, slug: str, fixture_dir: Path = FIXTURE_DIR) -> dict:
    stdout = StringIO()
    call_command(
        "run_sintera_slice2_acceptance",
        organization_slug=slug,
        fixture_dir=str(fixture_dir),
        stdout=stdout,
    )
    return json.loads(stdout.getvalue())


def test_acceptance_command_scans_existing_projection_and_replays_idempotently() -> None:
    organization = _project_frozen_catalog()

    first = _run_command(slug=organization.slug)
    second = _run_command(slug=organization.slug)

    assert first["schema_version"] == "showra.growth.sintera-slice2-acceptance.v1"
    assert first["execution_mode"] == ExecutionMode.DRY_RUN
    assert first["execution_profile"] == ExecutionProfile.OFFLINE_REPLAY
    assert first["simulation"] is True
    assert first["product_count"] == 50
    assert first["readiness"] == {
        "READY": 6,
        "REVIEW_REQUIRED": 6,
        "NOT_READY": 38,
    }
    assert first["detail_load_count"] == 12
    assert first["gate_result_count"] == 158
    assert first["expected_selected_model_number"] == "PM-BATCH-G-01"
    assert first["provider_call_count"] == 0
    assert first["external_side_effect_count"] == 0
    assert first["hypothesis_count"] == 0
    assert first["opportunity_backlog_count"] == 0
    assert first["scan_records_created"] is True
    assert second["scan_records_created"] is False

    stable_fields = {
        "organization_id",
        "team_id",
        "mandate_id",
        "runtime_binding_id",
        "team_run_id",
        "scenario_id",
        "portfolio_snapshot_id",
        "work_items",
    }
    assert {field: first[field] for field in stable_fields} == {
        field: second[field] for field in stable_fields
    }

    assert CompanyGrowthTeam.objects.filter(organization=organization).count() == 1
    assert (
        GrowthMandate.objects.filter(
            organization=organization,
            execution_mode=ExecutionMode.DRY_RUN,
            status=MandateStatus.ACTIVE,
        ).count()
        == 1
    )
    assert SimulationScenario.objects.filter(organization=organization).count() == 1
    assert TeamRuntimeBinding.objects.filter(organization=organization).count() == 1
    assert TeamRun.objects.filter(organization=organization).count() == 1
    assert PortfolioSnapshot.objects.filter(organization=organization).count() == 1
    assert ProductPromotionAssessment.objects.filter(organization=organization).count() == 50
    assert ProductSnapshot.objects.filter(organization=organization).count() == 12
    assert ProductPromotionGateResult.objects.filter(organization=organization).count() == 158
    assert ProductMarketHypothesis.objects.filter(organization=organization).count() == 0
    assert OpportunityBacklogItem.objects.filter(organization=organization).count() == 0

    work_items = TeamWorkItem.objects.filter(organization=organization)
    assert work_items.count() == 4
    assert set(work_items.values_list("assigned_role", flat=True)) == {
        AgentRole.GROWTH_LEAD,
        AgentRole.PORTFOLIO_STRATEGIST,
        AgentRole.MARKET_RESEARCHER,
        AgentRole.RISK_REVIEWER,
    }
    assert all(item.simulation for item in work_items)
    assert all(item.toolset_version == "no-tools-v1" for item in work_items)


def test_acceptance_command_safely_renews_unstarted_expired_work_items() -> None:
    organization = _project_frozen_catalog(slug="sintera-expired-work-items")
    first = _run_command(slug=organization.slug)
    past = timezone.now() - timedelta(minutes=1)
    TeamRun.objects.filter(id=first["team_run_id"]).update(
        status=TeamRunStatus.QUEUED,
        deadline_at=past,
    )
    TeamWorkItem.objects.filter(team_run_id=first["team_run_id"]).update(
        not_before=past - timedelta(minutes=1),
        deadline_at=past,
    )

    replay = _run_command(slug=organization.slug)

    team_run = TeamRun.objects.get(id=replay["team_run_id"])
    assert team_run.status == TeamRunStatus.RUNNING
    assert team_run.deadline_at > timezone.now()
    assert set(
        TeamWorkItem.objects.filter(team_run=team_run).values_list("deadline_at", flat=True)
    ) == {team_run.deadline_at}


def test_acceptance_command_requires_real_portfolio_projection_and_rolls_back() -> None:
    organization = Organization.objects.create(name="No projection", slug="no-projection")

    with pytest.raises(CommandError, match="Catalog reconciliation cursor"):
        _run_command(slug=organization.slug)

    assert not CatalogOrganizationLink.objects.filter(organization=organization).exists()
    assert not CompanyGrowthTeam.objects.filter(organization=organization).exists()
    assert not GrowthMandate.objects.filter(organization=organization).exists()
    assert not SimulationScenario.objects.filter(organization=organization).exists()
    assert not TeamRuntimeBinding.objects.filter(organization=organization).exists()
    assert not TeamRun.objects.filter(organization=organization).exists()
    assert not PortfolioSnapshot.objects.filter(organization=organization).exists()


def test_acceptance_command_rejects_tampered_oracle_before_writes(tmp_path: Path) -> None:
    organization = _project_frozen_catalog(slug="oracle-tampered")
    fixture_dir = tmp_path / "fixture"
    shutil.copytree(FIXTURE_DIR, fixture_dir)
    oracle_path = fixture_dir / "readiness-oracle.v1.json"
    oracle = json.loads(oracle_path.read_text(encoding="utf-8"))
    oracle["detail_load_count"] = 13
    oracle_path.write_text(json.dumps(oracle), encoding="utf-8")

    with pytest.raises(CommandError, match="oracle content_hash mismatch"):
        _run_command(slug=organization.slug, fixture_dir=fixture_dir)

    assert not CompanyGrowthTeam.objects.filter(organization=organization).exists()
    assert not GrowthMandate.objects.filter(organization=organization).exists()
    assert not SimulationScenario.objects.filter(organization=organization).exists()
    assert not TeamRuntimeBinding.objects.filter(organization=organization).exists()
    assert not PortfolioSnapshot.objects.filter(organization=organization).exists()
