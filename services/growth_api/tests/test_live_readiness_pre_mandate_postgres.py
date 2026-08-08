from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import (
    DatabaseError,
    close_old_connections,
    connection,
    connections,
    transaction,
)

from organizations.models import Membership, Organization, OrganizationStatus
from portfolio.contracts import (
    CatalogPortfolioProductV1,
    canonical_sha256,
    recompute_product_snapshot_content_hash,
    validate_catalog_product_snapshot,
)
from portfolio.live_readiness_documents import (
    build_live_assessment_document,
    build_live_gate_document,
    build_live_portfolio_snapshot_document,
)
from portfolio.live_readiness_services import (
    _begin_run,
    _freeze_run_evaluated_at,
    _reserve_current_portfolio,
)
from portfolio.models import (
    LivePortfolioSnapshot,
    LivePortfolioSnapshotItem,
    LiveProductPromotionAssessment,
    LiveProductPromotionGateResult,
    LiveProductSnapshot,
    LiveReadinessRun,
)
from portfolio.readiness import (
    ReadinessContext,
    ReadinessRuleBundle,
    _parse_rfc3339,
    evaluate_full_readiness,
    evaluate_index_readiness,
)
from tests.test_live_readiness_materialization import (
    ClosableInMemoryCatalogGateway,
    _catalog_snapshot,
    _gateway,
    _index_product,
    _materialize,
    _operator,
)

pytestmark = pytest.mark.django_db(transaction=True)

READINESS_TABLES = (
    "portfolio_livereadinessrun",
    "portfolio_liveportfoliosnapshot",
    "portfolio_liveportfoliosnapshotitem",
    "portfolio_liveproductsnapshot",
    "portfolio_liveproductpromotiongateresult",
    "portfolio_liveproductpromotionassessment",
)

BLOCKED_WORKER_ROLES = (
    "showra_growth_live",
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
)

COMPLETE_RUN_SQL = """
    UPDATE portfolio_livereadinessrun
       SET catalog_cursor = %s,
           completed_event_cursor = %s,
           observed_high_water_cursor = %s,
           evaluated_at = %s,
           result_counts = %s::jsonb,
           last_error_code = '',
           status = 'COMPLETED',
           completed_at = %s,
           updated_at = clock_timestamp()
     WHERE id = %s
"""


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE readiness database guards are PostgreSQL-only")


def _postgres_clock() -> datetime:
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0]


def _expect_rejected(sql: str, params: list[object]) -> None:
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


def _completion_params(
    *,
    run: LiveReadinessRun,
    snapshot: LivePortfolioSnapshot,
    gates: list[LiveProductPromotionGateResult],
    assessment: LiveProductPromotionAssessment,
) -> list[object]:
    return [
        snapshot.catalog_cursor,
        snapshot.completed_event_cursor,
        snapshot.observed_high_water_cursor,
        snapshot.evaluated_at,
        json.dumps(
            {
                "products": 1,
                "full_snapshots": 1,
                "gates": len(gates),
                "assessments": 1,
                "by_status": {assessment.status: 1},
            }
        ),
        snapshot.evaluated_at,
        str(run.id),
    ]


def _insert_publication_pass_gate(
    *,
    run: LiveReadinessRun,
    snapshot: LivePortfolioSnapshot,
    product: LiveProductSnapshot,
    assessment_version: int,
    raw: bool = False,
) -> LiveProductPromotionGateResult:
    document = build_live_gate_document(
        run_id=str(run.id),
        portfolio_snapshot_hash=snapshot.content_hash,
        scope_hash=run.scope_hash,
        catalog_product_id=str(product.catalog_product_id),
        catalog_snapshot_id=str(product.catalog_snapshot_id),
        catalog_snapshot_version=product.catalog_snapshot_version,
        index_content_hash=product.catalog_content_hash,
        product_snapshot_hash=product.content_hash,
        assessment_version=assessment_version,
        ordinal=1,
        stage="FULL_SNAPSHOT",
        gate_code="PUBLICATION",
        outcome="PASS",
        reason_codes=[],
        evaluated_at=snapshot.evaluated_at.isoformat(),
    )
    gate = LiveProductPromotionGateResult(
        organization_id=run.organization_id,
        execution_mode="LIVE",
        simulation=False,
        correlation_id=run.correlation_id,
        authorization_effect="NONE",
        readiness_run=run,
        portfolio_snapshot=snapshot,
        catalog_product_id=product.catalog_product_id,
        catalog_snapshot_id=product.catalog_snapshot_id,
        catalog_snapshot_version=product.catalog_snapshot_version,
        index_content_hash=product.catalog_content_hash,
        product_snapshot=product,
        assessment_version=assessment_version,
        ordinal=1,
        stage="FULL_SNAPSHOT",
        gate_code="PUBLICATION",
        outcome="PASS",
        reason_codes=[],
        evidence_refs=product.evidence_refs,
        rule_bundle_version="STRICT_V2",
        evaluated_at=snapshot.evaluated_at,
        canonical_document=document,
        content_hash=canonical_sha256(document),
    )
    if raw:
        LiveProductPromotionGateResult.objects.bulk_create([gate])
    else:
        gate.save()
    return gate


def _authority_update_statement(
    *,
    authority: str,
    run: LiveReadinessRun,
) -> tuple[str, list[object]]:
    if authority == "membership":
        return (
            "UPDATE organizations_membership "
            "SET is_active = false, updated_at = clock_timestamp() "
            "WHERE organization_id = %s AND user_id = %s",
            [str(run.organization_id), str(run.requested_by_id)],
        )
    if authority == "organization":
        return (
            "UPDATE organizations_organization "
            "SET status = 'SUSPENDED', updated_at = clock_timestamp() "
            "WHERE id = %s",
            [str(run.organization_id)],
        )
    raise AssertionError(f"Unsupported authority type: {authority}")


def _materialized_graph(*, slug: str, product_number: int, ready: bool):
    organization, actor, link = _operator(slug)
    gateway, product_ids = _gateway(
        catalog_organization_id=str(link.catalog_organization_id),
        count=product_number,
        ready_numbers={product_number} if ready else set(),
    )
    result = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=[product_ids[product_number - 1]],
        key=f"{slug}-materialization",
    )
    run = LiveReadinessRun.objects.get(id=result.run_id)
    snapshot = LivePortfolioSnapshot.objects.get(readiness_run=run)
    item = LivePortfolioSnapshotItem.objects.get(portfolio_snapshot=snapshot)
    assessment = LiveProductPromotionAssessment.objects.get(portfolio_snapshot=snapshot)
    return organization, actor, link, run, snapshot, item, assessment


