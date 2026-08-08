from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_ai.models.function import FunctionModel

from growth_runtime.portfolio_activities import InMemoryOfflineReplayPortfolioPort
from growth_runtime.portfolio_agents import (
    PORTFOLIO_AGENT_ACTIVITY_CONFIG,
    PORTFOLIO_OFFLINE_AGENTS,
)
from growth_runtime.portfolio_contracts import (
    PORTFOLIO_AGENT_ORDER,
    PortfolioAgentRole,
    PortfolioArtifactType,
    PortfolioArtifactWriteV1,
    PortfolioCandidateRefV1,
    PortfolioProposalRefV1,
    PortfolioRunInputV1,
    PortfolioStrategistOutputV1,
    canonical_payload_hash,
)
from growth_runtime.portfolio_names import (
    GROWTH_LEAD_AGENT_V1,
    MARKET_RESEARCHER_AGENT_V1,
    PORTFOLIO_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1,
    PORTFOLIO_OFFLINE_REPLAY_WORKFLOW_V1,
    PORTFOLIO_STRATEGIST_AGENT_V1,
    RISK_REVIEWER_AGENT_V1,
)
from growth_runtime.portfolio_runtime import (
    PORTFOLIO_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES,
    PORTFOLIO_OFFLINE_REPLAY_PROFILE,
    _portfolio_build_sources,
    assert_portfolio_offline_replay_registry,
    portfolio_offline_replay_build_id,
)
from tests.portfolio_runtime_fixtures import portfolio_run_input


def test_portfolio_run_contract_is_ref_only_and_fails_closed_outside_profile() -> None:
    run_input = portfolio_run_input()
    payload = run_input.model_dump(mode="json")

    assert payload["execution_mode"] == "DRY_RUN"
    assert payload["execution_profile"] == "OFFLINE_REPLAY"
    assert payload["assessed_product_count"] == 50
    assert "products" not in payload
    assert "documents" not in payload
    assert "credentials" not in payload

    for field, value in (
        ("execution_mode", "LIVE"),
        ("execution_profile", "CONNECTED_AI"),
        ("assessed_product_count", 49),
    ):
        invalid = {**payload, field: value}
        with pytest.raises(ValidationError):
            PortfolioRunInputV1.model_validate(invalid)

    with pytest.raises(ValidationError):
        PortfolioRunInputV1.model_validate({**payload, "catalog_document": {"secret": True}})


def test_portfolio_run_contract_rejects_duplicate_candidate_lineage() -> None:
    run_input = portfolio_run_input()
    duplicate = run_input.eligible_candidates[0].model_copy(
        update={"promotion_assessment_ref": "promotion-assessment:duplicate:v1"}
    )
    with pytest.raises(ValidationError, match="product snapshot refs must be unique"):
        PortfolioRunInputV1.model_validate(
            {
                **run_input.model_dump(mode="json"),
                "eligible_candidates": [
                    run_input.eligible_candidates[0].model_dump(mode="json"),
                    duplicate.model_dump(mode="json"),
                ],
            }
        )


def test_offline_registry_has_exact_four_roles_and_only_local_models() -> None:
    assert_portfolio_offline_replay_registry()
    assert PORTFOLIO_AGENT_ORDER == (
        PortfolioAgentRole.PORTFOLIO_STRATEGIST,
        PortfolioAgentRole.MARKET_RESEARCHER,
        PortfolioAgentRole.RISK_REVIEWER,
        PortfolioAgentRole.GROWTH_LEAD,
    )
    assert PORTFOLIO_OFFLINE_REPLAY_PROFILE.agent_names == (
        PORTFOLIO_STRATEGIST_AGENT_V1,
        MARKET_RESEARCHER_AGENT_V1,
        RISK_REVIEWER_AGENT_V1,
        GROWTH_LEAD_AGENT_V1,
    )
    assert PORTFOLIO_OFFLINE_REPLAY_PROFILE.provider_names == ()
    assert PORTFOLIO_OFFLINE_REPLAY_PROFILE.tool_names == ()
    assert PORTFOLIO_OFFLINE_REPLAY_PROFILE.customer_side_effects_enabled is False
    assert PORTFOLIO_OFFLINE_REPLAY_PROFILE.hypothesis_application_enabled is False
    assert [type(agent.model) for agent in PORTFOLIO_OFFLINE_AGENTS] == [FunctionModel] * 4


