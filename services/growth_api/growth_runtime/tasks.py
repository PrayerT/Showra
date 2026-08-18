"""Short Celery dispatch tasks owned by the Growth runtime.

Celery may deliver the durable command more than once.  PostgreSQL freezes one
TeamRun/Workflow ID per Journey version and Temporal follows that existing
execution; the Agent and all page Activities still run only in Temporal.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

from celery import shared_task
from django.conf import settings


@shared_task(name="growth.runtime.reconcile_official_canonical_sink_readiness")
def reconcile_official_canonical_sink_readiness_task(limit: int = 25) -> dict[str, int]:
    """Record only fail-closed official→canonical readiness receipts."""

    if not settings.GROWTH_OFFICIAL_CANONICAL_SINK_READINESS_ENABLED:
        return {
            "candidate_count": 0,
            "recorded_count": 0,
            "blocked_count": 0,
            "failed_count": 0,
            "canonical_write_count": 0,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "provider_call_count": 0,
            "model_request_count": 0,
            "customer_side_effect_count": 0,
        }
    from .live_research_official_canonical_sink_django_port import (
        reconcile_pending_official_canonical_evidence_sink_readiness_v1,
    )

    return reconcile_pending_official_canonical_evidence_sink_readiness_v1(limit=limit)


@shared_task(name="growth.runtime.dispatch_live_page_content")
def dispatch_live_page_content_task(
    organization_id: str,
    journey_id: str,
) -> dict[str, object]:
    """Submit a qualified Journey to Temporal; never run the Agent in Celery."""

    if not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        raise RuntimeError(
            "LIVE_PAGE_CONTENT_DISABLED: deployment has not enabled the private-page lane"
        )

    # Lazy imports keep ordinary Celery startup from loading the LIVE model or
    # Temporal Workflow when this independently gated lane is disabled.
    from .config import RuntimeConnectionSettings
    from .live_page_content_dispatcher import prepare_and_dispatch_live_page_content_v1
    from .live_page_content_runtime import connect_live_page_content_runtime_client_v1
    from .live_shadow_names import LIVE_SHADOW_NAMESPACE_V1

    async def dispatch():
        configured = RuntimeConnectionSettings.from_environment()
        client = await connect_live_page_content_runtime_client_v1(
            address=configured.address,
            namespace=LIVE_SHADOW_NAMESPACE_V1,
        )
        return await prepare_and_dispatch_live_page_content_v1(
            client=client,
            organization_id=UUID(organization_id),
            journey_id=UUID(journey_id),
        )

    try:
        receipt = asyncio.run(dispatch())
    except Exception:
        from .live_page_content_dispatcher import (
            settle_live_page_content_dispatch_failure_v1,
        )

        settle_live_page_content_dispatch_failure_v1(
            organization_id=UUID(organization_id),
            journey_id=UUID(journey_id),
        )
        raise
    return {
        "organization_id": receipt.organization_id,
        "journey_ref": receipt.journey_ref,
        "team_run_id": receipt.team_run_id,
        "workflow_id": receipt.workflow_id,
        "first_execution_run_id": receipt.first_execution_run_id,
        "prepared_run_created": receipt.prepared_run_created,
        "temporal_command": receipt.temporal_command,
        "agent_executed_in_dispatcher": False,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


@shared_task(name="growth.runtime.dispatch_controlled_private_page_content")
def dispatch_controlled_private_page_content_task(
    organization_id: str,
    case_id: str,
) -> dict[str, object]:
    """Submit a PageCase to its dedicated Temporal Agent; never run it here."""

    if not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        raise RuntimeError(
            "LIVE_PAGE_CONTENT_DISABLED: deployment has not enabled the private-page lane"
        )
    from .controlled_private_page_content_dispatch_operation import (
        CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY,
        preflight_controlled_private_page_content_dispatch_v1,
    )

    exact = preflight_controlled_private_page_content_dispatch_v1(
        organization_id=organization_id,
        case_id=case_id,
    )
    if exact.state == CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY:
        return {
            "organization_id": f"organization:{exact.organization_id}",
            "page_case_ref": exact.page_case_ref,
            "team_run_id": exact.team_run_ref,
            "workflow_id": exact.workflow_id,
            "first_execution_run_id": exact.first_execution_run_id,
            "prepared_run_created": False,
            "temporal_dispatch_call_count": 0,
            "agent_executed_in_dispatcher": False,
            "provider_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
    from .config import RuntimeConnectionSettings
    from .controlled_private_page_content_dispatcher import (
        prepare_and_dispatch_controlled_private_page_content_v1,
    )
    from .live_page_content_runtime import connect_live_page_content_runtime_client_v1
    from .live_shadow_names import LIVE_SHADOW_NAMESPACE_V1

    async def dispatch():
        configured = RuntimeConnectionSettings.from_environment()
        client = await connect_live_page_content_runtime_client_v1(
            address=configured.address,
            namespace=LIVE_SHADOW_NAMESPACE_V1,
        )
        return await prepare_and_dispatch_controlled_private_page_content_v1(
            client=client,
            organization_id=UUID(organization_id),
            case_id=UUID(case_id),
        )

    receipt = asyncio.run(dispatch())
    return {
        "organization_id": receipt.organization_id,
        "page_case_ref": receipt.page_case_ref,
        "team_run_id": receipt.team_run_id,
        "workflow_id": receipt.workflow_id,
        "first_execution_run_id": receipt.first_execution_run_id,
        "prepared_run_created": receipt.prepared_run_created,
        "temporal_dispatch_call_count": receipt.temporal_dispatch_call_count,
        "agent_executed_in_dispatcher": False,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


@shared_task(name="growth.runtime.drain_controlled_private_page_disable_outbox")
def drain_controlled_private_page_disable_outbox_task(
    outbox_id: str,
) -> dict[str, object]:
    """Apply one durable private-preview disable intent through Catalog."""

    from journeys.controlled_private_page_services import (
        drain_controlled_private_page_disable_outbox,
    )
    from journeys.models import (
        ControlledPrivatePageDisableOutbox,
        ControlledPrivatePageDisableStatus,
    )
    from providers.catalog_showra_page import catalog_showra_page_provider_from_settings
    from providers.contracts import ExecutionMode as ProviderExecutionMode

    outbox = (
        ControlledPrivatePageDisableOutbox.objects.select_related(
            "page_case__portfolio_snapshot__catalog_organization_link",
            "preview_version",
        )
        .only(
            "id",
            "organization_id",
            "page_case_id",
            "preview_version_id",
            "provider_page_version_ref",
            "reason_code",
            "attempt_count",
            "status",
            "page_case__portfolio_snapshot__catalog_organization_link__catalog_organization_id",
        )
        .get(id=UUID(outbox_id))
    )
    provider_call_count = 0 if outbox.status == ControlledPrivatePageDisableStatus.SUCCEEDED else 1
    catalog_link = outbox.page_case.portfolio_snapshot.catalog_organization_link
    provider = catalog_showra_page_provider_from_settings(
        catalog_organization_id=str(catalog_link.catalog_organization_id),
        execution_mode=ProviderExecutionMode.LIVE,
    )
    try:
        result = drain_controlled_private_page_disable_outbox(
            outbox_id=outbox.id,
            page_provider=provider,
        )
    finally:
        provider.close()
    outbox.refresh_from_db(fields=["attempt_count"])
    return {
        "organization_id": str(outbox.organization_id),
        "case_id": str(outbox.page_case_id),
        "preview_version_id": str(result.preview_version_id),
        "outbox_id": str(result.outbox_id),
        "provider_page_version_ref": outbox.provider_page_version_ref,
        "reason_code": outbox.reason_code,
        "local_status": result.local_status,
        "provider_disabled": result.provider_disabled,
        "attempt_count": outbox.attempt_count,
        "provider_call_count": provider_call_count,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


@shared_task(name="growth.runtime.reconcile_controlled_private_page_disable_outboxes")
def reconcile_controlled_private_page_disable_outboxes_task(
    limit: int = 50,
) -> dict[str, int]:
    """Repair a lost Celery publish from the durable disable ledger."""

    from journeys.controlled_private_page_services import (
        select_due_controlled_private_page_disable_outbox_ids,
    )

    due_ids = select_due_controlled_private_page_disable_outbox_ids(
        limit=limit,
    )
    for outbox_id in due_ids:
        drain_controlled_private_page_disable_outbox_task.delay(str(outbox_id))
    return {
        "examined_outbox_count": len(due_ids),
        "enqueued_disable_count": len(due_ids),
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


@shared_task(name="growth.runtime.reconcile_live_page_content_orphans")
def reconcile_live_page_content_orphans_task(limit: int = 50) -> dict[str, int]:
    """Run bounded orphan-disable reconciliation; never create or publish."""

    if not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        return {
            "examined_run_count": 0,
            "reconciled_journey_count": 0,
            "disabled_orphan_count": 0,
            "unresolved_operation_count": 0,
            "provider_call_count": 0,
            "provider_disable_call_count": 0,
            "provider_create_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
    from .live_page_content_production import reconcile_failed_live_page_content_runs_v1

    return reconcile_failed_live_page_content_runs_v1(limit=limit)


@shared_task(name="growth.runtime.reconcile_live_page_content_lifecycle")
def reconcile_live_page_content_lifecycle_task(limit: int = 50) -> dict[str, int]:
    """Disable expired or authority-invalid READY pages; never create or publish."""

    if not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        return {
            "examined_page_count": 0,
            "disabled_page_count": 0,
            "unresolved_page_count": 0,
            "provider_call_count": 0,
            "provider_disable_call_count": 0,
            "provider_create_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
    from .live_page_content_production import reconcile_live_page_content_lifecycle_v1

    return reconcile_live_page_content_lifecycle_v1(limit=limit)


@shared_task(name="growth.runtime.reconcile_pending_live_page_content_dispatches")
def reconcile_pending_live_page_content_dispatches_task(limit: int = 50) -> dict[str, int]:
    """Repair lost broker publishes without executing an Agent in Celery."""

    if not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        return {
            "examined_journey_count": 0,
            "enqueued_dispatch_count": 0,
            "already_dispatched_count": 0,
            "missing_team_run_count": 0,
            "prepared_without_receipt_count": 0,
            "enqueue_failure_count": 0,
            "agent_execution_count": 0,
            "provider_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
    from .live_page_content_dispatcher import (
        reconcile_pending_live_page_content_dispatches_v1,
    )

    return reconcile_pending_live_page_content_dispatches_v1(
        enqueue=dispatch_live_page_content_task.delay,
        limit=limit,
    )


@shared_task(name="growth.runtime.dispatch_downstream_target")
def dispatch_downstream_target_task(intent_id: str) -> dict[str, object]:
    """Drain one staged downstream-target intent into Temporal.

    The workflow only runs the deterministic evaluate Activity; Celery never
    fetches a page, runs the match model, or writes the Growth ledger here.
    """

    if not settings.GROWTH_DOWNSTREAM_TARGET_ENABLED:
        raise RuntimeError(
            "DOWNSTREAM_TARGET_DISABLED: deployment has not enabled the downstream-target lane"
        )

    from market_research.downstream_target_dispatch_services import (
        mark_downstream_target_dispatch_dispatched,
        mark_downstream_target_dispatch_failed,
    )
    from market_research.models import (
        DownstreamTargetDispatchIntent,
        DownstreamTargetDispatchStatus,
    )

    from .config import RuntimeConnectionSettings
    from .downstream_target_dispatch_operation import (
        load_downstream_target_run_input_v1,
    )
    from .downstream_target_dispatcher import (
        DownstreamTargetDispatcherV1,
        downstream_target_workflow_id,
    )
    from .downstream_target_runtime import connect_downstream_target_runtime_client_v1
    from .live_shadow_names import LIVE_SHADOW_NAMESPACE_V1

    intent = DownstreamTargetDispatchIntent.objects.get(id=UUID(intent_id))
    if intent.status == DownstreamTargetDispatchStatus.DISPATCHED:
        return {
            "intent_id": str(intent.id),
            "organization_id": str(intent.organization_id),
            "workflow_id": intent.workflow_id,
            "first_execution_run_id": intent.first_execution_run_id,
            "temporal_dispatch_call_count": 0,
            "agent_executed_in_dispatcher": False,
            "provider_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }

    run_input = load_downstream_target_run_input_v1(intent.run_input)
    expected_workflow_id = downstream_target_workflow_id(run_input)
    if expected_workflow_id != intent.workflow_id:
        raise RuntimeError("DOWNSTREAM_TARGET_DISPATCH_WORKFLOW_ID_MISMATCH")

    async def dispatch() -> str:
        configured = RuntimeConnectionSettings.from_environment()
        client = await connect_downstream_target_runtime_client_v1(
            address=configured.address,
            namespace=LIVE_SHADOW_NAMESPACE_V1,
        )
        try:
            dispatcher = DownstreamTargetDispatcherV1(client)
            handle = await dispatcher.start_run(run_input)
            return await dispatcher.resolve_first_execution_run_id(
                handle,
                expected_workflow_id=expected_workflow_id,
            )
        finally:
            await client.close()

    try:
        first_run_id = asyncio.run(dispatch())
    except Exception as exc:
        mark_downstream_target_dispatch_failed(
            intent_id=UUID(intent_id),
            error_code=str(exc)[:120] or type(exc).__name__,
        )
        raise

    mark_downstream_target_dispatch_dispatched(
        intent_id=UUID(intent_id),
        first_execution_run_id=first_run_id,
    )
    return {
        "intent_id": str(intent.id),
        "organization_id": run_input.organization_id,
        "candidate_observation_id": run_input.candidate_observation_id,
        "workflow_id": expected_workflow_id,
        "first_execution_run_id": first_run_id,
        "temporal_command": "START_OR_FOLLOW",
        "agent_executed_in_dispatcher": False,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


def _load_callable(path: str):
    """Resolve a "module.attr" string into a callable (fail-closed on any error)."""
    module_name, _, attr_name = path.partition(".")
    if not module_name or not attr_name:
        raise RuntimeError("DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY_INVALID")
    import importlib

    module = importlib.import_module(module_name)
    return getattr(module, attr_name)


@shared_task(name="growth.runtime.discover_downstream_targets")
def discover_downstream_targets_task(
    search_term: str,
    organization_id: str,
    platform: str = "GONGCHANG",
) -> dict[str, int]:
    """Search a directory-selected source and enqueue downstream evaluation.

    The candidate -> SearchCandidateObservation ledger step is produced by the
    injected candidate factory.  When ``GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY``
    ("module.attr") is empty, the source is selected from the research source
    directory (源目录) by the active Study's industry, then mapped to that
    source's candidate factory — instead of hard-coding one source.
    """

    if not settings.GROWTH_DOWNSTREAM_TARGET_ENABLED:
        raise RuntimeError(
            "DOWNSTREAM_TARGET_DISABLED: deployment has not enabled the downstream-target lane"
        )

    from .downstream_target_discovery import discover_downstream_targets_v1

    factory_path = settings.GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY
    if factory_path:
        candidate_factory = _load_callable(factory_path)(
            organization_id=organization_id,
            search_term=search_term,
        )
    else:
        from market_research.b2b_directory_discovery_ledger import (
            resolve_downstream_candidate_factory,
        )

        candidate_factory = resolve_downstream_candidate_factory(
            organization_id=organization_id,
            search_term=search_term,
        )

    intents = discover_downstream_targets_v1(
        search_term,
        organization_id=organization_id,
        candidate_factory=candidate_factory,
        enqueue=dispatch_downstream_target_task.delay,
        platform=platform,
    )
    return {
        "candidate_count": len(intents),
        "enqueued_count": len(intents),
        "agent_execution_count": 0,
        "provider_call_count": 1,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


@shared_task(name="growth.runtime.reconcile_downstream_target_dispatches")
def reconcile_downstream_target_dispatches_task(limit: int = 50) -> dict[str, int]:
    """Repair lost dispatch publishes; never execute the chain in Celery."""

    if not settings.GROWTH_DOWNSTREAM_TARGET_ENABLED:
        return {
            "examined_intent_count": 0,
            "enqueued_dispatch_count": 0,
            "agent_execution_count": 0,
            "provider_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
    from market_research.downstream_target_dispatch_services import (
        select_due_downstream_target_dispatch_ids,
    )

    due_ids = select_due_downstream_target_dispatch_ids(limit=limit)
    for intent_id in due_ids:
        dispatch_downstream_target_task.delay(str(intent_id))
    return {
        "examined_intent_count": len(due_ids),
        "enqueued_dispatch_count": len(due_ids),
        "agent_execution_count": 0,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


__all__ = [
    "discover_downstream_targets_task",
    "dispatch_downstream_target_task",
    "drain_controlled_private_page_disable_outbox_task",
    "dispatch_controlled_private_page_content_task",
    "dispatch_live_page_content_task",
    "reconcile_downstream_target_dispatches_task",
    "reconcile_official_canonical_sink_readiness_task",
    "reconcile_controlled_private_page_disable_outboxes_task",
    "reconcile_live_page_content_orphans_task",
    "reconcile_live_page_content_lifecycle_task",
    "reconcile_pending_live_page_content_dispatches_task",
]
