from __future__ import annotations

from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import connection

from audit.models import AuditEvent
from experiments.models import AutopilotCampaign, GrowthProgram, MarketExperiment
from journeys.models import DeliveryAttempt, PersonalizedPageVersion, ProspectJourney
from market_research.models import LiveShadowStudy, SearchProviderBinding
from market_research.services import MarketResearchConflict, _assert_mandate_hypothesis_scope
from organizations.models import Membership
from portfolio.contracts import (
    canonical_sha256,
    recompute_product_snapshot_content_hash,
    validate_catalog_portfolio_index,
    validate_catalog_product_snapshot,
)
from portfolio.live_hypothesis_services import (
    LIVE_RESEARCH_GATE_CODES,
    LIVE_RESEARCH_HYPOTHESIS_OPERATION,
    NO_OUTBOUND_CHANNEL,
    LiveHypothesisSelectionError,
    LiveResearchHypothesisSelectionV1,
    _content_document,
    _product_market_gates,
    select_live_research_hypothesis,
)
from portfolio.models import (
    CatalogPortfolioSyncState,
    PortfolioReadModel,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
)
from team_runtime.models import (
    IdempotencyRecord,
    RuntimeCommand,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
)
from teams.models import GrowthMandate
from tests.test_live_operational_materialization import _live_graph, _materialize
from tests.test_live_readiness_materialization import _index_product

pytestmark = pytest.mark.django_db


def _rewrite_gateway_as_pump_rotor(gateway) -> None:
    snapshot_id, snapshot = next(iter(gateway._product_snapshots.items()))
    document = snapshot.model_dump(mode="json")
    document.update(
        {
            "product_name": "粉末冶金液压泵转子",
            "model_number": "PM-BATCH-P-01",
            "category": "sintered-pump-rotors",
        }
    )
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    gateway._product_snapshots[snapshot_id] = validate_catalog_product_snapshot(document)

    page = gateway._portfolio_pages[None].model_dump(mode="json")
    page["products"] = [_index_product(document)]
    gateway._portfolio_pages[None] = validate_catalog_portfolio_index(page)


def _graph(*, slug: str = "live-hypothesis"):
    organization, actor, gateway, mandate, binding = _live_graph(slug=slug)
    _rewrite_gateway_as_pump_rotor(gateway)
    materialized = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key=f"materialize-{slug}",
    )
    team_run = TeamRun.objects.get(id=materialized.team_run_id)
    portfolio = PortfolioSnapshot.objects.get(id=materialized.portfolio_snapshot_id)
    product = ProductSnapshot.objects.get(portfolio_snapshot=portfolio)
    assessment = ProductPromotionAssessment.objects.get(portfolio_snapshot=portfolio)
    gate_by_id = {
        str(gate.id): gate
        for gate in ProductPromotionGateResult.objects.filter(portfolio_snapshot=portfolio)
    }
    gates = tuple(gate_by_id[str(gate_id)] for gate_id in assessment.gate_result_ids)
    selection = LiveResearchHypothesisSelectionV1(
        schema_version="1.0",
        team_id=str(team_run.team_id),
        mandate_id=str(mandate.id),
        mandate_version=mandate.version,
        runtime_binding_id=str(binding.id),
        runtime_activation_epoch=binding.activation_epoch,
        runtime_generation=binding.generation,
        team_run_id=str(team_run.id),
        portfolio_snapshot_id=str(portfolio.id),
        portfolio_snapshot_content_hash=portfolio.content_hash,
        product_snapshot_id=str(product.id),
        product_snapshot_content_hash=product.content_hash,
        product_promotion_assessment_id=str(assessment.id),
        product_promotion_assessment_content_hash=assessment.content_hash,
        assessment_gate_content_hashes=tuple(gate.content_hash for gate in gates),
        application_scenario="液压齿轮泵转子组件",
        downstream_industry="液压设备",
        target_account_type="液压设备 OEM",
        geographic_region="CN-JS",
        value_proposition="基于批准产品事实验证泵转子几何与稳定量产边界",
        conversion_action="形成公开企业研究候选，不进行触达",
        supporting_evidence=(
            f"catalog-product:{product.catalog_product_id}",
            f"growth-product-snapshot:{product.id}",
            f"product-promotion-assessment:{assessment.id}",
            f"growth-mandate:{mandate.id}:v{mandate.version}",
        ),
        assumptions=("目标行业可能存在相符应用",),
        unknowns=("具体企业需求尚未研究",),
        risks=("不得把研究优先级解释为采购概率或发送许可",),
        research_source_feasibility="PASS",
        product_market_score=82,
        score_version="live-research-score-v1",
        confidence=0.82,
    )
    return {
        "organization": organization,
        "actor": actor,
        "gateway": gateway,
        "mandate": mandate,
        "binding": binding,
        "team_run": team_run,
        "portfolio": portfolio,
        "product": product,
        "assessment": assessment,
        "gates": gates,
        "selection": selection,
    }