def test_temporal_names_and_agent_limits_are_explicit_and_bounded() -> None:
    assert PORTFOLIO_OFFLINE_REPLAY_WORKFLOW_V1 == (
        "showra.growth.portfolio_team_run.offline_replay.v1"
    )
    assert PORTFOLIO_AGENT_ACTIVITY_CONFIG["schedule_to_close_timeout"] == timedelta(seconds=20)
    assert PORTFOLIO_AGENT_ACTIVITY_CONFIG["start_to_close_timeout"] == timedelta(seconds=10)
    retry_policy = PORTFOLIO_AGENT_ACTIVITY_CONFIG["retry_policy"]
    assert retry_policy is not None
    assert retry_policy.maximum_attempts == 2
    limits = portfolio_run_input().limits
    assert limits.max_work_items == 4
    assert limits.max_agent_turns == 4
    assert limits.max_model_requests == 4
    assert limits.max_tool_calls == 0
    assert limits.max_parallel_agents == 1
    assert limits.deadline_seconds == 120
    assert limits.persistence_activity_attempts == 3


def test_portfolio_worker_has_a_stable_versioned_deployment_identity(monkeypatch) -> None:
    monkeypatch.delenv("GROWTH_PORTFOLIO_RUNTIME_BUILD_ID", raising=False)
    service_root = Path(__file__).resolve().parents[1]
    relative_sources = tuple(
        source.relative_to(service_root).as_posix()
        for source in _portfolio_build_sources(service_root)
    )

    assert PORTFOLIO_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1 == ("showra-growth-portfolio-offline-replay")
    assert relative_sources == tuple(sorted(set(relative_sources)))
    assert {
        "growth_runtime/portfolio_workflows.py",
        "portfolio/hypothesis_services.py",
        "team_runtime/portfolio_services.py",
        "pyproject.toml",
        "uv.lock",
    }.issubset(relative_sources)
    for package_name in PORTFOLIO_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES:
        assert any(path.startswith(f"{package_name}/") for path in relative_sources)
    first = portfolio_offline_replay_build_id()
    second = portfolio_offline_replay_build_id()
    assert first == second
    assert first.startswith("slice2-portfolio-")
    assert len(first.removeprefix("slice2-portfolio-")) == 16


@pytest.mark.asyncio
async def test_in_memory_artifact_port_is_idempotent_and_zero_side_effect() -> None:
    run_input = portfolio_run_input()
    port = InMemoryOfflineReplayPortfolioPort()
    admission = await port.admit_run(run_input)
    structured_output = PortfolioStrategistOutputV1(
        proposal_set_ref="proposal-set:pm-gear-v1",
        artifact_payload_ref="hypothesis-proposal-set:sintera-ready:v1",
        artifact_payload_hash="5" * 64,
        proposals=(
            PortfolioProposalRefV1(
                proposal_key="proposal-pm-gear-v1",
                catalog_product_ref="catalog-product:pm-gear-001",
                product_snapshot_ref="product-snapshot:pm-gear-001:v7",
                promotion_assessment_ref="promotion-assessment:pm-gear-001:v1",
                market_definition_ref="market-definition:pm-gear-power-tools:v1",
                market_definition_hash="7" * 64,
                supporting_evidence_refs=("evidence:pm-gear-direct-chain:v1",),
                reason_codes=("DIRECT_COMPONENT_PROCUREMENT_PATH",),
            ),
        ),
        reason_codes=("PROPOSAL_SET_READY",),
    )
    write = PortfolioArtifactWriteV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        team_run_id=run_input.team_run_id,
        scenario_id=run_input.scenario_id,
        work_item_ref=run_input.work_items.portfolio_strategist,
        producer_role=PortfolioAgentRole.PORTFOLIO_STRATEGIST,
        artifact_type=PortfolioArtifactType.HYPOTHESIS_PROPOSAL,
        payload_schema_version="showra.growth.portfolio-strategist-output.v1",
        payload_ref="hypothesis-proposal-set:sintera-ready:v1",
        payload_content_hash="5" * 64,
        structured_output=structured_output,
        content_hash=canonical_payload_hash(structured_output),
        idempotency_key="portfolio-artifact-idempotency-v1",
    )

    first = await port.persist_artifact(write)
    second = await port.persist_artifact(write)

    assert admission.admitted is True
    assert first == second
    assert len(port.artifact_writes) == 1
    assert port.provider_call_count == 0
    assert port.external_side_effect_count == 0


def test_candidate_contract_contains_only_refs_and_hashes() -> None:
    fields = set(PortfolioCandidateRefV1.model_fields)
    assert fields == {
        "catalog_product_ref",
        "product_snapshot_ref",
        "product_snapshot_hash",
        "promotion_assessment_ref",
        "promotion_assessment_hash",
    }
    assert "structured_output" in PortfolioArtifactWriteV1.model_fields
    assert {"payload_ref", "payload_content_hash"}.issubset(PortfolioArtifactWriteV1.model_fields)
