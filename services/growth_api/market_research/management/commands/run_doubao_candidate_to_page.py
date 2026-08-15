"""对一个『筛选通过』的 Doubao 候选挑选 SPU 并出页（agent 编排入口）。"""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from market_research.doubao_candidate_to_page import (
    DoubaoCandidateToPageError,
    preflight_doubao_candidate_to_page,
    run_doubao_candidate_to_page,
)


class Command(BaseCommand):
    help = (
        "对一个已筛选通过（有 SourceVerifier 复取证据）的 Doubao 候选，选定 study 冻结的"
        "SPU 并调用 create_direct_research_preview 流水线自动出页。企业名、SPU、正文、URL "
        "均由调用方只传 ID 决定；本命令不做资格授予、不发送。"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--candidate-id", required=True)
        parser.add_argument("--study-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读校验候选/SPU/lineage；零网络、零DB写、零模型调用",
        )
        authority.add_argument(
            "--execute",
            action="store_true",
            help="确认执行：挑 SPU 并调用出页流水线",
        )

    def handle(self, *args: object, **options: object) -> None:
        del args
        try:
            if options["check_only"]:
                preflight = preflight_doubao_candidate_to_page(
                    organization_id=options["organization_id"],
                    candidate_id=options["candidate_id"],
                    study_id=options["study_id"],
                )
                self.stdout.write(
                    json.dumps(
                        asdict(preflight),
                        cls=DjangoJSONEncoder,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return
            result = run_doubao_candidate_to_page(
                organization_id=options["organization_id"],
                candidate_id=options["candidate_id"],
                study_id=options["study_id"],
            )
        except DoubaoCandidateToPageError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                asdict(result),
                cls=DjangoJSONEncoder,
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
