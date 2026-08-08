from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError
from pydantic import ValidationError as PydanticValidationError
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError

from common.exceptions import GrowthConflict
from experiments.models import (
    GraduationDecision,
    GraduationDecisionType,
    GrowthProgram,
    MarketExperiment,
    MarketExperimentStatus,
)
from growth_runtime.config import RuntimeConfigurationError
from growth_runtime.management.commands.run_sintera_slice2_team_run import (
    run_sintera_slice2_team_run,
)
from growth_runtime.portfolio_django_port import PortfolioRuntimePersistenceConflict
from portfolio.hypothesis_services import HypothesisApplicationError
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    Slice2AcceptanceError,
    load_sintera_slice2_fixture,
)
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from portfolio.scan_services import PortfolioScanIntegrityError
from team_runtime.portfolio_services import PortfolioTeamRunExecutionError
from team_runtime.slice3_context_services import (
    SLICE3_CONTEXT_SCHEMA_VERSION,
    Slice3ContextUpgradeError,
    upgrade_sintera_slice3_context,
)


def _assert_validated_replay_lineage(*, context, hypothesis) -> None:
    """Prove VALIDATED is a receipted downstream transition, not drift."""

    experiments = list(
        MarketExperiment.objects.filter(
            organization_id=context.organization_id,
            team_id=context.team_id,
            mandate_id=context.mandate_id,
            hypothesis=hypothesis,
            product_snapshot_id=hypothesis.product_snapshot_id,
            runtime_binding_id=context.binding_id,
            status=MarketExperimentStatus.PROMOTED,
        )
    )
    if len(experiments) != 1:
        raise Slice3ContextUpgradeError(
            "SLICE3_CONTEXT_VALIDATED_LINEAGE_INVALID",
            "VALIDATED replay requires exactly one PROMOTED source Experiment",
        )
    experiment = experiments[0]
    decisions = list(
        GraduationDecision.objects.filter(
            organization_id=context.organization_id,
            experiment=experiment,
            hypothesis=hypothesis,
            decision=GraduationDecisionType.PROMOTE,
        )
    )
    programs = list(
        GrowthProgram.objects.filter(
            organization_id=context.organization_id,
            source_experiment=experiment,
            hypothesis=hypothesis,
            runtime_binding_id=context.binding_id,
        )
    )
    if (
        len(decisions) != 1
        or len(programs) != 1
        or programs[0].statistics.get("graduation_decision_ref")
        != f"graduation-decision:{decisions[0].id}"
    ):
        raise Slice3ContextUpgradeError(
            "SLICE3_CONTEXT_VALIDATED_LINEAGE_INVALID",
            "VALIDATED replay has no unique PROMOTE decision and GrowthProgram receipt",
        )


def bootstrap_sintera_slice3_context(
    *,
    organization_slug: str,
    fixture_dir: Path,
    timeout_seconds: int,
) -> dict:
    fixture = load_sintera_slice2_fixture(fixture_dir)
    context = upgrade_sintera_slice3_context(
        organization_slug=organization_slug,
        manifest_payload=fixture.manifest.model_dump(mode="json"),
        override_bundle_payload=fixture.overrides.model_dump(mode="json"),
        catalog_bundle_payload=fixture.catalog.model_dump(mode="json"),
    )
    portfolio = run_sintera_slice2_team_run(
        organization_slug=organization_slug,
        timeout_seconds=timeout_seconds,
    )
    pinned_hypothesis_id = portfolio.get("selected_hypothesis_id")
    try:
        pinned_hypothesis = ProductMarketHypothesis.objects.get(
            id=pinned_hypothesis_id,
            team_id=context.team_id,
            mandate_id=context.mandate_id,
            portfolio_snapshot_id=context.portfolio_snapshot_id,
        )
    except (
        ProductMarketHypothesis.DoesNotExist,
        ValidationError,
        ValueError,
        TypeError,
    ) as exc:
        raise Slice3ContextUpgradeError(
            "SLICE3_CONTEXT_PINNED_HYPOTHESIS_MISSING",
            "Portfolio result does not resolve to the upgraded context lineage",
        ) from exc
    allowed_statuses = {
        ProductMarketHypothesisStatus.SELECTED,
        ProductMarketHypothesisStatus.TESTING,
    }
    if not context.created:
        allowed_statuses.add(ProductMarketHypothesisStatus.VALIDATED)
    if pinned_hypothesis.status not in allowed_statuses:
        raise Slice3ContextUpgradeError(
            "SLICE3_CONTEXT_NEW_LINEAGE_INVALID",
            "pinned Portfolio hypothesis is not valid for this bootstrap phase",
        )
    if pinned_hypothesis.status == ProductMarketHypothesisStatus.VALIDATED:
        _assert_validated_replay_lineage(
            context=context,
            hypothesis=pinned_hypothesis,
        )
    return {
        "schema_version": SLICE3_CONTEXT_SCHEMA_VERSION,
        "organization_id": str(context.organization_id),
        "team_id": str(context.team_id),
        "old_mandate_id": str(context.old_mandate_id),
        "old_binding_id": str(context.old_binding_id),
        "old_selected_hypothesis_id": str(context.old_selected_hypothesis_id),
        "mandate_id": str(context.mandate_id),
        "mandate_version": context.mandate_version,
        "runtime_binding_id": str(context.binding_id),
        "activation_epoch": context.activation_epoch,
        "team_run_id": str(context.team_run_id),
        "portfolio_snapshot_id": str(context.portfolio_snapshot_id),
        "selected_hypothesis_id": str(pinned_hypothesis.id),
        "context_created": context.created,
        "portfolio": portfolio,
        "external_side_effect_count": context.external_side_effect_count,
    }


class Command(BaseCommand):
    help = (
        "Safely supersede the legacy SINTERA Slice 2 context, rebuild its frozen "
        "50-product Portfolio lineage, and run the new Portfolio TeamRun."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", required=True)
        parser.add_argument(
            "--fixture-dir",
            default=str(
                settings.BASE_DIR / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
            ),
        )
        parser.add_argument("--timeout", type=int, default=120)

    def handle(self, *args, **options) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 10 or timeout_seconds > 300:
            raise CommandError("--timeout must be between 10 and 300 seconds")
        try:
            result = bootstrap_sintera_slice3_context(
                organization_slug=options["organization_slug"],
                fixture_dir=Path(options["fixture_dir"]),
                timeout_seconds=timeout_seconds,
            )
        except (
            HypothesisApplicationError,
            GrowthConflict,
            IntegrityError,
            PortfolioRuntimePersistenceConflict,
            PortfolioScanIntegrityError,
            PortfolioTeamRunExecutionError,
            PydanticValidationError,
            RPCError,
            RuntimeConfigurationError,
            Slice2AcceptanceError,
            Slice3ContextUpgradeError,
            TemporalError,
            TimeoutError,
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
