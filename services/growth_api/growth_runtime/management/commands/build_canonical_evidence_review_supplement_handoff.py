"""Build the complete evidence-review handoff from exact receipt identifiers."""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from journeys.canonical_evidence_review_preparation import (
    CanonicalEvidenceReviewPreparationError,
    build_canonical_evidence_review_supplement_handoff_v1,
)

CANONICAL_EVIDENCE_REVIEW_RECEIPT_ID_KEYS_V1 = frozenset(
    {
        "organization_id",
        "qualification_decision_id",
        "qualification_decision_hash",
        "registry_attempt_id",
        "issuer_profile_attempt_id",
        "candidate_observation_id",
    }
)


class Command(BaseCommand):
    help = (
        "Rebuild the full canonical evidence-review supplement handoff from "
        "explicit immutable decision/registry/profile/candidate receipts."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--receipt-ids-json",
            required=True,
            help="JSON object containing exactly the versioned receipt-ID/hash key set",
        )

    def handle(self, *args: object, **options: object) -> None:
        del args
        try:
            values: Any = json.loads(options["receipt_ids_json"])
        except (TypeError, ValueError) as exc:
            raise CommandError("--receipt-ids-json must be one JSON object") from exc
        if not isinstance(values, dict) or frozenset(values) != (
            CANONICAL_EVIDENCE_REVIEW_RECEIPT_ID_KEYS_V1
        ):
            raise CommandError(
                "--receipt-ids-json must contain the exact evidence-review receipt key set"
            )
        if any(not isinstance(value, str) or not value.strip() for value in values.values()):
            raise CommandError("all evidence-review receipt IDs/hashes must be non-empty strings")
        try:
            handoff = build_canonical_evidence_review_supplement_handoff_v1(**values)
        except CanonicalEvidenceReviewPreparationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                handoff.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["CANONICAL_EVIDENCE_REVIEW_RECEIPT_ID_KEYS_V1", "Command"]
