"""Run the dedicated receipt-bound direct-review SourceVerifier Worker."""

from __future__ import annotations

import asyncio
import os
import signal

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from pydantic_ai.models.function import FunctionModel

from growth_runtime.canonical_direct_review_source_verifier_agents import (
    canonical_direct_review_source_verifier_agent_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_django_port import (
    DjangoCanonicalDirectReviewRuntimePortV1,
)
from growth_runtime.canonical_direct_review_source_verifier_model_binding import (
    assert_canonical_direct_review_agent_model_v1,
    canonical_direct_review_model_manifest_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime import (
    assert_canonical_direct_review_runtime_registry_v1,
    build_canonical_direct_review_worker_v1,
    connect_canonical_direct_review_runtime_client_v1,
)
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.llm import (
    is_approved_live_llm_provider,
    llm_model,
    llm_provider,
)

FORBIDDEN_PROVIDER_ENABLE_ENVIRONMENT_NAMES = (
    "GROWTH_LIVE_SEARCH_PROVIDER",
    "GROWTH_SMTP_ENABLED",
    "GROWTH_SMTP_LIVE_SEND_ENABLED",
)


def enabled_forbidden_provider_environment_names() -> tuple[str, ...]:
    false_values = {"", "0", "false", "no", "off"}
    return tuple(
        name
        for name in FORBIDDEN_PROVIDER_ENABLE_ENVIRONMENT_NAMES
        if os.environ.get(name, "").strip().lower() not in false_values
    )


def _assert_approved_model() -> None:
    manifest = canonical_direct_review_model_manifest_v1(require_approved_live_model=True)
    model = canonical_direct_review_source_verifier_agent_v1.model
    if (
        not is_approved_live_llm_provider(manifest.provider)
        or isinstance(model, FunctionModel)
        or model.__class__.__module__.startswith("pydantic_ai.models.test")
    ):
        raise RuntimeError(
            "CANONICAL_DIRECT_REVIEW_APPROVED_MODEL_REQUIRED: production direct review "
            "requires one approved real model; FunctionModel/TestModel is forbidden"
        )
    assert_canonical_direct_review_agent_model_v1(
        manifest,
        model=model,
        require_approved_live_model=True,
    )


class Command(BaseCommand):
    help = (
        "Run the dedicated LIVE canonical direct-review SourceVerifier Worker; "
        "exactly one model request, zero tools/providers/pages/channels/sends."
    )

    def handle(self, *args: object, **options: object) -> None:
        del args, options
        forbidden = enabled_forbidden_provider_environment_names()
        if forbidden:
            raise CommandError(
                "canonical direct-review Worker refuses Search/channel/send settings: "
                + ", ".join(forbidden)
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
                task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
            )
            assert_canonical_direct_review_runtime_registry_v1()
            _assert_approved_model()
            port = DjangoCanonicalDirectReviewRuntimePortV1()
        except (RuntimeConfigurationError, RuntimeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            "Starting canonical direct-review SourceVerifier Worker "
            f"namespace={runtime_settings.namespace} "
            f"task_queue={runtime_settings.task_queue} "
            f"llm_provider={llm_provider()} llm_model={llm_model()} "
            "model_requests_per_run=1 tools=0 search_providers=0 "
            "source_fetch_providers=0 page_providers=0 channel_providers=0 "
            "provider_sends=0 customer_side_effects=0"
        )
        try:
            asyncio.run(self._run(runtime_settings, port=port))
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("direct-review Worker stopped."))

    @staticmethod
    async def _run(
        runtime_settings: RuntimeConnectionSettings,
        *,
        port: DjangoCanonicalDirectReviewRuntimePortV1,
    ) -> None:
        client = await connect_canonical_direct_review_runtime_client_v1(
            address=runtime_settings.address,
            namespace=runtime_settings.namespace,
        )
        worker = build_canonical_direct_review_worker_v1(
            client,
            port=port,
            task_queue=runtime_settings.task_queue,
        )
        await _run_worker(worker)


async def _run_worker(worker) -> None:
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
        done, _pending = await asyncio.wait(
            {worker_task, shutdown_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if shutdown_task in done and not worker_task.done():
            await worker.shutdown()
        await worker_task
    finally:
        shutdown_task.cancel()
        await asyncio.gather(shutdown_task, return_exceptions=True)
        if not worker_task.done():
            worker_task.cancel()
        await asyncio.gather(worker_task, return_exceptions=True)
        for process_signal in installed_signals:
            loop.remove_signal_handler(process_signal)


__all__ = [
    "Command",
    "FORBIDDEN_PROVIDER_ENABLE_ENVIRONMENT_NAMES",
    "enabled_forbidden_provider_environment_names",
]
