"""Control-plane entry for the Agent-led LIVE research runtime.

This module creates a new Temporal root history and freezes the first bounded
nine-role TeamRun input.  It deliberately keeps the legacy inert LIVE Shadow
provisioner available for old ledgers, while the product API uses this v2
operation for every new authorization.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from common.exceptions import GrowthConflict
from common.idempotency import canonical_request_hash
from growth_runtime.live_research_official_document_authority import (
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.live_research_supervisor_contracts import (
    LiveResearchSupervisorInputV1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    live_research_supervisor_workflow_id_v1,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunLimitsV1,
)
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.portfolio_django_port import mandate_content_hash
from organizations.models import Organization
from team_runtime.models import (
    ExecutionProfile,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2

from .live_shadow_services import (
    LIVE_RESEARCH_TEAM_SCOPE_V2,
    _audit_authorization,
    _lock_mandate,
    _lock_organization_and_admin,
    _lock_team,
    _normalize_uuid,
    _validate_idempotency_key,
    _validate_new_authorization,
)
from .models import ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from .services import (
    _audit,
    _create_command_and_outbox,
    _create_control_event,
    _find_command_replay,
)

LIVE_RESEARCH_TEAM_START_OPERATION_VERSION_V2 = (
    "growth_mandate.authorize_and_start_live_research_team.v2"
)
LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2 = "AGENT_LED_LIVE_RESEARCH_V2"


@dataclass(frozen=True, slots=True)
class LiveResearchTeamStartResultV2:
    mandate: GrowthMandate
    runtime_binding: TeamRuntimeBinding
    runtime_command: RuntimeCommand
    supervisor_input: LiveResearchSupervisorInputV1
    created: bool


def _entity_ref(prefix: str, value: uuid.UUID) -> str:
    return f"{prefix}:{value}"


def build_live_research_team_run_input(
    *,
    mandate: GrowthMandate,
    runtime_binding: TeamRuntimeBinding,
    team_run_id: uuid.UUID | None = None,
) -> LiveResearchTeamRunInputV1:
    binding = runtime_binding
    team = mandate.company_growth_team
    resolved_team_run_id = team_run_id or uuid.uuid4()
    frozen_mandate_hash = mandate_content_hash(mandate)
    official_document_authority, official_cycle_authority = (
        resolve_live_research_official_authorities_v1(mandate.portfolio_scope)
    )
    mandate_ref = f"growth-mandate:{mandate.id}:v{mandate.version}"
    return LiveResearchTeamRunInputV1(
        organization_id=_entity_ref("organization", mandate.organization_id),
        team_id=_entity_ref("company-growth-team", team.id),
        runtime_binding_id=_entity_ref("runtime-binding", binding.id),
        team_run_id=_entity_ref("team-run", resolved_team_run_id),
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        mandate_ref=mandate_ref,
        mandate_version=mandate.version,
        mandate_content_hash=frozen_mandate_hash,
        official_public_document_fetch_authority=official_document_authority,
        official_public_document_fetch_authority_hash=(official_document_authority.content_hash),
        official_research_cycle_authority=official_cycle_authority,
        official_research_cycle_authority_hash=(
            official_cycle_authority.content_hash if official_cycle_authority is not None else None
        ),
        # The first subject is the complete immutable Mandate boundary.  Product
        # candidates are loaded by deterministic Activities, never selected by
        # this HTTP/control-plane operation.
        subject_ref=mandate_ref,
        subject_content_hash=frozen_mandate_hash,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=_entity_ref("team-work-item", uuid.uuid4()),
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
        limits=LiveResearchTeamRunLimitsV1(),
    )


def _supervisor_input_from_command(command: RuntimeCommand) -> LiveResearchSupervisorInputV1:
    try:
        value = command.payload["live_research_supervisor_input"]
        supervisor_input = LiveResearchSupervisorInputV1.model_validate(value)
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(
            "LIVE research START command has no valid immutable Supervisor input"
        ) from exc
    binding = command.runtime_binding
    if (
        supervisor_input.organization_id != _entity_ref("organization", command.organization_id)
        or supervisor_input.team_id != _entity_ref("company-growth-team", command.team_id)
        or supervisor_input.runtime_binding_id != _entity_ref("runtime-binding", binding.id)
        or supervisor_input.supervisor_workflow_id != binding.workflow_id
        or supervisor_input.activation_epoch != binding.activation_epoch
        or supervisor_input.binding_generation != binding.generation
        or supervisor_input.domain_revision != command.domain_revision
        or supervisor_input.initial_run_input.official_public_document_fetch_authority is None
        or supervisor_input.initial_run_input.official_public_document_fetch_authority_hash is None
        or supervisor_input.initial_run_input.official_research_cycle_authority
        != supervisor_input.official_research_cycle_authority
        or supervisor_input.initial_run_input.official_research_cycle_authority_hash
        != supervisor_input.official_research_cycle_authority_hash
    ):
        raise RuntimeError("LIVE research START command Supervisor fence drifted")
    return supervisor_input


@transaction.atomic
def authorize_and_start_live_research_team(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    idempotency_key: str,
    request_id: str = "",
) -> LiveResearchTeamStartResultV2:
    """Activate a read-only LIVE Mandate and outbox the Agent-led Supervisor.

    The transaction never invokes a model, Search Provider, SourceFetch
    Provider, page provider, channel, or customer-side action.  It only freezes
    control-plane lineage and schedules the durable Temporal root.
    """

    normalized_key = _validate_idempotency_key(idempotency_key)
    normalized_mandate_id = _normalize_uuid(mandate_id, field="mandate_id")
    locked_organization = _lock_organization_and_admin(
        organization_id=organization.pk,
        actor=actor,
    )
    team = _lock_team(organization=locked_organization)
    mandate = _lock_mandate(
        organization=locked_organization,
        team=team,
        mandate_id=normalized_mandate_id,
    )
    request_hash = canonical_request_hash(
        operation=LIVE_RESEARCH_TEAM_START_OPERATION_VERSION_V2,
        payload={"mandate_id": str(normalized_mandate_id)},
    )
    replay = _find_command_replay(
        organization=locked_organization,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        command_type=RuntimeCommandType.START,
    )
    if replay is not None:
        supervisor_input = _supervisor_input_from_command(replay)
        return LiveResearchTeamStartResultV2(
            mandate=replay.runtime_binding.mandate,
            runtime_binding=replay.runtime_binding,
            runtime_command=replay,
            supervisor_input=supervisor_input,
            created=False,
        )

    from providers.doubao_loader import doubao_account_discovery_enabled

    if doubao_account_discovery_enabled():
        from market_research.doubao_production_pilot import ensure_doubao_search_authority

        ensure_doubao_search_authority(locked_organization)

    _validate_new_authorization(
        mandate=mandate,
        portfolio_scope=LIVE_RESEARCH_TEAM_SCOPE_V2,
    )
    bindings = list(
        TeamRuntimeBinding.objects.select_for_update()
        .filter(team=team)
        .order_by("activation_epoch", "id")
    )
    if any(item.observed_state != RuntimeObservedState.STOPPED for item in bindings):
        raise GrowthConflict(
            "团队已有未停止的运行时绑定，不能启动 Agent-led LIVE research。",
            code="live_research_runtime_binding_open",
        )

    now = timezone.now()
    mandate.status = MandateStatus.ACTIVE
    mandate.activated_by = actor
    mandate.activated_at = now
    mandate.save(update_fields=["status", "activated_by", "activated_at", "updated_at"])

    activation_epoch = max((item.activation_epoch for item in bindings), default=0) + 1
    workflow_id = live_research_supervisor_workflow_id_v1(
        team_id=_entity_ref("company-growth-team", team.id),
        activation_epoch=activation_epoch,
    )
    binding = TeamRuntimeBinding(
        organization=locked_organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        activation_epoch=activation_epoch,
        scenario_version=None,
        scenario_content_hash="",
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace=LIVE_SHADOW_NAMESPACE_V1,
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        workflow_id=workflow_id,
        latest_workflow_run_id="",
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.PROVISIONED,
        last_domain_revision=1,
    )
    binding.full_clean()
    binding.save()

    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V2
    team.active_runtime_binding = binding
    team.status = TeamStatus.ACTIVE
    team.pause_reason = ""
    team.degraded_reason = ""
    team.version += 1
    team.full_clean()
    team.save(
        update_fields=[
            "agent_roster_version",
            "active_runtime_binding",
            "status",
            "pause_reason",
            "degraded_reason",
            "version",
            "updated_at",
        ]
    )

    run_input = build_live_research_team_run_input(
        mandate=mandate,
        runtime_binding=binding,
    )
    if (
        run_input.official_research_cycle_authority is None
        or run_input.official_research_cycle_authority_hash is None
    ):
        raise RuntimeError("new LIVE research authorization has no cycle authority")
    supervisor_input = LiveResearchSupervisorInputV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        supervisor_workflow_id=workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=binding.last_domain_revision,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        official_research_cycle_authority=(run_input.official_research_cycle_authority),
        official_research_cycle_authority_hash=(run_input.official_research_cycle_authority_hash),
        initial_run_input=run_input,
    )
    command = _create_command_and_outbox(
        organization=locked_organization,
        team=team,
        binding=binding,
        team_run=None,
        command_type=RuntimeCommandType.START,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        expected_state=RuntimeObservedState.RUNNING,
        actor=actor,
        payload={
            "mandate_id": str(mandate.id),
            "execution_profile": ExecutionProfile.LIVE_SHADOW,
            "runtime_lane": LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2,
            "live_research_supervisor_input": supervisor_input.model_dump(mode="json"),
        },
        request_id=request_id,
    )
    _create_control_event(
        organization=locked_organization,
        team=team,
        binding=binding,
        command=command,
        event_type="TEAM_AGENT_LED_LIVE_RESEARCH_STARTED",
    )
    _audit_authorization(
        organization=locked_organization,
        actor=actor,
        mandate=mandate,
        binding=binding,
        request_id=request_id,
    )
    return LiveResearchTeamStartResultV2(
        mandate=mandate,
        runtime_binding=binding,
        runtime_command=command,
        supervisor_input=supervisor_input,
        created=True,
    )


@transaction.atomic
def authorize_and_start_live_research_cycle_cutover(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    idempotency_key: str,
    request_id: str = "",
) -> LiveResearchTeamStartResultV2:
    """Finalize a stopped one-shot Mandate into a new cycle-authorized epoch.

    This is phase three of the safe control-plane cutover:

    1. create a new DRAFT with :func:`teams.services.create_mandate_version`
       and the closed cycle scope;
    2. submit the normal ``STOP`` command for the old binding and wait until
       its PostgreSQL projection is both ``STOPPED`` and its command ``APPLIED``;
    3. call this service, which atomically supersedes the old ACTIVE Mandate
       and delegates the new formal START transaction below.

    It deliberately cannot stop Temporal itself and cannot proceed from an ORM
    state edit that lacks an applied STOP command.
    """

    normalized_key = _validate_idempotency_key(idempotency_key)
    normalized_mandate_id = _normalize_uuid(mandate_id, field="mandate_id")
    locked_organization = _lock_organization_and_admin(
        organization_id=organization.pk,
        actor=actor,
    )
    team = _lock_team(organization=locked_organization)
    mandate = _lock_mandate(
        organization=locked_organization,
        team=team,
        mandate_id=normalized_mandate_id,
    )
    request_hash = canonical_request_hash(
        operation=LIVE_RESEARCH_TEAM_START_OPERATION_VERSION_V2,
        payload={"mandate_id": str(normalized_mandate_id)},
    )
    replay = _find_command_replay(
        organization=locked_organization,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        command_type=RuntimeCommandType.START,
    )
    if replay is not None:
        return LiveResearchTeamStartResultV2(
            mandate=replay.runtime_binding.mandate,
            runtime_binding=replay.runtime_binding,
            runtime_command=replay,
            supervisor_input=_supervisor_input_from_command(replay),
            created=False,
        )

    if mandate.supersedes_id is None:
        raise GrowthConflict(
            "Cycle scope 必须通过 Mandate 新版本切换。",
            code="live_research_cycle_cutover_version_required",
        )
    previous = GrowthMandate.objects.select_for_update().get(
        pk=mandate.supersedes_id,
        organization=locked_organization,
        company_growth_team=team,
    )
    if previous.status != MandateStatus.ACTIVE:
        raise GrowthConflict(
            "Cycle scope 只能替换当前 ACTIVE Mandate。",
            code="live_research_cycle_cutover_active_source_required",
        )
    _validate_new_authorization(
        mandate=mandate,
        portfolio_scope=LIVE_RESEARCH_TEAM_SCOPE_V2,
        allowed_current_mandate_id=previous.id,
    )

    bindings = list(
        TeamRuntimeBinding.objects.select_for_update()
        .filter(team=team)
        .order_by("activation_epoch", "id")
    )
    previous_bindings = tuple(item for item in bindings if item.mandate_id == previous.id)
    if (
        not previous_bindings
        or any(
            item.desired_state != RuntimeDesiredState.STOPPED
            or item.observed_state != RuntimeObservedState.STOPPED
            for item in bindings
        )
        or team.active_runtime_binding_id is not None
    ):
        raise GrowthConflict(
            "旧 LIVE research runtime 必须先通过控制面完整停止。",
            code="live_research_cycle_cutover_runtime_stop_required",
        )
    latest_previous_binding = previous_bindings[-1]
    if (
        not RuntimeCommand.objects.select_for_update()
        .filter(
            organization=locked_organization,
            team=team,
            runtime_binding=latest_previous_binding,
            command_type=RuntimeCommandType.STOP,
            status=RuntimeCommandStatus.APPLIED,
        )
        .exists()
    ):
        raise GrowthConflict(
            "旧 runtime 缺少已应用的 STOP 命令，不能执行 Cycle 切换。",
            code="live_research_cycle_cutover_applied_stop_required",
        )

    previous.status = MandateStatus.SUPERSEDED
    previous.save(update_fields=["status", "updated_at"])
    _audit(
        organization=locked_organization,
        actor=actor,
        action="growth_mandate.superseded",
        entity=previous,
        before={"status": MandateStatus.ACTIVE},
        after={
            "status": MandateStatus.SUPERSEDED,
            "superseded_by_id": str(mandate.id),
            "cutover": "OFFICIAL_RESEARCH_CYCLE_V1",
        },
        request_id=request_id,
    )
    return authorize_and_start_live_research_team(
        organization=locked_organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key=normalized_key,
        request_id=request_id,
    )


__all__ = [
    "LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2",
    "LIVE_RESEARCH_TEAM_START_OPERATION_VERSION_V2",
    "LiveResearchTeamStartResultV2",
    "authorize_and_start_live_research_team",
    "authorize_and_start_live_research_cycle_cutover",
    "build_live_research_team_run_input",
]
