from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from common.exceptions import GrowthConflict, GrowthPreconditionFailed, GrowthServiceUnavailable
from common.idempotency import canonical_request_hash
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from organizations.models import Organization, OrganizationStatus, OrganizationType
from team_runtime.models import (
    AgentRole,
    CommandActorType,
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    OutboxDestination,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)

from .mandate_auto_expand import evaluate_auto_expand, normalize_auto_expand_policy
from .models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

logger = logging.getLogger(__name__)

DEFAULT_AGENT_ROSTER_VERSION = "showra-growth-team-roster-v1"
RUNTIME_PROBE_SCHEMA = "showra.growth.runtime-probe-artifact.v1"
RUNTIME_PROBE_LIMITS = {
    "max_work_items": 1,
    "max_agent_turns": 1,
    "max_model_requests": 1,
    "max_tool_calls": 0,
    "max_concurrent_agents": 1,
    "max_input_tokens": 4096,
    "max_output_tokens": 4096,
    "deadline_seconds": 60,
    "activity_max_attempts": 3,
}

MANDATE_COPY_FIELDS = (
    "portfolio_scope",
    "allowed_product_ids",
    "excluded_product_ids",
    "allowed_regions",
    "blocked_regions",
    "blocked_industries",
    "allowed_account_types",
    "allowed_channels",
    "daily_delivery_limit",
    "total_budget",
    "budget_period",
    "max_followups",
    "allowed_claim_policy",
    "handoff_rules",
    "allow_auto_create_experiment",
    "allow_auto_promote",
    "max_active_experiments",
    "max_active_programs",
    "experiment_budget_cap",
    "program_budget_cap",
    "auto_expand_policy",
    "effective_from",
    "expires_at",
)


@dataclass(frozen=True, slots=True)
class MandateStatusChange:
    mandate: GrowthMandate
    runtime_command: RuntimeCommand | None


@dataclass(frozen=True, slots=True)
class MandateAutoExpandResult:
    mandate: GrowthMandate
    activated: bool
    reason_codes: tuple[str, ...]
    created: bool


@dataclass(frozen=True, slots=True)
class RuntimeStartContext:
    execution_profile: str
    simulation: bool
    scenario_id: uuid.UUID | None
    scenario_version: int | None
    scenario_content_hash: str
    temporal_namespace: str
    task_queue: str


def _close_controlled_private_pages_for_control_transition(
    *,
    organization_id: uuid.UUID,
    mandate_id: uuid.UUID,
    reason_code: str,
) -> None:
    """Close local preview eligibility inside the control-plane transaction."""

    from journeys.controlled_private_page_services import (
        close_controlled_private_page_previews_for_mandate,
    )

    close_controlled_private_page_previews_for_mandate(
        organization_id=organization_id,
        mandate_id=mandate_id,
        reason_code=reason_code,
    )


def _lock_organization_control_plane(organization: Organization) -> None:
    """Serialize the low-volume Growth control plane for one tenant.

    Runtime commands use an organization-scoped idempotency key, while mandate
    versions and the single CompanyGrowthTeam are also organization-scoped. A
    stable parent-row lock prevents duplicate requests from both missing their
    replay record and avoids conflicting team/mandate lock orders.
    """

    locked = (
        Organization.objects.select_for_update()
        .only("pk", "status", "type")
        .get(pk=organization.pk)
    )
    if locked.status != OrganizationStatus.ACTIVE:
        raise GrowthConflict(
            "该组织已暂停，不能修改 Growth 控制面。",
            code="organization_inactive",
        )
    if locked.type != OrganizationType.SUPPLIER:
        raise GrowthConflict(
            "只有供应商组织可以使用 Growth 控制面。",
            code="supplier_organization_required",
        )


@transaction.atomic
def provision_company_growth_team(
    *,
    organization: Organization,
    agent_roster_version: str = DEFAULT_AGENT_ROSTER_VERSION,
    actor=None,
    request_id: str = "",
) -> CompanyGrowthTeam:
    _lock_organization_control_plane(organization)
    current = (
        CompanyGrowthTeam.objects.select_for_update(of=("self",))
        .filter(organization=organization)
        .exclude(status=TeamStatus.RETIRED)
        .first()
    )
    if current is not None:
        return current
    team = CompanyGrowthTeam(
        organization=organization,
        status=TeamStatus.READY,
        agent_roster_version=agent_roster_version,
    )
    team.full_clean()
    team.save()
    _audit(
        organization=organization,
        actor=actor,
        action="company_growth_team.provisioned",
        entity=team,
        after={"status": team.status, "agent_roster_version": team.agent_roster_version},
        request_id=request_id,
    )
    return team


@transaction.atomic
def create_growth_mandate(
    *,
    organization: Organization,
    actor,
    values: Mapping[str, Any],
    idempotency_key: str = "",
    request_id: str = "",
) -> GrowthMandate:
    _lock_organization_control_plane(organization)
    values = dict(values)
    request_hash = canonical_request_hash(
        operation="growth_mandate.create.v1",
        payload=values,
    )
    replay = _find_mandate_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="CREATE_GROWTH_MANDATE",
    )
    if replay is not None:
        return replay
    team = provision_company_growth_team(organization=organization)
    mode = str(values["execution_mode"])
    next_version = _next_mandate_version(team=team, execution_mode=mode)
    mandate = GrowthMandate(
        organization=organization,
        company_growth_team=team,
        version=next_version,
        **values,
    )
    mandate.full_clean()
    mandate.save()
    _audit(
        organization=organization,
        actor=actor,
        action="growth_mandate.created",
        entity=mandate,
        after={"status": mandate.status, "execution_mode": mandate.execution_mode},
        request_id=request_id,
    )
    _record_mandate_idempotency(
        organization=organization,
        mandate=mandate,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="CREATE_GROWTH_MANDATE",
    )
    return mandate


@transaction.atomic
def update_draft_mandate(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    expected_version: int,
    actor,
    values: Mapping[str, Any],
    request_id: str = "",
) -> GrowthMandate:
    _lock_organization_control_plane(organization)
    mandate = GrowthMandate.objects.select_for_update().get(
        pk=mandate_id,
        organization=organization,
    )
    if mandate.status != MandateStatus.DRAFT:
        raise GrowthConflict("只有 DRAFT Mandate 可以直接修改。", code="mandate_not_draft")
    if mandate.version != expected_version:
        raise GrowthPreconditionFailed(code="mandate_version_mismatch")
    values = dict(values)
    requested_mode = values.pop("execution_mode", mandate.execution_mode)
    if requested_mode != mandate.execution_mode:
        raise GrowthConflict("execution_mode 创建后不可修改。", code="execution_mode_immutable")
    before = {field: getattr(mandate, field) for field in values}
    for field, value in values.items():
        setattr(mandate, field, value)
    mandate.version = _next_mandate_version(
        team=mandate.company_growth_team,
        execution_mode=mandate.execution_mode,
    )
    mandate.full_clean()
    mandate.save()
    _audit(
        organization=organization,
        actor=actor,
        action="growth_mandate.updated",
        entity=mandate,
        before=before,
        after={field: getattr(mandate, field) for field in values} | {"version": mandate.version},
        request_id=request_id,
    )
    return mandate


