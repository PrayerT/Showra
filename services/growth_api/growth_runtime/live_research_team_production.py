"""Deterministic production adapters for the Agent-led LIVE research TeamRun.

The adapters in this module decide only runtime admission and DB identity.  They
do not select a product, market, query, company, source, or business outcome;
those choices must arrive through typed Agent Artifacts and deterministic
application gates.
"""

from __future__ import annotations

import uuid

from .live_research_doubao_search import LiveResearchDoubaoSearchExecutorV1
from .live_research_official_batch_adapter import (
    LiveResearchOfficialBatchSearchExecutorV2,
    build_live_research_official_batch_adapter_from_v1,
)
from .live_research_official_search import (
    CninfoOfficialSearchExecutorV1,
    LiveResearchOfficialSearchExecutorV1,
)
from .live_research_team_contracts import (
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunAdmissionV1,
    LiveResearchTeamRunInputV1,
)
from .live_research_team_django_port import (
    DjangoPostgresLiveResearchTeamRuntimePortV1,
    LiveResearchAdmissionPolicyV1,
    LiveResearchAgentInputProjectionServiceV2,
    LiveResearchSubjectResolverV1,
    LiveResearchTeamPersistenceConflict,
    ResolvedLiveResearchSubjectV1,
)


def _mandate_identity(run_input: LiveResearchTeamRunInputV1) -> tuple[uuid.UUID, int]:
    prefix = "growth-mandate:"
    if not run_input.mandate_ref.startswith(prefix):
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_MANDATE_REF_INVALID",
            "Agent-led LIVE TeamRun requires a growth-mandate ref",
        )
    body = run_input.mandate_ref.removeprefix(prefix)
    raw_id, separator, raw_version = body.partition(":v")
    try:
        mandate_id = uuid.UUID(raw_id)
        version = int(raw_version)
    except (TypeError, ValueError) as exc:
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_MANDATE_REF_INVALID",
            "Mandate ref does not contain a canonical UUID and version",
        ) from exc
    if (
        separator != ":v"
        or raw_id != str(mandate_id)
        or raw_version != str(version)
        or version < 1
        or version != run_input.mandate_version
        or run_input.subject_ref != run_input.mandate_ref
        or run_input.subject_content_hash != run_input.mandate_content_hash
    ):
        raise LiveResearchTeamPersistenceConflict(
            "LIVE_RESEARCH_MANDATE_REF_INVALID",
            "Mandate subject and immutable TeamRun fence do not match",
        )
    return mandate_id, version


