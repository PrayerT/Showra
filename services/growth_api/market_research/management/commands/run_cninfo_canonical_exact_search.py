"""Run one approved read-only CNInfo Search through the canonical ledger."""

from __future__ import annotations

import json
from dataclasses import asdict
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from market_research.cninfo_canonical_orchestration import (
    execute_cninfo_canonical_search_exact_operation_v1,
    preflight_cninfo_canonical_search_exact_operation_v1,
)
from market_research.models import LiveShadowStudy


class Command(BaseCommand):
    help = "执行一次事前 claim 的 CNInfo 官方只读 Search exact-operation"

    def add_arguments(self, parser):
        parser.add_argument("--study-id", required=True)
        parser.add_argument("--round-number", type=int, default=1)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读校验 Study、Admission、Provider pin 和 durable locator key；零网络零写入",
        )
        authority.add_argument(
            "--execute-approved-read-only",
            action="store_true",
            help="确认执行已获准的 CNInfo 官方公开信息只读请求",
        )

    def handle(self, *args, **options):
        try:
            study_id = UUID(str(options["study_id"]))
        except ValueError as error:
            raise CommandError("CNINFO_CANONICAL_STUDY_INVALID") from error
        study = LiveShadowStudy.objects.only("organization_id").filter(id=study_id).first()
        if study is None:
            raise CommandError("CNINFO_CANONICAL_STUDY_NOT_FOUND")
        try:
            if options["check_only"]:
                outcome = preflight_cninfo_canonical_search_exact_operation_v1(
                    organization_id=study.organization_id,
                    study_id=study_id,
                    round_number=options["round_number"],
                )
            else:
                outcome = execute_cninfo_canonical_search_exact_operation_v1(
                    organization_id=study.organization_id,
                    study_id=study_id,
                    round_number=options["round_number"],
                )
        except Exception as error:
            code = getattr(error, "code", None) or str(error)
            raise CommandError(str(code)) from error
        self.stdout.write(json.dumps(asdict(outcome), default=str, sort_keys=True))
