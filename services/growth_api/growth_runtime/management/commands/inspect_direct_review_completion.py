"""Read one exact canonical direct-review completion receipt."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.controlled_private_page_receipt_operations import (
    inspect_direct_review_completion_v1,
)


class Command(BaseCommand):
    help = (
        "按 organization-id + 已知 direct-review TeamRun 精确读取已提交的 "
        "SourceVerifier WorkItem/Artifact/Application receipt；不扫描 latest，"
        "不访问 Temporal、模型、Provider 或页面。"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--team-run-id", required=True)

    def handle(self, *args: object, **options: object) -> None:
        try:
            result = inspect_direct_review_completion_v1(
                organization_id=options["organization_id"],
                team_run_id=options["team_run_id"],
            )
        except Exception as exc:
            raise CommandError(
                getattr(exc, "code", None) or "DIRECT_REVIEW_INSPECTION_FAILED"
            ) from exc
        self.stdout.write(json.dumps(result.as_document(), ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
