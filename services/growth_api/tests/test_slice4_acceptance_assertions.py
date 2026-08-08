from __future__ import annotations

import pytest

from experiments.graduation_policy import GraduationDecisionKind
from experiments.program_evaluation_services import complete_and_evaluate_program_campaign
from growth_runtime.slice4_acceptance import (
    assert_graduation_branch_matrix,
    assert_slice4_program_ledger,
)
from team_runtime.program_memory_services import record_completed_program_campaign_memory
from tests.test_program_learning_memory_services import (
    _complete_program_team_run,
    _prepared_program_campaign,
)


def test_slice4_fixed_graduation_matrix_covers_all_five_deterministic_branches() -> None:
    evidence = assert_graduation_branch_matrix()

    assert {item.decision for item in evidence} == {item.value for item in GraduationDecisionKind}
    assert len({item.input_hash for item in evidence}) == 5
    assert all(item.reason_codes for item in evidence)


@pytest.mark.django_db(transaction=True)
def test_slice4_ledger_assertion_accepts_only_the_completed_second_batch_chain() -> None:
    graph, program, campaign_result, prepared, providers = _prepared_program_campaign(
        "slice4-ledger-assertion-golden"
    )
    _complete_program_team_run(prepared=prepared, providers=providers)
    evaluation = complete_and_evaluate_program_campaign(
        organization_id=graph["organization"].id,
        campaign_id=campaign_result.campaign_id,
        team_run_id=prepared.team_run_id,
    )
    memory = record_completed_program_campaign_memory(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        campaign_id=campaign_result.campaign_id,
        team_run_id=prepared.team_run_id,
    )

    evidence = assert_slice4_program_ledger(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        campaign_id=campaign_result.campaign_id,
        team_run_id=prepared.team_run_id,
        command_summary={
            "growth_program_id": str(program.id),
            "campaign_id": str(campaign_result.campaign_id),
            "team_run_id": str(prepared.team_run_id),
            "external_side_effect_count": 0,
        },
    )

    assert evaluation.policy_decision.value == "KEEP_RAMPING"
    assert memory.version == 2
    assert evidence.program_status == "RAMPING"
    assert evidence.program_campaign_count == 1
    assert evidence.distinct_account_count == 16
    assert evidence.initial_delivery_count == 6
    assert evidence.followup_delivery_count == 1
    assert evidence.provider_receipt_count == 7
    assert evidence.program_memory_version == 2
    assert evidence.external_side_effect_count == 0
    assert providers.external_side_effect_count == 0
