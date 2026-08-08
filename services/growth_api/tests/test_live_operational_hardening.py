from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from uuid import UUID, uuid4

import pytest
from asgiref.sync import sync_to_async
from django.db import close_old_connections, connection
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from audit.models import AuditEvent
from portfolio.contracts import canonical_sha256
from portfolio.live_operational_services import (
    LiveOperationalIdempotencyConflict,
    LiveOperationalInProgress,
    LiveOperationalIntegrityError,
    LiveOperationalScopeError,
    _stored_assessment_document,
    _stored_gate_document,
)
from portfolio.models import (
    PortfolioReadModel,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
)
from team_runtime.models import TeamRun
from teams.models import CompanyGrowthTeam, GrowthMandate, TeamStatus
from tests.test_live_operational_materialization import _live_graph, _materialize
from tests.test_live_readiness_materialization import (
    AdvancingCatalogGateway,
    _catalog_snapshot,
)

pytestmark = pytest.mark.django_db(transaction=True)

HASH_ZERO = "sha256:" + ("0" * 64)


def _assert_no_operational_graph(*, organization) -> None:
    assert TeamRun.objects.filter(organization=organization, execution_mode="LIVE").count() == 0
    assert PortfolioSnapshot.objects.filter(organization=organization).count() == 0
    assert PortfolioSnapshotItem.objects.filter(organization=organization).count() == 0
    assert ProductSnapshot.objects.filter(organization=organization).count() == 0
    assert ProductPromotionGateResult.objects.filter(organization=organization).count() == 0
    assert ProductPromotionAssessment.objects.filter(organization=organization).count() == 0
    assert not AuditEvent.objects.filter(
        organization=organization,
        action="portfolio.live_operational_materialized",
    ).exists()


@pytest.mark.parametrize("drift", ["mandate_scope", "binding_generation"])
def test_authorization_drift_during_snapshot_fetch_rolls_back_operational_graph(
    drift: str,
) -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug=f"live-fetch-drift-{drift}")
    original_fetch = gateway.fetch_product_snapshot
    drift_applied = False

    async def fetch_then_drift(**kwargs):
        nonlocal drift_applied
        snapshot = await original_fetch(**kwargs)
        if not drift_applied:
            drift_applied = True
            if drift == "mandate_scope":
                await sync_to_async(GrowthMandate.objects.filter(id=mandate.id).update)(
                    allowed_regions=["CN-ZJ"]
                )
            else:
                await sync_to_async(binding.__class__.objects.filter(id=binding.id).update)(
                    generation=binding.generation + 1
                )
        return snapshot

    gateway.fetch_product_snapshot = fetch_then_drift  # type: ignore[method-assign]

    with pytest.raises(LiveOperationalIdempotencyConflict):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key=f"mid-fetch-{drift}",
        )

    assert drift_applied is True
    assert any(call.operation == "fetch_product_snapshot" for call in gateway.calls)
    _assert_no_operational_graph(organization=organization)


@pytest.mark.parametrize("team_status", [TeamStatus.PAUSED, TeamStatus.DEGRADED])
def test_non_active_team_is_rejected_before_any_catalog_call(team_status: str) -> None:
    organization, actor, gateway, mandate, binding = _live_graph(
        slug=f"live-team-{team_status.lower()}"
    )
    CompanyGrowthTeam.objects.filter(id=binding.team_id).update(status=team_status)

    with pytest.raises(LiveOperationalScopeError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key=f"non-active-{team_status.lower()}",
        )

    assert gateway.calls == []
    _assert_no_operational_graph(organization=organization)


def test_exact_replay_survives_a_later_portfolio_read_model_version() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-replay-new-index")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="read-model-advanced",
    )
    portfolio = PortfolioSnapshot.objects.get(id=first.portfolio_snapshot_id)
    frozen_item = portfolio.items.get()
    old_snapshot_id = frozen_item.catalog_snapshot_id
    old_index_hash = frozen_item.index_content_hash
    PortfolioReadModel.objects.filter(id=frozen_item.source_read_model_id).update(
        catalog_snapshot_id=uuid4(),
        catalog_snapshot_version=frozen_item.catalog_snapshot_version + 1,
        sequence=frozen_item.sequence + 1,
        product_name="Catalog 中的后续产品版本",
        content_hash="sha256:" + ("d" * 64),
        catalog_updated_at=timezone.now(),
    )
    gateway.fetch_portfolio_page = pytest.fail  # type: ignore[method-assign]
    gateway.fetch_product_snapshot = pytest.fail  # type: ignore[method-assign]
    gateway.fetch_product_event_page = pytest.fail  # type: ignore[method-assign]

    replay = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="read-model-advanced",
    )

    frozen_item.refresh_from_db()
    assert replay.created is False
    assert replay.team_run_id == first.team_run_id
    assert replay.portfolio_snapshot_id == first.portfolio_snapshot_id
    assert frozen_item.catalog_snapshot_id == old_snapshot_id
    assert frozen_item.index_content_hash == old_index_hash


