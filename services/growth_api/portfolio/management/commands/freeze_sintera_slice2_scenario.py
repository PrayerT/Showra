from __future__ import annotations

import asyncio
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from portfolio.http_gateway import catalog_portfolio_gateway_from_settings
from portfolio.scenario_fixture import freeze_sintera_slice2_fixture


class Command(BaseCommand):
    help = (
        "Freeze the exact SINTERA 50-product Slice 2 DRY_RUN scenario through "
        "the organization-bound Catalog API."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--catalog-organization-id", required=True)
        parser.add_argument(
            "--output-dir",
            default=str(
                settings.BASE_DIR / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
            ),
        )
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **options) -> None:
        output_dir = Path(options["output_dir"]).resolve()
        output_paths = {
            "manifest": output_dir / "portfolio-manifest.v1.json",
            "overrides": output_dir / "simulation-overrides.v1.json",
            "catalog": output_dir / "catalog-fixture.v1.json",
            "oracle": output_dir / "readiness-oracle.v1.json",
        }
        existing = [path for path in output_paths.values() if path.exists()]
        if existing and not options["force"]:
            raise CommandError(
                "Refusing to replace an immutable scenario fixture without --force: "
                + ", ".join(str(path) for path in existing)
            )

        fixture = asyncio.run(
            self._freeze(catalog_organization_id=options["catalog_organization_id"])
        )
        documents = {
            "manifest": fixture.manifest.model_dump(mode="json"),
            "overrides": fixture.override_bundle.model_dump(mode="json"),
            "catalog": fixture.catalog_bundle.model_dump(mode="json"),
            "oracle": fixture.oracle,
        }
        output_dir.mkdir(parents=True, exist_ok=True)
        for key, path in output_paths.items():
            path.write_text(
                json.dumps(
                    documents[key],
                    ensure_ascii=False,
                    sort_keys=True,
                    indent=2,
                    allow_nan=False,
                )
                + "\n",
                encoding="utf-8",
            )
        self.stdout.write(
            self.style.SUCCESS(
                "Frozen SINTERA Slice 2 scenario: "
                f"products=50 details={len(fixture.catalog_bundle.product_snapshots)} "
                f"cursor={fixture.manifest.catalog_portfolio_cursor} output={output_dir}"
            )
        )

    async def _freeze(self, *, catalog_organization_id: str):
        gateway = catalog_portfolio_gateway_from_settings()
        try:
            return await freeze_sintera_slice2_fixture(
                gateway,
                catalog_organization_id=catalog_organization_id,
            )
        finally:
            await gateway.aclose()
