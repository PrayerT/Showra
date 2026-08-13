"""Build/apply direct-review decision input from explicit canonical receipt IDs."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from journeys.canonical_direct_review_application import (
    CanonicalDirectReviewApplicationError,
    apply_canonical_direct_review_decision,
    build_canonical_direct_review_decision_handoff_v1,
)

_REQUIRED_RECEIPT_ID_KEYS = frozenset(
    {
        "organization_id",
        "evaluated_at",
        "search_run_id",
        "candidate_observation_id",
        "registry_attempt_id",
        "issuer_profile_attempt_id",
        "identity_bundle_id",
        "registry_evidence_snapshot_id",
        "legal_entity_id",
        "source_search_run_id",
        "source_candidate_observation_id",
        "origin_source_fetch_attempt_id",
        "origin_source_fetch_authority_pin_id",
        "origin_evidence_snapshot_id",
        "related_entity_observation_id",
        "related_target_discovery_attempt_id",
        "source_verifier_team_run_id",
        "account_researcher_work_item_id",
        "source_verifier_work_item_id",
        "source_verifier_artifact_id",
        "source_verifier_proposal_application_id",
    }
)


class Command(BaseCommand):
    help = (
        "Rebuild one hashed direct-review handoff from explicit canonical receipt "
        "IDs and optionally apply it. No latest-row scan, caller predicate/evidence "
        "map, model/Provider call, buyer signal, Journey, page, or send is allowed."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--receipt-ids-json",
            required=True,
            help="JSON object containing exactly the documented canonical receipt IDs",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Apply the rebuilt handoff as a REVIEW-only qualification decision",
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            values = json.loads(options["receipt_ids_json"])
        except (TypeError, ValueError) as exc:
            raise CommandError("--receipt-ids-json must be one JSON object") from exc
        if not isinstance(values, dict) or set(values) != _REQUIRED_RECEIPT_ID_KEYS:
            raise CommandError(
                "--receipt-ids-json must contain the exact canonical receipt-ID key set"
            )
        evaluated_at = parse_datetime(values["evaluated_at"])
        if evaluated_at is None or evaluated_at.tzinfo is None:
            raise CommandError("evaluated_at must be one timezone-aware ISO-8601 timestamp")
        request = {**values, "evaluated_at": evaluated_at}
        try:
            handoff = build_canonical_direct_review_decision_handoff_v1(**request)
            decision = (
                apply_canonical_direct_review_decision(handoff=handoff)
                if options["apply"]
                else None
            )
        except CanonicalDirectReviewApplicationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                {
                    "schema_version": (
                        "showra.growth.canonical-direct-review-handoff-build-receipt.v1"
                    ),
                    "handoff": handoff.model_dump(mode="json"),
                    "decision": decision.as_document() if decision is not None else None,
                    "qualification_grant": False,
                    "buyer_signal_authorization": "NONE",
                    "page_authorization": "NONE",
                    "journey_authorization": "NONE",
                    "delivery_authorization": "NONE",
                    "provider_call_count": 0,
                    "provider_send_count": 0,
                    "customer_side_effect_count": 0,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
