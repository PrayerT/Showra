from __future__ import annotations

import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_acceptance_audit import (
    run_live_research_acceptance_audit_v1,
)


def _uuid(value: str, *, field: str) -> UUID:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError) as exc:
        raise CommandError(f"{field} must be a canonical UUID") from exc
    if str(parsed) != value:
        raise CommandError(f"{field} must be a canonical UUID")
    return parsed


class Command(BaseCommand):
    help = (
        "Read-only PostgreSQL/Temporal audit for one formal LIVE buyer-evidence TeamRun; "
        "never dispatches, wakes, searches, models, qualifies, or sends."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--runtime-binding-id", required=True)
        parser.add_argument("--team-run-id")
        parser.add_argument(
            "--database-only",
            action="store_true",
            help="Skip Temporal queries; this mode can never return accepted=true.",
        )

    def handle(self, *args, **options) -> None:
        team_run_id = options.get("team_run_id")
        report = run_live_research_acceptance_audit_v1(
            organization_id=_uuid(options["organization_id"], field="--organization-id"),
            runtime_binding_id=_uuid(
                options["runtime_binding_id"],
                field="--runtime-binding-id",
            ),
            team_run_id=(_uuid(team_run_id, field="--team-run-id") if team_run_id else None),
            query_temporal=not options["database_only"],
        )
        self.stdout.write(
            json.dumps(
                report,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
