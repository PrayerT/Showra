from __future__ import annotations

from copy import copy
from datetime import UTC, timedelta
from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, migrations, transaction
from django.utils import timezone

from market_research.models import LiveShadowStudy, SearchRun, SearchRunStatus
from market_research.services import (
    MarketResearchConflict,
    canonical_production_search_query_id,
    canonical_production_search_run_key,
    create_live_shadow_study,
    start_production_search_run,
    start_search_run,
)
from providers.contracts import canonical_sha256
from providers.live_search_contracts import LIVE_SEARCH_CONTRACT_VERSION
from team_runtime.management.commands.check_growth_mode_isolation import (
    Command as ModeIsolationCommand,
)
from tests.test_market_research_ledger import HASH_A, _binding, _organization, _study

pytestmark = pytest.mark.django_db


def _v3_study(slug: str):
    now = timezone.now()
    organization = _organization(slug)
    binding = _binding(organization)
    legacy_study, _ = _study(
        organization,
        now=now,
        exact_two_rounds=True,
        controlled_private_page=True,
    )
    authority = dict(legacy_study.multiround_authority_document)
    query_scope = {
        "query_plan_ref": authority["query_plan_ref"],
        "query_plan_hash": "a" * 64,
        "product_terms": ["精密齿轮", "粉末冶金传动件"],
        "application_terms": ["电动工具传动", "液压设备驱动"],
        "published_after": (now - timedelta(days=1096)).isoformat().replace("+00:00", "Z"),
        "published_before": (now - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
    }
    authority.update(
        {
            "schema_version": "showra.growth.live-research-study-schedule-extension.v2",
            "query_plan_hash": query_scope["query_plan_hash"],
            "approved_query_plan_scope_document": query_scope,
            "approved_query_plan_scope_hash": canonical_sha256(query_scope),
        }
    )
    rounds = (now, now + timedelta(microseconds=1))
    study = create_live_shadow_study(
        organization_id=organization.id,
        study_key=f"{slug}-v3-study",
        product_snapshot_id=legacy_study.product_snapshot_id,
        product_promotion_assessment_id=legacy_study.product_promotion_assessment_id,
        product_market_hypothesis_id=legacy_study.product_market_hypothesis_id,
        provider_binding_id=binding.id,
        mandate_id=legacy_study.mandate_id,
        runtime_binding_id=legacy_study.runtime_binding_id,
        planned_round_count=2,
        schedule_document={
            "rounds": [
                {"round_number": ordinal, "scheduled_for": value.isoformat()}
                for ordinal, value in enumerate(rounds, start=1)
            ]
        },
        multiround_authority_document=authority,
        multiround_authority_hash=canonical_sha256(authority),
        initial_query_strategy_hash=HASH_A,
        budget_limit_micros=0,
        admitted_at=now,
        expires_at=now + timedelta(days=3),
        approved_query_plan_scope=query_scope,
    )
    return organization, binding, legacy_study, study, rounds, query_scope


def _scope_v2_run_document(study, *, round_number: int = 1) -> dict[str, object]:
    scope = study.research_scope_document
    return {
        "contract_version": LIVE_SEARCH_CONTRACT_VERSION,
        "query_id": canonical_production_search_query_id(
            study_id=study.id,
            round_number=round_number,
        ),
        "execution_mode": "LIVE",
        "scenario_id": None,
        "source_ids": [scope["source_id"]],
        "geographic_regions": scope["geographic_regions"],
        "product_snapshot_ref": scope["product_snapshot_ref"],
        "product_terms": scope["product_terms"],
        "application_terms": scope["application_terms"],
        "target_account_type_hypothesis": scope["target_account_type"],
        "published_after": scope["published_after"],
        "published_before": scope["published_before"],
        "page_size": min(
            20,
            study.search_provider_binding.source_policy_document["max_page_size"],
        ),
        "cursor": None,
    }


def test_v3_study_freezes_and_production_run_consumes_agent_query_scope() -> None:
    organization, _binding_row, legacy, study, rounds, query_scope = _v3_study(
        "v3-query-plan-scope"
    )

    assert legacy.research_scope_document == {
        "schema_version": "live-shadow-research-scope-v1",
        "hypothesis_ref": str(legacy.product_market_hypothesis_id),
        "product_snapshot_ref": str(legacy.product_snapshot_id),
        "application_scenario": legacy.product_market_hypothesis.application_scenario,
        "target_account_type": legacy.product_market_hypothesis.target_account_type,
        "geographic_regions": [legacy.product_market_hypothesis.geographic_region],
        "source_id": legacy.search_provider_binding.source_id,
        "research_purpose": "buyer-evidence-research",
        "product_terms": [legacy.product_snapshot.product_name],
        "application_terms": [legacy.product_market_hypothesis.application_scenario],
    }
    assert legacy.research_scope_hash == canonical_sha256(legacy.research_scope_document)
    assert study.research_scope_document["schema_version"] == "live-shadow-research-scope-v2"
    for field_name, expected in query_scope.items():
        if field_name in {"published_after", "published_before"}:
            expected = timezone.datetime.fromisoformat(expected).isoformat().replace("+00:00", "Z")
        assert study.research_scope_document[field_name] == expected

    run = start_production_search_run(
        organization_id=organization.id,
        study_id=study.id,
        round_number=1,
        scheduled_for=rounds[0],
    )
    assert run.query_document["product_terms"] == query_scope["product_terms"]
    assert run.query_document["application_terms"] == query_scope["application_terms"]
    assert run.query_document["published_after"] == study.research_scope_document["published_after"]
    assert (
        run.query_document["published_before"] == study.research_scope_document["published_before"]
    )
    assert run.query_document["product_terms"] != [study.product_snapshot.product_name]
    assert run.query_document["application_terms"] != [
        study.product_market_hypothesis.application_scenario
    ]

    legacy_run = start_production_search_run(
        organization_id=organization.id,
        study_id=legacy.id,
        round_number=1,
        scheduled_for=rounds[0],
    )
    legacy_published_after = timezone.datetime.fromisoformat(
        legacy_run.query_document["published_after"]
    )
    legacy_published_before = timezone.datetime.fromisoformat(
        legacy_run.query_document["published_before"]
    )
    assert legacy_published_before - legacy_published_after == timedelta(days=30)
    assert legacy_run.query_hash == canonical_sha256(legacy_run.query_document)


def test_v3_study_rejects_query_plan_lineage_and_window_drift() -> None:
    organization, binding, _legacy, study, rounds, query_scope = _v3_study("v3-query-plan-drift")
    lineage_drift = dict(study.research_scope_document)
    lineage_drift["query_plan_hash"] = "b" * 64
    candidate = LiveShadowStudy.objects.get(id=study.id)
    candidate.research_scope_document = lineage_drift
    candidate.research_scope_hash = canonical_sha256(lineage_drift)
    with pytest.raises(ValidationError):
        candidate.full_clean()

    semantic_injection = dict(study.research_scope_document)
    semantic_injection["product_terms"] = ["未获准注入词"]
    candidate.research_scope_document = semantic_injection
    candidate.research_scope_hash = canonical_sha256(semantic_injection)
    with pytest.raises(ValidationError):
        candidate.full_clean()

    late_window = dict(query_scope)
    late_window["published_before"] = (rounds[0] + timedelta(seconds=1)).isoformat()
    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_SHADOW_QUERY_PLAN_WINDOW_AFTER_SCHEDULE",
    ):
        create_live_shadow_study(
            organization_id=organization.id,
            study_key="v3-query-plan-window-drift-study",
            product_snapshot_id=study.product_snapshot_id,
            product_promotion_assessment_id=study.product_promotion_assessment_id,
            product_market_hypothesis_id=study.product_market_hypothesis_id,
            provider_binding_id=binding.id,
            mandate_id=study.mandate_id,
            runtime_binding_id=study.runtime_binding_id,
            planned_round_count=2,
            schedule_document=study.schedule_document,
            multiround_authority_document=study.multiround_authority_document,
            multiround_authority_hash=study.multiround_authority_hash,
            initial_query_strategy_hash=study.initial_query_strategy_hash,
            budget_limit_micros=0,
            admitted_at=study.admitted_at,
            expires_at=study.expires_at,
            approved_query_plan_scope=late_window,
        )


