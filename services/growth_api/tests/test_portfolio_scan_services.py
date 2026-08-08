from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from django.utils import timezone

from organizations.models import Organization
from portfolio.contracts import canonical_sha256
from portfolio.models import (
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    PortfolioReadModel,
    PortfolioSnapshot,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductPromotionStatus,
    ProductSnapshot,
    ScenarioManifestItem,
    SimulationOverride,
    SimulationScenario,
    SimulationScenarioStatus,
)
from portfolio.scan_services import (
    PortfolioScanIntegrityError,
    assess_frozen_portfolio,
    create_portfolio_snapshot_from_frozen_bundle,
    import_simulation_scenario,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

pytestmark = pytest.mark.django_db

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "portfolio" / "sintera_slice2_v1"


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def _fixture_documents() -> tuple[dict, dict, dict]:
    return (
        _load("portfolio-manifest.v1.json"),
        _load("simulation-overrides.v1.json"),
        _load("catalog-fixture.v1.json"),
    )


def _create_runtime_graph(slug: str) -> dict[str, object]:
    manifest, overrides, catalog = _fixture_documents()
    organization = Organization.objects.create(name=slug, slug=slug)
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.ACTIVE,
        agent_roster_version="portfolio-slice-2-v1",
    )
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        allowed_regions=["CN-JS"],
        allowed_account_types=["电动工具 OEM", "工业设备 OEM", "液压设备 OEM"],
        allowed_channels=["CORPORATE_EMAIL"],
        budget_period="MANDATE",
        status=MandateStatus.ACTIVE,
        version=1,
    )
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

    scenario = import_simulation_scenario(
        organization=organization,
        manifest_payload=manifest,
        override_bundle_payload=overrides,
    )
    scenario.status = SimulationScenarioStatus.ACTIVE
    scenario.save(update_fields=["status", "updated_at"])
    correlation_id = uuid4()
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        activation_epoch=1,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-dry-run-v1",
        task_queue="showra-growth-agent-dry-run-v1",
        workflow_id=f"growth-team-{slug}",
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.STARTING,
        started_at=timezone.now(),
    )
    team.active_runtime_binding = binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    team_run = TeamRun.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        trigger_type=TeamRunTriggerType.ACTIVATION,
        mandate=mandate,
        mandate_version=mandate.version,
        status=TeamRunStatus.RUNNING,
        child_workflow_id=f"growth-team-run-{slug}",
        started_at=timezone.now(),
        deadline_at=timezone.now() + timedelta(minutes=10),
    )
    return {
        "organization": organization,
        "catalog_link": catalog_link,
        "scenario": scenario,
        "team_run": team_run,
        "manifest": manifest,
        "overrides": overrides,
        "catalog": catalog,
    }


