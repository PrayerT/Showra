from __future__ import annotations

import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_official_canonical_sink_django_port import (
    OfficialCanonicalEvidenceSinkPersistenceConflict,
    reconcile_pending_official_canonical_evidence_sink_readiness_v1,
    record_official_canonical_evidence_sink_readiness_v1,
)


class Command(BaseCommand):
    help = (
        "Persist the zero-write official->canonical readiness receipt for one "
        "formal TeamRun, or reconcile a bounded pending batch."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", type=UUID)
        parser.add_argument("--team-run-id", type=UUID)
        parser.add_argument("--limit", type=int, default=25)

    def handle(self, *args, **options) -> None:
        organization_id = options["organization_id"]
        team_run_id = options["team_run_id"]
        if (organization_id is None) != (team_run_id is None):
            raise CommandError("--organization-id and --team-run-id must be supplied together")
        try:
            if organization_id is not None:
                ledger = record_official_canonical_evidence_sink_readiness_v1(
                    organization_id=organization_id,
                    team_run_id=team_run_id,
                )
                payload = ledger.model_dump(mode="json")
            else:
                payload = reconcile_pending_official_canonical_evidence_sink_readiness_v1(
                    limit=options["limit"]
                )
        except OfficialCanonicalEvidenceSinkPersistenceConflict as error:
            raise CommandError(error.reason_code) from error
        self.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