def test_scope_v2_search_run_python_layers_reject_self_rehashed_window_drift() -> None:
    organization, binding, _legacy, study, rounds, _query_scope = _v3_study("v3-run-window-python")
    query_document = _scope_v2_run_document(study)
    query_document["published_after"] = (
        (
            timezone.datetime.fromisoformat(str(query_document["published_after"]))
            + timedelta(seconds=1)
        )
        .isoformat()
        .replace("+00:00", "Z")
    )
    with pytest.raises(
        MarketResearchConflict,
        match="QUERY_PUBLICATION_WINDOW_OUTSIDE_RESEARCH_SCOPE",
    ):
        start_search_run(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key=canonical_production_search_run_key(
                study_id=study.id,
                round_number=1,
            ),
            round_number=1,
            scheduled_for=rounds[0],
            query_strategy_hash=study.initial_query_strategy_hash,
            query_document=query_document,
            query_contract_version=LIVE_SEARCH_CONTRACT_VERSION,
            initial_cursor=None,
            started_at=timezone.now(),
        )

    valid_run = start_production_search_run(
        organization_id=organization.id,
        study_id=study.id,
        round_number=1,
        scheduled_for=rounds[0],
    )
    candidate = SearchRun.objects.get(id=valid_run.id)
    candidate.query_document = dict(candidate.query_document)
    candidate.query_document["published_before"] = (
        (
            timezone.datetime.fromisoformat(candidate.query_document["published_before"])
            - timedelta(seconds=1)
        )
        .isoformat()
        .replace("+00:00", "Z")
    )
    candidate.query_hash = canonical_sha256(candidate.query_document)
    with pytest.raises(
        ValidationError,
        match="publication window must match the Study scope",
    ):
        candidate.full_clean()


