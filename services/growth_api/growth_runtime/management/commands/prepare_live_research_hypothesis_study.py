"""Apply one exact LIVE hypothesis preparation and create its BOUND Study."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from growth_runtime.live_research_hypothesis_study_preparation import (
    LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V1,
    LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V2,
    LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V3,
    LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V4,
    LiveResearchHypothesisStudyHandoffV1,
    LiveResearchHypothesisStudyHandoffV2,
    LiveResearchHypothesisStudyHandoffV3,
    LiveResearchHypothesisStudyHandoffV4,
    LiveResearchHypothesisStudyPreparationError,
    prepare_live_research_hypothesis_study_v1,
    prepare_live_research_hypothesis_study_v2,
    prepare_live_research_hypothesis_study_v3,
    prepare_live_research_hypothesis_study_v4,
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
    help = (
        "Retire one explicitly proven superseded LIVE Hypothesis, apply one "
        "hash-closed exact preparation, and create/replay one BOUND CNInfo "
        "Study. No latest-row discovery, model, Temporal, network, Search, "
        "SourceFetch, page, channel, or send operation is performed."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--handoff-json",
            required=True,
            help=(
                "Canonical showra.growth.live-research-hypothesis-study-"
                "handoff.v1, handoff.v2, handoff.v3, or handoff.v4 JSON including "
                "its handoff_hash"
            ),
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            raw_handoff = json.loads(options["handoff_json"])
        except (TypeError, ValueError) as exc:
            raise CommandError("--handoff-json must be one JSON object") from exc
        if not isinstance(raw_handoff, dict):
            raise CommandError("--handoff-json must be one JSON object")
        try:
            if (
                raw_handoff.get("schema_version")
                == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V4
            ):
                handoff = LiveResearchHypothesisStudyHandoffV4.model_validate(raw_handoff)
            elif (
                raw_handoff.get("schema_version")
                == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V3
            ):
                handoff = LiveResearchHypothesisStudyHandoffV3.model_validate(raw_handoff)
            elif (
                raw_handoff.get("schema_version")
                == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V2
            ):
                handoff = LiveResearchHypothesisStudyHandoffV2.model_validate(raw_handoff)
            elif (
                raw_handoff.get("schema_version")
                == LIVE_RESEARCH_HYPOTHESIS_STUDY_HANDOFF_SCHEMA_V1
            ):
                handoff = LiveResearchHypothesisStudyHandoffV1.model_validate(raw_handoff)
            else:
                raise ValueError("unsupported hypothesis/Study handoff schema")
        except (TypeError, ValueError) as exc:
            raise CommandError(
                "LIVE_HYPOTHESIS_STUDY_HANDOFF_INVALID: invalid schema or hash"
            ) from exc
        try:
            canonical_plan = (
                handoff.canonical_study_provider_plan
                if isinstance(handoff, LiveResearchHypothesisStudyHandoffV3)
                else None
            )
            with load_cninfo_canonical_search_v1(
                provider_id=CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
                provider_version=CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
                response_receipt_key_id=(
                    canonical_plan.response_receipt_key_id
                    if canonical_plan is not None
                    else handoff.response_receipt_key_id
                ),
                response_receipt_key_version=(
                    canonical_plan.response_receipt_key_version
                    if canonical_plan is not None
                    else handoff.response_receipt_key_version
                ),
                terms_content_hash=(
                    canonical_plan.terms_content_hash
                    if canonical_plan is not None
                    else handoff.terms_content_hash
                ),
                network_policy_hash=(
                    canonical_plan.network_policy_hash
                    if canonical_plan is not None
                    else handoff.network_policy_hash
                ),
                regions=(
                    canonical_plan.geographic_regions if canonical_plan is not None else ("CN",)
                ),
                locator_handoff_sink=_forbid_locator_handoff,
            ) as loaded:
                if isinstance(handoff, LiveResearchHypothesisStudyHandoffV4):
                    result = prepare_live_research_hypothesis_study_v4(
                        handoff=handoff,
                        provider=loaded.provider,
                    )
                elif isinstance(handoff, LiveResearchHypothesisStudyHandoffV3):
                    result = prepare_live_research_hypothesis_study_v3(
                        handoff=handoff,
                        provider=loaded.provider,
                    )
                elif isinstance(handoff, LiveResearchHypothesisStudyHandoffV2):
                    result = prepare_live_research_hypothesis_study_v2(
                        handoff=handoff,
                        provider=loaded.provider,
                    )
                else:
                    result = prepare_live_research_hypothesis_study_v1(
                        handoff=handoff,
                        provider=loaded.provider,
                    )
        except (
            CninfoCanonicalLoaderError,
            LiveResearchHypothesisStudyPreparationError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                result.as_document(),
                ensure_ascii=False,
                sort_keys=True,
            )
        )


__all__ = ["Command"]