@transaction.atomic
def create_mandate_version(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    overrides: Mapping[str, Any] | None = None,
    idempotency_key: str = "",
    request_id: str = "",
) -> GrowthMandate:
    _lock_organization_control_plane(organization)
    requested = dict(overrides or {})
    request_hash = canonical_request_hash(
        operation="growth_mandate.create_version.v1",
        payload={"source_mandate_id": str(mandate_id), "overrides": requested},
    )
    replay = _find_mandate_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="CREATE_GROWTH_MANDATE_VERSION",
    )
    if replay is not None:
        return replay
    source = GrowthMandate.objects.select_for_update().get(
        pk=mandate_id,
        organization=organization,
    )
    values = {field: getattr(source, field) for field in MANDATE_COPY_FIELDS}
    requested_mode = requested.pop("execution_mode", source.execution_mode)
    if requested_mode != source.execution_mode:
        raise GrowthConflict("新版本不能切换 execution_mode。", code="execution_mode_immutable")
    values.update(requested)
    mandate = GrowthMandate(
        organization=organization,
        company_growth_team=source.company_growth_team,
        execution_mode=source.execution_mode,
        version=_next_mandate_version(
            team=source.company_growth_team,
            execution_mode=source.execution_mode,
        ),
        supersedes=source,
        status=MandateStatus.DRAFT,
        **values,
    )
    mandate.full_clean()
    mandate.save()
    _audit(
        organization=organization,
        actor=actor,
        action="growth_mandate.version_created",
        entity=mandate,
        after={"supersedes_id": str(source.id), "version": mandate.version},
        request_id=request_id,
    )
    _record_mandate_idempotency(
        organization=organization,
        mandate=mandate,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="CREATE_GROWTH_MANDATE_VERSION",
    )
    return mandate


@transaction.atomic
def activate_growth_mandate(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    idempotency_key: str = "",
    request_id: str = "",
) -> GrowthMandate:
    _lock_organization_control_plane(organization)
    request_hash = canonical_request_hash(
        operation="growth_mandate.activate.v1",
        payload={"mandate_id": str(mandate_id)},
    )
    replay = _find_mandate_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="ACTIVATE_GROWTH_MANDATE",
    )
    if replay is not None:
        return replay
    mandate = GrowthMandate.objects.select_for_update().get(
        pk=mandate_id,
        organization=organization,
    )
    team = CompanyGrowthTeam.objects.select_for_update().get(
        pk=mandate.company_growth_team_id,
        organization=organization,
    )
    if mandate.status == MandateStatus.ACTIVE:
        _record_mandate_idempotency(
            organization=organization,
            mandate=mandate,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            operation_type="ACTIVATE_GROWTH_MANDATE",
        )
        return mandate
    if mandate.status != MandateStatus.DRAFT:
        raise GrowthConflict(
            "只有 DRAFT Mandate 可以激活。",
            code="mandate_activation_invalid_state",
        )
    latest_version = GrowthMandate.objects.filter(
        company_growth_team=team,
        execution_mode=mandate.execution_mode,
    ).aggregate(value=Max("version"))["value"]
    if mandate.version != latest_version:
        raise GrowthConflict(
            "只能激活最新 Mandate 版本；回滚必须创建更高版本。",
            code="mandate_stale_version",
        )
    now = timezone.now()
    if mandate.effective_from > now:
        raise GrowthConflict("Mandate 尚未生效。", code="mandate_not_effective")
    if mandate.expires_at and mandate.expires_at <= now:
        raise GrowthConflict("Mandate 已过期。", code="mandate_expired")

    previous = list(
        GrowthMandate.objects.select_for_update().filter(
            company_growth_team=team,
            execution_mode=mandate.execution_mode,
            status__in=[MandateStatus.ACTIVE, MandateStatus.PAUSED],
        )
    )
    for current in previous:
        previous_status = current.status
        current.status = MandateStatus.SUPERSEDED
        current.save(update_fields=["status", "updated_at"])
        _audit(
            organization=organization,
            actor=actor,
            action="growth_mandate.superseded",
            entity=current,
            before={"status": previous_status},
            after={"status": MandateStatus.SUPERSEDED, "superseded_by_id": str(mandate.id)},
            request_id=request_id,
        )

    previous_ids = [current.id for current in previous]
    previous_binding = None
    if previous_ids:
        previous_binding = (
            TeamRuntimeBinding.objects.select_for_update()
            .filter(
                team=team,
                mandate_id__in=previous_ids,
            )
            .exclude(observed_state=RuntimeObservedState.STOPPED)
            .first()
        )

    mandate.status = MandateStatus.ACTIVE
    mandate.activated_by = actor
    mandate.activated_at = now
    mandate.save(update_fields=["status", "activated_by", "activated_at", "updated_at"])
    if previous_binding is not None:
        previous_binding.desired_state = RuntimeDesiredState.STOPPED
        previous_binding.last_domain_revision += 1
        previous_binding.save(update_fields=["desired_state", "last_domain_revision", "updated_at"])
        team.status = TeamStatus.PAUSED
        team.pause_reason = "MANDATE_SUPERSEDED"
        team.version += 1
        team.save(update_fields=["status", "pause_reason", "version", "updated_at"])
        stop_key = f"__internal__:mandate-stop:{mandate.id}:{previous_binding.id}"
        stop_hash = canonical_request_hash(
            operation="growth_mandate.activation_stop.v1",
            payload={
                "activated_mandate_id": str(mandate.id),
                "runtime_binding_id": str(previous_binding.id),
            },
        )
        stop_command = _create_command_and_outbox(
            organization=organization,
            team=team,
            binding=previous_binding,
            team_run=None,
            command_type=RuntimeCommandType.STOP,
            idempotency_key=stop_key,
            request_hash=stop_hash,
            expected_state=RuntimeObservedState.STOPPED,
            actor=actor,
            payload={"activated_mandate_id": str(mandate.id)},
            request_id=request_id,
        )
        _create_control_event(
            organization=organization,
            team=team,
            binding=previous_binding,
            command=stop_command,
            event_type="TEAM_STOP",
        )
    _audit(
        organization=organization,
        actor=actor,
        action="growth_mandate.activated",
        entity=mandate,
        before={"status": MandateStatus.DRAFT},
        after={"status": MandateStatus.ACTIVE, "version": mandate.version},
        request_id=request_id,
    )
    _record_mandate_idempotency(
        organization=organization,
        mandate=mandate,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="ACTIVATE_GROWTH_MANDATE",
    )
    return mandate


