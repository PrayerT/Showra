from __future__ import annotations

import json
import uuid

from django.core.management.base import BaseCommand, CommandError

from teams.mandate_scope_application import apply_mandate_scope_proposal_artifact


class Command(BaseCommand):
    help = "Apply one ACCEPTED MANDATE_SCOPE_PROPOSAL Artifact deterministically."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--artifact-id", required=True)
        parser.add_argument("--mandate-id", required=True)
        parser.add_argument("--request-id", default="")
        parser.add_argument("--idempotency-key", default="")

    def handle(self, *args, **options) -> None:
        try:
            organization_id = uuid.UUID(options["organization_id"])
            artifact_id = uuid.UUID(options["artifact_id"])
            mandate_id = uuid.UUID(options["mandate_id"])
        except ValueError as exc:
            raise CommandError(
                "organization-id, artifact-id, and mandate-id must be UUIDs"
            ) from exc

        result, application = apply_mandate_scope_proposal_artifact(
            organization_id=organization_id,
            artifact_id=artifact_id,
            mandate_id=mandate_id,
            actor=None,
            idempotency_key=options["idempotency_key"],
            request_id=options["request_id"],
        )
        self.stdout.write(
            json.dumps(
                {
                    "mandate_id": str(result.mandate.id),
                    "mandate_version": result.mandate.version,
                    "mandate_status": result.mandate.status,
                    "activated": result.activated,
                    "reason_codes": list(result.reason_codes),
                    "application_id": str(application.id),
                    "application_type": application.application_type,
                },
                sort_keys=True,
            )
        )
