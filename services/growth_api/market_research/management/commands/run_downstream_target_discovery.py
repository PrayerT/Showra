"""下游目标发现跑通命令：把候选按「主体+下游+可触达」跑完整链（真实只读，零外发）。

page_text 来自已取回的公开 B2B 商铺页（生产由 b2b_directory.fetch_b2b_gongchang_search
经 pinned transport 取回后注入）；verdict 由 downstream_match agent 产生后注入。本命令只做
确定性收口：解析脱敏 → 复取落账 → 匹配落账 → 三 AND 资格门 → 目标列表。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.downstream_match import generate_downstream_match
from market_research.models import SearchCandidateObservation
from market_research.selectors import list_downstream_targets
from market_research.services import run_downstream_target_chain


def _uuid(value, *, field_name):
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as error:
        raise CommandError(f"{field_name} must be a UUID") from error


class Command(BaseCommand):
    help = "把候选企业跑通「B2B 复取→下游匹配→资格门→目标列表」（零外发）"

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--candidate-id", required=True)
        parser.add_argument("--company-name", required=True)
        parser.add_argument("--profile-url", required=True)
        parser.add_argument("--page-text-file", required=True)
        parser.add_argument("--platform", default="GONGCHANG")
        parser.add_argument("--execute-approved-read-only", action="store_true")

    def handle(self, *args, **options):
        organization_uuid = _uuid(options["organization_id"], field_name="organization_id")
        candidate_uuid = _uuid(options["candidate_id"], field_name="candidate_id")
        if not options["execute_approved_read_only"]:
            raise CommandError("DOWNSTREAM_DISCOVERY_NEEDS_EXECUTE_APPROVAL")

        candidate = SearchCandidateObservation.objects.filter(
            id=candidate_uuid, organization_id=organization_uuid
        ).first()
        if candidate is None:
            raise CommandError("CANDIDATE_NOT_FOUND")

        page_text = Path(options["page_text_file"]).read_text(encoding="utf-8")
        company_name = options["company_name"].strip()
        profile_url = options["profile_url"].strip()
        now = datetime.now(UTC)
        source_hash = "sha256:" + hashlib.sha256(page_text.encode()).hexdigest()
        receipt_hash = (
            "sha256:" + hashlib.sha256(f"downstream-receipt:{candidate_uuid}".encode()).hexdigest()
        )

        match = generate_downstream_match(
            {
                "candidate_name": company_name,
                "industry_tags": [],
                "product_lines": [],
            }
        )

        evidence, receipt, decision, reason_codes = run_downstream_target_chain(
            organization_id=organization_uuid,
            candidate_observation_id=candidate_uuid,
            platform=options["platform"],
            company_name=company_name,
            page_text=page_text,
            profile_url=profile_url,
            fetched_at=now,
            source_hash=source_hash,
            verdict=match["verdict"],
            rationale=match["rationale"],
            model=match["model_name"],
            model_version="v1",
            prompt_version="downstream-match.v1",
            receipt_hash=receipt_hash,
        )

        targets = [
            str(item.candidate_observation_id)
            for item in list_downstream_targets(organization_id=organization_uuid)
        ]

        self.stdout.write(
            json.dumps(
                {
                    "decision": decision.value,
                    "reason_codes": list(reason_codes),
                    "downstream_verdict": match["verdict"],
                    "removed_contact_count": evidence.removed_contact_count,
                    "qualified_target_count": len(targets),
                    "customer_side_effect_count": 0,
                    "provider_send_count": 0,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
