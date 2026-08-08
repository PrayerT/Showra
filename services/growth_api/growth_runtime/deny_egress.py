"""Fail-closed runtime proof for the formal OFFLINE_REPLAY container gate."""

from __future__ import annotations

import os
import socket
from dataclasses import asdict, dataclass
from pathlib import Path

DENY_EGRESS_OPT_IN_ENV = "GROWTH_DENY_EGRESS_GATE"
PUBLIC_IPV4_PROBE = ("1.1.1.1", 443)
DNS_PROBE_HOST = "example.com"


class DenyEgressAssertionError(RuntimeError):
    """The process is not inside the expected deny-egress boundary."""


@dataclass(frozen=True, slots=True)
class DenyEgressEvidence:
    interface_names: tuple[str, ...]
    default_ipv4_route: bool
    default_ipv6_route: bool
    dns_resolution_blocked: bool
    public_ipv4_connect_blocked: bool
    proxy_environment_empty: bool
    repository_mount_absent: bool
    dotenv_mount_absent: bool
    docker_socket_absent: bool

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _non_empty_proxy_names() -> tuple[str, ...]:
    return tuple(
        sorted(
            name
            for name, value in os.environ.items()
            if name.upper().endswith("_PROXY") and value.strip()
        )
    )


def _has_default_ipv4_route(path: Path = Path("/proc/net/route")) -> bool:
    try:
        lines = path.read_text(encoding="ascii").splitlines()[1:]
    except OSError as exc:
        raise DenyEgressAssertionError(f"cannot inspect IPv4 routes: {exc}") from exc
    return any(len(columns := line.split()) >= 2 and columns[1] == "00000000" for line in lines)


def _has_default_ipv6_route(path: Path = Path("/proc/net/ipv6_route")) -> bool:
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except OSError as exc:
        raise DenyEgressAssertionError(f"cannot inspect IPv6 routes: {exc}") from exc
    for line in lines:
        columns = line.split()
        if len(columns) < 10 or columns[0] != "0" * 32 or columns[1] != "00":
            continue
        # A network namespace with only ``lo`` contains kernel-generated
        # ``::/0`` reject entries (metric ffffffff, flags 00200200).  They are
        # proof that IPv6 is unreachable, not a forwarding default route.
        metric = int(columns[5], 16)
        flags = int(columns[8], 16)
        interface = columns[9]
        if interface != "lo" and metric != 0xFFFFFFFF and flags & 0x1:
            return True
    return False


def _dns_is_blocked() -> bool:
    try:
        socket.getaddrinfo(DNS_PROBE_HOST, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return True
    return False


def _public_ipv4_is_blocked() -> bool:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.75)
    try:
        return probe.connect_ex(PUBLIC_IPV4_PROBE) != 0
    except OSError:
        return True
    finally:
        probe.close()


def _mount_evidence(path: Path = Path("/proc/self/mountinfo")) -> tuple[bool, bool, bool]:
    try:
        mountinfo = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise DenyEgressAssertionError(f"cannot inspect process mounts: {exc}") from exc
    lowered = mountinfo.casefold()
    repository_mount_absent = "/users/prayer/showra" not in lowered
    dotenv_mount_absent = "/.env" not in lowered and "\\.env" not in lowered
    docker_socket_absent = "docker.sock" not in lowered
    return repository_mount_absent, dotenv_mount_absent, docker_socket_absent


def assert_deny_egress_runtime() -> DenyEgressEvidence:
    """Prove the current process has only loopback and no credential escape hatch."""

    if os.environ.get(DENY_EGRESS_OPT_IN_ENV) != "1":
        raise DenyEgressAssertionError(
            f"{DENY_EGRESS_OPT_IN_ENV}=1 is required for this acceptance-only runtime"
        )

    try:
        interface_names = tuple(sorted(path.name for path in Path("/sys/class/net").iterdir()))
    except OSError as exc:
        raise DenyEgressAssertionError(f"cannot inspect network interfaces: {exc}") from exc
    if interface_names != ("lo",):
        raise DenyEgressAssertionError(
            "deny-egress runtime must expose only loopback; observed=" + ",".join(interface_names)
        )

    default_ipv4_route = _has_default_ipv4_route()
    default_ipv6_route = _has_default_ipv6_route()
    if default_ipv4_route or default_ipv6_route:
        raise DenyEgressAssertionError("deny-egress runtime must not have a default route")

    proxy_names = _non_empty_proxy_names()
    if proxy_names:
        raise DenyEgressAssertionError(
            "deny-egress runtime refuses non-empty proxy variables: " + ", ".join(proxy_names)
        )

    dns_resolution_blocked = _dns_is_blocked()
    if not dns_resolution_blocked:
        raise DenyEgressAssertionError("public DNS resolution unexpectedly succeeded")
    public_ipv4_connect_blocked = _public_ipv4_is_blocked()
    if not public_ipv4_connect_blocked:
        raise DenyEgressAssertionError("public IPv4 connection unexpectedly succeeded")

    repository_mount_absent, dotenv_mount_absent, docker_socket_absent = _mount_evidence()
    if not repository_mount_absent:
        raise DenyEgressAssertionError("host repository mount is forbidden")
    if not dotenv_mount_absent:
        raise DenyEgressAssertionError("dotenv mount is forbidden")
    if not docker_socket_absent:
        raise DenyEgressAssertionError("Docker socket mount is forbidden")

    return DenyEgressEvidence(
        interface_names=interface_names,
        default_ipv4_route=default_ipv4_route,
        default_ipv6_route=default_ipv6_route,
        dns_resolution_blocked=dns_resolution_blocked,
        public_ipv4_connect_blocked=public_ipv4_connect_blocked,
        proxy_environment_empty=True,
        repository_mount_absent=repository_mount_absent,
        dotenv_mount_absent=dotenv_mount_absent,
        docker_socket_absent=docker_socket_absent,
    )
