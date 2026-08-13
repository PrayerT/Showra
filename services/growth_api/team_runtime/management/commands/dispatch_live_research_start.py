"""Preflight or explicitly deliver one exact Agent-led LIVE START outbox."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError

from team_runtime.explicit_live_research_dispatch import (
    execute_live_research_start_dispatch_v1,
    preflight_live_research_start_dispatch_v1,
)


class Command(BaseCommand):
    help = (
        "按organization-id + command-id精确预检或投递一个已授权的Agent-led LIVE "
        "START；不扫描其他outbox，不创建授权，执行必须显式--execute-approved-start"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--command-id", required=True)
        gate = parser.add_mutually_exclusive_group(required=True)
        gate.add_argument("--check-only", action="store_true")
        gate.add_argument("--execute-approved-start", action="store_true")

    def handle(self, *args: object, **options: object) -> None:
        try:
            preview = preflight_live_research_start_dispatch_v1(
                organization_id=options["organization_id"],
                command_id=options["command_id"],
            )
        except Exception as error:
            raise CommandError(
                getattr(error, "code", None) or "LIVE_RESEARCH_START_DISPATCH_PREFLIGHT_FAILED"
            ) from error
        output: dict[str, object] = {"preflight": asdict(preview)}
        if options["execute_approved_start"]:
            try:
                result = execute_live_research_start_dispatch_v1(
                    organization_id=preview.organization_id,
                    command_id=preview.command_id,
                )
            except Exception as error:
                raise CommandError(
                    getattr(error, "code", None) or "LIVE_RESEARCH_START_DISPATCH_FAILED"
                ) from error
            output["preflight"] = asdict(result.preflight)
            output["dispatch"] = {
                "status": result.dispatch_status,
                "message_id": result.preflight.outbox_id,
                "workflow_run_id": result.workflow_run_id,
                "provider_send_count": result.provider_send_count,
                "customer_side_effect_count": result.customer_side_effect_count,
                "third_party_write_count": result.third_party_write_count,
                "temporal_start_count": result.temporal_start_count,
            }
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
