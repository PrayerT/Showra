"""Run one bounded whole-web account discovery from an accepted AccountResearcher TeamRun.

The operator supplies only tenant and completed TeamRun identifiers.  Query
terms, regions and provider are loaded from the already accepted
AccountResearcher Artifact and cannot be overridden by command-line input.

This performs one bounded DashScope web-search discovery (the whole web index,
not a fixed official source).  Every candidate stays UNVERIFIED; no
qualification, Journey, page, channel or send is written.
"""

from __future__ import annotations

import json
from argparse import ArgumentParser
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_batch_query_source import (
    load_live_research_batch_query_source_v1,
)
from growth_runtime.pilot_account_discovery import (
    build_pilot_account_discovery_benchmark,
    run_pilot_account_discovery,
)


class Command(BaseCommand):
    help = (
        "Run one bounded whole-web (DashScope) account discovery from an accepted "
        "AccountResearcher TeamRun. Public read-only search only; candidates stay "
        "UNVERIFIED and no qualification/Journey/page/channel/send is written."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--source-team-run-id", required=True)

    def handle(self, *args: object, **options: Any) -> None:
        del args
        try:
            organization_id = UUID(str(options["organization_id"]))
            source_team_run_id = UUID(str(options["source_team_run_id"]))
        except (TypeError, ValueError) as exc:
            raise CommandError(
                "--organization-id and --source-team-run-id must be canonical UUIDs"
            ) from exc
        source = load_live_research_batch_query_source_v1(
            organization_id=organization_id,
            team_run_id=source_team_run_id,
        )
        batch = run_pilot_account_discovery(
            source.query_plan,
            query_plan_artifact_ref=source.query_plan_artifact_ref,
            query_plan_artifact_hash=source.query_plan_artifact_hash,
        )
        benchmark = build_pilot_account_discovery_benchmark(batch)
        self.stdout.write(
            json.dumps(benchmark.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        )
