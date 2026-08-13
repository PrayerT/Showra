"""Provision a local Jiangsu registry receipt key without echoing it."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from providers.jiangsu_official_registry_secret_provision import (
    provision_jiangsu_registry_secrets,
)


class Command(BaseCommand):
    help = (
        "安全生成江苏官方登记 exact-operation 的本地持久回执密钥；"
        "原子写入、0600、拒绝覆盖且不回显密钥"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default=str(settings.REPO_ROOT / ".env"),
            help="仓库根目录内的 gitignored .env* 文件（默认 .env）",
        )
        parser.add_argument(
            "--receipt-key-id",
            default="showra-jiangsu-registry-receipt",
        )
        parser.add_argument("--receipt-key-version", default="v1")

    def handle(self, *args, **options):
        try:
            result = provision_jiangsu_registry_secrets(
                output_path=Path(options["output"]),
                allowed_root=Path(settings.REPO_ROOT),
                receipt_key_id=options["receipt_key_id"],
                receipt_key_version=options["receipt_key_version"],
            )
        except Exception as error:
            code = getattr(error, "code", None) or ("JIANGSU_REGISTRY_SECRET_PROVISION_FAILED")
            raise CommandError(str(code)) from error
        self.stdout.write(json.dumps(asdict(result), ensure_ascii=False, sort_keys=True))
