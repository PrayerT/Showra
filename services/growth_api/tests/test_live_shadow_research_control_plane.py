from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from audit.models import AuditEvent
from common.exceptions import GrowthConflict
from experiments.models import AutopilotCampaign, GrowthProgram, MarketExperiment
from journeys.models import DeliveryAttempt, PersonalizedPageVersion, ProspectJourney
from market_research.models import LiveShadowStudy
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from organizations.services import create_organization
from team_runtime.models import (
    ExecutionProfile,
    IdempotencyRecord,
    RuntimeCommand,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRuntimeBinding,
)
from teams import live_shadow_services
from teams.live_shadow_services import (
    LIVE_SHADOW_RESEARCH_SCOPE,
    authorize_live_shadow_research,
)
from teams.models import ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from teams.services import create_growth_mandate

pytestmark = pytest.mark.django_db


@pytest.fixture
def actor():
    return get_user_model().objects.create_user(
        username=f"live-shadow-owner-{uuid4()}@example.com",
        email="live-shadow-owner@example.com",
        password="test-password",
    )


def _organization(*, actor, slug: str):
    return create_organization(
        actor=actor,
        name=slug,
        slug=slug,
        organization_type=OrganizationType.SUPPLIER,
        request_id=f"create-{slug}",
    )


def _mandate(*, organization, actor, **overrides) -> GrowthMandate:
    values = {
        "execution_mode": ExecutionMode.LIVE,
        "portfolio_scope": dict(LIVE_SHADOW_RESEARCH_SCOPE),
        "allowed_product_ids": [str(uuid4())],
        "excluded_product_ids": [],
        "allowed_regions": ["CN-JS"],
        "blocked_regions": [],
        "blocked_industries": [],
        "allowed_account_types": ["POWDER_METALLURGY_PARTS_OEM"],
        "allowed_channels": [],
        "daily_delivery_limit": 0,
        "total_budget": "0.00",
        "budget_period": "LIVE_SHADOW_RESEARCH",
        "max_followups": 0,
        "allowed_claim_policy": {},
        "handoff_rules": {},
        "allow_auto_create_experiment": False,
        "allow_auto_promote": False,
        "max_active_experiments": 0,
        "max_active_programs": 0,
        "experiment_budget_cap": "0.00",
        "program_budget_cap": "0.00",
        "effective_from": timezone.now() - timedelta(minutes=1),
        "expires_at": timezone.now() + timedelta(days=1),
    }
    values.update(overrides)
    return create_growth_mandate(
        organization=organization,
        actor=actor,
        values=values,
    )


def _authorize(*, organization, mandate, actor, key="live-shadow-research:v1"):
    return authorize_live_shadow_research(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key=key,
        request_id="authorize-live-shadow-research",
    )


def _binding(*, mandate: GrowthMandate, observed_state: str) -> TeamRuntimeBinding:
    binding = TeamRuntimeBinding(
        organization=mandate.organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        team=mandate.company_growth_team,
        activation_epoch=1,
        scenario_version=None,
        scenario_content_hash="",
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-live-shadow-v1",
        task_queue="showra-growth-live-shadow-workflow-v1",
        workflow_id=f"test-live-shadow:{mandate.id}:{observed_state}",
        generation=1,
        desired_state=(
            RuntimeDesiredState.STOPPED
            if observed_state == RuntimeObservedState.STOPPED
            else RuntimeDesiredState.RUNNING
        ),
        observed_state=observed_state,
        last_domain_revision=1,
    )
    binding.full_clean()
    binding.save()
    return binding


def _assert_code(error, expected: str) -> None:
    assert error.value.get_codes() == expected


