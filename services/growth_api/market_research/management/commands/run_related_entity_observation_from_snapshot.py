"""Create one deterministic related-customer observation from canonical evidence."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from market_research.related_entity_observation_orchestration import (
    preflight_related_entity_observation_from_snapshot_v1,
    run_related_entity_observation_from_snapshot_v1,
)


class Command(BaseCommand):
    help = (
        "从一个已提交的 canonical SourceEvidenceSnapshot 自动选择唯一、显式客户上下文中的"
        "企业法定全称并落 RELATED_ENTITY_OBSERVATION；披露短名返回可继续搜索的明确错误码，"
        "绝不补后缀。"
        "命令不接受 URL、正文、企业名称、span、"
        "offset 或 relation_type。"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--source-evidence-snapshot-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读重建唯一选择；零DB写、零网络、零模型调用",
        )
        authority.add_argument(
            "--apply-approved-canonical",
            action="store_true",
            help="确认提交服务端确定性选择的 canonical observation",
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            if options["check_only"]:
                result = preflight_related_entity_observation_from_snapshot_v1(
                    organization_id=options["organization_id"],
                    source_evidence_snapshot_id=options["source_evidence_snapshot_id"],
                )
            else:
                result = run_related_entity_observation_from_snapshot_v1(
                    organization_id=options["organization_id"],
                    source_evidence_snapshot_id=options["source_evidence_snapshot_id"],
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
