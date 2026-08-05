from copy import deepcopy
from io import BytesIO
from pathlib import Path

from django.core.management.base import BaseCommand

from domains.accounts.models import AuditLog
from domains.assets.models import Asset, AssetType
from domains.assets.storage.local import _save_private, resolve_private_path
from domains.products.image_normalization import (
    WHITE_BACKGROUND_NORMALIZATION_VERSION,
    WhiteBackgroundNormalizationError,
    normalize_white_background,
)


def _framing_metadata(asset: Asset) -> dict:
    metadata = asset.review_metadata if isinstance(asset.review_metadata, dict) else {}
    automatic = metadata.get("automatic") if isinstance(metadata.get("automatic"), dict) else {}
    framing = automatic.get("framing")
    return framing if isinstance(framing, dict) else {}


class Command(BaseCommand):
    help = (
        "Normalize PRIVATE NEEDS_REVIEW white-background assets onto a safe square canvas. "
        "Defaults to a read-only dry run; pass --apply to write new normalized objects."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write raw backups, normalized images, metadata, and audit logs.",
        )

    def handle(self, *args, **options):
        apply_changes = bool(options["apply"])
        assets = (
            Asset.objects.filter(
                type=AssetType.WHITE_BACKGROUND,
                public_visibility="PRIVATE",
                qa_status="NEEDS_REVIEW",
            )
            .select_related("organization", "product")
            .order_by("created_at")
        )
        counts = {"candidates": 0, "applied": 0, "fallback": 0, "skipped": 0, "errors": 0}
        for asset in assets.iterator():
            framing = _framing_metadata(asset)
            if framing.get("normalization_version") == WHITE_BACKGROUND_NORMALIZATION_VERSION:
                counts["skipped"] += 1
                continue
            counts["candidates"] += 1
            source_path = resolve_private_path(asset.storage_key)
            if not source_path.is_file():
                counts["errors"] += 1
                self.stderr.write(f"{asset.id}: source file is missing")
                continue
            original_content = source_path.read_bytes()
            try:
                normalized = normalize_white_background(original_content)
            except WhiteBackgroundNormalizationError as error:
                counts["errors"] += 1
                self.stderr.write(f"{asset.id}: {error}")
                continue
            outcome = "applied" if normalized.applied else "fallback"
            counts[outcome] += 1
            self.stdout.write(
                f"{asset.id}: {outcome}; reason={normalized.framing.get('fallback_reason') or '-'}"
            )
            if not apply_changes:
                continue

            suffix = Path(asset.storage_key).suffix.lower().lstrip(".") or "bin"
            base = f"org/{asset.organization_id}/products/{asset.product_id}/generated"
            raw_storage_key = f"{base}/raw/backfill-{asset.id}.{suffix}"
            normalized_storage_key = f"{base}/normalized/{asset.id}.png"
            _save_private(raw_storage_key, BytesIO(original_content), asset.mime_type)
            _save_private(
                normalized_storage_key,
                BytesIO(normalized.content),
                "image/png",
            )
            before = {
                "storage_key": asset.storage_key,
                "mime_type": asset.mime_type,
                "width": asset.width,
                "height": asset.height,
                "review_metadata": asset.review_metadata,
            }
            if isinstance(asset.review_metadata, dict):
                metadata = deepcopy(asset.review_metadata)
            else:
                metadata = {}
            automatic = (
                deepcopy(metadata.get("automatic"))
                if isinstance(metadata.get("automatic"), dict)
                else {}
            )
            automatic["framing"] = {
                **normalized.framing,
                "raw_storage_key": raw_storage_key,
                "backfilled": True,
            }
            metadata["automatic"] = automatic
            asset.storage_key = normalized_storage_key
            asset.mime_type = "image/png"
            asset.width = normalized.width
            asset.height = normalized.height
            asset.review_metadata = metadata
            asset.save(
                update_fields=[
                    "storage_key",
                    "mime_type",
                    "width",
                    "height",
                    "review_metadata",
                    "updated_at",
                ]
            )
            AuditLog.objects.create(
                organization=asset.organization,
                actor=None,
                action="asset.white_background_normalized",
                entity_type="Asset",
                entity_id=asset.id,
                before=before,
                after={
                    "storage_key": normalized_storage_key,
                    "mime_type": "image/png",
                    "width": normalized.width,
                    "height": normalized.height,
                    "framing": automatic["framing"],
                },
            )

        mode = "APPLY" if apply_changes else "DRY RUN"
        self.stdout.write(
            f"{mode}: candidates={counts['candidates']} applied={counts['applied']} "
            f"fallback={counts['fallback']} skipped={counts['skipped']} "
            f"errors={counts['errors']}"
        )