def test_database_overwrites_attempt_and_evaluation_clocks_across_retry() -> None:
    _require_postgresql()
    organization, actor, _link, _source_run, _snapshot, item, _assessment = _materialized_graph(
        slug="pg-database-owned-clocks",
        product_number=1,
        ready=True,
    )
    product_ids = [str(item.catalog_product_id)]
    ancient = datetime(1970, 1, 1, tzinfo=UTC)
    future = datetime(2100, 1, 1, tzinfo=UTC)

    first_before = _postgres_clock()
    with patch("portfolio.live_readiness_services._database_now", return_value=future):
        first = _begin_run(
            organization=organization,
            actor=actor,
            idempotency_key="pg-database-owned-clocks",
            product_ids=product_ids,
            allowed_regions=["CN-JS"],
        )
    first_after = _postgres_clock()
    run = LiveReadinessRun.objects.get(id=first.run_id)
    assert first_before <= run.started_at <= first_after

    run.status = "FAILED"
    run.last_error_code = "TEST_RETRY"
    run.save()
    retry_before = _postgres_clock()
    with patch("portfolio.live_readiness_services._database_now", return_value=ancient):
        second = _begin_run(
            organization=organization,
            actor=actor,
            idempotency_key="pg-database-owned-clocks",
            product_ids=product_ids,
            allowed_regions=["CN-JS"],
        )
    retry_after = _postgres_clock()
    run = LiveReadinessRun.objects.get(id=second.run_id)
    assert second.generation == 2
    assert retry_before <= run.started_at <= retry_after
    _reserve_current_portfolio(run_id=run.id, generation=second.generation)
    run.refresh_from_db()

    evaluation_before = _postgres_clock()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT txid_current()")
            first_evaluation_transaction_id = cursor.fetchone()[0]
        run.evaluated_at = future
        run.evaluation_transaction_id = 1
        run.save(
            update_fields=[
                "evaluated_at",
                "evaluation_transaction_id",
                "updated_at",
            ]
        )
        run.refresh_from_db()
        assert run.evaluation_transaction_id == first_evaluation_transaction_id
    evaluation_after = _postgres_clock()
    run.refresh_from_db()
    first_evaluation = run.evaluated_at
    assert first_evaluation is not None
    assert evaluation_before <= first_evaluation <= evaluation_after
    _expect_rejected(
        "UPDATE portfolio_livereadinessrun "
        "SET evaluated_at = %s, updated_at = clock_timestamp() WHERE id = %s",
        [ancient, str(run.id)],
    )

    run.refresh_from_db()
    run.status = "FAILED"
    run.last_error_code = "TEST_REFREEZE"
    run.save()
    third = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key="pg-database-owned-clocks",
        product_ids=product_ids,
        allowed_regions=["CN-JS"],
    )
    assert third.generation == 3
    _reserve_current_portfolio(run_id=run.id, generation=third.generation)
    run.refresh_from_db()
    assert run.evaluated_at is None
    assert run.evaluation_transaction_id is None

    refreeze_before = _postgres_clock()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT txid_current()")
            second_evaluation_transaction_id = cursor.fetchone()[0]
        run.evaluated_at = ancient
        run.evaluation_transaction_id = 1
        run.save(
            update_fields=[
                "evaluated_at",
                "evaluation_transaction_id",
                "updated_at",
            ]
        )
        run.refresh_from_db()
        assert run.evaluation_transaction_id == second_evaluation_transaction_id
    refreeze_after = _postgres_clock()
    run.refresh_from_db()
    assert run.evaluated_at is not None
    assert refreeze_before <= run.evaluated_at <= refreeze_after
    assert run.evaluated_at != first_evaluation
    assert second_evaluation_transaction_id != first_evaluation_transaction_id


def _build_full_ledger_in_current_transaction(
    *,
    organization,
    actor,
    link,
    source_snapshot: LivePortfolioSnapshot,
    key: str,
):
    assert connection.in_atomic_block, (
        "the evaluation fence and every readiness child must be written in one transaction"
    )
    source_item = LivePortfolioSnapshotItem.objects.get(portfolio_snapshot=source_snapshot)
    source_product = LiveProductSnapshot.objects.get(portfolio_snapshot=source_snapshot)
    source_assessment = LiveProductPromotionAssessment.objects.get(
        portfolio_snapshot=source_snapshot
    )
    source_gates = list(
        LiveProductPromotionGateResult.objects.filter(portfolio_snapshot=source_snapshot).order_by(
            "ordinal"
        )
    )
    lease = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key=key,
        product_ids=[str(source_item.catalog_product_id)],
        allowed_regions=["CN-JS"],
    )
    reserved = _reserve_current_portfolio(
        run_id=lease.run_id,
        generation=lease.generation,
    )
    run = LiveReadinessRun.objects.get(id=lease.run_id)
    evaluated_at = _freeze_run_evaluated_at(run)
    product_index = [product.model_dump(mode="json") for product in reserved.products]
    snapshot_document = build_live_portfolio_snapshot_document(
        readiness_run_id=str(run.id),
        organization_id=str(organization.id),
        catalog_organization_link_id=str(link.id),
        catalog_cursor=run.reservation_document["portfolio_cursor"],
        completed_event_cursor=run.reservation_document["last_event_cursor"],
        observed_high_water_cursor=run.reservation_document["observed_high_water_cursor"],
        scope_hash=run.scope_hash,
        reservation_hash=run.reservation_hash,
        evaluated_at=evaluated_at.isoformat(),
        product_index=product_index,
    )
    snapshot = LivePortfolioSnapshot(
        organization=organization,
        execution_mode="LIVE",
        simulation=False,
        correlation_id=run.correlation_id,
        authorization_effect="NONE",
        readiness_run=run,
        catalog_organization_link=link,
        catalog_cursor=run.reservation_document["portfolio_cursor"],
        completed_event_cursor=run.reservation_document["last_event_cursor"],
        observed_high_water_cursor=run.reservation_document["observed_high_water_cursor"],
        product_index=product_index,
        indexed_product_count=1,
        evaluated_at=evaluated_at,
        canonical_document=snapshot_document,
        content_hash=canonical_sha256(snapshot_document),
        source_versions=source_snapshot.source_versions,
    )
    snapshot.save()
    item = LivePortfolioSnapshotItem(
        organization=organization,
        execution_mode="LIVE",
        simulation=False,
        correlation_id=run.correlation_id,
        authorization_effect="NONE",
        portfolio_snapshot=snapshot,
        source_read_model=source_item.source_read_model,
        ordinal=1,
        catalog_product_id=source_item.catalog_product_id,
        catalog_snapshot_id=source_item.catalog_snapshot_id,
        catalog_snapshot_version=source_item.catalog_snapshot_version,
        sequence=source_item.sequence,
        product_name=source_item.product_name,
        model_number=source_item.model_number,
        category=source_item.category,
        publication_status=source_item.publication_status,
        claim_summary=source_item.claim_summary,
        commercial_summary=source_item.commercial_summary,
        capacity_status=source_item.capacity_status,
        certification_summary=source_item.certification_summary,
        asset_summary=source_item.asset_summary,
        index_content_hash=source_item.index_content_hash,
    )
    item.save()
    product = LiveProductSnapshot(
        organization=organization,
        execution_mode="LIVE",
        simulation=False,
        correlation_id=run.correlation_id,
        authorization_effect="NONE",
        portfolio_snapshot=snapshot,
        portfolio_snapshot_item=item,
        catalog_product_id=source_product.catalog_product_id,
        catalog_snapshot_id=source_product.catalog_snapshot_id,
        catalog_snapshot_version=source_product.catalog_snapshot_version,
        sequence=source_product.sequence,
        contract_version=source_product.contract_version,
        publication_status=source_product.publication_status,
        product_name=source_product.product_name,
        model_number=source_product.model_number,
        category=source_product.category,
        facts=source_product.facts,
        approved_claims=source_product.approved_claims,
        applications=source_product.applications,
        technical_constraints=source_product.technical_constraints,
        commercial_constraints=source_product.commercial_constraints,
        capacity_snapshot=source_product.capacity_snapshot,
        certification_snapshot=source_product.certification_snapshot,
        asset_summary=source_product.asset_summary,
        cta_capabilities=source_product.cta_capabilities,
        evidence_refs=source_product.evidence_refs,
        catalog_source_document=source_product.catalog_source_document,
        catalog_hash_canonical_json=source_product.catalog_hash_canonical_json,
        catalog_content_hash=source_product.catalog_content_hash,
        content_hash=source_product.content_hash,
        catalog_created_at=source_product.catalog_created_at,
    )
    product.save()
    gates = []
    for source_gate in source_gates:
        gate_document = build_live_gate_document(
            run_id=str(run.id),
            portfolio_snapshot_hash=snapshot.content_hash,
            scope_hash=run.scope_hash,
            catalog_product_id=str(product.catalog_product_id),
            catalog_snapshot_id=str(product.catalog_snapshot_id),
            catalog_snapshot_version=product.catalog_snapshot_version,
            index_content_hash=product.catalog_content_hash,
            product_snapshot_hash=product.content_hash,
            assessment_version=1,
            ordinal=source_gate.ordinal,
            stage=source_gate.stage,
            gate_code=source_gate.gate_code,
            outcome=source_gate.outcome,
            reason_codes=source_gate.reason_codes,
            evaluated_at=evaluated_at.isoformat(),
        )
        gate = LiveProductPromotionGateResult(
            organization=organization,
            execution_mode="LIVE",
            simulation=False,
            correlation_id=run.correlation_id,
            authorization_effect="NONE",
            readiness_run=run,
            portfolio_snapshot=snapshot,
            catalog_product_id=product.catalog_product_id,
            catalog_snapshot_id=product.catalog_snapshot_id,
            catalog_snapshot_version=product.catalog_snapshot_version,
            index_content_hash=product.catalog_content_hash,
            product_snapshot=product,
            assessment_version=1,
            ordinal=source_gate.ordinal,
            stage=source_gate.stage,
            gate_code=source_gate.gate_code,
            outcome=source_gate.outcome,
            reason_codes=source_gate.reason_codes,
            evidence_refs=product.evidence_refs,
            rule_bundle_version="STRICT_V2",
            evaluated_at=evaluated_at,
            canonical_document=gate_document,
            content_hash=canonical_sha256(gate_document),
        )
        gate.save()
        gates.append(gate)
    assessment_document = build_live_assessment_document(
        run_id=str(run.id),
        portfolio_snapshot_hash=snapshot.content_hash,
        scope_hash=run.scope_hash,
        catalog_product_id=str(product.catalog_product_id),
        catalog_snapshot_id=str(product.catalog_snapshot_id),
        catalog_snapshot_version=product.catalog_snapshot_version,
        index_content_hash=product.catalog_content_hash,
        product_snapshot_hash=product.content_hash,
        assessment_version=1,
        gate_hashes=[gate.content_hash for gate in gates],
        status=source_assessment.status,
        reason_codes=source_assessment.reason_codes,
        evaluated_at=evaluated_at.isoformat(),
    )
    assessment = LiveProductPromotionAssessment(
        organization=organization,
        execution_mode="LIVE",
        simulation=False,
        correlation_id=run.correlation_id,
        authorization_effect="NONE",
        readiness_run=run,
        portfolio_snapshot=snapshot,
        catalog_product_id=product.catalog_product_id,
        catalog_snapshot_id=product.catalog_snapshot_id,
        catalog_snapshot_version=product.catalog_snapshot_version,
        index_content_hash=product.catalog_content_hash,
        product_snapshot=product,
        assessment_version=1,
        gate_result_ids=[str(gate.id) for gate in gates],
        status=source_assessment.status,
        reason_codes=source_assessment.reason_codes,
        evidence_refs=product.evidence_refs,
        rule_bundle_version="STRICT_V2",
        evaluated_at=evaluated_at,
        eligible_for_live_study=False,
        canonical_document=assessment_document,
        content_hash=canonical_sha256(assessment_document),
    )
    assessment.save()
    return run, snapshot, item, product, gates, assessment


