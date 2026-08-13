"""Build one refs-only, zero-I/O no-result successor Study handoff."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_hypothesis_study_preparation import (
    LiveResearchHypothesisStudyHandoffBuildRequestV3,
    LiveResearchHypothesisStudyPreparationError,
    LiveResearchNoResultSuccessorBuildRequestV1,
    build_live_research_no_result_successor_study_v1,
)


def add_no_result_successor_arguments(parser) -> None:
    parser.add_argument("--organization-id", required=True)
    parser.add_argument("--actor-id", required=True, type=int)
    parser.add_argument("--research-team-run-id", required=True)
    parser.add_argument("--predecessor-hypothesis-id", required=True)
    parser.add_argument("--stop-command-id", action="append", required=True)
    parser.add_argument("--preparation-receipt-hash", required=True)
    parser.add_argument("--study-variant-id", required=True)
    parser.add_argument("--study-plan-ref", required=True)
    parser.add_argument("--study-plan-hash", required=True)
    parser.add_argument("--base-request-id", default="")
    parser.add_argument("--base-scheduled-round", action="append", required=True)
    parser.add_argument("--predecessor-study-id", required=True)
    parser.add_argument("--predecessor-search-run-id", required=True)
    parser.add_argument("--predecessor-search-attempt-id", required=True)
    parser.add_argument("--predecessor-page-receipt-id", required=True)
    parser.add_argument("--scheduled-round", action="append", required=True)


def no_result_successor_request_from_options(
    options: dict[str, object],
) -> LiveResearchNoResultSuccessorBuildRequestV1:
    base_request = LiveResearchHypothesisStudyHandoffBuildRequestV3.model_validate(
        {
            "organization_id": options["organization_id"],
            "actor_id": options["actor_id"],
            "research_team_run_id": options["research_team_run_id"],
            "predecessor_hypothesis_id": options["predecessor_hypothesis_id"],
            "stop_command_ids": options["stop_command_id"],
            "exact_preparation_receipt_hash": options["preparation_receipt_hash"],
            "study_variant_id": options["study_variant_id"],
            "study_plan_ref": options["study_plan_ref"],
            "study_plan_hash": options["study_plan_hash"],
            "request_id": options["base_request_id"],
            "scheduled_rounds": options["base_scheduled_round"],
        }
    )
    return LiveResearchNoResultSuccessorBuildRequestV1.model_validate(
        {
            "base_build_request": base_request,
            "predecessor_study_id": options["predecessor_study_id"],
            "predecessor_search_run_id": options["predecessor_search_run_id"],
            "predecessor_search_attempt_id": options["predecessor_search_attempt_id"],
            "predecessor_page_receipt_id": options["predecessor_page_receipt_id"],
            "scheduled_rounds": options["scheduled_round"],
        }
    )


class Command(BaseCommand):
    help = (
        "Rebuild one legacy V3 authority from explicit persisted refs and emit "
        "the unique empty-round successor handoff. Performs no write or network call."
    )

    def add_arguments(self, parser) -> None:
        add_no_result_successor_arguments(parser)

    def handle(self, *args: object, **options: object) -> None:
        try:
            request = no_result_successor_request_from_options(options)
            handoff = build_live_research_no_result_successor_study_v1(request=request)
        except (TypeError, ValueError) as exc:
            raise CommandError("LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BUILD_INPUT_INVALID") from exc
        except LiveResearchHypothesisStudyPreparationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(handoff.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        )


__all__ = [
    "Command",
    "add_no_result_successor_arguments",
    "no_result_successor_request_from_options",
]
