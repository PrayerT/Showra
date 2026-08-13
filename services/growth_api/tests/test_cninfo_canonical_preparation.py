from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from market_research.cninfo_canonical_preparation import (
    prepare_cninfo_canonical_search_study_v1,
)
from market_research.models import (
    LiveShadowStudy,
    SearchAttempt,
    SearchCandidateObservation,
    SearchPageReceipt,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
)
from team_runtime.models import RuntimeObservedState, TeamRuntimeBinding
from tests.test_cninfo_canonical_search_provider import _provider
from tests.test_live_hypothesis_services import _graph, _select

pytestmark = pytest.mark.django_db(transaction=True)


def test_preparation_accepts_only_selected_truth_and_performs_zero_provider_calls() -> None:
    graph = _graph(slug="cninfo-canonical-preparation")
    now = timezone.now()
    TeamRuntimeBinding.objects.filter(id=graph["binding"].id).update(
        observed_state=RuntimeObservedState.RUNNING,
        started_at=now,
    )
    graph["binding"].refresh_from_db()
    selected = _select(
        graph,
        key="select-cninfo-canonical-preparation:v1",
    ).hypothesis
    handoffs = []
    lookup, provider = _provider(
        issuer_name="江苏雷利电机股份有限公司",
        handoffs=handoffs,
    )

    refs = prepare_cninfo_canonical_search_study_v1(
        organization_id=graph["organization"].id,
        provider=provider,
        binding_version="cninfo-canonical-preparation-binding-v1",
        binding_admitted_at=now - timedelta(minutes=5),
        binding_expires_at=now + timedelta(days=2),
        admission_key="cninfo-canonical-preparation-admission-v1",
        admission_issuer_id="showra-live-research-policy-v1",
        admission_expires_at=now + timedelta(days=1),
        study_key="cninfo-canonical-preparation-study-v1",
        study_admitted_at=now,
        study_expires_at=now + timedelta(hours=1),
        scheduled_for=now,
        initial_query_strategy_hash="sha256:" + "7" * 64,
        product_snapshot_id=graph["product"].id,
        product_snapshot_hash=graph["product"].content_hash,
        product_promotion_assessment_id=graph["assessment"].id,
        product_promotion_assessment_hash=graph["assessment"].content_hash,
        product_market_hypothesis_id=selected.id,
        product_market_hypothesis_hash=selected.content_hash,
        mandate_id=graph["mandate"].id,
        mandate_version=graph["mandate"].version,
        runtime_binding_id=graph["binding"].id,
        runtime_activation_epoch=graph["binding"].activation_epoch,
        runtime_generation=graph["binding"].generation,
    )
    lookup.close()

    binding = SearchProviderBinding.objects.get(id=refs.provider_binding_id)
    admission = SearchProviderAdmission.objects.get(id=refs.provider_admission_id)
    study = LiveShadowStudy.objects.get(id=refs.study_id)
    assert binding.capability_hash == refs.provider_capabilities_hash
    assert binding.network_policy_hash == refs.network_policy_hash
    assert admission.operation_scope == "SEARCH_ONLY"
    assert admission.max_source_fetches == 0
    assert admission.max_cost_micros_per_request == 0
    assert study.product_market_hypothesis_id == selected.id
    assert study.product_market_hypothesis_hash == selected.content_hash
    assert study.budget_limit_micros == 0
    assert refs.provider_call_count == refs.source_fetch_count == 0
    assert refs.customer_side_effect_count == refs.external_write_count == 0
    assert handoffs == []
    assert SearchRun.objects.count() == 0
    assert SearchAttempt.objects.count() == 0
    assert SearchPageReceipt.objects.count() == 0
    assert SearchCandidateObservation.objects.count() == 0
