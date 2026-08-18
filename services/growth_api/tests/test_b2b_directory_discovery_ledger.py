"""execute_b2b_directory_discovery_round（canonical Study-bound B2B 目录发现）测试。

用注入 fetch_html 的 B2bDirectoryDiscoveryProvider 走通一次 canonical 发现轮次：
Study → SearchRun → SearchAttempt → discover → commit → SearchCandidateObservation。
候选永久 UNVERIFIED、零外发。
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from market_research.b2b_directory_discovery import (
    B2B_DIRECTORY_DISCOVERY_SOURCE_ID,
    B2bDirectoryDiscoveryProvider,
)
from market_research.b2b_directory_discovery_ledger import (
    build_b2b_directory_binding_from_provider,
    execute_b2b_directory_discovery_round,
)
from market_research.models import SearchCandidateObservation
from providers.contracts import canonical_sha256
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)
from tests.test_account_discovery_v2_ledger import _wait_for_quota_window_headroom
from tests.test_market_research_ledger import _organization, _study

pytestmark = pytest.mark.django_db(transaction=True)

_SEARCH_HTML = (
    '<a target="_blank" href="https://qiye.gongchang.com/jinanyy/">济南元懿液压设备有限公司</a>'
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


def _query(study) -> LiveAccountDiscoveryQueryV2:
    return LiveAccountDiscoveryQueryV2(
        query_id=f"b2b-discovery-query:{study.id}",
        query_plan_ref=f"b2b-query-plan:{study.id}",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref=f"agent-artifact:{study.id}:b2b-plan",
        query_plan_artifact_hash="2" * 64,
        variant_id=f"query-variant:{study.id}:gongchang",
        intent_code="B2B_DIRECTORY_DISCOVERY",
        product_snapshot_ref=str(study.product_snapshot_id),
        product_snapshot_hash=study.product_snapshot_hash.removeprefix("sha256:"),
        source_ids=(B2B_DIRECTORY_DISCOVERY_SOURCE_ID,),
        product_terms=("齿轮泵",),
        application_terms=("液压",),
        direct_account_role_terms=("液压设备制造商",),
        negative_terms=("贸易中间商",),
        regions=("CN-JS",),
        language="zh-CN",
        source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
        page_size=20,
        max_pages=1,
        max_calls=1,
        max_cost_micros=100,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        cursor=None,
        evidence_goal_codes=("CORPORATE_IDENTITY",),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )


def test_execute_b2b_directory_discovery_round_lands_candidate(monkeypatch) -> None:
    import market_research.b2b_directory_discovery_ledger as ledger

    monkeypatch.setattr(ledger, "_database_clock_now", lambda: timezone.now())
    _wait_for_quota_window_headroom(minimum_seconds=20.0)
    organization = _organization("b2b-directory-round")
    build_b2b_directory_binding_from_provider(organization, _b2b_provider(_SEARCH_HTML))
    now = timezone.now()
    study, _scheduled_for = _study(organization, now=now)
    study.__class__.objects.filter(id=study.id).update(
        initial_query_strategy_hash=canonical_sha256(
            {"schema_version": "b2b-directory-discovery-strategy-v1"}
        )
    )
    study.refresh_from_db()

    result = execute_b2b_directory_discovery_round(
        organization=organization,
        study=study,
        query=_query(study),
        round_number=1,
        provider_factory=lambda: _b2b_provider(_SEARCH_HTML),
    )

    assert result["state"] == "COMMITTED"
    assert result["candidate_count"] == 1
    candidate = SearchCandidateObservation.objects.get(organization=organization)
    assert candidate.legal_name_hint == "济南元懿液压设备有限公司"


def test_b2b_candidate_factory_drives_discover_and_dispatch(monkeypatch) -> None:
    import market_research.b2b_directory_discovery_ledger as ledger
    from growth_runtime.downstream_target_discovery import discover_downstream_targets_v1
    from market_research.b2b_directory_discovery_ledger import build_b2b_candidate_factory

    monkeypatch.setattr(ledger, "_database_clock_now", lambda: timezone.now())
    _wait_for_quota_window_headroom(minimum_seconds=20.0)
    organization = _organization("b2b-candidate-factory")
    build_b2b_directory_binding_from_provider(organization, _b2b_provider(_SEARCH_HTML))
    now = timezone.now()
    study, _scheduled_for = _study(organization, now=now)
    study.__class__.objects.filter(id=study.id).update(
        initial_query_strategy_hash=canonical_sha256(
            {"schema_version": "b2b-directory-discovery-strategy-v1"}
        )
    )
    study.refresh_from_db()

    factory = build_b2b_candidate_factory(
        organization=organization,
        study=study,
        query=_query(study),
        round_number=1,
        provider_factory=lambda: _b2b_provider(_SEARCH_HTML),
    )
    enqueued = []
    intents = discover_downstream_targets_v1(
        "齿轮泵",
        organization_id=str(organization.id),
        candidate_factory=factory,
        enqueue=lambda intent_id: enqueued.append(intent_id),
        search_html=_SEARCH_HTML,
        now=now,
    )

    assert len(intents) == 1
    assert len(enqueued) == 1
    assert SearchCandidateObservation.objects.filter(organization=organization).count() == 1


def test_b2b_directory_candidate_factory_from_org(monkeypatch) -> None:
    import market_research.b2b_directory_discovery_ledger as ledger
    from growth_runtime.downstream_target_discovery import discover_downstream_targets_v1
    from market_research.b2b_directory_discovery_ledger import (
        b2b_directory_candidate_factory,
    )

    monkeypatch.setattr(ledger, "_database_clock_now", lambda: timezone.now())
    _wait_for_quota_window_headroom(minimum_seconds=20.0)
    organization = _organization("b2b-candidate-factory-org")
    build_b2b_directory_binding_from_provider(organization, _b2b_provider(_SEARCH_HTML))
    now = timezone.now()
    study, _scheduled_for = _study(organization, now=now)
    study.__class__.objects.filter(id=study.id).update(
        initial_query_strategy_hash=canonical_sha256(
            {"schema_version": "b2b-directory-discovery-strategy-v1"}
        )
    )
    study.refresh_from_db()

    factory = b2b_directory_candidate_factory(
        organization_id=str(organization.id),
        search_term="齿轮泵",
        provider_factory=lambda: _b2b_provider(_SEARCH_HTML),
    )
    enqueued = []
    intents = discover_downstream_targets_v1(
        "齿轮泵",
        organization_id=str(organization.id),
        candidate_factory=factory,
        enqueue=lambda intent_id: enqueued.append(intent_id),
        search_html=_SEARCH_HTML,
        now=now,
    )

    assert len(intents) == 1
    assert len(enqueued) == 1
    assert SearchCandidateObservation.objects.filter(organization=organization).count() == 1


def test_resolve_downstream_candidate_factory_requires_active_study() -> None:
    from market_research.b2b_directory_discovery_ledger import (
        resolve_downstream_candidate_factory,
    )

    organization = _organization("b2b-resolver-no-study")
    with pytest.raises(RuntimeError, match="DOWNSTREAM_ACTIVE_STUDY_NOT_FOUND"):
        resolve_downstream_candidate_factory(
            organization_id=str(organization.id),
            search_term="齿轮泵",
        )