@transaction.atomic
def propose_mandate_auto_expand(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor=None,
    overrides: Mapping[str, Any] | None = None,
    idempotency_key: str = "",
    request_id: str = "",
) -> MandateAutoExpandResult:
    """Apply a bounded Agent scope proposal against the user meta-boundary.

    Inside the user-approved auto-expand policy the new Mandate version is
    activated automatically (actor is recorded as SYSTEM).  Outside the policy
    the change is materialized as a DRAFT that only ORG_ADMIN may activate.
    """

    _lock_organization_control_plane(organization)
    requested = dict(overrides or {})
    request_hash = canonical_request_hash(
        operation="growth_mandate.auto_expand.v1",
        payload={"source_mandate_id": str(mandate_id), "overrides": requested},
    )
    replay = _find_mandate_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="GROWTH_MANDATE_AUTO_EXPAND",
    )
    if replay is not None:
        return MandateAutoExpandResult(
            mandate=replay,
            activated=replay.status == MandateStatus.ACTIVE,
            reason_codes=("IDEMPOTENT_REPLAY",),
            created=False,
        )

    source = GrowthMandate.objects.select_for_update().get(
        pk=mandate_id,
        organization=organization,
    )
    if source.status not in {MandateStatus.ACTIVE, MandateStatus.PAUSED}:
        raise GrowthConflict(
            "只有 ACTIVE 或 PAUSED Mandate 可以自动扩展。",
            code="mandate_auto_expand_state_invalid",
        )

    policy = normalize_auto_expand_policy(source.auto_expand_policy)
    current = {
        field: getattr(source, field)
        for field in (
            "allowed_regions",
            "blocked_regions",
            "blocked_industries",
            "allowed_account_types",
            "allowed_channels",
            "allowed_product_ids",
            "daily_delivery_limit",
            "max_followups",
            "total_budget",
            "experiment_budget_cap",
            "program_budget_cap",
            "max_active_experiments",
            "max_active_programs",
        )
    }
    decision = evaluate_auto_expand(
        current=current,
        proposed=requested,
        policy=policy,
    )

    draft = create_mandate_version(
        organization=organization,
        mandate_id=source.id,
        actor=actor,
        overrides=requested,
        idempotency_key=(f"{idempotency_key}:auto-expand-version" if idempotency_key else ""),
        request_id=request_id,
    )
    if not decision.allowed:
        _record_mandate_idempotency(
            organization=organization,
            mandate=draft,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            operation_type="GROWTH_MANDATE_AUTO_EXPAND",
        )
        return MandateAutoExpandResult(
            mandate=draft,
            activated=False,
            reason_codes=decision.reason_codes,
            created=True,
        )

    activated = activate_growth_mandate(
        organization=organization,
        mandate_id=draft.id,
        actor=None,
        idempotency_key=(f"{idempotency_key}:auto-expand-activate" if idempotency_key else ""),
        request_id=request_id,
    )
    _record_mandate_idempotency(
        organization=organization,
        mandate=activated,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        operation_type="GROWTH_MANDATE_AUTO_EXPAND",
    )
    return MandateAutoExpandResult(
        mandate=activated,
        activated=True,
        reason_codes=decision.reason_codes,
        created=True,
    )


@transaction.atomic
def set_growth_mandate_status(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    target_status: str,
    idempotency_key: str = "",
    request_id: str = "",
) -> MandateStatusChange:
    _lock_organization_control_plane(organization)
    request_hash = canonical_request_hash(
        operation="growth_mandate.set_status.v1",
        payload={"mandate_id": str(mandate_id), "target_status": target_status},
    )
    replay = _find_mandate_status_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        mandate_id=mandate_id,
        target_status=target_status,
    )
    if replay is not None:
        return replay
    mandate = GrowthMandate.objects.select_for_update().get(
        pk=mandate_id,
        organization=organization,
    )
    team = CompanyGrowthTeam.objects.select_for_update().get(
        pk=mandate.company_growth_team_id,
        organization=organization,
    )
    transitions = {
        MandateStatus.ACTIVE: {MandateStatus.PAUSED, MandateStatus.REVOKED},
        MandateStatus.PAUSED: {MandateStatus.ACTIVE, MandateStatus.REVOKED},
    }
    state_changed = target_status != mandate.status
    if state_changed and target_status not in transitions.get(mandate.status, set()):
        raise GrowthConflict("Mandate 状态转换无效。", code="mandate_transition_invalid")
    if target_status == MandateStatus.ACTIVE:
        now = timezone.now()
        if mandate.effective_from > now or (mandate.expires_at and mandate.expires_at <= now):
            raise GrowthConflict("Mandate 当前不在有效期。", code="mandate_not_effective")
    before = mandate.status
    if state_changed:
        mandate.status = target_status
        mandate.save(update_fields=["status", "updated_at"])
    if target_status in {MandateStatus.PAUSED, MandateStatus.REVOKED}:
        _close_controlled_private_pages_for_control_transition(
            organization_id=organization.id,
            mandate_id=mandate.id,
            reason_code=(
                "MANDATE_PAUSED" if target_status == MandateStatus.PAUSED else "MANDATE_REVOKED"
            ),
        )

    binding = (
        TeamRuntimeBinding.objects.select_for_update()
        .filter(
            team=team,
            mandate=mandate,
            mandate_version=mandate.version,
            execution_mode=mandate.execution_mode,
        )
        .exclude(observed_state=RuntimeObservedState.STOPPED)
        .first()
    )
    command = None
    command_type = {
        MandateStatus.PAUSED: RuntimeCommandType.PAUSE,
        MandateStatus.ACTIVE: RuntimeCommandType.RESUME,
        MandateStatus.REVOKED: RuntimeCommandType.STOP,
    }[target_status]
    desired_state = {
        MandateStatus.PAUSED: RuntimeDesiredState.PAUSED,
        MandateStatus.ACTIVE: RuntimeDesiredState.RUNNING,
        MandateStatus.REVOKED: RuntimeDesiredState.STOPPED,
    }[target_status]
    if (
        binding is not None
        and binding.desired_state != desired_state
        and not (
            target_status == MandateStatus.ACTIVE
            and binding.desired_state == RuntimeDesiredState.STOPPED
        )
    ):
        binding.desired_state = desired_state
        binding.last_domain_revision += 1
        binding.save(update_fields=["desired_state", "last_domain_revision", "updated_at"])
        if desired_state == RuntimeDesiredState.RUNNING:
            team.status = TeamStatus.ACTIVE
            team.pause_reason = ""
        else:
            team.status = TeamStatus.PAUSED
            team.pause_reason = (
                "MANDATE_PAUSED"
                if desired_state == RuntimeDesiredState.PAUSED
                else "MANDATE_REVOKED"
            )
        team.version += 1
        team.save(update_fields=["status", "pause_reason", "version", "updated_at"])
        command_key = idempotency_key or (
            f"__internal__:mandate-status:{mandate.id}:{target_status}:{uuid.uuid4()}"
        )
        command = _create_command_and_outbox(
            organization=organization,
            team=team,
            binding=binding,
            team_run=None,
            command_type=command_type,
            idempotency_key=command_key,
            request_hash=request_hash,
            expected_state={
                RuntimeDesiredState.PAUSED: RuntimeObservedState.PAUSED,
                RuntimeDesiredState.RUNNING: RuntimeObservedState.RUNNING,
                RuntimeDesiredState.STOPPED: RuntimeObservedState.STOPPED,
            }[desired_state],
            actor=actor,
            payload={"mandate_id": str(mandate.id), "target_status": target_status},
            request_id=request_id,
        )
        _create_control_event(
            organization=organization,
            team=team,
            binding=binding,
            command=command,
            event_type=f"TEAM_{command_type}",
        )
    else:
        _record_mandate_idempotency(
            organization=organization,
            mandate=mandate,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            operation_type=f"SET_GROWTH_MANDATE_{target_status}",
        )
    if state_changed:
        _audit(
            organization=organization,
            actor=actor,
            action=f"growth_mandate.{target_status.lower()}",
            entity=mandate,
            before={"status": before},
            after={"status": target_status},
            request_id=request_id,
        )
    return MandateStatusChange(mandate=mandate, runtime_command=command)


