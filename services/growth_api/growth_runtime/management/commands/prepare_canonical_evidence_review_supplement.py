"""Materialize one immutable EVIDENCE_REVIEW supplement from exact refs."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from journeys.canonical_evidence_review_preparation import (
    CanonicalEvidenceReviewPreparationError,
    prepare_canonical_evidence_review_supplement,
)


class Command(BaseCommand):
    help = (
        "Create/replay one EVIDENCE_REVIEW supplement from a complete hashed "
        "handoff. The command performs no latest-row discovery, Provider/model "
        "call, Catalog request, page operation, or customer-side effect."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--handoff-json",
            required=True,
            help=(
                "Canonical showra.growth.canonical-evidence-review-handoff.v1 "
                "JSON including its handoff_hash"
            ),
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            handoff = json.loads(options["handoff_json"])
        except (TypeError, ValueError) as exc:
            raise CommandError("--handoff-json must be one JSON object") from exc
        if not isinstance(handoff, dict):
            raise CommandError("--handoff-json must be one JSON object")
        try:
            result = prepare_canonical_evidence_review_supplement(handoff=handoff)
        except CanonicalEvidenceReviewPreparationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                result.as_document(),
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
