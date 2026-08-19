from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.utils import timezone

from team_runtime.models import TeamRun, TeamRunOutcome, TeamRunStatus, TeamRunTriggerType
from team_runtime.pilot_checkpoint import build_pilot_checkpoint_projection
from team_runtime.tasks import materialize_pending_pilot_checkpoints_task
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db


def _customer_run(*, study, status: str = TeamRunStatus.COMPLETED) -> TeamRun:
    materialization_run = study.portfolio_snapshot.team_run
    now = timezone.now()
    completed_at = now if status == TeamRunStatus.COMPLETED else None
    return TeamRun.objects.create(
        organization=materialization_run.organization,
        execution_mode="LIVE",
        simulation=False,
        correlation_id=uuid4(),
        team=materialization_run.team,
        runtime_binding=materialization_run.runtime_binding,
        trigger_type=TeamRunTriggerType.MANUAL_WAKE,
        mandate=materialization_run.mandate,
        mandate_version=materialization_run.mandate_version,
        limits={},
        status=status,
        outcome=TeamRunOutcome.PROGRESSED if completed_at else "",
        child_workflow_id=f"pilot-checkpoint-test:{uuid4()}",
        usage={
            "run_input": {
                "product_truth_receipt": {
                    "materialization_team_run_ref": f"team-run:{materialization_run.id}",
                    "portfolio_snapshot_ref": f"portfolio-snapshot:{study.portfolio_snapshot_id}",
                }
            },
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        },
        result_refs=[],
        deadline_at=now + timedelta(minutes=5),
        started_at=now,
        completed_at=completed_at,
    )


def test_projection_resolves_frozen_product_truth_run_and_its_catalog_refs() -> None:
    _organization, search_run, candidate, _evidence, _entity, _now = _search_graph(
        "pilot-checkpoint-linked-portfolio"
    )
    study = search_run.study
    materialization_run = study.portfolio_snapshot.team_run
    materialization_run.result_refs = [
        f"product-catalog-candidate:{candidate.id}",
        "product-catalog-page-version:catalog-page-v1",
        "product-catalog-preview:/catalogs/catalog-page-v1",
    ]
    materialization_run.save(update_fields=["result_refs", "updated_at"])
    customer_run = _customer_run(study=study)

    projection = build_pilot_checkpoint_projection(team_run=customer_run)

    assert len(projection["products"]) == 1
    assert projection["products"][0]["downstream_industry"] == "电动工具"
    assert [item["id"] for item in projection["candidates"]] == [str(candidate.id)]
    assert projection["catalogs"] == [
        {
            "candidate_id": str(candidate.id),
            "page_version_id": "catalog-page-v1",
            "preview_ref": "/catalogs/catalog-page-v1",
        }
    ]
    assert projection["provider_send_count"] == 0
    assert projection["customer_side_effect_count"] == 0


def test_pending_checkpoint_query_includes_missing_json_status(monkeypatch) -> None:
    _organization, search_run, _candidate, _evidence, _entity, _now = _search_graph(
        "pilot-checkpoint-pending-json"
    )
    customer_run = _customer_run(study=search_run.study)
    dispatched: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "team_runtime.tasks.materialize_pilot_checkpoint_task.delay",
        lambda organization_id, team_run_id: dispatched.append((organization_id, team_run_id)),
    )

    assert materialize_pending_pilot_checkpoints_task(batch_size=20) == 1
    assert dispatched == [(str(customer_run.organization_id), str(customer_run.id))]

    usage = dict(customer_run.usage)
    usage["pilot_checkpoint_materialization_status"] = "COMPLETED"
    customer_run.usage = usage
    customer_run.save(update_fields=["usage", "updated_at"])
    dispatched.clear()

    assert materialize_pending_pilot_checkpoints_task(batch_size=20) == 0
    assert dispatched == []


def test_catalog_command_uses_only_frozen_ready_product_snapshots(monkeypatch, settings) -> None:
    organization, search_run, candidate, _evidence, _entity, _now = _search_graph(
        "pilot-checkpoint-ready-catalog"
    )
    study = search_run.study
    product = study.product_snapshot
    observed = {}

    class FakeProvider:
        def create_product_catalog(self, request):
            observed["request"] = request
            return SimpleNamespace(
                page_version_id="catalog-page-v1",
                controlled_preview_ref="/catalogs/catalog-page-v1",
                status=SimpleNamespace(value="ACTIVE"),
                content_hash="sha256:" + "1" * 64,
                product_count=1,
            )

        def close(self):
            return None

    monkeypatch.setattr(
        "market_research.management.commands.run_candidate_product_catalog."
        "catalog_showra_page_provider_from_settings",
        lambda **_kwargs: FakeProvider(),
    )
    monkeypatch.setattr(
        "market_research.management.commands.run_candidate_product_catalog.generate_spu_selection",
        lambda _payload: {
            "selected_snapshot_ids": [str(product.catalog_snapshot_id)],
            "rationale": "仅使用冻结 READY 产品事实",
            "model_provider": "test",
            "model_name": "test",
            "model_request_count": 0,
        },
    )
    settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN = "https://showroom.example.com"

    call_command(
        "run_candidate_product_catalog",
        organization_id=str(organization.id),
        candidate_id=str(candidate.id),
        study_id=str(study.id),
        execute_approved_read_only=True,
        verbosity=0,
    )

    assert observed["request"].product_snapshot_ids == (str(product.catalog_snapshot_id),)
