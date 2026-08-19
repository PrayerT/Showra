from __future__ import annotations

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from experiments.models import AutopilotCampaign, GrowthProgram, MarketExperiment
from journeys.models import DeliveryAttempt, PersonalizedPageVersion, ProspectJourney
from organizations.models import Membership, OrganizationRole
from portfolio.gateway import CatalogPortfolioGatewayError
from portfolio.live_operational_services import (
    LiveOperationalCatalogStale,
    LiveOperationalIdempotencyConflict,
    LiveOperationalInProgress,
    LiveOperationalIntegrityError,
    LiveOperationalMaterializationError,
    LiveOperationalPermissionDenied,
    LiveOperationalScopeError,
    _assert_research_only_mandate,
    materialize_live_operational_product_truth,
)
from portfolio.models import (
    LivePortfolioSnapshot,
    LiveProductPromotionAssessment,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
)
from team_runtime.models import (
    TeamRun,
)
from teams.live_research_team_services import authorize_and_start_live_research_team
from teams.live_shadow_services import (
    LIVE_RESEARCH_TEAM_SCOPE_V2,
    LIVE_SHADOW_RESEARCH_SCOPE,
    authorize_live_shadow_research,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from tests.test_live_readiness_materialization import _gateway, _operator

pytestmark = pytest.mark.django_db


def _live_graph(*, slug: str = "live-operational", agent_led: bool = False):
    organization, actor, link = _operator(slug)
    Membership.objects.filter(organization=organization, user=actor).update(
        role=OrganizationRole.ORG_ADMIN
    )
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=1,
        ready_numbers={1},
    )
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.READY,
        agent_roster_version="live-shadow-roster-v1",
    )
    now = timezone.now()
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.LIVE,
        portfolio_scope=(
            LIVE_RESEARCH_TEAM_SCOPE_V2 if agent_led else dict(LIVE_SHADOW_RESEARCH_SCOPE)
        ),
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
        allowed_claim_policy={"outbound_claims": False},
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
    mandate = provisioned.mandate
    binding = provisioned.runtime_binding
    return organization, actor, gateway, mandate, binding


def _materialize(*, organization, actor, gateway, mandate, binding, key="live-product-truth"):
    return async_to_sync(materialize_live_operational_product_truth)(
        organization=organization,
        actor=actor,
        mandate_id=mandate.id,
        runtime_binding_id=binding.id,
        idempotency_key=key,
        request_id=f"request-{key}",
        gateway=gateway,
    )


def _post_operational_api(
    *,
    client: APIClient,
    organization,
    mandate,
    binding,
    idempotency_key: str | None,
    payload_overrides: dict | None = None,
):
    payload = {
        "mandate_id": str(mandate.id),
        "runtime_binding_id": str(binding.id),
        **(payload_overrides or {}),
    }
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    if idempotency_key is not None:
        headers["HTTP_IDEMPOTENCY_KEY"] = idempotency_key
    return client.post(
        reverse("growth-live-operational-materializations"),
        payload,
        format="json",
        **headers,
    )


def test_materializes_fresh_standard_live_truth_with_zero_customer_side_effects() -> None:
    organization, actor, gateway, mandate, binding = _live_graph()

    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
    )

    assert result.created is True
    assert result.status_counts == {"READY": 1}
    assert result.product_count == result.full_snapshot_count == 1
    assert result.gate_result_count == 11
    assert result.customer_side_effects is False
    assert result.source_fetch_count == result.page_publish_count == result.delivery_count == 0

    team_run = TeamRun.objects.get(id=result.team_run_id)
    assert team_run.execution_mode == ExecutionMode.LIVE
    assert team_run.simulation is False
    assert team_run.mandate_id == mandate.id
    assert team_run.runtime_binding_id == binding.id
    assert team_run.status == "COMPLETED"
    assert team_run.usage["provider_calls"] == 0
    assert team_run.usage["customer_side_effects"] == 0
    assert team_run.usage["source_fetches"] == 0
    assert team_run.usage["page_publishes"] == 0
    assert team_run.usage["deliveries"] == 0

    portfolio = PortfolioSnapshot.objects.get(id=result.portfolio_snapshot_id)
    product = ProductSnapshot.objects.get(portfolio_snapshot=portfolio)
    assessment = ProductPromotionAssessment.objects.get(portfolio_snapshot=portfolio)
    assert product.catalog_product_id == assessment.catalog_product_id
    assert product.catalog_snapshot_id == assessment.catalog_snapshot_id
    assert product.content_hash == product.catalog_content_hash
    assert assessment.status == "READY"
    assert assessment.rule_bundle_version == "STRICT_V2"
    assert ProductPromotionGateResult.objects.filter(portfolio_snapshot=portfolio).count() == 11
    assert ProductMarketHypothesis.objects.filter(organization=organization).count() == 0

    audit = AuditEvent.objects.get(
        organization=organization,
        action="portfolio.live_operational_materialized",
        entity_id=team_run.id,
    )
    assert audit.after["provider_calls"] == 0
    assert audit.after["customer_side_effects"] == 0
    assert audit.after["source_fetches"] == 0
    assert audit.after["page_publishes"] == 0
    assert audit.after["deliveries"] == 0

    # The operational graph is freshly materialized; it is not a promoted LiveReadiness row.
    assert LivePortfolioSnapshot.objects.filter(organization=organization).count() == 0
    assert LiveProductPromotionAssessment.objects.filter(organization=organization).count() == 0
    assert MarketExperiment.objects.filter(organization=organization).count() == 0
    assert GrowthProgram.objects.filter(organization=organization).count() == 0
    assert AutopilotCampaign.objects.filter(organization=organization).count() == 0
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert PersonalizedPageVersion.objects.filter(organization=organization).count() == 0
    assert DeliveryAttempt.objects.filter(organization=organization).count() == 0


