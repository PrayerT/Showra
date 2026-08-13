from __future__ import annotations

from copy import deepcopy
from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from experiments.models import AutopilotCampaign, MarketExperiment
from growth_runtime.live_research_exact_search_contracts import (
    LiveResearchExactSearchPreparationLedgerEntryV1,
)
from growth_runtime.live_research_hypothesis_application import (
    LIVE_RESEARCH_HYPOTHESIS_APPLICATION_USAGE_KEY_V1,
    LiveResearchHypothesisApplicationError,
    apply_live_research_exact_preparation_to_hypothesis_v1,
)
from market_research.models import LiveShadowStudy, SearchRun
from market_research.services import issue_search_provider_admission
from organizations.models import Membership
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from team_runtime.models import ArtifactApplication, TeamRun
from tests.test_live_research_exact_search_django_persistence import (
    _ready_exact_search_graph,
    _search_request,
)
from tests.test_market_research_ledger import _binding as _provider_binding

pytestmark = pytest.mark.django_db(transaction=True)


def _prepared_graph(slug: str):
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        slug
    )
    binding = _provider_binding(organization, supports_fetch=False)
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"exact-hypothesis:{organization.id}",
        issuer_id="exact-hypothesis-focused-test",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=1_000_000,
    )
    async_to_sync(port.execute_search_stage)(
        _search_request(run_input, query_plan, risk_review, artifacts)
    )
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    record = run.usage["live_research_exact_search_preparations_v1"][0]
    entry = LiveResearchExactSearchPreparationLedgerEntryV1.model_validate(record["receipt"])
    actor = (
        Membership.objects.select_related("user")
        .get(
            organization=organization,
            is_active=True,
            role="ORG_ADMIN",
        )
        .user
    )
    return organization, actor, run, entry


def test_exact_preparation_applies_one_unscored_hypothesis_and_replays_without_side_effects(
    monkeypatch,
):
    organization, actor, run, entry = _prepared_graph("exact-hypothesis-application")
    # The shared exact-preparation fixture intentionally uses a generic
    # product.  This test isolates the new application boundary; the direct
    # buyer resolver has its own production-data and negative regressions.
    monkeypatch.setattr(
        "portfolio.live_hypothesis_services.direct_account_type_allowlist_for_product",
        lambda _product: frozenset({"液压设备 OEM"}),
    )

    first = apply_live_research_exact_preparation_to_hypothesis_v1(
        organization=organization,
        actor=actor,
        research_team_run_id=run.id,
        preparation_receipt_hash=entry.preparation_receipt_hash,
        request_id="exact-hypothesis-first",
    )
    second = apply_live_research_exact_preparation_to_hypothesis_v1(
        organization=organization,
        actor=actor,
        research_team_run_id=run.id,
        preparation_receipt_hash=entry.preparation_receipt_hash,
        request_id="exact-hypothesis-replay",
    )

    hypothesis = ProductMarketHypothesis.objects.get(id=first.hypothesis.id)
    assert first.hypothesis_created is True
    assert first.receipt_created is True
    assert second.hypothesis_created is False
    assert second.receipt_created is False
    assert second.receipt == first.receipt
    assert hypothesis.status == ProductMarketHypothesisStatus.SELECTED
    assert hypothesis.product_market_score == 0
    assert hypothesis.confidence == 0
    assert hypothesis.conversion_action == "形成公开企业研究候选，不进行触达"
    assert hypothesis.selection_rationale["score_effect"] == "RESEARCH_PRIORITY_ONLY"
    assert (
        ArtifactApplication.objects.filter(
            target_entity_type="ProductMarketHypothesis",
            target_entity_id=hypothesis.id,
        ).count()
        == 2
    )

    run.refresh_from_db()
    receipts = run.usage[LIVE_RESEARCH_HYPOTHESIS_APPLICATION_USAGE_KEY_V1]
    assert len(receipts) == 1
    assert receipts[0]["receipt_hash"] == first.receipt.receipt_hash
    assert first.receipt.provider_call_count == 0
    assert first.receipt.source_fetch_count == 0
    assert first.receipt.study_write_count == 0
    assert first.receipt.campaign_write_count == 0
    assert first.receipt.qualification_grant_count == 0
    assert first.receipt.journey_write_count == 0
    assert first.receipt.page_write_count == 0
    assert first.receipt.provider_send_count == 0
    assert first.receipt.customer_side_effect_count == 0
    assert not LiveShadowStudy.objects.filter(organization=organization).exists()
    assert not SearchRun.objects.filter(organization=organization).exists()
    assert not MarketExperiment.objects.filter(organization=organization).exists()
    assert not AutopilotCampaign.objects.filter(organization=organization).exists()


def test_tampered_preparation_fails_before_hypothesis_write():
    organization, actor, run, entry = _prepared_graph("exact-hypothesis-tamper")
    usage = deepcopy(run.usage)
    usage["live_research_exact_search_preparations_v1"][0]["request"]["hypothesis_proposal"][
        "value_proposition"
    ] = "tampered value"
    TeamRun.objects.filter(id=run.id).update(usage=usage)

    with pytest.raises(
        LiveResearchHypothesisApplicationError,
        match="LIVE_HYPOTHESIS_APPLICATION_PREPARATION_INVALID",
    ):
        apply_live_research_exact_preparation_to_hypothesis_v1(
            organization=organization,
            actor=actor,
            research_team_run_id=run.id,
            preparation_receipt_hash=entry.preparation_receipt_hash,
        )

    assert not ProductMarketHypothesis.objects.filter(organization=organization).exists()
    assert not ArtifactApplication.objects.filter(
        organization=organization,
        target_entity_type="ProductMarketHypothesis",
    ).exists()
