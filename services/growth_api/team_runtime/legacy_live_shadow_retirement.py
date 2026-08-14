"""Fail-closed retirement for the supervisor-less legacy LIVE search lane.

This is a one-way control-plane migration, not a simulated Temporal STOP.  It
accepts only the exact historical search-only binding shape, proves that no
Temporal root or runtime command ever existed, proves every network attempt is
terminal, fails any still-open SearchRun with an explicit reason, and records
the local retirement as an audited domain transition.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from growth_runtime.live_shadow_names import LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1
from market_research.models import (
    LiveShadowTenantAccessLease,
    SearchAttempt,
    SearchAttemptStatus,
    SearchRun,
    SearchRunStatus,
    SourceFetchAttempt,
)
from market_research.services import complete_search_run
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from teams.live_shadow_services import LIVE_SHADOW_RESEARCH_SCOPE
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .models import (
    ExecutionProfile,
    RuntimeCommand,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
)

LEGACY_LIVE_SHADOW_RETIREMENT_SCHEMA_V1 = (
    "showra.growth.legacy-live-shadow-search-only-retirement.v1"
)
LEGACY_LIVE_SHADOW_RETIREMENT_REASON = "LEGACY_LIVE_SHADOW_SUPERVISOR_NEVER_STARTED"
LEGACY_LIVE_SHADOW_SEARCH_RUN_FAILURE = "LEGACY_LIVE_SHADOW_RETIRED"
LEGACY_LIVE_SHADOW_RETIREMENT_AUDIT_ACTION = "runtime_binding.supervisorless_live_shadow_retired"


class LegacyLiveShadowRetirementError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class LegacyLiveShadowRetirementResult:
    organization_id: uuid.UUID
    team_id: uuid.UUID
    binding_id: uuid.UUID
    failed_search_run_ids: tuple[uuid.UUID, ...]
    created: bool
    temporal_signal_count: int = 0
    external_side_effect_count: int = 0


def _fail(reason_code: str, message: str) -> None:
    raise LegacyLiveShadowRetirementError(reason_code, message)


def _audit(
    *,
    organization: Organization,
    actor: Any,
    action: str,
    binding: TeamRuntimeBinding,
    before: dict[str, Any],
    after: dict[str, Any],
    request_id: str,
) -> None:
    AuditEvent.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor.pk),
        action=action,
        entity_type="TeamRuntimeBinding",
        entity_id=binding.id,
        before=before,
        after=after,
        request_id=request_id,
    )


def _uuid(value: uuid.UUID | str, *, reason_code: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise LegacyLiveShadowRetirementError(reason_code, "identifier must be a UUID") from exc


def _assert_actor(*, organization: Organization, actor: Any) -> None:
    if (
        organization.status != OrganizationStatus.ACTIVE
        or organization.type != OrganizationType.SUPPLIER
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_ORGANIZATION_INVALID",
            "an active supplier organization is required",
        )
    if actor is None or not getattr(actor, "is_authenticated", False):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_ADMIN_REQUIRED",
            "an authenticated organization admin is required",
        )
    if (
        not Membership.objects.select_for_update()
        .filter(
            organization=organization,
            user=actor,
            role=OrganizationRole.ORG_ADMIN,
            is_active=True,
        )
        .exists()
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_ADMIN_REQUIRED",
            "an active organization admin membership is required",
        )


def _assert_exact_legacy_binding(binding: TeamRuntimeBinding) -> None:
    expected_workflow_id = (
        f"growth-live-shadow-research:{binding.organization_id}:{binding.team_id}:"
        f"epoch:{binding.activation_epoch}"
    )
    mandate = binding.mandate
    if (
        binding.execution_mode != ExecutionMode.LIVE
        or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
        or binding.simulation
        or binding.task_queue != LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1
        or binding.workflow_id != expected_workflow_id
        or binding.latest_workflow_run_id
        or binding.started_at is not None
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_BINDING_NOT_SUPERVISORLESS",
            "binding is not the exact never-started legacy search-only runtime shape",
        )
    if (
        mandate.organization_id != binding.organization_id
        or mandate.company_growth_team_id != binding.team_id
        or mandate.id != binding.mandate_id
        or mandate.version != binding.mandate_version
        or mandate.execution_mode != ExecutionMode.LIVE
        or mandate.portfolio_scope != LIVE_SHADOW_RESEARCH_SCOPE
        or mandate.allowed_channels != []
        or mandate.daily_delivery_limit != 0
        or mandate.max_followups != 0
        or mandate.experiment_budget_cap != 0
        or mandate.program_budget_cap != 0
        or mandate.max_active_experiments != 0
        or mandate.max_active_programs != 0
        or mandate.allow_auto_create_experiment
        or mandate.allow_auto_promote
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_NOT_SEARCH_ONLY",
            "binding mandate is not the frozen zero-send search-only shape",
        )
    if RuntimeCommand.objects.select_for_update().filter(runtime_binding=binding).exists():
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_RUNTIME_COMMAND_EXISTS",
            "a persisted runtime command means supervisor absence cannot be proven",
        )
    if RuntimeOutboxMessage.objects.select_for_update().filter(runtime_binding=binding).exists():
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_RUNTIME_OUTBOX_EXISTS",
            "a persisted runtime outbox means supervisor absence cannot be proven",
        )
    if (
        TeamRun.objects.select_for_update()
        .filter(
            runtime_binding=binding,
            status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
        )
        .exists()
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_TEAM_RUN_ACTIVE",
            "a QUEUED or RUNNING TeamRun prevents local retirement",
        )


def _fail_drained_search_runs(
    *,
    organization: Organization,
    binding: TeamRuntimeBinding,
) -> tuple[uuid.UUID, ...]:
    runs = list(
        SearchRun.objects.select_for_update()
        .filter(
            organization=organization,
            runtime_binding=binding,
        )
        .order_by("started_at", "id")
    )
    run_ids = tuple(run.id for run in runs)
    if (
        SearchAttempt.objects.select_for_update()
        .filter(
            search_run_id__in=run_ids,
            status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
        )
        .exists()
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_SEARCH_ATTEMPT_ACTIVE",
            "a RESERVED or RUNNING search attempt prevents retirement",
        )
    if (
        SourceFetchAttempt.objects.select_for_update()
        .filter(
            search_run_id__in=run_ids,
            status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
        )
        .exists()
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_SOURCE_FETCH_ACTIVE",
            "a RESERVED or RUNNING source-fetch attempt prevents retirement",
        )
    now = timezone.now()
    locked_lease_ids = tuple(
        LiveShadowTenantAccessLease.objects.select_for_update()
        .filter(search_run_id__in=run_ids)
        .values_list("id", flat=True)
    )
    if (
        # The revocation/scope-audit predicates add nullable reverse joins.
        # Lock the lease rows in the simple query above, then evaluate those
        # joins without FOR UPDATE: PostgreSQL rejects locking the nullable
        # side of an outer join.
        LiveShadowTenantAccessLease.objects.filter(
            id__in=locked_lease_ids,
            search_run_id__in=run_ids,
            expires_at__gt=now,
            revocation__isnull=True,
            scope_audit__isnull=True,
        ).exists()
    ):
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_ACCESS_LEASE_ACTIVE",
            "an unconsumed and unrevoked network ledger lease is still active",
        )

    failed_ids: list[uuid.UUID] = []
    for run in runs:
        if run.status != SearchRunStatus.RUNNING:
            continue
        complete_search_run(
            organization_id=organization.id,
            search_run_id=run.id,
            completed_at=now,
            error_code=LEGACY_LIVE_SHADOW_SEARCH_RUN_FAILURE,
        )
        failed_ids.append(run.id)
    return tuple(failed_ids)


@transaction.atomic
def retire_supervisorless_legacy_live_shadow_binding(
    *,
    organization: Organization,
    binding_id: uuid.UUID | str,
    confirmed_binding_id: uuid.UUID | str,
    actor: Any,
    request_id: str = "",
) -> LegacyLiveShadowRetirementResult:
    """Retire one explicitly confirmed, never-started legacy binding."""

    normalized_binding_id = _uuid(
        binding_id,
        reason_code="LEGACY_LIVE_SHADOW_RETIREMENT_BINDING_ID_INVALID",
    )
    normalized_confirmation = _uuid(
        confirmed_binding_id,
        reason_code="LEGACY_LIVE_SHADOW_RETIREMENT_CONFIRMATION_INVALID",
    )
    if normalized_confirmation != normalized_binding_id:
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_CONFIRMATION_MISMATCH",
            "confirmed_binding_id must exactly repeat binding_id",
        )

    locked_organization = Organization.objects.select_for_update().get(pk=organization.pk)
    _assert_actor(organization=locked_organization, actor=actor)
    try:
        binding = (
            TeamRuntimeBinding.objects.select_for_update()
            .select_related("team", "mandate")
            .get(
                id=normalized_binding_id,
                organization=locked_organization,
            )
        )
    except TeamRuntimeBinding.DoesNotExist as exc:
        raise LegacyLiveShadowRetirementError(
            "LEGACY_LIVE_SHADOW_RETIREMENT_BINDING_NOT_FOUND",
            "confirmed binding does not belong to this organization",
        ) from exc

    _assert_exact_legacy_binding(binding)
    team = binding.team
    if binding.observed_state == RuntimeObservedState.STOPPED:
        audit = AuditEvent.objects.filter(
            organization=locked_organization,
            action=LEGACY_LIVE_SHADOW_RETIREMENT_AUDIT_ACTION,
            entity_type="TeamRuntimeBinding",
            entity_id=binding.id,
            after__reason_code=LEGACY_LIVE_SHADOW_RETIREMENT_REASON,
        ).first()
        if audit is None or team.active_runtime_binding_id == binding.id:
            _fail(
                "LEGACY_LIVE_SHADOW_RETIREMENT_REPLAY_INVALID",
                "STOPPED binding lacks the exact prior retirement receipt",
            )
        failed_ids = tuple(
            uuid.UUID(value) for value in (audit.after or {}).get("failed_search_run_ids", [])
        )
        return LegacyLiveShadowRetirementResult(
            organization_id=locked_organization.id,
            team_id=team.id,
            binding_id=binding.id,
            failed_search_run_ids=failed_ids,
            created=False,
        )

    if team.active_runtime_binding_id != binding.id:
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_BINDING_NOT_ACTIVE",
            "only the team's exact active legacy binding can be retired",
        )
    if binding.mandate.status not in {
        MandateStatus.ACTIVE,
        MandateStatus.PAUSED,
    }:
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_MANDATE_STATE_INVALID",
            "the active legacy binding must still be governed by an ACTIVE or PAUSED mandate",
        )
    if binding.observed_state not in {
        RuntimeObservedState.PROVISIONED,
        RuntimeObservedState.RUNNING,
        RuntimeObservedState.PAUSED,
    } or binding.desired_state not in {
        RuntimeDesiredState.RUNNING,
        RuntimeDesiredState.PAUSED,
    }:
        _fail(
            "LEGACY_LIVE_SHADOW_RETIREMENT_STATE_INVALID",
            "legacy binding is already starting, stopping, or degraded",
        )

    failed_run_ids = _fail_drained_search_runs(
        organization=locked_organization,
        binding=binding,
    )
    now = timezone.now()
    before = {
        "desired_state": binding.desired_state,
        "observed_state": binding.observed_state,
        "last_domain_revision": binding.last_domain_revision,
        "latest_workflow_run_id": binding.latest_workflow_run_id,
        "started_at": binding.started_at.isoformat() if binding.started_at else None,
    }
    binding.desired_state = RuntimeDesiredState.STOPPED
    binding.observed_state = RuntimeObservedState.STOPPING
    binding.last_domain_revision += 1
    binding.last_heartbeat_at = now
    binding.full_clean()
    binding.save(
        update_fields=[
            "desired_state",
            "observed_state",
            "last_domain_revision",
            "last_heartbeat_at",
            "updated_at",
        ]
    )
    _audit(
        organization=locked_organization,
        actor=actor,
        action="runtime_binding.supervisorless_live_shadow_stop_started",
        binding=binding,
        before=before,
        after={
            "desired_state": binding.desired_state,
            "observed_state": binding.observed_state,
            "last_domain_revision": binding.last_domain_revision,
            "reason_code": LEGACY_LIVE_SHADOW_RETIREMENT_REASON,
            "failed_search_run_ids": [str(value) for value in failed_run_ids],
            "temporal_signal_count": 0,
            "external_side_effect_count": 0,
        },
        request_id=request_id,
    )

    binding.observed_state = RuntimeObservedState.STOPPED
    binding.stopped_at = now
    binding.full_clean()
    binding.save(update_fields=["observed_state", "stopped_at", "updated_at"])
    mandate = binding.mandate
    mandate_before = mandate.status
    mandate.status = MandateStatus.REVOKED
    mandate.full_clean()
    mandate.save(update_fields=["status", "updated_at"])
    team.active_runtime_binding = None
    team.status = TeamStatus.READY
    team.pause_reason = ""
    team.degraded_reason = ""
    team.version += 1
    team.full_clean()
    team.save(
        update_fields=[
            "active_runtime_binding",
            "status",
            "pause_reason",
            "degraded_reason",
            "version",
            "updated_at",
        ]
    )
    _audit(
        organization=locked_organization,
        actor=actor,
        action=LEGACY_LIVE_SHADOW_RETIREMENT_AUDIT_ACTION,
        binding=binding,
        before={
            "desired_state": RuntimeDesiredState.STOPPED,
            "observed_state": RuntimeObservedState.STOPPING,
            "last_domain_revision": binding.last_domain_revision,
        },
        after={
            "desired_state": binding.desired_state,
            "observed_state": binding.observed_state,
            "last_domain_revision": binding.last_domain_revision,
            "mandate_id": str(mandate.id),
            "mandate_status_before": mandate_before,
            "mandate_status_after": mandate.status,
            "reason_code": LEGACY_LIVE_SHADOW_RETIREMENT_REASON,
            "retirement_schema": LEGACY_LIVE_SHADOW_RETIREMENT_SCHEMA_V1,
            "failed_search_run_ids": [str(value) for value in failed_run_ids],
            "temporal_signal_count": 0,
            "external_side_effect_count": 0,
        },
        request_id=request_id,
    )
    return LegacyLiveShadowRetirementResult(
        organization_id=locked_organization.id,
        team_id=team.id,
        binding_id=binding.id,
        failed_search_run_ids=failed_run_ids,
        created=True,
    )


__all__ = [
    "LEGACY_LIVE_SHADOW_RETIREMENT_AUDIT_ACTION",
    "LEGACY_LIVE_SHADOW_RETIREMENT_REASON",
    "LEGACY_LIVE_SHADOW_RETIREMENT_SCHEMA_V1",
    "LEGACY_LIVE_SHADOW_SEARCH_RUN_FAILURE",
    "LegacyLiveShadowRetirementError",
    "LegacyLiveShadowRetirementResult",
    "retire_supervisorless_legacy_live_shadow_binding",
]
