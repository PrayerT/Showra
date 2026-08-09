from __future__ import annotations

import json
from io import StringIO
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from experiments.services import ExperimentCampaignCreationResult
from growth_runtime.management.commands import run_sintera_slice3_acceptance as acceptance
from growth_runtime.slice3_acceptance import Slice3LedgerEvidence, assert_slice3_ledger
from journeys.models import SuppressionEntry
from journeys.slice3_scenario import run_sintera_slice3_scenario
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from teams.models import GrowthMandate
from tests.test_experiment_services import _prepared_graph
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db(transaction=True)


def test_host_acceptance_refuses_sqlite_before_bootstrap(monkeypatch) -> None:
    # 测试意图是验证 vendor 检查先于 bootstrap 失败关闭；CI/本地确定性
    # 测试都跑在 PostgreSQL 上，因此显式把 vendor 伪装成 sqlite，否则
    # vendor 检查会通过并走进 bootstrap（monkeypatch 的 fail 被触发）。
    monkeypatch.setattr(acceptance.connection, "vendor", "sqlite")
    monkeypatch.setattr(
        acceptance,
        "bootstrap_sintera_slice3_context",
        lambda **kwargs: pytest.fail("bootstrap must not run on SQLite"),
    )
    with pytest.raises(CommandError, match="POSTGRESQL_REQUIRED"):
        acceptance.run_postgresql_slice3_acceptance(
            organization_slug="sqlite-refused",
            fixture_dir=acceptance.Path("unused"),
            timeout_seconds=300,
        )