@transaction.atomic
def authorize_and_start_team(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    idempotency_key: str,
    execution_profile: str = ExecutionProfile.RUNTIME_PROBE,
    scenario_id: uuid.UUID | str | None = None,
    request_id: str = "",
) -> RuntimeCommand:
    _lock_organization_control_plane(organization)
    request_hash = canonical_request_hash(
        operation="growth_mandate.authorize_and_start.v1",
        payload={
            "mandate_id": str(mandate_id),
            "execution_profile": str(execution_profile),
            "scenario_id": str(scenario_id) if scenario_id is not None else None,
        },
    )
    replay = _find_command_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        command_type=RuntimeCommandType.START,
    )
    if replay is not None:
        return replay
    target = GrowthMandate.objects.select_for_update().get(
        pk=mandate_id,
        organization=organization,
    )
    has_open_binding = (
        TeamRuntimeBinding.objects.select_for_update()
        .filter(team_id=target.company_growth_team_id)
        .exclude(observed_state=RuntimeObservedState.STOPPED)
        .exists()
    )
    if has_open_binding and target.status != MandateStatus.ACTIVE:
        raise GrowthConflict(
            "团队已有运行时；请先激活新 Mandate 并等待旧运行时停止。",
            code="mandate_switch_requires_runtime_stop",
        )
    mandate = target
    if mandate.status != MandateStatus.ACTIVE:
        mandate = activate_growth_mandate(
            organization=organization,
            mandate_id=mandate_id,
            actor=actor,
            request_id=request_id,
        )
    return _start_team_locked(
        organization=organization,
        mandate=mandate,
        actor=actor,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        execution_profile=execution_profile,
        scenario_id=scenario_id,
        request_id=request_id,
    )


@transaction.atomic
def start_team(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    idempotency_key: str,
    execution_profile: str = ExecutionProfile.RUNTIME_PROBE,
    scenario_id: uuid.UUID | str | None = None,
    request_id: str = "",
) -> RuntimeCommand:
    _lock_organization_control_plane(organization)
    request_hash = canonical_request_hash(
        operation="company_growth_team.start.v1",
        payload={
            "mandate_id": str(mandate_id),
            "execution_profile": str(execution_profile),
            "scenario_id": str(scenario_id) if scenario_id is not None else None,
        },
    )
    replay = _find_command_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        command_type=RuntimeCommandType.START,
    )
    if replay is not None:
        return replay
    mandate = (
        GrowthMandate.objects.select_for_update()
        .select_related("company_growth_team")
        .get(pk=mandate_id, organization=organization)
    )
    return _start_team_locked(
        organization=organization,
        mandate=mandate,
        actor=actor,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        execution_profile=execution_profile,
        scenario_id=scenario_id,
        request_id=request_id,
    )


def _start_team_locked(
    *,
    organization: Organization,
    mandate: GrowthMandate,
    actor,
    idempotency_key: str,
    request_hash: str,
    execution_profile: str,
    scenario_id: uuid.UUID | str | None,
    request_id: str,
) -> RuntimeCommand:
    start_context = _resolve_runtime_start_context(
        organization=organization,
        mandate=mandate,
        execution_profile=execution_profile,
        scenario_id=scenario_id,
    )
    team = CompanyGrowthTeam.objects.select_for_update().get(
        pk=mandate.company_growth_team_id,
        organization=organization,
    )
    if team.status == TeamStatus.RETIRED:
        raise GrowthConflict("团队已退休。", code="growth_team_retired")
    open_binding = (
        TeamRuntimeBinding.objects.select_for_update()
        .filter(
            team=team,
        )
        .exclude(observed_state=RuntimeObservedState.STOPPED)
    )
    existing_binding = open_binding.first()
    if existing_binding is not None:
        return _attach_autopilot_root_to_existing_binding(
            organization=organization,
            team=team,
            mandate=mandate,
            binding=existing_binding,
            start_context=start_context,
            actor=actor,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            request_id=request_id,
        )
    epoch = (
        TeamRuntimeBinding.objects.filter(team=team).aggregate(value=Max("activation_epoch"))[
            "value"
        ]
        or 0
    ) + 1
    binding = TeamRuntimeBinding(
        organization=organization,
        execution_mode=mandate.execution_mode,
        simulation=start_context.simulation,
        scenario_id=start_context.scenario_id,
        team=team,
        activation_epoch=epoch,
        scenario_version=start_context.scenario_version,
        scenario_content_hash=start_context.scenario_content_hash,
        execution_profile=start_context.execution_profile,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace=start_context.temporal_namespace,
        task_queue=start_context.task_queue,
        workflow_id=(
            f"growth-supervisor:{organization.id}:{epoch}"
            if start_context.execution_profile == ExecutionProfile.RUNTIME_PROBE
            else f"growth-autopilot:{organization.id}:{epoch}:v1"
        ),
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.PROVISIONED,
        last_domain_revision=1,
    )
    binding.full_clean()
    binding.save()
    team_run = None
    work_item = None
    if start_context.execution_profile == ExecutionProfile.RUNTIME_PROBE:
        team_run, work_item = _create_probe_run(
            organization=organization,
            team=team,
            binding=binding,
            mandate=mandate,
            trigger_type=TeamRunTriggerType.ACTIVATION,
        )
    payload = {
        "mandate_id": str(mandate.id),
        "execution_profile": start_context.execution_profile,
        "scenario_id": (
            str(start_context.scenario_id) if start_context.scenario_id is not None else None
        ),
    }
    if team_run is not None and work_item is not None:
        payload.update(
            {
                "team_run_id": str(team_run.id),
                "work_item_id": str(work_item.id),
            }
        )
    command = _create_command_and_outbox(
        organization=organization,
        team=team,
        binding=binding,
        team_run=team_run,
        command_type=RuntimeCommandType.START,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        expected_state=RuntimeObservedState.RUNNING,
        actor=actor,
        payload=payload,
        request_id=request_id,
    )
    event = _create_control_event(
        organization=organization,
        team=team,
        binding=binding,
        command=command,
        event_type="TEAM_ACTIVATED",
    )
    if team_run is not None:
        team_run.trigger_event = event
        team_run.save(update_fields=["trigger_event", "updated_at"])
    team.active_runtime_binding = binding
    team.status = TeamStatus.ACTIVE
    team.pause_reason = ""
    team.degraded_reason = ""
    team.version += 1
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
    return command


