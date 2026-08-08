import asyncio
import os
import signal

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.runtime import build_runtime_probe_worker, connect_runtime_client


class Command(BaseCommand):
    help = "Run the dedicated Showra Growth Temporal RUNTIME_PROBE Worker."

    def handle(self, *args: object, **options: object) -> None:
        unsafe_environment_names = sorted(
            name
            for name in os.environ
            if any(
                marker in name.upper()
                for marker in ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
            )
        )
        if unsafe_environment_names:
            raise CommandError(
                "RUNTIME_PROBE Worker refuses credential-bearing environment variables: "
                + ", ".join(unsafe_environment_names)
            )
        call_command(
            "check_growth_mode_isolation",
            expected_mode="DRY_RUN",
            expected_role="showra_growth_dry_run",
        )
        try:
            settings = RuntimeConnectionSettings.from_environment()
        except RuntimeConfigurationError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            f"Starting Growth Agent Worker namespace={settings.namespace} "
            f"task_queue={settings.task_queue}"
        )
        try:
            asyncio.run(self._run(settings))
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Growth Agent Worker stopped."))

    @staticmethod
    async def _run(settings: RuntimeConnectionSettings) -> None:
        client = await connect_runtime_client(settings)
        worker = build_runtime_probe_worker(client, task_queue=settings.task_queue)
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
                # shutdown() stops polling first, then applies the Worker's
                # graceful_shutdown_timeout to in-flight Activities.
                await worker.shutdown()
            await worker_task
        finally:
            shutdown_task.cancel()
            await asyncio.gather(shutdown_task, return_exceptions=True)
            for process_signal in installed_signals:
                loop.remove_signal_handler(process_signal)