def test_authorization_activates_only_mandate_and_provisions_inert_live_shadow_binding(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-success")
    mandate = _mandate(organization=organization, actor=actor)

    result = _authorize(organization=organization, mandate=mandate, actor=actor)

    result.mandate.refresh_from_db()
    result.runtime_binding.refresh_from_db()
    team = mandate.company_growth_team
    team.refresh_from_db()
    assert result.created is True
    assert result.mandate.status == MandateStatus.ACTIVE
    assert result.mandate.activated_by_id == actor.id
    assert result.mandate.activated_at is not None
    assert result.runtime_binding.execution_mode == ExecutionMode.LIVE
    assert result.runtime_binding.execution_profile == ExecutionProfile.LIVE_SHADOW
    assert result.runtime_binding.simulation is False
    assert result.runtime_binding.scenario_id is None
    assert result.runtime_binding.scenario_version is None
    assert result.runtime_binding.observed_state == RuntimeObservedState.PROVISIONED
    assert result.runtime_binding.desired_state == RuntimeDesiredState.RUNNING
    assert result.runtime_binding.activation_epoch == 1
    assert result.runtime_binding.generation == 1
    assert result.runtime_binding.last_domain_revision == 1
    assert team.status == TeamStatus.ACTIVE
    assert team.active_runtime_binding_id == result.runtime_binding.id

    assert IdempotencyRecord.objects.filter(organization=organization).count() == 1
    assert (
        AuditEvent.objects.filter(
            organization=organization,
            action="growth_mandate.live_shadow_research_authorized",
        ).count()
        == 1
    )
    assert (
        AuditEvent.objects.filter(
            organization=organization,
            action="team_runtime_binding.live_shadow_research_provisioned",
        ).count()
        == 1
    )

    assert RuntimeCommand.objects.count() == 0
    assert RuntimeOutboxMessage.objects.count() == 0
    assert TeamRun.objects.count() == 0
    assert LiveShadowStudy.objects.count() == 0
    assert MarketExperiment.objects.count() == 0
    assert GrowthProgram.objects.count() == 0
    assert AutopilotCampaign.objects.count() == 0
    assert ProspectJourney.objects.count() == 0
    assert PersonalizedPageVersion.objects.count() == 0
    assert DeliveryAttempt.objects.count() == 0


def test_same_idempotency_key_replays_without_duplicate_side_effects(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-replay")
    mandate = _mandate(organization=organization, actor=actor)

    first = _authorize(organization=organization, mandate=mandate, actor=actor)
    replay = _authorize(organization=organization, mandate=mandate, actor=actor)

    assert first.created is True
    assert replay.created is False
    assert replay.mandate.id == first.mandate.id
    assert replay.runtime_binding.id == first.runtime_binding.id
    assert TeamRuntimeBinding.objects.filter(team=mandate.company_growth_team).count() == 1
    assert IdempotencyRecord.objects.filter(organization=organization).count() == 1
    assert (
        AuditEvent.objects.filter(
            organization=organization,
            action__in=[
                "growth_mandate.live_shadow_research_authorized",
                "team_runtime_binding.live_shadow_research_provisioned",
            ],
        ).count()
        == 2
    )


def test_authorization_rolls_back_mandate_binding_team_and_idempotency_together(
    actor,
    monkeypatch,
):
    organization = _organization(actor=actor, slug="live-shadow-research-atomic")
    mandate = _mandate(organization=organization, actor=actor)
    team = mandate.company_growth_team
    original_team_version = team.version

    def fail_audit(**_kwargs):
        raise RuntimeError("forced audit failure")

    monkeypatch.setattr(live_shadow_services, "_audit_authorization", fail_audit)
    with pytest.raises(RuntimeError, match="forced audit failure"):
        _authorize(organization=organization, mandate=mandate, actor=actor)

    mandate.refresh_from_db()
    team.refresh_from_db()
    assert mandate.status == MandateStatus.DRAFT
    assert mandate.activated_by_id is None
    assert mandate.activated_at is None
    assert team.status == TeamStatus.READY
    assert team.active_runtime_binding_id is None
    assert team.version == original_team_version
    assert TeamRuntimeBinding.objects.count() == 0
    assert IdempotencyRecord.objects.count() == 0


def test_reusing_key_for_another_mandate_fails_closed(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-key-reuse")
    first = _mandate(organization=organization, actor=actor)
    _authorize(organization=organization, mandate=first, actor=actor)
    second = _mandate(organization=organization, actor=actor)

    with pytest.raises(GrowthConflict) as error:
        _authorize(organization=organization, mandate=second, actor=actor)

    _assert_code(error, "idempotency_key_reused")
    assert TeamRuntimeBinding.objects.count() == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("allowed_product_ids", None),
        ("allowed_product_ids", []),
        ("allowed_product_ids", ["not-a-uuid"]),
        ("allowed_product_ids", [str(uuid4())] * 2),
        ("allowed_product_ids", [str(uuid4()) for _ in range(51)]),
        ("allowed_product_ids", [str(uuid4()).upper()]),
        (
            "allowed_product_ids",
            [
                "ffffffff-ffff-4fff-8fff-ffffffffffff",
                "00000000-0000-4000-8000-000000000001",
            ],
        ),
        ("allowed_regions", []),
        ("allowed_regions", ["CN-JS", "CN-JS"]),
        ("allowed_regions", [" CN-JS"]),
        ("allowed_regions", ["CN-ZJ", "CN-JS"]),
        ("allowed_account_types", []),
        ("allowed_account_types", ["OEM", "OEM"]),
        ("allowed_account_types", ["OEM "]),
        ("allowed_account_types", ["POWER_TOOL_OEM", "HYDRAULIC_EQUIPMENT_OEM"]),
        ("allowed_channels", ["CORPORATE_EMAIL"]),
        ("daily_delivery_limit", 1),
        ("max_followups", 1),
        # total_budget 是研究+发送总预算：research-only mandate 允许研究预算
        # （覆盖真实搜索 API 成本），零外发由发送维度硬零保证。
        ("experiment_budget_cap", Decimal("0.01")),
        ("program_budget_cap", Decimal("0.01")),
        ("max_active_experiments", 1),
        ("max_active_programs", 1),
        ("allow_auto_create_experiment", True),
        ("allow_auto_promote", True),
        ("portfolio_scope", {}),
        (
            "portfolio_scope",
            {**LIVE_SHADOW_RESEARCH_SCOPE, "source_fetch": True},
        ),
        (
            "portfolio_scope",
            {**LIVE_SHADOW_RESEARCH_SCOPE, "extra_permission": False},
        ),
    ],
)
def test_every_research_only_scope_or_budget_violation_fails_closed(actor, field, value):
    organization = _organization(
        actor=actor,
        slug=f"invalid-shape-{uuid4().hex[:12]}",
    )
    mandate = _mandate(organization=organization, actor=actor)
    GrowthMandate.objects.filter(pk=mandate.pk).update(**{field: value})

    with pytest.raises(GrowthConflict) as error:
        _authorize(organization=organization, mandate=mandate, actor=actor)

    _assert_code(error, "live_shadow_research_mandate_shape_invalid")
    mandate.refresh_from_db()
    assert mandate.status == MandateStatus.DRAFT
    assert TeamRuntimeBinding.objects.count() == 0
    assert IdempotencyRecord.objects.count() == 0


def test_research_budget_mandate_authorizes_with_zero_sending_capability(actor):
    """研究预算（total_budget > 0，覆盖真实搜索 API 成本）不授予任何发送能力。"""
    organization = _organization(
        actor=actor,
        slug=f"research-budget-{uuid4().hex[:12]}",
    )
    mandate = _mandate(
        organization=organization,
        actor=actor,
        total_budget="100.00",
    )

    result = _authorize(organization=organization, mandate=mandate, actor=actor)

    result.mandate.refresh_from_db()
    assert result.created is True
    assert result.mandate.status == MandateStatus.ACTIVE
    assert result.mandate.total_budget == Decimal("100.00")
    # 发送能力保持硬零：无渠道、无日限额、无跟进、无实验/程序预算
    assert result.mandate.allowed_channels == []
    assert result.mandate.daily_delivery_limit == 0
    assert result.mandate.max_followups == 0
    assert result.mandate.experiment_budget_cap == 0
    assert result.mandate.program_budget_cap == 0
    assert result.mandate.allow_auto_create_experiment is False
    assert result.mandate.allow_auto_promote is False
    assert (
        TeamRuntimeBinding.objects.filter(
            team=mandate.company_growth_team,
            execution_mode=ExecutionMode.LIVE,
        ).count()
        == 1
    )


@pytest.mark.parametrize(
    "status",
    [status for status in MandateStatus.values if status != MandateStatus.DRAFT],
)
def test_only_draft_mandates_can_be_authorized(actor, status):
    organization = _organization(actor=actor, slug=f"wrong-status-{status.lower()}")
    mandate = _mandate(organization=organization, actor=actor)
    GrowthMandate.objects.filter(pk=mandate.pk).update(status=status)

    with pytest.raises(GrowthConflict) as error:
        _authorize(organization=organization, mandate=mandate, actor=actor)

    _assert_code(error, "live_shadow_research_draft_required")
    assert TeamRuntimeBinding.objects.count() == 0


def test_non_live_mandate_fails_closed(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-wrong-mode")
    mandate = _mandate(organization=organization, actor=actor)
    GrowthMandate.objects.filter(pk=mandate.pk).update(execution_mode=ExecutionMode.DRY_RUN)

    with pytest.raises(GrowthConflict) as error:
        _authorize(organization=organization, mandate=mandate, actor=actor)

    _assert_code(error, "live_shadow_research_live_mode_required")
    assert TeamRuntimeBinding.objects.count() == 0


def test_future_and_expired_mandates_fail_closed(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-time-window")
    future = _mandate(
        organization=organization,
        actor=actor,
        effective_from=timezone.now() + timedelta(hours=1),
        expires_at=timezone.now() + timedelta(hours=2),
    )
    with pytest.raises(GrowthConflict) as future_error:
        _authorize(organization=organization, mandate=future, actor=actor, key="future:v1")
    _assert_code(future_error, "live_shadow_research_mandate_not_effective")

    expired = _mandate(
        organization=organization,
        actor=actor,
        effective_from=timezone.now() - timedelta(hours=2),
        expires_at=timezone.now() - timedelta(hours=1),
    )
    with pytest.raises(GrowthConflict) as expired_error:
        _authorize(organization=organization, mandate=expired, actor=actor, key="expired:v1")
    _assert_code(expired_error, "live_shadow_research_mandate_expired")
    assert TeamRuntimeBinding.objects.count() == 0


def test_stale_mandate_version_fails_closed(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-stale")
    stale = _mandate(organization=organization, actor=actor)
    latest = _mandate(organization=organization, actor=actor)
    assert latest.version == stale.version + 1

    with pytest.raises(GrowthConflict) as error:
        _authorize(organization=organization, mandate=stale, actor=actor)

    _assert_code(error, "live_shadow_research_latest_mandate_required")
    assert TeamRuntimeBinding.objects.count() == 0


@pytest.mark.parametrize(
    ("role", "is_active"),
    [
        (OrganizationRole.OPERATOR, True),
        (OrganizationRole.ORG_ADMIN, False),
    ],
)
def test_non_admin_or_inactive_membership_fails_closed(actor, role, is_active):
    organization = _organization(
        actor=actor,
        slug=f"live-shadow-research-permission-{role.lower()}-{is_active}",
    )
    mandate = _mandate(organization=organization, actor=actor)
    Membership.objects.filter(organization=organization, user=actor).update(
        role=role,
        is_active=is_active,
    )

    with pytest.raises(PermissionDenied) as error:
        _authorize(organization=organization, mandate=mandate, actor=actor)

    _assert_code(error, "live_shadow_research_admin_required")
    assert TeamRuntimeBinding.objects.count() == 0


def test_missing_authenticated_actor_fails_closed(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-no-actor")
    mandate = _mandate(organization=organization, actor=actor)

    with pytest.raises(PermissionDenied) as error:
        _authorize(organization=organization, mandate=mandate, actor=None)

    _assert_code(error, "live_shadow_research_admin_required")
    assert TeamRuntimeBinding.objects.count() == 0


def test_suspended_organization_fails_closed(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-suspended")
    mandate = _mandate(organization=organization, actor=actor)
    organization.status = OrganizationStatus.SUSPENDED
    organization.save(update_fields=["status", "updated_at"])

    with pytest.raises(GrowthConflict) as error:
        _authorize(organization=organization, mandate=mandate, actor=actor)

    _assert_code(error, "organization_inactive")
    assert TeamRuntimeBinding.objects.count() == 0


@pytest.mark.parametrize(
    "observed_state",
    [state for state in RuntimeObservedState.values if state != RuntimeObservedState.STOPPED],
)
def test_any_non_stopped_binding_fails_closed(actor, observed_state):
    organization = _organization(
        actor=actor,
        slug=f"live-shadow-research-open-{observed_state.lower()}",
    )
    mandate = _mandate(organization=organization, actor=actor)
    existing = _binding(mandate=mandate, observed_state=observed_state)

    with pytest.raises(GrowthConflict) as error:
        _authorize(organization=organization, mandate=mandate, actor=actor)

    _assert_code(error, "live_shadow_runtime_binding_open")
    mandate.refresh_from_db()
    assert mandate.status == MandateStatus.DRAFT
    assert TeamRuntimeBinding.objects.get() == existing
    assert IdempotencyRecord.objects.count() == 0


def test_stopped_binding_is_preserved_and_next_epoch_is_provisioned(actor):
    organization = _organization(actor=actor, slug="live-shadow-research-next-epoch")
    mandate = _mandate(organization=organization, actor=actor)
    stopped = _binding(mandate=mandate, observed_state=RuntimeObservedState.STOPPED)

    result = _authorize(organization=organization, mandate=mandate, actor=actor)

    stopped.refresh_from_db()
    assert stopped.observed_state == RuntimeObservedState.STOPPED
    assert result.runtime_binding.activation_epoch == 2
    assert TeamRuntimeBinding.objects.filter(team=mandate.company_growth_team).count() == 2


def _concurrent_authorize(*, barrier, organization_id, mandate_id, actor_id):
    close_old_connections()
    try:
        organization = Organization.objects.get(pk=organization_id)
        actor = get_user_model().objects.get(pk=actor_id)
        barrier.wait(timeout=10)
        return authorize_live_shadow_research(
            organization=organization,
            mandate_id=mandate_id,
            actor=actor,
            idempotency_key="live-shadow-research:concurrent:v1",
        )
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_same_key_concurrency_serializes_to_one_binding(actor):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock concurrency contract")
    organization = _organization(actor=actor, slug="live-shadow-research-concurrent")
    mandate = _mandate(organization=organization, actor=actor)
    barrier = Barrier(2)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(
                _concurrent_authorize,
                barrier=barrier,
                organization_id=organization.id,
                mandate_id=mandate.id,
                actor_id=actor.id,
            )
            for _ in range(2)
        ]
        results = [future.result(timeout=30) for future in futures]

    assert sorted(result.created for result in results) == [False, True]
    assert len({result.runtime_binding.id for result in results}) == 1
    assert TeamRuntimeBinding.objects.filter(team=mandate.company_growth_team).count() == 1
    assert IdempotencyRecord.objects.filter(organization=organization).count() == 1