@transaction.atomic
def control_team(
    *,
    organization: Organization,
    actor,
    command_type: str,
    idempotency_key: str,
    request_id: str = "",
) -> RuntimeCommand:
    _lock_organization_control_plane(organization)
    if command_type not in {
        RuntimeCommandType.PAUSE,
        RuntimeCommandType.RESUME,
        RuntimeCommandType.STOP,
        RuntimeCommandType.WAKE,
    }:
        raise ValueError("unsupported team control command")
    request_hash = canonical_request_hash(
        operation=f"company_growth_team.{command_type.lower()}.v1",
        payload={},
    )
    replay = _find_command_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        command_type=command_type,
    )
    if replay is not None:
        return replay
    team = (
        CompanyGrowthTeam.objects.select_for_update(of=("self",))
        .select_related("active_runtime_binding")
        .filter(organization=organization)
        .exclude(status=TeamStatus.RETIRED)
        .first()
    )
    if team is None or team.active_runtime_binding_id is None:
        raise GrowthConflict("团队尚未运行。", code="growth_team_not_running")
    binding = TeamRuntimeBinding.objects.select_for_update().get(
        pk=team.active_runtime_binding_id,
        organization=organization,
        team=team,
    )
    if binding.observed_state == RuntimeObservedState.STOPPED:
        raise GrowthConflict("团队尚未运行。", code="growth_team_not_running")

    pinned_mandate = None
    if command_type in {
        RuntimeCommandType.PAUSE,
        RuntimeCommandType.RESUME,
        RuntimeCommandType.WAKE,
    }:
        pinned_mandate = _assert_binding_has_current_active_mandate(
            organization=organization,
            binding=binding,
        )

    team_run = None
    payload: dict[str, Any] = {}
    expected_state = ""
    if command_type == RuntimeCommandType.PAUSE:
        if binding.desired_state == RuntimeDesiredState.STOPPED:
            raise GrowthConflict("运行时正在停止。", code="growth_team_stopping")
        binding.desired_state = RuntimeDesiredState.PAUSED
        team.status = TeamStatus.PAUSED
        team.pause_reason = "USER_REQUESTED"
        expected_state = RuntimeObservedState.PAUSED
    elif command_type == RuntimeCommandType.RESUME:
        if binding.desired_state == RuntimeDesiredState.STOPPED:
            raise GrowthConflict("已停止的运行时不能恢复。", code="growth_team_stopping")
        binding.desired_state = RuntimeDesiredState.RUNNING
        team.status = TeamStatus.ACTIVE
        team.pause_reason = ""
        expected_state = RuntimeObservedState.RUNNING
    elif command_type == RuntimeCommandType.STOP:
        binding.desired_state = RuntimeDesiredState.STOPPED
        team.status = TeamStatus.PAUSED
        team.pause_reason = "STOP_REQUESTED"
        expected_state = RuntimeObservedState.STOPPED
    else:
        agent_led_live_lane = False
        if binding.execution_profile == ExecutionProfile.LIVE_SHADOW:
            # Keep the import lazy because the Agent-led control-plane module
            # reuses helpers from this module during its START transaction.
            from growth_runtime.live_research_supervisor_contracts import (
                LiveResearchRecoveryWakeFenceV1,
            )
            from growth_runtime.live_research_supervisor_names import (
                LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            )
            from teams.live_research_team_services import (
                LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2,
                build_live_research_team_run_input,
            )
            from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

            agent_led_live_lane = (
                binding.task_queue == LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
                and team.agent_roster_version == COMPANY_GROWTH_ROSTER_VERSION_V2
            )
        wakeable_observed_states = {
            RuntimeObservedState.RUNNING,
            RuntimeObservedState.STARTING,
        }
        if agent_led_live_lane:
            # A bounded child failure deliberately leaves the durable root in
            # DEGRADED while it waits for a newly fenced WAKE.  The active
            # Mandate, desired RUNNING state, binding generation and open-run
            # backpressure below remain mandatory.
            wakeable_observed_states.add(RuntimeObservedState.DEGRADED)
        if (
            binding.desired_state != RuntimeDesiredState.RUNNING
            or binding.observed_state not in wakeable_observed_states
        ):
            raise GrowthConflict("只有运行中的团队可以唤醒。", code="growth_team_not_running")
        if (
            binding.observed_state == RuntimeObservedState.DEGRADED
            and team.status != TeamStatus.DEGRADED
        ):
            raise GrowthConflict(
                "运行时降级投影尚未闭合，不能创建恢复唤醒。",
                code="live_research_recovery_projection_mismatch",
            )
        if TeamRun.objects.filter(
            runtime_binding=binding,
            status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
        ).exists():
            raise GrowthConflict(
                "当前已有待执行或执行中的 TeamRun。",
                code="growth_team_run_backpressure",
            )
        if agent_led_live_lane:
            # The completed source TeamRun and this binding are locked in the
            # same control-plane order as the automatic materializer.  A
            # manual full-team WAKE cannot overtake a reducer-owned next round.
            from growth_runtime.live_research_round_scheduler import (
                has_pending_live_research_round_intent_v2,
                has_unsettled_live_research_wake_command_v2,
            )

            if has_pending_live_research_round_intent_v2(
                binding_id=binding.id
            ) or has_unsettled_live_research_wake_command_v2(binding_id=binding.id):
                raise GrowthConflict(
                    "发现流程已有一轮正在排队，请等待其进入终态。",
                    code="live_research_auto_round_pending",
                )
        assert pinned_mandate is not None
        mandate = pinned_mandate
        if binding.execution_profile == ExecutionProfile.RUNTIME_PROBE:
            team_run, work_item = _create_probe_run(
                organization=organization,
                team=team,
                binding=binding,
                mandate=mandate,
                trigger_type=TeamRunTriggerType.MANUAL_WAKE,
            )
            payload = {"team_run_id": str(team_run.id), "work_item_id": str(work_item.id)}
            expected_state = "RUN_COMPLETED"
        elif binding.execution_profile == ExecutionProfile.OFFLINE_REPLAY:
            payload = {"wake_kind": "MANUAL"}
            expected_state = "WAKE_ACCEPTED"
        elif binding.execution_profile == ExecutionProfile.LIVE_SHADOW:
            if not agent_led_live_lane:
                raise GrowthConflict(
                    "旧版 LIVE Shadow 运行时不能进入 Agent-led TeamRun。",
                    code="legacy_live_shadow_runtime_blocked",
                )
            run_input = build_live_research_team_run_input(
                mandate=mandate,
                runtime_binding=binding,
            )
            payload = {
                "runtime_lane": LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2,
                "wake_ref": f"manual-wake:{run_input.team_run_id.removeprefix('team-run:')}",
                "live_research_run_input": run_input.model_dump(mode="json"),
            }
            expected_state = "WAKE_ACCEPTED"
            if binding.observed_state == RuntimeObservedState.DEGRADED:
                # Freeze the exact recovery capability while the Binding row is
                # locked.  DEGRADED remains the observed/runtime truth until a
                # healthy Supervisor snapshot says otherwise.  The exact
                # current command/revision is the durable recovery authority.
                recovery_fence = LiveResearchRecoveryWakeFenceV1(
                    organization_id=f"organization:{organization.id}",
                    team_id=f"company-growth-team:{team.id}",
                    runtime_binding_id=f"runtime-binding:{binding.id}",
                    activation_epoch=binding.activation_epoch,
                    binding_generation=binding.generation,
                    domain_revision=binding.last_domain_revision + 1,
                    team_run_id=run_input.team_run_id,
                    wake_ref=payload["wake_ref"],
                )
                payload["recovery_fence"] = recovery_fence.model_dump(mode="json")
        else:
            raise GrowthConflict(
                "当前 execution profile 尚不支持手动唤醒。",
                code="runtime_execution_profile_unsupported",
            )

    if command_type in {RuntimeCommandType.PAUSE, RuntimeCommandType.STOP}:
        _close_controlled_private_pages_for_control_transition(
            organization_id=organization.id,
            mandate_id=binding.mandate_id,
            reason_code=(
                "MANDATE_PAUSED" if command_type == RuntimeCommandType.PAUSE else "RUNTIME_STOPPED"
            ),
        )

    binding.last_domain_revision += 1
    binding.save(update_fields=["desired_state", "last_domain_revision", "updated_at"])
    team.version += 1
    team.save(update_fields=["status", "pause_reason", "version", "updated_at"])
    command = _create_command_and_outbox(
        organization=organization,
        team=team,
        binding=binding,
        team_run=team_run,
        command_type=command_type,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        expected_state=expected_state,
        actor=actor,
        payload=payload,
        request_id=request_id,
    )
    event = _create_control_event(
        organization=organization,
        team=team,
        binding=binding,
        command=command,
        event_type=f"TEAM_{command_type}",
    )
    if team_run is not None:
        team_run.trigger_event = event
        team_run.save(update_fields=["trigger_event", "updated_at"])
    return command


