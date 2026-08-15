"""Slice 7B DNS 解析固定 + IP 拒绝门测试（monkeypatch getaddrinfo，无真实网络）。"""

from __future__ import annotations

import socket

import pytest

import providers.network_egress as network_egress
from providers.errors import LiveProviderError
from providers.network_egress import (
    PinnedNetworkBackend,
    assert_resolved_addresses_public,
    resolve_and_pin_https_host,
)


def test_assert_accepts_global_v4_and_v6() -> None:
    pinned = assert_resolved_addresses_public(["8.8.8.8", "2606:4700:4700::1111"])
    assert pinned == ("8.8.8.8", "2606:4700:4700::1111")


@pytest.mark.parametrize(
    "blocked",
    (
        "127.0.0.1",
        "10.0.0.1",
        "192.168.1.1",
        "172.16.0.1",
        "169.254.169.254",
        "100.100.100.200",
        "::1",
        "fe80::1",
        "::ffff:192.168.1.1",  # IPv4-mapped IPv6 私有地址
    ),
)
def test_assert_rejects_non_global(blocked: str) -> None:
    with pytest.raises(LiveProviderError, match="resolved|routable"):
        assert_resolved_addresses_public([blocked])


def test_assert_rejects_empty() -> None:
    with pytest.raises(LiveProviderError, match="no public address"):
        assert_resolved_addresses_public([])


def test_resolve_and_pin_returns_global_addresses(monkeypatch) -> None:
    def _fake_getaddrinfo(host, port, *, type=None):
        del host, port, type
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700:4700::1111", 443)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    pinned = resolve_and_pin_https_host("dns.google")
    assert "8.8.8.8" in pinned


def test_resolve_and_pin_rejects_dns_rebinding_to_private(monkeypatch) -> None:
    def _fake_getaddrinfo(host, port, *, type=None):
        del host, port, type
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.1", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(LiveProviderError, match="loopback|resolved"):
        resolve_and_pin_https_host("rebind.example.com")


def test_pinned_backend_connects_to_pinned_ip(monkeypatch) -> None:
    connected: dict[str, str] = {}

    class _FakeBackend:
        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            connected["host"] = host
            return "stream"

        def connect_unix_socket(self, path, timeout=None, socket_options=None):
            return "stream"

        def sleep(self, seconds):
            return None

    monkeypatch.setattr(
        network_egress,
        "resolve_and_pin_https_host",
        lambda host, port=443: ("203.0.113.10",),
    )
    backend = PinnedNetworkBackend(_FakeBackend())
    stream = backend.connect_tcp("api.example.com", 443)

    assert connected["host"] == "203.0.113.10"  # 落到固定 IP，而非 hostname
    assert stream == "stream"


def test_build_pinned_httpx_transport_returns_httpx_transport() -> None:
    import httpx

    transport = network_egress.build_pinned_httpx_transport()
    # httpx 0.28 只接受 httpx.BaseTransport；内部仍用固定 DNS 的 httpcore 连接池
    assert isinstance(transport, httpx.BaseTransport)
    assert type(transport._pool).__name__ == "ConnectionPool"