def test_agent_led_scope_materializes_with_bounded_public_source_fetch_authority() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(
        slug="live-operational-official-document",
        agent_led=True,
    )

    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="official-document-scope",
    )

    assert result.created is True
    assert mandate.portfolio_scope["source_fetch"] is True
    assert mandate.portfolio_scope["public_web_source_fetch"] == {
        "schema_version": "showra.growth.public-web-source-fetch-authority.v1",
        "enabled": True,
        "allowed_scheme": "https",
        "access_method": "PUBLIC_WEB",
        "max_source_fetches_per_study": 3,
        "max_source_fetches_total": 3,
        "requires_login": False,
        "allows_captcha_bypass": False,
        "persisted_personal_data": False,
        "provider_send_limit": 0,
        "customer_side_effect_limit": 0,
        "external_write_limit": 0,
    }
    assert result.source_fetch_count == 0
    assert result.page_publish_count == 0
    assert result.delivery_count == 0


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("extra", False),
        ("allowed_hosts", ["example.com"]),
        ("max_fetches_per_search", 7),
    ),
)
def test_operational_scope_rejects_official_document_authority_drift(
    field: str,
    value: object,
) -> None:
    _, _, _, mandate, _ = _live_graph(
        slug=f"live-operational-official-drift-{field.replace('_', '-')}",
        agent_led=True,
    )
    scope = {
        **mandate.portfolio_scope,
        "official_public_document_fetch": {
            **mandate.portfolio_scope["official_public_document_fetch"],
        },
    }
    if field == "extra":
        scope[field] = value
    else:
        scope["official_public_document_fetch"][field] = value
    mandate.portfolio_scope = scope

    with pytest.raises(LiveOperationalScopeError):
        _assert_research_only_mandate(mandate, checked_at=timezone.now())


def test_exact_replay_returns_existing_graph_without_catalog_calls() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-replay")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="same-key",
    )
    gateway.fetch_portfolio_page = pytest.fail  # type: ignore[method-assign]
    gateway.fetch_product_snapshot = pytest.fail  # type: ignore[method-assign]
    gateway.fetch_product_event_page = pytest.fail  # type: ignore[method-assign]

    replay = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="same-key",
    )

    assert replay.created is False
    assert replay.team_run_id == first.team_run_id
    assert replay.portfolio_snapshot_id == first.portfolio_snapshot_id
    assert TeamRun.objects.filter(organization=organization, execution_mode="LIVE").count() == 1


def test_same_idempotency_key_rejects_mandate_scope_drift() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-idem-conflict")
    _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="same-key",
    )
    GrowthMandate.objects.filter(id=mandate.id).update(allowed_regions=["CN-ZJ"])
    mandate.refresh_from_db()

    with pytest.raises(LiveOperationalIdempotencyConflict):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="same-key",
        )


def test_replay_recomputes_canonical_assessment_hash() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-replay-tamper")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="tamper-key",
    )
    ProductPromotionAssessment.objects.filter(id=first.assessment_ids[0]).update(
        content_hash="sha256:" + ("f" * 64)
    )

    with pytest.raises(LiveOperationalIntegrityError, match="assessment canonical hash"):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="tamper-key",
        )