def _append_valid_extra_item(*, portfolio: PortfolioSnapshot) -> PortfolioSnapshotItem:
    template = portfolio.items.get()
    source = PortfolioReadModel.objects.create(
        organization_id=portfolio.organization_id,
        catalog_organization_link_id=portfolio.catalog_organization_link_id,
        catalog_product_id=uuid4(),
        catalog_snapshot_id=uuid4(),
        catalog_snapshot_version=1,
        sequence=1,
        contract_version="1.0",
        product_name="不属于冻结 product_index 的额外产品",
        model_number="EXTRA-001",
        category=template.category,
        publication_status=template.publication_status,
        claim_summary=template.claim_summary,
        commercial_summary=template.commercial_summary,
        capacity_status=template.capacity_status,
        certification_summary=template.certification_summary,
        asset_summary=template.asset_summary,
        content_hash="sha256:" + ("c" * 64),
        catalog_updated_at=timezone.now(),
        reconcile_required=False,
    )
    return PortfolioSnapshotItem.objects.create(
        organization_id=portfolio.organization_id,
        execution_mode=portfolio.execution_mode,
        simulation=portfolio.simulation,
        scenario_id=portfolio.scenario_id,
        correlation_id=portfolio.correlation_id,
        portfolio_snapshot=portfolio,
        source_read_model=source,
        ordinal=portfolio.indexed_product_count + 1,
        catalog_product_id=source.catalog_product_id,
        catalog_snapshot_id=source.catalog_snapshot_id,
        catalog_snapshot_version=source.catalog_snapshot_version,
        sequence=source.sequence,
        product_name=source.product_name,
        model_number=source.model_number,
        category=source.category,
        publication_status=source.publication_status,
        claim_summary=source.claim_summary,
        commercial_summary=source.commercial_summary,
        capacity_status=source.capacity_status,
        certification_summary=source.certification_summary,
        asset_summary=source.asset_summary,
        index_content_hash=source.content_hash,
    )


def test_exact_replay_rejects_an_item_outside_the_frozen_product_index() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-extra-item")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="extra-item",
    )
    portfolio = PortfolioSnapshot.objects.get(id=first.portfolio_snapshot_id)
    extra = _append_valid_extra_item(portfolio=portfolio)
    assert extra.ordinal == 2
    assert portfolio.indexed_product_count == len(portfolio.product_index) == 1

    with pytest.raises(LiveOperationalIntegrityError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="extra-item",
        )


@pytest.mark.parametrize("row_kind", ["assessment", "gate"])
def test_exact_replay_rejects_v1_canonical_hash_drift(row_kind: str) -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug=f"live-v1-{row_kind}-hash")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key=f"v1-{row_kind}-hash",
    )
    if row_kind == "assessment":
        ProductPromotionAssessment.objects.filter(id=first.assessment_ids[0]).update(
            content_hash="sha256:" + ("f" * 64)
        )
    else:
        ProductPromotionGateResult.objects.filter(
            portfolio_snapshot_id=first.portfolio_snapshot_id,
            assessment_version=1,
        ).order_by("ordinal").filter(ordinal=1).update(content_hash="sha256:" + ("f" * 64))

    with pytest.raises(LiveOperationalIntegrityError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key=f"v1-{row_kind}-hash",
        )


def test_exact_replay_rejects_a_missing_v1_assessment() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-missing-v1-assessment")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="missing-v1-assessment",
    )
    ProductPromotionAssessment.objects.filter(id=first.assessment_ids[0]).delete()

    with pytest.raises(LiveOperationalIntegrityError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="missing-v1-assessment",
        )