def test_scope_v2_postgres_guards_reject_self_rehashed_authority_and_run_drift() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger coverage")
    organization, binding, _legacy, study, rounds, _query_scope = _v3_study("v3-pg-self-rehash")

    authority_candidate = copy(study)
    authority_candidate.id = uuid4()
    authority_candidate.pk = authority_candidate.id
    authority_candidate.study_key = "v3-pg-self-rehash-authority"
    authority_candidate._state.adding = True
    authority_candidate._state.db = None
    authority = dict(authority_candidate.multiround_authority_document)
    approved_scope = dict(authority["approved_query_plan_scope_document"])
    approved_scope["product_terms"] = ["攻击者自重哈希词"]
    authority["approved_query_plan_scope_document"] = approved_scope
    authority["approved_query_plan_scope_hash"] = canonical_sha256(approved_scope)
    authority_candidate.multiround_authority_document = authority
    authority_candidate.multiround_authority_hash = canonical_sha256(authority)
    with pytest.raises(IntegrityError), transaction.atomic():
        authority_candidate.save(force_insert=True)

    query_document = _scope_v2_run_document(study)
    query_document["published_before"] = (
        (
            timezone.datetime.fromisoformat(str(query_document["published_before"]))
            - timedelta(seconds=1)
        )
        .isoformat()
        .replace("+00:00", "Z")
    )
    run_candidate = SearchRun(
        organization_id=organization.id,
        execution_mode="LIVE",
        simulation=False,
        correlation_id=study.correlation_id,
        study=study,
        round_number=1,
        scheduled_for=rounds[0],
        product_snapshot_id=study.product_snapshot_id,
        product_snapshot_hash=study.product_snapshot_hash,
        mandate_id=study.mandate_id,
        mandate_version=study.mandate_version,
        runtime_binding_id=study.runtime_binding_id,
        runtime_activation_epoch=study.runtime_activation_epoch,
        runtime_generation=study.runtime_generation,
        query_strategy_hash=study.initial_query_strategy_hash,
        provider_binding=binding,
        run_key=canonical_production_search_run_key(
            study_id=study.id,
            round_number=1,
        ),
        query_contract_version=LIVE_SEARCH_CONTRACT_VERSION,
        query_document=query_document,
        query_hash=canonical_sha256(query_document),
        initial_cursor=None,
        provider_id=binding.provider_id,
        provider_version=binding.provider_version,
        binding_version=binding.binding_version,
        source_id=binding.source_id,
        source_policy_version=binding.source_policy_version,
        source_policy_hash=binding.source_policy_hash,
        source_policy_expires_at=binding.source_policy_expires_at,
        authorization_basis=binding.authorization_basis,
        access_method=binding.access_method,
        started_at=timezone.now(),
        status=SearchRunStatus.RUNNING,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        run_candidate.save(force_insert=True)


def test_scope_v2_related_target_round_two_inherits_exact_query_plan_window(
    monkeypatch,
    tmp_path,
) -> None:
    import tests.test_market_research_ledger as ledger_fixtures
    from market_research.related_target_discovery_exact_operation import (
        prepare_related_target_search_round_v1,
    )
    from tests.test_related_target_discovery_exact_operation import (
        _committed_observation,
    )

    original_create_study = ledger_fixtures.create_live_shadow_study

    def create_scope_v2_study(**kwargs):
        authority = dict(kwargs.get("multiround_authority_document") or {})
        if kwargs.get("planned_round_count") != 2 or not authority:
            return original_create_study(**kwargs)
        first_scheduled_for = timezone.datetime.fromisoformat(
            kwargs["schedule_document"]["rounds"][0]["scheduled_for"]
        ).astimezone(UTC)
        query_scope = {
            "query_plan_ref": authority["query_plan_ref"],
            "query_plan_hash": authority["query_plan_hash"].removeprefix("sha256:"),
            "product_terms": ["粉末冶金齿轮"],
            "application_terms": ["无刷电钻传动"],
            "published_after": (first_scheduled_for - timedelta(days=30))
            .isoformat()
            .replace("+00:00", "Z"),
            "published_before": first_scheduled_for.isoformat().replace("+00:00", "Z"),
        }
        authority["query_plan_hash"] = query_scope["query_plan_hash"]
        authority["approved_query_plan_scope_document"] = query_scope
        authority["approved_query_plan_scope_hash"] = canonical_sha256(query_scope)
        kwargs["multiround_authority_document"] = authority
        kwargs["multiround_authority_hash"] = canonical_sha256(authority)
        kwargs["approved_query_plan_scope"] = query_scope
        return original_create_study(**kwargs)

    monkeypatch.setattr(
        ledger_fixtures,
        "create_live_shadow_study",
        create_scope_v2_study,
    )
    graph, observation = _committed_observation(
        tmp_path,
        "scope-v2-related-target-adjacency",
        exact_two_rounds=True,
        controlled_private_page=True,
    )
    prepared = prepare_related_target_search_round_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
    )
    source_run = SearchRun.objects.get(id=prepared.source_search_run_id)
    target_run = SearchRun.objects.get(id=prepared.target_search_run_id)
    scope = target_run.study.research_scope_document

    assert scope["schema_version"] == "live-shadow-research-scope-v2"
    assert target_run.query_contract_version == "live-related-target-search-query-v1"
    for field_name in ("published_after", "published_before"):
        assert source_run.query_document[field_name] == scope[field_name]
        assert target_run.query_document[field_name] == scope[field_name]
    target_run.full_clean()


