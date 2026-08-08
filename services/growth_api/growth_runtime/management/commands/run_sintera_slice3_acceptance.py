"""Run the formal PostgreSQL + Temporal Slice 3 acceptance path."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from experiments.services import (
    ExperimentCampaignCreationResult,
    ExperimentCreationError,
    create_dry_run_experiment_campaign,
)
from growth_runtime.management.commands.bootstrap_sintera_slice3_context import (
    bootstrap_sintera_slice3_context,
)
from growth_runtime.management.commands.run_sintera_slice3_team_run import (
    run_sintera_slice3_team_run,
)
from growth_runtime.slice3_acceptance import (
    Slice3AcceptanceAssertionError,
    assert_slice3_ledger,
)
from portfolio.models import (
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    SimulationScenario,
)
from team_runtime.models import TeamRuntimeBinding
from teams.models import GrowthMandate, MandateStatus

ACCEPTANCE_SCHEMA_VERSION = "showra.growth.sintera-slice3-postgresql-acceptance.v1"
# v2 pins the persisted logical-clock checkpoint and the versioned page/channel
# provider contract required by the Slice 4 graduation gate.  Reusing the v1
# operation key could silently select a pre-checkpoint acceptance Campaign.
EXPERIMENT_OPERATION_KEY = "sintera-slice3-acceptance:experiment:v2"


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise CommandError(f"{code}: {message}")


def _create_or_reuse_experiment(
    *,
    organization_id: UUID,
    team_id: UUID,
    binding: TeamRuntimeBinding,
    mandate: GrowthMandate,
    hypothesis: ProductMarketHypothesis,
    scenario_clock_origin: datetime,
) -> ExperimentCampaignCreationResult:
    decision_at = scenario_clock_origin
    return create_dry_run_experiment_campaign(
        organization_id=organization_id,
        team_id=team_id,
        runtime_binding_id=binding.id,
        mandate_id=mandate.id,
        hypothesis_id=hypothesis.id,
        operation_key=EXPERIMENT_OPERATION_KEY,
        experiment_budget=Decimal("80.00"),
        target_sample_size=10,
        daily_delivery_limit=10,
        success_criteria={"minimum_deliveries": 6, "qualified_outcomes": 1},
        stop_conditions={"complaints": 1, "claim_violations": 1},
        evaluation_due_at=decision_at + timedelta(days=7),
        execution_plan={"provider_profile": "OFFLINE_REPLAY", "channel": "CORPORATE_EMAIL"},
        target_count=10,
        campaign_budget_cap=Decimal("80.00"),
        decision_at=decision_at,
    )


def run_postgresql_slice3_acceptance(
    *,
    organization_slug: str,
    fixture_dir: Path,
    timeout_seconds: int,
) -> dict[str, object]:
    if connection.vendor != "postgresql":
        raise CommandError(
            "POSTGRESQL_REQUIRED: formal Slice 3 acceptance refuses non-PostgreSQL databases"
        )

    context = bootstrap_sintera_slice3_context(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
        timeout_seconds=timeout_seconds,
    )
    portfolio = context["portfolio"]
    _require(
        portfolio.get("product_count") == 50,
        "SLICE3_PORTFOLIO_COUNT_MISMATCH",
        "Portfolio must classify exactly 50 products",
    )
    _require(
        portfolio.get("hypothesis_count") == 6,
        "SLICE3_HYPOTHESIS_COUNT_MISMATCH",
        "Portfolio must persist exactly 6 hypotheses",
    )
    _require(
        context.get("external_side_effect_count") == 0
        and portfolio.get("external_side_effect_count") == 0,
        "SLICE3_PORTFOLIO_EXTERNAL_SIDE_EFFECT",
        "context or Portfolio reported an external side effect",
    )

    binding = TeamRuntimeBinding.objects.get(id=context["runtime_binding_id"])
    scenario = SimulationScenario.objects.get(
        id=binding.scenario_id,
        organization_id=context["organization_id"],
    )
    mandate = GrowthMandate.objects.get(id=context["mandate_id"])
    try:
        hypothesis = ProductMarketHypothesis.objects.get(
            id=context["selected_hypothesis_id"],
            team_id=context["team_id"],
            mandate=mandate,
            portfolio_snapshot_id=context["portfolio_snapshot_id"],
        )
    except (
        ProductMarketHypothesis.DoesNotExist,
        KeyError,
        ValidationError,
        ValueError,
        TypeError,
    ) as exc:
        raise CommandError(
            "SLICE3_PINNED_HYPOTHESIS_MISSING: context hypothesis does not resolve "
            "to the frozen Portfolio lineage"
        ) from exc
    allowed_hypothesis_statuses = {
        ProductMarketHypothesisStatus.SELECTED,
        ProductMarketHypothesisStatus.TESTING,
    }
    if context.get("context_created") is False:
        allowed_hypothesis_statuses.add(ProductMarketHypothesisStatus.VALIDATED)
    _require(
        hypothesis.status in allowed_hypothesis_statuses,
        "SLICE3_PINNED_HYPOTHESIS_STATE_INVALID",
        "pinned hypothesis is not valid for this acceptance phase",
    )
    _require(
        mandate.status == MandateStatus.ACTIVE and mandate.effective_from <= scenario.clock_origin,
        "SLICE3_MANDATE_CLOCK_FENCE_MISMATCH",
        "ACTIVE Mandate must already cover the frozen Scenario clock origin",
    )

    created = _create_or_reuse_experiment(
        organization_id=UUID(context["organization_id"]),
        team_id=UUID(context["team_id"]),
        binding=binding,
        mandate=mandate,
        hypothesis=hypothesis,
        scenario_clock_origin=scenario.clock_origin,
    )
    experiment_replay = _create_or_reuse_experiment(
        organization_id=UUID(context["organization_id"]),
        team_id=UUID(context["team_id"]),
        binding=binding,
        mandate=mandate,
        hypothesis=hypothesis,
        scenario_clock_origin=scenario.clock_origin,
    )
    _require(
        hypothesis.status != ProductMarketHypothesisStatus.VALIDATED or not created.created,
        "SLICE3_VALIDATED_HYPOTHESIS_WITHOUT_EXPERIMENT_RECEIPT",
        "VALIDATED replay must reuse the exact frozen Experiment command",
    )
    _require(
        experiment_replay.created is False
        and experiment_replay.experiment_id == created.experiment_id
        and experiment_replay.campaign_id == created.campaign_id,
        "SLICE3_EXPERIMENT_IDEMPOTENCY_MISMATCH",
        "stable operation key did not reuse Experiment and Campaign",
    )

    first_journey = run_sintera_slice3_team_run(
        organization_id=UUID(context["organization_id"]),
        campaign_id=created.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    first_ledger = assert_slice3_ledger(
        campaign_id=created.campaign_id,
        journey_summary=first_journey,
    )
    replayed_journey = run_sintera_slice3_team_run(
        organization_id=UUID(context["organization_id"]),
        campaign_id=created.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    replayed_ledger = assert_slice3_ledger(
        campaign_id=created.campaign_id,
        journey_summary=replayed_journey,
    )
    _require(
        replayed_journey.get("temporal_workflow_reused") is True
        and replayed_ledger == first_ledger,
        "SLICE3_JOURNEY_IDEMPOTENCY_MISMATCH",
        "Journey rerun changed the persisted ledger",
    )

    replay_stdout = StringIO()
    call_command(
        "replay_growth_runtime_history",
        binding_id=str(binding.id),
        no_color=True,
        stdout=replay_stdout,
    )
    replay_result = replay_stdout.getvalue().strip()
    history_match = re.search(r"histories=(\d+)", replay_result)
    _require(
        replay_result.startswith("Growth runtime replay passed:")
        and history_match is not None
        and int(history_match.group(1)) >= 2,
        "SLICE3_TEMPORAL_REPLAY_INCOMPLETE",
        (
            "current binding must replay Portfolio and Journey histories; "
            f"replay_result={replay_result!r}"
        ),
    )

    return {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "accepted": True,
        "database": {"backend": "postgresql", "authoritative": True},
        "organization_id": context["organization_id"],
        "team_id": context["team_id"],
        "runtime_binding_id": str(binding.id),
        "mandate_id": str(mandate.id),
        "scenario_clock_origin": scenario.clock_origin.isoformat(),
        "context_created": context["context_created"],
        "experiment_created": created.created,
        "experiment_id": str(created.experiment_id),
        "campaign_id": str(created.campaign_id),
        "operation_key": EXPERIMENT_OPERATION_KEY,
        "portfolio": {
            "product_count": 50,
            "hypothesis_count": 6,
            "selected_hypothesis_count": 1,
            "selected_hypothesis_id": str(hypothesis.id),
            "external_side_effect_count": 0,
        },
        "journey": first_ledger.as_dict(),
        "idempotency": {
            "experiment_campaign_reused": True,
            "journey_workflow_reused": True,
            "ledger_unchanged": True,
        },
        "replay": {"passed": True, "result": replay_result},
        "external_side_effect_count": 0,
    }


class Command(BaseCommand):
    help = (
        "Run or reuse formal SINTERA Slice 3 on an already running PostgreSQL/Temporal "
        "stack. This command never starts or stops a Worker."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", required=True)
        parser.add_argument(
            "--fixture-dir",
            default=str(
                settings.BASE_DIR / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
            ),
        )
        parser.add_argument("--timeout", type=int, default=300)

    def handle(self, *args: object, **options: object) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 30 or timeout_seconds > 600:
            raise CommandError("--timeout must be between 30 and 600 seconds")
        try:
            result = run_postgresql_slice3_acceptance(
                organization_slug=options["organization_slug"],
                fixture_dir=Path(options["fixture_dir"]),
                timeout_seconds=timeout_seconds,
            )
        except (ExperimentCreationError, Slice3AcceptanceAssertionError) as exc:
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
