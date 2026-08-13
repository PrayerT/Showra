"""Provision local canonical CNInfo exact-op secrets without echoing them."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from providers.cninfo_canonical_secret_provision import (
    provision_cninfo_canonical_exact_search_secrets,
)


class Command(BaseCommand):
    help = (
        "安全生成 canonical CNInfo exact Search 的7项本地持久密钥配置；"
        "原子写入、0600、拒绝覆盖且不回显密钥"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default=str(settings.REPO_ROOT / ".env"),
            help="仓库根目录内的 gitignored .env* 文件（默认 .env）",
        )
        parser.add_argument(
            "--locator-key-id",
            default="showra-cninfo-source-locator",
        )
        parser.add_argument("--locator-key-version", default="v1")
        parser.add_argument("--locator-rotation-epoch", type=int, default=1)

    def handle(self, *args, **options):
        try:
            result = provision_cninfo_canonical_exact_search_secrets(
                output_path=Path(options["output"]),
                allowed_root=Path(settings.REPO_ROOT),
                locator_key_id=options["locator_key_id"],
                locator_key_version=options["locator_key_version"],
                locator_rotation_epoch=options["locator_rotation_epoch"],
            )
        except Exception as error:
            code = getattr(error, "code", None) or "CNINFO_CANONICAL_SECRET_PROVISION_FAILED"
            raise CommandError(str(code)) from error
        self.stdout.write(json.dumps(asdict(result), ensure_ascii=False, sort_keys=True))