class DjangoMandateLiveResearchSubjectResolverV1(LiveResearchSubjectResolverV1):
    """Resolve the initial company-team subject without making a business choice."""

    def resolve(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> ResolvedLiveResearchSubjectV1:
        mandate_id, version = _mandate_identity(run_input)
        return ResolvedLiveResearchSubjectV1(
            subject_ref=run_input.mandate_ref,
            subject_content_hash=run_input.mandate_content_hash,
            subject_type="GROWTH_MANDATE",
            subject_id=mandate_id,
            subject_version=version,
        )


class DeterministicLiveResearchAdmissionPolicyV1(LiveResearchAdmissionPolicyV1):
    """Expose all nine roles while admitting only currently meaningful calls.

    The SourceVerifier is admitted as a requested stage but the Workflow still
    requires independent Search/SourceFetch evidence before invoking it.
    Content and Engagement are visible DEFER entries until their later domain
    events exist; neither role is silently omitted or treated as failed.
    """

    _INITIAL_RUN_ROLES = frozenset(
        {
            LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
            LiveResearchTeamRoleV1.MARKET_RESEARCHER,
            LiveResearchTeamRoleV1.GROWTH_LEAD,
            LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
            LiveResearchTeamRoleV1.RISK_REVIEWER,
            LiveResearchTeamRoleV1.SOURCE_VERIFIER,
            LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
        }
    )

    def admit(
        self,
        run_input: LiveResearchTeamRunInputV1,
        subject: ResolvedLiveResearchSubjectV1,
    ) -> LiveResearchTeamRunAdmissionV1:
        if (
            subject.subject_type != "GROWTH_MANDATE"
            or subject.subject_ref != run_input.mandate_ref
            or subject.subject_content_hash != run_input.mandate_content_hash
        ):
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_SUBJECT_NOT_ADMISSIBLE",
                "initial TeamRun must be scoped to its immutable Mandate",
            )
        product_truth = run_input.product_truth_receipt
        if product_truth is None:
            raise LiveResearchTeamPersistenceConflict(
                "LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_REQUIRED",
                "production TeamRun requires the Supervisor's Catalog materialization receipt",
            )
        if not product_truth.portfolio_admitted:
            return LiveResearchTeamRunAdmissionV1(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                admitted=False,
                reason_codes=("LIVE_PRODUCT_TRUTH_ZERO_READY",),
                role_directives=tuple(
                    LiveResearchRoleDirectiveV1(
                        role=item.role,
                        work_item_ref=item.work_item_ref,
                        disposition=LiveResearchRoleDispositionV1.BLOCK,
                        reason_codes=("LIVE_PRODUCT_TRUTH_ZERO_READY",),
                    )
                    for item in run_input.role_work_items
                ),
            )
        directives: list[LiveResearchRoleDirectiveV1] = []
        for item in run_input.role_work_items:
            if item.role in self._INITIAL_RUN_ROLES:
                directives.append(
                    LiveResearchRoleDirectiveV1(
                        role=item.role,
                        work_item_ref=item.work_item_ref,
                        disposition=LiveResearchRoleDispositionV1.RUN,
                        reason_codes=("ROLE_READY_FOR_AGENT_LED_RESEARCH",),
                    )
                )
            elif item.role == LiveResearchTeamRoleV1.CONTENT_SPECIALIST:
                directives.append(
                    LiveResearchRoleDirectiveV1(
                        role=item.role,
                        work_item_ref=item.work_item_ref,
                        disposition=LiveResearchRoleDispositionV1.DEFER,
                        reason_codes=("CONTENT_WAITING_FOR_QUALIFIED_JOURNEY",),
                        wake_event_type="QUALIFIED_JOURNEY_READY",
                    )
                )
            else:
                directives.append(
                    LiveResearchRoleDirectiveV1(
                        role=item.role,
                        work_item_ref=item.work_item_ref,
                        disposition=LiveResearchRoleDispositionV1.DEFER,
                        reason_codes=("ENGAGEMENT_WAITING_FOR_VERIFIED_EVENT",),
                        wake_event_type="VERIFIED_ENGAGEMENT_EVENT_RECEIVED",
                    )
                )
        return LiveResearchTeamRunAdmissionV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            admitted=True,
            reason_codes=("AGENT_LED_LIVE_RESEARCH_SCOPE_ADMITTED",),
            role_directives=tuple(directives),
        )


def build_django_live_research_team_port_v2(
    *,
    agent_input_projection_service: LiveResearchAgentInputProjectionServiceV2,
    official_search_executor: LiveResearchOfficialSearchExecutorV1 | None = None,
    official_batch_executor: LiveResearchOfficialBatchSearchExecutorV2 | None = None,
    doubao_search_executor: LiveResearchDoubaoSearchExecutorV1 | None = None,
) -> DjangoPostgresLiveResearchTeamRuntimePortV1:
    """Build the real PostgreSQL port; a fixture projection can never be implicit."""

    if official_batch_executor is None and isinstance(
        official_search_executor, CninfoOfficialSearchExecutorV1
    ):
        official_batch_executor = build_live_research_official_batch_adapter_from_v1(
            official_search_executor
        )

    return DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=DjangoMandateLiveResearchSubjectResolverV1(),
        admission_policy=DeterministicLiveResearchAdmissionPolicyV1(),
        agent_input_projection_service=agent_input_projection_service,
        official_search_executor=official_search_executor,
        official_batch_executor=official_batch_executor,
        doubao_search_executor=doubao_search_executor,
    )


__all__ = [
    "DeterministicLiveResearchAdmissionPolicyV1",
    "DjangoMandateLiveResearchSubjectResolverV1",
    "build_django_live_research_team_port_v2",
]
