from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from django.conf import settings

from growth_runtime.deny_egress import (
    DENY_EGRESS_OPT_IN_ENV,
    DenyEgressAssertionError,
    _has_default_ipv4_route,
    _has_default_ipv6_route,
    _non_empty_proxy_names,
    assert_deny_egress_runtime,
)
from growth_runtime.management.commands.run_sintera_slice3_deny_egress_acceptance import (
    _project_frozen_catalog,
)
from journeys.slice3_scenario import build_sintera_slice3_provider_bundle
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    DEFAULT_ORGANIZATION_NAME,
    run_sintera_slice2_acceptance,
)
from teams.models import GrowthMandate, MandateStatus


def test_route_parsers_detect_default_routes(tmp_path: Path) -> None:
    ipv4 = tmp_path / "route"
    ipv4.write_text(
        "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        "eth0 00000000 0100000A 0003 0 0 0 00000000 0 0 0\n",
        encoding="ascii",
    )
    ipv6 = tmp_path / "ipv6_route"
    ipv6.write_text(
        f"{'0' * 32} 00 {'0' * 32} 00 {'0' * 32} 00000001 00000000 00000000 00000001 eth0\n",
        encoding="ascii",
    )

    assert _has_default_ipv4_route(ipv4) is True
    assert _has_default_ipv6_route(ipv6) is True


def test_proxy_scan_and_explicit_opt_in_fail_closed(monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    assert _non_empty_proxy_names() == ("HTTPS_PROXY",)
    monkeypatch.delenv(DENY_EGRESS_OPT_IN_ENV, raising=False)
    with pytest.raises(DenyEgressAssertionError, match="is required"):
        assert_deny_egress_runtime()


def test_container_assets_pin_isolation_and_domestic_sources() -> None:
    service_root = Path(settings.BASE_DIR)
    repository_root = service_root.parent.parent
    dockerfile = (service_root / "docker" / "deny-egress" / "Dockerfile").read_text()
    wrapper = (repository_root / "scripts" / "growth" / "verify-slice3-deny-egress.sh").read_text()

    assert "docker.m.daocloud.io/temporalio/temporal@sha256:" in dockerfile
    assert "docker.m.daocloud.io/library/python@sha256:" in dockerfile
    assert "https://mirrors.aliyun.com/pypi/simple" in dockerfile
    assert "experiments/growth_agent_sandbox" not in dockerfile
    assert "COPY market_research ./market_research" in dockerfile
    for flag in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
    ):
        assert flag in wrapper
    assert "--mount" not in wrapper
    assert "docker.sock" not in wrapper
    assert " -v " not in wrapper


@pytest.mark.django_db
def test_frozen_mandate_time_is_set_before_activation() -> None:
    fixture_dir = Path(settings.BASE_DIR) / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
    origin = build_sintera_slice3_provider_bundle().fixture.origin
    effective_from = origin - timedelta(days=1)
    organization = _project_frozen_catalog(
        organization_slug="deny-egress-frozen-mandate",
        fixture_dir=fixture_dir,
    )

    result = run_sintera_slice2_acceptance(
        organization_slug=organization.slug,
        organization_name=DEFAULT_ORGANIZATION_NAME,
        fixture_dir=fixture_dir,
        mandate_effective_from=effective_from,
    )

    mandate = GrowthMandate.objects.get(id=result["mandate_id"])
    assert mandate.status == MandateStatus.ACTIVE
    assert mandate.effective_from == effective_from
    assert mandate.activated_at is not None