def test_membership_revoked_during_second_event_drain_rolls_back_operational_graph() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-revoke-final")
    original_fetch = gateway.fetch_product_event_page
    poll_count = 0

    async def revoke_during_second_poll(*args, **kwargs):
        nonlocal poll_count
        poll_count += 1
        page = await original_fetch(*args, **kwargs)
        if poll_count == 2:
            await sync_to_async(
                Membership.objects.filter(
                    organization=organization,
                    user=actor,
                ).update
            )(is_active=False)
        return page

    gateway.fetch_product_event_page = revoke_during_second_poll  # type: ignore[method-assign]
    with pytest.raises(LiveOperationalPermissionDenied):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="revoked-mid-flight",
        )
    assert poll_count == 2
    assert TeamRun.objects.filter(organization=organization, execution_mode="LIVE").count() == 0
    assert PortfolioSnapshot.objects.filter(organization=organization).count() == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("allowed_channels", ["CORPORATE_EMAIL"]),
        ("daily_delivery_limit", 1),
        ("max_followups", 1),
        ("experiment_budget_cap", "1.00"),
        ("program_budget_cap", "1.00"),
        ("max_active_experiments", 1),
        ("max_active_programs", 1),
        ("allow_auto_create_experiment", True),
        ("allow_auto_promote", True),
    ],
)
def test_any_customer_or_budget_authority_fails_before_catalog_io(field: str, value) -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug=f"live-block-{field}")
    GrowthMandate.objects.filter(id=mandate.id).update(**{field: value})
    mandate.refresh_from_db()
    original_fetch = gateway.fetch_portfolio_page
    called = False

    async def observed_fetch(*args, **kwargs):
        nonlocal called
        called = True
        return await original_fetch(*args, **kwargs)

    gateway.fetch_portfolio_page = observed_fetch  # type: ignore[method-assign]
    with pytest.raises(LiveOperationalScopeError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key=f"blocked-{uuid4()}",
        )
    assert called is False
    assert TeamRun.objects.filter(organization=organization, execution_mode="LIVE").count() == 0
    assert PortfolioSnapshot.objects.filter(organization=organization).count() == 0


def test_research_budget_alone_does_not_breach_zero_side_effect_boundary() -> None:
    # total_budget 是研究+发送总预算；research-only mandate 允许携带研究预算
    # （覆盖真实搜索 API 成本，消耗被 study 预算封顶），零外发由 channels/
    # delivery/followups 与实验程序预算硬零保证（_assert_research_only_mandate
    # 不把 total_budget 计入零外发判定）。
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-research-budget")
    GrowthMandate.objects.filter(id=mandate.id).update(total_budget="100.00")
    mandate.refresh_from_db()
    original_fetch = gateway.fetch_portfolio_page
    called = False

    async def observed_fetch(*args, **kwargs):
        nonlocal called
        called = True
        return await original_fetch(*args, **kwargs)

    gateway.fetch_portfolio_page = observed_fetch  # type: ignore[method-assign]
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key=f"research-budget-{uuid4()}",
    )
    assert called is True
    assert result.customer_side_effects is False
    assert result.delivery_count == 0


def test_pre_mandate_identifiers_are_not_part_of_operational_service_contract() -> None:
    import inspect

    parameters = inspect.signature(materialize_live_operational_product_truth).parameters
    assert "readiness_run_id" not in parameters
    assert "live_portfolio_snapshot_id" not in parameters
    assert "live_assessment_id" not in parameters


def test_live_operational_api_materializes_and_replays_only_safe_summary() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-operational-api")
    client = APIClient()
    client.force_authenticate(actor)

    with patch(
        "portfolio.views.catalog_portfolio_gateway_from_settings",
        return_value=gateway,
    ):
        created = _post_operational_api(
            client=client,
            organization=organization,
            mandate=mandate,
            binding=binding,
            idempotency_key="live-operational-api",
        )
        call_count = len(gateway.calls)
        replay = _post_operational_api(
            client=client,
            organization=organization,
            mandate=mandate,
            binding=binding,
            idempotency_key="live-operational-api",
        )

    assert created.status_code == 201, created.data
    assert replay.status_code == 200, replay.data
    assert replay.data == created.data
    assert len(gateway.calls) == call_count
    assert set(created.data) == {
        "team_run_ref",
        "portfolio_snapshot_ref",
        "assessment_refs",
        "status_counts",
        "product_count",
        "full_snapshot_count",
        "gate_result_count",
        "customer_side_effects",
        "source_fetch_count",
        "page_publish_count",
        "delivery_count",
    }
    assert created.data["team_run_ref"].startswith("team-run:")
    assert created.data["portfolio_snapshot_ref"].startswith("portfolio-snapshot:")
    assert created.data["assessment_refs"] == [
        f"product-promotion-assessment:{assessment_id}"
        for assessment_id in ProductPromotionAssessment.objects.filter(
            organization=organization
        ).values_list("id", flat=True)
    ]
    assert created.data["status_counts"] == {"READY": 1}
    assert created.data["product_count"] == 1
    assert created.data["full_snapshot_count"] == 1
    assert created.data["gate_result_count"] == 11
    assert created.data["customer_side_effects"] is False
    assert created.data["source_fetch_count"] == 0
    assert created.data["page_publish_count"] == 0
    assert created.data["delivery_count"] == 0


