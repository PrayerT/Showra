from __future__ import annotations

import hashlib
from datetime import timedelta
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from growth_runtime.portfolio_contracts import (
    GrowthLeadOutputV1,
    MarketProposalReviewV1,
    MarketResearchOutputV1,
    PortfolioAgentRole,
    PortfolioArtifactType,
    PortfolioArtifactWriteV1,
    PortfolioProposalRefV1,
    PortfolioRunInputV1,
    PortfolioRunLimitsV1,
    PortfolioStrategistOutputV1,
    ProposalRiskReviewV1,
    RiskReviewOutputV1,
    canonical_payload_hash,
)
from growth_runtime.portfolio_django_port import (
    DjangoPortfolioRuntimePortV1,
    PortfolioRuntimePersistenceConflict,
    build_portfolio_run_input,
)
from growth_runtime.portfolio_names import (
    GROWTH_LEAD_OUTPUT_SCHEMA_V1,
    MARKET_RESEARCH_OUTPUT_SCHEMA_V1,
    PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1,
    RISK_REVIEW_OUTPUT_SCHEMA_V1,
)
from portfolio.models import (
    ProductMarketHypothesis,
    SimulationScenarioStatus,
)
from portfolio.scan_services import (
    assess_frozen_portfolio,
    create_portfolio_snapshot_from_frozen_bundle,
)
from team_runtime.models import (
    AgentArtifact,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import TeamStatus
from tests.test_portfolio_scan_services import _create_runtime_graph

pytestmark = pytest.mark.django_db(transaction=True)

_ROLE_SCHEMAS = {
    PortfolioAgentRole.PORTFOLIO_STRATEGIST: PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1,
    PortfolioAgentRole.MARKET_RESEARCHER: MARKET_RESEARCH_OUTPUT_SCHEMA_V1,
    PortfolioAgentRole.RISK_REVIEWER: RISK_REVIEW_OUTPUT_SCHEMA_V1,
    PortfolioAgentRole.GROWTH_LEAD: GROWTH_LEAD_OUTPUT_SCHEMA_V1,
}


def _prepare_runtime(slug: str) -> tuple[dict[str, object], PortfolioRunInputV1]:
    graph = _create_runtime_graph(slug)
    team_run = graph["team_run"]
    snapshot = create_portfolio_snapshot_from_frozen_bundle(
        team_run=team_run,
        catalog_link=graph["catalog_link"],
        manifest_payload=graph["manifest"],
        catalog_bundle_payload=graph["catalog"],
    )
    assess_frozen_portfolio(
        team_run=team_run,
        portfolio_snapshot=snapshot,
        manifest_payload=graph["manifest"],
        override_bundle_payload=graph["overrides"],
        catalog_bundle_payload=graph["catalog"],
    )

    scenario = graph["scenario"]
    scenario.status = SimulationScenarioStatus.ACTIVE
    scenario.save(update_fields=["status", "updated_at"])

    team_run.refresh_from_db()
    binding = team_run.runtime_binding
    binding.desired_state = RuntimeDesiredState.RUNNING
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["desired_state", "observed_state", "updated_at"])

    team = team_run.team
    team.status = TeamStatus.ACTIVE
    team.active_runtime_binding = binding
    team.agent_roster_version = "company-growth-roster-v1"
    team.save(
        update_fields=[
            "status",
            "active_runtime_binding",
            "agent_roster_version",
            "updated_at",
        ]
    )

    limits = PortfolioRunLimitsV1()
    team_run.status = TeamRunStatus.QUEUED
    team_run.limits = limits.model_dump(mode="json")
    team_run.deadline_at = timezone.now() + timedelta(minutes=5)
    team_run.save(update_fields=["status", "limits", "deadline_at", "updated_at"])

    work_items: dict[PortfolioAgentRole, TeamWorkItem] = {}
    for role in PortfolioAgentRole:
        work_items[role] = TeamWorkItem.objects.create(
            organization=team_run.organization,
            execution_mode=team_run.execution_mode,
            correlation_id=team_run.correlation_id,
            simulation=True,
            scenario_id=scenario.id,
            team_run=team_run,
            assigned_role=role.value,
            work_type=f"PORTFOLIO_{role.value}",
            subject_type="PORTFOLIO_SNAPSHOT",
            subject_id=snapshot.id,
            input_refs=[],
            required_artifact_schema={"schema_version": _ROLE_SCHEMAS[role]},
            idempotency_key=f"{slug}:{role.value}",
            status=TeamWorkItemStatus.QUEUED,
            max_attempts=3,
            deadline_at=team_run.deadline_at,
            agent_definition_version=f"{role.value.lower()}-v1",
            prompt_version="portfolio-prompts-v1",
            model_snapshot=f"offline-local-models-v1:{role.value.lower()}",
            toolset_version="no-tools-v1",
        )

    run_input = build_portfolio_run_input(team_run_id=team_run.id)
    return graph | {"snapshot": snapshot, "work_items": work_items}, run_input


