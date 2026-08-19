from __future__ import annotations

from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.auth import get_user_model
from django.db.models import QuerySet
from django.utils import timezone

from growth_runtime.live_research_official_document_authority import (
    build_live_research_controlled_private_page_scope_v1,
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.live_research_product_truth_activities import (
    DjangoCatalogLiveResearchProductTruthPortV1,
    LiveResearchProductTruthBoundaryError,
)
from growth_runtime.live_research_product_truth_contracts import (
    LiveResearchProductTruthRunInputV1,
)
from growth_runtime.live_research_team_django_port import (
    LiveResearchTeamPersistenceConflict,
)
from growth_runtime.live_research_team_production import (
    build_django_live_research_team_port_v2,
)
from growth_runtime.live_research_team_projection import (
    _portfolio_candidates,
    build_live_research_agent_input_projection_service_v2,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from organizations.models import Membership, OrganizationRole
from portfolio.live_operational_services import (
    LiveOperationalScopeError,
    materialize_live_operational_product_truth,
)
from portfolio.models import CatalogOrganizationLink
from portfolio.services import poll_catalog_product_events, reconcile_catalog_portfolio
from team_runtime.models import (
    IdempotencyRecord,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from teams.live_research_team_services import (
    authorize_and_start_live_research_team,
    build_live_research_team_run_input,
)
from teams.live_shadow_services import (
    LIVE_RESEARCH_TEAM_SCOPE_V2,
    LIVE_SHADOW_RESEARCH_SCOPE,
    authorize_live_shadow_research,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)
from tests.test_live_operational_materialization import _live_graph
from tests.test_live_readiness_materialization import _gateway, _operator

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]


def _prepare_control_plane_projection(*, organization, gateway) -> None:
    """Model the owner-backed Celery sync that precedes ProductTruth Worker reads."""

    link = CatalogOrganizationLink.objects.get(organization=organization)
    async_to_sync(reconcile_catalog_portfolio)(
        catalog_organization_link=link,
        gateway=gateway,
    )
    async_to_sync(poll_catalog_product_events)(
        catalog_organization_link=link,
        gateway=gateway,
        project_team_wake=False,
    )
    gateway.calls.clear()


def _run_input(*, organization, mandate, binding, run_id=None, operator=None):
    try:
        official_authority, cycle_authority = resolve_live_research_official_authorities_v1(
            mandate.portfolio_scope
        )
    except ValueError:
        official_authority = None
        cycle_authority = None
    return LiveResearchProductTruthRunInputV1(
        organization_id=f"organization:{organization.id}",
        team_id=f"company-growth-team:{mandate.company_growth_team_id}",
        runtime_binding_id=f"runtime-binding:{binding.id}",
        requesting_team_run_ref=f"team-run:{run_id or uuid4()}",
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        mandate_ref=f"growth-mandate:{mandate.id}:v{mandate.version}",
        mandate_version=mandate.version,
        mandate_content_hash=mandate_content_hash(mandate),
        official_public_document_fetch_authority=official_authority,
        official_public_document_fetch_authority_hash=(
            official_authority.content_hash if official_authority else None
        ),
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_hash=(
            cycle_authority.content_hash if cycle_authority else None
        ),
        authorized_operator_ref=f"user:{operator.id}" if operator else None,
    )


def _live_graph_with_ready_count(
    *,
    slug: str,
    ready: bool,
    agent_led: bool = False,
    controlled_private_page: bool = False,
):
    organization, actor, link = _operator(slug)
    Membership.objects.filter(organization=organization, user=actor).update(
        role=OrganizationRole.ORG_ADMIN
    )
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1} if ready else set(),
    )
    _prepare_control_plane_projection(organization=organization, gateway=gateway)
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.READY,
        agent_roster_version="live-shadow-roster-v1",
    )
    now = timezone.now()
    portfolio_scope = (
        build_live_research_controlled_private_page_scope_v1(
            allowed_regions=("CN-JS",),
            allowed_account_types=("液压设备 OEM",),
        )
        if controlled_private_page
        else (LIVE_RESEARCH_TEAM_SCOPE_V2 if agent_led else dict(LIVE_SHADOW_RESEARCH_SCOPE))
    )
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.LIVE,
        portfolio_scope=portfolio_scope,
        allowed_product_ids=sorted(product_ids),
        excluded_product_ids=[],
        allowed_regions=["CN-JS"],
        blocked_regions=[],
        blocked_industries=[],
        allowed_account_types=["液压设备 OEM"],
        allowed_channels=[],
        daily_delivery_limit=0,
        total_budget="0.00",
        budget_period="RESEARCH_ONLY",
        max_followups=0,
        allowed_claim_policy=(
            {"approved_claims_only": True}
            if controlled_private_page
            else {"outbound_claims": False}
        ),
        handoff_rules={"customer_contact": "BLOCK"},
        allow_auto_create_experiment=False,
        allow_auto_promote=False,
        max_active_experiments=0,
        max_active_programs=0,
        experiment_budget_cap="0.00",
        program_budget_cap="0.00",
        effective_from=now,
        expires_at=now + timezone.timedelta(days=7),
        status=MandateStatus.DRAFT,
    )
    provisioned = (
        authorize_and_start_live_research_team(
            organization=organization,
            mandate_id=mandate.id,
            actor=actor,
            idempotency_key=f"authorize-{uuid4()}",
            request_id=f"authorize-{slug}",
        )
        if agent_led
        else authorize_live_shadow_research(
            organization=organization,
            mandate_id=mandate.id,
            actor=actor,
            idempotency_key=f"authorize-{uuid4()}",
            request_id=f"authorize-{slug}",
        )
    )
    return (
        organization,
        actor,
        gateway,
        provisioned.mandate,
        provisioned.runtime_binding,
    )