def test_fresh_postgres_installs_rls_and_denies_every_worker_role() -> None:
    _require_postgresql()

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [list(BLOCKED_WORKER_ROLES)],
        )
        assert {row[0] for row in cursor.fetchall()} == set(BLOCKED_WORKER_ROLES)

        for table in READINESS_TABLES:
            cursor.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
                [f"public.{table}"],
            )
            assert cursor.fetchone() == (True, False)
            cursor.execute(
                "SELECT qual, with_check FROM pg_policies "
                "WHERE schemaname = 'public' AND tablename = %s "
                "AND policyname = 'growth_live_readiness_control_plane'",
                [table],
            )
            qual, with_check = cursor.fetchone()
            for policy_sql in (qual, with_check):
                assert "showra.organization_id" in policy_sql
                assert "execution_mode" in policy_sql
                assert "authorization_effect" in policy_sql

            for role in BLOCKED_WORKER_ROLES:
                cursor.execute(
                    "SELECT "
                    "has_table_privilege(%s, %s, 'SELECT'), "
                    "has_table_privilege(%s, %s, 'INSERT'), "
                    "has_any_column_privilege(%s, %s, 'UPDATE'), "
                    "has_table_privilege(%s, %s, 'DELETE')",
                    [role, table, role, table, role, table, role, table],
                )
                assert cursor.fetchone() == (False, False, False, False)

    # The control-plane owner remains able to execute the ordinary service path.
    (
        organization,
        _actor,
        _link,
        _run,
        _snapshot,
        _item,
        assessment,
    ) = _materialized_graph(
        slug="pg-control-plane",
        product_number=1,
        ready=True,
    )
    assert assessment.status == "READY"
    assert assessment.organization_id == organization.id

    # Permission denial is also exercised through an actual worker role, not
    # inferred only from the catalog privilege functions.
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute('SET LOCAL ROLE "showra_growth_live"')
        cursor.execute(f"SELECT id FROM {READINESS_TABLES[0]} LIMIT 1")


def test_catalog_canonical_text_preserves_float_lexemes_across_reload_and_replay() -> None:
    _require_postgresql()
    organization, actor, link = _operator("pg-canonical-floats")
    document = _catalog_snapshot(
        catalog_organization_id=str(link.catalog_organization_id),
        number=44,
        ready=True,
    )
    evidence_id = document["evidence_refs"][0]["evidence_id"]
    document["facts"] = [
        {
            "key": f"numeric_{index}",
            "value": value,
            "unit": None,
            "epistemic_type": "VERIFIED_FACT",
            "evidence_ids": [evidence_id],
        }
        for index, value in enumerate(
            [-0.0, 1e20, 1e-7, 1, True, "中文参数"],
            start=1,
        )
    ]
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    index_document = _index_product(document)
    page = {
        "contract_version": "1.0",
        "catalog_organization_id": str(link.catalog_organization_id),
        "portfolio_cursor": "sha256:" + ("c" * 64),
        "indexed_product_count": 1,
        "products": [index_document],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:00:00.000000Z",
    }
    event_page = {
        "contract_version": "1.0",
        "catalog_organization_id": str(link.catalog_organization_id),
        "after_cursor": 0,
        "last_event_cursor": 0,
        "events": [],
        "next_cursor": None,
        "generated_at": "2026-08-07T00:00:00.000000Z",
    }
    gateway = ClosableInMemoryCatalogGateway(
        portfolio_pages={None: page},
        product_snapshots={str(document["snapshot_id"]): document},
        product_event_pages={0: event_page},
    )
    product_ids = [str(document["catalog_product_id"])]
    first = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="canonical-float-replay",
    )
    call_count = len(gateway.calls)
    product = LiveProductSnapshot.objects.get(organization=organization)
    product.refresh_from_db()
    product.full_clean()
    replay = _materialize(
        organization=organization,
        actor=actor,
        gateway=gateway,
        product_ids=product_ids,
        key="canonical-float-replay",
    )
    assert first.created is True
    assert replay.created is False
    assert replay.run_id == first.run_id
    assert len(gateway.calls) == call_count
    assert "-0.0" in product.catalog_hash_canonical_json
    assert "中文参数" in product.catalog_hash_canonical_json