def _outputs(run_input: PortfolioRunInputV1):
    proposals = tuple(
        PortfolioProposalRefV1(
            proposal_key=f"proposal-{ordinal}",
            catalog_product_ref=candidate.catalog_product_ref,
            product_snapshot_ref=candidate.product_snapshot_ref,
            promotion_assessment_ref=candidate.promotion_assessment_ref,
            market_definition_ref=f"market-definition-{ordinal}",
            market_definition_hash=f"{ordinal}" * 64,
            supporting_evidence_refs=(f"evidence-{ordinal}",),
            reason_codes=("READY_PRODUCT_CANDIDATE",),
        )
        for ordinal, candidate in enumerate(run_input.eligible_candidates, start=1)
    )
    proposal_keys = tuple(proposal.proposal_key for proposal in proposals)
    strategist = PortfolioStrategistOutputV1(
        proposal_set_ref="proposal-set:sintera-ready:v1",
        artifact_payload_ref="payload:strategist:sintera-ready:v1",
        artifact_payload_hash="4" * 64,
        proposals=proposals,
        reason_codes=("SIX_READY_PROPOSALS_CREATED",),
    )
    market = MarketResearchOutputV1(
        proposal_set_ref=strategist.proposal_set_ref,
        artifact_payload_ref="payload:market:sintera-ready:v1",
        artifact_payload_hash="5" * 64,
        direct_customer_gate="PASS",
        proposal_reviews=tuple(
            MarketProposalReviewV1(
                proposal_key=key,
                direct_customer_gate="PASS",
                evidence_refs=(f"market-evidence-{ordinal}",),
                reason_codes=("DIRECT_CUSTOMER_GATE_PASSED",),
            )
            for ordinal, key in enumerate(proposal_keys, start=1)
        ),
        reason_codes=("DIRECT_CUSTOMER_GATE_PASSED",),
    )
    risk = RiskReviewOutputV1(
        proposal_set_ref=strategist.proposal_set_ref,
        artifact_payload_ref="payload:risk:sintera-ready:v1",
        artifact_payload_hash="6" * 64,
        decision="ALLOW",
        proposal_reviews=tuple(
            ProposalRiskReviewV1(
                proposal_key=key,
                decision="ALLOW",
                reason_codes=("OFFLINE_REPLAY_ONLY",),
            )
            for key in proposal_keys
        ),
        reason_codes=("OFFLINE_REPLAY_ONLY",),
    )
    lead = GrowthLeadOutputV1(
        artifact_payload_ref="payload:lead:sintera-ready:v1",
        artifact_payload_hash="7" * 64,
        decision="SELECT",
        selected_proposal_key=proposal_keys[0],
        reason_codes=("ELIGIBLE_PRODUCT_SELECTED",),
    )
    return strategist, market, risk, lead


def _artifact_write(
    *,
    run_input: PortfolioRunInputV1,
    role: PortfolioAgentRole,
    artifact_type: PortfolioArtifactType,
    structured_output,
    source_refs: tuple[str, ...],
) -> PortfolioArtifactWriteV1:
    content_hash = canonical_payload_hash(structured_output)
    idempotency_digest = hashlib.sha256(
        f"{run_input.team_run_id}:{role.value}:{content_hash}".encode()
    ).hexdigest()[:32]
    work_item_ref = {
        PortfolioAgentRole.PORTFOLIO_STRATEGIST: run_input.work_items.portfolio_strategist,
        PortfolioAgentRole.MARKET_RESEARCHER: run_input.work_items.market_researcher,
        PortfolioAgentRole.RISK_REVIEWER: run_input.work_items.risk_reviewer,
        PortfolioAgentRole.GROWTH_LEAD: run_input.work_items.growth_lead,
    }[role]
    return PortfolioArtifactWriteV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        team_run_id=run_input.team_run_id,
        scenario_id=run_input.scenario_id,
        work_item_ref=work_item_ref,
        producer_role=role,
        artifact_type=artifact_type,
        payload_schema_version=structured_output.schema_version,
        payload_ref=structured_output.artifact_payload_ref,
        payload_content_hash=structured_output.artifact_payload_hash,
        structured_output=structured_output,
        source_artifact_refs=source_refs,
        content_hash=content_hash,
        idempotency_key=f"portfolio-artifact:{idempotency_digest}",
    )