def _select(graph, *, selection=None, key="select-live-hypothesis:v1"):
    return select_live_research_hypothesis(
        organization=graph["organization"],
        actor=graph["actor"],
        selection=selection or graph["selection"],
        idempotency_key=key,
        request_id=f"request-{key}",
    )


def _replace(selection: LiveResearchHypothesisSelectionV1, **updates):
    document = selection.model_dump(mode="python")
    document.update(updates)
    return LiveResearchHypothesisSelectionV1.model_validate(document)


def _assert_reason(error, expected: str) -> None:
    assert error.value.reason_code == expected


def test_selects_one_canonical_research_only_hypothesis_without_side_effect_objects() -> None:
    graph = _graph()
    baseline = {
        "team_runs": TeamRun.objects.count(),
        "portfolios": PortfolioSnapshot.objects.count(),
        "products": ProductSnapshot.objects.count(),
        "assessments": ProductPromotionAssessment.objects.count(),
        "gates": ProductPromotionGateResult.objects.count(),
    }
    gateway_call_count = len(graph["gateway"].calls)

    result = _select(graph)

    hypothesis = result.hypothesis
    assert result.created is True
    assert result.customer_side_effects is False
    assert result.source_fetch_count == result.page_publish_count == result.delivery_count == 0
    assert hypothesis.status == ProductMarketHypothesisStatus.SELECTED
    assert hypothesis.execution_mode == "LIVE"
    assert hypothesis.simulation is False
    assert hypothesis.preferred_channel == NO_OUTBOUND_CHANNEL
    assert hypothesis.product_market_score == 82
    assert hypothesis.selection_rationale["delivery_authorization"] == "NONE"
    assert hypothesis.selection_rationale["score_effect"] == "RESEARCH_PRIORITY_ONLY"
    assert hypothesis.selection_rationale["customer_side_effects"] is False
    assert [gate["gate_code"] for gate in hypothesis.product_market_gates] == list(
        LIVE_RESEARCH_GATE_CODES
    )
    assert all(
        gate == {"gate_code": gate["gate_code"], "outcome": "PASS", "reason_codes": []}
        for gate in hypothesis.product_market_gates
    )
    expected_hash = canonical_sha256(
        _content_document(
            selection=graph["selection"],
            product=graph["product"],
            gates=_product_market_gates(),
        )
    )
    assert hypothesis.content_hash == expected_hash
    assert len(graph["gateway"].calls) == gateway_call_count

    assert TeamRun.objects.count() == baseline["team_runs"]
    assert PortfolioSnapshot.objects.count() == baseline["portfolios"]
    assert ProductSnapshot.objects.count() == baseline["products"]
    assert ProductPromotionAssessment.objects.count() == baseline["assessments"]
    assert ProductPromotionGateResult.objects.count() == baseline["gates"]
    assert RuntimeCommand.objects.count() == 0
    assert RuntimeOutboxMessage.objects.count() == 0
    assert LiveShadowStudy.objects.count() == 0
    assert SearchProviderBinding.objects.count() == 0
    assert MarketExperiment.objects.count() == 0
    assert GrowthProgram.objects.count() == 0
    assert AutopilotCampaign.objects.count() == 0
    assert ProspectJourney.objects.count() == 0
    assert PersonalizedPageVersion.objects.count() == 0
    assert DeliveryAttempt.objects.count() == 0
    assert (
        IdempotencyRecord.objects.filter(
            organization=graph["organization"],
            operation_type=LIVE_RESEARCH_HYPOTHESIS_OPERATION,
        ).count()
        == 1
    )
    audit = AuditEvent.objects.get(
        organization=graph["organization"],
        action="portfolio.live_research_hypothesis_selected",
    )
    assert audit.after["preferred_channel"] == NO_OUTBOUND_CHANNEL
    assert audit.after["delivery_authorization"] == "NONE"


