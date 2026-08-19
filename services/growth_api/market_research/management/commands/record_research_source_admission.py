from __future__ import annotations

import json
import uuid

from django.core.management.base import BaseCommand, CommandError

from market_research.research_source_directory import ResearchSourceProposalV1
from market_research.services import record_research_source_admission
from providers.live_account_discovery_contracts import LiveAccountDiscoverySourceTypeV2
from providers.live_search_contracts import LiveSourceAccessMethod


class Command(BaseCommand):
    help = "Persist one deterministically admitted research source proposal."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--proposal-json", required=True)

    def handle(self, *args, **options) -> None:
        try:
            organization_id = uuid.UUID(options["organization_id"])
        except ValueError as exc:
            raise CommandError("organization-id must be a UUID") from exc

        try:
            raw = json.loads(options["proposal_json"])
        except json.JSONDecodeError as exc:
            raise CommandError("proposal-json must be valid JSON") from exc

        proposal = ResearchSourceProposalV1(
            proposed_source_id=raw["proposed_source_id"],
            display_name=raw["display_name"],
            source_type=LiveAccountDiscoverySourceTypeV2(raw["source_type"]),
            access_method=LiveSourceAccessMethod(raw["access_method"]),
            industries=tuple(raw["industries"]),
            regions=tuple(raw["regions"]),
            terms_uri=raw["terms_uri"],
            justification=raw["justification"],
        )
        admission = record_research_source_admission(
            organization_id=organization_id,
            proposal=proposal,
        )
        self.stdout.write(
            json.dumps(
                {
                    "admission_id": str(admission.id),
                    "proposed_source_id": admission.proposed_source_id,
                    "provider_id": admission.provider_id,
                },
                sort_keys=True,
            )
        )
