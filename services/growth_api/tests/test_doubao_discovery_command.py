from __future__ import annotations

import json
from io import StringIO

import httpx
import pytest
from django.core.management import call_command

from providers.doubao_web_search import DoubaoWebSearchProvider


def _mock_provider() -> DoubaoWebSearchProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ResponseMetadata": {"RequestId": "r1"},
                "Result": {
                    "ResultCount": 1,
                    "TimeCost": 10,
                    "WebResults": [
                        {
                            "Title": "长治转子招标采购信息",
                            "Url": "https://sxs.bidcenter.com.cn/x",
                            "SiteName": "山西招标网",
                            "Summary": "招标公告",
                        }
                    ],
                },
            },
        )

    return DoubaoWebSearchProvider(
        access_key_id="AKLTtest",
        secret_access_key="secret",
        transport=httpx.MockTransport(handler),
    )


def test_run_doubao_discovery_command_marks_candidates_unverified(monkeypatch) -> None:
    monkeypatch.setattr(
        "growth_runtime.management.commands.run_doubao_discovery.load_doubao_web_search_provider",
        _mock_provider,
    )
    out = StringIO()
    call_command("run_doubao_discovery", query="粉末冶金", count=2, stdout=out)
    data = json.loads(out.getvalue())
    assert data["provider"] == "doubao-web-search-v1"
    assert data["candidate_status"] == "UNVERIFIED"
    assert data["qualification_grant_count"] == 0
    assert data["candidates"][0]["title"] == "长治转子招标采购信息"
    assert data["candidates"][0]["site_name"] == "山西招标网"


def test_run_doubao_discovery_command_surfaces_provider_error(monkeypatch) -> None:
    def failing_provider():
        raise RuntimeError("DOUBAO_SEARCH_CREDENTIALS_MISSING：未配置")

    monkeypatch.setattr(
        "growth_runtime.management.commands.run_doubao_discovery.load_doubao_web_search_provider",
        failing_provider,
    )
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("run_doubao_discovery", query="粉末冶金", stdout=StringIO())
