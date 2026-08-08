"""Run the recurring supervisor behind an OS-level no-network boundary."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.client import Client
from temporalio.common import WorkflowIDReusePolicy

from .fixtures import sintera_supervisor_input
from .journal import SandboxJournal
from .runtime import build_worker
from .supervisor import CompanyGrowthSupervisorWorkflow
from .workflows import TEAM_TASK_QUEUE

TEMPORAL_ADDRESS = ("127.0.0.1", 7233)
BLOCKED_TARGET = ("1.1.1.1", 443)


def _has_default_route() -> bool:
    route_path = Path("/proc/net/route")
    if not route_path.exists():
        raise RuntimeError("Linux route table is required for the egress proof")
    rows = route_path.read_text(encoding="utf-8").splitlines()[1:]
    return any(row.split()[1] == "00000000" for row in rows if row.split())


def _connection_is_blocked(target: tuple[str, int]) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(0.5)
        return connection.connect_ex(target) != 0


def _dns_is_blocked() -> bool:
    try:
        socket.getaddrinfo("example.com", 443)
    except socket.gaierror:
        return True
    return False


def _network_boundary_snapshot() -> dict[str, Any]:
    interfaces = sorted(name for _, name in socket.if_nameindex())
    proxy_values = {
        name: os.environ.get(name, "") for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
    }
    snapshot = {
        "interfaces": interfaces,
        "has_default_route": _has_default_route(),
        "external_ipv4_blocked": _connection_is_blocked(BLOCKED_TARGET),
        "external_dns_blocked": _dns_is_blocked(),
        "proxy_values": proxy_values,
    }
    if interfaces != ["lo"]:
        raise RuntimeError(f"deny-egress container must expose only loopback: {interfaces}")
    if snapshot["has_default_route"]:
        raise RuntimeError("deny-egress container unexpectedly has a default route")
    if not snapshot["external_ipv4_blocked"] or not snapshot["external_dns_blocked"]:
        raise RuntimeError("deny-egress container can still resolve or reach an external target")
    if any(proxy_values.values()):
        raise RuntimeError("proxy environment variables must be empty in the egress proof")
    return snapshot


def _start_temporal() -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        [
            "temporal",
            "server",
            "start-dev",
            "--headless",
            "--ip",
            TEMPORAL_ADDRESS[0],
            "--port",
            str(TEMPORAL_ADDRESS[1]),
            "--db-filename",
            "/tmp/temporal.sqlite3",
            "--disable-config-env",
            "--disable-config-file",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Temporal dev server exited with {process.returncode}")
        if not _connection_is_blocked(TEMPORAL_ADDRESS):
            return process
        time.sleep(0.05)
    process.terminate()
    raise TimeoutError("Temporal dev server did not become ready")


async def _run_supervisor() -> dict[str, Any]:
    client = await Client.connect(
        f"{TEMPORAL_ADDRESS[0]}:{TEMPORAL_ADDRESS[1]}",
        plugins=[PydanticAIPlugin()],
    )
    journal = SandboxJournal("/tmp/growth-journal.sqlite3")
    async with build_worker(client, journal):
        result = await client.execute_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            sintera_supervisor_input(
                organization_id="org-egress-proof",
                supervisor_id="deny-egress-v1",
                child_followup_delay_seconds=0.05,
                scan_interval_seconds=0.05,
                continue_as_new_every=2,
                maximum_cycles=3,
            ),
            id="supervisor:org-egress-proof",
            task_queue=TEAM_TASK_QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )

    journal_summary = journal.export_summary()
    deliveries = journal_summary["deliveries"]
    if len(journal_summary["artifacts"]) != 12:
        raise RuntimeError("supervisor did not produce four typed artifacts per cycle")
    if len(deliveries) != 2:
        raise RuntimeError("cross-cycle suppression did not prevent repeated delivery")
    if any(
        not delivery["simulation"] or delivery["external_side_effect_count"] != 0
        for delivery in deliveries
    ):
        raise RuntimeError("a non-simulation delivery escaped the dry-run boundary")

    return {
        "result": result.model_dump(mode="json"),
        "artifact_count": len(journal_summary["artifacts"]),
        "delivery_count": len(deliveries),
        "external_customer_side_effects": sum(
            int(delivery["external_side_effect_count"]) for delivery in deliveries
        ),
    }


def main() -> None:
    network = _network_boundary_snapshot()
    temporal = _start_temporal()
    try:
        workflow_result = asyncio.run(_run_supervisor())
    finally:
        temporal.terminate()
        try:
            temporal.wait(timeout=5)
        except subprocess.TimeoutExpired:
            temporal.kill()
            temporal.wait(timeout=5)

    print(
        json.dumps(
            {
                "network": network,
                "workflow": workflow_result,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
