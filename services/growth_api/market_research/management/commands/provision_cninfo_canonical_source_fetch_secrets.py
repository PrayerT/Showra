"""Provision durable local CNInfo SourceFetch V2 secrets without echoing them."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from providers.cninfo_source_fetch_secret_provision import (
    provision_cninfo_canonical_source_fetch_secrets,
)


class Command(BaseCommand):
    help = (
        "安全生成 canonical CNInfo SourceFetch V2 的7项跨进程配置；"
        "原子写入gitignored .env、0600，创建0700持久transfer目录，拒绝覆盖且不回显密钥"
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--output",
            default=str(settings.REPO_ROOT / ".env"),
            help="仓库根目录内的 gitignored .env* 文件（默认 .env）",
        )
        parser.add_argument(
            "--transfer-root",
            default=str(settings.REPO_ROOT / ".data" / "growth-source-fetch-transfer-v2"),
            help="仓库gitignored .data下的持久加密transfer目录",
        )
        parser.add_argument(
            "--admission-issuer-ref",
            default="showra-cninfo-source-fetch-authority",
        )
        parser.add_argument(
            "--admission-key-id",
            default="showra-cninfo-source-fetch-admission-key",
        )
        parser.add_argument("--admission-key-version", default="v1")
        parser.add_argument("--admission-revocation-epoch", type=int, default=1)

    def handle(self, *args: object, **options: object) -> None:
        try:
            result = provision_cninfo_canonical_source_fetch_secrets(
                output_path=Path(options["output"]),
                allowed_root=Path(settings.REPO_ROOT),
                transfer_root=Path(options["transfer_root"]),
                admission_issuer_ref=options["admission_issuer_ref"],
                admission_key_id=options["admission_key_id"],
                admission_key_version=options["admission_key_version"],
                admission_revocation_epoch=options["admission_revocation_epoch"],
            )
        except Exception as error:
            code = getattr(error, "code", None) or ("CNINFO_SOURCE_FETCH_SECRET_PROVISION_FAILED")
            raise CommandError(str(code)) from error
        self.stdout.write(json.dumps(asdict(result), ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