def test_0041_postgres_reverse_forward_manifest_and_health_are_atomic() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL transactional DDL migration proof")
    migration = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    schema_editor = SimpleNamespace(connection=connection)

    with transaction.atomic():
        migration.reverse_v3_query_plan_scope(None, schema_editor)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT proc.proname FROM pg_trigger AS trigger "
                "JOIN pg_proc AS proc ON proc.oid = trigger.tgfoid "
                "WHERE trigger.tgname = 'market_study_multiround_authority_guard'"
            )
            assert cursor.fetchone() == ("growth_guard_study_multiround_authority_v2",)
            cursor.execute(
                "SELECT to_regprocedure('public.growth_guard_study_multiround_authority_v3()')"
            )
            assert cursor.fetchone() == (None,)
            cursor.execute(
                "SELECT pg_get_functiondef("
                "'public.growth_enforce_market_research_run_scope()'::regprocedure)"
            )
            assert "live-shadow-research-scope-v2" not in cursor.fetchone()[0]
            cursor.execute(fence.BROKER_AUTHORITY_MANIFEST_HASH_SQL)
            reverse_manifest = cursor.fetchone()[0]
            cursor.execute(
                f"SELECT bool_and(authority_manifest_hash = %s) "
                f"FROM {fence.BROKER_ATTESTATION_KEY_TABLE}",
                [reverse_manifest],
            )
            assert cursor.fetchone() == (True,)

        migration.apply_v3_query_plan_scope(None, schema_editor)
        with connection.cursor() as cursor:
            ModeIsolationCommand()._assert_live_only_triggers(cursor)
            cursor.execute(fence.BROKER_AUTHORITY_MANIFEST_HASH_SQL)
            forward_manifest = cursor.fetchone()[0]
            cursor.execute(
                f"SELECT bool_and(authority_manifest_hash = %s) "
                f"FROM {fence.BROKER_ATTESTATION_KEY_TABLE}",
                [forward_manifest],
            )
            assert cursor.fetchone() == (True,)
        assert reverse_manifest != forward_manifest
        transaction.set_rollback(True)


