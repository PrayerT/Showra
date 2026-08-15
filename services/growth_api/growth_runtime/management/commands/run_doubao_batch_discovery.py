"""从操作者给的产品/应用/角色词构造一个 AccountDiscoveryQueryPlanV2，跑一次火山引擎
全网搜索 batch（agent 自主找企业这一环的活体入口）。

操作者显式给词是演示形态（正式由 AccountResearcher Agent 在 Mandate 内自主生成）；
本命令仍走 run_doubao_account_discovery_batch 的确定性契约：receipt 校验、永久
UNVERIFIED、零外发、不落账本。
"""

from __future__ import annotations

import hashlib
import json
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    LiveResearchAgentLineageV2,
)
from growth_runtime.pilot_doubao_account_discovery import run_doubao_account_discovery_batch


def _split(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(part.strip() for part in value.split(",") if part.strip())


class Command(BaseCommand):
    help = "Run one bounded whole-web (火山引擎) account-discovery batch from operator terms."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--product-terms", required=True, help="产品词，逗号分隔")
        parser.add_argument("--application-terms", default="", help="应用词，逗号分隔")
        parser.add_argument("--role-terms", default="", help="直接客户角色词，逗号分隔")
        parser.add_argument("--negative-terms", default="", help="排除词，逗号分隔")
        parser.add_argument("--region", default="CN", help="地区（如 CN-JS）")

    def handle(self, *args: object, **options: Any) -> None:
        del args
        product_terms = _split(options["product_terms"])
        application_terms = _split(options["application_terms"])
        role_terms = _split(options["role_terms"])
        negative_terms = _split(options["negative_terms"])
        if not product_terms:
            raise CommandError("--product-terms 至少需要一个产品词")
        region = str(options["region"]).strip()
        suffix = hashlib.sha256("|".join(product_terms).encode()).hexdigest()[:16]

        variant = AccountDiscoveryQueryVariantV2(
            variant_id="query-variant:whole-web",
            intent_code="DIRECT_ACCOUNT_DISCOVERY",
            product_terms=product_terms,
            application_terms=application_terms or ("采购",),
            direct_account_role_terms=role_terms or ("OEM",),
            negative_terms=negative_terms,
            regions=(region,),
            language="zh-CN",
            source_types=("OFFICIAL_WEBSITE", "PUBLIC_PROCUREMENT", "REGULATORY_DISCLOSURE"),
            max_pages=1,
            max_calls=1,
            max_cost_micros=1_000_000,
            cursor_strategy="FIRST_PAGE_ONLY",
            evidence_goal_codes=("DIRECT_ACCOUNT_ROLE", "CORPORATE_IDENTITY"),
            stop_condition_codes=("FIRST_PAGE_COMPLETED",),
        )
        plan = AccountDiscoveryQueryPlanV2(
            lineage=LiveResearchAgentLineageV2(
                organization_id=f"organization:demo-{suffix}",
                team_run_id=f"team-run:demo-{suffix}",
                work_item_ref="team-work-item:account-researcher",
                mandate_ref=f"growth-mandate:demo-{suffix}",
                mandate_content_hash="1" * 64,
                subject_ref=f"product-market-hypothesis:demo-{suffix}",
                subject_content_hash="2" * 64,
                prompt_bundle_version="live-research-prompts-v2",
                model_bundle_version="approved-model-bundle-v1",
                toolset_version="query-plan-proposal-only-v2",
                policy_bundle_version="live-research-policy-v2",
            ),
            plan_ref=f"account-discovery-query-plan:demo:{suffix}",
            selected_hypothesis_ref=f"product-market-hypothesis:demo-{suffix}",
            selected_hypothesis_hash="3" * 64,
            product_snapshot_ref=f"growth-product-snapshot:demo-{suffix}",
            product_snapshot_hash="4" * 64,
            allowed_regions=(region,),
            allowed_account_types=("OEM",),
            variants=(variant,),
            total_max_pages=1,
            total_max_calls=1,
            total_max_cost_micros=1_000_000,
            deduplication_key_version="demo-v1",
        )

        try:
            batch = run_doubao_account_discovery_batch(
                plan,
                query_plan_artifact_ref=f"agent-artifact:demo-{suffix}",
                query_plan_artifact_hash="5" * 64,
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        output = {
            "provider": "doubao-web-search-v1",
            "query_plan_ref": batch.query_plan_ref,
            "raw_hit_count": batch.raw_hit_count,
            "accepted_hit_count": batch.accepted_hit_count,
            "rejected_hit_count": batch.rejected_hit_count,
            "verified_receipt_count": batch.verified_receipt_count,
            "candidates": [
                {
                    "legal_name_hint": c.legal_name_hint,
                    "jurisdiction_hint": c.jurisdiction_hint,
                    "source_uri": c.source_uri,
                }
                for c in batch.candidates
            ],
            "qualification_status": "UNVERIFIED",
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "customer_side_effect_count": 0,
        }
        self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
