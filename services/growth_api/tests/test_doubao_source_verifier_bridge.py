"""Doubao 候选 → CNInfo 官方披露复取 桥接测试（MockTransport，无真实网络）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from market_research.doubao_source_verifier_bridge import (
    DoubaoSourceVerifierBridgeError,
    lookup_official_disclosure_for_candidate,
    lookup_official_disclosure_for_legal_name,
)
from providers.official_disclosure_lookup import (
    OfficialDisclosureDocumentKind,
    OfficialDisclosureLookup,
)

NOW = datetime(2026, 8, 15, 10, 0, tzinfo=UTC)
RECEIPT_KEY = b"doubao-source-verifier-bridge-test-key"
LEGAL_NAME = "常州精研粉末冶金有限公司"


def _announcement(*, announcement_id: str, title: str, path_date: str) -> dict[str, object]:
    return {
        "secCode": "603319",
        "secName": "精研股份",
        "orgId": "9900028874",
        "announcementId": announcement_id,
        "shortTitle": title,
        "announcementTime": 1756396800000,
        "adjunctUrl": f"finalpage/{path_date}/{announcement_id}.PDF",
        "adjunctType": "PDF",
    }


def _json_response(announcements: list[dict[str, object]]) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "application/json;charset=UTF-8"},
        content=json.dumps(
            {"totalRecordNum": len(announcements), "announcements": announcements},
            ensure_ascii=False,
        ).encode(),
    )


def _provider(handler) -> OfficialDisclosureLookup:
    return OfficialDisclosureLookup(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="doubao-bridge-test-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _half_year_announcements() -> httpx.Response:
    return _json_response(
        [
            _announcement(
                announcement_id="1224602867",
                title="<em>2025年</em><em>半年度报告</em>",
                path_date="2025-08-29",
            ),
            _announcement(
                announcement_id="1225133054",
                title="<em>2025年</em><em>年度报告</em>",
                path_date="2026-04-21",
            ),
        ]
    )


def test_lookup_returns_official_pdf_targets_for_doubao_legal_name() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert LEGAL_NAME in request.url.params["searchkey"]
        return _half_year_announcements()

    with _provider(handler) as provider:
        targets = lookup_official_disclosure_for_legal_name(
            legal_name=LEGAL_NAME,
            lookup_provider=provider,
        )

    assert [t.document_kind for t in targets] == [
        OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,
        OfficialDisclosureDocumentKind.ANNUAL_REPORT,
    ]
    assert [t.official_pdf_url for t in targets] == [
        "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF",
        "https://static.cninfo.com.cn/finalpage/2026-04-21/1225133054.PDF",
    ]
    assert all(t.legal_name == LEGAL_NAME for t in targets)


def test_candidate_bridge_extracts_legal_name_and_rejects_empty() -> None:
    candidate = SimpleNamespace(legal_name_hint=LEGAL_NAME)
    with _provider(lambda _req: _half_year_announcements()) as provider:
        targets = lookup_official_disclosure_for_candidate(
            candidate=candidate,
            lookup_provider=provider,
        )
    assert len(targets) == 2

    blank = SimpleNamespace(legal_name_hint="")
    with (
        _provider(lambda _req: _half_year_announcements()) as provider,
        pytest.raises(DoubaoSourceVerifierBridgeError, match="no company name"),
    ):
        lookup_official_disclosure_for_candidate(
            candidate=blank,
            lookup_provider=provider,
        )


def test_rejects_unverified_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    with _provider(lambda _req: _half_year_announcements()) as provider:
        monkeypatch.setattr(provider, "verify_receipt", lambda _receipt: False)
        with pytest.raises(DoubaoSourceVerifierBridgeError, match="receipt verification failed"):
            lookup_official_disclosure_for_legal_name(
                legal_name=LEGAL_NAME,
                lookup_provider=provider,
            )
