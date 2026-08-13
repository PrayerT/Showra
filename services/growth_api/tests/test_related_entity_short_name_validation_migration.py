from __future__ import annotations

import importlib

import pytest
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from market_research.models import (
    RelatedEntityNameKind,
    RelatedEntityObservationAttempt,
    RelatedEntityRelationType,
    SearchAttemptStatus,
    canonical_sha256,
)
from market_research.related_entity_short_name_validation_orchestration import (
    _build_proposal,
    _select_short_name,
)
from market_research.services import _database_now
from tests.test_related_entity_short_name_validation_orchestration import (
    _short_source,
)

pytestmark = pytest.mark.django_db(transaction=True)

_MIGRATION_NAME = "0038_related_entity_short_name_validation_v1"
_VALIDATION_TABLE = "public.market_research_relatedentityshortnamevalidationattempt"
_DISCOVERY_TABLE = "public.market_research_relatedtargetdiscoveryattempt"
_OBSERVATION_TABLE = "public.market_research_relatedentityobservationattempt"
_SHORT_NAME_TRIGGERS = (
    "market_related_short_name_validation_guard",
    "market_related_short_name_validation_reject_delete",
    "market_related_short_name_observation_guard",
    "market_related_short_name_discovery_guard",
    "market_related_short_name_validation_triad",
    "market_related_short_name_observation_triad",
    "market_related_short_name_discovery_triad",
)


def _restore_0037_schema_inside_rollback_transaction() -> None:
    migration = importlib.import_module(
        "market_research.migrations.0038_related_entity_short_name_validation_v1"
    )
    with connection.cursor() as cursor:
        cursor.execute(migration._BASE_RUN_SCOPE_SQL)
        cursor.execute(
            "DROP TRIGGER IF EXISTS market_related_short_name_validation_triad "
            f"ON {_VALIDATION_TABLE}"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS market_related_short_name_observation_triad "
            f"ON {_OBSERVATION_TABLE}"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS market_related_short_name_discovery_triad "
            f"ON {_DISCOVERY_TABLE}"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS market_related_short_name_observation_guard "
            f"ON {_OBSERVATION_TABLE}"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS market_related_short_name_discovery_guard "
            f"ON {_DISCOVERY_TABLE}"
        )
        cursor.execute(
            f"ALTER TABLE {_DISCOVERY_TABLE} DROP COLUMN short_name_validation_attempt_id"
        )
        cursor.execute(f"DROP TABLE {_VALIDATION_TABLE}")
        for function_name in (
            "growth_validate_related_short_name_triad_v1",
            "growth_guard_related_short_name_observation_v1",
            "growth_guard_related_short_name_discovery_v1",
            "growth_guard_related_short_name_validation_v1",
            "growth_reject_related_short_name_delete_v1",
        ):
            cursor.execute(f"DROP FUNCTION IF EXISTS public.{function_name}()")
        cursor.execute(
            "DELETE FROM django_migrations WHERE app = 'market_research' AND name = %s",
            [_MIGRATION_NAME],
        )