@pytest.mark.parametrize(
    "case",
    [
        "baseline",
        "applications_empty",
        "commercial_constraints_unknown",
        "commercial_missing_regions",
        "commercial_regions_wrong_type",
        "commercial_missing_moq",
        "commercial_null_lead_time",
        "commercial_bool_moq",
        "commercial_zero_numbers",
        "commercial_huge_numbers",
        "commercial_huge_negative",
        "commercial_region_mismatch",
        "commercial_region_tab",
        "commercial_region_nbsp",
        "certification_scope_unknown",
        "certification_missing_scopes",
        "certification_scopes_wrong_type",
        "certification_scope_u3000",
        "certification_missing_evidence",
        "certification_evidence_newline",
        "capacity_missing_quantity",
        "capacity_bool_quantity",
        "capacity_string_quantity",
        "capacity_huge_quantity",
        "capacity_null_unit",
        "capacity_unit_newline",
        "capacity_missing_period",
        "capacity_period_wrong_type",
        "capacity_period_tab",
        "capacity_missing_source",
        "capacity_source_wrong_type",
        "capacity_source_nbsp",
        "capacity_naive_as_of",
        "capacity_unknown",
        "capacity_expired",
        "unsafe_cta",
    ],
)
def test_postgres_strict_v2_full_gate_evaluator_matches_python(case: str) -> None:
    _require_postgresql()
    document = _catalog_snapshot(
        catalog_organization_id=str(uuid4()),
        number=41,
        ready=True,
    )
    commercial = document["commercial_constraints"]
    certification = document["certification_snapshot"]
    capacity = document["capacity_snapshot"]
    assert isinstance(commercial, dict)
    assert isinstance(certification, dict)
    assert isinstance(capacity, dict)

    if case == "applications_empty":
        document["applications"] = []
    elif case == "commercial_constraints_unknown":
        commercial["constraints_known"] = False
    elif case == "commercial_missing_regions":
        commercial.pop("allowed_regions")
    elif case == "commercial_regions_wrong_type":
        commercial["allowed_regions"] = {"region": "CN-JS"}
    elif case == "commercial_missing_moq":
        commercial.pop("moq")
    elif case == "commercial_null_lead_time":
        commercial["lead_time_days"] = None
    elif case == "commercial_bool_moq":
        commercial["moq"] = True
    elif case == "commercial_zero_numbers":
        commercial["moq"] = 0
        commercial["lead_time_days"] = 0
    elif case == "commercial_huge_numbers":
        commercial["moq"] = 10**1000
        commercial["lead_time_days"] = 10**1000
    elif case == "commercial_huge_negative":
        commercial["moq"] = -(10**1000)
    elif case == "commercial_region_mismatch":
        commercial["allowed_regions"] = ["US-CA"]
    elif case == "commercial_region_tab":
        commercial["allowed_regions"] = ["\t"]
    elif case == "commercial_region_nbsp":
        commercial["allowed_regions"] = ["\u00a0"]
    elif case == "certification_scope_unknown":
        certification["scope_known"] = False
    elif case == "certification_missing_scopes":
        certification.update({"scope_known": True, "external_claim_allowed": True})
    elif case == "certification_scopes_wrong_type":
        certification.update(
            {
                "scope_known": True,
                "external_claim_allowed": True,
                "outbound_scopes": {"scope": "ISO9001"},
            }
        )
    elif case == "certification_scope_u3000":
        certification.update(
            {
                "scope_known": True,
                "external_claim_allowed": True,
                "outbound_scopes": ["\u3000"],
            }
        )
    elif case == "certification_missing_evidence":
        certification.update(
            {
                "scope_known": True,
                "external_claim_allowed": True,
                "outbound_scopes": ["ISO9001"],
            }
        )
        certification.pop("evidence_ids", None)
    elif case == "certification_evidence_newline":
        certification.update(
            {
                "scope_known": True,
                "external_claim_allowed": True,
                "outbound_scopes": ["ISO9001"],
                "evidence_ids": ["\n"],
            }
        )
    elif case == "capacity_missing_quantity":
        capacity.pop("quantity")
    elif case == "capacity_bool_quantity":
        capacity["quantity"] = True
    elif case == "capacity_string_quantity":
        capacity["quantity"] = "5000"
    elif case == "capacity_huge_quantity":
        capacity["quantity"] = 10**1000
    elif case == "capacity_null_unit":
        capacity["unit"] = None
    elif case == "capacity_unit_newline":
        capacity["unit"] = "\n"
    elif case == "capacity_missing_period":
        capacity.pop("period")
        capacity.pop("horizon_days", None)
    elif case == "capacity_period_wrong_type":
        capacity["period"] = {"unit": "MONTH"}
    elif case == "capacity_period_tab":
        capacity["period"] = "\t"
    elif case == "capacity_missing_source":
        capacity.pop("source_ref")
    elif case == "capacity_source_wrong_type":
        capacity["source_ref"] = 123
    elif case == "capacity_source_nbsp":
        capacity["source_ref"] = "\u00a0"
    elif case == "capacity_naive_as_of":
        capacity["as_of"] = "2026-08-01T00:00:00"
    elif case == "capacity_unknown":
        document["capacity_snapshot"] = {"status": "UNKNOWN"}
    elif case == "capacity_expired":
        capacity["valid_until"] = "2026-08-07T09:00:00.000000Z"
    elif case == "unsafe_cta":
        document["cta_capabilities"] = ["AUTO_QUOTE"]

    evaluated_at = datetime(2026, 8, 7, 10, 0, tzinfo=UTC)
    decision = evaluate_full_readiness(
        validate_catalog_product_snapshot(document),
        context=ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            rule_bundle=ReadinessRuleBundle.STRICT_V2,
            evaluated_at=evaluated_at,
        ),
    )
    expected = [
        {
            "gate_code": gate.gate_code,
            "outcome": gate.outcome.value,
            "reason_codes": list(gate.reason_codes),
        }
        for gate in decision.gates
    ]

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_live_readiness_expected_full_gates(%s::jsonb, %s::jsonb, %s)",
            [json.dumps(document), json.dumps(["CN-JS"]), evaluated_at],
        )
        actual = cursor.fetchone()[0]
    if isinstance(actual, str):
        actual = json.loads(actual)
    assert actual == expected


@pytest.mark.parametrize(
    "case",
    ["baseline", "archived", "no_claims", "unavailable", "missing_media", "combined"],
)
def test_postgres_strict_v2_index_failure_evaluator_matches_python(case: str) -> None:
    _require_postgresql()
    document = _catalog_snapshot(
        catalog_organization_id=str(uuid4()),
        number=42,
        ready=True,
    )
    index_document = _index_product(document)
    if case in {"archived", "combined"}:
        index_document["status"] = "ARCHIVED"
    if case in {"no_claims", "combined"}:
        index_document["claim_summary"]["approved_count"] = 0
    if case in {"unavailable", "combined"}:
        index_document["capacity_status"] = "UNAVAILABLE"
    if case in {"missing_media", "combined"}:
        index_document["asset_summary"]["page_payload_ready"] = False

    decision = evaluate_index_readiness(
        CatalogPortfolioProductV1.model_validate(index_document),
        context=ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            rule_bundle=ReadinessRuleBundle.STRICT_V2,
            evaluated_at=datetime(2026, 8, 7, 10, 0, tzinfo=UTC),
        ),
    )
    expected = [
        {
            "gate_code": gate.gate_code,
            "outcome": gate.outcome.value,
            "reason_codes": list(gate.reason_codes),
        }
        for gate in decision.gates
        if gate.outcome.value == "FAIL"
    ]
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_live_readiness_expected_index_failures(%s::jsonb)",
            [json.dumps(index_document)],
        )
        actual = cursor.fetchone()[0]
    if isinstance(actual, str):
        actual = json.loads(actual)
    assert actual == expected