async def test_production_port_materializes_replays_closes_and_returns_ref_only_receipt() -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph,
        thread_sensitive=True,
    )(slug="product-truth-port-ready")
    closed = 0

    async def close_gateway() -> None:
        nonlocal closed
        closed += 1

    gateway.aclose = close_gateway
    await sync_to_async(_prepare_control_plane_projection, thread_sensitive=True)(
        organization=organization,
        gateway=gateway,
    )
    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway)
    run_input = _run_input(
        organization=organization,
        mandate=mandate,
        binding=binding,
    )

    first = await port.materialize(run_input)
    call_count = len(gateway.calls)
    replay = await port.materialize(run_input)

    assert replay == first
    assert first.portfolio_admitted is True
    assert first.ready_product_count == 1
    assert first.catalog_product_count == 1
    assert first.status_counts.ready == 1
    assert first.catalog_calls.total == call_count
    assert first.catalog_calls.fetch_portfolio_page == 0
    assert first.catalog_calls.fetch_product_event_page == 0
    assert len(gateway.calls) == call_count
    assert closed == 2
    assert first.customer_side_effect_count == 0
    assert first.search_provider_call_count == 0
    assert first.source_fetch_count == 0
    assert first.page_publish_count == 0
    assert first.provider_send_count == 0
    assert first.external_write_count == 0
    candidates = await sync_to_async(_portfolio_candidates, thread_sensitive=True)(
        mandate,
        runtime_binding_id=binding.id,
        receipt=first,
    )
    assert len(candidates) == 1
    assert candidates[0].catalog_product_ref.endswith(str(mandate.allowed_product_ids[0]))


async def test_product_truth_worker_locks_only_writable_runtime_rows(monkeypatch) -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph_with_ready_count,
        thread_sensitive=True,
    )(slug="product-truth-runtime-locks", ready=True)
    locked_models: list[type] = []
    original_select_for_update = QuerySet.select_for_update

    def observe_select_for_update(queryset, *args, **kwargs):
        locked_models.append(queryset.model)
        return original_select_for_update(queryset, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", observe_select_for_update)
    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway)

    await port.materialize(
        _run_input(
            organization=organization,
            mandate=mandate,
            binding=binding,
        )
    )

    assert locked_models
    assert set(locked_models) == {TeamRuntimeBinding, IdempotencyRecord}


async def test_binding_or_mandate_tamper_fails_before_catalog_gateway_construction() -> None:
    organization, actor, _gateway_instance, mandate, binding = await sync_to_async(
        _live_graph,
        thread_sensitive=True,
    )(slug="product-truth-port-tamper")
    factory_calls = 0

    def forbidden_gateway_factory():
        nonlocal factory_calls
        factory_calls += 1
        raise AssertionError("Catalog gateway must not be constructed")

    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=forbidden_gateway_factory)
    run_input = _run_input(
        organization=organization,
        mandate=mandate,
        binding=binding,
    )
    drifted_binding = run_input.model_copy(
        update={"binding_generation": run_input.binding_generation + 1}
    )
    with pytest.raises(
        LiveResearchProductTruthBoundaryError,
        match="no longer match the frozen input",
    ):
        await port.materialize(drifted_binding)

    drifted_mandate = run_input.model_copy(update={"mandate_content_hash": "f" * 64})
    with pytest.raises(
        LiveResearchProductTruthBoundaryError,
        match="no longer match the frozen input",
    ):
        await port.materialize(drifted_mandate)

    assert factory_calls == 0


