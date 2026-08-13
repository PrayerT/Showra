"""Apply one exact SourceVerifier Artifact as a direct REVIEW decision."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from journeys.canonical_direct_review_application import (
    CanonicalDirectReviewApplicationError,
    apply_canonical_direct_review_decision,
)


class Command(BaseCommand):
    help = (
        "Apply one complete hashed SourceVerifier/identity/V2-evidence handoff as "
        "six PASS predicates plus two UNKNOWN signal predicates. The command "
        "does not accept predicate values, discover latest rows, invoke a model "
        "or Provider, create a buyer signal/Journey/page, or send anything."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--handoff-json",
            required=True,
            help=(
                "Canonical showra.growth.canonical-direct-review-decision-"
                "handoff.v1 JSON including its handoff_hash"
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
            result = apply_canonical_direct_review_decision(handoff=handoff)
        except CanonicalDirectReviewApplicationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                result.as_document(),
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