@pytest.mark.parametrize(
    ("path", "value", "expected_code"),
    [
        (("claim_summary", "approved_count"), None, "APPROVED_CLAIMS"),
        (("claim_summary", "approved_count"), True, "APPROVED_CLAIMS"),
        (("claim_summary", "approved_count"), "1", "APPROVED_CLAIMS"),
        (("asset_summary", "public_qa_passed_image_count"), None, "PAGE_MEDIA"),
        (("asset_summary", "public_qa_passed_image_count"), True, "PAGE_MEDIA"),
        (("status",), None, "PUBLICATION"),
    ],
)
def test_postgres_index_evaluator_fails_closed_on_wrong_json_types(
    path: tuple[str, ...],
    value: object,
    expected_code: str,
) -> None:
    _require_postgresql()
    document = _catalog_snapshot(
        catalog_organization_id=str(uuid4()),
        number=43,
        ready=True,
    )
    index_document = _index_product(document)
    target = index_document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_live_readiness_expected_index_failures(%s::jsonb)",
            [json.dumps(index_document)],
        )
        actual = cursor.fetchone()[0]
    if isinstance(actual, str):
        actual = json.loads(actual)
    assert expected_code in [gate["gate_code"] for gate in actual]


@pytest.mark.parametrize(
    "value",
    [
        "2026-08-07T10:00:00Z",
        "2026-08-07T10:00:00.1Z",
        "2026-08-07T10:00:00.123456Z",
        "2026-08-07T18:00:00+08:00",
        "2026-08-07T10:00:00+14:00",
        "2026-08-07T10:00:00",
        "2026-08-07T10:00:00.Z",
        "2026-08-07T10:00:00.1234567Z",
        "2026-08-07T24:00:00Z",
        "2026-08-07T10:00:60Z",
        "2026-08-07T10:00:00+14:01",
        "2026-08-07T10:00:00+23:59",
        "2026-08-07T10:00:00+24:00",
        "2026-08-07T18:00:00+0800",
        "2026-08-07T18:00:00+08",
        "2026-08-07T10:00:00z",
        "\t2026-08-07T10:00:00Z",
        "\u00a02026-08-07T10:00:00Z",
        "\u3000",
        "not-a-timestamp",
    ],
)
def test_postgres_timestamp_parser_matches_python_timezone_requirement(value: str) -> None:
    _require_postgresql()
    expected = _parse_rfc3339(value)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_live_readiness_parse_timestamptz(%s)",
            [value],
        )
        actual = cursor.fetchone()[0]
        cursor.execute(
            "SELECT provolatile FROM pg_proc "
            "WHERE oid = 'public.growth_live_readiness_parse_timestamptz(text)'::regprocedure"
        )
        assert cursor.fetchone() == ("s",)
    if expected is None:
        assert actual is None
    else:
        assert actual.astimezone(UTC) == expected.astimezone(UTC)


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "\t\n\v\f\r",
        "\u001c\u001d\u001e\u001f",
        "\u0085",
        "\u00a0",
        "\u1680",
        "\u2000\u2005\u200a",
        "\u2028\u2029\u202f",
        "\u205f",
        "\u3000",
        " CN-JS ",
    ],
)
def test_postgres_nonempty_text_helper_matches_python_strip(value: str) -> None:
    _require_postgresql()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_live_readiness_nonempty_plain_text(%s), "
            "public.growth_live_readiness_nonempty_text(%s::jsonb)",
            [value, json.dumps(value)],
        )
        plain_result, json_result = cursor.fetchone()
    expected = bool(value.strip())
    assert plain_result is expected
    assert json_result is expected


@pytest.mark.parametrize("region", ["\t", "\n", "\u00a0", "\u3000"])
def test_raw_run_insert_rejects_python_whitespace_only_allowed_region(
    region: str,
) -> None:
    _require_postgresql()
    organization, actor, _link = _operator("pg-whitespace-scope")
    lease = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key="pg-whitespace-scope-source",
        product_ids=[str(uuid4())],
        allowed_regions=["CN-JS"],
    )
    source_run = LiveReadinessRun.objects.get(id=lease.run_id)
    scope_document = dict(source_run.scope_document)
    scope_document["allowed_regions"] = [region]
    scope_hash = canonical_sha256(scope_document)

    _expect_rejected(
        """
        INSERT INTO portfolio_livereadinessrun (
            id, created_at, updated_at, execution_mode, simulation,
            correlation_id, authorization_effect, idempotency_key, request_hash,
            requested_product_ids, allowed_regions, scope_document, scope_hash,
            reservation_document, reservation_hash, reservation_expires_at,
            rule_bundle_version, eligible_for_live_study,
            provider_access_allowed, customer_side_effects_allowed,
            source_fetch_allowed, delivery_limit, budget_limit, status,
            attempt_generation, catalog_cursor, completed_event_cursor,
            observed_high_water_cursor, evaluated_at, result_counts,
            last_error_code, started_at, completed_at,
            catalog_organization_link_id, organization_id, requested_by_id
        )
        SELECT %s, clock_timestamp(), clock_timestamp(), execution_mode,
               simulation, %s, authorization_effect, %s, request_hash,
               requested_product_ids, %s::jsonb, %s::jsonb, %s,
               '{}'::jsonb, '', NULL, rule_bundle_version,
               eligible_for_live_study, provider_access_allowed,
               customer_side_effects_allowed, source_fetch_allowed,
               delivery_limit, budget_limit, 'RUNNING', 1, '', 0, 0, NULL,
               '{}'::jsonb, '', clock_timestamp(), NULL,
               catalog_organization_link_id, organization_id, requested_by_id
          FROM portfolio_livereadinessrun
         WHERE id = %s
        """,
        [
            str(uuid4()),
            str(uuid4()),
            f"pg-whitespace-scope-{ord(region[0])}",
            json.dumps([region]),
            json.dumps(scope_document),
            scope_hash,
            str(source_run.id),
        ],
    )