async def test_explicit_operator_requires_an_independent_active_membership() -> None:
    organization, _actor, _gateway_instance, mandate, binding = await sync_to_async(
        _live_graph,
        thread_sensitive=True,
    )(slug="product-truth-port-operator")
    outsider = await sync_to_async(
        get_user_model().objects.create_user,
        thread_sensitive=True,
    )(
        username=f"product-truth-outsider-{uuid4()}",
        password="test-only-password",
    )
    factory_calls = 0

    def forbidden_gateway_factory():
        nonlocal factory_calls
        factory_calls += 1
        raise AssertionError("Catalog gateway must not be constructed")

    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=forbidden_gateway_factory)
    with pytest.raises(
        LiveResearchProductTruthBoundaryError,
        match="not an active Admin or Operator",
    ):
        await port.materialize(
            _run_input(
                organization=organization,
                mandate=mandate,
                binding=binding,
                operator=outsider,
            )
        )
    assert factory_calls == 0


async def test_zero_ready_materialization_returns_a_blocking_receipt() -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph_with_ready_count,
        thread_sensitive=True,
    )(slug="product-truth-port-zero-ready", ready=False)
    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway)
    receipt = await port.materialize(
        _run_input(
            organization=organization,
            mandate=mandate,
            binding=binding,
        )
    )

    assert receipt.portfolio_admitted is False
    assert receipt.ready_product_count == 0
    assert receipt.status_counts.not_ready == 1
    assert receipt.excluded_counts.not_ready == 1
    assert receipt.reason_codes == ("LIVE_PRODUCT_TRUTH_ZERO_READY",)
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_READY_PRODUCT_SET_INVALID",
    ):
        await sync_to_async(_portfolio_candidates, thread_sensitive=True)(
            mandate,
            runtime_binding_id=binding.id,
            receipt=receipt,
        )


async def test_agent_led_supervisor_binding_can_materialize_before_portfolio_agent() -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph_with_ready_count,
        thread_sensitive=True,
    )(slug="product-truth-agent-led-binding", ready=True, agent_led=True)
    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway)
    requesting_team_run_id = uuid4()

    receipt = await port.materialize(
        _run_input(
            organization=organization,
            mandate=mandate,
            binding=binding,
            run_id=requesting_team_run_id,
        )
    )

    assert receipt.portfolio_admitted is True
    assert receipt.runtime_binding_id == f"runtime-binding:{binding.id}"
    assert receipt.official_public_document_fetch_authority is not None
    assert receipt.official_public_document_fetch_authority_hash == (
        receipt.official_public_document_fetch_authority.content_hash
    )
    assert binding.task_queue == "showra-growth-live-research-supervisor-v1"

    def prepare_team_run():
        binding.observed_state = RuntimeObservedState.STARTING
        binding.save(update_fields=["observed_state", "updated_at"])
        base = build_live_research_team_run_input(
            mandate=mandate,
            runtime_binding=binding,
            team_run_id=requesting_team_run_id,
        )
        return base.model_validate(
            {
                **base.model_dump(mode="json"),
                "product_truth_receipt": receipt.model_dump(mode="json"),
            }
        )

    research_run_input = await sync_to_async(prepare_team_run, thread_sensitive=True)()
    research_port = build_django_live_research_team_port_v2(
        agent_input_projection_service=(build_live_research_agent_input_projection_service_v2())
    )
    admission = await research_port.admit_run(research_run_input)

    assert admission.admitted is True
    assert admission.reason_codes == ("AGENT_LED_LIVE_RESEARCH_SCOPE_ADMITTED",)


async def test_product_truth_port_allows_narrow_agent_led_degraded_recovery() -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph_with_ready_count,
        thread_sensitive=True,
    )(slug="product-truth-agent-led-degraded", ready=True, agent_led=True)

    def mark_degraded_recovery_window() -> None:
        binding.observed_state = RuntimeObservedState.DEGRADED
        binding.save(update_fields=["observed_state", "updated_at"])
        team = binding.team
        team.refresh_from_db()
        team.status = TeamStatus.DEGRADED
        team.save(update_fields=["status", "updated_at"])

    await sync_to_async(mark_degraded_recovery_window, thread_sensitive=True)()
    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway)

    receipt = await port.materialize(
        _run_input(
            organization=organization,
            mandate=mandate,
            binding=binding,
        )
    )

    assert receipt.portfolio_admitted is True
    assert receipt.ready_product_count == 1
    assert binding.observed_state == RuntimeObservedState.DEGRADED


