from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from audit.models import ActorType, AuditEvent
from common.exceptions import GrowthConflict
from common.idempotency import IDEMPOTENCY_KEY_PATTERN, canonical_request_hash
from growth_runtime.live_research_official_document_authority import (
    assert_controlled_private_page_mandate_limits_v1,
    build_live_research_official_cycle_scope_v1,
    resolve_controlled_private_page_authority_v1,
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.live_shadow_names import (
    LIVE_SHADOW_NAMESPACE_V1,
    LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
)
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from team_runtime.models import (
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)

from .models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

LIVE_SHADOW_RESEARCH_OPERATION = "AUTHORIZE_LIVE_SHADOW_RESEARCH"
LIVE_SHADOW_RESEARCH_OPERATION_VERSION = "growth_mandate.authorize_live_shadow_research.v1"
LIVE_SHADOW_RESEARCH_SCOPE = {
    "research_only": True,
    "customer_side_effects": False,
    "source_fetch": False,
    "page_publish": False,
}
LIVE_RESEARCH_TEAM_SCOPE_V2 = build_live_research_official_cycle_scope_v1(
    monetary_cost_limit_micros=5_000_000,
    enable_public_web_source_fetch=True,
    max_public_web_source_fetches_per_study=3,
    max_public_web_source_fetches_total=3,
)

_ZERO_LIMIT_FIELDS = (
    "daily_delivery_limit",
    "max_followups",
    # total_budget 是研究+发送总预算；research-only mandate 允许研究预算
    # （覆盖真实搜索 API 成本），零外发由发送维度硬零保证（与
    # live_operational_services._assert_research_only_mandate 同一语义）。
    "experiment_budget_cap",
    "program_budget_cap",
    "max_active_experiments",
    "max_active_programs",
)


def is_live_shadow_research_only_scope(portfolio_scope: object) -> bool:
    """Return whether a closed Mandate scope grants research and no side effects.

    The original LIVE Shadow scope and the newer bounded CNInfo cycle are both
    research-only.  Keeping this check in the control-plane module avoids
    teaching Portfolio services about Growth runtime DTOs while still using
    the official-cycle closed-schema validator rather than a loose key check.
    """

    if portfolio_scope == LIVE_SHADOW_RESEARCH_SCOPE:
        return True
    try:
        _document, cycle = resolve_live_research_official_authorities_v1(portfolio_scope)
    except ValueError:
        return False
    return cycle is not None


@dataclass(frozen=True, slots=True)
class LiveShadowResearchProvisionResult:
    mandate: GrowthMandate
    runtime_binding: TeamRuntimeBinding
    created: bool


@transaction.atomic
def authorize_live_shadow_research(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    actor,
    idempotency_key: str,
    request_id: str = "",
) -> LiveShadowResearchProvisionResult:
    """Authorize an inert LIVE mandate and provision only its shadow binding.

    This is deliberately a control-plane operation. It does not enqueue a command,
    start Temporal, create a TeamRun, or create any market/customer-side object.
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
        operation=LIVE_SHADOW_RESEARCH_OPERATION_VERSION,
        payload={"mandate_id": str(mandate.id)},
    )

    replay = _find_replay(
        organization=locked_organization,
        team=team,
        mandate=mandate,
        idempotency_key=normalized_key,
        request_hash=request_hash,
    )
    if replay is not None:
        return replay

    _validate_new_authorization(mandate=mandate)
    bindings = list(
        TeamRuntimeBinding.objects.select_for_update()
        .filter(team=team)
        .order_by("activation_epoch", "id")
    )
    if any(binding.observed_state != RuntimeObservedState.STOPPED for binding in bindings):
        raise GrowthConflict(
            "团队已有未停止的运行时绑定，不能授权 LIVE Shadow research。",
            code="live_shadow_runtime_binding_open",
        )

    now = timezone.now()
    mandate.status = MandateStatus.ACTIVE
    mandate.activated_by = actor
    mandate.activated_at = now
    mandate.save(update_fields=["status", "activated_by", "activated_at", "updated_at"])

    current_epoch = max((binding.activation_epoch for binding in bindings), default=0)
    binding = TeamRuntimeBinding(
        organization=locked_organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        activation_epoch=current_epoch + 1,
        scenario_version=None,
        scenario_content_hash="",
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace=LIVE_SHADOW_NAMESPACE_V1,
        task_queue=LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
        workflow_id=(
            f"growth-live-shadow-research:{locked_organization.id}:{team.id}:"
            f"epoch:{current_epoch + 1}"
        ),
        latest_workflow_run_id="",
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.PROVISIONED,
        last_domain_revision=1,
    )
    binding.full_clean()
    binding.save()

    team.active_runtime_binding = binding
    team.status = TeamStatus.ACTIVE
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

    IdempotencyRecord.objects.create(
        organization=locked_organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        logical_operation_id=f"live-shadow-research:{mandate.id}",
        action_version=mandate.version,
        idempotency_key=normalized_key,
        operation_type=LIVE_SHADOW_RESEARCH_OPERATION,
        target_entity_type="TeamRuntimeBinding",
        target_entity_id=binding.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"team-runtime-binding:{binding.id}",
        completed_at=now,
    )
    _audit_authorization(
        organization=locked_organization,
        actor=actor,
        mandate=mandate,
        binding=binding,
        request_id=request_id,
    )
    return LiveShadowResearchProvisionResult(
        mandate=mandate,
        runtime_binding=binding,
        created=True,
    )


def _validate_idempotency_key(value: str) -> str:
    if not isinstance(value, str) or value != value.strip() or not value:
        raise GrowthConflict(
            "Idempotency-Key 不能为空或包含首尾空白。",
            code="idempotency_key_invalid",
        )
    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(value):
        raise GrowthConflict(
            "Idempotency-Key 格式无效。",
            code="idempotency_key_invalid",
        )
    return value


def _normalize_uuid(value: uuid.UUID | str, *, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise GrowthConflict(
            f"{field} 必须是 UUID。",
            code="live_shadow_research_identifier_invalid",
        ) from exc


def _lock_organization_and_admin(*, organization_id: uuid.UUID, actor) -> Organization:
    organization = Organization.objects.select_for_update().filter(pk=organization_id).first()
    if organization is None:
        raise GrowthConflict(
            "组织不存在。",
            code="live_shadow_research_organization_not_found",
        )
    if organization.status != OrganizationStatus.ACTIVE:
        raise GrowthConflict(
            "组织已暂停，不能授权 LIVE Shadow research。",
            code="organization_inactive",
        )
    if organization.type != OrganizationType.SUPPLIER:
        raise GrowthConflict(
            "只有供应商组织可以授权 LIVE Shadow research。",
            code="supplier_organization_required",
        )
    if actor is None or not getattr(actor, "is_authenticated", False):
        raise PermissionDenied(
            "需要有效的组织管理员权限。",
            code="live_shadow_research_admin_required",
        )
    membership = (
        Membership.objects.select_for_update()
        .filter(
            organization=organization,
            user=actor,
            role=OrganizationRole.ORG_ADMIN,
            is_active=True,
        )
        .first()
    )
    if membership is None:
        raise PermissionDenied(
            "需要有效的组织管理员权限。",
            code="live_shadow_research_admin_required",
        )
    return organization


def _lock_team(*, organization: Organization) -> CompanyGrowthTeam:
    team = (
        CompanyGrowthTeam.objects.select_for_update()
        .filter(organization=organization)
        .exclude(status=TeamStatus.RETIRED)
        .first()
    )
    if team is None:
        raise GrowthConflict(
            "供应商组织没有可用的 Growth 团队。",
            code="live_shadow_research_team_required",
        )
    return team


def _lock_mandate(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate_id: uuid.UUID,
) -> GrowthMandate:
    mandate = (
        GrowthMandate.objects.select_for_update()
        .filter(
            pk=mandate_id,
            organization=organization,
            company_growth_team=team,
        )
        .first()
    )
    if mandate is None:
        raise GrowthConflict(
            "Mandate 不存在于当前组织与团队。",
            code="live_shadow_research_mandate_not_found",
        )
    return mandate


def _find_replay(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    idempotency_key: str,
    request_hash: str,
) -> LiveShadowResearchProvisionResult | None:
    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(organization=organization, idempotency_key=idempotency_key)
        .first()
    )
    if record is None:
        return None
    if (
        record.operation_type != LIVE_SHADOW_RESEARCH_OPERATION
        or record.request_hash != request_hash
        or record.target_entity_type != "TeamRuntimeBinding"
        or record.target_entity_id is None
        or record.status != IdempotencyStatus.SUCCEEDED
        or record.execution_mode != ExecutionMode.LIVE
        or record.simulation
        or record.scenario_id is not None
    ):
        raise GrowthConflict(
            "Idempotency-Key 已用于不同请求。",
            code="idempotency_key_reused",
        )
    binding = (
        TeamRuntimeBinding.objects.select_for_update()
        .filter(pk=record.target_entity_id, organization=organization)
        .first()
    )
    if binding is None:
        raise GrowthConflict(
            "Idempotency-Key 的历史结果不可用。",
            code="idempotency_result_invalid",
        )
    _validate_replay_binding(binding=binding, team=team, mandate=mandate)
    _validate_research_shape(mandate)
    return LiveShadowResearchProvisionResult(
        mandate=mandate,
        runtime_binding=binding,
        created=False,
    )


def _validate_replay_binding(
    *,
    binding: TeamRuntimeBinding,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
) -> None:
    if (
        binding.team_id != team.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.execution_mode != ExecutionMode.LIVE
        or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
        or binding.simulation
        or binding.scenario_id is not None
        or binding.scenario_version is not None
        or binding.scenario_content_hash != ""
    ):
        raise GrowthConflict(
            "Idempotency-Key 的历史 LIVE Shadow 结果不可用。",
            code="idempotency_result_invalid",
        )


def _validate_new_authorization(
    *,
    mandate: GrowthMandate,
    portfolio_scope: Mapping[str, Any] = LIVE_SHADOW_RESEARCH_SCOPE,
    allowed_current_mandate_id: uuid.UUID | None = None,
) -> None:
    if mandate.status != MandateStatus.DRAFT:
        raise GrowthConflict(
            "只有 DRAFT Mandate 可以进行首次 LIVE Shadow research 授权。",
            code="live_shadow_research_draft_required",
        )
    if mandate.execution_mode != ExecutionMode.LIVE:
        raise GrowthConflict(
            "LIVE Shadow research 只接受 LIVE Mandate。",
            code="live_shadow_research_live_mode_required",
        )
    now = timezone.now()
    if mandate.effective_from > now:
        raise GrowthConflict(
            "Mandate 尚未生效。",
            code="live_shadow_research_mandate_not_effective",
        )
    if mandate.expires_at is not None and mandate.expires_at <= now:
        raise GrowthConflict(
            "Mandate 已过期。",
            code="live_shadow_research_mandate_expired",
        )
    latest_version = GrowthMandate.objects.filter(
        company_growth_team=mandate.company_growth_team,
        execution_mode=ExecutionMode.LIVE,
    ).aggregate(value=Max("version"))["value"]
    if latest_version != mandate.version:
        raise GrowthConflict(
            "只能授权最新版本的 LIVE Mandate。",
            code="live_shadow_research_latest_mandate_required",
        )
    current_mandates = (
        GrowthMandate.objects.select_for_update()
        .filter(
            company_growth_team=mandate.company_growth_team,
            execution_mode=ExecutionMode.LIVE,
            status__in=[MandateStatus.ACTIVE, MandateStatus.PAUSED],
        )
        .exclude(pk=mandate.pk)
    )
    if allowed_current_mandate_id is not None:
        current_mandates = current_mandates.exclude(pk=allowed_current_mandate_id)
    if current_mandates.exists():
        raise GrowthConflict(
            "团队已有当前 LIVE Mandate。",
            code="live_shadow_research_current_mandate_exists",
        )
    _validate_research_shape(mandate, portfolio_scope=portfolio_scope)


def _validate_research_shape(
    mandate: GrowthMandate,
    *,
    portfolio_scope: Mapping[str, Any] = LIVE_SHADOW_RESEARCH_SCOPE,
) -> None:
    private_page_authority = None
    if not isinstance(mandate.portfolio_scope, Mapping):
        _shape_error("portfolio_scope")
    if dict(portfolio_scope) == LIVE_RESEARCH_TEAM_SCOPE_V2:
        try:
            _document, cycle = resolve_live_research_official_authorities_v1(
                mandate.portfolio_scope
            )
            private_page_authority = resolve_controlled_private_page_authority_v1(
                mandate.portfolio_scope
            )
        except ValueError:
            _shape_error("portfolio_scope")
        if cycle is None:
            _shape_error("portfolio_scope")
    elif dict(mandate.portfolio_scope) != dict(portfolio_scope):
        _shape_error("portfolio_scope")

    _validate_product_ids(mandate.allowed_product_ids)
    _validate_canonical_strings(mandate.allowed_regions, field="allowed_regions")
    _validate_canonical_strings(
        mandate.allowed_account_types,
        field="allowed_account_types",
    )
    if not isinstance(mandate.allowed_channels, list) or mandate.allowed_channels:
        _shape_error("allowed_channels")

    if private_page_authority is not None:
        try:
            assert_controlled_private_page_mandate_limits_v1(
                private_page_authority,
                allowed_regions=mandate.allowed_regions,
                allowed_account_types=mandate.allowed_account_types,
                allowed_channels=mandate.allowed_channels,
                daily_delivery_limit=mandate.daily_delivery_limit,
                total_budget=mandate.total_budget,
                max_followups=mandate.max_followups,
                allowed_claim_policy=mandate.allowed_claim_policy,
                allow_auto_create_experiment=mandate.allow_auto_create_experiment,
                allow_auto_promote=mandate.allow_auto_promote,
                max_active_experiments=mandate.max_active_experiments,
                max_active_programs=mandate.max_active_programs,
                experiment_budget_cap=mandate.experiment_budget_cap,
                program_budget_cap=mandate.program_budget_cap,
            )
        except ValueError:
            _shape_error("controlled_private_page")
    else:
        for field in _ZERO_LIMIT_FIELDS:
            value = getattr(mandate, field)
            if value != 0 and value != Decimal("0"):
                _shape_error(field)
        if mandate.allow_auto_create_experiment is not False:
            _shape_error("allow_auto_create_experiment")
        if mandate.allow_auto_promote is not False:
            _shape_error("allow_auto_promote")


def _validate_product_ids(value: Any) -> None:
    if not isinstance(value, list) or not 1 <= len(value) <= 50:
        _shape_error("allowed_product_ids")
    normalized: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            _shape_error("allowed_product_ids")
        try:
            canonical = str(uuid.UUID(item))
        except (AttributeError, TypeError, ValueError):
            _shape_error("allowed_product_ids")
        if item != canonical or canonical in normalized:
            _shape_error("allowed_product_ids")
        normalized.add(canonical)
    if value != sorted(value):
        _shape_error("allowed_product_ids")


def _validate_canonical_strings(value: Any, *, field: str) -> None:
    if not isinstance(value, list) or not value:
        _shape_error(field)
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item or item != item.strip() or item in seen:
            _shape_error(field)
        seen.add(item)
    if value != sorted(value):
        _shape_error(field)


def _shape_error(field: str) -> None:
    raise GrowthConflict(
        f"LIVE Shadow research Mandate 的 {field} 不符合只读安全边界。",
        code="live_shadow_research_mandate_shape_invalid",
    )


def _audit_authorization(
    *,
    organization: Organization,
    actor,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    request_id: str,
) -> None:
    AuditEvent.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor.pk),
        action="growth_mandate.live_shadow_research_authorized",
        entity_type="GrowthMandate",
        entity_id=mandate.id,
        before={"status": MandateStatus.DRAFT},
        after={
            "status": MandateStatus.ACTIVE,
            "runtime_binding_id": str(binding.id),
            "execution_profile": ExecutionProfile.LIVE_SHADOW,
            "customer_side_effects": False,
        },
        request_id=request_id,
    )
    AuditEvent.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.USER,
        actor_id=str(actor.pk),
        action="team_runtime_binding.live_shadow_research_provisioned",
        entity_type="TeamRuntimeBinding",
        entity_id=binding.id,
        before=None,
        after={
            "observed_state": RuntimeObservedState.PROVISIONED,
            "desired_state": RuntimeDesiredState.RUNNING,
            "temporal_started": False,
            "customer_side_effects": False,
        },
        request_id=request_id,
    )