def test_direct_sql_tenant_lineage_authorization_and_immutability_fail_closed() -> None:
    _require_postgresql()
    (
        first_organization,
        first_actor,
        first_link,
        first_run,
        first_snapshot,
        first_item,
        first_assessment,
    ) = _materialized_graph(
        slug="pg-ledger-first",
        product_number=1,
        ready=True,
    )
    (
        second_organization,
        _second_actor,
        _second_link,
        second_run,
        second_snapshot,
        second_item,
        second_assessment,
    ) = _materialized_graph(
        slug="pg-ledger-second",
        product_number=2,
        ready=False,
    )
    first_product = LiveProductSnapshot.objects.get(portfolio_snapshot=first_snapshot)
    first_gate = LiveProductPromotionGateResult.objects.filter(
        portfolio_snapshot=first_snapshot
    ).first()
    assert first_gate is not None
    assert first_organization.id != second_organization.id
    assert first_item.catalog_product_id != second_item.catalog_product_id
    assert second_assessment.status == "NOT_READY"

    # Cross-tenant source/snapshot splicing must be rejected by the relational
    # identity trigger even when every copied scalar value was once valid.
    _expect_rejected(
        """
        INSERT INTO portfolio_liveportfoliosnapshotitem (
            id, created_at, updated_at, execution_mode, simulation,
            correlation_id, authorization_effect, ordinal,
            catalog_product_id, catalog_snapshot_id, catalog_snapshot_version,
            sequence, product_name, model_number, category, publication_status,
            claim_summary, commercial_summary, capacity_status,
            certification_summary, asset_summary, index_content_hash,
            organization_id, portfolio_snapshot_id, source_read_model_id
        )
        SELECT %s, now(), now(), execution_mode, simulation,
               %s, authorization_effect, 2,
               catalog_product_id, catalog_snapshot_id, catalog_snapshot_version,
               sequence, product_name, model_number, category, publication_status,
               claim_summary, commercial_summary, capacity_status,
               certification_summary, asset_summary, index_content_hash,
               %s, %s, source_read_model_id
          FROM portfolio_liveportfoliosnapshotitem
         WHERE id = %s
        """,
        [
            str(uuid4()),
            str(second_snapshot.correlation_id),
            str(second_organization.id),
            str(second_snapshot.id),
            str(first_item.id),
        ],
    )

    # A full ProductSnapshot cannot be rebound to another tenant's frozen item.
    _expect_rejected(
        """
        INSERT INTO portfolio_liveproductsnapshot (
            id, created_at, updated_at, execution_mode, simulation,
            correlation_id, authorization_effect, catalog_product_id,
            catalog_snapshot_id, catalog_snapshot_version, sequence,
            contract_version, publication_status, product_name, model_number,
            category, facts, approved_claims, applications,
            technical_constraints, commercial_constraints, capacity_snapshot,
            certification_snapshot, asset_summary, cta_capabilities,
            evidence_refs, catalog_source_document, catalog_hash_canonical_json,
            catalog_content_hash, content_hash, catalog_created_at, organization_id,
            portfolio_snapshot_id, portfolio_snapshot_item_id
        )
        SELECT %s, now(), now(), execution_mode, simulation,
               %s, authorization_effect, catalog_product_id,
               catalog_snapshot_id, catalog_snapshot_version, sequence,
               contract_version, publication_status, product_name, model_number,
               category, facts, approved_claims, applications,
               technical_constraints, commercial_constraints, capacity_snapshot,
               certification_snapshot, asset_summary, cta_capabilities,
               evidence_refs, catalog_source_document, catalog_hash_canonical_json,
               catalog_content_hash, content_hash, catalog_created_at, %s, %s, %s
          FROM portfolio_liveproductsnapshot
         WHERE id = %s
        """,
        [
            str(uuid4()),
            str(second_snapshot.correlation_id),
            str(second_organization.id),
            str(second_snapshot.id),
            str(second_item.id),
            str(first_product.id),
        ],
    )

    # Neither a total score nor direct SQL can turn a failed terminal decision
    # into READY, make it Study-eligible, or grant authorization to the run.
    _expect_rejected(
        "UPDATE portfolio_liveproductpromotionassessment SET status = 'READY' WHERE id = %s",
        [str(second_assessment.id)],
    )
    _expect_rejected(
        "UPDATE portfolio_liveproductpromotionassessment "
        "SET eligible_for_live_study = true WHERE id = %s",
        [str(first_assessment.id)],
    )
    _expect_rejected(
        "UPDATE portfolio_livereadinessrun SET authorization_effect = 'ALLOW' WHERE id = %s",
        [str(first_run.id)],
    )

    # Every child ledger is append-only, including deletion through raw SQL.
    _expect_rejected(
        "DELETE FROM portfolio_liveproductpromotiongateresult WHERE id = %s",
        [str(first_gate.id)],
    )
    assert LiveReadinessRun.objects.filter(id=second_run.id).exists()


@pytest.mark.parametrize(
    ("case", "expiry_delta", "evaluated_delta"),
    [
        ("exact", timedelta(0), timedelta(0)),
        ("backdated", -timedelta(seconds=1), -timedelta(days=1)),
    ],
)
def test_direct_sql_rejects_expired_reservation_using_database_clock(
    case: str,
    expiry_delta: timedelta,
    evaluated_delta: timedelta,
) -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _completed_run,
        _completed_snapshot,
        completed_item,
        _completed_assessment,
    ) = _materialized_graph(
        slug=f"pg-expiry-{case}",
        product_number=1,
        ready=True,
    )
    product_id = str(completed_item.catalog_product_id)
    lease = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key=f"pg-expiry-{case}",
        product_ids=[product_id],
        allowed_regions=["CN-JS"],
    )
    reserved = _reserve_current_portfolio(
        run_id=lease.run_id,
        generation=lease.generation,
    )
    run = LiveReadinessRun.objects.get(id=lease.run_id)
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        database_now = cursor.fetchone()[0]
    expires_at = database_now + expiry_delta
    evaluated_at = database_now + evaluated_delta
    reservation = dict(run.reservation_document)
    reservation["reservation_expires_at"] = expires_at.isoformat()
    run.reservation_document = reservation
    run.reservation_hash = canonical_sha256(run.reservation_document)
    run.reservation_expires_at = expires_at
    run.save()
    _expect_rejected(
        "UPDATE portfolio_livereadinessrun "
        "SET evaluated_at = clock_timestamp(), updated_at = clock_timestamp() "
        "WHERE id = %s",
        [str(run.id)],
    )
    run.refresh_from_db()
    assert run.evaluated_at is None
    product_index = [product.model_dump(mode="json") for product in reserved.products]
    snapshot_document = build_live_portfolio_snapshot_document(
        readiness_run_id=str(run.id),
        organization_id=str(organization.id),
        catalog_organization_link_id=str(link.id),
        catalog_cursor=reservation["portfolio_cursor"],
        completed_event_cursor=reservation["last_event_cursor"],
        observed_high_water_cursor=reservation["observed_high_water_cursor"],
        scope_hash=run.scope_hash,
        reservation_hash=run.reservation_hash,
        evaluated_at=evaluated_at.isoformat(),
        product_index=product_index,
    )

    _expect_rejected(
        """
        INSERT INTO portfolio_liveportfoliosnapshot (
            id, created_at, updated_at, execution_mode, simulation,
            correlation_id, authorization_effect, catalog_cursor,
            completed_event_cursor, observed_high_water_cursor, product_index,
            indexed_product_count, evaluated_at, canonical_document, content_hash,
            source_versions,
            catalog_organization_link_id, organization_id, readiness_run_id
        ) VALUES (
            %s, now(), now(), 'LIVE', false, %s, 'NONE', %s,
            %s, %s, %s::jsonb, 1, %s, %s::jsonb, %s, %s::jsonb, %s, %s, %s
        )
        """,
        [
            str(uuid4()),
            str(run.correlation_id),
            reservation["portfolio_cursor"],
            reservation["last_event_cursor"],
            reservation["observed_high_water_cursor"],
            json.dumps(product_index),
            evaluated_at,
            json.dumps(snapshot_document),
            canonical_sha256(snapshot_document),
            json.dumps({"readiness_rule_bundle": "STRICT_V2"}),
            str(link.id),
            str(organization.id),
            str(run.id),
        ],
    )
    assert not LivePortfolioSnapshot.objects.filter(readiness_run=run).exists()


