from __future__ import annotations

from datetime import UTC, datetime

import pytest
from django.utils import timezone

from growth_runtime import tasks as runtime_tasks
from growth_runtime.downstream_target_discovery import discover_downstream_targets_v1
from market_research.b2b_directory_discovery import B2bDirectoryDiscoveryProvider
from market_research.b2b_directory_discovery_ledger import (
    build_b2b_directory_binding_from_provider,
)
from market_research.models import DownstreamTargetDispatchIntent, SearchCandidateObservation
from providers.contracts import canonical_sha256
from tests.test_account_discovery_v2_ledger import _wait_for_quota_window_headroom
from tests.test_market_research_ledger import _organization, _search_graph, _study

pytestmark = pytest.mark.django_db

_SEARCH_HTML = (
    '<a href="https://qiye.gongchang.com/jinanyy/">济南元懿液压设备有限公司</a>'
    '<a href="https://qiye.gongchang.com/powder/">苏州示例粉末冶金有限公司</a>'
)


def _b2b_provider(html: str) -> B2bDirectoryDiscoveryProvider:
    return B2bDirectoryDiscoveryProvider(
        source_ref_hmac_key="s" * 32,
        response_receipt_hmac_key="r" * 32,
        response_receipt_key_id="b2b-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash="sha256:" + "a" * 64,
        regions=("CN",),
        languages=("zh-CN",),
        fetch_html=lambda url: html,
    )


def test_discover_parses_candidates_and_enqueues_intents():
    org, _run, cand, _evidence, _entity, _now = _search_graph("discover-batch")
    enqueued = []
    observed_candidates = []

    def candidate_factory(candidate):
        observed_candidates.append(candidate.company_name)
        return str(cand.id)

    def enqueue(intent_id):
        enqueued.append(intent_id)

    intents = discover_downstream_targets_v1(
        "齿轮泵",
        organization_id=str(org.id),
        candidate_factory=candidate_factory,
        enqueue=enqueue,
        search_html=_SEARCH_HTML,
        now=datetime.now(UTC),
    )

    # 同行粉末冶金厂被过滤，只剩 1 个下游候选。
    assert observed_candidates == ["济南元懿液压设备有限公司"]
    assert len(intents) == 1
    assert len(enqueued) == 1
    assert DownstreamTargetDispatchIntent.objects.count() == 1
    assert intents[0].workflow_id == f"downstream-target:{org.id}:{cand.id}"


def test_discover_task_fail_closed_when_disabled(settings):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = False
    with pytest.raises(RuntimeError, match="DOWNSTREAM_TARGET_DISABLED"):
        runtime_tasks.discover_downstream_targets_task("齿轮泵", "org-1")


@pytest.mark.django_db(transaction=True)
def test_discover_task_uses_default_candidate_factory(settings, monkeypatch):
    """空 GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY 时回落到 B2B canonical factory。"""
    import market_research.b2b_directory_discovery_ledger as ledger
    from growth_runtime import downstream_target_discovery

    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    settings.GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY = ""

    monkeypatch.setattr(ledger, "_database_clock_now", lambda: timezone.now())
    monkeypatch.setattr(ledger, "_provider_from_env", lambda: _b2b_provider(_SEARCH_HTML))
    monkeypatch.setattr(
        downstream_target_discovery, "fetch_rendered_html", lambda url: _SEARCH_HTML
    )
    enqueued = []
    monkeypatch.setattr(
        runtime_tasks.dispatch_downstream_target_task,
        "delay",
        lambda intent_id: enqueued.append(intent_id),
    )

    _wait_for_quota_window_headroom(minimum_seconds=20.0)
    organization = _organization("b2b-task-default-factory")
    build_b2b_directory_binding_from_provider(organization, _b2b_provider(_SEARCH_HTML))
    now = timezone.now()
    study, _scheduled_for = _study(organization, now=now)
    study.__class__.objects.filter(id=study.id).update(
        initial_query_strategy_hash=canonical_sha256(
            {"schema_version": "b2b-directory-discovery-strategy-v1"}
        )
    )
    study.refresh_from_db()

    result = runtime_tasks.discover_downstream_targets_task(
        "齿轮泵", str(organization.id)
    )

    assert result["candidate_count"] == 1
    assert result["enqueued_count"] == 1
    assert len(enqueued) == 1
    assert SearchCandidateObservation.objects.filter(organization=organization).count() == 1
