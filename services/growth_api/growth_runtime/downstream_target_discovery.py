"""B2B 目录发现 batch：搜索 → parse 候选 → 写 outbox 触发下游 workflow。

上游「发现」环节的 batch 编排。``candidate_factory`` 把解析出的 B2B 候选映射成
已落账的 SearchCandidateObservation id（AccountResearcher / live-research 账本步骤），
注入式设计使本模块不依赖 live-research 账本，只负责 B2B 搜索 + parse + 触发。
全程只读、零发送。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from market_research.b2b_directory_search_parse import (
    B2bSearchCandidate,
    parse_b2b_gongchang_search_results,
)
from market_research.models import DownstreamTargetDispatchIntent
from providers.b2b_directory import build_b2b_gongchang_search_url
from providers.browser_fetch import fetch_rendered_html

from .downstream_target_dispatch_operation import dispatch_downstream_target_v1

CandidateFactory = Callable[[B2bSearchCandidate], str]
Enqueue = Callable[[str], object]


def discover_downstream_targets_v1(
    search_term: str,
    *,
    organization_id: str,
    candidate_factory: CandidateFactory,
    enqueue: Enqueue,
    platform: str = "GONGCHANG",
    search_html: str | None = None,
    now: datetime | None = None,
) -> tuple[DownstreamTargetDispatchIntent, ...]:
    """Search the B2B directory, parse candidates, and enqueue downstream evaluation.

    Returns the staged outbox intents (one per parsed, non-peer candidate).  The
    Workflow then fetches the profile page, judges it, and applies the gate in
    Temporal.  The search page is browser-rendered (JS challenge); ``search_html``
    is injectable for tests.
    """
    if search_html is None:
        url = build_b2b_gongchang_search_url(search_term)
        search_html = fetch_rendered_html(url)
    candidates = parse_b2b_gongchang_search_results(search_html)
    produced_at = now or datetime.now(UTC)
    intents: list[DownstreamTargetDispatchIntent] = []
    for candidate in candidates:
        candidate_observation_id = candidate_factory(candidate)
        intent = dispatch_downstream_target_v1(
            organization_id=organization_id,
            candidate_observation_id=candidate_observation_id,
            platform=platform,
            company_name=candidate.company_name,
            profile_url=candidate.profile_url,
            produced_at=produced_at,
            enqueue=enqueue,
        )
        intents.append(intent)
    return tuple(intents)


__all__ = [
    "CandidateFactory",
    "Enqueue",
    "discover_downstream_targets_v1",
]
