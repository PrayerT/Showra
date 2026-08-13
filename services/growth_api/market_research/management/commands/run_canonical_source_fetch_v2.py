"""Run one ref-only canonical CNInfo SourceFetch V2 operation."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from market_research.canonical_source_fetch_v2_orchestration import (
    preflight_canonical_source_fetch_v2,
    run_canonical_source_fetch_v2,
)


class Command(BaseCommand):
    help = (
        "从已提交 SearchRun/Candidate 自动定位唯一有效加密 locator，执行事前 "
        "claim 的 CNInfo 官方 PDF SourceFetch V2。命令不接受 URL、source_ref、"
        "locator、正文、企业名称或证据 offset。"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--search-run-id", required=True)
        parser.add_argument("--candidate-observation-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读重建 Candidate/locator/Provider/Admission；零网络、零DB写、零mkdir",
        )
        authority.add_argument(
            "--execute-approved-read-only",
            action="store_true",
            help="确认执行已获准的单次CNInfo官方PDF只读GET",
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            if options["check_only"]:
                result = preflight_canonical_source_fetch_v2(
                    organization_id=options["organization_id"],
                    search_run_id=options["search_run_id"],
                    candidate_observation_id=options["candidate_observation_id"],
                )
            else:
                result = run_canonical_source_fetch_v2(
                    organization_id=options["organization_id"],
                    search_run_id=options["search_run_id"],
                    candidate_observation_id=options["candidate_observation_id"],
                )
        except Exception as error:
            code = getattr(error, "code", None) or str(error)
            raise CommandError(str(code)) from error
        self.stdout.write(
            json.dumps(
                asdict(result),
                cls=DjangoJSONEncoder,
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
