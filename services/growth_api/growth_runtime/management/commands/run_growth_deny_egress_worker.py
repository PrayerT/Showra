"""Run the formal Company Worker inside the SQLite deny-egress acceptance image."""

from __future__ import annotations

import asyncio
import signal

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.company_runtime import (
    assert_company_offline_replay_registry,
    build_django_company_offline_replay_worker,
    connect_company_runtime_client,
)
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.deny_egress import DenyEgressAssertionError, assert_deny_egress_runtime
from growth_runtime.management.commands.run_growth_portfolio_worker import (
    unsafe_worker_environment_names,
)


class Command(BaseCommand):
    help = (
        "Run the formal DRY_RUN Company Worker in the complementary SQLite "
        "OS-level deny-egress acceptance image."
    )

    def handle(self, *args: object, **options: object) -> None:
        if connection.vendor != "sqlite" or str(connection.settings_dict["NAME"]) == ":memory:":
            raise CommandError(
                "The deny-egress Worker requires a file-backed ephemeral SQLite database."
            )
        unsafe_names = unsafe_worker_environment_names()
        if unsafe_names:
            raise CommandError(
                "Deny-egress Worker refuses credential-bearing environment variables: "
                + ", ".join(unsafe_names)
            )
        try:
            assert_deny_egress_runtime()
            configured = RuntimeConnectionSettings.from_environment()
            if configured.task_queue != COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1:
                raise RuntimeConfigurationError(
                    "deny-egress Worker must use the sealed Company OFFLINE_REPLAY task queue"
                )
            assert_company_offline_replay_registry()
        except (DenyEgressAssertionError, RuntimeConfigurationError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            "Starting formal Growth Company Worker "
            f"namespace={configured.namespace} task_queue={configured.task_queue} "
            "database=ephemeral-sqlite providers=simulation-only external_side_effects=0"
        )
        try:
            asyncio.run(self._run(configured))
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Deny-egress Company Worker stopped."))

    @staticmethod
    async def _run(runtime_settings: RuntimeConnectionSettings) -> None:
        client = await connect_company_runtime_client(
            address=runtime_settings.address,
            namespace=runtime_settings.namespace,
        )
        worker = build_django_company_offline_replay_worker(
            client,
            task_queue=runtime_settings.task_queue,
        )
        loop = asyncio.get_running_loop()
        shutdown_requested = asyncio.Event()
        installed_signals: list[signal.Signals] = []
        for process_signal in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(process_signal, shutdown_requested.set)
            except (NotImplementedError, RuntimeError):
                continue
            installed_signals.append(process_signal)

        if not installed_signals:
            await worker.run()
            return

        worker_task = asyncio.create_task(worker.run())
        shutdown_task = asyncio.create_task(shutdown_requested.wait())
        try:
            done, _ = await asyncio.wait(
                {worker_task, shutdown_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if shutdown_task in done and not worker_task.done():
                await worker.shutdown()
            await worker_task
        finally:
            shutdown_task.cancel()
            await asyncio.gather(shutdown_task, return_exceptions=True)
            for process_signal in installed_signals:
                loop.remove_signal_handler(process_signal)