def test_same_key_replays_exact_selection_without_duplicate_audit() -> None:
    graph = _graph(slug="live-hypothesis-replay")
    first = _select(graph)
    replay = _select(graph)

    assert first.created is True
    assert replay.created is False
    assert replay.hypothesis.id == first.hypothesis.id
    assert ProductMarketHypothesis.objects.filter(organization=graph["organization"]).count() == 1
    assert (
        AuditEvent.objects.filter(
            organization=graph["organization"],
            action="portfolio.live_research_hypothesis_selected",
        ).count()
        == 1
    )


def test_same_key_with_changed_content_and_second_key_selection_fail_closed() -> None:
    graph = _graph(slug="live-hypothesis-conflicts")
    _select(graph)
    changed = _replace(graph["selection"], value_proposition="另一条研究价值假设")

    with pytest.raises(LiveHypothesisSelectionError) as idempotency_error:
        _select(graph, selection=changed)
    _assert_reason(idempotency_error, "LIVE_HYPOTHESIS_IDEMPOTENCY_CONFLICT")

    with pytest.raises(LiveHypothesisSelectionError) as selection_error:
        _select(graph, key="select-live-hypothesis:second")
    _assert_reason(selection_error, "LIVE_HYPOTHESIS_SELECTION_CONFLICT")
    assert ProductMarketHypothesis.objects.count() == 1


@pytest.mark.parametrize(
    ("field", "fake_hash", "reason_code"),
    [
        (
            "portfolio_snapshot_content_hash",
            "sha256:" + ("1" * 64),
            "LIVE_HYPOTHESIS_PORTFOLIO_HASH_STALE",
        ),
        (
            "product_snapshot_content_hash",
            "sha256:" + ("2" * 64),
            "LIVE_HYPOTHESIS_PRODUCT_HASH_STALE",
        ),
        (
            "product_promotion_assessment_content_hash",
            "sha256:" + ("3" * 64),
            "LIVE_HYPOTHESIS_ASSESSMENT_HASH_STALE",
        ),
    ],
)
def test_dto_must_pin_current_portfolio_product_and_assessment_hashes(
    field,
    fake_hash,
    reason_code,
) -> None:
    graph = _graph(slug=f"live-hypothesis-hash-{field[:12]}")
    changed = _replace(graph["selection"], **{field: fake_hash})

    with pytest.raises(LiveHypothesisSelectionError) as error:
        _select(graph, selection=changed)

    _assert_reason(error, reason_code)
    assert ProductMarketHypothesis.objects.count() == 0


