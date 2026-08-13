"""Execute one observation-bound target Search without caller-supplied truth."""

from __future__ import annotations

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from market_research.related_target_discovery_orchestration import (
    execute_related_target_discovery_v1,
    preflight_related_target_discovery_v1,
)


class Command(BaseCommand):
    help = (
        "Complete the committed observation's source round, preclaim and START "
        "its exact next CNInfo round, perform the approved read-only Search/profile "
        "operation, and commit or terminalize the related-target receipt. The "
        "caller supplies only organization and observation ids; company name, "
        "security code, USCC, URL, response text, and latest-row selectors are "
        "forbidden. This command never creates qualification, page, Journey, or "
        "customer-side writes."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--related-entity-observation-id", required=True)
        authority = parser.add_mutually_exclusive_group(required=True)
        authority.add_argument(
            "--check-only",
            action="store_true",
            help="只读校验 observation/Study/round2 query/Provider pin；零网络零写入",
        )
        authority.add_argument(
            "--execute-approved-read-only",
            action="store_true",
            help="确认执行获准的 observation-bound CNInfo 官方只读 Search/profile",
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            if options["check_only"]:
                preflight = preflight_related_target_discovery_v1(
                    organization_id=options["organization_id"],
                    related_entity_observation_id=(options["related_entity_observation_id"]),
                )
                self.stdout.write(
                    json.dumps(
                        asdict(preflight),
                        cls=DjangoJSONEncoder,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return
            outcome = execute_related_target_discovery_v1(
                organization_id=options["organization_id"],
                related_entity_observation_id=options["related_entity_observation_id"],
            )
        except Exception as exc:
            code = getattr(exc, "code", None) or str(exc)
            raise CommandError(str(code)) from exc
        document: dict[str, object] = {
            "schema_version": "showra.related-target-discovery-execution.v1",
            "organization_id": outcome.organization_id,
            "related_target_discovery_attempt_id": (outcome.related_target_discovery_attempt_id),
            "related_entity_observation_id": outcome.related_entity_observation_id,
            "source_search_run_id": outcome.source_search_run_id,
            "target_search_run_id": outcome.target_search_run_id,
            "target_strategy_decision_id": outcome.target_strategy_decision_id,
            "target_candidate_observation_id": (outcome.target_candidate_observation_id),
            "target_profile_attempt_id": outcome.target_profile_attempt_id,
            "authority_hash": outcome.authority_hash,
            "result_hash": outcome.result_hash,
            "state": outcome.state,
            "provider_call_count": outcome.provider_call_count,
            "customer_side_effect_count": outcome.customer_side_effect_count,
            "external_write_count": outcome.external_write_count,
        }
        if outcome.committed is not None:
            document["receipt"] = outcome.committed.result.model_dump(mode="json")
        self.stdout.write(
            json.dumps(
                document,
                cls=DjangoJSONEncoder,
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
