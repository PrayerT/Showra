from __future__ import annotations

import json
import time
import uuid

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationType,
)
from organizations.services import create_organization
from team_runtime.models import (
    AgentArtifact,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from team_runtime.tasks import dispatch_runtime_outbox_message, reconcile_runtime_binding
from teams.models import ExecutionMode
from teams.services import (
    authorize_and_start_team,
    control_team,
    create_growth_mandate,
    provision_company_growth_team,
)

ORGANIZATION_SLUG = "growth-worker-recovery"
CONTROL_ACTOR_USERNAME = "growth-worker-recovery@showra.local"
REQUEST_ID_PREFIX = "growth-worker-recovery"
TERMINAL_RUN_STATUSES = {
    TeamRunStatus.COMPLETED,
    TeamRunStatus.CANCELLED,
    TeamRunStatus.FAILED,
    TeamRunStatus.TIMED_OUT,
}
OPEN_RUN_STATUSES = {
    TeamRunStatus.QUEUED,
    TeamRunStatus.RUNNING,
}
RECOVERY_DELAY_SECONDS = 10


class Command(BaseCommand):
    help = (
        "Prepare and verify a Slice 1 RUNTIME_PROBE across a deliberate Growth Agent "
        "Worker outage. Use scripts/growth/worker-recovery-check.sh for the complete drill."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "action",
            choices=("preflight", "prepare", "wait", "cleanup"),
        )
        parser.add_argument("--probe-id", required=True)
        parser.add_argument("--timeout", type=int, default=60)
        parser.add_argument("--settle-seconds", type=float, default=1.0)

    def handle(self, *args, **options):
        action = options["action"]
        probe_id = self._probe_id(options["probe_id"])
        timeout = options["timeout"]
        settle_seconds = options["settle_seconds"]
        if timeout < 10 or timeout > 180:
            raise CommandError("--timeout must be between 10 and 180 seconds")
        if settle_seconds < 0.2 or settle_seconds > 5:
            raise CommandError("--settle-seconds must be between 0.2 and 5 seconds")

        if action in {"wait", "cleanup"}:
            prepared = self._find_prepared_probe(probe_id=probe_id)
            if prepared is None:
                if action == "cleanup":
                    self._write_result(action=action, probe_id=probe_id, status="not_prepared")
                    return
                raise CommandError("No prepared recovery probe was found for --probe-id")
            actor, organization, command = prepared
            if action == "cleanup":
                self._ensure_stopped(
                    organization=organization,
                    actor=actor,
                    start_command=command,
                    probe_id=probe_id,
                    timeout=timeout,
                )
                self._write_result(
                    action=action,
                    probe_id=probe_id,
                    status="stopped",
                    command=command,
                )
                return

            self._wait_and_verify(
                organization=organization,
                actor=actor,
                start_command=command,
                probe_id=probe_id,
                timeout=timeout,
            )
            self._write_result(
                action=action,
                probe_id=probe_id,
                status="recovered",
                command=command,
            )
            return

        actor, organization = self._control_identity()
        team = provision_company_growth_team(organization=organization)
        if action == "preflight":
            self._preflight(team=team, probe_id=probe_id)
            self._write_result(action=action, probe_id=probe_id, status="ready")
            return
        if action == "prepare":
            command = self._prepare(
                organization=organization,
                actor=actor,
                probe_id=probe_id,
                timeout=timeout,
                settle_seconds=settle_seconds,
            )
            self._write_result(
                action=action,
                probe_id=probe_id,
                status="running_before_worker_kill",
                command=command,
            )
            return

    @staticmethod
    def _probe_id(raw_probe_id: str) -> str:
        try:
            return str(uuid.UUID(raw_probe_id))
        except (TypeError, ValueError) as exc:
            raise CommandError("--probe-id must be a UUID") from exc

    @staticmethod
    def _request_id(probe_id: str) -> str:
        return f"{REQUEST_ID_PREFIX}:{probe_id}"

    @staticmethod
    def _idempotency_key(probe_id: str, operation: str) -> str:
        return f"{REQUEST_ID_PREFIX}:{probe_id}:{operation}"

    @staticmethod
    def _control_identity() -> tuple[object, Organization]:
        user_model = get_user_model()
        actor, _ = user_model.objects.get_or_create(
            username=CONTROL_ACTOR_USERNAME,
            defaults={
                "email": CONTROL_ACTOR_USERNAME,
                "is_active": True,
            },
        )
        organization = Organization.objects.filter(slug=ORGANIZATION_SLUG).first()
        if organization is None:
            organization = create_organization(
                actor=actor,
                name="Growth Worker Recovery Probe",
                slug=ORGANIZATION_SLUG,
                organization_type=OrganizationType.SUPPLIER,
                request_id=REQUEST_ID_PREFIX,
            )
        elif organization.type != OrganizationType.SUPPLIER:
            raise CommandError("The worker recovery organization must be a SUPPLIER")
        else:
            Membership.objects.get_or_create(
                organization=organization,
                user=actor,
                defaults={"role": OrganizationRole.ORG_ADMIN},
            )
        return actor, organization

    def _find_prepared_probe(
        self,
        *,
        probe_id: str,
    ) -> tuple[object, Organization, RuntimeCommand] | None:
        """Resolve an existing probe without provisioning any control-plane rows."""

        organization = Organization.objects.filter(slug=ORGANIZATION_SLUG).first()
        if organization is None:
            return None
        command = self._start_command(organization=organization, probe_id=probe_id)
        if command is None:
            return None
        if organization.type != OrganizationType.SUPPLIER:
            raise CommandError("The worker recovery organization must be a SUPPLIER")

        actor = get_user_model().objects.filter(username=CONTROL_ACTOR_USERNAME).first()
        if actor is None or not actor.is_active:
            raise CommandError("The prepared recovery probe control actor is missing")
        membership = Membership.objects.filter(
            organization=organization,
            user=actor,
            role=OrganizationRole.ORG_ADMIN,
            is_active=True,
        ).first()
        if membership is None:
            raise CommandError("The prepared recovery probe control membership is missing")
        return actor, organization, command

    def _preflight(self, *, team, probe_id: str) -> None:
        if self._start_command(organization=team.organization, probe_id=probe_id) is not None:
            raise CommandError("--probe-id has already been used; choose a new UUID")
        self._assert_exclusive_open_team_runs()
        if (
            TeamRuntimeBinding.objects.filter(team=team)
            .exclude(observed_state=RuntimeObservedState.STOPPED)
            .exists()
        ):
            raise CommandError(
                "The recovery organization has an open runtime binding; clean it up first"
            )

    def _prepare(
        self,
        *,
        organization: Organization,
        actor,
        probe_id: str,
        timeout: int,
        settle_seconds: float,
    ) -> RuntimeCommand:
        command = self._start_command(organization=organization, probe_id=probe_id)
        self._assert_exclusive_open_team_runs(
            recovery_team_run_id=command.team_run_id if command is not None else None
        )
        if command is None:
            # Keep START/outbox invisible until the probe-only recovery delay is
            # pinned on the TeamRun. Otherwise a concurrent outbox dispatcher can
            # construct a zero-delay Workflow input before this command updates it.
            with transaction.atomic():
                team = provision_company_growth_team(organization=organization)
                # provision_company_growth_team locks the organization, so re-read
                # the idempotency key here before deciding to create a new epoch.
                command = self._start_command(
                    organization=organization,
                    probe_id=probe_id,
                )
                if command is None:
                    if (
                        TeamRuntimeBinding.objects.select_for_update()
                        .filter(team=team)
                        .exclude(observed_state=RuntimeObservedState.STOPPED)
                        .exists()
                    ):
                        raise CommandError(
                            "The recovery organization has an open runtime binding; "
                            "clean it up first"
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
                            "budget_period": "WORKER_RECOVERY_PROBE",
                            "max_followups": 0,
                            "allowed_claim_policy": {"runtime_probe_only": True},
                            "handoff_rules": {},
                            "allow_auto_create_experiment": False,
                            "allow_auto_promote": False,
                            "experiment_budget_cap": 0,
                            "program_budget_cap": 0,
                        },
                        idempotency_key=self._idempotency_key(probe_id, "mandate"),
                        request_id=self._request_id(probe_id),
                    )
                    command = authorize_and_start_team(
                        organization=organization,
                        mandate_id=mandate.id,
                        actor=actor,
                        idempotency_key=self._idempotency_key(probe_id, "start"),
                        request_id=self._request_id(probe_id),
                    )
                self._pin_recovery_delay(command=command)
        else:
            with transaction.atomic():
                self._pin_recovery_delay(command=command)

        team_run = command.team_run
        team_run.refresh_from_db()
        self._deliver(command)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            team_run.refresh_from_db()
            if team_run.status == TeamRunStatus.RUNNING:
                break
            if team_run.status in TERMINAL_RUN_STATUSES:
                raise CommandError(
                    "The recovery TeamRun became terminal before the Worker kill: "
                    f"{team_run.status}"
                )
            time.sleep(0.1)
        else:
            raise CommandError("Timed out waiting for the recovery TeamRun to start")

        settle_deadline = time.monotonic() + settle_seconds
        while time.monotonic() < settle_deadline:
            team_run.refresh_from_db()
            self._assert_probe_still_inflight(team_run=team_run)
            time.sleep(0.1)
        team_run.refresh_from_db()
        self._assert_probe_still_inflight(team_run=team_run)
        command.refresh_from_db()
        outbox = command.outbox_messages.get()
        outbox.refresh_from_db()
        if (
            command.status
            not in {
                RuntimeCommandStatus.DELIVERED,
                RuntimeCommandStatus.APPLIED,
            }
            or outbox.status != OutboxStatus.DELIVERED
        ):
            raise CommandError("The runtime probe was not durably delivered to Temporal")
        self._assert_exclusive_open_team_runs(recovery_team_run_id=team_run.id)
        return command

    @staticmethod
    def _assert_exclusive_open_team_runs(
        *,
        recovery_team_run_id: uuid.UUID | None = None,
    ) -> None:
        open_runs = TeamRun.objects.filter(status__in=OPEN_RUN_STATUSES)
        if recovery_team_run_id is not None:
            open_runs = open_runs.exclude(pk=recovery_team_run_id)
        conflicts = list(open_runs.order_by("created_at", "id").values_list("id", "status")[:5])
        if conflicts:
            summary = ", ".join(f"{team_run_id}:{status}" for team_run_id, status in conflicts)
            raise CommandError(
                "The Worker recovery drill requires exclusive runtime ownership; "
                f"found other QUEUED/RUNNING TeamRun(s): {summary}"
            )

    @staticmethod
    def _pin_recovery_delay(*, command: RuntimeCommand) -> None:
        team_run = TeamRun.objects.select_for_update().get(pk=command.team_run_id)
        outbox = command.outbox_messages.select_for_update().get()
        current_delay = team_run.limits.get("recovery_delay_seconds")
        if current_delay != RECOVERY_DELAY_SECONDS:
            if (
                team_run.status != TeamRunStatus.QUEUED
                or outbox.status != OutboxStatus.PENDING
                or outbox.attempt_count != 0
            ):
                raise CommandError(
                    "The prepared recovery TeamRun was dispatched without the required "
                    "recovery delay"
                )
            limits = dict(team_run.limits)
            limits["recovery_delay_seconds"] = RECOVERY_DELAY_SECONDS
            team_run.limits = limits
            team_run.full_clean()
            team_run.save(update_fields=["limits", "updated_at"])
        if team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
            raise CommandError(
                f"The prepared recovery TeamRun is already terminal: {team_run.status}"
            )

    @staticmethod
    def _assert_probe_still_inflight(*, team_run: TeamRun) -> None:
        if team_run.status != TeamRunStatus.RUNNING:
            raise CommandError(
                f"The recovery TeamRun left RUNNING before the Worker kill: {team_run.status}"
            )
        if AgentArtifact.objects.filter(team_run=team_run).exists():
            raise CommandError("The recovery TeamRun produced an artifact before the Worker kill")

    def _wait_and_verify(
        self,
        *,
        organization: Organization,
        actor,
        start_command: RuntimeCommand,
        probe_id: str,
        timeout: int,
    ) -> None:
        team_run = start_command.team_run
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            team_run.refresh_from_db()
            if team_run.status in TERMINAL_RUN_STATUSES:
                break
            time.sleep(0.2)
        else:
            self._cleanup_after_failure(
                organization=organization,
                actor=actor,
                start_command=start_command,
                probe_id=probe_id,
                timeout=min(timeout, 15),
            )
            raise CommandError("Timed out waiting for the recovered TeamRun to become terminal")

        failure: CommandError | None = None
        if team_run.status != TeamRunStatus.COMPLETED:
            failure = CommandError(f"Recovered TeamRun ended unexpectedly: {team_run.status}")
        else:
            try:
                self._validate_completed_probe(team_run)
            except CommandError as exc:
                failure = exc

        self._ensure_stopped(
            organization=organization,
            actor=actor,
            start_command=start_command,
            probe_id=probe_id,
            timeout=timeout,
        )
        if failure:
            raise failure

    @staticmethod
    def _validate_completed_probe(team_run: TeamRun) -> None:
        if team_run.recovery_count < 1:
            raise CommandError("Recovered TeamRun did not record an in-flight Worker recovery")
        artifacts = AgentArtifact.objects.filter(team_run=team_run)
        if artifacts.count() != 1:
            raise CommandError("Recovered TeamRun must persist exactly one probe artifact")
        artifact = artifacts.get()
        payload = artifact.structured_payload
        if (
            artifact.artifact_type != "RUNTIME_PROBE"
            or payload.get("business_provider_call_count") != 0
            or payload.get("external_side_effect_count") != 0
            or f"agent-artifact:{artifact.id}" not in team_run.result_refs
        ):
            raise CommandError("Recovered TeamRun violated the runtime probe contract")

    def _cleanup_after_failure(self, **kwargs) -> None:
        try:
            self._ensure_stopped(**kwargs)
        except Exception as exc:  # pragma: no cover - emergency diagnostic path
            self.stderr.write(self.style.WARNING(f"Recovery probe cleanup failed: {exc}"))

    def _ensure_stopped(
        self,
        *,
        organization: Organization,
        actor,
        start_command: RuntimeCommand,
        probe_id: str,
        timeout: int,
    ) -> None:
        binding = start_command.runtime_binding
        binding.refresh_from_db()
        if binding.observed_state == RuntimeObservedState.STOPPED:
            return

        stop_key = self._idempotency_key(probe_id, "stop")
        stop = RuntimeCommand.objects.filter(
            organization=organization,
            idempotency_key=stop_key,
            command_type=RuntimeCommandType.STOP,
        ).first()
        if stop is None:
            stop = control_team(
                organization=organization,
                actor=actor,
                command_type=RuntimeCommandType.STOP,
                idempotency_key=stop_key,
                request_id=self._request_id(probe_id),
            )
        self._deliver(stop)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            binding.refresh_from_db()
            if binding.observed_state == RuntimeObservedState.STOPPED:
                return
            result = reconcile_runtime_binding.apply(
                args=[str(binding.id)],
                throw=True,
            ).get()
            if result["status"] != "reconciled":
                raise CommandError(f"Runtime reconciliation failed: {result}")
            time.sleep(0.2)
        raise CommandError("Timed out waiting for the recovery probe binding to stop")

    @staticmethod
    def _deliver(command: RuntimeCommand) -> None:
        outbox = command.outbox_messages.get()
        result = dispatch_runtime_outbox_message.apply(
            args=[str(outbox.id)],
            throw=True,
        ).get()
        if result["status"] not in {"delivered", "noop"}:
            raise CommandError(f"Outbox delivery failed: {result}")

    def _start_command(
        self,
        *,
        organization: Organization,
        probe_id: str,
    ) -> RuntimeCommand | None:
        return (
            RuntimeCommand.objects.select_related(
                "organization",
                "runtime_binding",
                "team_run",
            )
            .filter(
                organization=organization,
                idempotency_key=self._idempotency_key(probe_id, "start"),
                command_type=RuntimeCommandType.START,
            )
            .first()
        )

    def _write_result(
        self,
        *,
        action: str,
        probe_id: str,
        status: str,
        command: RuntimeCommand | None = None,
    ) -> None:
        result = {
            "action": action,
            "probe_id": probe_id,
            "status": status,
        }
        if command is not None:
            result.update(
                {
                    "organization_id": str(command.organization_id),
                    "runtime_binding_id": str(command.runtime_binding_id),
                    "team_run_id": str(command.team_run_id),
                    "workflow_id": command.runtime_binding.workflow_id,
                }
            )
        self.stdout.write(json.dumps(result, sort_keys=True))
