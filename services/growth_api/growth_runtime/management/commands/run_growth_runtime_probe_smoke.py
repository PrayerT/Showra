from __future__ import annotations

import asyncio
import time
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.dispatcher import TemporalRuntimeDispatcher
from growth_runtime.runtime import connect_runtime_client
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationType,
)
from organizations.services import create_organization
from team_runtime.models import (
    AgentArtifact,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
)
from team_runtime.tasks import dispatch_runtime_outbox_message, reconcile_runtime_binding
from teams.models import ExecutionMode
from teams.services import (
    authorize_and_start_team,
    control_team,
    create_growth_mandate,
    provision_company_growth_team,
)


class Command(BaseCommand):
    help = "Run the real Slice 1 PostgreSQL -> Temporal -> PydanticAI probe path."

    def add_arguments(self, parser):
        parser.add_argument("--timeout", type=int, default=30)

    def handle(self, *args, **options):
        timeout = options["timeout"]
        if timeout < 10 or timeout > 120:
            raise CommandError("--timeout must be between 10 and 120 seconds")
        if settings.GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY != 1:
            raise CommandError(
                "The strict runtime smoke requires GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1"
            )
        actor, organization = self._control_identity()
        team = provision_company_growth_team(organization=organization)
        if team.active_runtime_binding_id:
            team.active_runtime_binding.refresh_from_db()
            if team.active_runtime_binding.observed_state != RuntimeObservedState.STOPPED:
                raise CommandError(
                    "The smoke organization already has an open runtime binding; stop it first."
                )

        mandate = create_growth_mandate(
            organization=organization,
            actor=actor,
            values={
                "execution_mode": ExecutionMode.DRY_RUN,
                "portfolio_scope": {"type": "RUNTIME_PROBE_ONLY"},
                "allowed_regions": ["CN"],
                "allowed_channels": [],
                "daily_delivery_limit": 0,
                "total_budget": 0,
                "budget_period": "SMOKE_RUN",
                "max_followups": 0,
                "allowed_claim_policy": {"runtime_probe_only": True},
                "handoff_rules": {},
                "allow_auto_create_experiment": False,
                "allow_auto_promote": False,
                "experiment_budget_cap": 0,
                "program_budget_cap": 0,
            },
            request_id="runtime-probe-smoke",
        )
        binding = None
        try:
            start = authorize_and_start_team(
                organization=organization,
                mandate_id=mandate.id,
                actor=actor,
                idempotency_key=f"runtime-smoke-start:{uuid.uuid4()}",
                request_id="runtime-probe-smoke",
            )
            binding = start.runtime_binding
            self._deliver(start)
            initial_run = start.team_run
            self._wait_for_run(initial_run.id, timeout)
            start.refresh_from_db()
            if start.status != RuntimeCommandStatus.APPLIED:
                raise CommandError(f"START command did not apply: {start.status}")

            self._wait_for_snapshot(
                binding,
                timeout,
                minimum_completed_runs=1,
                minimum_continuations=1,
            )

            pause = self._control(organization, actor, RuntimeCommandType.PAUSE)
            self._deliver(pause)
            self._wait_for_observed(binding.id, RuntimeObservedState.PAUSED, timeout)

            resume = self._control(organization, actor, RuntimeCommandType.RESUME)
            self._deliver(resume)
            self._wait_for_observed(binding.id, RuntimeObservedState.RUNNING, timeout)

            wake = self._control(organization, actor, RuntimeCommandType.WAKE)
            self._deliver(wake)
            self._wait_for_run(wake.team_run_id, timeout)
            second_snapshot = self._wait_for_snapshot(
                binding,
                timeout,
                minimum_completed_runs=2,
                minimum_continuations=2,
            )

            stop = self._control(organization, actor, RuntimeCommandType.STOP)
            self._deliver(stop)
            self._wait_for_observed(binding.id, RuntimeObservedState.STOPPED, timeout)

            runs = TeamRun.objects.filter(runtime_binding=binding).order_by("created_at")
            artifacts = AgentArtifact.objects.filter(team_run__runtime_binding=binding)
            if runs.count() != 2 or artifacts.count() != 2:
                raise CommandError("Expected exactly two persisted probe runs and artifacts")
            for artifact in artifacts:
                payload = artifact.structured_payload
                if (
                    payload.get("business_provider_call_count") != 0
                    or payload.get("external_side_effect_count") != 0
                ):
                    raise CommandError("A runtime probe artifact reported a forbidden side effect")

            self.stdout.write(
                self.style.SUCCESS(
                    "Slice 1 runtime probe passed: "
                    f"organization={organization.id} binding={binding.id} "
                    f"runs={runs.count()} artifacts={artifacts.count()} "
                    f"continue_as_new={second_snapshot.continuation_count} side_effects=0"
                )
            )
        except Exception:
            if binding is not None:
                self._best_effort_stop(organization, actor, binding.id, timeout)
            raise

    @staticmethod
    def _control_identity() -> tuple[object, Organization]:
        user_model = get_user_model()
        actor, _ = user_model.objects.get_or_create(
            username="growth-runtime-smoke@showra.local",
            defaults={"email": "growth-runtime-smoke@showra.local", "is_active": True},
        )
        organization = Organization.objects.filter(slug="growth-runtime-smoke").first()
        if organization is None:
            organization = create_organization(
                actor=actor,
                name="Growth Runtime Smoke",
                slug="growth-runtime-smoke",
                organization_type=OrganizationType.SUPPLIER,
                request_id="runtime-probe-smoke",
            )
        else:
            Membership.objects.get_or_create(
                organization=organization,
                user=actor,
                defaults={"role": OrganizationRole.ORG_ADMIN},
            )
        return actor, organization

    @staticmethod
    def _control(organization, actor, command_type):
        return control_team(
            organization=organization,
            actor=actor,
            command_type=command_type,
            idempotency_key=f"runtime-smoke-{command_type.lower()}:{uuid.uuid4()}",
            request_id="runtime-probe-smoke",
        )

    def _best_effort_stop(self, organization, actor, binding_id, timeout: int) -> None:
        try:
            from team_runtime.models import TeamRuntimeBinding

            binding = TeamRuntimeBinding.objects.get(pk=binding_id)
            if binding.observed_state == RuntimeObservedState.STOPPED:
                return
            stop = self._control(organization, actor, RuntimeCommandType.STOP)
            self._deliver(stop)
            self._wait_for_observed(
                binding.id,
                RuntimeObservedState.STOPPED,
                min(timeout, 15),
            )
        except Exception as cleanup_error:  # pragma: no cover - emergency diagnostics
            self.stderr.write(self.style.WARNING(f"Runtime smoke cleanup failed: {cleanup_error}"))

    @staticmethod
    def _deliver(command) -> None:
        outbox = command.outbox_messages.get()
        result = dispatch_runtime_outbox_message.apply(
            args=[str(outbox.id)],
            throw=True,
        ).get()
        if result["status"] not in {"delivered", "noop"}:
            raise CommandError(f"Outbox delivery failed: {result}")

    @staticmethod
    def _wait_for_run(team_run_id, timeout: int) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            team_run = TeamRun.objects.get(pk=team_run_id)
            if team_run.status == TeamRunStatus.COMPLETED:
                return
            if team_run.status in {
                TeamRunStatus.CANCELLED,
                TeamRunStatus.FAILED,
                TeamRunStatus.TIMED_OUT,
            }:
                raise CommandError(f"TeamRun ended unexpectedly: {team_run.status}")
            time.sleep(0.2)
        raise CommandError("Timed out waiting for TeamRun completion")

    @staticmethod
    def _wait_for_observed(binding_id, expected_state: str, timeout: int) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = reconcile_runtime_binding.apply(
                args=[str(binding_id)],
                throw=True,
            ).get()
            if result["status"] != "reconciled":
                raise CommandError(f"Runtime reconciliation failed: {result}")
            from team_runtime.models import TeamRuntimeBinding

            binding = TeamRuntimeBinding.objects.get(pk=binding_id)
            if binding.observed_state == expected_state:
                return
            time.sleep(0.2)
        raise CommandError(f"Timed out waiting for runtime state {expected_state}")

    @staticmethod
    async def _snapshot(binding):
        runtime_settings = RuntimeConnectionSettings(
            address=settings.GROWTH_TEMPORAL_ADDRESS,
            namespace=binding.temporal_namespace,
            task_queue=binding.task_queue,
        )
        client = await connect_runtime_client(runtime_settings)
        dispatcher = TemporalRuntimeDispatcher(client, task_queue=binding.task_queue)
        return await dispatcher.get_snapshot(binding.workflow_id)

    def _wait_for_snapshot(
        self,
        binding,
        timeout: int,
        *,
        minimum_completed_runs: int,
        minimum_continuations: int,
    ):
        deadline = time.monotonic() + timeout
        latest = None
        while time.monotonic() < deadline:
            latest = asyncio.run(self._snapshot(binding))
            if (
                latest.completed_team_runs >= minimum_completed_runs
                and latest.continuation_count >= minimum_continuations
            ):
                return latest
            time.sleep(0.2)
        if latest is None:
            raise CommandError("Supervisor snapshot was unavailable")
        raise CommandError(
            "Supervisor checkpoint did not converge: "
            f"completed={latest.completed_team_runs}/{minimum_completed_runs} "
            f"continuations={latest.continuation_count}/{minimum_continuations}"
        )
