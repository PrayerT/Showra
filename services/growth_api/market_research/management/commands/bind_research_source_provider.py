from __future__ import annotations

import json
import uuid

from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError as PydanticValidationError

from market_research.services import (
    MarketResearchConflict,
    bind_research_source_provider,
)
from providers.registry import ProviderRegistrySnapshot


class Command(BaseCommand):
    help = "Bind one admitted research source to an already-deployed Provider id."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--proposed-source-id", required=True)
        parser.add_argument("--provider-id", required=True)
        parser.add_argument("--provider-version", default=None)
        parser.add_argument("--registry-snapshot-json", required=True)

    def handle(self, *args, **options) -> None:
        try:
            organization_id = uuid.UUID(options["organization_id"])
        except ValueError as exc:
            raise CommandError("organization-id must be a UUID") from exc

        try:
            registry_snapshot = ProviderRegistrySnapshot.model_validate_json(
                options["registry_snapshot_json"]
            )
        except PydanticValidationError as exc:
            raise CommandError(
                "registry-snapshot-json must be a valid ProviderRegistrySnapshot"
            ) from exc

        try:
            admission = bind_research_source_provider(
                organization_id=organization_id,
                proposed_source_id=options["proposed_source_id"],
                provider_id=options["provider_id"],
                provider_registry_snapshot=registry_snapshot,
                provider_version=options["provider_version"],
            )
        except MarketResearchConflict as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                {
                    "organization_id": str(admission.organization_id),
                    "proposed_source_id": admission.proposed_source_id,
                    "provider_id": admission.provider_id,
                },
                sort_keys=True,
            )
        )
