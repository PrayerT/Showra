from __future__ import annotations

import json
import re
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_cycle_acceptance import (
    run_live_research_cycle_acceptance_audit_v2,
)

_CYCLE_REF_PATTERN = re.compile(r"^official-research-cycle:[a-f0-9]{32}$")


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
        "Read-only audit of one automatic LIVE official-research cycle. "
        "It never wakes the team, invokes a model/Provider, or writes the database."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--runtime-binding-id", required=True)
        parser.add_argument(
            "--research-cycle-ref",
            help="Omit only when the binding contains exactly one research cycle.",
        )
        parser.add_argument(
            "--query-temporal",
            action="store_true",
            help="Also issue one read-only Supervisor query; never sends a signal.",
        )

    def handle(self, *args, **options) -> None:
        cycle_ref = options.get("research_cycle_ref")
        if cycle_ref is not None and _CYCLE_REF_PATTERN.fullmatch(cycle_ref) is None:
            raise CommandError("--research-cycle-ref must be an official-research-cycle ref")
        report = run_live_research_cycle_acceptance_audit_v2(
            organization_id=_uuid(options["organization_id"], field="--organization-id"),
            runtime_binding_id=_uuid(
                options["runtime_binding_id"],
                field="--runtime-binding-id",
            ),
            research_cycle_ref=cycle_ref,
            query_temporal=bool(options["query_temporal"]),
        )
        self.stdout.write(
            json.dumps(
                report,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
