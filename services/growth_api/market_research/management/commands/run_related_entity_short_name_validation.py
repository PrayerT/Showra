"""Resolve one source-disclosed short name before creating customer facts."""

from __future__ import annotations

import json
import re
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from market_research.related_entity_short_name_validation_orchestration import (
    preflight_related_entity_short_name_validation_v1,
    run_related_entity_short_name_validation_v1,
)


class Command(BaseCommand):
    help = (
        "从一个 committed canonical SourceEvidenceSnapshot 自动提取唯一未验证披露短名，"
        "先事前冻结 round2 CNInfo Search/Profile authority；仅在官方 issuer profile 的 "
        "security_short_name 精确匹配后，原子生成 observation 与 related-target receipt。"
        "调用方只能传 organization/snapshot refs，不接受企业名、query、URL、正文、span、"
        "offset、relation_type、candidate 或未来 receipt id。"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--source-evidence-snapshot-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读重建proposal/query/provider authority；零网络、零模型、零DB写",
        )
        authority.add_argument(
            "--execute-approved-read-only",
            action="store_true",
            help="确认执行已冻结的CNInfo官方只读Search/Profile并确定性应用结果",
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            if options["check_only"]:
                result = preflight_related_entity_short_name_validation_v1(
                    organization_id=options["organization_id"],
                    source_evidence_snapshot_id=options["source_evidence_snapshot_id"],
                )
            else:
                result = run_related_entity_short_name_validation_v1(
                    organization_id=options["organization_id"],
                    source_evidence_snapshot_id=options["source_evidence_snapshot_id"],
                )
        except Exception as error:
            candidate = getattr(error, "code", None) or str(error)
            code = (
                candidate
                if isinstance(candidate, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", candidate)
                else "RELATED_SHORT_NAME_VALIDATION_FAILED"
            )
            raise CommandError(code) from error
        self.stdout.write(
            json.dumps(
                asdict(result),
                cls=DjangoJSONEncoder,
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
