"""Slice 7B production Network Worker 的 DNS 解析固定与 IP 拒绝门（纯确定性，可单测）。

威胁模型 §5：DNS 解析后固定目标 IP，拒绝 loopback、RFC1918、link-local、multicast、
保留地址、云 metadata 及其 IPv4/IPv6 混合编码等价。本模块只做「已解析 IP 的确定性校验」，
真正的 socket 连接由 Network Worker 在固定 IP 上发起；这里不 import Django/Temporal/DB。
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterable

from .errors import safety_error


def assert_resolved_addresses_public(addresses: Iterable[str]) -> tuple[str, ...]:
    """校验一组已解析 IP 全部全局可路由；返回去重后的固定 IP 列表。"""

    pinned: list[str] = []
    for raw in addresses:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError as exc:
            raise safety_error(
                "EGRESS_RESOLVED_IP_INVALID",
                "resolved address is not a valid IP literal",
            ) from exc
        # 拒绝 IPv4-mapped IPv6（::ffff:a.b.c.d）退化成私有 IPv4 的混合编码等价。
        if (
            isinstance(ip, ipaddress.IPv6Address)
            and ip.ipv4_mapped is not None
            and not ip.ipv4_mapped.is_global
        ):
            raise safety_error(
                "EGRESS_RESOLVED_IP_NOT_GLOBAL",
                "resolved IPv4-mapped IPv6 address is not globally routable",
            )
        if not ip.is_global:
            raise safety_error(
                "EGRESS_RESOLVED_IP_NOT_GLOBAL",
                "resolved address is loopback/private/link-local/multicast/reserved",
            )
        canonical = str(ip)
        if canonical not in pinned:
            pinned.append(canonical)
    if not pinned:
        raise safety_error("EGRESS_NO_RESOLVED_ADDRESS", "no public address resolved")
    return tuple(pinned)


def resolve_and_pin_https_host(host: str, *, port: int = 443) -> tuple[str, ...]:
    """把冻结 hostname 解析为固定 IP 集合并校验全部全局可路由（DNS pin）。

    连接方必须只用返回的固定 IP（不用解析到的 hostname）建立 TLS，且校验
    TLS SNI/证书/Host 仍等于冻结 hostname。DNS rebinding 到私有地址会在此失败关闭。
    """

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise safety_error(
            "EGRESS_DNS_RESOLUTION_FAILED", "hostname could not be resolved"
        ) from exc
    addresses = {info[4][0] for info in infos}
    return assert_resolved_addresses_public(addresses)


class PinnedNetworkBackend:
    """httpcore NetworkBackend：connect_tcp 前先解析并固定目标 IP（DNS pin）。

    TLS SNI / 证书 / Host 仍由上层以原始 hostname 校验；本 backend 只把 TCP
    connect 落到固定全局 IP，杜绝 DNS rebinding 到 loopback/私有地址。
    """

    def __init__(self, backend: object) -> None:
        self._backend = backend

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ):
        pinned = resolve_and_pin_https_host(host, port=port)
        return self._backend.connect_tcp(
            pinned[0],
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: object = None
    ):
        return self._backend.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    def sleep(self, seconds: float) -> None:
        self._backend.sleep(seconds)


def build_pinned_httpx_transport(*, verify: object = True):
    """构建一个在 TCP connect 前固定 DNS 的 httpx 传输（供 httpx.Client 用）。

    httpx 0.28 的 ``HTTPTransport`` 不再接收 ``network_backend``，也不能直接把
    ``httpcore.ConnectionPool`` 当作 httpx transport；否则 httpcore 会收到
    str scheme 的 httpx Request 并报 ``'str' object has no attribute 'decode'``。
    因此这里子类化 ``httpx.HTTPTransport``，只替换其内部连接池为带固定 DNS
    backend 的池，复用 httpx 自带的 Request/Response 转换。
    """

    import httpcore
    import httpx

    class _PinnedHttpxTransport(httpx.HTTPTransport):
        def __init__(self, **_kwargs: object) -> None:
            super().__init__(**_kwargs)
            backend = PinnedNetworkBackend(httpcore.SyncBackend())
            self._pool = httpcore.ConnectionPool(network_backend=backend)

    return _PinnedHttpxTransport(verify=verify)


__all__ = [
    "PinnedNetworkBackend",
    "assert_resolved_addresses_public",
    "build_pinned_httpx_transport",
    "resolve_and_pin_https_host",
]
