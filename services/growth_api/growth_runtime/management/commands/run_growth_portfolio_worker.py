from __future__ import annotations

import asyncio
import os
import signal

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.company_runtime import (
    assert_company_offline_replay_registry,
    build_django_company_offline_replay_worker,
    connect_company_runtime_client,
)
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings

CREDENTIAL_MARKERS = (
    "API_KEY",
    "ACCESS_KEY",
    "PRIVATE_KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTHORIZATION",
    "BEARER",
    "COOKIE",
)


def unsafe_worker_environment_names() -> tuple[str, ...]:
    return tuple(
        sorted(
            name
            for name, value in os.environ.items()
            if value and any(marker in name.upper() for marker in CREDENTIAL_MARKERS)
        )
    )


class Command(BaseCommand):
    help = (
        "Run the complete Slice 2/3 DRY_RUN/OFFLINE_REPLAY company Worker on "
        "one isolated task queue with the sealed simulation Provider registry."
    )

    def handle(self, *args: object, **options: object) -> None:
        unsafe_names = unsafe_worker_environment_names()
        if unsafe_names:
            raise CommandError(
                "Company OFFLINE_REPLAY Worker refuses credential-bearing environment "
                "variables: " + ", ".join(unsafe_names)
            )
        call_command(
            "check_growth_mode_isolation",
            expected_mode="DRY_RUN",
            expected_role="showra_growth_dry_run",
        )
        try:
            configured = RuntimeConnectionSettings.from_environment()
            runtime_settings = RuntimeConnectionSettings(
                address=configured.address,
                namespace=configured.namespace,
                task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
            )
            assert_company_offline_replay_registry()
        except (RuntimeConfigurationError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            "Starting Growth Company Worker "
            f"namespace={runtime_settings.namespace} "
            f"task_queue={runtime_settings.task_queue} "
            "providers=simulation-only external_side_effects=0"
        )
        try:
            asyncio.run(self._run(runtime_settings))
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Growth Company Worker stopped."))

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
