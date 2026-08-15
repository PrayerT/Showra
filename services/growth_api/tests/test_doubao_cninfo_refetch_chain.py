"""Doubao 候选 → CNInfo 复取(lookup) → 窄桥 fetch → evidence_index 全链测试。

证明「筛选(CNInfo 复取)」能产出 SourceVerifier 直接消费的 in-memory evidence_index：
③ lookup（CNInfo 官方披露，MockTransport）→ 类型桥 build_pilot_official_evidence_target_from_doubao
→ ④ fetch_pilot_official_evidence_v1（窄化 official PDF bridge，MockTransport）
→ PilotOfficialEvidenceBundleV1。
全程 MockTransport、无真实网络、零外发。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

from growth_runtime.live_research_doubao_source_verifier import (
    build_pilot_official_evidence_target_from_doubao,
)
from growth_runtime.pilot_doubao_account_discovery import (
    run_doubao_account_discovery_batch,
)
from growth_runtime.pilot_official_evidence import (
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)
from market_research.doubao_source_verifier_bridge import (
    lookup_official_disclosure_for_legal_name,
)
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.official_disclosure_lookup import (
    OfficialDisclosureDocumentKind,
    OfficialDisclosureLookup,
)
from tests.test_pilot_account_discovery import _plan
from tests.test_pilot_official_evidence import _pdf
from tests.test_pilot_official_evidence import _provider as _pdf_provider

NOW = datetime(2026, 8, 15, 10, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-wholeweb-source-32!"
RECEIPT_HMAC_KEY = b"separate-doubao-wholeweb-receipt-32!"
CNINFO_RECEIPT_KEY = b"doubao-source-verifier-bridge-test-key"
LEGAL_NAME = "常州精研粉末冶金有限公司"


def _doubao_provider(handler) -> DoubaoAccountDiscoveryProvider:
    return DoubaoAccountDiscoveryProvider(
        access_key_id="AKLTtest",
        secret_access_key="test-secret",
        source_ref_hmac_key=HMAC_KEY,
        response_receipt_hmac_key=RECEIPT_HMAC_KEY,
        response_receipt_key_id="doubao-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        regions=("CN",),
        languages=("zh-CN",),
        transport=httpx.MockTransport(handler),
    )


def _doubao_web_results() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ResponseMetadata": {"RequestId": "req-1"},
            "Result": {
                "ResultCount": 1,
                "TimeCost": 100,
                "WebResults": [
                    {
                        "Title": f"{LEGAL_NAME}官方网站",
                        "Url": "https://buyer.example.com/company/profile",
                        "SiteName": "企业官网",
                        "Summary": f"{LEGAL_NAME}生产粉末冶金齿轮。",
                    }
                ],
            },
        },
    )


def _cninfo_provider(handler) -> OfficialDisclosureLookup:
    return OfficialDisclosureLookup(
        receipt_hmac_key=CNINFO_RECEIPT_KEY,
        receipt_key_id="doubao-bridge-test-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _cninfo_half_year() -> httpx.Response:
    announcements = [
        {
            "secCode": "603319",
            "secName": "精研股份",
            "orgId": "9900028874",
            "announcementId": "1224602867",
            "shortTitle": "<em>2025年</em><em>半年度报告</em>",
            "announcementTime": 1756396800000,
            "adjunctUrl": "finalpage/2025-08-29/1224602867.PDF",
            "adjunctType": "PDF",
        }
    ]
    return httpx.Response(
        200,
        headers={"content-type": "application/json;charset=UTF-8"},
        content=json.dumps(
            {"totalRecordNum": 1, "announcements": announcements},
            ensure_ascii=False,
        ).encode(),
    )


def test_doubao_cninfo_refetch_chains_into_evidence_index() -> None:
    batch = run_doubao_account_discovery_batch(
        _plan(),
        query_plan_artifact_ref="agent-artifact:doubao-plan",
        query_plan_artifact_hash="9" * 64,
        provider_factory=lambda: _doubao_provider(lambda _req: _doubao_web_results()),
    )
    candidate = batch.candidates[0]
    assert candidate.legal_name_hint == LEGAL_NAME

    # ③ CNInfo 官方披露 lookup → 官方 PDF 目标。
    with _cninfo_provider(lambda _req: _cninfo_half_year()) as cninfo:
        targets = lookup_official_disclosure_for_legal_name(
            legal_name=LEGAL_NAME,
            lookup_provider=cninfo,
        )
    assert [t.document_kind for t in targets] == [OfficialDisclosureDocumentKind.HALF_YEAR_REPORT]
    target = targets[0]

    # 类型桥：OfficialDisclosureTargetV1 → PilotOfficialEvidenceTarget（跨源窄桥）。
    evidence_target = build_pilot_official_evidence_target_from_doubao(
        candidate=candidate,
        batch=batch,
        target=target,
    )
    assert evidence_target.source_uri == target.official_pdf_url
    assert evidence_target.candidate_ref == candidate.candidate_ref
    assert evidence_target.discovery_provider_id == "doubao-web-search-v1"

    # ④ 窄化 official PDF bridge 复取 → evidence_index。
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=("粉末冶金内外转子",),
        application_terms=("变速箱油泵",),
    )
    raw_pdf = _pdf("主要原材料包括粉末冶金内外转子")
    with _pdf_provider(raw_pdf) as pdf_provider:
        bundle = fetch_pilot_official_evidence_v1(
            evidence_target,
            provider=pdf_provider,
            queries=queries,
            organization_id="organization:whole-web",
        )

    assert bundle.candidate_identity_status == "UNVERIFIED"
    assert bundle.provider_receipt_verified is True
    assert bundle.qualification_grant_count == 0
    assert bundle.external_send_count == 0
    assert len(bundle.evidence_index.predicate_evidence) > 0


def test_fetch_cninfo_evidence_wrapper_chains_lookup_and_fetch() -> None:
    from growth_runtime.live_research_doubao_source_verifier import (
        fetch_cninfo_evidence_for_doubao_candidate,
    )

    batch = run_doubao_account_discovery_batch(
        _plan(),
        query_plan_artifact_ref="agent-artifact:doubao-plan",
        query_plan_artifact_hash="a" * 64,
        provider_factory=lambda: _doubao_provider(lambda _req: _doubao_web_results()),
    )
    candidate = batch.candidates[0]
    raw_pdf = _pdf("主要原材料包括粉末冶金内外转子")
    with (
        _cninfo_provider(lambda _req: _cninfo_half_year()) as cninfo,
        _pdf_provider(raw_pdf) as pdf_provider,
    ):
        bundle = fetch_cninfo_evidence_for_doubao_candidate(
            candidate=candidate,
            batch=batch,
            product_terms=("粉末冶金内外转子",),
            application_terms=("变速箱油泵",),
            lookup_provider=cninfo,
            fetch_provider=pdf_provider,
            organization_id="organization:whole-web",
        )

    assert bundle.candidate_identity_status == "UNVERIFIED"
    assert bundle.provider_receipt_verified is True
    assert bundle.qualification_grant_count == 0
    assert bundle.external_send_count == 0
    assert len(bundle.evidence_index.predicate_evidence) > 0


def test_build_doubao_cninfo_refetch_providers_fail_closed(monkeypatch) -> None:
    import pytest

    from growth_runtime.live_research_doubao_source_verifier import (
        LiveResearchDoubaoSourceVerifierConfigurationError,
        build_doubao_cninfo_refetch_providers_v1,
    )
    from growth_runtime.live_research_official_document_authority import (
        build_official_public_document_fetch_authority_v1,
    )
    from growth_runtime.live_research_official_search import (
        build_live_research_official_source_fetch_authority_v1,
    )

    mandate_authority = build_official_public_document_fetch_authority_v1()
    authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=mandate_authority,
        mandate_authority_hash=mandate_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{'a' * 64}",
    )
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", raising=False)
    monkeypatch.delenv("GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY", raising=False)
    with pytest.raises(LiveResearchDoubaoSourceVerifierConfigurationError):
        build_doubao_cninfo_refetch_providers_v1(source_fetch_authority=authority)


def test_build_doubao_cninfo_refetch_providers_builds(monkeypatch) -> None:
    from growth_runtime.live_research_doubao_source_verifier import (
        build_doubao_cninfo_refetch_providers_v1,
    )
    from growth_runtime.live_research_official_document_authority import (
        build_official_public_document_fetch_authority_v1,
    )
    from growth_runtime.live_research_official_search import (
        build_live_research_official_source_fetch_authority_v1,
    )

    mandate_authority = build_official_public_document_fetch_authority_v1()
    authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=mandate_authority,
        mandate_authority_hash=mandate_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{'a' * 64}",
    )
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", "a" * 32)
    monkeypatch.setenv("GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY", "b" * 32)
    lookup, fetch = build_doubao_cninfo_refetch_providers_v1(
        source_fetch_authority=authority
    )
    assert lookup is not None
    config = fetch.capabilities()
    assert config.max_response_bytes == 5_000_000
    assert config.max_pdf_pages == 200
    assert config.max_projection_pages == 60


def test_refetch_doubao_candidates_loops_over_batch() -> None:
    from growth_runtime.live_research_doubao_source_verifier import (
        refetch_doubao_candidates_cninfo,
    )

    batch = run_doubao_account_discovery_batch(
        _plan(),
        query_plan_artifact_ref="agent-artifact:doubao-plan",
        query_plan_artifact_hash="a" * 64,
        provider_factory=lambda: _doubao_provider(lambda _req: _doubao_web_results()),
    )
    assert len(batch.candidates) == 1
    raw_pdf = _pdf("主要原材料包括粉末冶金内外转子")
    with (
        _cninfo_provider(lambda _req: _cninfo_half_year()) as cninfo,
        _pdf_provider(raw_pdf) as pdf_provider,
    ):
        bundles = refetch_doubao_candidates_cninfo(
            batch=batch,
            product_terms=("粉末冶金内外转子",),
            application_terms=("变速箱油泵",),
            lookup_provider=cninfo,
            fetch_provider=pdf_provider,
            organization_id="organization:whole-web",
        )

    assert len(bundles) == len(batch.candidates)
    assert bundles[0].candidate_identity_status == "UNVERIFIED"
    assert bundles[0].qualification_grant_count == 0
    assert bundles[0].external_send_count == 0
    assert len(bundles[0].evidence_index.predicate_evidence) > 0


def test_discovery_refetch_produces_unverified_evidence_bundle(monkeypatch) -> None:
    """CNInfo discovery 兜底：关键词找到上市企业并复取成 evidence bundle。"""

    import growth_runtime.live_research_doubao_source_verifier as sv

    class _FrozenDatetime:
        @staticmethod
        def now(tz=None) -> datetime:
            return NOW

    monkeypatch.setattr(sv, "datetime", _FrozenDatetime)

    raw_pdf = _pdf("主要原材料包括粉末冶金内外转子")
    with (
        _cninfo_provider(lambda _req: _cninfo_half_year()) as cninfo,
        _pdf_provider(raw_pdf) as pdf_provider,
    ):
        bundles = sv.refetch_cninfo_discovery_evidence(
            lookup_provider=cninfo,
            fetch_provider=pdf_provider,
            product_terms=("粉末冶金内外转子",),
            application_terms=("变速箱油泵",),
            organization_id="organization:whole-web",
        )

    assert len(bundles) >= 1
    bundle = bundles[0]
    assert bundle.candidate_identity_status == "UNVERIFIED"
    assert bundle.candidate_name_hint_kind == "ISSUER_NAME_HINT"
    assert bundle.qualification_grant_count == 0
    assert bundle.external_send_count == 0
    assert len(bundle.evidence_index.predicate_evidence) > 0