def test_live_operational_api_allows_operator_and_rejects_viewer() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-operational-api-role")
    client = APIClient()
    client.force_authenticate(actor)
    membership = Membership.objects.get(organization=organization, user=actor)
    membership.role = OrganizationRole.OPERATOR
    membership.save(update_fields=["role", "updated_at"])

    with patch(
        "portfolio.views.catalog_portfolio_gateway_from_settings",
        return_value=gateway,
    ):
        allowed = _post_operational_api(
            client=client,
            organization=organization,
            mandate=mandate,
            binding=binding,
            idempotency_key="live-operational-operator",
        )
    assert allowed.status_code == 201, allowed.data

    membership.role = OrganizationRole.VIEWER
    membership.save(update_fields=["role", "updated_at"])
    denied = _post_operational_api(
        client=client,
        organization=organization,
        mandate=mandate,
        binding=binding,
        idempotency_key="live-operational-viewer",
    )
    assert denied.status_code == 403
    assert denied.data["code"] == "permission_denied"


def test_live_operational_api_requires_exact_body_key_and_organization_scope() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-operational-api-input")
    other_organization, other_actor, other_gateway, _other_mandate, _other_binding = _live_graph(
        slug="live-operational-api-foreign"
    )
    client = APIClient()
    client.force_authenticate(actor)

    missing_key = _post_operational_api(
        client=client,
        organization=organization,
        mandate=mandate,
        binding=binding,
        idempotency_key=None,
    )
    unknown_field = _post_operational_api(
        client=client,
        organization=organization,
        mandate=mandate,
        binding=binding,
        idempotency_key="live-operational-extra",
        payload_overrides={"product_ids": [str(uuid4())]},
    )

    client.force_authenticate(other_actor)
    with patch(
        "portfolio.views.catalog_portfolio_gateway_from_settings",
        return_value=other_gateway,
    ):
        foreign = _post_operational_api(
            client=client,
            organization=other_organization,
            mandate=mandate,
            binding=binding,
            idempotency_key="live-operational-foreign",
        )

    assert missing_key.status_code == 400
    assert missing_key.data["code"] == "idempotency_key_required"
    assert unknown_field.status_code == 400
    assert unknown_field.data["code"] == "validation_error"
    assert foreign.status_code == 409
    assert foreign.data["code"] == "live_operational_scope_invalid"
    assert len(gateway.calls) == 0


@pytest.mark.parametrize(
    ("service_error", "expected_status", "expected_code"),
    (
        (
            LiveOperationalIdempotencyConflict("conflict"),
            409,
            "live_operational_idempotency_conflict",
        ),
        (LiveOperationalInProgress("running"), 409, "live_operational_in_progress"),
        (
            LiveOperationalPermissionDenied("denied"),
            403,
            "live_operational_operator_required",
        ),
        (LiveOperationalScopeError("scope"), 409, "live_operational_scope_invalid"),
        (LiveOperationalCatalogStale("stale"), 409, "live_operational_catalog_stale"),
        (
            LiveOperationalIntegrityError("integrity"),
            503,
            "live_operational_integrity_error",
        ),
        (
            CatalogPortfolioGatewayError("gateway"),
            503,
            "catalog_portfolio_unavailable",
        ),
        (
            LiveOperationalMaterializationError("failed"),
            409,
            "live_operational_materialization_failed",
        ),
    ),
)
def test_live_operational_api_strictly_maps_service_errors(
    service_error: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    organization, actor, _gateway, mandate, binding = _live_graph(
        slug=f"live-map-{expected_status}-{uuid4().hex[:8]}"
    )
    client = APIClient()
    client.force_authenticate(actor)

    with patch(
        "portfolio.views._materialize_live_operational_with_configured_catalog_gateway",
        new=AsyncMock(side_effect=service_error),
    ):
        response = _post_operational_api(
            client=client,
            organization=organization,
            mandate=mandate,
            binding=binding,
            idempotency_key=f"map-{expected_code}",
        )

    assert response.status_code == expected_status
    assert response.data["code"] == expected_code
