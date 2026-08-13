"""Read one exact controlled private-page inspection receipt."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.controlled_private_page_receipt_operations import (
    inspect_controlled_private_page_v1,
)


class Command(BaseCommand):
    help = (
        "按 organization-id + case-id 精确读取唯一私页 Preview；仅当全部当前门仍成立时"
        "返回受控访问 URL。零写入、零 Catalog/Temporal/模型/发送。"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--case-id", required=True)

    def handle(self, *args: object, **options: object) -> None:
        try:
            result = inspect_controlled_private_page_v1(
                organization_id=options["organization_id"],
                case_id=options["case_id"],
            )
        except Exception as exc:
            raise CommandError(
                getattr(exc, "code", None) or "CONTROLLED_PRIVATE_PAGE_INSPECTION_FAILED"
            ) from exc
        self.stdout.write(json.dumps(result.as_document(), ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