@transaction.atomic
def cancel_team_run(
    *,
    organization: Organization,
    team_run_id: uuid.UUID | str,
    actor,
    idempotency_key: str,
    request_id: str = "",
) -> RuntimeCommand:
    _lock_organization_control_plane(organization)
    request_hash = canonical_request_hash(
        operation="team_run.cancel.v1",
        payload={"team_run_id": str(team_run_id)},
    )
    replay = _find_command_replay(
        organization=organization,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        command_type=RuntimeCommandType.CANCEL_TEAM_RUN,
    )
    if replay is not None:
        return replay
    team_run = (
        TeamRun.objects.select_for_update()
        .select_related("team", "runtime_binding")
        .get(pk=team_run_id, organization=organization)
    )
    if team_run.status not in [TeamRunStatus.QUEUED, TeamRunStatus.RUNNING]:
        raise GrowthConflict("TeamRun 已终止，不能取消。", code="team_run_terminal")
    binding = TeamRuntimeBinding.objects.select_for_update().get(
        pk=team_run.runtime_binding_id,
        organization=organization,
    )
    if binding.execution_profile != ExecutionProfile.RUNTIME_PROBE:
        raise GrowthConflict(
            "业务 Autopilot TeamRun 由根 Workflow 管理，当前不支持独立取消。",
            code="autopilot_team_run_cancel_unsupported",
        )
    if binding.desired_state == RuntimeDesiredState.STOPPED:
        raise GrowthConflict(
            "运行时正在停止，STOP 已接管未完成 TeamRun。",
            code="growth_team_stopping",
        )
    binding.last_domain_revision += 1
    binding.save(update_fields=["last_domain_revision", "updated_at"])
    return _create_command_and_outbox(
        organization=organization,
        team=team_run.team,
        binding=binding,
        team_run=team_run,
        command_type=RuntimeCommandType.CANCEL_TEAM_RUN,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        expected_state=TeamRunStatus.CANCELLED,
        actor=actor,
        payload={"child_workflow_id": team_run.child_workflow_id},
        request_id=request_id,
    )


def _create_probe_run(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    mandate: GrowthMandate,
    trigger_type: str,
) -> tuple[TeamRun, TeamWorkItem]:
    now = timezone.now()
    deadline = now + timedelta(seconds=RUNTIME_PROBE_LIMITS["deadline_seconds"])
    team_run = TeamRun(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        trigger_type=trigger_type,
        mandate=mandate,
        mandate_version=mandate.version,
        limits=RUNTIME_PROBE_LIMITS,
        status=TeamRunStatus.QUEUED,
        deadline_at=deadline,
    )
    team_run.child_workflow_id = (
        f"growth-team-run:{team.id}:{binding.activation_epoch}:{team_run.id}"
    )
    team_run.full_clean()
    team_run.save()
    work_item = TeamWorkItem(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=team_run.correlation_id,
        simulation=False,
        scenario_id=None,
        team_run=team_run,
        assigned_role=AgentRole.GROWTH_LEAD,
        work_type="RUNTIME_PROBE",
        subject_type="CompanyGrowthTeam",
        subject_id=team.id,
        input_refs=[f"runtime-binding:{binding.id}", f"mandate:{mandate.id}"],
        required_artifact_schema={"schema_version": RUNTIME_PROBE_SCHEMA},
        idempotency_key=f"runtime-probe:{team_run.id}",
        status=TeamWorkItemStatus.QUEUED,
        attempt_count=0,
        max_attempts=3,
        not_before=now,
        deadline_at=deadline,
        agent_definition_version="showra_growth_runtime_probe_v1",
        prompt_version="showra-growth-runtime-probe-prompt-v1",
        model_snapshot="showra-growth-runtime-probe-test-model-v1",
        toolset_version="showra-growth-no-business-providers-v1",
    )
    work_item.full_clean()
    work_item.save()
    return team_run, work_item


def _create_command_and_outbox(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    team_run: TeamRun | None,
    command_type: str,
    idempotency_key: str,
    request_hash: str,
    expected_state: str,
    actor,
    payload: Mapping[str, Any],
    request_id: str,
) -> RuntimeCommand:
    command = RuntimeCommand(
        organization=organization,
        execution_mode=binding.execution_mode,
        correlation_id=binding.correlation_id,
        simulation=binding.simulation,
        scenario_id=binding.scenario_id,
        team=team,
        runtime_binding=binding,
        team_run=team_run,
        command_type=command_type,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        payload=dict(payload),
        target_generation=binding.generation,
        expected_state=expected_state,
        status=RuntimeCommandStatus.OUTBOXED,
        domain_revision=binding.last_domain_revision,
        actor_type=CommandActorType.USER if actor is not None else CommandActorType.SYSTEM,
        actor_id=str(actor.pk) if actor is not None else "growth-control-plane",
    )
    command.full_clean()
    command.save()
    message_payload = {"command_id": str(command.id), "command_type": command_type}
    outbox = RuntimeOutboxMessage(
        organization=organization,
        execution_mode=binding.execution_mode,
        correlation_id=binding.correlation_id,
        simulation=binding.simulation,
        scenario_id=binding.scenario_id,
        team=team,
        runtime_binding=binding,
        command=command,
        destination=OutboxDestination.TEMPORAL,
        temporal_namespace=binding.temporal_namespace,
        workflow_id=binding.workflow_id,
        message_type=command_type,
        schema_version="showra.growth.runtime-command-outbox.v1",
        payload_ref=f"runtime-command:{command.id}",
        payload_hash=canonical_request_hash(
            operation="runtime_command_outbox.v1",
            payload=message_payload,
        ),
        idempotency_key=f"runtime-command-delivery:{command.id}",
        status=OutboxStatus.PENDING,
    )
    outbox.full_clean()
    outbox.save()
    IdempotencyRecord.objects.create(
        organization=organization,
        execution_mode=binding.execution_mode,
        correlation_id=binding.correlation_id,
        simulation=binding.simulation,
        scenario_id=binding.scenario_id,
        logical_operation_id=f"runtime-command:{command.id}",
        action_version=1,
        idempotency_key=idempotency_key,
        operation_type=command_type,
        target_entity_type="RuntimeCommand",
        target_entity_id=command.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"runtime-command:{command.id}",
        completed_at=timezone.now(),
    )
    _audit(
        organization=organization,
        actor=actor,
        action=f"growth_team.command.{command_type.lower()}",
        entity=command,
        after={
            "expected_state": expected_state,
            "runtime_binding_id": str(binding.id),
            "team_run_id": str(team_run.id) if team_run else None,
        },
        request_id=request_id,
    )
    _schedule_outbox(outbox.id)
    return command


