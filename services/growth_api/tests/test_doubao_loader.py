"""doubao_loader 的启用判据测试（whole_web_enabled 的底层 gate）。"""

from __future__ import annotations

import pytest

from providers.doubao_loader import doubao_web_search_enabled


def test_enabled_requires_both_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOUBAO_SEARCH_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", raising=False)
    assert doubao_web_search_enabled() is False

    monkeypatch.setenv("DOUBAO_SEARCH_ACCESS_KEY_ID", "AKLTtest")
    assert doubao_web_search_enabled() is False

    monkeypatch.setenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", "secret")
    assert doubao_web_search_enabled() is True

    monkeypatch.delenv("DOUBAO_SEARCH_ACCESS_KEY_ID")
    assert doubao_web_search_enabled() is False
