"""PostgreSQL application-service adapters executed only as Temporal Activities."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import ModuleType

from asgiref.sync import sync_to_async
from temporalio import activity

from .contracts import (
    TeamRunInputV1,
    TeamRunRecoveryV1,
    TeamRunResultV1,
    TeamRunTerminalV1,
)
from .names import (
    FINALIZE_RUNTIME_PROBE_TERMINAL_ACTIVITY_V1,
    MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1,
    PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1,
    RECORD_RUNTIME_PROBE_RECOVERY_ACTIVITY_V1,
    RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1,
)

RUNTIME_PROBE_RECOVERY_HEARTBEAT_INTERVAL_SECONDS = 0.2


def _load_team_runtime_services() -> ModuleType:
    # This import is deliberately inside the Activity adapter. Workflow modules stay Django-free.
    from team_runtime import services

    return services


@activity.defn(name=MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1)
async def mark_runtime_probe_started(run_input: TeamRunInputV1) -> bool:
    services = _load_team_runtime_services()
    await sync_to_async(services.mark_runtime_probe_started, thread_sensitive=True)(
        run_input=run_input
    )
    return True


@activity.defn(name=PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1)
async def persist_runtime_probe_result(result: TeamRunResultV1) -> bool:
    services = _load_team_runtime_services()
    await sync_to_async(services.persist_runtime_probe_result, thread_sensitive=True)(result=result)
    return True


@activity.defn(name=FINALIZE_RUNTIME_PROBE_TERMINAL_ACTIVITY_V1)
async def finalize_runtime_probe_terminal(terminal: TeamRunTerminalV1) -> str:
    services = _load_team_runtime_services()
    return await sync_to_async(
        services.finalize_runtime_probe_terminal,
        thread_sensitive=True,
    )(terminal=terminal)


@activity.defn(name=RECORD_RUNTIME_PROBE_RECOVERY_ACTIVITY_V1)
async def record_runtime_probe_recovery(recovery: TeamRunRecoveryV1) -> int:
    services = _load_team_runtime_services()
    return await sync_to_async(
        services.record_runtime_probe_recovery,
        thread_sensitive=True,
    )(recovery=recovery)


@activity.defn(name=RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1)
async def runtime_probe_recovery_delay(run_input: TeamRunInputV1) -> int:
    """Hold a probe in a heartbeat-visible, zero-side-effect Activity."""

    requested_delay = run_input.recovery_delay_seconds
    if requested_delay <= 0:
        return 0

    remaining = float(requested_delay)
    heartbeat_details = activity.info().heartbeat_details
    if heartbeat_details:
        latest = heartbeat_details[-1]
        if isinstance(latest, Mapping) and latest.get("team_run_id") == run_input.team_run_id:
            try:
                heartbeat_remaining = float(latest.get("remaining_seconds", remaining))
            except (TypeError, ValueError):
                heartbeat_remaining = remaining
            remaining = min(remaining, max(0.0, heartbeat_remaining))

    loop = asyncio.get_running_loop()
    deadline = loop.time() + remaining
    while True:
        remaining = max(0.0, deadline - loop.time())
        activity.heartbeat(
            {
                "schema_version": "showra.growth.runtime-probe-recovery-heartbeat.v1",
                "team_run_id": run_input.team_run_id,
                "remaining_seconds": round(remaining, 3),
            }
        )
        if remaining <= 0:
            return max(0, activity.info().attempt - 1)
        await asyncio.sleep(min(RUNTIME_PROBE_RECOVERY_HEARTBEAT_INTERVAL_SECONDS, remaining))


RUNTIME_PROBE_PERSISTENCE_ACTIVITIES = (
    mark_runtime_probe_started,
    persist_runtime_probe_result,
    finalize_runtime_probe_terminal,
    record_runtime_probe_recovery,
)

RUNTIME_PROBE_ACTIVITIES = (
    *RUNTIME_PROBE_PERSISTENCE_ACTIVITIES,
    runtime_probe_recovery_delay,
)
