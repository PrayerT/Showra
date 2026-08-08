from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from django.conf import settings

from growth_runtime import sintera_bootstrap as bootstrap
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    DEFAULT_ORGANIZATION_NAME,
    run_sintera_slice2_acceptance,
)
from portfolio.models import CatalogPortfolioSyncState, PortfolioReadModel
from team_runtime.models import TeamRuntimeBinding
from teams.models import CompanyGrowthTeam, GrowthMandate


def _fixture_dir() -> Path:
    return Path(settings.BASE_DIR) / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"


@pytest.mark.django_db
def test_frozen_catalog_projection_is_exact_and_idempotent() -> None:
    organization = bootstrap.project_frozen_sintera_catalog(
        organization_slug="sintera-bootstrap-exact",
        fixture_dir=_fixture_dir(),
    )
    sync_state = CatalogPortfolioSyncState.objects.get(organization=organization)
    first_updated_at = sync_state.updated_at
    first_reconciled_at = sync_state.last_reconciled_at

    replayed = bootstrap.project_frozen_sintera_catalog(
        organization_slug=organization.slug,
        fixture_dir=_fixture_dir(),
    )

    sync_state.refresh_from_db()
    assert replayed.id == organization.id
    assert PortfolioReadModel.objects.filter(organization=organization).count() == 50
    assert sync_state.updated_at == first_updated_at
    assert sync_state.last_reconciled_at == first_reconciled_at


@pytest.mark.django_db
def test_frozen_catalog_projection_rejects_existing_row_drift() -> None:
    organization = bootstrap.project_frozen_sintera_catalog(
        organization_slug="sintera-bootstrap-drift",
        fixture_dir=_fixture_dir(),
    )
    product = PortfolioReadModel.objects.filter(organization=organization).first()
    assert product is not None
    PortfolioReadModel.objects.filter(id=product.id).update(product_name="drifted")

    with pytest.raises(
        bootstrap.SinteraBootstrapError,
        match="SINTERA_BOOTSTRAP_PROJECTION_DRIFTED",
    ):
        bootstrap.project_frozen_sintera_catalog(
            organization_slug=organization.slug,
            fixture_dir=_fixture_dir(),
        )


@pytest.mark.django_db
def test_frozen_catalog_projection_validates_all_content_hashes(tmp_path: Path) -> None:
    fixture_dir = tmp_path / "fixture"
    shutil.copytree(_fixture_dir(), fixture_dir)
    catalog_path = fixture_dir / "catalog-fixture.v1.json"
    document = json.loads(catalog_path.read_text(encoding="utf-8"))
    document["products"][0]["index"]["name"] = "tampered"
    catalog_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(
        bootstrap.SinteraBootstrapError,
        match="SINTERA_BOOTSTRAP_FIXTURE_INVALID",
    ):
        bootstrap.project_frozen_sintera_catalog(
            organization_slug="sintera-bootstrap-invalid-fixture",
            fixture_dir=fixture_dir,
        )


@pytest.mark.django_db
def test_fresh_prerequisite_builds_legacy_scan_before_temporal_run(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_team_run(**kwargs):
        calls.append(kwargs)
        return {"product_count": 50, "external_side_effect_count": 0}

    monkeypatch.setattr(bootstrap, "run_sintera_slice2_team_run", fake_team_run)

    bootstrap.ensure_sintera_slice2_temporal_prerequisite(
        organization_slug="sintera-bootstrap-fresh",
        fixture_dir=_fixture_dir(),
        timeout_seconds=37,
    )

    team = CompanyGrowthTeam.objects.get(organization__slug="sintera-bootstrap-fresh")
    binding = TeamRuntimeBinding.objects.get(id=team.active_runtime_binding_id)
    assert binding.activation_epoch == 1
    assert binding.team_runs.count() == 1
    assert calls == [
        {
            "organization_slug": "sintera-bootstrap-fresh",
            "timeout_seconds": 37,
        }
    ]


@pytest.mark.django_db
def test_upgraded_prerequisite_never_recreates_legacy_temporal_run(monkeypatch) -> None:
    organization = bootstrap.project_frozen_sintera_catalog(
        organization_slug="sintera-bootstrap-upgraded",
        fixture_dir=_fixture_dir(),
    )
    result = run_sintera_slice2_acceptance(
        organization_slug=organization.slug,
        organization_name=DEFAULT_ORGANIZATION_NAME,
        fixture_dir=_fixture_dir(),
    )
    GrowthMandate.objects.filter(id=result["mandate_id"]).update(allow_auto_promote=True)
    TeamRuntimeBinding.objects.filter(id=result["runtime_binding_id"]).update(activation_epoch=2)
    monkeypatch.setattr(
        bootstrap,
        "run_sintera_slice2_acceptance",
        lambda **kwargs: pytest.fail("upgraded context must not recreate the legacy scan"),
    )
    monkeypatch.setattr(
        bootstrap,
        "run_sintera_slice2_team_run",
        lambda **kwargs: pytest.fail("upgraded context must not rerun the legacy TeamRun"),
    )

    bootstrap.ensure_sintera_slice2_temporal_prerequisite(
        organization_slug=organization.slug,
        fixture_dir=_fixture_dir(),
        timeout_seconds=37,
    )
