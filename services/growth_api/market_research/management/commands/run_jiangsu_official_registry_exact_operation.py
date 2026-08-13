"""Run one exact, preclaimed Jiangsu public-registry read."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError

from market_research.jiangsu_official_registry_orchestration import (
    preflight_jiangsu_official_registry_from_identifier_receipt_v1,
    run_jiangsu_official_registry_from_identifier_receipt_v1,
)


class Command(BaseCommand):
    help = (
        "校验或执行一次 receipt-bound 江苏官方登记 exact-operation；"
        "调用方只提供组织与名称检索回执引用，不接收企业名、USCC、URL 或正文"
    )

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--identifier-lookup-attempt-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读校验 identifier receipt、Provider pin 与持久密钥；零网络零写入",
        )
        authority.add_argument(
            "--execute-approved-read-only",
            action="store_true",
            help="确认执行两次获准的江苏信用公开信息 GET",
        )

    def handle(self, *args, **options):
        common = {
            "organization_id": options["organization_id"],
            "identifier_lookup_attempt_id": options["identifier_lookup_attempt_id"],
        }
        try:
            if options["check_only"]:
                output = asdict(
                    preflight_jiangsu_official_registry_from_identifier_receipt_v1(**common)
                )
            else:
                result = run_jiangsu_official_registry_from_identifier_receipt_v1(**common)
                output = {
                    "attempt_id": result.attempt_id,
                    "state": result.state,
                    "result_hash": result.result.result_hash,
                    "registry_document_hash": result.result.registry_document_hash,
                    "evidence_level": result.result.evidence_level,
                    "operating_status": result.result.operating_status,
                    "provider_call_count": result.provider_call_count,
                    "upstream_request_count": result.upstream_request_count,
                    "customer_side_effect_count": result.customer_side_effect_count,
                    "external_write_count": result.external_write_count,
                }
        except Exception as error:
            code = getattr(error, "code", None) or str(error)
            raise CommandError(str(code)) from error
        self.stdout.write(json.dumps(output, default=str, sort_keys=True))