def test_scenario_import_is_atomic_validated_and_idempotent(monkeypatch) -> None:
    manifest, overrides, _catalog = _fixture_documents()
    organization = Organization.objects.create(name="atomic", slug="atomic")
    original_save = SimulationOverride.save
    save_calls = 0

    def fail_on_second_override(self, *args, **kwargs):
        nonlocal save_calls
        save_calls += 1
        if save_calls == 2:
            raise RuntimeError("injected override persistence failure")
        return original_save(self, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(SimulationOverride, "save", fail_on_second_override)
        with pytest.raises(RuntimeError, match="injected override"):
            import_simulation_scenario(
                organization=organization,
                manifest_payload=manifest,
                override_bundle_payload=overrides,
            )

    assert not SimulationScenario.objects.exists()
    assert not ScenarioManifestItem.objects.exists()
    assert not SimulationOverride.objects.exists()

    scenario = import_simulation_scenario(
        organization=organization,
        manifest_payload=manifest,
        override_bundle_payload=overrides,
    )
    replay = import_simulation_scenario(
        organization=organization,
        manifest_payload=manifest,
        override_bundle_payload=overrides,
    )

    assert replay.id == scenario.id
    assert scenario.status == SimulationScenarioStatus.VALIDATED
    assert ScenarioManifestItem.objects.filter(scenario=scenario).count() == 50
    assert SimulationOverride.objects.filter(scenario=scenario).count() == 12


def test_frozen_scan_persists_all_50_in_two_stages_and_replays_idempotently() -> None:
    graph = _create_runtime_graph("scan-complete")
    snapshot = create_portfolio_snapshot_from_frozen_bundle(
        team_run=graph["team_run"],
        catalog_link=graph["catalog_link"],
        manifest_payload=graph["manifest"],
        catalog_bundle_payload=graph["catalog"],
    )
    first = assess_frozen_portfolio(
        team_run=graph["team_run"],
        portfolio_snapshot=snapshot,
        manifest_payload=graph["manifest"],
        override_bundle_payload=graph["overrides"],
        catalog_bundle_payload=graph["catalog"],
    )
    replay_snapshot = create_portfolio_snapshot_from_frozen_bundle(
        team_run=graph["team_run"],
        catalog_link=graph["catalog_link"],
        manifest_payload=graph["manifest"],
        catalog_bundle_payload=graph["catalog"],
    )
    replay = assess_frozen_portfolio(
        team_run=graph["team_run"],
        portfolio_snapshot=replay_snapshot,
        manifest_payload=graph["manifest"],
        override_bundle_payload=graph["overrides"],
        catalog_bundle_payload=graph["catalog"],
    )

    assert first.created is True
    assert replay.created is False
    assert replay_snapshot.id == snapshot.id
    assert replay.assessment_ids == first.assessment_ids
    assert first.status_counts == {
        ProductPromotionStatus.READY: 6,
        ProductPromotionStatus.REVIEW_REQUIRED: 6,
        ProductPromotionStatus.NOT_READY: 38,
    }
    assert first.full_snapshot_count == 12
    assert first.gate_result_count == 158
    assert snapshot.items.count() == 50
    assert ProductPromotionAssessment.objects.filter(portfolio_snapshot=snapshot).count() == 50
    assert ProductSnapshot.objects.filter(portfolio_snapshot=snapshot).count() == 12
    assert ProductPromotionGateResult.objects.filter(portfolio_snapshot=snapshot).count() == 158

    ready = ProductPromotionAssessment.objects.filter(
        portfolio_snapshot=snapshot,
        status=ProductPromotionStatus.READY,
    ).first()
    assert ready is not None
    ordered_gates = list(ProductPromotionGateResult.objects.filter(id__in=ready.gate_result_ids))
    gates_by_id = {str(item.id): item for item in ordered_gates}
    assert [gates_by_id[value].ordinal for value in ready.gate_result_ids] == list(
        range(1, len(ready.gate_result_ids) + 1)
    )
    assert all(gates_by_id[value].stage == "FULL_SNAPSHOT" for value in ready.gate_result_ids)

    index_only = ProductPromotionAssessment.objects.filter(
        portfolio_snapshot=snapshot,
        status=ProductPromotionStatus.NOT_READY,
        product_snapshot__isnull=True,
    )
    assert index_only.count() == 38
    assert all(
        gate.stage == "INDEX"
        for assessment in index_only
        for gate in ProductPromotionGateResult.objects.filter(id__in=assessment.gate_result_ids)
    )


def test_read_model_drift_fails_before_portfolio_snapshot_is_written() -> None:
    graph = _create_runtime_graph("read-model-drift")
    first_product = graph["catalog"]["products"][0]["index"]
    PortfolioReadModel.objects.filter(
        organization=graph["organization"],
        catalog_product_id=first_product["product_id"],
    ).update(content_hash="sha256:" + ("f" * 64))

    with pytest.raises(PortfolioScanIntegrityError, match="content_hash.*drifted"):
        create_portfolio_snapshot_from_frozen_bundle(
            team_run=graph["team_run"],
            catalog_link=graph["catalog_link"],
            manifest_payload=graph["manifest"],
            catalog_bundle_payload=graph["catalog"],
        )

    assert not PortfolioSnapshot.objects.exists()


@pytest.mark.parametrize(
    ("model_name", "values", "message"),
    [
        (
            "scenario",
            {"status": SimulationScenarioStatus.VALIDATED},
            "ACTIVE OFFLINE_REPLAY scenario",
        ),
        (
            "mandate",
            {"status": MandateStatus.PAUSED},
            "effective ACTIVE mandate",
        ),
        (
            "binding",
            {"desired_state": RuntimeDesiredState.PAUSED},
            "STARTING or RUNNING runtime binding",
        ),
        (
            "binding",
            {"observed_state": RuntimeObservedState.PAUSED},
            "STARTING or RUNNING runtime binding",
        ),
        (
            "team_run",
            {"status": TeamRunStatus.QUEUED},
            "RUNNING TeamRun",
        ),
    ],
)
def test_scan_fails_closed_for_non_executable_runtime_scope(
    model_name: str,
    values: dict,
    message: str,
) -> None:
    graph = _create_runtime_graph(f"scan-state-{model_name}-{uuid4().hex}")
    team_run = graph["team_run"]
    targets = {
        "scenario": SimulationScenario.objects.filter(id=graph["scenario"].id),
        "mandate": GrowthMandate.objects.filter(id=team_run.mandate_id),
        "binding": TeamRuntimeBinding.objects.filter(id=team_run.runtime_binding_id),
        "team_run": TeamRun.objects.filter(id=team_run.id),
    }
    targets[model_name].update(**values)

    with pytest.raises(PortfolioScanIntegrityError, match=message):
        create_portfolio_snapshot_from_frozen_bundle(
            team_run=team_run,
            catalog_link=graph["catalog_link"],
            manifest_payload=graph["manifest"],
            catalog_bundle_payload=graph["catalog"],
        )

    assert not PortfolioSnapshot.objects.filter(team_run=team_run).exists()


def test_full_snapshot_hash_drift_fails_before_any_assessment_is_written() -> None:
    graph = _create_runtime_graph("detail-hash-drift")
    snapshot = create_portfolio_snapshot_from_frozen_bundle(
        team_run=graph["team_run"],
        catalog_link=graph["catalog_link"],
        manifest_payload=graph["manifest"],
        catalog_bundle_payload=graph["catalog"],
    )
    drifted_catalog = copy.deepcopy(graph["catalog"])
    drifted_catalog["product_snapshots"][0]["product_name"] = "被篡改的产品名称"
    hash_document = dict(drifted_catalog)
    hash_document.pop("content_hash")
    drifted_catalog["content_hash"] = canonical_sha256(hash_document)

    with pytest.raises(PortfolioScanIntegrityError, match="canonical hash"):
        assess_frozen_portfolio(
            team_run=graph["team_run"],
            portfolio_snapshot=snapshot,
            manifest_payload=graph["manifest"],
            override_bundle_payload=graph["overrides"],
            catalog_bundle_payload=drifted_catalog,
        )

    assert not ProductSnapshot.objects.exists()
    assert not ProductPromotionGateResult.objects.exists()
    assert not ProductPromotionAssessment.objects.exists()
