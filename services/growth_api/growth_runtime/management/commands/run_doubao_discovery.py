"""按给定查询词跑一次火山引擎联网搜索（通用网页索引）——Demo 只读入口。

这是给甲方看「agent 用通用网页索引全网找企业」的最小可运行命令：操作者给一个
查询词（如 "粉末冶金 内外转子 采购"），返回真实网页 Title/Url/SiteName/Summary。
所有结果都标记 UNVERIFIED，不授予资格、不写 Journey/页面/渠道、不发送。
"""

from __future__ import annotations

import json
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from providers.doubao_loader import load_doubao_web_search_provider
from providers.doubao_web_search import DoubaoWebSearchError


class Command(BaseCommand):
    help = "Run one bounded whole-web (火山引擎联网搜索) discovery from an operator query."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--query", required=True, help="搜索词（≤100 字符）")
        parser.add_argument("--count", type=int, default=10, help="返回条数（1..20）")
        parser.add_argument("--time-range", default=None, help="OneDay/OneWeek/OneMonth/OneYear")
        parser.add_argument("--query-rewrite", action="store_true", help="开启 Query 改写")

    def handle(self, *args: object, **options: Any) -> None:
        del args
        query = str(options["query"]).strip()
        count = int(options["count"])
        try:
            provider = load_doubao_web_search_provider()
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc
        try:
            result = provider.search(
                query,
                count=count,
                time_range=options["time_range"],
                query_rewrite=options["query_rewrite"],
            )
        except DoubaoWebSearchError as exc:
            raise CommandError(exc.code) from exc

        candidates = [
            {
                "title": item["title"],
                "url": item["url"],
                "site_name": item["site_name"],
                "summary": item["summary"],
            }
            for item in provider.web_results(result)
        ]
        output = {
            "provider": "doubao-web-search-v1",
            "query": query,
            "result_count": result.get("ResultCount", 0),
            "time_cost_ms": result.get("TimeCost"),
            "candidates": candidates,
            "candidate_status": "UNVERIFIED",
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "customer_side_effect_count": 0,
        }
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))
