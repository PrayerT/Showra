from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from organizations.models import (
    Organization,
    OrganizationStatus,
    OrganizationType,
)
from portfolio.contracts import canonical_sha256
from portfolio.models import (
    CatalogLinkStatus,
    CatalogOrganizationLink,
    OpportunityBacklogItem,
    PortfolioSnapshotItem,
    ProductMarketHypothesis,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    SimulationScenarioStatus,
)
from portfolio.scan_services import (
    PortfolioScanIntegrityError,
    assess_frozen_portfolio,
    create_portfolio_snapshot_from_frozen_bundle,
    import_simulation_scenario,
)
from portfolio.simulation import (
    FrozenScenarioCatalogBundleV1,
    SimulationOverrideBundleV1,
    SimulationPortfolioManifestV1,
    validate_frozen_catalog_bundle,
    validate_sintera_scenario_portfolio,
)
from team_runtime.models import (
    AgentRole,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from teams.services import (
    activate_growth_mandate,
    create_growth_mandate,
    provision_company_growth_team,
)

FIXTURE_FILENAMES = {
    "manifest": "portfolio-manifest.v1.json",
    "overrides": "simulation-overrides.v1.json",
    "catalog": "catalog-fixture.v1.json",
    "oracle": "readiness-oracle.v1.json",
}
DEFAULT_ORGANIZATION_NAME = "SINTERA 粉末冶金有限公司"
PORTFOLIO_ROSTER_VERSION = COMPANY_GROWTH_ROSTER_VERSION_V1
PORTFOLIO_TASK_QUEUE = "showra-growth-portfolio-offline-replay-v1"
ACCEPTANCE_SCHEMA_VERSION = "showra.growth.sintera-slice2-acceptance.v1"

MANDATE_VALUES: dict[str, Any] = {
    "execution_mode": ExecutionMode.DRY_RUN,
    "portfolio_scope": {"scope": "ALL_PUBLISHED_PRODUCTS"},
    "allowed_product_ids": None,
    "excluded_product_ids": [],
    "allowed_regions": ["CN-JS"],
    "blocked_regions": [],
    "blocked_industries": [],
    "allowed_account_types": [
        "电动工具 OEM",
        "工业设备 OEM",
        "液压设备 OEM",
    ],
    "allowed_channels": ["CORPORATE_EMAIL"],
    # The organization authorizes one bounded Autopilot mandate up front.
    # Slice 2 still cannot create an Experiment, but its immutable portfolio
    # records remain valid when Slice 3 consumes the selected hypothesis.
    "daily_delivery_limit": 10,
    "total_budget": Decimal("500.00"),
    "budget_period": "MANDATE",
    "max_followups": 1,
    "allowed_claim_policy": {"approved_claims_only": True},
    "handoff_rules": {},
    "allow_auto_create_experiment": True,
    "allow_auto_promote": False,
    "max_active_experiments": 1,
    "max_active_programs": 1,
    "experiment_budget_cap": Decimal("100.00"),
    "program_budget_cap": Decimal("300.00"),
}

TEAM_RUN_LIMITS: dict[str, int] = {
    "max_work_items": 4,
    "max_agent_turns": 4,
    "max_model_requests": 4,
    "max_tool_calls": 0,
    "max_parallel_agents": 1,
    "per_agent_input_tokens": 4096,
    "per_agent_output_tokens": 4096,
    "total_tokens": 16384,
    "deadline_seconds": 120,
    "model_activity_attempts": 2,
    "persistence_activity_attempts": 3,
}

ROLE_WORK_ITEMS = (
    (
        AgentRole.PORTFOLIO_STRATEGIST,
        "PROPOSE_PRODUCT_MARKET_HYPOTHESIS",
        "showra.growth.portfolio-strategist-output.v1",
        "showra_growth_portfolio_strategist_v1",
    ),
    (
        AgentRole.MARKET_RESEARCHER,
        "VALIDATE_DIRECT_CUSTOMER_MARKET",
        "showra.growth.market-research-output.v1",
        "showra_growth_market_researcher_v1",
    ),
    (
        AgentRole.RISK_REVIEWER,
        "REVIEW_PRODUCT_MARKET_RISK",
        "showra.growth.risk-review-output.v1",
        "showra_growth_risk_reviewer_v1",
    ),
    (
        AgentRole.GROWTH_LEAD,
        "SELECT_PORTFOLIO_OPPORTUNITY",
        "showra.growth.growth-lead-output.v1",
        "showra_growth_growth_lead_v1",
    ),
)


class Slice2AcceptanceError(ValueError):
    """The local acceptance graph cannot be created without weakening a fence."""


@dataclass(frozen=True, slots=True)
class FixtureDocuments:
    fixture_dir: Path
    manifest: SimulationPortfolioManifestV1
    overrides: SimulationOverrideBundleV1
    catalog: FrozenScenarioCatalogBundleV1
    oracle: dict[str, Any]


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise Slice2AcceptanceError(f"required fixture is missing: {path}") from exc
    except json.JSONDecodeError as exc:
        raise Slice2AcceptanceError(f"fixture is not valid JSON: {path}") from exc
    if not isinstance(document, dict):
        raise Slice2AcceptanceError(f"fixture must contain a JSON object: {path}")
    return document


def load_sintera_slice2_fixture(fixture_dir: Path) -> FixtureDocuments:
    """Read and cross-check the four frozen Slice 2 acceptance documents."""

    root = fixture_dir.expanduser().resolve()
    documents = {
        name: _load_json_object(root / filename) for name, filename in FIXTURE_FILENAMES.items()
    }
    manifest = SimulationPortfolioManifestV1.model_validate(documents["manifest"])
    overrides = SimulationOverrideBundleV1.model_validate(documents["overrides"])
    validated = validate_sintera_scenario_portfolio(manifest, overrides.overrides)
    catalog = validate_frozen_catalog_bundle(
        documents["catalog"],
        expected_manifest=validated.manifest,
    )
    oracle = documents["oracle"]
    _validate_oracle(oracle, manifest=manifest, catalog=catalog)
    return FixtureDocuments(
        fixture_dir=root,
        manifest=manifest,
        overrides=overrides,
        catalog=catalog,
        oracle=oracle,
    )


def _validate_oracle(
    oracle: dict[str, Any],
    *,
    manifest: SimulationPortfolioManifestV1,
    catalog: FrozenScenarioCatalogBundleV1,
) -> None:
    required_keys = {
        "schema_version",
        "scenario_id",
        "catalog_portfolio_cursor",
        "product_count",
        "detail_load_count",
        "ready_model_numbers",
        "review_required_model_numbers",
        "not_ready_model_numbers",
        "expected_selected_model_number",
        "negative_fixture_ref",
        "content_hash",
    }
    if set(oracle) != required_keys:
        raise Slice2AcceptanceError("readiness oracle fields drifted from the frozen contract")
    hash_document = dict(oracle)
    expected_hash = hash_document.pop("content_hash")
    if canonical_sha256(hash_document) != expected_hash:
        raise Slice2AcceptanceError("readiness oracle content_hash mismatch")
    if (
        oracle["schema_version"] != "showra.growth.sintera-slice2-oracle.v1"
        or oracle["scenario_id"] != manifest.scenario_id
        or oracle["catalog_portfolio_cursor"] != manifest.catalog_portfolio_cursor
        or oracle["product_count"] != manifest.product_count
        or oracle["detail_load_count"] != len(catalog.product_snapshots)
    ):
        raise Slice2AcceptanceError("readiness oracle scope does not match frozen inputs")

    model_numbers = {item.index.model_number for item in catalog.products}
    status_sets = [
        set(oracle["ready_model_numbers"]),
        set(oracle["review_required_model_numbers"]),
        set(oracle["not_ready_model_numbers"]),
    ]
    if any(
        len(values) != len(source)
        for values, source in zip(
            status_sets,
            (
                oracle["ready_model_numbers"],
                oracle["review_required_model_numbers"],
                oracle["not_ready_model_numbers"],
            ),
            strict=True,
        )
    ):
        raise Slice2AcceptanceError("readiness oracle contains duplicate model numbers")
    if any(
        left & right for index, left in enumerate(status_sets) for right in status_sets[index + 1 :]
    ):
        raise Slice2AcceptanceError("readiness oracle status sets overlap")
    if set().union(*status_sets) != model_numbers:
        raise Slice2AcceptanceError("readiness oracle does not classify the frozen 50 products")
    if oracle["expected_selected_model_number"] not in status_sets[0]:
        raise Slice2AcceptanceError("oracle selection is not a READY product")


def _ensure_organization(*, slug: str, name: str) -> Organization:
    organization = Organization.objects.filter(slug=slug).first()
    if organization is None:
        organization = Organization(
            slug=slug,
            name=name,
            type=OrganizationType.SUPPLIER,
            status=OrganizationStatus.ACTIVE,
        )
        organization.full_clean()
        organization.save()
    if organization.type != OrganizationType.SUPPLIER:
        raise Slice2AcceptanceError("the acceptance organization must be a supplier")
    if organization.status != OrganizationStatus.ACTIVE:
        raise Slice2AcceptanceError("the acceptance organization must be ACTIVE")
    return organization


def _ensure_team(*, organization: Organization) -> CompanyGrowthTeam:
    team = provision_company_growth_team(
        organization=organization,
        agent_roster_version=PORTFOLIO_ROSTER_VERSION,
        request_id="slice2-acceptance",
    )
    if team.agent_roster_version != PORTFOLIO_ROSTER_VERSION:
        raise Slice2AcceptanceError("existing team uses a different frozen agent roster")
    if team.status == TeamStatus.RETIRED:
        raise Slice2AcceptanceError("a retired team cannot run Slice 2 acceptance")
    return team


def _normalized_account_type(value: str) -> str:
    return "".join(value.split()).casefold()


def _mandate_matches(
    mandate: GrowthMandate,
    *,
    expected_values: Mapping[str, Any],
) -> bool:
    for field, expected in expected_values.items():
        actual = getattr(mandate, field)
        if field in {"total_budget", "experiment_budget_cap", "program_budget_cap"}:
            if Decimal(str(actual)) != Decimal(str(expected)):
                return False
        elif field == "allowed_account_types":
            if {_normalized_account_type(value) for value in actual} != {
                _normalized_account_type(value) for value in expected
            }:
                return False
        elif actual != expected:
            return False
    return True


def _ensure_active_mandate(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    scenario_id: str,
    effective_from: datetime | None = None,
) -> GrowthMandate:
    mandate_values = dict(MANDATE_VALUES)
    if effective_from is not None:
        mandate_values["effective_from"] = effective_from
    current = (
        GrowthMandate.objects.select_for_update()
        .filter(
            organization=organization,
            company_growth_team=team,
            execution_mode=ExecutionMode.DRY_RUN,
            status__in=[MandateStatus.ACTIVE, MandateStatus.PAUSED],
        )
        .first()
    )
    if current is not None:
        if current.status != MandateStatus.ACTIVE or not _mandate_matches(
            current,
            expected_values=mandate_values,
        ):
            raise Slice2AcceptanceError(
                "existing DRY_RUN mandate is not the active frozen Slice 2 mandate"
            )
        return current

    create_key = f"slice2-acceptance:{scenario_id}:mandate:create"
    mandate = create_growth_mandate(
        organization=organization,
        actor=None,
        values=mandate_values,
        idempotency_key=create_key,
        request_id="slice2-acceptance",
    )
    return activate_growth_mandate(
        organization=organization,
        mandate_id=mandate.id,
        actor=None,
        idempotency_key=f"slice2-acceptance:{scenario_id}:mandate:activate",
        request_id="slice2-acceptance",
    )


def _ensure_catalog_link(
    *,
    organization: Organization,
    catalog_organization_id: str,
) -> CatalogOrganizationLink:
    link = (
        CatalogOrganizationLink.objects.select_for_update()
        .filter(organization=organization)
        .first()
    )
    if link is None:
        owner = CatalogOrganizationLink.objects.filter(
            catalog_organization_id=catalog_organization_id
        ).first()
        if owner is not None:
            raise Slice2AcceptanceError(
                "the frozen Catalog organization is already linked to another Growth organization"
            )
        link = CatalogOrganizationLink(
            organization=organization,
            catalog_organization_id=catalog_organization_id,
            contract_version="1.0",
            status=CatalogLinkStatus.ACTIVE,
        )
        link.full_clean()
        link.save()
    if str(link.catalog_organization_id) != catalog_organization_id:
        raise Slice2AcceptanceError("existing Catalog organization link does not match fixture")
    if link.status != CatalogLinkStatus.ACTIVE or link.contract_version != "1.0":
        raise Slice2AcceptanceError("Catalog organization link is not ACTIVE contract v1.0")
    return link


def _activate_scenario(scenario):
    if scenario.status == SimulationScenarioStatus.VALIDATED:
        scenario.status = SimulationScenarioStatus.ACTIVE
        scenario.save(update_fields=["status", "updated_at"])
    if scenario.status != SimulationScenarioStatus.ACTIVE:
        raise Slice2AcceptanceError("the frozen scenario is not ACTIVE")
    return scenario


def _ensure_runtime_binding(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    scenario,
) -> TeamRuntimeBinding:
    workflow_id = (
        f"growth-supervisor:portfolio-offline-replay:{organization.id}:"
        f"{scenario.id}:v{scenario.version}"
    )
    binding = TeamRuntimeBinding.objects.select_for_update().filter(workflow_id=workflow_id).first()
    open_binding = (
        TeamRuntimeBinding.objects.select_for_update()
        .filter(team=team)
        .exclude(observed_state=RuntimeObservedState.STOPPED)
        .first()
    )
    if open_binding is not None and (binding is None or open_binding.id != binding.id):
        raise Slice2AcceptanceError("team already has another open runtime binding")
    if binding is None:
        epoch = (
            TeamRuntimeBinding.objects.filter(team=team).aggregate(value=Max("activation_epoch"))[
                "value"
            ]
            or 0
        ) + 1
        binding = TeamRuntimeBinding(
            organization=organization,
            team=team,
            activation_epoch=epoch,
            execution_mode=ExecutionMode.DRY_RUN,
            simulation=True,
            scenario_id=scenario.id,
            scenario_version=scenario.version,
            scenario_content_hash=scenario.content_hash,
            execution_profile=ExecutionProfile.OFFLINE_REPLAY,
            mandate=mandate,
            mandate_version=mandate.version,
            temporal_namespace=settings.GROWTH_TEMPORAL_NAMESPACE,
            task_queue=PORTFOLIO_TASK_QUEUE,
            workflow_id=workflow_id,
            generation=1,
            desired_state=RuntimeDesiredState.RUNNING,
            observed_state=RuntimeObservedState.STARTING,
            last_domain_revision=1,
            started_at=timezone.now(),
            last_heartbeat_at=timezone.now(),
        )
        binding.full_clean()
        binding.save()
    expected = {
        "organization_id": organization.id,
        "team_id": team.id,
        "execution_mode": ExecutionMode.DRY_RUN,
        "simulation": True,
        "scenario_id": scenario.id,
        "scenario_version": scenario.version,
        "scenario_content_hash": scenario.content_hash,
        "execution_profile": ExecutionProfile.OFFLINE_REPLAY,
        "mandate_id": mandate.id,
        "mandate_version": mandate.version,
        "task_queue": PORTFOLIO_TASK_QUEUE,
    }
    if any(getattr(binding, field) != value for field, value in expected.items()):
        raise Slice2AcceptanceError("existing runtime binding lineage drifted")
    if binding.desired_state != RuntimeDesiredState.RUNNING:
        raise Slice2AcceptanceError("a paused or stopped runtime binding cannot scan")
    if binding.observed_state == RuntimeObservedState.PROVISIONED:
        now = timezone.now()
        binding.observed_state = RuntimeObservedState.STARTING
        binding.started_at = binding.started_at or now
        binding.last_heartbeat_at = now
        binding.save(
            update_fields=[
                "observed_state",
                "started_at",
                "last_heartbeat_at",
                "updated_at",
            ]
        )
    elif binding.observed_state not in {
        RuntimeObservedState.STARTING,
        RuntimeObservedState.RUNNING,
    }:
        raise Slice2AcceptanceError(
            "runtime binding must be STARTING or RUNNING before a portfolio scan"
        )

    if team.active_runtime_binding_id not in {None, binding.id}:
        raise Slice2AcceptanceError("team points to another active runtime binding")
    update_fields: list[str] = []
    if team.active_runtime_binding_id is None:
        team.active_runtime_binding = binding
        update_fields.append("active_runtime_binding")
    if team.status != TeamStatus.ACTIVE:
        team.status = TeamStatus.ACTIVE
        update_fields.append("status")
    if update_fields:
        team.version += 1
        update_fields.extend(["version", "updated_at"])
        team.full_clean()
        team.save(update_fields=update_fields)
    return binding


def _ensure_team_run(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    mandate: GrowthMandate,
    scenario_id,
) -> TeamRun:
    child_workflow_id = f"growth-team-run:portfolio-scan:{binding.id}:v1"
    team_run = (
        TeamRun.objects.select_for_update().filter(child_workflow_id=child_workflow_id).first()
    )
    if team_run is None:
        now = timezone.now()
        team_run = TeamRun(
            organization=organization,
            team=team,
            runtime_binding=binding,
            execution_mode=ExecutionMode.DRY_RUN,
            correlation_id=binding.correlation_id,
            simulation=True,
            scenario_id=scenario_id,
            trigger_type=TeamRunTriggerType.ACTIVATION,
            mandate=mandate,
            mandate_version=mandate.version,
            input_cursor="",
            limits=TEAM_RUN_LIMITS,
            status=TeamRunStatus.RUNNING,
            child_workflow_id=child_workflow_id,
            started_at=now,
            deadline_at=now + timedelta(minutes=10),
        )
        team_run.full_clean()
        team_run.save()
    expected = {
        "organization_id": organization.id,
        "team_id": team.id,
        "runtime_binding_id": binding.id,
        "execution_mode": ExecutionMode.DRY_RUN,
        "correlation_id": binding.correlation_id,
        "simulation": True,
        "scenario_id": scenario_id,
        "mandate_id": mandate.id,
        "mandate_version": mandate.version,
        "limits": TEAM_RUN_LIMITS,
    }
    if any(getattr(team_run, field) != value for field, value in expected.items()):
        raise Slice2AcceptanceError("existing TeamRun lineage drifted")
    if team_run.status in {
        TeamRunStatus.CANCELLED,
        TeamRunStatus.COMPLETED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }:
        raise Slice2AcceptanceError("terminal TeamRun cannot be reused by scan-only setup")
    if team_run.status == TeamRunStatus.QUEUED:
        now = timezone.now()
        team_run.status = TeamRunStatus.RUNNING
        team_run.started_at = team_run.started_at or now
        team_run.deadline_at = now + timedelta(minutes=10)
        team_run.save(update_fields=["status", "started_at", "deadline_at", "updated_at"])
    elif team_run.status != TeamRunStatus.RUNNING:
        raise Slice2AcceptanceError("TeamRun must be RUNNING before a portfolio scan")
    return team_run


def _ensure_role_work_items(
    *,
    team_run: TeamRun,
    portfolio_snapshot_id,
) -> dict[str, TeamWorkItem]:
    work_items: dict[str, TeamWorkItem] = {}
    now = timezone.now()
    for role, work_type, schema_version, agent_definition_version in ROLE_WORK_ITEMS:
        idempotency_key = f"slice2-acceptance:{team_run.id}:work-item:{role}"
        expected = {
            "organization_id": team_run.organization_id,
            "team_run_id": team_run.id,
            "execution_mode": team_run.execution_mode,
            "correlation_id": team_run.correlation_id,
            "simulation": True,
            "scenario_id": team_run.scenario_id,
            "assigned_role": role,
            "work_type": work_type,
            "subject_type": "PORTFOLIO_SNAPSHOT",
            "subject_id": portfolio_snapshot_id,
            "input_refs": [
                f"portfolio-snapshot:{portfolio_snapshot_id}",
                f"mandate:{team_run.mandate_id}:v{team_run.mandate_version}",
                f"scenario:{team_run.scenario_id}",
            ],
            "required_artifact_schema": {"schema_version": schema_version},
            "agent_definition_version": agent_definition_version,
            "prompt_version": "portfolio-prompts-v1",
            "model_snapshot": "offline-local-models-v1",
            "toolset_version": "no-tools-v1",
        }
        item = (
            TeamWorkItem.objects.select_for_update()
            .filter(
                organization_id=team_run.organization_id,
                idempotency_key=idempotency_key,
            )
            .first()
        )
        if item is None:
            item = TeamWorkItem(
                **expected,
                idempotency_key=idempotency_key,
                priority=100,
                status=TeamWorkItemStatus.QUEUED,
                attempt_count=0,
                max_attempts=2,
                not_before=now,
                deadline_at=team_run.deadline_at,
            )
            item.full_clean()
            item.save()
        if any(getattr(item, field) != value for field, value in expected.items()):
            raise Slice2AcceptanceError(f"{role} work item lineage drifted")
        if item.deadline_at != team_run.deadline_at:
            if item.status != TeamWorkItemStatus.QUEUED or item.artifacts.exists():
                raise Slice2AcceptanceError(
                    f"{role} work item deadline cannot be renewed after execution started"
                )
            item.not_before = now
            item.deadline_at = team_run.deadline_at
            item.full_clean()
            item.save(update_fields=["not_before", "deadline_at", "updated_at"])
        work_items[role] = item
    if len(work_items) != 4:
        raise Slice2AcceptanceError("the frozen portfolio roster must contain four roles")
    return work_items


def _validate_persisted_oracle(
    *,
    team_run: TeamRun,
    portfolio_snapshot_id,
    oracle: dict[str, Any],
    result,
) -> None:
    expected_counts = {
        ProductPromotionStatus.READY: len(oracle["ready_model_numbers"]),
        ProductPromotionStatus.REVIEW_REQUIRED: len(oracle["review_required_model_numbers"]),
        ProductPromotionStatus.NOT_READY: len(oracle["not_ready_model_numbers"]),
    }
    if dict(result.status_counts) != expected_counts:
        raise Slice2AcceptanceError("persisted readiness counts do not match oracle")
    if result.full_snapshot_count != oracle["detail_load_count"]:
        raise Slice2AcceptanceError("persisted detail count does not match oracle")

    assessments = ProductPromotionAssessment.objects.filter(team_run=team_run)
    model_numbers = dict(
        PortfolioSnapshotItem.objects.filter(
            portfolio_snapshot_id=portfolio_snapshot_id
        ).values_list("catalog_product_id", "model_number")
    )
    actual_by_status: dict[str, set[str]] = {
        ProductPromotionStatus.READY: set(),
        ProductPromotionStatus.REVIEW_REQUIRED: set(),
        ProductPromotionStatus.NOT_READY: set(),
    }
    for assessment in assessments:
        actual_by_status[assessment.status].add(model_numbers[assessment.catalog_product_id])
    expected_by_status = {
        ProductPromotionStatus.READY: set(oracle["ready_model_numbers"]),
        ProductPromotionStatus.REVIEW_REQUIRED: set(oracle["review_required_model_numbers"]),
        ProductPromotionStatus.NOT_READY: set(oracle["not_ready_model_numbers"]),
    }
    if actual_by_status != expected_by_status:
        raise Slice2AcceptanceError("persisted product classification does not match oracle")


@transaction.atomic
def run_sintera_slice2_acceptance(
    *,
    organization_slug: str,
    organization_name: str,
    fixture_dir: Path,
    mandate_effective_from: datetime | None = None,
) -> dict[str, Any]:
    fixture = load_sintera_slice2_fixture(fixture_dir)
    organization = _ensure_organization(slug=organization_slug, name=organization_name)
    team = _ensure_team(organization=organization)
    mandate = _ensure_active_mandate(
        organization=organization,
        team=team,
        scenario_id=fixture.manifest.scenario_id,
        effective_from=mandate_effective_from,
    )
    catalog_link = _ensure_catalog_link(
        organization=organization,
        catalog_organization_id=fixture.manifest.catalog_organization_id,
    )
    scenario = import_simulation_scenario(
        organization=organization,
        manifest_payload=fixture.manifest,
        override_bundle_payload=fixture.overrides,
    )
    scenario = _activate_scenario(scenario)
    binding = _ensure_runtime_binding(
        organization=organization,
        team=team,
        mandate=mandate,
        scenario=scenario,
    )
    team_run = _ensure_team_run(
        organization=organization,
        team=team,
        binding=binding,
        mandate=mandate,
        scenario_id=scenario.id,
    )
    portfolio_snapshot = create_portfolio_snapshot_from_frozen_bundle(
        team_run=team_run,
        catalog_link=catalog_link,
        manifest_payload=fixture.manifest,
        catalog_bundle_payload=fixture.catalog,
    )
    result = assess_frozen_portfolio(
        team_run=team_run,
        portfolio_snapshot=portfolio_snapshot,
        manifest_payload=fixture.manifest,
        override_bundle_payload=fixture.overrides,
        catalog_bundle_payload=fixture.catalog,
    )
    _validate_persisted_oracle(
        team_run=team_run,
        portfolio_snapshot_id=portfolio_snapshot.id,
        oracle=fixture.oracle,
        result=result,
    )
    work_items = _ensure_role_work_items(
        team_run=team_run,
        portfolio_snapshot_id=portfolio_snapshot.id,
    )
    if ProductMarketHypothesis.objects.filter(portfolio_snapshot=portfolio_snapshot).exists():
        raise Slice2AcceptanceError("scan-only acceptance must not create hypotheses")
    if OpportunityBacklogItem.objects.filter(last_team_run=team_run).exists():
        raise Slice2AcceptanceError("scan-only acceptance must not create backlog items")

    return {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "organization_slug": organization.slug,
        "organization_id": str(organization.id),
        "team_id": str(team.id),
        "mandate_id": str(mandate.id),
        "runtime_binding_id": str(binding.id),
        "team_run_id": str(team_run.id),
        "execution_mode": ExecutionMode.DRY_RUN,
        "execution_profile": ExecutionProfile.OFFLINE_REPLAY,
        "simulation": True,
        "scenario_id": str(scenario.id),
        "scenario_version": scenario.version,
        "scenario_content_hash": scenario.content_hash,
        "portfolio_snapshot_id": str(portfolio_snapshot.id),
        "product_count": sum(result.status_counts.values()),
        "readiness": {
            ProductPromotionStatus.READY: result.status_counts[ProductPromotionStatus.READY],
            ProductPromotionStatus.REVIEW_REQUIRED: result.status_counts[
                ProductPromotionStatus.REVIEW_REQUIRED
            ],
            ProductPromotionStatus.NOT_READY: result.status_counts[
                ProductPromotionStatus.NOT_READY
            ],
        },
        "detail_load_count": result.full_snapshot_count,
        "gate_result_count": result.gate_result_count,
        "expected_selected_model_number": fixture.oracle["expected_selected_model_number"],
        "work_items": {role: str(item.id) for role, item in work_items.items()},
        "scan_records_created": result.created,
        "provider_call_count": 0,
        "external_side_effect_count": 0,
        "hypothesis_count": 0,
        "opportunity_backlog_count": 0,
    }


class Command(BaseCommand):
    help = (
        "Run the local, idempotent SINTERA Slice 2 scan acceptance against an "
        "existing Catalog PortfolioReadModel projection."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", required=True)
        parser.add_argument(
            "--organization-name",
            default=DEFAULT_ORGANIZATION_NAME,
        )
        parser.add_argument(
            "--fixture-dir",
            default=str(
                settings.BASE_DIR / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
            ),
        )

    def handle(self, *args, **options) -> None:
        try:
            result = run_sintera_slice2_acceptance(
                organization_slug=options["organization_slug"],
                organization_name=options["organization_name"],
                fixture_dir=Path(options["fixture_dir"]),
            )
        except (
            IntegrityError,
            PydanticValidationError,
            PortfolioScanIntegrityError,
            Slice2AcceptanceError,
            ValidationError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                result,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
