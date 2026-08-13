"""Run one observation-bound, name-only Jiangsu identifier lookup."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from market_research.jiangsu_registry_identifier_orchestration import (
    preflight_jiangsu_registry_identifier_discovery_v1,
    run_jiangsu_registry_identifier_discovery_v1,
)


class Command(BaseCommand):
    help = (
        "校验或执行一次 observation-bound 江苏信用名称检索；调用方只提供已提交的 "
        "related-target 与 target Candidate 引用，不接收企业名、USCC、URL 或正文"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--related-target-discovery-attempt-id", required=True)
        parser.add_argument("--target-candidate-observation-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读重建 lineage/Provider pin/持久密钥；零网络零写入",
        )
        authority.add_argument(
            "--execute-approved-read-only",
            action="store_true",
            help="确认执行两次获准的江苏信用公开信息 GET",
        )

    def handle(self, *args: object, **options: object) -> None:
        common = {
            "organization_id": options["organization_id"],
            "related_target_discovery_attempt_id": options["related_target_discovery_attempt_id"],
            "target_candidate_observation_id": options["target_candidate_observation_id"],
        }
        try:
            if options["check_only"]:
                output = asdict(preflight_jiangsu_registry_identifier_discovery_v1(**common))
            else:
                result = run_jiangsu_registry_identifier_discovery_v1(**common)
                output = {
                    "schema_version": ("showra.jiangsu-registry-identifier-execution.v1"),
                    "identifier_lookup_attempt_id": result.attempt_id,
                    "state": result.state,
                    "result_hash": result.result.result_hash,
                    "identifier_document_hash": (result.result.identifier_document_hash),
                    "evidence_level": result.result.evidence_level,
                    "provider_call_count": result.provider_call_count,
                    "upstream_request_count": result.upstream_request_count,
                    "customer_side_effect_count": result.customer_side_effect_count,
                    "external_write_count": result.external_write_count,
                }
        except Exception as error:
            code = getattr(error, "code", None) or str(error)
            raise CommandError(str(code)) from error
        self.stdout.write(
            json.dumps(
                output,
                cls=DjangoJSONEncoder,
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