def test_shared_ledger_assertion_covers_fixed_8_7_2_1_scenario() -> None:
    graph, campaign_id, providers = _subject("slice3-shared-ledger")
    result = run_sintera_slice3_scenario(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    team_run = graph["team_run"]
    team_run.usage = {"external_side_effect_count": 0}
    team_run.save(update_fields=["usage", "updated_at"])
    summary = {
        "team_run_id": str(team_run.id),
        "journey_count": result.journey_count,
        "initial_delivery_count": result.initial_delivery_count,
        "followup_count": result.followup_delivery_count,
        "handoff_count": result.sales_handoff_count,
        "suppression_count": result.suppression_count,
        "external_side_effect_count": result.external_side_effect_count,
    }
    existing_suppression = SuppressionEntry.objects.get(
        organization=graph["organization"],
    )
    SuppressionEntry.objects.create(
        organization=existing_suppression.organization,
        execution_mode=existing_suppression.execution_mode,
        correlation_id=existing_suppression.correlation_id,
        simulation=existing_suppression.simulation,
        scenario=existing_suppression.scenario,
        normalized_account_key="unrelated-later-campaign-account",
        channel_scope=existing_suppression.channel_scope,
        source_event_id=uuid4(),
        reason_code=existing_suppression.reason_code,
        permanence=existing_suppression.permanence,
        suppressed_until=existing_suppression.suppressed_until,
        status=existing_suppression.status,
    )

    evidence = assert_slice3_ledger(campaign_id=campaign_id, journey_summary=summary)

    assert evidence.journey_count == 8
    assert evidence.delivery_attempt_count == 7
    assert evidence.initial_delivery_count == 6
    assert evidence.followup_count == 1
    assert evidence.sales_handoff_count == 2
    assert evidence.review_handoff_count == 1
    assert evidence.suppression_count == 1
    assert evidence.external_side_effect_count == 0


def test_host_acceptance_orchestrates_idempotency_and_current_binding_replay(
    monkeypatch,
) -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("slice3-host-command")
    origin = graph["scenario"].clock_origin
    GrowthMandate.objects.filter(id=mandate.id).update(effective_from=origin)
    mandate.refresh_from_db()
    context = {
        "organization_id": str(graph["organization"].id),
        "team_id": str(graph["team"].id),
        "runtime_binding_id": str(binding.id),
        "mandate_id": str(mandate.id),
        "portfolio_snapshot_id": str(hypothesis.portfolio_snapshot_id),
        "selected_hypothesis_id": str(hypothesis.id),
        "context_created": True,
        "external_side_effect_count": 0,
        "portfolio": {
            "product_count": 50,
            "hypothesis_count": 6,
            "external_side_effect_count": 0,
        },
    }
    experiment_id = uuid4()
    campaign_id = uuid4()
    creation_calls = 0
    bootstrap_calls = 0

    def fake_create(**kwargs):
        nonlocal creation_calls
        creation_calls += 1
        assert kwargs["binding"].id == binding.id
        if creation_calls == 1:
            ProductMarketHypothesis.objects.filter(id=hypothesis.id).update(
                status=ProductMarketHypothesisStatus.TESTING
            )
        return ExperimentCampaignCreationResult(
            experiment_id=experiment_id,
            campaign_id=campaign_id,
            hypothesis_id=hypothesis.id,
            operation_key=acceptance.EXPERIMENT_OPERATION_KEY,
            request_fingerprint=f"sha256:{'a' * 64}",
            created=creation_calls == 1,
        )

    journey_summary = {
        "team_run_id": str(uuid4()),
        "journey_count": 8,
        "initial_delivery_count": 6,
        "followup_count": 1,
        "handoff_count": 2,
        "suppression_count": 1,
        "external_side_effect_count": 0,
        "temporal_workflow_reused": True,
    }
    evidence = Slice3LedgerEvidence(
        campaign_id=campaign_id,
        target_count=10,
        journey_count=8,
        initial_delivery_count=6,
        followup_count=1,
        delivery_attempt_count=7,
        provider_receipt_count=7,
        sales_handoff_count=2,
        review_handoff_count=1,
        all_handoff_count=3,
        suppression_count=1,
        external_side_effect_count=0,
    )
    replay_binding_ids: list[str] = []

    monkeypatch.setattr(acceptance.connection, "vendor", "postgresql")

    def fake_bootstrap(**kwargs):
        nonlocal bootstrap_calls
        bootstrap_calls += 1
        return context | {"context_created": bootstrap_calls == 1}

    monkeypatch.setattr(acceptance, "bootstrap_sintera_slice3_context", fake_bootstrap)
    monkeypatch.setattr(acceptance, "_create_or_reuse_experiment", fake_create)
    monkeypatch.setattr(acceptance, "run_sintera_slice3_team_run", lambda **kwargs: journey_summary)
    monkeypatch.setattr(acceptance, "assert_slice3_ledger", lambda **kwargs: evidence)

    def fake_call_command(name, *, binding_id, no_color, stdout):
        assert name == "replay_growth_runtime_history"
        assert no_color is True
        replay_binding_ids.append(binding_id)
        stdout.write(
            "Growth runtime replay passed: bindings=1 histories=2 optional_missing=1 expired=0"
        )

    monkeypatch.setattr(acceptance, "call_command", fake_call_command)

    first = acceptance.run_postgresql_slice3_acceptance(
        organization_slug=graph["organization"].slug,
        fixture_dir=acceptance.Path("unused"),
        timeout_seconds=300,
    )
    replay = acceptance.run_postgresql_slice3_acceptance(
        organization_slug=graph["organization"].slug,
        fixture_dir=acceptance.Path("unused"),
        timeout_seconds=300,
    )

    assert first["accepted"] is True
    assert replay["accepted"] is True
    assert first["database"] == {"backend": "postgresql", "authoritative": True}
    assert first["idempotency"]["ledger_unchanged"] is True
    assert replay["idempotency"]["ledger_unchanged"] is True
    assert replay["context_created"] is False
    assert creation_calls == 4
    assert replay_binding_ids == [str(binding.id), str(binding.id)]
    assert first["scenario_clock_origin"] == origin.isoformat()
    assert first["journey"]["delivery_attempt_count"] == 7
    assert first["journey"]["review_handoff_count"] == 1
    assert first["journey"]["campaign_id"] == str(campaign_id)
    assert json.loads(json.dumps(first))["campaign_id"] == str(campaign_id)


def test_command_handle_emits_json_with_string_campaign_id(monkeypatch) -> None:
    campaign_id = uuid4()
    evidence = Slice3LedgerEvidence(
        campaign_id=campaign_id,
        target_count=10,
        journey_count=8,
        initial_delivery_count=6,
        followup_count=1,
        delivery_attempt_count=7,
        provider_receipt_count=7,
        sales_handoff_count=2,
        review_handoff_count=1,
        all_handoff_count=3,
        suppression_count=1,
        external_side_effect_count=0,
    )
    monkeypatch.setattr(
        acceptance,
        "run_postgresql_slice3_acceptance",
        lambda **kwargs: {
            "accepted": True,
            "campaign_id": str(campaign_id),
            "journey": evidence.as_dict(),
        },
    )
    stdout = StringIO()

    call_command(
        "run_sintera_slice3_acceptance",
        organization_slug="json-smoke",
        fixture_dir="unused",
        timeout=300,
        stdout=stdout,
    )

    payload = json.loads(stdout.getvalue())
    assert payload["journey"]["campaign_id"] == str(campaign_id)