def test_exact_replay_rejects_an_unreferenced_extra_v1_gate() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-extra-v1-gate")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="extra-v1-gate",
    )
    team_run = TeamRun.objects.get(id=first.team_run_id)
    evaluated_at = parse_datetime(team_run.usage["evaluated_at"])
    assert evaluated_at is not None and evaluated_at.tzinfo is not None
    gate = (
        ProductPromotionGateResult.objects.filter(
            portfolio_snapshot_id=first.portfolio_snapshot_id,
            assessment_version=1,
        )
        .order_by("ordinal")
        .first()
    )
    assert gate is not None
    extra = ProductPromotionGateResult.objects.create(
        organization_id=gate.organization_id,
        execution_mode=gate.execution_mode,
        simulation=gate.simulation,
        scenario_id=gate.scenario_id,
        correlation_id=gate.correlation_id,
        team_run_id=gate.team_run_id,
        mandate_id=gate.mandate_id,
        mandate_version=gate.mandate_version,
        portfolio_snapshot_id=gate.portfolio_snapshot_id,
        catalog_product_id=gate.catalog_product_id,
        catalog_snapshot_id=gate.catalog_snapshot_id,
        catalog_snapshot_version=gate.catalog_snapshot_version,
        index_content_hash=gate.index_content_hash,
        product_snapshot_id=gate.product_snapshot_id,
        assessment_version=1,
        ordinal=99,
        stage=gate.stage,
        gate_code="UNEXPECTED_V1_GATE",
        outcome=gate.outcome,
        reason_codes=list(gate.reason_codes),
        evidence_refs=list(gate.evidence_refs),
        source_artifact_ids=list(gate.source_artifact_ids),
        rule_bundle_version=gate.rule_bundle_version,
        content_hash=HASH_ZERO,
    )
    expected_hash = canonical_sha256(_stored_gate_document(gate=extra, evaluated_at=evaluated_at))
    ProductPromotionGateResult.objects.filter(id=extra.id).update(content_hash=expected_hash)

    with pytest.raises(LiveOperationalIntegrityError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="extra-v1-gate",
        )


def _clone_gate_as_version(
    gate: ProductPromotionGateResult,
    *,
    assessment_version: int,
    evaluated_at,
) -> ProductPromotionGateResult:
    clone = ProductPromotionGateResult.objects.create(
        organization_id=gate.organization_id,
        execution_mode=gate.execution_mode,
        simulation=gate.simulation,
        scenario_id=gate.scenario_id,
        correlation_id=gate.correlation_id,
        team_run_id=gate.team_run_id,
        mandate_id=gate.mandate_id,
        mandate_version=gate.mandate_version,
        portfolio_snapshot_id=gate.portfolio_snapshot_id,
        catalog_product_id=gate.catalog_product_id,
        catalog_snapshot_id=gate.catalog_snapshot_id,
        catalog_snapshot_version=gate.catalog_snapshot_version,
        index_content_hash=gate.index_content_hash,
        product_snapshot_id=gate.product_snapshot_id,
        assessment_version=assessment_version,
        ordinal=gate.ordinal,
        stage=gate.stage,
        gate_code=gate.gate_code,
        outcome=gate.outcome,
        reason_codes=list(gate.reason_codes),
        evidence_refs=list(gate.evidence_refs),
        source_artifact_ids=list(gate.source_artifact_ids),
        rule_bundle_version=gate.rule_bundle_version,
        content_hash=HASH_ZERO,
    )
    expected_hash = canonical_sha256(_stored_gate_document(gate=clone, evaluated_at=evaluated_at))
    ProductPromotionGateResult.objects.filter(id=clone.id).update(content_hash=expected_hash)
    clone.content_hash = expected_hash
    return clone