def test_django_port_admits_50_and_persists_exactly_four_artifacts_idempotently() -> None:
    graph, run_input = _prepare_runtime("django-port-success")
    port = DjangoPortfolioRuntimePortV1()

    admission = async_to_sync(port.admit_run)(run_input)
    assert admission.admitted is True
    assert admission.external_side_effect_count == 0

    source_refs: list[str] = []
    outputs = _outputs(run_input)
    receipts = []
    for role, artifact_type, output in zip(
        PortfolioAgentRole,
        PortfolioArtifactType,
        outputs,
        strict=True,
    ):
        write = _artifact_write(
            run_input=run_input,
            role=role,
            artifact_type=artifact_type,
            structured_output=output,
            source_refs=tuple(source_refs),
        )
        receipt = async_to_sync(port.persist_artifact)(write)
        replay = async_to_sync(port.persist_artifact)(write)
        assert replay == receipt
        assert receipt.external_side_effect_count == 0
        receipts.append(receipt)
        source_refs.append(receipt.artifact_ref)

    artifacts = list(
        AgentArtifact.objects.filter(team_run=graph["team_run"]).order_by("created_at")
    )
    assert len(artifacts) == 4
    assert [artifact.structured_payload for artifact in artifacts] == [
        output.model_dump(mode="json") for output in outputs
    ]
    assert all("external_payload" not in artifact.structured_payload for artifact in artifacts)
    assert all(artifact.status == "ACCEPTED" for artifact in artifacts)
    assert (
        TeamWorkItem.objects.filter(
            team_run=graph["team_run"],
            status=TeamWorkItemStatus.SUCCEEDED,
        ).count()
        == 4
    )
    assert (
        ProductMarketHypothesis.objects.filter(
            organization_id=graph["team_run"].organization_id
        ).count()
        == 0
    )
    assert graph["team_run"].mandate.total_budget == 0

    cross_scope = _artifact_write(
        run_input=run_input,
        role=PortfolioAgentRole.GROWTH_LEAD,
        artifact_type=PortfolioArtifactType.NEXT_ACTION_PROPOSAL,
        structured_output=outputs[-1],
        source_refs=tuple(source_refs[:3]),
    ).model_copy(update={"organization_id": str(uuid4())})
    with pytest.raises(PortfolioRuntimePersistenceConflict, match="SCOPE_NOT_FOUND"):
        async_to_sync(port.persist_artifact)(cross_scope)
    assert AgentArtifact.objects.filter(team_run=graph["team_run"]).count() == 4


def test_django_port_rejects_cross_scope_pause_and_post_admission_pause() -> None:
    graph, run_input = _prepare_runtime("django-port-fences")
    port = DjangoPortfolioRuntimePortV1()

    cross_scope = run_input.model_copy(update={"organization_id": str(uuid4())})
    blocked = async_to_sync(port.admit_run)(cross_scope)
    assert blocked.admitted is False
    assert blocked.reason_codes == ("PORTFOLIO_SCOPE_NOT_FOUND",)

    binding = graph["team_run"].runtime_binding
    binding.desired_state = RuntimeDesiredState.PAUSED
    binding.save(update_fields=["desired_state", "updated_at"])
    paused = async_to_sync(port.admit_run)(run_input)
    assert paused.admitted is False
    assert paused.reason_codes == ("RUNTIME_BINDING_FENCE_MISMATCH",)

    binding.desired_state = RuntimeDesiredState.RUNNING
    binding.save(update_fields=["desired_state", "updated_at"])
    assert async_to_sync(port.admit_run)(run_input).admitted is True

    binding.desired_state = RuntimeDesiredState.PAUSED
    binding.save(update_fields=["desired_state", "updated_at"])
    strategist = _outputs(run_input)[0]
    write = _artifact_write(
        run_input=run_input,
        role=PortfolioAgentRole.PORTFOLIO_STRATEGIST,
        artifact_type=PortfolioArtifactType.HYPOTHESIS_PROPOSAL,
        structured_output=strategist,
        source_refs=(),
    )
    with pytest.raises(PortfolioRuntimePersistenceConflict, match="BINDING_FENCE_MISMATCH"):
        async_to_sync(port.persist_artifact)(write)
    assert not AgentArtifact.objects.filter(team_run=graph["team_run"]).exists()

    binding.desired_state = RuntimeDesiredState.STOPPED
    binding.save(update_fields=["desired_state", "updated_at"])
    stopped = async_to_sync(port.admit_run)(run_input)
    assert stopped.admitted is False
    assert stopped.reason_codes == ("RUNTIME_BINDING_FENCE_MISMATCH",)

    binding.desired_state = RuntimeDesiredState.RUNNING
    binding.save(update_fields=["desired_state", "updated_at"])
    graph["team_run"].status = TeamRunStatus.FAILED
    graph["team_run"].completed_at = timezone.now()
    graph["team_run"].save(update_fields=["status", "completed_at", "updated_at"])
    terminal = async_to_sync(port.admit_run)(run_input)
    assert terminal.admitted is False
    assert terminal.reason_codes == ("TEAM_RUN_TERMINAL",)
