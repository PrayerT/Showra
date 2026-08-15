"""按给定产品/应用词跑一次火山引擎联网搜索（通用网页索引）的 canonical account discovery。

这是 Demo 形态2的入口：操作者给产品词/应用词/直接客户角色词，本命令把词冻结成
一个 LiveAccountDiscoveryQueryV2，经 DoubaoAccountDiscoveryProvider（V2 协议）
执行一次只读全网检索，得到 receipt 校验通过、永久 UNVERIFIED 的企业主体候选
（legal_name_hint + source_uri）。不落账本、不写 Journey/页面/渠道、不发送。

正式运行时这些查询词由 AccountResearcher Agent 在 Mandate 内自主生成；本命令是
演示/探针形态，由操作者显式给出词，仍走同一套确定性契约校验（corporate-designator
+ PII 门），不绕过任何安全策略。
"""

from __future__ import annotations

import hashlib
import json
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from providers.contracts import canonical_sha256
from providers.doubao_loader import load_doubao_account_discovery_provider
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)

_SOURCE_ID = "doubao-authorized-web-search"


def _split(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(part.strip() for part in value.split(",") if part.strip())


class Command(BaseCommand):
    help = "Run one bounded whole-web (火山引擎) account discovery from operator terms."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--product-terms", required=True, help="产品词，逗号分隔")
        parser.add_argument("--application-terms", default="", help="应用词，逗号分隔")
        parser.add_argument("--role-terms", default="", help="直接客户角色词，逗号分隔")
        parser.add_argument("--negative-terms", default="", help="排除词，逗号分隔")
        parser.add_argument("--region", default="CN", help="地区（如 CN-JS）")
        parser.add_argument("--count", type=int, default=10, help="返回条数（1..20）")

    def handle(self, *args: object, **options: Any) -> None:
        del args
        product_terms = _split(options["product_terms"])
        application_terms = _split(options["application_terms"])
        role_terms = _split(options["role_terms"])
        negative_terms = _split(options["negative_terms"])
        if not product_terms:
            raise CommandError("--product-terms 至少需要一个产品词")
        count = int(options["count"])
        region = str(options["region"]).strip()

        stable_suffix = hashlib.sha256(
            ("|".join((*product_terms, *application_terms, *role_terms))).encode()
        ).hexdigest()[:32]
        plan_hash = hashlib.sha256(f"plan:{stable_suffix}".encode()).hexdigest()
        artifact_hash = hashlib.sha256(f"artifact:{stable_suffix}".encode()).hexdigest()
        product_hash = hashlib.sha256(f"product:{stable_suffix}".encode()).hexdigest()

        query = LiveAccountDiscoveryQueryV2(
            query_id=f"demo-doubao-query:{stable_suffix}",
            query_plan_ref="demo-doubao-plan:operator",
            query_plan_hash=plan_hash,
            query_plan_artifact_ref="demo-doubao-artifact:operator",
            query_plan_artifact_hash=artifact_hash,
            variant_id="demo-doubao-variant:whole-web",
            intent_code="DIRECT_ACCOUNT_DISCOVERY",
            product_snapshot_ref=f"demo-product-snapshot:{stable_suffix}",
            product_snapshot_hash=product_hash,
            source_ids=(_SOURCE_ID,),
            product_terms=product_terms,
            application_terms=application_terms or ("采购",),
            direct_account_role_terms=role_terms or ("OEM",),
            negative_terms=negative_terms,
            regions=(region,),
            language="zh-CN",
            source_types=(
                LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
                LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
                LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
            ),
            page_size=count,
            max_pages=1,
            max_calls=1,
            max_cost_micros=1_000_000,
            cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
            cursor=None,
            evidence_goal_codes=("DIRECT_ACCOUNT_ROLE", "CORPORATE_IDENTITY"),
            stop_condition_codes=("FIRST_PAGE_COMPLETED",),
        )

        try:
            provider = load_doubao_account_discovery_provider()
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc

        try:
            capabilities = provider.account_discovery_capabilities_v2()
            request = LiveAccountDiscoveryExecutionRequestV2(
                search_attempt_ref=f"demo-doubao-attempt:{stable_suffix}",
                provider_binding_ref="demo-doubao-binding:account-discovery-v2",
                request_nonce=canonical_sha256(
                    {"variant": query.variant_id, "plan_hash": plan_hash}
                ),
                provider_capabilities_hash=canonical_sha256(capabilities),
                query_hash=canonical_sha256(query),
                query=query,
            )
            page = provider.discover_accounts_v2(request)
            if not provider.verify_account_discovery_receipt_v2(page):
                raise CommandError("DOUBAO_ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_FAILED")
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        candidates = [
            {
                "legal_name_hint": observation.legal_name_hint,
                "jurisdiction_hint": observation.jurisdiction_hint,
                "source_uri": observation.source_refs[0].source_uri,
                "candidate_ref": observation.candidate_ref,
                "buyer_signal_type_hint": observation.buyer_signal_type_hint.value,
            }
            for observation in page.observations
        ]
        output = {
            "provider": "doubao-web-search-v1",
            "contract_version": page.contract_version,
            "qualification_status": page.qualification_status,
            "search_query": " ".join((*product_terms, *application_terms, *role_terms)),
            "raw_hit_count": page.raw_hit_count,
            "accepted_hit_count": page.accepted_hit_count,
            "rejected_hit_count": page.rejected_hit_count,
            "rejection_reason_counts": [
                {"reason_code": item.reason_code, "count": item.count}
                for item in page.rejection_reason_counts
            ],
            "candidates": candidates,
            "receipt_verified": True,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "customer_side_effect_count": 0,
        }
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
