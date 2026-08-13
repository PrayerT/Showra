"""Provision the local Jiangsu identifier receipt key without echoing it."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from providers.jiangsu_registry_identifier_discovery_secret_provision import (
    provision_jiangsu_registry_identifier_discovery_secrets,
)


class Command(BaseCommand):
    help = (
        "安全生成江苏登记标识发现 exact-operation 的3项跨进程配置；"
        "原子写入gitignored .env、0600、拒绝覆盖且不回显密钥"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--output",
            default=str(settings.REPO_ROOT / ".env"),
            help="仓库根目录内的 gitignored .env* 文件（默认 .env）",
        )
        parser.add_argument(
            "--receipt-key-id",
            default="showra-jiangsu-identifier-discovery-receipt",
        )
        parser.add_argument("--receipt-key-version", default="v1")

    def handle(self, *args: object, **options: object) -> None:
        try:
            result = provision_jiangsu_registry_identifier_discovery_secrets(
                output_path=Path(options["output"]),
                allowed_root=Path(settings.REPO_ROOT),
                receipt_key_id=options["receipt_key_id"],
                receipt_key_version=options["receipt_key_version"],
            )
        except Exception as error:
            code = getattr(error, "code", None) or ("JIANGSU_IDENTIFIER_SECRET_PROVISION_FAILED")
            raise CommandError(str(code)) from error
        self.stdout.write(json.dumps(asdict(result), ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
