"""下游目标发现触发命令：把候选写入 outbox 并触发 Temporal 派发（只读，零外发）。

本命令不再同步跑「复取→匹配→资格门」，而是把候选（公司名 + B2B 详情页 URL）冻结进
DownstreamTargetDispatchIntent outbox，再触发 Celery 派发到 Temporal；Workflow 在 Temporal
内完成 fetch（B2B 详情页）→ match（下游判断）→ evaluate（确定性资格门）。命令本身不做
网络或模型 I/O。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from growth_runtime.downstream_target_dispatch_operation import (
    dispatch_downstream_target_v1,
)
from market_research.models import SearchCandidateObservation


def _uuid(value, *, field_name):
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as error:
        raise CommandError(f"{field_name} must be a UUID") from error


class Command(BaseCommand):
    help = "把候选企业写入 outbox 并触发 Temporal 派发（零外发，只读）"

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--candidate-id", required=True)
        parser.add_argument("--company-name", required=True)
        parser.add_argument("--profile-url", required=True)
        parser.add_argument("--platform", default="GONGCHANG")
        parser.add_argument("--execute-approved-read-only", action="store_true")

    def handle(self, *args, **options):
        organization_uuid = _uuid(options["organization_id"], field_name="organization_id")
        candidate_uuid = _uuid(options["candidate_id"], field_name="candidate_id")
        if not options["execute_approved_read_only"]:
            raise CommandError("DOWNSTREAM_DISCOVERY_NEEDS_EXECUTE_APPROVAL")
        if not settings.GROWTH_DOWNSTREAM_TARGET_ENABLED:
            raise CommandError("DOWNSTREAM_TARGET_DISABLED")

        candidate = SearchCandidateObservation.objects.filter(
            id=candidate_uuid, organization_id=organization_uuid
        ).first()
        if candidate is None:
            raise CommandError("CANDIDATE_NOT_FOUND")

        company_name = options["company_name"].strip()
        profile_url = options["profile_url"].strip()
        now = datetime.now(UTC)

        intent = dispatch_downstream_target_v1(
            organization_id=str(organization_uuid),
            candidate_observation_id=str(candidate_uuid),
            platform=options["platform"],
            company_name=company_name,
            profile_url=profile_url,
            produced_at=now,
        )

        self.stdout.write(
            json.dumps(
                {
                    "intent_id": str(intent.id),
                    "workflow_id": intent.workflow_id,
                    "candidate_observation_id": str(candidate_uuid),
                    "agent_executed_in_dispatcher": False,
                    "customer_side_effect_count": 0,
                    "provider_send_count": 0,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