def test_exact_ordered_eleven_gate_hashes_and_all_pass_are_required() -> None:
    graph = _graph(slug="live-hypothesis-gates")
    hashes = list(graph["selection"].assessment_gate_content_hashes)
    hashes[0] = "sha256:" + ("4" * 64)
    changed = _replace(graph["selection"], assessment_gate_content_hashes=tuple(hashes))

    with pytest.raises(LiveHypothesisSelectionError) as hash_error:
        _select(graph, selection=changed)
    _assert_reason(hash_error, "LIVE_HYPOTHESIS_GATE_HASH_STALE")

    ProductPromotionGateResult.objects.filter(id=graph["gates"][0].id).update(outcome="UNKNOWN")
    with pytest.raises(LiveHypothesisSelectionError) as outcome_error:
        _select(graph, key="select-live-hypothesis:unknown-gate")
    assert outcome_error.value.reason_code in {
        "LIVE_HYPOTHESIS_LINEAGE_INVALID",
        "LIVE_HYPOTHESIS_GATE_HASH_STALE",
    }
    assert ProductMarketHypothesis.objects.count() == 0


def test_current_catalog_projection_hash_drift_fails_closed() -> None:
    graph = _graph(slug="live-hypothesis-current-catalog")
    PortfolioReadModel.objects.filter(
        organization=graph["organization"],
        catalog_product_id=graph["product"].catalog_product_id,
    ).update(content_hash="sha256:" + ("5" * 64))

    with pytest.raises(LiveHypothesisSelectionError) as error:
        _select(graph)

    _assert_reason(error, "LIVE_HYPOTHESIS_PRODUCT_HASH_STALE")
    assert ProductMarketHypothesis.objects.count() == 0


def test_unrelated_catalog_cursor_advance_does_not_rewrite_frozen_portfolio_hash() -> None:
    graph = _graph(slug="live-hypothesis-unrelated-cursor")
    state = CatalogPortfolioSyncState.objects.get(organization=graph["organization"])
    state.last_event_cursor += 1
    state.observed_high_water_cursor = state.last_event_cursor
    state.portfolio_cursor = "sha256:" + ("9" * 64)
    state.save(
        update_fields=[
            "last_event_cursor",
            "observed_high_water_cursor",
            "portfolio_cursor",
            "updated_at",
        ]
    )

    result = _select(graph)

    assert result.created is True
    assert result.hypothesis.portfolio_snapshot_id == graph["portfolio"].id
    assert result.hypothesis.product_snapshot_id == graph["product"].id


def test_exact_replay_uses_frozen_lineage_not_mutable_portfolio_projection() -> None:
    graph = _graph(slug="live-hypothesis-historical-replay")
    first = _select(graph)
    PortfolioReadModel.objects.filter(
        organization=graph["organization"],
        catalog_product_id=graph["product"].catalog_product_id,
    ).update(content_hash="sha256:" + ("8" * 64))

    replay = _select(graph)

    assert replay.created is False
    assert replay.hypothesis.id == first.hypothesis.id


def test_membership_row_is_selected_for_update_inside_outer_atomic_transaction(
    monkeypatch,
) -> None:
    graph = _graph(slug="live-hypothesis-membership-lock")
    manager = Membership.objects
    original_select_for_update = manager.select_for_update
    atomic_observations: list[bool] = []

    def observed_select_for_update(*args, **kwargs):
        atomic_observations.append(connection.in_atomic_block)
        return original_select_for_update(*args, **kwargs)

    monkeypatch.setattr(manager, "select_for_update", observed_select_for_update)

    result = _select(graph)

    assert result.created is True
    assert atomic_observations == [True]


@pytest.mark.parametrize(
    ("selection_updates", "mandate_updates", "reason_code"),
    [
        (
            {"target_account_type": "电动工具 OEM", "product_market_score": 100},
            {},
            "LIVE_HYPOTHESIS_NOT_DIRECT_ACCOUNT",
        ),
        (
            {},
            {"allowed_account_types": ["工业设备 OEM"]},
            "LIVE_HYPOTHESIS_ACCOUNT_OUTSIDE_MANDATE",
        ),
        (
            {"geographic_region": "CN-ZJ", "product_market_score": 100},
            {},
            "LIVE_HYPOTHESIS_REGION_OUTSIDE_MANDATE",
        ),
        (
            {"product_market_score": 100},
            {"blocked_regions": ["CN-JS"]},
            "LIVE_HYPOTHESIS_REGION_BLOCKED",
        ),
        (
            {"product_market_score": 100},
            {"blocked_industries": ["液压设备"]},
            "LIVE_HYPOTHESIS_INDUSTRY_BLOCKED",
        ),
    ],
)
def test_account_region_and_industry_gates_cannot_be_overridden_by_score(
    selection_updates,
    mandate_updates,
    reason_code,
) -> None:
    graph = _graph(slug=f"live-hypothesis-market-scope-{uuid4().hex[:8]}")
    if mandate_updates:
        GrowthMandate.objects.filter(id=graph["mandate"].id).update(**mandate_updates)
    selection = _replace(graph["selection"], **selection_updates)

    with pytest.raises(LiveHypothesisSelectionError) as error:
        _select(graph, selection=selection)

    _assert_reason(error, reason_code)
    assert ProductMarketHypothesis.objects.count() == 0


