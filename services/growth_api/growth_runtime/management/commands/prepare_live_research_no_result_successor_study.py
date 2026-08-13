"""Apply or exactly replay one no-result successor Study handoff."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_hypothesis_study_preparation import (
    LiveResearchHypothesisStudyPreparationError,
    build_live_research_no_result_successor_study_v1,
    check_live_research_no_result_successor_study_v1,
    prepare_live_research_no_result_successor_study_v1,
)
from growth_runtime.management.commands.build_live_research_no_result_successor_study import (
    add_no_result_successor_arguments,
    no_result_successor_request_from_options,
)
from providers.cninfo_canonical_loader import (
    CninfoCanonicalLoaderError,
    load_cninfo_canonical_search_v1,
)
from providers.cninfo_canonical_search import (
    CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
    CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
)


def _forbid_locator_handoff(_handoffs: tuple[object, ...]) -> None:
    raise RuntimeError("pre-I/O preparation must never produce locator handoffs")


class Command(BaseCommand):
    help = "Server-build then check or apply one refs-only no-result successor."

    def add_arguments(self, parser) -> None:
        add_no_result_successor_arguments(parser)
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--check-only", action="store_true")
        mode.add_argument("--execute-approved-preparation", action="store_true")

    def handle(self, *args: object, **options: object) -> None:
        try:
            request = no_result_successor_request_from_options(options)
            handoff = build_live_research_no_result_successor_study_v1(request=request)
        except (TypeError, ValueError) as exc:
            raise CommandError("LIVE_RESEARCH_NO_RESULT_SUCCESSOR_BUILD_INPUT_INVALID") from exc
        except LiveResearchHypothesisStudyPreparationError as exc:
            raise CommandError(str(exc)) from exc
        plan = handoff.canonical_study_provider_plan
        try:
            with load_cninfo_canonical_search_v1(
                provider_id=CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
                provider_version=CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
                response_receipt_key_id=plan.response_receipt_key_id,
                response_receipt_key_version=plan.response_receipt_key_version,
                terms_content_hash=plan.terms_content_hash,
                network_policy_hash=plan.network_policy_hash,
                regions=plan.geographic_regions,
                locator_handoff_sink=_forbid_locator_handoff,
            ) as loaded:
                if options["check_only"]:
                    check_live_research_no_result_successor_study_v1(
                        handoff=handoff,
                        provider=loaded.provider,
                    )
                    result_document = {
                        "status": "READY",
                        "handoff": handoff.model_dump(mode="json"),
                        "provider_call_count": 0,
                        "model_request_count": 0,
                        "network_call_count": 0,
                        "source_fetch_count": 0,
                        "search_run_write_count": 0,
                        "page_write_count": 0,
                        "provider_send_count": 0,
                        "customer_side_effect_count": 0,
                        "external_write_count": 0,
                    }
                else:
                    result = prepare_live_research_no_result_successor_study_v1(
                        handoff=handoff,
                        provider=loaded.provider,
                    )
                    result_document = result.as_document()
        except (
            CninfoCanonicalLoaderError,
            LiveResearchHypothesisStudyPreparationError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result_document, ensure_ascii=False, sort_keys=True))


__all__ = ["Command"]