def test_direct_sql_rejects_one_pass_ready_forgery_and_orphan_gate_completion() -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _source_run,
        source_snapshot,
        _source_item,
        _source_assessment,
    ) = _materialized_graph(
        slug="pg-forged-ready",
        product_number=1,
        ready=True,
    )
    with transaction.atomic():
        run, snapshot, _item, product, gates, assessment = (
            _build_full_ledger_in_current_transaction(
                organization=organization,
                actor=actor,
                link=link,
                source_snapshot=source_snapshot,
                key="pg-forged-ready-clone",
            )
        )
        forged_gate = _insert_publication_pass_gate(
            run=run,
            snapshot=snapshot,
            product=product,
            assessment_version=2,
        )
        forged_document = build_live_assessment_document(
            run_id=str(run.id),
            portfolio_snapshot_hash=snapshot.content_hash,
            scope_hash=run.scope_hash,
            catalog_product_id=str(product.catalog_product_id),
            catalog_snapshot_id=str(product.catalog_snapshot_id),
            catalog_snapshot_version=product.catalog_snapshot_version,
            index_content_hash=product.catalog_content_hash,
            product_snapshot_hash=product.content_hash,
            assessment_version=2,
            gate_hashes=[forged_gate.content_hash],
            status="READY",
            reason_codes=[],
            evaluated_at=snapshot.evaluated_at.isoformat(),
        )

        _expect_rejected(
            """
            INSERT INTO portfolio_liveproductpromotionassessment (
                id, created_at, updated_at, execution_mode, simulation,
                correlation_id, authorization_effect, catalog_product_id,
                catalog_snapshot_id, catalog_snapshot_version, index_content_hash,
                assessment_version, gate_result_ids, status, reason_codes,
                evidence_refs, rule_bundle_version, evaluated_at,
                eligible_for_live_study, canonical_document, content_hash,
                organization_id, portfolio_snapshot_id, product_snapshot_id,
                readiness_run_id
            ) VALUES (
                %s, clock_timestamp(), clock_timestamp(), 'LIVE', false,
                %s, 'NONE', %s, %s, %s, %s, 2, %s::jsonb, 'READY',
                '[]'::jsonb, %s::jsonb, 'STRICT_V2', %s, false,
                %s::jsonb, %s, %s, %s, %s, %s
            )
            """,
            [
                str(uuid4()),
                str(run.correlation_id),
                str(product.catalog_product_id),
                str(product.catalog_snapshot_id),
                product.catalog_snapshot_version,
                product.catalog_content_hash,
                json.dumps([str(forged_gate.id)]),
                json.dumps(product.evidence_refs),
                snapshot.evaluated_at,
                json.dumps(forged_document),
                canonical_sha256(forged_document),
                str(run.organization_id),
                str(snapshot.id),
                str(product.id),
                str(run.id),
            ],
        )
        assert not LiveProductPromotionAssessment.objects.filter(
            readiness_run=run,
            assessment_version=2,
        ).exists()

        # The otherwise-valid extra gate is now orphaned. Completion must close
        # over exactly the gate IDs referenced by the one assessment.
        _expect_rejected(
            COMPLETE_RUN_SQL,
            _completion_params(
                run=run,
                snapshot=snapshot,
                gates=gates,
                assessment=assessment,
            ),
        )
        run.refresh_from_db()
        assert run.status == "RUNNING"


def test_reservation_refresh_invalidates_the_already_materialized_snapshot() -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _source_run,
        source_snapshot,
        _source_item,
        _source_assessment,
    ) = _materialized_graph(
        slug="pg-reservation-refresh",
        product_number=1,
        ready=True,
    )
    with transaction.atomic():
        run, snapshot, _item, _product, gates, assessment = (
            _build_full_ledger_in_current_transaction(
                organization=organization,
                actor=actor,
                link=link,
                source_snapshot=source_snapshot,
                key="pg-reservation-refresh-clone",
            )
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            database_now = cursor.fetchone()[0]
        refreshed = dict(run.reservation_document)
        refreshed["poll_generation"] = int(refreshed["poll_generation"]) + 1
        refreshed["reserved_at"] = database_now.isoformat()
        refreshed["reservation_expires_at"] = (database_now + timedelta(minutes=5)).isoformat()
        refreshed_hash = canonical_sha256(refreshed)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE portfolio_livereadinessrun "
                "SET reservation_document = %s::jsonb, reservation_hash = %s, "
                "reservation_expires_at = %s, updated_at = clock_timestamp() "
                "WHERE id = %s",
                [
                    json.dumps(refreshed),
                    refreshed_hash,
                    database_now + timedelta(minutes=5),
                    str(run.id),
                ],
            )
        run.refresh_from_db()
        assert run.reservation_hash == refreshed_hash
        assert snapshot.canonical_document["reservation_hash"] != refreshed_hash

        _expect_rejected(
            COMPLETE_RUN_SQL,
            _completion_params(
                run=run,
                snapshot=snapshot,
                gates=gates,
                assessment=assessment,
            ),
        )
        run.refresh_from_db()
        assert run.status == "RUNNING"


def test_evaluation_transaction_fence_rejects_every_split_transaction_write() -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _source_run,
        source_snapshot,
        _source_item,
        _source_assessment,
    ) = _materialized_graph(
        slug="pg-split-evaluation-transaction",
        product_number=1,
        ready=True,
    )
    source_item = LivePortfolioSnapshotItem.objects.get(portfolio_snapshot=source_snapshot)
    lease = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key="pg-split-before-snapshot",
        product_ids=[str(source_item.catalog_product_id)],
        allowed_regions=["CN-JS"],
    )
    reserved = _reserve_current_portfolio(
        run_id=lease.run_id,
        generation=lease.generation,
    )
    run = LiveReadinessRun.objects.get(id=lease.run_id)
    with transaction.atomic():
        evaluated_at = _freeze_run_evaluated_at(run)
        frozen_transaction_id = run.evaluation_transaction_id
        product_index = [product.model_dump(mode="json") for product in reserved.products]
        snapshot_document = build_live_portfolio_snapshot_document(
            readiness_run_id=str(run.id),
            organization_id=str(organization.id),
            catalog_organization_link_id=str(link.id),
            catalog_cursor=run.reservation_document["portfolio_cursor"],
            completed_event_cursor=run.reservation_document["last_event_cursor"],
            observed_high_water_cursor=run.reservation_document["observed_high_water_cursor"],
            scope_hash=run.scope_hash,
            reservation_hash=run.reservation_hash,
            evaluated_at=evaluated_at.isoformat(),
            product_index=product_index,
        )

    run.refresh_from_db()
    assert run.evaluation_transaction_id == frozen_transaction_id
    _expect_rejected(
        """
        INSERT INTO portfolio_liveportfoliosnapshot (
            id, created_at, updated_at, execution_mode, simulation,
            correlation_id, authorization_effect, catalog_cursor,
            completed_event_cursor, observed_high_water_cursor, product_index,
            indexed_product_count, evaluated_at, canonical_document, content_hash,
            source_versions,
            catalog_organization_link_id, organization_id, readiness_run_id
        ) VALUES (
            %s, clock_timestamp(), clock_timestamp(), 'LIVE', false, %s, 'NONE', %s,
            %s, %s, %s::jsonb, 1, %s, %s::jsonb, %s, %s::jsonb, %s, %s, %s
        )
        """,
        [
            str(uuid4()),
            str(run.correlation_id),
            run.reservation_document["portfolio_cursor"],
            run.reservation_document["last_event_cursor"],
            run.reservation_document["observed_high_water_cursor"],
            json.dumps(product_index),
            evaluated_at,
            json.dumps(snapshot_document),
            canonical_sha256(snapshot_document),
            json.dumps({"readiness_rule_bundle": "STRICT_V2"}),
            str(link.id),
            str(organization.id),
            str(run.id),
        ],
    )
    assert not LivePortfolioSnapshot.objects.filter(readiness_run=run).exists()

    # A complete RUNNING ledger may be committed only as failure evidence. No
    # later transaction may append a child or turn it into a successful result.
    with transaction.atomic():
        fenced_run, snapshot, _item, product, gates, assessment = (
            _build_full_ledger_in_current_transaction(
                organization=organization,
                actor=actor,
                link=link,
                source_snapshot=source_snapshot,
                key="pg-split-after-children",
            )
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        _insert_publication_pass_gate(
            run=fenced_run,
            snapshot=snapshot,
            product=product,
            assessment_version=2,
            raw=True,
        )
    _expect_rejected(
        COMPLETE_RUN_SQL,
        _completion_params(
            run=fenced_run,
            snapshot=snapshot,
            gates=gates,
            assessment=assessment,
        ),
    )
    fenced_run.refresh_from_db()
    assert fenced_run.status == "RUNNING"
    assert (
        LiveProductPromotionGateResult.objects.filter(
            readiness_run=fenced_run,
            assessment_version=2,
        ).count()
        == 0
    )


def test_long_materialization_transaction_keeps_one_stable_database_clock() -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _source_run,
        source_snapshot,
        _source_item,
        _source_assessment,
    ) = _materialized_graph(
        slug="pg-long-transaction",
        product_number=1,
        ready=True,
    )
    with transaction.atomic():
        run, snapshot, _item, _product, gates, assessment = (
            _build_full_ledger_in_current_transaction(
                organization=organization,
                actor=actor,
                link=link,
                source_snapshot=source_snapshot,
                key="pg-long-transaction-clone",
            )
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(5.2)")
            cursor.execute(
                COMPLETE_RUN_SQL,
                _completion_params(
                    run=run,
                    snapshot=snapshot,
                    gates=gates,
                    assessment=assessment,
                ),
            )

    run.refresh_from_db()
    assert run.status == "COMPLETED"


@pytest.mark.parametrize("authority", ["membership", "organization"])
def test_committed_authority_loss_rejects_evaluation_freeze_but_allows_terminal_failure(
    authority: str,
) -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _source_run,
        source_snapshot,
        _source_item,
        _source_assessment,
    ) = _materialized_graph(
        slug=f"pg-authority-first-{authority}",
        product_number=1,
        ready=True,
    )
    source_item = LivePortfolioSnapshotItem.objects.get(portfolio_snapshot=source_snapshot)
    lease = _begin_run(
        organization=organization,
        actor=actor,
        idempotency_key=f"pg-authority-first-{authority}",
        product_ids=[str(source_item.catalog_product_id)],
        allowed_regions=["CN-JS"],
    )
    _reserve_current_portfolio(run_id=lease.run_id, generation=lease.generation)
    run = LiveReadinessRun.objects.get(id=lease.run_id)
    revoke_sql, revoke_params = _authority_update_statement(
        authority=authority,
        run=run,
    )

    def revoke_on_independent_connection() -> int:
        close_old_connections()
        try:
            with connections["default"].cursor() as cursor:
                cursor.execute(revoke_sql, revoke_params)
                return cursor.rowcount
        finally:
            connections["default"].close()
            close_old_connections()

    with ThreadPoolExecutor(max_workers=1) as executor:
        assert executor.submit(revoke_on_independent_connection).result(timeout=5) == 1

    with pytest.raises(DatabaseError), transaction.atomic():
        _freeze_run_evaluated_at(run)
    run.refresh_from_db()
    assert run.evaluated_at is None
    assert run.evaluation_transaction_id is None
    assert not LivePortfolioSnapshot.objects.filter(readiness_run=run).exists()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE portfolio_livereadinessrun "
            "SET status = 'FAILED', last_error_code = 'AUTHORITY_REVOKED', "
            "updated_at = clock_timestamp() WHERE id = %s",
            [str(run.id)],
        )
    run.refresh_from_db()
    assert run.status == "FAILED"
    assert run.completed_at is None


