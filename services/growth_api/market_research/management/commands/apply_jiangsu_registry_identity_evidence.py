"""Build or apply canonical identity solely from one committed registry receipt."""

from __future__ import annotations

import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from market_research.jiangsu_registry_identity_orchestration import (
    apply_jiangsu_registry_identity_from_receipt_v1,
    build_jiangsu_registry_identity_application_plan_v1,
)


class Command(BaseCommand):
    help = (
        "只凭 committed registry receipt 校验或应用 canonical 主体证据；"
        "不接受企业事实、正文、URL 或 USCC 输入"
    )

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--registry-attempt-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读重建 hash-closed application plan；零网络零写入",
        )
        authority.add_argument(
            "--apply-approved-canonical",
            action="store_true",
            help="应用 registry snapshot、LegalEntity 与两源 identity bundle；零网络零外部副作用",
        )

    def handle(self, *args, **options):
        try:
            organization_id = UUID(str(options["organization_id"]))
            registry_attempt_id = UUID(str(options["registry_attempt_id"]))
        except ValueError as error:
            raise CommandError("JIANGSU_IDENTITY_REFERENCE_INVALID") from error
        try:
            if options["check_only"]:
                output = build_jiangsu_registry_identity_application_plan_v1(
                    organization_id=organization_id,
                    registry_attempt_id=registry_attempt_id,
                ).as_document()
            else:
                output = apply_jiangsu_registry_identity_from_receipt_v1(
                    organization_id=organization_id,
                    registry_attempt_id=registry_attempt_id,
                ).as_document()
        except Exception as error:
            code = getattr(error, "code", None) or str(error)
            raise CommandError(str(code)) from error
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))
