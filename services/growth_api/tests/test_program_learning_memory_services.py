from __future__ import annotations

import asyncio
import copy
import json
from datetime import timedelta

import pytest

from audit.models import AuditEvent
from experiments.models import AutopilotCampaign
from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from experiments.program_evaluation_services import complete_and_evaluate_program_campaign
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_django_port_v2 import build_program_journey_run_input
from journeys.models import DeliveryAttemptStatus, EngagementEventType, GateOutcome
from journeys.slice4_program_scenario import build_sintera_slice4_program_provider_bundle
from portfolio.contracts import canonical_sha256
from team_runtime.models import AgentRole, MemoryRecord, MemoryRecordStatus, TeamRun
from team_runtime.program_journey_services import (
    apply_and_finalize_program_journey_team_run,
    prepare_program_journey_team_run,
)
from team_runtime.program_memory_services import (
    PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION,
    PROGRAM_JOURNEY_LEDGER_KEY,
    ProgramMemoryError,
    record_completed_program_campaign_memory,
    resolve_active_program_memory,
    verified_program_memory_hash,
)
from teams.models import ExecutionMode
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_program_campaign_services import _command, _promoted_program
from tests.test_program_journey_django_temporal_integration import (
    _run_program_workflow,
)

pytestmark = pytest.mark.django_db(transaction=True)


def _prepared_program_campaign(slug: str):
    graph, _source_providers, program = _promoted_program(slug)
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = program.runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    campaign = create_dry_run_growth_program_campaign(**_command(graph, program))
    prepared = prepare_program_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign.campaign_id,
    )
    providers = build_sintera_slice4_program_provider_bundle()
    return graph, program, campaign, prepared, providers


def _complete_program_team_run(*, prepared, providers) -> None:
    run_input = build_program_journey_run_input(
        team_run_id=prepared.team_run_id,
        providers=providers,
    )
    temporal_result = asyncio.run(_run_program_workflow(run_input, providers))
    assert temporal_result.external_side_effect_count == 0
    summary = apply_and_finalize_program_journey_team_run(temporal_result=temporal_result)
    assert summary.status == "COMPLETED"
    assert providers.external_side_effect_count == 0