def _insert_0037_disclosed_name_receipt(*, proposal) -> None:
    evidence = proposal.source_evidence_snapshot
    operation_hash = canonical_sha256(
        {
            "schema_version": "showra.related-entity-observation-operation.v1",
            "source_evidence_snapshot_ref": str(evidence.id),
            "source_evidence_snapshot_hash": evidence.snapshot_hash,
            "source_text_span_set_hash": evidence.text_span_set_hash,
            "span_ref": proposal.span_ref,
            "target_mention_start_char_offset": (proposal.target_mention_start_char_offset),
            "target_mention_end_char_offset": (proposal.target_mention_end_char_offset),
            "relation_context_start_char_offset": (proposal.relation_context_start_char_offset),
            "relation_context_end_char_offset": (proposal.relation_context_end_char_offset),
            "relation_type": RelatedEntityRelationType.DIRECT_CUSTOMER,
        }
    )
    reserved_at = _database_now()
    attempt = RelatedEntityObservationAttempt(
        id=proposal.predicted_observation_id,
        organization_id=evidence.organization_id,
        correlation_id=evidence.correlation_id,
        source_evidence_snapshot=evidence,
        source_candidate_observation=evidence.candidate_observation,
        operation_key=f"related-entity-observation:{operation_hash[7:]}",
        relation_type=RelatedEntityRelationType.DIRECT_CUSTOMER,
        span_ref=proposal.span_ref,
        source_snapshot_hash=evidence.snapshot_hash,
        source_sanitized_content_hash=evidence.sanitized_content_hash,
        source_text_span_set_hash=evidence.text_span_set_hash,
        target_mention_start_char_offset=(proposal.target_mention_start_char_offset),
        target_mention_end_char_offset=proposal.target_mention_end_char_offset,
        relation_context_start_char_offset=(proposal.relation_context_start_char_offset),
        relation_context_end_char_offset=proposal.relation_context_end_char_offset,
        selector_document=proposal.selector_document,
        selector_hash=proposal.selector_hash,
        reserved_at=reserved_at,
        status=SearchAttemptStatus.RESERVED,
    )
    attempt.save(force_insert=True)
    attempt.started_at = _database_now()
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.save(update_fields=["started_at", "status", "updated_at"])
    attempt.completed_at = _database_now()
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.target_mention = proposal.proposed_target_mention
    attempt.target_name_kind = RelatedEntityNameKind.DISCLOSED_NAME
    attempt.target_mention_hash = proposal.proposed_target_mention_hash
    attempt.relation_context_hash = proposal.relation_context_hash
    attempt.result_document = proposal.predicted_observation_result_document
    attempt.result_hash = proposal.predicted_observation_result_hash
    attempt.save(
        update_fields=[
            "completed_at",
            "status",
            "target_mention",
            "target_name_kind",
            "target_mention_hash",
            "relation_context_hash",
            "result_document",
            "result_hash",
            "updated_at",
        ]
    )


def test_0038_forward_rejects_unbound_0037_disclosed_receipt_without_half_migration(
    tmp_path,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL transactional DDL migration proof")

    graph, evidence = _short_source(
        tmp_path,
        "short-name-legacy-forward-rollback",
        "主要客户 恒立液压，并向其供应粉末冶金零件",
    )
    graph["store"].close()
    selection = _select_short_name(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
    )
    proposal = _build_proposal(
        selection=selection,
        reserved_at=_database_now(),
    )

    with transaction.atomic():
        _restore_0037_schema_inside_rollback_transaction()
        _insert_0037_disclosed_name_receipt(proposal=proposal)

        executor = MigrationExecutor(connection)
        with pytest.raises(
            RuntimeError,
            match="0038 refuses unbound legacy DISCLOSED_NAME receipts",
        ):
            executor.migrate([("market_research", _MIGRATION_NAME)])

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM django_migrations "
                "WHERE app = 'market_research' AND name = %s",
                [_MIGRATION_NAME],
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute("SELECT to_regclass(%s)", [_VALIDATION_TABLE])
            assert cursor.fetchone()[0] is None
            cursor.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' "
                "AND table_name = 'market_research_relatedtargetdiscoveryattempt' "
                "AND column_name = 'short_name_validation_attempt_id'"
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT count(*) FROM pg_trigger WHERE tgname = ANY(%s)",
                [list(_SHORT_NAME_TRIGGERS)],
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                f"SELECT count(*) FROM {_OBSERVATION_TABLE} "
                "WHERE status = 'SUCCEEDED' "
                "AND target_name_kind = 'DISCLOSED_NAME'"
            )
            assert cursor.fetchone()[0] == 1
            cursor.execute(
                "SELECT pg_get_functiondef("
                "'public.growth_enforce_market_research_run_scope()'::regprocedure)"
            )
            assert "relatedentityshortnamevalidationattempt" not in cursor.fetchone()[0]

        # Preserve the already-installed 0038 test schema for subsequent nodes.
        transaction.set_rollback(True)

    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", [_VALIDATION_TABLE])
        assert cursor.fetchone()[0] == _VALIDATION_TABLE.removeprefix("public.")
