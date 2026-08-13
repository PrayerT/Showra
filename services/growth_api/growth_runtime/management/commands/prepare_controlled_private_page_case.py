"""Prepare one exact-ref ControlledPrivatePageCase for its Temporal Agent."""

from __future__ import annotations

import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from journeys.controlled_private_page_services import (
    ControlledPrivatePageError,
    prepare_controlled_private_page_case,
)


class Command(BaseCommand):
    help = (
        "Create/replay one ref-bound private PageCase. This command never searches "
        "for a latest supplement and never calls Catalog directly."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--supplement-id", required=True)
        parser.add_argument("--supplement-hash", required=True)
        parser.add_argument("--authority-hash", required=True)
        parser.add_argument(
            "--admission-class",
            required=True,
            choices=("RESEARCH_REVIEW", "EVIDENCE_REVIEW"),
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            organization_id = UUID(options["organization_id"])
            supplement_id = UUID(options["supplement_id"])
        except (TypeError, ValueError) as exc:
            raise CommandError("organization-id and supplement-id must be UUIDs") from exc
        try:
            result = prepare_controlled_private_page_case(
                organization_id=organization_id,
                supplement_id=supplement_id,
                expected_supplement_hash=options["supplement_hash"],
                expected_authority_hash=options["authority_hash"],
                admission_class=options["admission_class"],
            )
        except ControlledPrivatePageError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                {
                    "case_id": str(result.case_id),
                    "case_content_hash": result.case_content_hash,
                    "qualification_projection_hash": (result.qualification_projection_hash),
                    "admission_class": result.admission_class,
                    "six_gate_outcome": result.six_gate_outcome,
                    "created": result.created,
                    "provider_call_count": 0,
                    "provider_send_count": 0,
                    "customer_side_effect_count": 0,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
