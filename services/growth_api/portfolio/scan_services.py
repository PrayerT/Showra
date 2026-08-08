"""Transactional persistence for the deterministic Slice 2 portfolio scan.

This module is intentionally an application-service boundary.  It consumes only
versioned Catalog/simulation documents and writes Growth-owned immutable records;
it does not call Catalog, Temporal, an Agent, or a customer-side provider.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from organizations.models import Organization
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
)
from teams.models import (
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

from .contracts import CatalogPortfolioProductV1, canonical_sha256
from .gateway import CatalogPortfolioGatewayError
from .models import (
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    PortfolioReadModel,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
    ScenarioExecutionProfile,
    ScenarioManifestItem,
    SimulationOverride,
    SimulationScenario,
    SimulationScenarioStatus,
)
from .readiness import (
    PromotionReadinessStatus,
    ReadinessContext,
    ReadinessDecision,
    evaluate_full_readiness,
    evaluate_index_readiness,
)
from .simulation import (
    FrozenScenarioCatalogBundleV1,
    SimulationOverrideBundleV1,
    SimulationPortfolioManifestItemV1,
    SimulationPortfolioManifestV1,
    SimulationProductOverrideV1,
    materialize_effective_product_snapshot,
    validate_frozen_catalog_bundle,
    validate_sintera_scenario_portfolio,
)

SCENARIO_NAME = "SINTERA 50 产品组合扫描"
SCENARIO_MANIFEST_REF = "fixture://portfolio/sintera_slice2_v1/portfolio-manifest.v1.json"
SCENARIO_RULE_BUNDLE_VERSION = "product-promotion-readiness.v1"
SINTERA_BASE_MANIFEST_HASH = (
    "sha256:25e13ecfd7c590bd7962ca35c5aa7694f0c47d05f2fab091746ea6ade774aab2"
)
SINTERA_JOURNEY_TIMELINE_REF = "fixture://journeys/sintera-slice3-journey-v1"
SINTERA_JOURNEY_PROVIDER_FIXTURE_VERSIONS = {
    "catalog": "sintera_slice2_v1",
    "clock": "simulation-clock-contract.v1",
    "channel": "simulation-channel-v1@provider-contract-v1",
    "event": "simulation-event-v1@provider-contract-v1",
    "page": "simulation-showra-page-v1@provider-contract-v1",
    "provider_scenario_ref": "sintera-slice3-journey-v1",
}
EXPECTED_READINESS_COUNTS = {
    PromotionReadinessStatus.READY: 6,
    PromotionReadinessStatus.REVIEW_REQUIRED: 6,
    PromotionReadinessStatus.NOT_READY: 38,
}


class PortfolioScanIntegrityError(ValueError):
    """Raised when frozen inputs or persisted lineage no longer agree."""


@dataclass(frozen=True, slots=True)
class PortfolioAssessmentRunResult:
    portfolio_snapshot_id: UUID
    assessment_ids: tuple[UUID, ...]
    status_counts: Mapping[str, int]
    full_snapshot_count: int
    gate_result_count: int
    created: bool


@dataclass(frozen=True, slots=True)
class _ExpectedAssessment:
    ordinal: int
    index: CatalogPortfolioProductV1
    manifest_item: SimulationPortfolioManifestItemV1
    decision: ReadinessDecision
    effective_snapshot: Any | None
    simulation_override: SimulationProductOverrideV1 | None


def _as_json(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, tuple):
        return [_as_json(item) for item in value]
    return value


def _aware_datetime(value: str) -> datetime:
    parsed = parse_datetime(value)
    if parsed is None or parsed.tzinfo is None:
        raise PortfolioScanIntegrityError(f"invalid aware RFC 3339 value: {value!r}")
    return parsed


def _unique_reason_codes(decision: ReadinessDecision) -> list[str]:
    return list(
        dict.fromkeys(code for gate in _assessment_gates(decision) for code in gate.reason_codes)
    )


def _assessment_gates(decision: ReadinessDecision):
    """Return the terminal gate set persisted by an immutable assessment.

    Index evaluation may observe secondary unknowns after an allowlisted hard
    failure already made detail loading unnecessary.  A snapshot-free NOT_READY
    assessment therefore persists its decisive FAIL gates only; otherwise those
    non-terminal observations would incorrectly become final review reasons.
    """

    if decision.stage.value == "INDEX" and decision.status == PromotionReadinessStatus.NOT_READY:
        return tuple(gate for gate in decision.gates if gate.outcome.value == "FAIL")
    return decision.gates


def _scenario_provider_context(
    manifest: SimulationPortfolioManifestV1,
) -> tuple[dict[str, str], str]:
    # Keep byte-for-byte compatibility with the original accepted Slice 2
    # history. Deterministically rebased multi-tenant fixtures have a different
    # manifest hash, so they pin the complete downstream Provider timeline at
    # creation instead of relying on the one legacy-hash compatibility rule.
    if manifest.content_hash == SINTERA_BASE_MANIFEST_HASH:
        return {"catalog": "sintera_slice2_v1"}, ""
    return dict(SINTERA_JOURNEY_PROVIDER_FIXTURE_VERSIONS), SINTERA_JOURNEY_TIMELINE_REF


def _scenario_content_document(
    manifest: SimulationPortfolioManifestV1,
    *,
    name: str,
    manifest_ref: str,
) -> dict[str, Any]:
    provider_fixture_versions, event_timeline_ref = _scenario_provider_context(manifest)
    return {
        "contract_version": "1.0",
        "scenario_id": manifest.scenario_id,
        "name": name,
        "version": manifest.scenario_version,
        "execution_mode": ExecutionMode.DRY_RUN,
        "execution_profile": ScenarioExecutionProfile.OFFLINE_REPLAY,
        "seed": manifest.seed,
        "portfolio_manifest_ref": manifest_ref,
        "portfolio_manifest_hash": manifest.content_hash,
        "expected_product_count": manifest.product_count,
        "provider_fixture_versions": provider_fixture_versions,
        "event_timeline_ref": event_timeline_ref,
        "clock_origin": manifest.generated_at,
        "duration_scale": "1.000000",
        "expected_branch_codes": ["PORTFOLIO_SCAN_COMPLETED"],
        "expected_decisions": ["SELECT_ONE_ELIGIBLE_HYPOTHESIS"],
    }


def _scenario_expected_fields(
    manifest: SimulationPortfolioManifestV1,
    *,
    organization: Organization,
    name: str,
    manifest_ref: str,
) -> dict[str, Any]:
    content_document = _scenario_content_document(
        manifest,
        name=name,
        manifest_ref=manifest_ref,
    )
    provider_fixture_versions, event_timeline_ref = _scenario_provider_context(manifest)
    return {
        "organization_id": organization.id,
        "name": name,
        "version": manifest.scenario_version,
        "execution_mode": ExecutionMode.DRY_RUN,
        "execution_profile": ScenarioExecutionProfile.OFFLINE_REPLAY,
        "seed": manifest.seed,
        "portfolio_manifest_ref": manifest_ref,
        "portfolio_manifest_hash": manifest.content_hash,
        "expected_product_count": manifest.product_count,
        "provider_fixture_versions": provider_fixture_versions,
        "event_timeline_ref": event_timeline_ref,
        "clock_origin": _aware_datetime(manifest.generated_at),
        "duration_scale": Decimal("1.000000"),
        "expected_branch_codes": ["PORTFOLIO_SCAN_COMPLETED"],
        "expected_decisions": ["SELECT_ONE_ELIGIBLE_HYPOTHESIS"],
        "content_hash": canonical_sha256(content_document),
    }


def _assert_values(actual: Any, expected: Any, *, label: str) -> None:
    if actual != expected:
        raise PortfolioScanIntegrityError(f"{label} drifted from its frozen value")


def _validated_catalog_bundle(
    payload: FrozenScenarioCatalogBundleV1 | Mapping[str, Any],
    *,
    manifest: SimulationPortfolioManifestV1,
) -> FrozenScenarioCatalogBundleV1:
    try:
        return validate_frozen_catalog_bundle(payload, expected_manifest=manifest)
    except (CatalogPortfolioGatewayError, ValueError) as exc:
        raise PortfolioScanIntegrityError(
            "frozen Catalog bundle failed canonical hash or manifest validation"
        ) from exc


def _assert_persisted_scenario(
    scenario: SimulationScenario,
    *,
    organization: Organization,
    manifest: SimulationPortfolioManifestV1,
    overrides_by_id: Mapping[str, SimulationProductOverrideV1],
    name: str,
    manifest_ref: str,
) -> None:
    expected_fields = _scenario_expected_fields(
        manifest,
        organization=organization,
        name=name,
        manifest_ref=manifest_ref,
    )
    for field_name, expected in expected_fields.items():
        _assert_values(
            getattr(scenario, field_name),
            expected,
            label=f"SimulationScenario.{field_name}",
        )
    if scenario.status not in {
        SimulationScenarioStatus.VALIDATED,
        SimulationScenarioStatus.ACTIVE,
    }:
        raise PortfolioScanIntegrityError("scenario is not validated for a portfolio scan")
    if scenario.validated_at is None:
        raise PortfolioScanIntegrityError("validated scenario has no validation timestamp")

    persisted_items = list(scenario.scenariomanifestitem_records.order_by("ordinal"))
    if len(persisted_items) != manifest.product_count:
        raise PortfolioScanIntegrityError("persisted scenario manifest count drifted")
    for persisted, expected in zip(persisted_items, manifest.products, strict=True):
        values = {
            "ordinal": expected.ordinal,
            "catalog_product_id": UUID(expected.catalog_product_id),
            "catalog_snapshot_id": UUID(expected.catalog_snapshot_id),
            "catalog_snapshot_version": expected.catalog_snapshot_version,
            "index_content_hash": expected.index_content_hash,
            "simulation_override_ref": (
                UUID(expected.simulation_override_ref)
                if expected.simulation_override_ref is not None
                else None
            ),
        }
        for field_name, wanted in values.items():
            _assert_values(
                getattr(persisted, field_name),
                wanted,
                label=f"ScenarioManifestItem[{expected.ordinal}].{field_name}",
            )
        if (
            persisted.organization_id != organization.id
            or persisted.execution_mode != ExecutionMode.DRY_RUN
            or not persisted.simulation
            or persisted.scenario_id != scenario.id
        ):
            raise PortfolioScanIntegrityError("persisted manifest item scope drifted")

    persisted_overrides = {str(item.id): item for item in scenario.simulationoverride_records.all()}
    if set(persisted_overrides) != set(overrides_by_id):
        raise PortfolioScanIntegrityError("persisted simulation override set drifted")
    for override_id, expected in overrides_by_id.items():
        persisted = persisted_overrides[override_id]
        expected_values = {
            "contract_version": expected.contract_version,
            "version": expected.version,
            "catalog_product_id": UUID(expected.catalog_product_id),
            "base_catalog_snapshot_id": UUID(expected.base_catalog_snapshot_id),
            "base_catalog_snapshot_version": expected.base_catalog_snapshot_version,
            "base_content_hash": expected.base_content_hash,
            "approved_claims": _as_json(expected.approved_claims),
            "applications": _as_json(expected.applications),
            "technical_constraints": _as_json(expected.technical_constraints),
            "commercial_constraints": expected.commercial_constraints,
            "capacity_snapshot": expected.capacity_snapshot,
            "certification_snapshot": expected.certification_snapshot,
            "cta_capabilities": _as_json(expected.cta_capabilities),
            "evidence": _as_json(expected.evidence),
            "reason_codes": list(expected.reason_codes),
            "source_refs": list(expected.source_refs),
            "content_hash": expected.content_hash,
        }
        for field_name, wanted in expected_values.items():
            _assert_values(
                getattr(persisted, field_name),
                wanted,
                label=f"SimulationOverride[{override_id}].{field_name}",
            )


@transaction.atomic
def import_simulation_scenario(
    *,
    organization: Organization,
    manifest_payload: SimulationPortfolioManifestV1 | Mapping[str, Any],
    override_bundle_payload: SimulationOverrideBundleV1 | Mapping[str, Any],
    name: str = SCENARIO_NAME,
    manifest_ref: str = SCENARIO_MANIFEST_REF,
) -> SimulationScenario:
    """Validate and atomically import the immutable SINTERA scenario.

    Reimporting byte-equivalent documents returns the same scenario.  Reusing the
    scenario ID with any different scope or content fails closed.
    """

    override_bundle = (
        override_bundle_payload
        if isinstance(override_bundle_payload, SimulationOverrideBundleV1)
        else SimulationOverrideBundleV1.model_validate(override_bundle_payload)
    )
    validated = validate_sintera_scenario_portfolio(
        manifest_payload,
        override_bundle.overrides,
    )
    manifest = validated.manifest
    if override_bundle.scenario_id != manifest.scenario_id:
        raise PortfolioScanIntegrityError("override bundle scenario does not match manifest")

    existing = (
        SimulationScenario.objects.select_for_update().filter(id=manifest.scenario_id).first()
    )
    if existing is not None:
        _assert_persisted_scenario(
            existing,
            organization=organization,
            manifest=manifest,
            overrides_by_id=validated.overrides_by_id,
            name=name,
            manifest_ref=manifest_ref,
        )
        return existing

    expected_fields = _scenario_expected_fields(
        manifest,
        organization=organization,
        name=name,
        manifest_ref=manifest_ref,
    )
    scenario = SimulationScenario(
        id=UUID(manifest.scenario_id),
        **expected_fields,
        status=SimulationScenarioStatus.DRAFT,
    )
    scenario.save()
    items_by_override_id: dict[str, ScenarioManifestItem] = {}
    for item in manifest.products:
        persisted = ScenarioManifestItem(
            organization=organization,
            execution_mode=ExecutionMode.DRY_RUN,
            simulation=True,
            scenario=scenario,
            ordinal=item.ordinal,
            catalog_product_id=UUID(item.catalog_product_id),
            catalog_snapshot_id=UUID(item.catalog_snapshot_id),
            catalog_snapshot_version=item.catalog_snapshot_version,
            index_content_hash=item.index_content_hash,
            simulation_override_ref=(
                UUID(item.simulation_override_ref)
                if item.simulation_override_ref is not None
                else None
            ),
        )
        persisted.save()
        if item.simulation_override_ref is not None:
            items_by_override_id[item.simulation_override_ref] = persisted

    for override_id, override in validated.overrides_by_id.items():
        SimulationOverride(
            id=UUID(override_id),
            organization=organization,
            execution_mode=ExecutionMode.DRY_RUN,
            simulation=True,
            scenario=scenario,
            manifest_item=items_by_override_id[override_id],
            contract_version=override.contract_version,
            version=override.version,
            catalog_product_id=UUID(override.catalog_product_id),
            base_catalog_snapshot_id=UUID(override.base_catalog_snapshot_id),
            base_catalog_snapshot_version=override.base_catalog_snapshot_version,
            base_content_hash=override.base_content_hash,
            approved_claims=_as_json(override.approved_claims),
            applications=_as_json(override.applications),
            technical_constraints=_as_json(override.technical_constraints),
            commercial_constraints=override.commercial_constraints,
            capacity_snapshot=override.capacity_snapshot,
            certification_snapshot=override.certification_snapshot,
            cta_capabilities=_as_json(override.cta_capabilities),
            evidence=_as_json(override.evidence),
            reason_codes=list(override.reason_codes),
            source_refs=list(override.source_refs),
            content_hash=override.content_hash,
        ).save()

    scenario.status = SimulationScenarioStatus.VALIDATED
    scenario.validated_at = _aware_datetime(manifest.generated_at)
    scenario.save()
    _assert_persisted_scenario(
        scenario,
        organization=organization,
        manifest=manifest,
        overrides_by_id=validated.overrides_by_id,
        name=name,
        manifest_ref=manifest_ref,
    )
    return scenario


def _validate_team_run_scope(
    team_run: TeamRun,
    catalog_link: CatalogOrganizationLink,
    scenario: SimulationScenario,
) -> None:
    if (
        team_run.organization_id != catalog_link.organization_id
        or team_run.organization_id != scenario.organization_id
    ):
        raise PortfolioScanIntegrityError("team run, Catalog link, and scenario scope differ")
    if (
        team_run.execution_mode != ExecutionMode.DRY_RUN
        or not team_run.simulation
        or team_run.scenario_id != scenario.id
    ):
        raise PortfolioScanIntegrityError("Slice 2 scan requires the pinned DRY_RUN scenario")
    if (
        scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
    ):
        raise PortfolioScanIntegrityError("Slice 2 scan requires an ACTIVE OFFLINE_REPLAY scenario")
    binding = team_run.runtime_binding
    team = team_run.team
    mandate = team_run.mandate
    now = timezone.now()
    if team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        raise PortfolioScanIntegrityError("Slice 2 scan requires the team's active runtime binding")
    if (
        binding.scenario_id != scenario.id
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
        or binding.execution_mode != team_run.execution_mode
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
    ):
        raise PortfolioScanIntegrityError("runtime binding scenario lineage drifted")
    if (
        mandate.organization_id != team_run.organization_id
        or mandate.company_growth_team_id != team_run.team_id
        or mandate.execution_mode != team_run.execution_mode
        or mandate.version != team_run.mandate_version
    ):
        raise PortfolioScanIntegrityError("team run mandate lineage drifted")
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        raise PortfolioScanIntegrityError("Slice 2 scan requires an effective ACTIVE mandate")
    if binding.desired_state != RuntimeDesiredState.RUNNING or binding.observed_state not in {
        RuntimeObservedState.STARTING,
        RuntimeObservedState.RUNNING,
    }:
        raise PortfolioScanIntegrityError(
            "Slice 2 scan requires a STARTING or RUNNING runtime binding"
        )
    if team_run.status != TeamRunStatus.RUNNING:
        raise PortfolioScanIntegrityError("Slice 2 scan requires a RUNNING TeamRun")


def _read_model_expected_values(product: CatalogPortfolioProductV1) -> dict[str, Any]:
    return {
        "catalog_product_id": UUID(product.product_id),
        "catalog_snapshot_id": UUID(product.snapshot_id),
        "catalog_snapshot_version": product.snapshot_version,
        "sequence": product.sequence,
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
        "catalog_updated_at": _aware_datetime(product.updated_at),
        "reconcile_required": False,
    }


def _load_verified_read_models(
    *,
    catalog_link: CatalogOrganizationLink,
    manifest: SimulationPortfolioManifestV1,
    catalog: FrozenScenarioCatalogBundleV1,
) -> dict[str, PortfolioReadModel]:
    if str(catalog_link.catalog_organization_id) != manifest.catalog_organization_id:
        raise PortfolioScanIntegrityError("Catalog link does not match the frozen organization")
    sync_state = CatalogPortfolioSyncState.objects.filter(
        catalog_organization_link=catalog_link
    ).first()
    if sync_state is None or sync_state.portfolio_cursor != manifest.catalog_portfolio_cursor:
        raise PortfolioScanIntegrityError("Catalog reconciliation cursor does not match manifest")

    product_ids = [UUID(item.index.product_id) for item in catalog.products]
    read_models = list(
        PortfolioReadModel.objects.filter(
            organization_id=catalog_link.organization_id,
            catalog_organization_link=catalog_link,
            catalog_product_id__in=product_ids,
        )
    )
    by_product = {str(item.catalog_product_id): item for item in read_models}
    if len(read_models) != manifest.product_count or len(by_product) != manifest.product_count:
        raise PortfolioScanIntegrityError("PortfolioReadModel does not contain the frozen 50 set")
    for frozen in catalog.products:
        read_model = by_product.get(frozen.index.product_id)
        if read_model is None:
            raise PortfolioScanIntegrityError("frozen product is missing from PortfolioReadModel")
        for field_name, expected in _read_model_expected_values(frozen.index).items():
            _assert_values(
                getattr(read_model, field_name),
                expected,
                label=f"PortfolioReadModel[{frozen.ordinal}].{field_name}",
            )
    return by_product


def _portfolio_index_document(catalog: FrozenScenarioCatalogBundleV1) -> list[dict[str, Any]]:
    return [item.model_dump(mode="json") for item in catalog.products]


def _portfolio_snapshot_document(
    manifest: SimulationPortfolioManifestV1,
    catalog: FrozenScenarioCatalogBundleV1,
) -> dict[str, Any]:
    return {
        "contract_version": "1.0",
        "scenario_id": manifest.scenario_id,
        "scenario_version": manifest.scenario_version,
        "scenario_manifest_hash": manifest.content_hash,
        "catalog_organization_id": manifest.catalog_organization_id,
        "catalog_cursor": manifest.catalog_portfolio_cursor,
        "indexed_product_count": manifest.product_count,
        "product_index": _portfolio_index_document(catalog),
    }


def _assert_persisted_portfolio_snapshot(
    snapshot: PortfolioSnapshot,
    *,
    team_run: TeamRun,
    catalog_link: CatalogOrganizationLink,
    manifest: SimulationPortfolioManifestV1,
    catalog: FrozenScenarioCatalogBundleV1,
    read_models: Mapping[str, PortfolioReadModel],
) -> None:
    product_index = _portfolio_index_document(catalog)
    source_versions = {
        "catalog_portfolio_contract": catalog.contract_version,
        "scenario_manifest_hash": manifest.content_hash,
        "scenario_version": manifest.scenario_version,
    }
    expected_values = {
        "organization_id": team_run.organization_id,
        "execution_mode": team_run.execution_mode,
        "simulation": team_run.simulation,
        "scenario_id": team_run.scenario_id,
        "correlation_id": team_run.correlation_id,
        "team_run_id": team_run.id,
        "catalog_organization_link_id": catalog_link.id,
        "catalog_cursor": manifest.catalog_portfolio_cursor,
        "product_index": product_index,
        "indexed_product_count": manifest.product_count,
        "content_hash": canonical_sha256(_portfolio_snapshot_document(manifest, catalog)),
        "source_versions": source_versions,
    }
    for field_name, expected in expected_values.items():
        _assert_values(
            getattr(snapshot, field_name),
            expected,
            label=f"PortfolioSnapshot.{field_name}",
        )
    if team_run.portfolio_snapshot_id != snapshot.id:
        raise PortfolioScanIntegrityError("TeamRun portfolio snapshot lineage drifted")
    items = list(snapshot.items.order_by("ordinal"))
    if len(items) != manifest.product_count:
        raise PortfolioScanIntegrityError("PortfolioSnapshot item count drifted")
    for item, frozen in zip(items, catalog.products, strict=True):
        index = frozen.index
        source = read_models[index.product_id]
        expected_item_values = {
            "source_read_model_id": source.id,
            "ordinal": frozen.ordinal,
            "catalog_product_id": UUID(index.product_id),
            "catalog_snapshot_id": UUID(index.snapshot_id),
            "catalog_snapshot_version": index.snapshot_version,
            "sequence": index.sequence,
            "product_name": index.name,
            "model_number": index.model_number,
            "category": index.category,
            "publication_status": index.status.value,
            "claim_summary": index.claim_summary.model_dump(mode="json"),
            "commercial_summary": index.commercial_summary.model_dump(mode="json"),
            "capacity_status": index.capacity_status.value,
            "certification_summary": list(index.certification_summary),
            "asset_summary": index.asset_summary.model_dump(mode="json"),
            "index_content_hash": index.content_hash,
        }
        for field_name, expected in expected_item_values.items():
            _assert_values(
                getattr(item, field_name),
                expected,
                label=f"PortfolioSnapshotItem[{frozen.ordinal}].{field_name}",
            )


@transaction.atomic
def create_portfolio_snapshot_from_frozen_bundle(
    *,
    team_run: TeamRun,
    catalog_link: CatalogOrganizationLink,
    manifest_payload: SimulationPortfolioManifestV1 | Mapping[str, Any],
    catalog_bundle_payload: FrozenScenarioCatalogBundleV1 | Mapping[str, Any],
) -> PortfolioSnapshot:
    """Freeze 50 light index rows for one pinned TeamRun, without detail loading."""

    locked_run = (
        TeamRun.objects.select_for_update(of=("self",))
        .select_related("runtime_binding", "mandate")
        .get(id=team_run.id)
    )
    scenario = SimulationScenario.objects.get(id=locked_run.scenario_id)
    manifest = (
        manifest_payload
        if isinstance(manifest_payload, SimulationPortfolioManifestV1)
        else SimulationPortfolioManifestV1.model_validate(manifest_payload)
    )
    # The persisted scenario/import path owns override verification.  This validates
    # the frozen manifest hash and exact 50-index/detail scope before a write.
    persisted_overrides = [
        _simulation_override_contract(item)
        for item in scenario.simulationoverride_records.order_by("id")
    ]
    validated = validate_sintera_scenario_portfolio(manifest, persisted_overrides)
    catalog = _validated_catalog_bundle(
        catalog_bundle_payload,
        manifest=validated.manifest,
    )
    _validate_team_run_scope(locked_run, catalog_link, scenario)
    _assert_persisted_scenario(
        scenario,
        organization=locked_run.organization,
        manifest=manifest,
        overrides_by_id=validated.overrides_by_id,
        name=scenario.name,
        manifest_ref=scenario.portfolio_manifest_ref,
    )
    read_models = _load_verified_read_models(
        catalog_link=catalog_link,
        manifest=manifest,
        catalog=catalog,
    )

    existing = PortfolioSnapshot.objects.filter(team_run=locked_run).first()
    if existing is not None:
        _assert_persisted_portfolio_snapshot(
            existing,
            team_run=locked_run,
            catalog_link=catalog_link,
            manifest=manifest,
            catalog=catalog,
            read_models=read_models,
        )
        return existing
    if locked_run.portfolio_snapshot_id is not None:
        raise PortfolioScanIntegrityError("TeamRun points to a missing PortfolioSnapshot")

    product_index = _portfolio_index_document(catalog)
    snapshot = PortfolioSnapshot(
        organization=locked_run.organization,
        execution_mode=locked_run.execution_mode,
        correlation_id=locked_run.correlation_id,
        simulation=True,
        scenario=scenario,
        team_run=locked_run,
        catalog_organization_link=catalog_link,
        catalog_cursor=manifest.catalog_portfolio_cursor,
        product_index=product_index,
        indexed_product_count=manifest.product_count,
        content_hash=canonical_sha256(_portfolio_snapshot_document(manifest, catalog)),
        source_versions={
            "catalog_portfolio_contract": catalog.contract_version,
            "scenario_manifest_hash": manifest.content_hash,
            "scenario_version": manifest.scenario_version,
        },
    )
    snapshot.save()
    for frozen in catalog.products:
        index = frozen.index
        PortfolioSnapshotItem(
            organization=locked_run.organization,
            execution_mode=locked_run.execution_mode,
            correlation_id=locked_run.correlation_id,
            simulation=True,
            scenario=scenario,
            portfolio_snapshot=snapshot,
            source_read_model=read_models[index.product_id],
            ordinal=frozen.ordinal,
            catalog_product_id=UUID(index.product_id),
            catalog_snapshot_id=UUID(index.snapshot_id),
            catalog_snapshot_version=index.snapshot_version,
            sequence=index.sequence,
            product_name=index.name,
            model_number=index.model_number,
            category=index.category,
            publication_status=index.status.value,
            claim_summary=index.claim_summary.model_dump(mode="json"),
            commercial_summary=index.commercial_summary.model_dump(mode="json"),
            capacity_status=index.capacity_status.value,
            certification_summary=list(index.certification_summary),
            asset_summary=index.asset_summary.model_dump(mode="json"),
            index_content_hash=index.content_hash,
        ).save()
    locked_run.portfolio_snapshot_id = snapshot.id
    locked_run.full_clean()
    locked_run.save(update_fields=["portfolio_snapshot_id", "updated_at"])
    _assert_persisted_portfolio_snapshot(
        snapshot,
        team_run=locked_run,
        catalog_link=catalog_link,
        manifest=manifest,
        catalog=catalog,
        read_models=read_models,
    )
    return snapshot


def _simulation_override_contract(item: SimulationOverride) -> SimulationProductOverrideV1:
    return SimulationProductOverrideV1.model_validate(
        {
            "contract_version": item.contract_version,
            "override_id": str(item.id),
            "scenario_id": str(item.scenario_id),
            "version": item.version,
            "catalog_product_id": str(item.catalog_product_id),
            "base_catalog_snapshot_id": str(item.base_catalog_snapshot_id),
            "base_catalog_snapshot_version": item.base_catalog_snapshot_version,
            "base_content_hash": item.base_content_hash,
            "approved_claims": item.approved_claims,
            "applications": item.applications,
            "technical_constraints": item.technical_constraints,
            "commercial_constraints": item.commercial_constraints,
            "capacity_snapshot": item.capacity_snapshot,
            "certification_snapshot": item.certification_snapshot,
            "cta_capabilities": item.cta_capabilities,
            "evidence": item.evidence,
            "reason_codes": item.reason_codes,
            "source_refs": item.source_refs,
            "content_hash": item.content_hash,
        }
    )


def _expected_assessments(
    *,
    manifest: SimulationPortfolioManifestV1,
    catalog: FrozenScenarioCatalogBundleV1,
    mandate: GrowthMandate,
    overrides_by_id: Mapping[str, SimulationProductOverrideV1],
) -> tuple[_ExpectedAssessment, ...]:
    excluded_ids = {str(value) for value in mandate.excluded_product_ids}
    if mandate.allowed_product_ids is not None:
        allowed_ids = {str(value) for value in mandate.allowed_product_ids}
        excluded_ids.update(
            item.index.product_id
            for item in catalog.products
            if item.index.product_id not in allowed_ids
        )
    allowed_regions = frozenset(str(value) for value in mandate.allowed_regions)
    details = {item.snapshot_id: item for item in catalog.product_snapshots}
    expected: list[_ExpectedAssessment] = []
    for frozen, manifest_item in zip(catalog.products, manifest.products, strict=True):
        override = (
            overrides_by_id[manifest_item.simulation_override_ref]
            if manifest_item.simulation_override_ref is not None
            else None
        )
        context = ReadinessContext(
            excluded_product_ids=frozenset(excluded_ids),
            allowed_regions=allowed_regions,
            has_simulation_override=override is not None,
        )
        index_decision = evaluate_index_readiness(frozen.index, context=context)
        effective = None
        if index_decision.requires_full_snapshot:
            detail = details.get(manifest_item.catalog_snapshot_id)
            if detail is None:
                raise PortfolioScanIntegrityError("candidate full ProductSnapshot is missing")
            effective = materialize_effective_product_snapshot(
                detail,
                manifest_item=manifest_item,
                override=override,
            )
            decision = evaluate_full_readiness(effective.snapshot, context=context)
        else:
            decision = index_decision
        if decision.status is None:
            raise PortfolioScanIntegrityError("readiness engine returned no terminal decision")
        expected.append(
            _ExpectedAssessment(
                ordinal=frozen.ordinal,
                index=frozen.index,
                manifest_item=manifest_item,
                decision=decision,
                effective_snapshot=effective,
                simulation_override=override,
            )
        )
    counts = Counter(item.decision.status for item in expected)
    if dict(counts) != EXPECTED_READINESS_COUNTS:
        raise PortfolioScanIntegrityError(f"SINTERA readiness oracle drifted: {dict(counts)!r}")
    if sum(item.effective_snapshot is not None for item in expected) != 12:
        raise PortfolioScanIntegrityError("SINTERA detail candidate set drifted from 12")
    return tuple(expected)


def _product_snapshot_values(expected: _ExpectedAssessment) -> dict[str, Any]:
    effective = expected.effective_snapshot
    if effective is None:
        raise PortfolioScanIntegrityError("index-only decision has no ProductSnapshot values")
    snapshot = effective.snapshot
    return {
        "catalog_product_id": UUID(snapshot.catalog_product_id),
        "catalog_snapshot_id": UUID(snapshot.snapshot_id),
        "catalog_snapshot_version": snapshot.snapshot_version,
        "sequence": snapshot.sequence,
        "contract_version": snapshot.contract_version,
        "publication_status": snapshot.publication_status.value,
        "product_name": snapshot.product_name,
        "model_number": snapshot.model_number,
        "category": snapshot.category,
        "facts": _as_json(snapshot.facts),
        "approved_claims": _as_json(snapshot.approved_claims),
        "applications": _as_json(snapshot.applications),
        "technical_constraints": _as_json(snapshot.technical_constraints),
        "commercial_constraints": snapshot.commercial_constraints,
        "capacity_snapshot": snapshot.capacity_snapshot,
        "certification_snapshot": snapshot.certification_snapshot,
        "asset_summary": snapshot.asset_summary.model_dump(mode="json"),
        "cta_capabilities": list(snapshot.cta_capabilities),
        "evidence_refs": _as_json(snapshot.evidence_refs),
        "catalog_source_document": dict(effective.catalog_source_document),
        "catalog_content_hash": effective.catalog_content_hash,
        "simulation_override_id": (
            UUID(expected.simulation_override.override_id)
            if expected.simulation_override is not None
            else None
        ),
        "content_hash": snapshot.content_hash,
        "catalog_created_at": _aware_datetime(snapshot.created_at),
    }


def _gate_content_hash(
    *,
    portfolio_snapshot: PortfolioSnapshot,
    team_run: TeamRun,
    expected: _ExpectedAssessment,
    gate_ordinal: int,
    product_snapshot: ProductSnapshot | None,
) -> str:
    gate = _assessment_gates(expected.decision)[gate_ordinal - 1]
    return canonical_sha256(
        {
            "rule_bundle_version": SCENARIO_RULE_BUNDLE_VERSION,
            "team_run_id": str(team_run.id),
            "mandate_id": str(team_run.mandate_id),
            "mandate_version": team_run.mandate_version,
            "portfolio_snapshot_id": str(portfolio_snapshot.id),
            "catalog_product_id": expected.index.product_id,
            "catalog_snapshot_id": expected.index.snapshot_id,
            "catalog_snapshot_version": expected.index.snapshot_version,
            "index_content_hash": expected.index.content_hash,
            "product_snapshot_id": str(product_snapshot.id) if product_snapshot else None,
            "assessment_version": 1,
            "ordinal": gate_ordinal,
            "stage": expected.decision.stage.value,
            "gate_code": gate.gate_code,
            "outcome": gate.outcome.value,
            "reason_codes": list(gate.reason_codes),
        }
    )


def _assessment_content_hash(
    *,
    portfolio_snapshot: PortfolioSnapshot,
    team_run: TeamRun,
    expected: _ExpectedAssessment,
    product_snapshot: ProductSnapshot | None,
    gate_hashes: Sequence[str],
) -> str:
    return canonical_sha256(
        {
            "rule_bundle_version": SCENARIO_RULE_BUNDLE_VERSION,
            "team_run_id": str(team_run.id),
            "mandate_id": str(team_run.mandate_id),
            "mandate_version": team_run.mandate_version,
            "portfolio_snapshot_id": str(portfolio_snapshot.id),
            "catalog_product_id": expected.index.product_id,
            "catalog_snapshot_id": expected.index.snapshot_id,
            "catalog_snapshot_version": expected.index.snapshot_version,
            "index_content_hash": expected.index.content_hash,
            "product_snapshot_id": str(product_snapshot.id) if product_snapshot else None,
            "assessment_version": 1,
            "gate_hashes": list(gate_hashes),
            "status": expected.decision.status.value,
            "reason_codes": _unique_reason_codes(expected.decision),
        }
    )


def _assert_persisted_assessments(
    *,
    portfolio_snapshot: PortfolioSnapshot,
    team_run: TeamRun,
    expected_items: Sequence[_ExpectedAssessment],
) -> PortfolioAssessmentRunResult:
    product_snapshots = {
        str(item.catalog_product_id): item for item in portfolio_snapshot.product_snapshots.all()
    }
    assessments = {
        str(item.catalog_product_id): item
        for item in portfolio_snapshot.product_promotion_assessments.all()
    }
    if len(product_snapshots) != 12 or len(assessments) != 50:
        raise PortfolioScanIntegrityError("persisted readiness result set is incomplete")
    assessment_ids: list[UUID] = []
    total_gates = 0
    for expected in expected_items:
        product_snapshot = product_snapshots.get(expected.index.product_id)
        if expected.effective_snapshot is None:
            if product_snapshot is not None:
                raise PortfolioScanIntegrityError("index-hard-fail product loaded full details")
        else:
            if product_snapshot is None:
                raise PortfolioScanIntegrityError("candidate ProductSnapshot is missing")
            for field_name, wanted in _product_snapshot_values(expected).items():
                _assert_values(
                    getattr(product_snapshot, field_name),
                    wanted,
                    label=f"ProductSnapshot[{expected.ordinal}].{field_name}",
                )
        assessment = assessments.get(expected.index.product_id)
        if assessment is None:
            raise PortfolioScanIntegrityError("product promotion assessment is missing")
        gates_by_id = {
            str(gate.id): gate
            for gate in ProductPromotionGateResult.objects.filter(id__in=assessment.gate_result_ids)
        }
        expected_gates = _assessment_gates(expected.decision)
        if len(gates_by_id) != len(expected_gates):
            raise PortfolioScanIntegrityError("persisted gate set is incomplete")
        gate_hashes: list[str] = []
        for ordinal, (gate_id, expected_gate) in enumerate(
            zip(assessment.gate_result_ids, expected_gates, strict=True),
            start=1,
        ):
            persisted_gate = gates_by_id.get(str(gate_id))
            if persisted_gate is None:
                raise PortfolioScanIntegrityError("assessment gate order contains an unknown ID")
            expected_gate_hash = _gate_content_hash(
                portfolio_snapshot=portfolio_snapshot,
                team_run=team_run,
                expected=expected,
                gate_ordinal=ordinal,
                product_snapshot=product_snapshot,
            )
            expected_gate_values = {
                "ordinal": ordinal,
                "stage": expected.decision.stage.value,
                "gate_code": expected_gate.gate_code,
                "outcome": expected_gate.outcome.value,
                "reason_codes": list(expected_gate.reason_codes),
                "product_snapshot_id": product_snapshot.id if product_snapshot else None,
                "content_hash": expected_gate_hash,
            }
            for field_name, wanted in expected_gate_values.items():
                _assert_values(
                    getattr(persisted_gate, field_name),
                    wanted,
                    label=f"GateResult[{expected.ordinal}:{ordinal}].{field_name}",
                )
            gate_hashes.append(expected_gate_hash)
        expected_assessment_values = {
            "team_run_id": team_run.id,
            "mandate_id": team_run.mandate_id,
            "mandate_version": team_run.mandate_version,
            "catalog_snapshot_id": UUID(expected.index.snapshot_id),
            "catalog_snapshot_version": expected.index.snapshot_version,
            "index_content_hash": expected.index.content_hash,
            "product_snapshot_id": product_snapshot.id if product_snapshot else None,
            "assessment_version": 1,
            "status": expected.decision.status.value,
            "reason_codes": _unique_reason_codes(expected.decision),
            "rule_bundle_version": SCENARIO_RULE_BUNDLE_VERSION,
            "content_hash": _assessment_content_hash(
                portfolio_snapshot=portfolio_snapshot,
                team_run=team_run,
                expected=expected,
                product_snapshot=product_snapshot,
                gate_hashes=gate_hashes,
            ),
        }
        for field_name, wanted in expected_assessment_values.items():
            _assert_values(
                getattr(assessment, field_name),
                wanted,
                label=f"ProductPromotionAssessment[{expected.ordinal}].{field_name}",
            )
        assessment_ids.append(assessment.id)
        total_gates += len(gate_hashes)
    counts = Counter(item.status for item in assessments.values())
    return PortfolioAssessmentRunResult(
        portfolio_snapshot_id=portfolio_snapshot.id,
        assessment_ids=tuple(assessment_ids),
        status_counts=dict(counts),
        full_snapshot_count=len(product_snapshots),
        gate_result_count=total_gates,
        created=False,
    )


@transaction.atomic
def assess_frozen_portfolio(
    *,
    team_run: TeamRun,
    portfolio_snapshot: PortfolioSnapshot,
    manifest_payload: SimulationPortfolioManifestV1 | Mapping[str, Any],
    override_bundle_payload: SimulationOverrideBundleV1 | Mapping[str, Any],
    catalog_bundle_payload: FrozenScenarioCatalogBundleV1 | Mapping[str, Any],
) -> PortfolioAssessmentRunResult:
    """Run and persist the two-stage 50-product readiness decision exactly once."""

    locked_run = (
        TeamRun.objects.select_for_update(of=("self",))
        .select_related("runtime_binding", "mandate")
        .get(id=team_run.id)
    )
    locked_snapshot = (
        PortfolioSnapshot.objects.select_for_update(of=("self",))
        .select_related("catalog_organization_link", "scenario")
        .get(id=portfolio_snapshot.id)
    )
    if locked_snapshot.team_run_id != locked_run.id:
        raise PortfolioScanIntegrityError("portfolio snapshot belongs to another TeamRun")

    override_bundle = (
        override_bundle_payload
        if isinstance(override_bundle_payload, SimulationOverrideBundleV1)
        else SimulationOverrideBundleV1.model_validate(override_bundle_payload)
    )
    validated = validate_sintera_scenario_portfolio(
        manifest_payload,
        override_bundle.overrides,
    )
    manifest = validated.manifest
    catalog = _validated_catalog_bundle(
        catalog_bundle_payload,
        manifest=manifest,
    )
    scenario = locked_snapshot.scenario
    _validate_team_run_scope(locked_run, locked_snapshot.catalog_organization_link, scenario)
    _assert_persisted_scenario(
        scenario,
        organization=locked_run.organization,
        manifest=manifest,
        overrides_by_id=validated.overrides_by_id,
        name=scenario.name,
        manifest_ref=scenario.portfolio_manifest_ref,
    )
    read_models = _load_verified_read_models(
        catalog_link=locked_snapshot.catalog_organization_link,
        manifest=manifest,
        catalog=catalog,
    )
    _assert_persisted_portfolio_snapshot(
        locked_snapshot,
        team_run=locked_run,
        catalog_link=locked_snapshot.catalog_organization_link,
        manifest=manifest,
        catalog=catalog,
        read_models=read_models,
    )
    expected_items = _expected_assessments(
        manifest=manifest,
        catalog=catalog,
        mandate=locked_run.mandate,
        overrides_by_id=validated.overrides_by_id,
    )

    persisted_count = locked_snapshot.product_promotion_assessments.count()
    dependent_count = (
        locked_snapshot.product_snapshots.count()
        + locked_snapshot.product_promotion_gate_results.count()
    )
    if persisted_count:
        result = _assert_persisted_assessments(
            portfolio_snapshot=locked_snapshot,
            team_run=locked_run,
            expected_items=expected_items,
        )
        return result
    if dependent_count:
        raise PortfolioScanIntegrityError("partial readiness persistence detected")

    snapshot_items = {str(item.catalog_product_id): item for item in locked_snapshot.items.all()}
    orm_overrides = {str(item.id): item for item in scenario.simulationoverride_records.all()}
    created_assessments: list[ProductPromotionAssessment] = []
    total_gates = 0
    for expected in expected_items:
        snapshot_item = snapshot_items[expected.index.product_id]
        product_snapshot = None
        evidence_refs: list[dict[str, Any]] = []
        if expected.effective_snapshot is not None:
            values = _product_snapshot_values(expected)
            override_id = values.pop("simulation_override_id")
            product_snapshot = ProductSnapshot(
                organization=locked_run.organization,
                execution_mode=locked_run.execution_mode,
                correlation_id=locked_run.correlation_id,
                simulation=True,
                scenario=scenario,
                portfolio_snapshot=locked_snapshot,
                portfolio_snapshot_item=snapshot_item,
                simulation_override=(
                    orm_overrides[str(override_id)] if override_id is not None else None
                ),
                **values,
            )
            product_snapshot.save()
            evidence_refs = list(product_snapshot.evidence_refs)

        gate_results: list[ProductPromotionGateResult] = []
        for gate_ordinal, gate in enumerate(_assessment_gates(expected.decision), start=1):
            gate_result = ProductPromotionGateResult(
                organization=locked_run.organization,
                execution_mode=locked_run.execution_mode,
                correlation_id=locked_run.correlation_id,
                simulation=True,
                scenario=scenario,
                team_run=locked_run,
                mandate=locked_run.mandate,
                mandate_version=locked_run.mandate_version,
                portfolio_snapshot=locked_snapshot,
                catalog_product_id=UUID(expected.index.product_id),
                catalog_snapshot_id=UUID(expected.index.snapshot_id),
                catalog_snapshot_version=expected.index.snapshot_version,
                index_content_hash=expected.index.content_hash,
                product_snapshot=product_snapshot,
                assessment_version=1,
                ordinal=gate_ordinal,
                stage=expected.decision.stage.value,
                gate_code=gate.gate_code,
                outcome=gate.outcome.value,
                reason_codes=list(gate.reason_codes),
                evidence_refs=evidence_refs,
                source_artifact_ids=[],
                rule_bundle_version=SCENARIO_RULE_BUNDLE_VERSION,
                content_hash=_gate_content_hash(
                    portfolio_snapshot=locked_snapshot,
                    team_run=locked_run,
                    expected=expected,
                    gate_ordinal=gate_ordinal,
                    product_snapshot=product_snapshot,
                ),
            )
            gate_result.save()
            gate_results.append(gate_result)
        gate_hashes = [gate.content_hash for gate in gate_results]
        assessment = ProductPromotionAssessment(
            organization=locked_run.organization,
            execution_mode=locked_run.execution_mode,
            correlation_id=locked_run.correlation_id,
            simulation=True,
            scenario=scenario,
            team_run=locked_run,
            mandate=locked_run.mandate,
            mandate_version=locked_run.mandate_version,
            portfolio_snapshot=locked_snapshot,
            catalog_product_id=UUID(expected.index.product_id),
            catalog_snapshot_id=UUID(expected.index.snapshot_id),
            catalog_snapshot_version=expected.index.snapshot_version,
            index_content_hash=expected.index.content_hash,
            product_snapshot=product_snapshot,
            assessment_version=1,
            gate_result_ids=[str(gate.id) for gate in gate_results],
            status=expected.decision.status.value,
            reason_codes=_unique_reason_codes(expected.decision),
            evidence_refs=evidence_refs,
            source_artifact_ids=[],
            rule_bundle_version=SCENARIO_RULE_BUNDLE_VERSION,
            content_hash=_assessment_content_hash(
                portfolio_snapshot=locked_snapshot,
                team_run=locked_run,
                expected=expected,
                product_snapshot=product_snapshot,
                gate_hashes=gate_hashes,
            ),
        )
        assessment.save()
        created_assessments.append(assessment)
        total_gates += len(gate_results)

    counts = Counter(item.status for item in created_assessments)
    return PortfolioAssessmentRunResult(
        portfolio_snapshot_id=locked_snapshot.id,
        assessment_ids=tuple(item.id for item in created_assessments),
        status_counts=dict(counts),
        full_snapshot_count=locked_snapshot.product_snapshots.count(),
        gate_result_count=total_gates,
        created=True,
    )
