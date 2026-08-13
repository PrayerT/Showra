"""Run the dedicated qualified-Journey ContentSpecialist Worker."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import signal
from urllib.parse import urlparse
from uuid import UUID

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from pydantic_ai.models.function import FunctionModel

from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.controlled_private_page_content_agents import (
    controlled_private_page_content_specialist_agent_v1,
)
from growth_runtime.controlled_private_page_content_production import (
    DjangoControlledPrivatePageContentRuntimePortV1,
)
from growth_runtime.controlled_private_page_model_manifest import (
    controlled_private_page_model_manifest_hash_v1,
    current_controlled_private_page_model_manifest_v1,
)
from growth_runtime.live_page_content_agents import live_page_content_specialist_agent_v1
from growth_runtime.live_page_content_names import LIVE_PAGE_CONTENT_TASK_QUEUE_V1
from growth_runtime.live_page_content_production import DjangoLivePageContentRuntimePortV1
from growth_runtime.live_page_content_runtime import (
    assert_live_page_content_runtime_registry_v1,
    build_live_page_content_worker_v1,
    connect_live_page_content_runtime_client_v1,
)
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.llm import (
    is_approved_live_llm_provider,
    llm_model,
    llm_provider,
)
from providers.catalog_showra_page import catalog_showra_page_provider_from_settings
from providers.contracts import ExecutionMode as ProviderExecutionMode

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
    provider = llm_provider()
    controlled_manifest = current_controlled_private_page_model_manifest_v1()
    models = (
        live_page_content_specialist_agent_v1.model,
        controlled_private_page_content_specialist_agent_v1.model,
    )
    if (
        not is_approved_live_llm_provider(provider)
        or controlled_manifest.approval_scope != "APPROVED_LIVE"
        or controlled_manifest.provider != provider
        or controlled_manifest.model_name != llm_model()
        or getattr(
            controlled_private_page_content_specialist_agent_v1.model,
            "model_name",
            "",
        )
        != controlled_manifest.model_name
        or any(
            isinstance(model, FunctionModel)
            or model.__class__.__module__.startswith("pydantic_ai.models.test")
            for model in models
        )
    ):
        raise RuntimeError(
            "LIVE_PAGE_CONTENT_APPROVED_MODEL_REQUIRED: production page content "
            "requires an approved real model; offline FunctionModel/TestModel is forbidden"
        )


def _assert_showroom_origin() -> None:
    value = settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise RuntimeError("LIVE_PAGE_CONTENT_SHOWROOM_ORIGIN_INVALID") from exc
    normalized_hostname = hostname.lower() if hostname else ""
    placeholder_domains = ("example.com", "example.org", "example.net")
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
        or normalized_hostname.endswith((".invalid", ".test", ".localhost"))
        or normalized_hostname in {"localhost", "localhost.localdomain"}
        or any(
            normalized_hostname == domain or normalized_hostname.endswith(f".{domain}")
            for domain in placeholder_domains
        )
        or (port is not None and not 1 <= port <= 65_535)
    ):
        raise RuntimeError("LIVE_PAGE_CONTENT_SHOWROOM_ORIGIN_INVALID")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return
    if not address.is_global:
        raise RuntimeError("LIVE_PAGE_CONTENT_SHOWROOM_ORIGIN_INVALID")


def _assert_production_bindings() -> None:
    if not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        raise RuntimeError(
            "LIVE_PAGE_CONTENT_DISABLED: set GROWTH_LIVE_PAGE_CONTENT_ENABLED=true explicitly"
        )
    _assert_showroom_origin()
    # Construction performs complete URL/token/timeout validation and no I/O.
    provider = catalog_showra_page_provider_from_settings(
        catalog_organization_id=str(UUID(int=1)),
        execution_mode=ProviderExecutionMode.LIVE,
    )
    provider.close()


class Command(BaseCommand):
    help = (
        "Run the dedicated LIVE ContentSpecialist/private Showra page Worker; "
        "no Search, SourceFetch, channel, delivery, or send capability is registered."
    )

    def handle(self, *args: object, **options: object) -> None:
        forbidden = enabled_forbidden_provider_environment_names()
        if forbidden:
            raise CommandError(
                "LIVE page-content Worker refuses Search/channel/send settings: "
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
                task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
            )
            assert_live_page_content_runtime_registry_v1()
            _assert_approved_model()
            _assert_production_bindings()
            port = DjangoLivePageContentRuntimePortV1()
            controlled_page_port = DjangoControlledPrivatePageContentRuntimePortV1()
        except (RuntimeConfigurationError, RuntimeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        controlled_model_manifest_hash = controlled_private_page_model_manifest_hash_v1(
            current_controlled_private_page_model_manifest_v1()
        )
        self.stdout.write(
            "Starting qualified-Journey LIVE page-content Worker "
            f"namespace={runtime_settings.namespace} "
            f"task_queue={runtime_settings.task_queue} "
            f"llm_provider={llm_provider()} llm_model={llm_model()} "
            "controlled_model_manifest="
            f"{controlled_model_manifest_hash} "
            "content_specialist_agents=2 catalog_page_provider=1 "
            "search_providers=0 source_fetch_providers=0 channels=0 "
            "provider_sends=0 customer_side_effects=0"
        )
        try:
            asyncio.run(
                self._run(
                    runtime_settings,
                    port=port,
                    controlled_page_port=controlled_page_port,
                )
            )
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("LIVE page-content Worker stopped."))

    @staticmethod
    async def _run(
        runtime_settings: RuntimeConnectionSettings,
        *,
        port: DjangoLivePageContentRuntimePortV1,
        controlled_page_port: DjangoControlledPrivatePageContentRuntimePortV1,
    ) -> None:
        client = await connect_live_page_content_runtime_client_v1(
            address=runtime_settings.address,
            namespace=runtime_settings.namespace,
        )
        worker = build_live_page_content_worker_v1(
            client,
            port=port,
            controlled_page_port=controlled_page_port,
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