def _append_valid_v2_assessment(
    *,
    original: ProductPromotionAssessment,
    evaluated_at,
) -> ProductPromotionAssessment:
    original_gates = list(
        ProductPromotionGateResult.objects.filter(
            id__in=[UUID(str(gate_id)) for gate_id in original.gate_result_ids]
        ).order_by("ordinal")
    )
    gates = [
        _clone_gate_as_version(gate, assessment_version=2, evaluated_at=evaluated_at)
        for gate in original_gates
    ]
    clone = ProductPromotionAssessment.objects.create(
        organization_id=original.organization_id,
        execution_mode=original.execution_mode,
        simulation=original.simulation,
        scenario_id=original.scenario_id,
        correlation_id=original.correlation_id,
        team_run_id=original.team_run_id,
        mandate_id=original.mandate_id,
        mandate_version=original.mandate_version,
        portfolio_snapshot_id=original.portfolio_snapshot_id,
        catalog_product_id=original.catalog_product_id,
        catalog_snapshot_id=original.catalog_snapshot_id,
        catalog_snapshot_version=original.catalog_snapshot_version,
        index_content_hash=original.index_content_hash,
        product_snapshot_id=original.product_snapshot_id,
        assessment_version=2,
        gate_result_ids=[str(gate.id) for gate in gates],
        status=original.status,
        reason_codes=list(original.reason_codes),
        evidence_refs=list(original.evidence_refs),
        source_artifact_ids=list(original.source_artifact_ids),
        rule_bundle_version=original.rule_bundle_version,
        content_hash=HASH_ZERO,
    )
    expected_hash = canonical_sha256(
        _stored_assessment_document(
            assessment=clone,
            gate_hashes=[gate.content_hash for gate in gates],
            evaluated_at=evaluated_at,
        )
    )
    ProductPromotionAssessment.objects.filter(id=clone.id).update(content_hash=expected_hash)
    clone.content_hash = expected_hash
    return clone


def test_exact_replay_ignores_valid_later_assessment_versions() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-valid-v2")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="valid-v2",
    )
    team_run = TeamRun.objects.get(id=first.team_run_id)
    evaluated_at = parse_datetime(team_run.usage["evaluated_at"])
    assert evaluated_at is not None and evaluated_at.tzinfo is not None
    original = ProductPromotionAssessment.objects.get(id=first.assessment_ids[0])
    appended = _append_valid_v2_assessment(original=original, evaluated_at=evaluated_at)

    replay = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="valid-v2",
    )

    assert appended.assessment_version == 2
    assert replay.created is False
    assert replay.assessment_ids == first.assessment_ids
    assert replay.status_counts == first.status_counts
    assert replay.gate_result_count == first.gate_result_count


def test_exact_replay_rejects_team_run_result_ref_drift() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-result-ref-drift")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="result-ref-drift",
    )
    team_run = TeamRun.objects.get(id=first.team_run_id)
    TeamRun.objects.filter(id=team_run.id).update(
        result_refs=[*team_run.result_refs, "product-promotion-assessment:unexpected"]
    )

    with pytest.raises(LiveOperationalIntegrityError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="result-ref-drift",
        )


def test_exact_replay_rejects_materialization_audit_drift() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-audit-drift")
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="audit-drift",
    )
    AuditEvent.objects.filter(
        organization=organization,
        action="portfolio.live_operational_materialized",
        entity_id=first.team_run_id,
    ).update(after={"tampered": True})

    with pytest.raises(LiveOperationalIntegrityError):
        _materialize(
            organization=organization,
            actor=actor,
            gateway=gateway,
            mandate=mandate,
            binding=binding,
            key="audit-drift",
        )


def test_unrelated_product_event_advance_does_not_starve_selected_materialization() -> None:
    organization, actor, base_gateway, mandate, binding = _live_graph(slug="live-unrelated-event")
    catalog_organization_id = str(organization.catalog_organization_link.catalog_organization_id)
    unrelated = _catalog_snapshot(
        catalog_organization_id=catalog_organization_id,
        number=2,
        ready=True,
    )
    advancing_events = {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "after_cursor": 0,
        "last_event_cursor": 1,
        "events": [
            {
                "contract_version": "1.0",
                "event_id": str(uuid4()),
                "event_cursor": 1,
                "event_type": "PRODUCT_UPDATED",
                "organization_id": catalog_organization_id,
                "product_id": unrelated["catalog_product_id"],
                "snapshot_id": unrelated["snapshot_id"],
                "snapshot_version": unrelated["snapshot_version"],
                "sequence": unrelated["sequence"],
                "occurred_at": "2026-08-07T00:01:00.000000Z",
                "changed_fields": ["approved_claims"],
                "payload": {
                    "snapshot_id": unrelated["snapshot_id"],
                    "content_hash": unrelated["content_hash"],
                    "publication_status": unrelated["publication_status"],
                },
            }
        ],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:01:00.000000Z",
    }
    gateway = AdvancingCatalogGateway(
        portfolio_pages=dict(base_gateway._portfolio_pages),
        product_snapshots=dict(base_gateway._product_snapshots),
        product_event_pages=dict(base_gateway._product_event_pages),
        advancing_event_page=advancing_events,
        new_snapshot=unrelated,
    )

    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="unrelated-event",
    )

    portfolio = PortfolioSnapshot.objects.get(id=result.portfolio_snapshot_id)
    assert result.created is True
    assert result.product_count == portfolio.items.count() == 1
    assert str(portfolio.items.get().catalog_product_id) in mandate.allowed_product_ids
    assert PortfolioReadModel.objects.filter(organization=organization).count() == 2
    assert gateway._poll_count == 2


