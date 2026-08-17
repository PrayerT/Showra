from __future__ import annotations

from datetime import UTC, datetime

import pytest

from growth_runtime import tasks as runtime_tasks
from growth_runtime.downstream_target_discovery import discover_downstream_targets_v1
from market_research.models import DownstreamTargetDispatchIntent
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db

_SEARCH_HTML = (
    '<a href="https://qiye.gongchang.com/jinanyy/">济南元懿液压设备有限公司</a>'
    '<a href="https://qiye.gongchang.com/powder/">苏州示例粉末冶金有限公司</a>'
)


class _FakeProvider:
    def __init__(self, html):
        self.html = html

    def fetch_search(self, search_term, *, now=None):
        from providers.b2b_directory import B2bDirectorySnapshot

        return B2bDirectorySnapshot(
            provider_id="b2b-directory-public-page-v1",
            source_uri="https://chanpin.gongchang.com/search.php?kw=x",
            source_host="chanpin.gongchang.com",
            fetched_at=now or datetime.now(UTC),
            content_hash="sha256:" + "0" * 64,
            sanitized_text=self.html,
            removed_personal_data_count=0,
        )

    def close(self):
        pass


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
        provider=_FakeProvider(_SEARCH_HTML),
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


def test_discover_task_fail_closed_without_candidate_factory(settings):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    settings.GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY = ""
    with pytest.raises(RuntimeError, match="CANDIDATE_FACTORY_NOT_CONFIGURED"):
        runtime_tasks.discover_downstream_targets_task("齿轮泵", "org-1")
