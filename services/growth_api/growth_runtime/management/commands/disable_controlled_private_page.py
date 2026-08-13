"""Close one exact controlled private page and reconcile its disable receipt."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.controlled_private_page_receipt_operations import (
    execute_controlled_private_page_disable_v1,
    inspect_controlled_private_page_v1,
    preflight_controlled_private_page_disable_v1,
)
from journeys.models import ControlledPrivatePageDisableStatus, PageStatus


class Command(BaseCommand):
    help = (
        "按 organization-id + case-id + preview-version-id 精确关闭受控私页。"
        "check-only 零写；execute 只写本地 BLOCKED + disable outbox；"
        "Catalog disable 只能通过单独显式 reconcile 执行。"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--case-id", required=True)
        parser.add_argument("--preview-version-id", required=True)
        parser.add_argument("--reason-code", required=True)
        gate = parser.add_mutually_exclusive_group(required=True)
        gate.add_argument("--check-only", action="store_true")
        gate.add_argument("--execute-approved-disable", action="store_true")
        gate.add_argument("--reconcile-approved-disable", action="store_true")

    def _common(self, options: object) -> dict[str, object]:
        return {
            "organization_id": options["organization_id"],
            "case_id": options["case_id"],
            "preview_version_id": options["preview_version_id"],
            "reason_code": options["reason_code"],
        }

    def handle(self, *args: object, **options: object) -> None:
        common = self._common(options)
        try:
            if options["check_only"]:
                result = preflight_controlled_private_page_disable_v1(**common)
                output: dict[str, object] = {
                    "mode": "CHECK_ONLY",
                    "preflight": asdict(result),
                    "provider_call_count": 0,
                    "provider_send_count": 0,
                    "customer_side_effect_count": 0,
                }
            elif options["execute_approved_disable"]:
                result = execute_controlled_private_page_disable_v1(**common)
                output = {
                    "mode": "EXECUTE_APPROVED_DISABLE",
                    "execution": {
                        "preflight": asdict(result.preflight),
                        "final_inspection": result.final_inspection.as_document(),
                        "local_disable_written": result.local_disable_written,
                        "provider_call_count": result.provider_call_count,
                        "provider_send_count": result.provider_send_count,
                        "customer_side_effect_count": result.customer_side_effect_count,
                    },
                }
            else:
                preflight = preflight_controlled_private_page_disable_v1(**common)
                if preflight.state == "ALREADY_DISABLED":
                    inspection = inspect_controlled_private_page_v1(
                        organization_id=preflight.organization_id,
                        case_id=preflight.case_id,
                    )
                    output = {
                        "mode": "RECONCILE_APPROVED_DISABLE",
                        "preflight": asdict(preflight),
                        "dispatch_task_call_count": 0,
                        "inspection": inspection.as_document(),
                    }
                elif (
                    preflight.state != "PENDING_RECONCILIATION"
                    or preflight.disable_outbox_id is None
                ):
                    raise RuntimeError("CONTROLLED_PAGE_DISABLE_RECONCILIATION_NOT_READY")
                else:
                    from growth_runtime.tasks import (
                        drain_controlled_private_page_disable_outbox_task,
                    )

                    receipt = drain_controlled_private_page_disable_outbox_task.apply(
                        args=[preflight.disable_outbox_id], throw=True
                    ).get()
                    if (
                        not isinstance(receipt, dict)
                        or set(receipt)
                        != {
                            "organization_id",
                            "case_id",
                            "preview_version_id",
                            "outbox_id",
                            "provider_page_version_ref",
                            "reason_code",
                            "local_status",
                            "provider_disabled",
                            "attempt_count",
                            "provider_call_count",
                            "provider_send_count",
                            "customer_side_effect_count",
                        }
                        or receipt.get("organization_id") != preflight.organization_id
                        or receipt.get("case_id") != preflight.case_id
                        or receipt.get("preview_version_id") != preflight.preview_version_id
                        or receipt.get("outbox_id") != preflight.disable_outbox_id
                        or receipt.get("provider_page_version_ref")
                        != preflight.disable_outbox_provider_page_version_ref
                        or receipt.get("reason_code") != preflight.reason_code
                        or receipt.get("local_status") != PageStatus.DISABLED
                        or receipt.get("provider_disabled") is not True
                        or receipt.get("provider_send_count") != 0
                        or receipt.get("customer_side_effect_count") != 0
                        or not _valid_reconcile_attempt_receipt(
                            receipt=receipt,
                            previous_attempt_count=(preflight.disable_outbox_attempt_count or 0),
                        )
                    ):
                        raise RuntimeError("CONTROLLED_PAGE_DISABLE_RECONCILIATION_RECEIPT_INVALID")
                    inspection = inspect_controlled_private_page_v1(
                        organization_id=preflight.organization_id,
                        case_id=preflight.case_id,
                    )
                    if (
                        inspection.preview_status != PageStatus.DISABLED
                        or inspection.disable_outbox_status
                        != ControlledPrivatePageDisableStatus.SUCCEEDED
                    ):
                        raise RuntimeError("CONTROLLED_PAGE_DISABLE_RECONCILIATION_NOT_DURABLE")
                    output = {
                        "mode": "RECONCILE_APPROVED_DISABLE",
                        "preflight": asdict(preflight),
                        "dispatch_task_call_count": 1,
                        "provider_receipt": receipt,
                        "inspection": inspection.as_document(),
                    }
        except Exception as exc:
            raise CommandError(
                getattr(exc, "code", None) or "CONTROLLED_PRIVATE_PAGE_DISABLE_FAILED"
            ) from exc
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True, default=str))


def _valid_reconcile_attempt_receipt(
    *, receipt: dict[str, object], previous_attempt_count: int
) -> bool:
    """Accept only an actual attempt or an exact ALREADY-completed race replay."""

    call_count = receipt.get("provider_call_count")
    attempt_count = receipt.get("attempt_count")
    if not isinstance(attempt_count, int):
        return False
    return (call_count == 1 and attempt_count == previous_attempt_count + 1) or (
        call_count == 0 and attempt_count >= previous_attempt_count
    )


__all__ = ["Command"]