@pytest.mark.parametrize("tamper_kind", ["document", "hash", "window"])
def test_0041_live_health_rejects_query_plan_trigger_tampering(tamper_kind: str) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger health tamper coverage")
    migration = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    if tamper_kind == "document":
        original = (
            "'product_terms',\n"
            "                            NEW.research_scope_document -> 'product_terms'"
        )
        replacement = (
            "'product_terms',\n"
            "                            authority -> "
            "'approved_query_plan_scope_document' -> 'product_terms'"
        )
        sql = migration._multiround_authority_guard_v3()
    elif tamper_kind == "hash":
        original = (
            "public.growth_canonical_sha256(\n"
            "                        authority -> 'approved_query_plan_scope_document'\n"
            "                    )"
        )
        replacement = "authority ->> 'approved_query_plan_scope_hash'"
        sql = migration._multiround_authority_guard_v3()
    else:
        original = (
            "NEW.query_document ->> 'published_before'\n"
            "                    = study.research_scope_document ->> 'published_before'"
        )
        replacement = "NEW.query_document ->> 'published_before' IS NOT NULL"
        sql = migration._search_run_scope_function_v3()
    assert sql.count(original) == 1
    tampered_sql = sql.replace(original, replacement)

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(tampered_sql)
        with pytest.raises(CommandError, match="QueryPlan|authority guard"):
            ModeIsolationCommand()._assert_live_only_triggers(cursor)
        transaction.set_rollback(True)


def test_0041_versions_postgres_scope_and_has_fail_closed_reverse() -> None:
    migration = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    study_sql = migration._study_scope_function_v2()
    guard_sql = migration._multiround_authority_guard_v3()
    run_sql = migration._search_run_scope_function_v3()
    dispatch_sql = migration._fresh_authority_function_v2()

    for sql in (guard_sql, study_sql, dispatch_sql):
        assert "live-shadow-research-scope-v1" in sql
        assert "live-shadow-research-scope-v2" in sql
    assert "live-shadow-research-scope-v2" in run_sql
    for sql in (guard_sql, study_sql, dispatch_sql):
        assert "approved_query_plan_scope_document" in sql
        assert "approved_query_plan_scope_hash" in sql
        assert "growth_canonical_sha256" in sql
    assert "growth_guard_study_multiround_authority_v3" in guard_sql
    assert "growth_jsonb_object_length(authority) = 46" in guard_sql
    assert "growth_jsonb_object_length(authority) = 48" in guard_sql
    assert "growth_jsonb_object_length(authority) <> 46" not in guard_sql
    assert "NEW.query_document ->> 'published_after'" in run_sql
    assert "NEW.query_document ->> 'published_before'" in run_sql
    assert "run.query_document -> 'product_terms'" in dispatch_sql
    assert "run.query_document -> 'application_terms'" in dispatch_sql
    assert "run.query_document ->> 'published_after'" in dispatch_sql
    assert "run.query_document ->> 'published_before'" in dispatch_sql
    operation = migration.Migration.operations[0]
    assert operation.reverse_code is migration.reverse_v3_query_plan_scope
    assert operation.reverse_code is not migrations.RunPython.noop