def _create_control_event(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    command: RuntimeCommand,
    event_type: str,
) -> TeamEvent:
    event = TeamEvent(
        organization=organization,
        execution_mode=binding.execution_mode,
        correlation_id=binding.correlation_id,
        simulation=binding.simulation,
        scenario_id=binding.scenario_id,
        team=team,
        source_system="GROWTH_CONTROL_PLANE",
        source_event_id=f"runtime-command:{command.id}",
        event_type=event_type,
        subject_type="CompanyGrowthTeam",
        subject_id=team.id,
        payload_ref=f"runtime-command:{command.id}",
        target_runtime_binding=binding,
        target_generation=binding.generation,
        causation_id=command.id,
        occurred_at=timezone.now(),
        status=TeamEventStatus.ACCEPTED,
    )
    event.full_clean()
    event.save()
    return event


def _find_command_replay(
    *,
    organization: Organization,
    idempotency_key: str,
    request_hash: str,
    command_type: str,
) -> RuntimeCommand | None:
    if not idempotency_key:
        return None
    record = IdempotencyRecord.objects.filter(
        organization=organization,
        idempotency_key=idempotency_key,
    ).first()
    if record is None:
        return None
    if (
        record.request_hash != request_hash
        or record.operation_type != command_type
        or record.target_entity_type != "RuntimeCommand"
        or record.target_entity_id is None
    ):
        raise GrowthConflict(
            "Idempotency-Key 已用于不同请求。",
            code="idempotency_key_reused",
        )
    command = RuntimeCommand.objects.filter(
        pk=record.target_entity_id,
        organization=organization,
        command_type=command_type,
        request_hash=request_hash,
    ).first()
    if command is None:
        raise GrowthConflict(
            "Idempotency-Key 的历史结果不可用。",
            code="idempotency_result_invalid",
        )
    return command


def _find_mandate_replay(
    *,
    organization: Organization,
    idempotency_key: str,
    request_hash: str,
    operation_type: str,
) -> GrowthMandate | None:
    if not idempotency_key:
        return None
    record = IdempotencyRecord.objects.filter(
        organization=organization,
        idempotency_key=idempotency_key,
    ).first()
    if record is None:
        return None
    if (
        record.request_hash != request_hash
        or record.operation_type != operation_type
        or record.target_entity_type != "GrowthMandate"
        or record.target_entity_id is None
    ):
        raise GrowthConflict(
            "Idempotency-Key 已用于不同请求。",
            code="idempotency_key_reused",
        )
    mandate = GrowthMandate.objects.filter(
        pk=record.target_entity_id,
        organization=organization,
    ).first()
    if mandate is None:
        raise GrowthConflict(
            "Idempotency-Key 的历史结果不可用。",
            code="idempotency_result_invalid",
        )
    return mandate


def _find_mandate_status_replay(
    *,
    organization: Organization,
    idempotency_key: str,
    request_hash: str,
    mandate_id: uuid.UUID | str,
    target_status: str,
) -> MandateStatusChange | None:
    if not idempotency_key:
        return None
    record = IdempotencyRecord.objects.filter(
        organization=organization,
        idempotency_key=idempotency_key,
    ).first()
    if record is None:
        return None
    if record.request_hash != request_hash or record.target_entity_id is None:
        raise GrowthConflict(
            "Idempotency-Key 已用于不同请求。",
            code="idempotency_key_reused",
        )
    if record.target_entity_type == "GrowthMandate":
        if str(record.target_entity_id) != str(mandate_id):
            raise GrowthConflict(
                "Idempotency-Key 已用于不同请求。",
                code="idempotency_key_reused",
            )
        mandate = GrowthMandate.objects.get(
            pk=record.target_entity_id,
            organization=organization,
        )
        return MandateStatusChange(mandate=mandate, runtime_command=None)
    if record.target_entity_type == "RuntimeCommand":
        command = RuntimeCommand.objects.get(
            pk=record.target_entity_id,
            organization=organization,
        )
        if (
            str(command.payload.get("mandate_id")) != str(mandate_id)
            or command.payload.get("target_status") != target_status
        ):
            raise GrowthConflict(
                "Idempotency-Key 已用于不同请求。",
                code="idempotency_key_reused",
            )
        mandate = GrowthMandate.objects.get(pk=mandate_id, organization=organization)
        return MandateStatusChange(mandate=mandate, runtime_command=command)
    raise GrowthConflict(
        "Idempotency-Key 已用于不同请求。",
        code="idempotency_key_reused",
    )


def _record_mandate_idempotency(
    *,
    organization: Organization,
    mandate: GrowthMandate,
    idempotency_key: str,
    request_hash: str,
    operation_type: str,
) -> None:
    if not idempotency_key:
        return
    IdempotencyRecord.objects.create(
        organization=organization,
        execution_mode=mandate.execution_mode,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        logical_operation_id=(f"growth-mandate:{operation_type}:{mandate.id}:{idempotency_key}")[
            :255
        ],
        action_version=mandate.version,
        idempotency_key=idempotency_key,
        operation_type=operation_type,
        target_entity_type="GrowthMandate",
        target_entity_id=mandate.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"growth-mandate:{mandate.id}",
        completed_at=timezone.now(),
    )


def _assert_binding_has_current_active_mandate(
    *,
    organization: Organization,
    binding: TeamRuntimeBinding,
) -> GrowthMandate:
    mandate = (
        GrowthMandate.objects.select_for_update()
        .filter(
            pk=binding.mandate_id,
            organization=organization,
            company_growth_team_id=binding.team_id,
            execution_mode=binding.execution_mode,
            version=binding.mandate_version,
            status=MandateStatus.ACTIVE,
        )
        .first()
    )
    if mandate is None:
        raise GrowthConflict(
            "运行时绑定的 Mandate 已暂停、终止或不再是当前版本。",
            code="active_mandate_required",
        )
    now = timezone.now()
    if mandate.effective_from > now or (mandate.expires_at and mandate.expires_at <= now):
        raise GrowthConflict("Mandate 当前不在有效期。", code="mandate_not_effective")
    return mandate


def _assert_dry_run_mandate(mandate: GrowthMandate) -> None:
    now = timezone.now()
    if mandate.status != MandateStatus.ACTIVE:
        raise GrowthConflict("需要 ACTIVE Mandate。", code="active_mandate_required")
    if mandate.execution_mode != ExecutionMode.DRY_RUN:
        raise GrowthConflict(
            "当前启动链只允许 DRY_RUN。",
            code="dry_run_mode_required",
        )
    if mandate.effective_from > now or (mandate.expires_at and mandate.expires_at <= now):
        raise GrowthConflict("Mandate 当前不在有效期。", code="mandate_not_effective")


