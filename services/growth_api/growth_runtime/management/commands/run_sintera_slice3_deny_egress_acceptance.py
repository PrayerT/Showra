"""Execute the formal Slice 2→3 path under an OS deny-egress boundary."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from experiments.models import AutopilotCampaign
from experiments.services import create_dry_run_experiment_campaign
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.deny_egress import DenyEgressAssertionError, assert_deny_egress_runtime
from growth_runtime.management.commands.run_growth_portfolio_worker import (
    unsafe_worker_environment_names,
)
from growth_runtime.management.commands.run_sintera_slice2_team_run import (
    run_sintera_slice2_team_run,
)
from growth_runtime.management.commands.run_sintera_slice3_team_run import (
    run_sintera_slice3_team_run,
)
from growth_runtime.sintera_bootstrap import project_frozen_sintera_catalog
from journeys.models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    Handoff,
    HandoffType,
    ProspectJourney,
    SuppressionEntry,
    SuppressionStatus,
)
from journeys.slice3_scenario import build_sintera_slice3_provider_bundle
from organizations.models import Organization
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    DEFAULT_ORGANIZATION_NAME,
    run_sintera_slice2_acceptance,
)
from portfolio.models import ProductMarketHypothesis
from team_runtime.models import TeamRuntimeBinding
from teams.models import CompanyGrowthTeam, ExecutionMode

ACCEPTANCE_SCHEMA_VERSION = "showra.growth.slice3-deny-egress-acceptance.v1"
DEFAULT_ORGANIZATION_SLUG = "sintera-deny-egress"
SALES_HANDOFF_TYPES = (
    HandoffType.REPLY,
    HandoffType.INQUIRY,
    HandoffType.SAMPLE_REQUEST,
    HandoffType.SALES_OPPORTUNITY,
)


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise CommandError(f"{code}: {message}")


def _project_frozen_catalog(*, organization_slug: str, fixture_dir: Path) -> Organization:
    """Compatibility alias for existing deny-egress tests and callers."""

    return project_frozen_sintera_catalog(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
    )


def run_deny_egress_acceptance(
    *,
    organization_slug: str,
    timeout_seconds: int,
) -> dict[str, object]:
    try:
        network_evidence = assert_deny_egress_runtime()
    except DenyEgressAssertionError as exc:
        raise CommandError(str(exc)) from exc
    _require(
        connection.vendor == "sqlite" and str(connection.settings_dict["NAME"]) != ":memory:",
        "DENY_EGRESS_DATABASE_INVALID",
        "gate requires file-backed ephemeral SQLite",
    )
    unsafe_environment_names = unsafe_worker_environment_names()
    _require(
        not unsafe_environment_names,
        "DENY_EGRESS_CREDENTIAL_ENVIRONMENT",
        "credential-bearing environment variables are forbidden: "
        + ", ".join(unsafe_environment_names),
    )

    fixture_dir = Path(settings.BASE_DIR) / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
    scenario_origin = build_sintera_slice3_provider_bundle().fixture.origin
    _project_frozen_catalog(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
    )
    scan = run_sintera_slice2_acceptance(
        organization_slug=organization_slug,
        organization_name=DEFAULT_ORGANIZATION_NAME,
        fixture_dir=fixture_dir,
        mandate_effective_from=scenario_origin - timedelta(days=1),
    )
    portfolio = run_sintera_slice2_team_run(
        organization_slug=organization_slug,
        timeout_seconds=timeout_seconds,
    )
    _require(scan["product_count"] == 50, "PORTFOLIO_COUNT_MISMATCH", "expected 50 products")
    _require(
        portfolio["hypothesis_count"] == 6 and bool(portfolio["selected_hypothesis_id"]),
        "PORTFOLIO_SELECTION_MISMATCH",
        "formal Portfolio Workflow did not select exactly one eligible hypothesis",
    )
    _require(
        scan["external_side_effect_count"] == 0 and portfolio["external_side_effect_count"] == 0,
        "PORTFOLIO_EXTERNAL_SIDE_EFFECT",
        "Portfolio path reported a customer-side effect",
    )

    organization = Organization.objects.get(slug=organization_slug)
    team = CompanyGrowthTeam.objects.get(organization=organization)
    binding = TeamRuntimeBinding.objects.get(id=portfolio["runtime_binding_id"])
    hypothesis = ProductMarketHypothesis.objects.get(id=portfolio["selected_hypothesis_id"])
    _require(
        binding.task_queue == COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        "COMPANY_TASK_QUEUE_MISMATCH",
        "Portfolio and Journey must share the sealed Company Worker queue",
    )
    mandate = binding.mandate
    created = create_dry_run_experiment_campaign(
        organization_id=organization.id,
        team_id=team.id,
        runtime_binding_id=binding.id,
        mandate_id=mandate.id,
        hypothesis_id=hypothesis.id,
        operation_key="slice3-deny-egress:experiment:v1",
        experiment_budget=Decimal("80.00"),
        target_sample_size=10,
        daily_delivery_limit=6,
        success_criteria={"minimum_deliveries": 6, "qualified_outcomes": 1},
        stop_conditions={"complaints": 1, "claim_violations": 1},
        evaluation_due_at=scenario_origin + timedelta(days=7),
        execution_plan={"provider_profile": "OFFLINE_REPLAY", "channel": "CORPORATE_EMAIL"},
        target_count=10,
        campaign_budget_cap=Decimal("80.00"),
    )
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)

    journey = run_sintera_slice3_team_run(
        organization_id=organization.id,
        campaign_id=created.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    idempotent_reuse = run_sintera_slice3_team_run(
        organization_id=organization.id,
        campaign_id=created.campaign_id,
        timeout_seconds=timeout_seconds,
    )

    journeys = ProspectJourney.objects.filter(campaign_id=created.campaign_id)
    attempts = DeliveryAttempt.objects.filter(journey__campaign_id=created.campaign_id)
    handoffs = Handoff.objects.filter(journey__campaign_id=created.campaign_id)
    suppressions = SuppressionEntry.objects.filter(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id=binding.scenario_id,
        status=SuppressionStatus.ACTIVE,
    )
    journey_count = journeys.count()
    delivery_attempt_count = attempts.count()
    delivered_count = attempts.filter(status=DeliveryAttemptStatus.DELIVERED).count()
    provider_receipt_count = attempts.exclude(provider_receipt_ref="").count()
    provider_delivery_ref_count = attempts.exclude(provider_delivery_ref="").count()
    handoff_count = handoffs.count()
    sales_handoff_count = handoffs.filter(handoff_type__in=SALES_HANDOFF_TYPES).count()
    suppression_count = suppressions.count()

    _require(journey_count == 8, "JOURNEY_COUNT_MISMATCH", "expected 8 unique Journeys")
    _require(
        journeys.values("normalized_account_key").distinct().count() == 8,
        "JOURNEY_UNIQUENESS_MISMATCH",
        "Journey account keys are not unique",
    )
    _require(
        delivery_attempt_count
        == delivered_count
        == provider_receipt_count
        == provider_delivery_ref_count
        == 7,
        "DELIVERY_RECEIPT_MISMATCH",
        "expected 7 delivered internal attempts with complete simulation receipts",
    )
    _require(
        sales_handoff_count == 2,
        "HANDOFF_COUNT_MISMATCH",
        f"expected exactly 2 sales Handoffs; observed sales={sales_handoff_count} "
        f"all={handoff_count}",
    )
    _require(
        suppression_count == 1,
        "SUPPRESSION_COUNT_MISMATCH",
        "expected exactly 1 active Scenario-scoped suppression",
    )
    _require(
        journey["external_side_effect_count"] == 0,
        "JOURNEY_EXTERNAL_SIDE_EFFECT",
        "Journey Workflow reported a customer-side effect",
    )
    _require(
        idempotent_reuse["temporal_workflow_reused"] is True
        and DeliveryAttempt.objects.filter(journey__campaign_id=created.campaign_id).count() == 7,
        "JOURNEY_IDEMPOTENCY_MISMATCH",
        "reusing the completed Journey run changed its delivery ledger",
    )

    replay_stdout = StringIO()
    call_command(
        "replay_growth_runtime_history",
        binding_id=str(binding.id),
        history_retention_hours=24,
        stdout=replay_stdout,
    )
    replay_result = replay_stdout.getvalue().strip()
    _require(
        replay_result.startswith("Growth runtime replay passed:"),
        "TEMPORAL_REPLAY_FAILED",
        "formal history replay did not report success",
    )

    return {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "accepted": True,
        "execution_mode": ExecutionMode.DRY_RUN,
        "execution_profile": "OFFLINE_REPLAY",
        "database": {
            "backend": "sqlite",
            "ephemeral": True,
            "complementary_only": True,
            "does_not_replace_postgresql_acceptance": True,
        },
        "network": network_evidence.as_dict(),
        "runtime": {
            "worker": "formal-django-company-offline-replay-worker",
            "credential_bearing_environment_names": [],
            "namespace": binding.temporal_namespace,
            "task_queue": binding.task_queue,
            "portfolio_workflow_id": portfolio["temporal_workflow_id"],
            "journey_workflow_id": journey["temporal_workflow_id"],
        },
        "portfolio": {
            "product_count": scan["product_count"],
            "hypothesis_count": portfolio["hypothesis_count"],
            "selected_hypothesis_id": portfolio["selected_hypothesis_id"],
            "external_side_effect_count": 0,
        },
        "journey": {
            "campaign_id": str(created.campaign_id),
            "target_count": campaign.target_count,
            "processed_journey_count": journey_count,
            "journey_count": journey_count,
            "initial_delivery_count": journey["initial_delivery_count"],
            "followup_count": journey["followup_count"],
            "delivery_attempt_count": delivery_attempt_count,
            "delivery_attempt_breakdown": {
                "initial": journey["initial_delivery_count"],
                "followup": journey["followup_count"],
                "total": delivery_attempt_count,
            },
            "provider_receipt_count": provider_receipt_count,
            "handoff_count": sales_handoff_count,
            "all_handoff_count": handoff_count,
            "suppression_count": suppression_count,
            "temporal_workflow_reused": idempotent_reuse["temporal_workflow_reused"],
            "external_side_effect_count": 0,
        },
        "replay": {"passed": True, "result": replay_result},
        "external_side_effect_count": 0,
    }


class Command(BaseCommand):
    help = (
        "Run formal SINTERA Portfolio and Journey Workflows under the OS-level "
        "deny-egress acceptance boundary."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", default=DEFAULT_ORGANIZATION_SLUG)
        parser.add_argument("--timeout", type=int, default=240)

    def handle(self, *args: object, **options: object) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 30 or timeout_seconds > 600:
            raise CommandError("--timeout must be between 30 and 600 seconds")
        result = run_deny_egress_acceptance(
            organization_slug=options["organization_slug"],
            timeout_seconds=timeout_seconds,
        )
        self.stdout.write(
            json.dumps(
                result,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
