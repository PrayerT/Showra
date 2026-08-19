from __future__ import annotations

import json
import uuid

from django.core.management.base import BaseCommand, CommandError

from organizations.models import Organization
from teams.mandate_scope_application import (
    MandateScopeProposalV1,
    apply_mandate_scope_proposal,
)


class Command(BaseCommand):
    help = "Apply one deterministic Agent Mandate scope proposal."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--mandate-id", required=True)
        parser.add_argument("--proposal-json", required=True)
        parser.add_argument("--proposal-ref", required=True)
        parser.add_argument("--request-id", default="")
        parser.add_argument("--idempotency-key", default="")

    def handle(self, *args, **options) -> None:
        try:
            organization_id = uuid.UUID(options["organization_id"])
            mandate_id = uuid.UUID(options["mandate_id"])
        except ValueError as exc:
            raise CommandError("organization-id and mandate-id must be UUIDs") from exc

        try:
            raw = json.loads(options["proposal_json"])
        except json.JSONDecodeError as exc:
            raise CommandError("proposal-json must be valid JSON") from exc

        organization = Organization.objects.get(pk=organization_id)
        proposal = MandateScopeProposalV1(
            proposal_ref=options["proposal_ref"],
            mandate_ref=f"mandate:{mandate_id}",
            overrides=raw.get("overrides", {}),
            reason_codes=tuple(raw.get("reason_codes", [])),
        )
        result = apply_mandate_scope_proposal(
            organization=organization,
            mandate_id=mandate_id,
            proposal=proposal,
            actor=None,
            idempotency_key=options["idempotency_key"],
            request_id=options["request_id"],
        )
        self.stdout.write(
            json.dumps(
                {
                    "mandate_id": str(result.mandate.id),
                    "version": result.mandate.version,
                    "status": result.mandate.status,
                    "activated": result.activated,
                    "reason_codes": list(result.reason_codes),
                },
                sort_keys=True,
            )
        )