def test_completed_program_campaign_creates_hashed_context_only_learning_memory() -> None:
    graph, program, campaign_result, prepared, providers = _prepared_program_campaign(
        "program-learning-memory-golden"
    )
    campaign = AutopilotCampaign.objects.get(id=campaign_result.campaign_id)
    seed = MemoryRecord.objects.get(
        scope_id=program.id,
        version=1,
    )
    _complete_program_team_run(prepared=prepared, providers=providers)

    # A completed TeamRun is not enough: Campaign completion/evaluation must commit first.
    with pytest.raises(
        ProgramMemoryError,
        match="PROGRAM_MEMORY_CAMPAIGN_NOT_COMPLETED",
    ):
        record_completed_program_campaign_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            campaign_id=campaign.id,
            team_run_id=prepared.team_run_id,
        )

    complete_and_evaluate_program_campaign(
        organization_id=graph["organization"].id,
        campaign_id=campaign.id,
        team_run_id=prepared.team_run_id,
    )
    campaign.refresh_from_db()

    # A completion flag without its canonical Campaign receipt remains fail-closed.
    original_statistics = copy.deepcopy(campaign.statistics)
    drifted_statistics = copy.deepcopy(original_statistics)
    drifted_statistics["completion_evaluation"]["content_hash"] = "sha256:" + "0" * 64
    AutopilotCampaign.objects.filter(id=campaign.id).update(statistics=drifted_statistics)
    with pytest.raises(
        ProgramMemoryError,
        match="PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INVALID",
    ):
        record_completed_program_campaign_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            campaign_id=campaign.id,
            team_run_id=prepared.team_run_id,
        )
    AutopilotCampaign.objects.filter(id=campaign.id).update(statistics=original_statistics)

    rehashed_statistics = copy.deepcopy(original_statistics)
    rehashed_evaluation = rehashed_statistics["completion_evaluation"]
    rehashed_evaluation["artifact_receipts"].pop()
    rehashed_unsigned = dict(rehashed_evaluation)
    rehashed_unsigned.pop("content_hash")
    rehashed_evaluation["content_hash"] = canonical_sha256(rehashed_unsigned)
    AutopilotCampaign.objects.filter(id=campaign.id).update(statistics=rehashed_statistics)
    with pytest.raises(
        ProgramMemoryError,
        match="PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INVALID",
    ):
        record_completed_program_campaign_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            campaign_id=campaign.id,
            team_run_id=prepared.team_run_id,
        )
    AutopilotCampaign.objects.filter(id=campaign.id).update(statistics=original_statistics)

    # Every deterministic runtime stage must retain its full PostgreSQL receipt.
    team_run = TeamRun.objects.get(id=prepared.team_run_id)
    original_usage = copy.deepcopy(team_run.usage)
    missing_receipt_usage = copy.deepcopy(original_usage)
    missing_receipt_usage[PROGRAM_JOURNEY_LEDGER_KEY]["entries"].pop()
    TeamRun.objects.filter(id=team_run.id).update(usage=missing_receipt_usage)
    with pytest.raises(
        ProgramMemoryError,
        match="PROGRAM_MEMORY_STAGE_RECEIPT_INCOMPLETE",
    ):
        record_completed_program_campaign_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            campaign_id=campaign.id,
            team_run_id=team_run.id,
        )
    TeamRun.objects.filter(id=team_run.id).update(usage=original_usage)

    # Rebinding the completed receipt to another mode cannot enter this Program stream.
    TeamRun.objects.filter(id=team_run.id).update(execution_mode=ExecutionMode.SANDBOX)
    with pytest.raises(
        ProgramMemoryError,
        match="PROGRAM_MEMORY_TEAM_RUN_SET_INVALID",
    ):
        record_completed_program_campaign_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            campaign_id=campaign.id,
            team_run_id=team_run.id,
        )
    TeamRun.objects.filter(id=team_run.id).update(execution_mode=ExecutionMode.DRY_RUN)

    learned = record_completed_program_campaign_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        campaign_id=campaign.id,
        team_run_id=team_run.id,
        request_id="program-learning-memory-golden:v1",
    )
    replay = record_completed_program_campaign_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        campaign_id=campaign.id,
        team_run_id=team_run.id,
        request_id="program-learning-memory-golden:replay",
    )

    memory = MemoryRecord.objects.get(id=learned.memory_id)
    seed.refresh_from_db()
    assert learned.created is True
    assert replay.created is False
    assert replay.memory_id == learned.memory_id
    assert replay.content_hash == learned.content_hash
    assert learned.version == 2
    assert memory.status == MemoryRecordStatus.ACTIVE
    assert seed.status == MemoryRecordStatus.SUPERSEDED
    assert memory.supersedes_id == seed.id
    assert memory.source_artifact is not None
    assert memory.source_artifact.producer_role == AgentRole.ENGAGEMENT_AGENT
    assert memory.structured_value["schema_version"] == (PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION)
    assert memory.structured_value["authority_boundary"] == {
        "can_inform_strategy": True,
        "can_authorize_delivery": False,
        "can_override_suppression": False,
        "can_expand_budget_or_region": False,
    }
    assert memory.structured_value["learning_evidence_boundary"] == {
        "structured_results_only": True,
        "contains_customer_contact_data": False,
        "execution_mode": ExecutionMode.DRY_RUN,
        "simulation": True,
        "real_market_evidence": False,
    }

    current = memory.structured_value["latest_campaign_results"]["current_results"]
    cumulative = memory.structured_value["cumulative_results"]
    assert current == cumulative
    assert current["completed_campaign_count"] == 1
    assert current["processed_account_count"] == 8
    assert current["gate_outcomes"] == {
        GateOutcome.FAIL: 1,
        GateOutcome.PASS: 6,
        GateOutcome.UNKNOWN: 1,
    }
    assert current["initial_delivered_count"] == 6
    assert current["followup_delivered_count"] == 1
    assert current["provider_receipt_count"] == 7
    assert current["delivery_statuses"] == {DeliveryAttemptStatus.DELIVERED: 7}
    assert current["engagement_event_types"] == {
        EngagementEventType.INQUIRY_SUBMITTED: 1,
        EngagementEventType.PAGE_OPENED: 2,
        EngagementEventType.SAMPLE_REQUESTED: 1,
        EngagementEventType.SPEC_VIEWED: 1,
        EngagementEventType.UNSUBSCRIBED: 1,
    }
    assert current["deep_behavior_event_count"] == 1
    assert current["deep_behavior_account_count"] == 1
    assert current["simulated_high_value_event_count"] == 2
    assert current["active_suppression_count"] == 1
    assert current["completed_followups"] == 1

    source_types = [item["type"] for item in memory.source_refs]
    assert source_types.count("AGENT_ARTIFACT") == 4
    assert source_types.count("PROGRAM_JOURNEY_STAGE_RECEIPT") == 4
    assert source_types.count("PROVIDER_DELIVERY_RECEIPT") == 7
    assert source_types.count("COMPLETED_TEAM_RUN") == 1
    assert source_types.count("COMPLETED_PROGRAM_CAMPAIGN") == 1
    assert source_types.count("PROGRAM_CAMPAIGN_STRUCTURED_RESULT") == 1
    assert all(
        item["ref"].startswith("delivery-attempt:")
        for item in memory.source_refs
        if item["type"] == "PROVIDER_DELIVERY_RECEIPT"
    )
    assert learned.content_hash == verified_program_memory_hash(memory)
    assert memory.valid_from == campaign.completed_at
    assert memory.expires_at is not None
    assert memory.expires_at <= memory.valid_from + timedelta(days=30)
    if program.mandate.expires_at is not None:
        assert memory.expires_at <= program.mandate.expires_at

    serialized = json.dumps(
        {
            "structured_value": memory.structured_value,
            "source_refs": memory.source_refs,
        },
        sort_keys=True,
    )
    assert "@example.invalid" not in serialized
    assert "sim-account-" not in serialized
    assert MemoryRecord.objects.filter(scope_id=program.id).count() == 2
    assert (
        AuditEvent.objects.filter(
            organization=graph["organization"],
            action="growth_program.memory.learned",
            entity_id=memory.id,
        ).count()
        == 1
    )

    historical = resolve_active_program_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        as_of=program.started_at,
    )
    current_projection = resolve_active_program_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        as_of=campaign.completed_at,
    )
    assert historical.memory_id == seed.id
    assert current_projection.memory_id == memory.id
    assert providers.external_side_effect_count == 0


def test_program_learning_memory_rejects_an_unfinished_run_without_mutation() -> None:
    graph, program, campaign, prepared, providers = _prepared_program_campaign(
        "program-learning-memory-unfinished"
    )

    with pytest.raises(
        ProgramMemoryError,
        match="PROGRAM_MEMORY_CAMPAIGN_NOT_COMPLETED",
    ):
        record_completed_program_campaign_memory(
            organization_id=graph["organization"].id,
            growth_program_id=program.id,
            campaign_id=campaign.campaign_id,
            team_run_id=prepared.team_run_id,
        )

    assert MemoryRecord.objects.filter(scope_id=program.id).count() == 1
    assert not AuditEvent.objects.filter(action="growth_program.memory.learned").exists()
    assert providers.external_side_effect_count == 0