@pytest.mark.parametrize("authority", ["membership", "organization"])
def test_completion_holds_authority_lock_until_commit(authority: str) -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _source_run,
        source_snapshot,
        _source_item,
        _source_assessment,
    ) = _materialized_graph(
        slug=f"pg-completion-first-{authority}",
        product_number=1,
        ready=True,
    )
    if authority == "membership":
        revoke_sql = (
            "UPDATE organizations_membership "
            "SET is_active = false, updated_at = clock_timestamp() "
            "WHERE organization_id = %s AND user_id = %s"
        )
        revoke_params = [str(organization.id), str(actor.id)]
    else:
        revoke_sql = (
            "UPDATE organizations_organization "
            "SET status = 'SUSPENDED', updated_at = clock_timestamp() WHERE id = %s"
        )
        revoke_params = [str(organization.id)]
    completion_locked = Event()
    allow_completion_commit = Event()
    completed_run_id: list[object] = []

    def complete_and_hold_locks() -> None:
        close_old_connections()
        try:
            with transaction.atomic(using="default"):
                thread_organization = Organization.objects.get(id=organization.id)
                thread_actor = type(actor).objects.get(id=actor.id)
                thread_link = type(link).objects.get(id=link.id)
                thread_source_snapshot = LivePortfolioSnapshot.objects.get(id=source_snapshot.id)
                run, snapshot, _item, _product, gates, assessment = (
                    _build_full_ledger_in_current_transaction(
                        organization=thread_organization,
                        actor=thread_actor,
                        link=thread_link,
                        source_snapshot=thread_source_snapshot,
                        key=f"pg-completion-first-{authority}",
                    )
                )
                with connections["default"].cursor() as cursor:
                    cursor.execute(
                        COMPLETE_RUN_SQL,
                        _completion_params(
                            run=run,
                            snapshot=snapshot,
                            gates=gates,
                            assessment=assessment,
                        ),
                    )
                completed_run_id.append(run.id)
                completion_locked.set()
                if not allow_completion_commit.wait(timeout=5):
                    raise AssertionError("completion lock release was not signalled")
        finally:
            connections["default"].close()
            close_old_connections()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(complete_and_hold_locks)
        assert completion_locked.wait(timeout=5)
        try:
            with (
                pytest.raises(DatabaseError),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute("SET LOCAL lock_timeout = '150ms'")
                cursor.execute(revoke_sql, revoke_params)
        finally:
            allow_completion_commit.set()
        future.result(timeout=5)

    assert len(completed_run_id) == 1
    run = LiveReadinessRun.objects.get(id=completed_run_id[0])
    run.refresh_from_db()
    assert run.status == "COMPLETED"
    with connection.cursor() as cursor:
        cursor.execute(revoke_sql, revoke_params)
        assert cursor.rowcount == 1
    if authority == "membership":
        assert not Membership.objects.get(
            organization_id=run.organization_id,
            user_id=run.requested_by_id,
        ).is_active
    else:
        assert Organization.objects.get(id=run.organization_id).status == (
            OrganizationStatus.SUSPENDED
        )


def test_completed_ledger_rejects_later_child_insert_and_recompletion() -> None:
    _require_postgresql()
    (
        organization,
        actor,
        link,
        _source_run,
        source_snapshot,
        _source_item,
        _source_assessment,
    ) = _materialized_graph(
        slug="pg-completed-append",
        product_number=1,
        ready=True,
    )
    with transaction.atomic():
        run, snapshot, _item, product, gates, assessment = (
            _build_full_ledger_in_current_transaction(
                organization=organization,
                actor=actor,
                link=link,
                source_snapshot=source_snapshot,
                key="pg-completed-append",
            )
        )
        completion_params = _completion_params(
            run=run,
            snapshot=snapshot,
            gates=gates,
            assessment=assessment,
        )
        with connection.cursor() as cursor:
            cursor.execute(COMPLETE_RUN_SQL, completion_params)

    run.refresh_from_db()
    assert run.status == "COMPLETED"
    with pytest.raises(DatabaseError), transaction.atomic():
        _insert_publication_pass_gate(
            run=run,
            snapshot=snapshot,
            product=product,
            assessment_version=2,
            raw=True,
        )
    _expect_rejected(COMPLETE_RUN_SQL, completion_params)
    assert not LiveProductPromotionGateResult.objects.filter(
        readiness_run=run,
        assessment_version=2,
    ).exists()
