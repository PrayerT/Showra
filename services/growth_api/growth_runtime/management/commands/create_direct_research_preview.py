"""Create one real-model Catalog private preview from exact research refs."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from journeys.direct_research_preview_services import (
    DirectResearchPreviewError,
    create_direct_research_preview,
)


class Command(BaseCommand):
    help = (
        "Generate one internal research preview with the configured real model, then "
        "create/publish/validate it through the existing Catalog page provider."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--study-id", required=True)
        parser.add_argument("--candidate-id", required=True)
        parser.add_argument("--product-snapshot-id", required=True)

    def handle(self, *args: object, **options: object) -> None:
        try:
            result = create_direct_research_preview(
                organization_id=options["organization_id"],
                study_id=options["study_id"],
                candidate_id=options["candidate_id"],
                product_snapshot_id=options["product_snapshot_id"],
            )
        except DirectResearchPreviewError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                asdict(result),
                cls=DjangoJSONEncoder,
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
