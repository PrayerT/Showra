"""Run Supervisor, Catalog product-truth, and bounded Agent Team pollers."""

from __future__ import annotations

import asyncio
import os
import signal
from typing import Any

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_research_supervisor_runtime import (
    LiveResearchProductionPortUnavailable,
    LiveResearchRuntimeWorkersV1,
    assert_approved_live_research_models_v1,
    assert_live_research_supervisor_registry_v1,
    build_django_live_research_discovery_round_port_v2,
    build_django_live_research_team_port_v2,
    build_django_source_verifier_port_v3,
    build_live_research_runtime_workers_v1,
    connect_live_research_runtime_client_v1,
)
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.llm import llm_model, llm_provider

BUSINESS_PROVIDER_ENABLE_ENVIRONMENT_NAMES = (
    "GROWTH_LIVE_SEARCH_PROVIDER",
    "GROWTH_SMTP_ENABLED",
    "GROWTH_SMTP_LIVE_SEND_ENABLED",
    "GROWTH_LIVE_SHADOW_BROKER_DATABASE_URL",
)


def enabled_business_provider_environment_names() -> tuple[str, ...]:
    false_values = {"", "0", "false", "no", "off"}
    return tuple(
        name
        for name in BUSINESS_PROVIDER_ENABLE_ENVIRONMENT_NAMES
        if os.environ.get(name, "").strip().lower() not in false_values
    )


class Command(BaseCommand):
    help = (
        "Run the Agent-led LIVE research Supervisor, Catalog-read ProductTruth, "
        "bounded official Search/SourceFetch, and TeamRun V2 workers with no send Provider."
    )

    def handle(self, *args: object, **options: object) -> None:
        enabled_provider_names = enabled_business_provider_environment_names()
        if enabled_provider_names:
            raise CommandError(
                "LIVE research proposal Worker refuses business Provider/send settings: "
                + ", ".join(enabled_provider_names)
            )
        call_command(
            "check_growth_mode_isolation",
            expected_mode="LIVE",
            expected_role="showra_growth_live",
        )
        try:
            configured = RuntimeConnectionSettings.from_environment()
            runtime_settings = RuntimeConnectionSettings(
                address=configured.address,
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            )
            assert_live_research_supervisor_registry_v1()
            assert_approved_live_research_models_v1()
            team_port = build_django_live_research_team_port_v2()
            discovery_round_port = build_django_live_research_discovery_round_port_v2()
            source_verifier_port = build_django_source_verifier_port_v3()
        except (
            LiveResearchProductionPortUnavailable,
            RuntimeConfigurationError,
            RuntimeError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            "Starting Agent-led LIVE research Worker "
            f"namespace={runtime_settings.namespace} "
            f"root_task_queue={runtime_settings.task_queue} "
            f"llm_provider={llm_provider()} llm_model={llm_model()} "
            "product_truth_task_queue=showra-growth-live-research-product-truth-v1 "
            "child_task_queue=showra-growth-live-research-team-v2 "
            "source_verifier_task_queue=showra-growth-source-verifier-live-v3 "
            "catalog_read_provider=1 official_search_provider=1 "
            "official_source_fetch_provider=1 provider_sends=0 "
            "customer_side_effects=0"
        )
        try:
            asyncio.run(
                self._run(
                    runtime_settings,
                    team_port=team_port,
                    discovery_round_port=discovery_round_port,
                    source_verifier_port=source_verifier_port,
                )
            )
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("LIVE research Worker stopped."))

    @staticmethod
    async def _run(
        runtime_settings: RuntimeConnectionSettings,
        *,
        team_port: Any,
        discovery_round_port: Any,
        source_verifier_port: Any,
    ) -> None:
        client = await connect_live_research_runtime_client_v1(
            address=runtime_settings.address,
            namespace=runtime_settings.namespace,
        )
        workers = build_live_research_runtime_workers_v1(
            client,
            team_port=team_port,
            discovery_round_port=discovery_round_port,
            source_verifier_port=source_verifier_port,
        )
        await _run_worker_set(workers)


async def _run_worker_set(workers: LiveResearchRuntimeWorkersV1) -> None:
    loop = asyncio.get_running_loop()
    shutdown_requested = asyncio.Event()
    installed_signals: list[signal.Signals] = []
    for process_signal in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(process_signal, shutdown_requested.set)
        except (NotImplementedError, RuntimeError):
            continue
        installed_signals.append(process_signal)

    worker_tasks = tuple(asyncio.create_task(worker.run()) for worker in workers.workers)
    shutdown_task = asyncio.create_task(shutdown_requested.wait())
    try:
        done, _ = await asyncio.wait(
            {*worker_tasks, shutdown_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        shutdown_won = shutdown_task in done
        if shutdown_won:
            await asyncio.gather(
                *(worker.shutdown() for worker in workers.workers),
            )
        else:
            # One poller failed or exited. Stop its sibling before propagating
            # the first result; a half-alive root/child pair is never healthy.
            await asyncio.gather(
                *(worker.shutdown() for worker in workers.workers),
                return_exceptions=True,
            )
        results = await asyncio.gather(*worker_tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        if not shutdown_won:
            raise RuntimeError("one LIVE research Temporal poller exited unexpectedly")
    finally:
        shutdown_task.cancel()
        await asyncio.gather(shutdown_task, return_exceptions=True)
        for task in worker_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*worker_tasks, return_exceptions=True)
        for process_signal in installed_signals:
            loop.remove_signal_handler(process_signal)


__all__ = [
    "BUSINESS_PROVIDER_ENABLE_ENVIRONMENT_NAMES",
    "Command",
    "enabled_business_provider_environment_names",
]