def test_mandate_binding_team_run_and_permission_are_revalidated() -> None:
    graph = _graph(slug="live-hypothesis-control-fences")
    GrowthMandate.objects.filter(id=graph["mandate"].id).update(
        allowed_channels=["CORPORATE_EMAIL"]
    )
    with pytest.raises(LiveHypothesisSelectionError) as mandate_error:
        _select(graph, key="select-live-hypothesis:mandate")
    _assert_reason(mandate_error, "LIVE_HYPOTHESIS_MANDATE_SCOPE_INVALID")

    GrowthMandate.objects.filter(id=graph["mandate"].id).update(allowed_channels=[])
    graph["binding"].observed_state = RuntimeObservedState.STOPPED
    graph["binding"].save(update_fields=["observed_state", "updated_at"])
    with pytest.raises(LiveHypothesisSelectionError) as binding_error:
        _select(graph, key="select-live-hypothesis:binding")
    _assert_reason(binding_error, "LIVE_HYPOTHESIS_RUNTIME_FENCE_INVALID")

    graph["binding"].observed_state = RuntimeObservedState.PROVISIONED
    graph["binding"].save(update_fields=["observed_state", "updated_at"])
    usage = dict(graph["team_run"].usage)
    usage["deliveries"] = 1
    TeamRun.objects.filter(id=graph["team_run"].id).update(usage=usage)
    with pytest.raises(LiveHypothesisSelectionError) as run_error:
        _select(graph, key="select-live-hypothesis:run")
    _assert_reason(run_error, "LIVE_HYPOTHESIS_TEAM_RUN_INVALID")

    TeamRun.objects.filter(id=graph["team_run"].id).update(usage=graph["team_run"].usage)
    outsider = get_user_model().objects.create_user(username="hypothesis-outsider")
    graph["actor"] = outsider
    with pytest.raises(LiveHypothesisSelectionError) as permission_error:
        _select(graph, key="select-live-hypothesis:permission")
    _assert_reason(permission_error, "LIVE_HYPOTHESIS_OPERATOR_REQUIRED")
    assert ProductMarketHypothesis.objects.count() == 0


def test_study_scope_accepts_only_non_outbound_sentinel_for_empty_channel_mandate() -> None:
    graph = _graph(slug="live-hypothesis-study-scope")
    hypothesis = _select(graph).hypothesis
    assert graph["mandate"].allowed_channels == []

    _assert_mandate_hypothesis_scope(
        mandate=graph["mandate"],
        hypothesis=hypothesis,
        product=graph["product"],
    )

    ProductMarketHypothesis.objects.filter(id=hypothesis.id).update(
        preferred_channel="CORPORATE_EMAIL"
    )
    hypothesis.refresh_from_db()
    with pytest.raises(MarketResearchConflict) as error:
        _assert_mandate_hypothesis_scope(
            mandate=graph["mandate"],
            hypothesis=hypothesis,
            product=graph["product"],
        )
    assert str(error.value) == "LIVE_SHADOW_CHANNEL_OUTSIDE_MANDATE"
    assert LiveShadowStudy.objects.count() == 0
    assert SearchProviderBinding.objects.count() == 0