async def test_generic_materialization_rejects_agent_led_degraded_binding() -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph_with_ready_count,
        thread_sensitive=True,
    )(slug="generic-product-truth-degraded", ready=True, agent_led=True)

    def mark_degraded() -> None:
        binding.observed_state = RuntimeObservedState.DEGRADED
        binding.save(update_fields=["observed_state", "updated_at"])

    await sync_to_async(mark_degraded, thread_sensitive=True)()
    with pytest.raises(LiveOperationalScopeError):
        await materialize_live_operational_product_truth(
            organization=organization,
            actor=actor,
            mandate_id=mandate.id,
            runtime_binding_id=binding.id,
            idempotency_key=f"generic-degraded-{uuid4()}",
            request_id="generic-degraded-must-fail",
            gateway=gateway,
            refresh_catalog_projection=False,
        )
    assert gateway.calls == []


@pytest.mark.parametrize(
    "invalid_fence",
    ("LEGACY_QUEUE", "LEGACY_ROSTER", "TEAM_PAUSED", "DESIRED_PAUSED"),
)
async def test_product_truth_degraded_recovery_rejects_any_non_agent_led_fence(
    invalid_fence: str,
) -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph_with_ready_count,
        thread_sensitive=True,
    )(
        slug=f"product-truth-degraded-{invalid_fence.lower().replace('_', '-')}",
        ready=True,
        agent_led=True,
    )

    def break_recovery_fence() -> None:
        binding.observed_state = RuntimeObservedState.DEGRADED
        update_fields = ["observed_state", "updated_at"]
        team = binding.team
        if invalid_fence == "LEGACY_QUEUE":
            binding.task_queue = "showra-growth-live-shadow-workflow-v1"
            update_fields.append("task_queue")
        elif invalid_fence == "LEGACY_ROSTER":
            team.agent_roster_version = "company-growth-roster-v1"
            team.save(update_fields=["agent_roster_version", "updated_at"])
        elif invalid_fence == "TEAM_PAUSED":
            team.status = TeamStatus.PAUSED
            team.save(update_fields=["status", "updated_at"])
        else:
            binding.desired_state = RuntimeDesiredState.PAUSED
            update_fields.append("desired_state")
        binding.save(update_fields=update_fields)

    await sync_to_async(break_recovery_fence, thread_sensitive=True)()
    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway)

    with pytest.raises(LiveOperationalScopeError):
        await port.materialize(
            _run_input(
                organization=organization,
                mandate=mandate,
                binding=binding,
            )
        )
    assert gateway.calls == []


async def test_product_truth_rejects_mandate_authority_drift_before_catalog_io() -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph_with_ready_count,
        thread_sensitive=True,
    )(slug="product-truth-official-authority-drift", ready=True, agent_led=True)
    frozen_input = _run_input(
        organization=organization,
        mandate=mandate,
        binding=binding,
    )

    def drift_scope_and_rebind_mandate_hash():
        scope = {
            **mandate.portfolio_scope,
            "official_public_document_fetch": {
                **mandate.portfolio_scope["official_public_document_fetch"],
                "max_fetches_per_search": 4,
            },
        }
        mandate.portfolio_scope = scope
        mandate.save(update_fields=["portfolio_scope", "updated_at"])
        return frozen_input.model_copy(
            update={"mandate_content_hash": mandate_content_hash(mandate)}
        )

    forged_input = await sync_to_async(
        drift_scope_and_rebind_mandate_hash,
        thread_sensitive=True,
    )()
    factory_calls = 0

    def forbidden_gateway_factory():
        nonlocal factory_calls
        factory_calls += 1
        return gateway

    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=forbidden_gateway_factory)
    with pytest.raises(
        LiveResearchProductTruthBoundaryError,
        match="changed after Team authorization",
    ):
        await port.materialize(forged_input)
    assert factory_calls == 0


async def test_old_materialization_is_rejected_after_a_newer_same_scope_materialization() -> None:
    organization, actor, gateway, mandate, binding = await sync_to_async(
        _live_graph,
        thread_sensitive=True,
    )(slug="product-truth-port-latest")
    port = DjangoCatalogLiveResearchProductTruthPortV1(gateway_factory=lambda: gateway)
    await sync_to_async(_prepare_control_plane_projection, thread_sensitive=True)(
        organization=organization,
        gateway=gateway,
    )
    first_input = _run_input(
        organization=organization,
        mandate=mandate,
        binding=binding,
    )
    second_input = _run_input(
        organization=organization,
        mandate=mandate,
        binding=binding,
    )
    first = await port.materialize(first_input)
    second = await port.materialize(second_input)

    assert first.materialization_team_run_ref != second.materialization_team_run_ref
    with pytest.raises(
        LiveResearchProductTruthBoundaryError,
        match="latest materialization",
    ):
        await port.materialize(first_input)