def _resolve_runtime_start_context(
    *,
    organization: Organization,
    mandate: GrowthMandate,
    execution_profile: str,
    scenario_id: uuid.UUID | str | None,
) -> RuntimeStartContext:
    _assert_dry_run_mandate(mandate)
    namespace = _runtime_namespace()
    if execution_profile == ExecutionProfile.RUNTIME_PROBE:
        if scenario_id is not None:
            raise GrowthConflict(
                "RUNTIME_PROBE 不接受 SimulationScenario。",
                code="runtime_probe_scenario_forbidden",
            )
        return RuntimeStartContext(
            execution_profile=ExecutionProfile.RUNTIME_PROBE,
            simulation=False,
            scenario_id=None,
            scenario_version=None,
            scenario_content_hash="",
            temporal_namespace=namespace,
            task_queue=_runtime_probe_task_queue(),
        )
    if execution_profile != ExecutionProfile.OFFLINE_REPLAY:
        raise GrowthConflict(
            "当前启动链仅支持 RUNTIME_PROBE 与 DRY_RUN/OFFLINE_REPLAY。",
            code="runtime_execution_profile_unsupported",
        )
    if scenario_id is None:
        raise GrowthConflict(
            "OFFLINE_REPLAY 必须固定一个 ACTIVE SimulationScenario。",
            code="offline_replay_scenario_required",
        )
    from portfolio.models import SimulationScenario, SimulationScenarioStatus

    scenario = (
        SimulationScenario.objects.select_for_update()
        .filter(
            pk=scenario_id,
            organization=organization,
            execution_mode=ExecutionMode.DRY_RUN,
            execution_profile=ExecutionProfile.OFFLINE_REPLAY,
            status=SimulationScenarioStatus.ACTIVE,
        )
        .first()
    )
    if scenario is None:
        raise GrowthConflict(
            "找不到同组织、ACTIVE 的 OFFLINE_REPLAY SimulationScenario。",
            code="offline_replay_scenario_invalid",
        )
    if not scenario.content_hash or not scenario.portfolio_manifest_hash:
        raise GrowthConflict(
            "SimulationScenario 缺少冻结 hash。",
            code="offline_replay_scenario_unfrozen",
        )
    return RuntimeStartContext(
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        simulation=True,
        scenario_id=scenario.id,
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        temporal_namespace=namespace,
        task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
    )


def _attach_autopilot_root_to_existing_binding(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    start_context: RuntimeStartContext,
    actor,
    idempotency_key: str,
    request_hash: str,
    request_id: str,
) -> RuntimeCommand:
    if start_context.execution_profile != ExecutionProfile.OFFLINE_REPLAY:
        raise GrowthConflict("团队已有未停止的运行时。", code="growth_team_already_running")
    if (
        team.active_runtime_binding_id != binding.id
        or binding.organization_id != organization.id
        or binding.team_id != team.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.execution_mode != mandate.execution_mode
        or binding.execution_profile != start_context.execution_profile
        or binding.simulation != start_context.simulation
        or binding.scenario_id != start_context.scenario_id
        or binding.scenario_version != start_context.scenario_version
        or binding.scenario_content_hash != start_context.scenario_content_hash
        or binding.temporal_namespace != start_context.temporal_namespace
        or binding.task_queue != start_context.task_queue
    ):
        raise GrowthConflict(
            "现有运行时与请求的 Mandate、Scenario 或 execution profile 不一致。",
            code="runtime_start_scope_conflict",
        )
    if binding.desired_state != RuntimeDesiredState.RUNNING or binding.observed_state not in {
        RuntimeObservedState.PROVISIONED,
        RuntimeObservedState.STARTING,
        RuntimeObservedState.RUNNING,
    }:
        raise GrowthConflict(
            "现有 OFFLINE_REPLAY 运行时不处于可附着根 Workflow 的状态。",
            code="runtime_start_state_conflict",
        )
    if RuntimeCommand.objects.filter(
        runtime_binding=binding,
        command_type=RuntimeCommandType.START,
    ).exists():
        raise GrowthConflict(
            "该运行时已经创建过 START 命令。",
            code="growth_team_already_running",
        )
    expected_child_workflow_id = f"growth-team-run:portfolio-scan:{binding.id}:v1"
    portfolio_runs = list(
        TeamRun.objects.select_for_update()
        .filter(
            runtime_binding=binding,
            child_workflow_id=expected_child_workflow_id,
        )
        .exclude(portfolio_snapshot_id__isnull=True)
        .order_by("created_at")
    )
    if len(portfolio_runs) > 1:
        raise GrowthConflict(
            "现有运行时包含多个 Portfolio 启动记录。",
            code="runtime_portfolio_stage_ambiguous",
        )
    team_run = portfolio_runs[0] if portfolio_runs else None
    payload: dict[str, Any] = {
        "mandate_id": str(mandate.id),
        "execution_profile": start_context.execution_profile,
        "scenario_id": str(start_context.scenario_id),
        "attach_existing_binding": True,
    }
    if team_run is not None:
        payload["team_run_id"] = str(team_run.id)
    command = _create_command_and_outbox(
        organization=organization,
        team=team,
        binding=binding,
        team_run=team_run,
        command_type=RuntimeCommandType.START,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        expected_state=RuntimeObservedState.RUNNING,
        actor=actor,
        payload=payload,
        request_id=request_id,
    )
    _create_control_event(
        organization=organization,
        team=team,
        binding=binding,
        command=command,
        event_type="TEAM_AUTOPILOT_ROOT_ATTACHED",
    )
    return command


def _next_mandate_version(*, team: CompanyGrowthTeam, execution_mode: str) -> int:
    current = GrowthMandate.objects.filter(
        company_growth_team=team,
        execution_mode=execution_mode,
    ).aggregate(value=Max("version"))["value"]
    return (current or 0) + 1


def _runtime_namespace() -> str:
    namespace = str(getattr(settings, "GROWTH_TEMPORAL_NAMESPACE", "")).strip()
    if not namespace:
        raise GrowthServiceUnavailable(
            "Growth Temporal namespace 未配置。",
            code="growth_runtime_not_configured",
        )
    return namespace


def _runtime_probe_task_queue() -> str:
    task_queue = str(getattr(settings, "GROWTH_TEMPORAL_TASK_QUEUE", "")).strip()
    if not task_queue:
        raise GrowthServiceUnavailable(
            "Growth Temporal RUNTIME_PROBE task queue 未配置。",
            code="growth_runtime_not_configured",
        )
    return task_queue


def _schedule_outbox(outbox_id: uuid.UUID) -> None:
    if not getattr(settings, "GROWTH_RUNTIME_AUTODISPATCH", True):
        return

    def enqueue() -> None:
        from team_runtime.tasks import dispatch_runtime_outbox_message

        try:
            dispatch_runtime_outbox_message.delay(str(outbox_id))
        except Exception:
            logger.exception(
                "Runtime outbox enqueue failed; periodic dispatcher will retry outbox_id=%s",
                outbox_id,
            )

    transaction.on_commit(enqueue, robust=True)


def _audit(
    *,
    organization: Organization,
    actor,
    action: str,
    entity,
    after: Mapping[str, Any],
    request_id: str,
    before: Mapping[str, Any] | None = None,
) -> None:
    AuditEvent.objects.create(
        organization=organization,
        actor_type=ActorType.USER if actor is not None else ActorType.SYSTEM,
        actor_id=str(actor.pk) if actor is not None else "growth-control-plane",
        action=action,
        entity_type=type(entity).__name__,
        entity_id=entity.pk,
        before=dict(before) if before is not None else None,
        after=_json_safe(dict(after)),
        request_id=request_id,
    )


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value
