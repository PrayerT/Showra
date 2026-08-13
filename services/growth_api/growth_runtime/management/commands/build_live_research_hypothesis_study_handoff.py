"""Project a full hypothesis/Study handoff from one explicit locked graph."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_hypothesis_study_preparation import (
    LiveResearchHypothesisStudyHandoffBuildRequestV1,
    LiveResearchHypothesisStudyHandoffBuildRequestV2,
    LiveResearchHypothesisStudyHandoffBuildRequestV3,
    LiveResearchHypothesisStudyHandoffBuildRequestV4,
    LiveResearchHypothesisStudyPreparationError,
    build_live_research_hypothesis_study_handoff_v1,
    build_live_research_hypothesis_study_handoff_v2,
    build_live_research_hypothesis_study_handoff_v3,
    build_live_research_hypothesis_study_handoff_v4,
)


class Command(BaseCommand):
    help = (
        "Read one explicit initial TeamRun, predecessor Hypothesis, and exact "
        "STOP command set, then emit the complete hash-closed application "
        "handoff. This command performs no write, Provider/model/network call, "
        "Temporal operation, or latest-row discovery."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--actor-id", required=True, type=int)
        parser.add_argument("--research-team-run-id", required=True)
        parser.add_argument("--predecessor-hypothesis-id", required=True)
        parser.add_argument(
            "--stop-command-id",
            action="append",
            required=True,
            help="Repeat once for every binding under the predecessor Mandate.",
        )
        parser.add_argument("--preparation-receipt-hash")
        parser.add_argument("--study-variant-id")
        parser.add_argument("--study-plan-ref")
        parser.add_argument("--study-plan-hash")
        parser.add_argument("--request-id", default="")
        parser.add_argument(
            "--handoff-version",
            choices=("v1", "v2", "v3", "v4"),
            help=(
                "Explicit handoff contract. Omit for legacy auto-selection "
                "(v1 without rounds, v2 with rounds); use v3 only to replay "
                "its legacy one-hour authority, or v4 for a new official "
                "canonical Study with the bounded evidence/page window."
            ),
        )
        parser.add_argument(
            "--scheduled-round",
            action="append",
            help=(
                "Repeat exactly twice, in UTC order, to build the V2 "
                "pre-I/O multiround handoff. The first value must equal the "
                "frozen Study-plan scheduled_for. Omit only for V1 replay."
            ),
        )

    def handle(self, *args: object, **options: object) -> None:
        raw = {
            "organization_id": options["organization_id"],
            "actor_id": options["actor_id"],
            "research_team_run_id": options["research_team_run_id"],
            "predecessor_hypothesis_id": options["predecessor_hypothesis_id"],
            "stop_command_ids": options["stop_command_id"],
            "exact_preparation_receipt_hash": options["preparation_receipt_hash"],
            "study_variant_id": options["study_variant_id"],
            "study_plan_ref": options["study_plan_ref"],
            "study_plan_hash": options["study_plan_hash"],
            "request_id": options["request_id"],
        }
        try:
            requested_version = options["handoff_version"]
            if requested_version == "v4":
                request = LiveResearchHypothesisStudyHandoffBuildRequestV4.model_validate(
                    {**raw, "scheduled_rounds": options["scheduled_round"]}
                )
                handoff = build_live_research_hypothesis_study_handoff_v4(
                    request=request,
                )
            elif requested_version == "v3":
                request = LiveResearchHypothesisStudyHandoffBuildRequestV3.model_validate(
                    {**raw, "scheduled_rounds": options["scheduled_round"]}
                )
                handoff = build_live_research_hypothesis_study_handoff_v3(
                    request=request,
                )
            elif options["scheduled_round"] is None:
                if requested_version not in {None, "v1"}:
                    raise ValueError("v2/v3/v4 require two scheduled rounds")
                request = LiveResearchHypothesisStudyHandoffBuildRequestV1.model_validate(raw)
                handoff = build_live_research_hypothesis_study_handoff_v1(
                    request=request,
                )
            else:
                if requested_version not in {None, "v2"}:
                    raise ValueError("v1 cannot carry scheduled rounds")
                request = LiveResearchHypothesisStudyHandoffBuildRequestV2.model_validate(
                    {**raw, "scheduled_rounds": options["scheduled_round"]}
                )
                handoff = build_live_research_hypothesis_study_handoff_v2(
                    request=request,
                )
        except (TypeError, ValueError) as exc:
            raise CommandError(
                "LIVE_HYPOTHESIS_STUDY_BUILD_INPUT_INVALID: invalid explicit refs"
            ) from exc
        except LiveResearchHypothesisStudyPreparationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                handoff.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
