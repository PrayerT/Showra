"""执行一轮旧版真实搜索诊断。

调用 production_pilot.execute_production_search_round：Ledger 预留 → broker
3 RPC → 冻结请求 → 真实 DashScope 搜索 → 签名 receipt → finalize。
产出 UNVERIFIED 候选；不产生任何外发。

GROWTH_LIVE_SEARCH_PROVIDER 未启用时显式失败（fail-closed）。
"""

from __future__ import annotations

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from market_research.models import LiveShadowStudy
from market_research.production_pilot import execute_production_search_round


class Command(BaseCommand):
    help = "仅供旧账本诊断；正式获客由 Agent-led LIVE research Supervisor 启动"

    def add_arguments(self, parser):
        parser.add_argument("--study-id", required=True)
        parser.add_argument("--round-number", type=int, required=True)
        parser.add_argument(
            "--legacy-search-only-diagnostic",
            action="store_true",
            help="显式确认只运行旧版 search-only 诊断；结果不得作为正式 Agent 团队运行",
        )

    def handle(self, *args, **options):
        if not options.get("legacy_search_only_diagnostic", False):
            raise CommandError(
                "LEGACY_LIVE_SEARCH_PATH_DISABLED: 请从产品的‘授权并启动’入口启动 "
                "Agent-led LIVE research Supervisor；如仅复核历史搜索账本，必须显式传入 "
                "--legacy-search-only-diagnostic。"
            )
        try:
            study_id = UUID(str(options["study_id"]))
        except ValueError as error:
            raise CommandError(f"invalid study id {options['study_id']!r}") from error
        study = LiveShadowStudy.objects.filter(id=study_id).first()
        if study is None:
            raise CommandError(f"study {study_id} not found")
        result = execute_production_search_round(
            organization=study.organization,
            study=study,
            round_number=options["round_number"],
        )
        if result["state"] == "ALREADY_COMMITTED":
            self.stdout.write(
                self.style.WARNING(
                    f"round {result['round_number']} already committed (run {result['run_id']})"
                )
            )
            return
        self.stdout.write(
            self.style.SUCCESS(
                f"round {result['round_number']} committed: "
                f"run={result['run_id']} receipt={result['receipt_id']} "
                f"candidates={result['candidate_count']}"
            )
        )