def test_same_key_concurrency_performs_one_catalog_materialization_only() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("single-flight concurrency is a PostgreSQL-only contract")

    organization, actor, gateway, mandate, binding = _live_graph(slug="live-single-flight")
    original_fetch = gateway.fetch_portfolio_page
    first_catalog_call_entered = Event()
    release_first_catalog_call = Event()
    counter_lock = Lock()
    portfolio_call_count = 0

    async def block_first_portfolio_call(**kwargs):
        nonlocal portfolio_call_count
        with counter_lock:
            portfolio_call_count += 1
            call_number = portfolio_call_count
        if call_number == 1:
            first_catalog_call_entered.set()
            released = await sync_to_async(
                release_first_catalog_call.wait,
                thread_sensitive=False,
            )(5)
            assert released is True
        return await original_fetch(**kwargs)

    gateway.fetch_portfolio_page = block_first_portfolio_call  # type: ignore[method-assign]

    def invoke(label: str):
        close_old_connections()
        try:
            result = _materialize(
                organization=organization,
                actor=actor,
                gateway=gateway,
                mandate=mandate,
                binding=binding,
                key="same-concurrent-key",
            )
            return label, "result", result
        except LiveOperationalInProgress as exc:
            return label, "in_progress", exc
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(invoke, "first")
        assert first_catalog_call_entered.wait(5)
        second_future = executor.submit(invoke, "second")
        # Give a broken implementation enough time to pass its non-durable precheck
        # and enter Catalog while the first request is deliberately held there.
        Event().wait(1)
        release_first_catalog_call.set()
        outcomes = [first_future.result(timeout=10), second_future.result(timeout=10)]

    results = [entry[2] for entry in outcomes if entry[1] == "result"]
    assert any(result.created is True for result in results)
    assert all(entry[1] in {"result", "in_progress"} for entry in outcomes)
    if len(results) == 2:
        assert sorted(result.created for result in results) == [False, True]
    assert portfolio_call_count == 1
    assert Counter(call.operation for call in gateway.calls) == Counter(
        {
            "fetch_portfolio_page": 1,
            "fetch_product_snapshot": 1,
            "fetch_product_event_page": 2,
        }
    )
    assert TeamRun.objects.filter(organization=organization, execution_mode="LIVE").count() == 1
    assert PortfolioSnapshot.objects.filter(organization=organization).count() == 1


def test_catalog_gateway_calls_are_audited_without_counting_as_provider_calls() -> None:
    organization, actor, gateway, mandate, binding = _live_graph(slug="live-catalog-calls")
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        mandate=mandate,
        binding=binding,
        key="catalog-call-accounting",
    )
    expected_catalog_calls = {
        "fetch_portfolio_page": 1,
        "fetch_product_snapshot": 1,
        "fetch_product_evidence": 0,
        "fetch_product_event_page": 2,
        "total": 4,
    }
    team_run = TeamRun.objects.get(id=result.team_run_id)
    audit = AuditEvent.objects.get(
        organization=organization,
        action="portfolio.live_operational_materialized",
        entity_id=team_run.id,
    )

    assert team_run.limits["catalog_gateway_calls"] == expected_catalog_calls
    assert team_run.usage["catalog_gateway_calls"] == expected_catalog_calls
    assert audit.after["catalog_gateway_calls"] == expected_catalog_calls
    assert team_run.limits["provider_calls"] == 0
    assert team_run.usage["provider_calls"] == 0
    assert audit.after["provider_calls"] == 0
