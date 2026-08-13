"""Production Activity port for Case-bound ContentSpecialist page generation."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import suppress

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from journeys.controlled_private_page_content_services import (
    load_accepted_controlled_private_page_content_plan,
    load_controlled_private_page_content_input,
    persist_controlled_private_page_content_plan,
)
from journeys.controlled_private_page_services import (
    close_controlled_private_page_preview,
    drain_controlled_private_page_disable_outbox,
    materialize_controlled_private_page,
)
from journeys.models import ControlledPrivatePageCase, ControlledPrivatePagePreviewVersion
from portfolio.models import CatalogLinkStatus
from providers.catalog_showra_page import catalog_showra_page_provider_from_settings
from providers.contracts import ExecutionMode as ProviderExecutionMode
from team_runtime.models import (
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)

from .controlled_private_page_content_contracts import (
    ControlledPrivatePageContentFailureReceiptV1,
    ControlledPrivatePageContentFailureRequestV1,
    ControlledPrivatePageContentRunInputV1,
    ControlledPrivatePageMaterializationReceiptV1,
    ControlledPrivatePageMaterializationRequestV1,
    ControlledPrivatePageProposalWriteV1,
)

ControlledPageProviderFactory = Callable[..., object]


def _uuid_ref(value: str, *, prefix: str) -> uuid.UUID:
    marker = f"{prefix}:"
    try:
        parsed = uuid.UUID(value.removeprefix(marker))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"invalid {prefix} ref") from exc
    if value != f"{marker}{parsed}":
        raise ValueError(f"non-canonical {prefix} ref")
    return parsed


class _CountingControlledPageProvider:
    def __init__(
        self,
        provider: object,
        *,
        organization_id: uuid.UUID,
        team_run_id: uuid.UUID,
    ) -> None:
        self._provider = provider
        self._organization_id = organization_id
        self._team_run_id = team_run_id
        self.provider_call_count = 0

    def _assert_run_active(self) -> None:
        if not TeamRun.objects.filter(
            id=self._team_run_id,
            organization_id=self._organization_id,
            status=TeamRunStatus.RUNNING,
        ).exists():
            raise RuntimeError("CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_TERMINAL")

    def capabilities(self):
        return self._provider.capabilities()

    def create_controlled_private_page(self, request):
        self._assert_run_active()
        self.provider_call_count += 1
        return self._provider.create_controlled_private_page(request)

    def publish(self, page_version_id: str):
        self._assert_run_active()
        self.provider_call_count += 1
        return self._provider.publish(page_version_id)

    def validate(self, page_version_id: str):
        self._assert_run_active()
        self.provider_call_count += 1
        return self._provider.validate(page_version_id)

    def disable(self, page_version_id: str, reason: str) -> None:
        self.provider_call_count += 1
        self._provider.disable(page_version_id, reason)


class DjangoControlledPrivatePageContentRuntimePortV1:
    """PostgreSQL/Catalog adapter; no Search, Channel, or send capability."""

    def __init__(
        self,
        *,
        page_provider_factory: ControlledPageProviderFactory | None = None,
    ) -> None:
        self._page_provider_factory = (
            page_provider_factory or catalog_showra_page_provider_from_settings
        )

    async def load_controlled_private_page_content_input(
        self,
        run_input: ControlledPrivatePageContentRunInputV1,
    ):
        return await sync_to_async(
            load_controlled_private_page_content_input,
            thread_sensitive=True,
        )(run_input)

    async def persist_controlled_private_page_content_plan(
        self,
        write: ControlledPrivatePageProposalWriteV1,
    ):
        return await sync_to_async(
            persist_controlled_private_page_content_plan,
            thread_sensitive=True,
        )(write)

    async def materialize_controlled_private_page(
        self,
        request: ControlledPrivatePageMaterializationRequestV1,
    ) -> ControlledPrivatePageMaterializationReceiptV1:
        return await sync_to_async(self._materialize_sync, thread_sensitive=True)(request)

    def _materialize_sync(
        self,
        request: ControlledPrivatePageMaterializationRequestV1,
    ) -> ControlledPrivatePageMaterializationReceiptV1:
        run = request.run_input
        organization_id = _uuid_ref(run.organization_id, prefix="organization")
        case_id = _uuid_ref(run.page_case_ref, prefix="controlled-private-page-case")
        run_id = _uuid_ref(run.team_run_id, prefix="team-run")
        provider = None
        try:
            case = ControlledPrivatePageCase.objects.select_related(
                "portfolio_snapshot__catalog_organization_link"
            ).get(id=case_id, organization_id=organization_id)
            accepted = load_accepted_controlled_private_page_content_plan(case=case)
            plan_receipt = request.plan_receipt
            if any(
                (
                    plan_receipt.artifact_ref != f"agent-artifact:{accepted.artifact.id}",
                    plan_receipt.artifact_content_hash != accepted.artifact.content_hash,
                    plan_receipt.application_ref
                    != f"artifact-application:{accepted.application.id}",
                    plan_receipt.application_content_hash != accepted.application_content_hash,
                    plan_receipt.proposal_hash != accepted.artifact.content_hash,
                )
            ):
                raise ValueError("accepted plan receipt drifted from PostgreSQL")
            link = case.portfolio_snapshot.catalog_organization_link
            if link.status != CatalogLinkStatus.ACTIVE:
                raise ValueError("Catalog organization link is not active")
            provider = self._page_provider_factory(
                catalog_organization_id=str(link.catalog_organization_id),
                execution_mode=ProviderExecutionMode.LIVE,
            )
            counting = _CountingControlledPageProvider(
                provider,
                organization_id=organization_id,
                team_run_id=run_id,
            )
            result = materialize_controlled_private_page(
                organization_id=organization_id,
                case_id=case_id,
                page_provider=counting,
                controlled_preview_origin=settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN,
            )
            preview = ControlledPrivatePagePreviewVersion.objects.get(
                id=result.preview_version_id,
                organization_id=organization_id,
                page_case_id=case_id,
            )
            if any(
                (
                    preview.content_plan_artifact_ref != plan_receipt.artifact_ref,
                    preview.content_plan_artifact_hash
                    != f"sha256:{plan_receipt.artifact_content_hash}",
                    preview.content_plan_application_ref != plan_receipt.application_ref,
                    preview.content_plan_application_hash
                    != f"sha256:{plan_receipt.application_content_hash}",
                )
            ):
                raise ValueError("ready Preview did not preserve its accepted plan")
            if not self._complete_run(run_id=run_id, preview=preview):
                closed = close_controlled_private_page_preview(
                    organization_id=organization_id,
                    preview_version_id=preview.id,
                    reason_code="PROVIDER_RECONCILIATION",
                )
                # The durable outbox remains PENDING for its bounded
                # reconciler if the immediate compensation fails.
                with suppress(Exception):
                    drain_controlled_private_page_disable_outbox(
                        outbox_id=closed.outbox_id,
                        page_provider=counting,
                    )
                raise RuntimeError("CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_TERMINAL")
            return ControlledPrivatePageMaterializationReceiptV1(
                organization_id=run.organization_id,
                team_run_id=run.team_run_id,
                page_case_ref=run.page_case_ref,
                plan_artifact_ref=plan_receipt.artifact_ref,
                plan_artifact_hash=plan_receipt.artifact_content_hash,
                plan_application_ref=plan_receipt.application_ref,
                plan_application_hash=plan_receipt.application_content_hash,
                preview_version_ref=f"controlled-private-page-preview:{preview.id}",
                provider_page_version_ref=preview.provider_page_version_ref,
                content_hash=preview.content_hash,
                provider_call_count=counting.provider_call_count,
                created=result.created,
            )
        finally:
            close = getattr(provider, "close", None)
            if callable(close):
                close()

    @staticmethod
    @transaction.atomic
    def _complete_run(
        *,
        run_id: uuid.UUID,
        preview: ControlledPrivatePagePreviewVersion,
    ) -> bool:
        team_run = TeamRun.objects.select_for_update().get(
            id=run_id,
            organization_id=preview.organization_id,
        )
        if team_run.status == TeamRunStatus.COMPLETED:
            return f"controlled-private-page-preview:{preview.id}" in team_run.result_refs
        if team_run.status != TeamRunStatus.RUNNING:
            return False
        team_run.status = TeamRunStatus.COMPLETED
        team_run.outcome = TeamRunOutcome.PROGRESSED
        team_run.completed_at = timezone.now()
        team_run.result_refs = list(
            dict.fromkeys(
                (
                    *team_run.result_refs,
                    f"controlled-private-page-preview:{preview.id}",
                )
            )
        )
        team_run.full_clean()
        team_run.save(
            update_fields=[
                "status",
                "outcome",
                "completed_at",
                "result_refs",
                "updated_at",
            ]
        )
        return True

    async def fail_controlled_private_page_content_run(
        self,
        request: ControlledPrivatePageContentFailureRequestV1,
    ) -> ControlledPrivatePageContentFailureReceiptV1:
        return await sync_to_async(self._fail_sync, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _fail_sync(
        request: ControlledPrivatePageContentFailureRequestV1,
    ) -> ControlledPrivatePageContentFailureReceiptV1:
        run = request.run_input
        organization_id = _uuid_ref(run.organization_id, prefix="organization")
        run_id = _uuid_ref(run.team_run_id, prefix="team-run")
        work_item_id = _uuid_ref(run.work_item_ref, prefix="team-work-item")
        team_run = TeamRun.objects.select_for_update().get(
            id=run_id,
            organization_id=organization_id,
        )
        work_item = TeamWorkItem.objects.select_for_update().get(
            id=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
        )
        terminal_must_win = request.stage in {
            "MATERIALIZE_PAGE",
            "WORKFLOW_CANCELLED",
        }
        if team_run.status != TeamRunStatus.COMPLETED or terminal_must_win:
            team_run.status = TeamRunStatus.FAILED
            team_run.outcome = TeamRunOutcome.DEGRADED
            team_run.error_code = request.error_code
            team_run.completed_at = timezone.now()
            team_run.full_clean()
            team_run.save(
                update_fields=[
                    "status",
                    "outcome",
                    "error_code",
                    "completed_at",
                    "updated_at",
                ]
            )
        if work_item.status != TeamWorkItemStatus.SUCCEEDED:
            work_item.status = TeamWorkItemStatus.FAILED
            work_item.error_code = request.error_code
            work_item.save(update_fields=["status", "error_code", "updated_at"])
        if terminal_must_win:
            case_id = _uuid_ref(
                run.page_case_ref,
                prefix="controlled-private-page-case",
            )
            try:
                # A PageCase has one materialization operation and that operation
                # always persists version 1.  Do not compensate by recency: a
                # future corrupt/multiple row must fail closed rather than disable
                # an arbitrary newer preview.
                preview = ControlledPrivatePagePreviewVersion.objects.select_for_update().get(
                    organization_id=organization_id,
                    page_case_id=case_id,
                    version=1,
                )
            except ControlledPrivatePagePreviewVersion.DoesNotExist:
                preview = None
            if preview is not None and preview.status != "DISABLED":
                close_controlled_private_page_preview(
                    organization_id=organization_id,
                    preview_version_id=preview.id,
                    reason_code="PROVIDER_RECONCILIATION",
                )
        return ControlledPrivatePageContentFailureReceiptV1(
            organization_id=run.organization_id,
            team_run_id=run.team_run_id,
            page_case_ref=run.page_case_ref,
            error_code=request.error_code,
        )


__all__ = ["DjangoControlledPrivatePageContentRuntimePortV1"]
