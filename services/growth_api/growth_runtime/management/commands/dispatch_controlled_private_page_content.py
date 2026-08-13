"""Preflight or explicitly dispatch one exact controlled PageCase."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from growth_runtime.controlled_private_page_content_dispatch_operation import (
    execute_controlled_private_page_content_dispatch_v1,
    preflight_controlled_private_page_content_dispatch_v1,
)


class Command(BaseCommand):
    help = (
        "按organization-id + case-id精确预检或投递一个ControlledPrivatePageCase "
        "ContentSpecialist；不扫描latest、不创建页面事实，执行必须显式"
        "--execute-approved-content"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--case-id", required=True)
        gate = parser.add_mutually_exclusive_group(required=True)
        gate.add_argument(
            "--check-only",
            action="store_true",
            help="只读重验PageCase、运行账本和已有Content/Page状态；零投递零写入",
        )
        gate.add_argument(
            "--execute-approved-content",
            action="store_true",
            help="显式投递或修复该Case的确定性Content Workflow receipt",
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            if options["check_only"]:
                result = preflight_controlled_private_page_content_dispatch_v1(
                    organization_id=options["organization_id"],
                    case_id=options["case_id"],
                )
                output: dict[str, object] = {
                    "mode": "CHECK_ONLY",
                    "preflight": asdict(result),
                    "temporal_dispatch_call_count": 0,
                    "agent_executed_in_dispatcher": False,
                    "model_request_count_in_dispatcher": 0,
                    "page_provider_call_count_in_dispatcher": 0,
                    "provider_send_count": 0,
                    "customer_side_effect_count": 0,
                }
            else:
                execution = execute_controlled_private_page_content_dispatch_v1(
                    organization_id=options["organization_id"],
                    case_id=options["case_id"],
                )
                output = {
                    "mode": "EXECUTE_APPROVED_CONTENT",
                    "execution": asdict(execution),
                }
        except Exception as exc:
            code = (
                getattr(exc, "reason_code", None)
                or getattr(exc, "code", None)
                or "CONTROLLED_PAGE_CONTENT_DISPATCH_OPERATION_FAILED"
            )
            raise CommandError(str(code)) from exc
        self.stdout.write(
            json.dumps(
                output,
                cls=DjangoJSONEncoder,
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
