from __future__ import annotations

import inspect
import json

import pytest
from django.db import DatabaseError, connection, transaction

from market_research.models import (
    RelatedEntityObservationAttempt,
    SearchAttemptStatus,
)
from market_research.related_entity_observation_exact_operation import (
    RelatedEntityObservationExactOperationConflict,
    begin_related_entity_observation_v1,
    commit_related_entity_observation_v1,
    load_committed_related_entity_observation_v1,
    reserve_related_entity_observation_v1,
)
from tests.test_canonical_source_fetch_v2 import _commit, _execute, _v2_graph

pytestmark = pytest.mark.django_db(transaction=True)


def _committed_source(
    tmp_path,
    slug: str,
    *,
    exact_two_rounds: bool = False,
    controlled_private_page: bool = False,
):
    disclosed_name = "示例液压股份有限公司"
    graph = _v2_graph(
        slug,
        tmp_path,
        pdf_text=f"主要客户 {disclosed_name}，并向其供应粉末冶金零件",
        exact_two_rounds=exact_two_rounds,
        controlled_private_page=controlled_private_page,
    )
    evidence = _commit(graph, _execute(graph))
    assert disclosed_name in evidence.sanitized_content
    target_start = evidence.sanitized_content.index(disclosed_name)
    target_end = target_start + len(disclosed_name)
    span = next(
        item
        for item in evidence.text_span_documents
        if item["start_char_offset"] <= target_start < item["end_char_offset"]
    )
    return graph, evidence, disclosed_name, target_start, target_end, span


def test_related_entity_preclaim_commit_replay_and_loader_are_exact(tmp_path) -> None:
    graph, evidence, disclosed_name, target_start, target_end, span = _committed_source(
        tmp_path,
        "related-entity-success",
    )
    reserve_signature = inspect.signature(reserve_related_entity_observation_v1)
    assert "target_mention" not in reserve_signature.parameters
    assert "legal_name" not in reserve_signature.parameters

    reserved = reserve_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        span_ref=span["span_ref"],
        target_mention_start_char_offset=target_start,
        target_mention_end_char_offset=target_end,
        relation_context_start_char_offset=span["start_char_offset"],
        relation_context_end_char_offset=span["end_char_offset"],
    )
    assert reserved.status == SearchAttemptStatus.RESERVED
    assert reserved.target_mention == ""
    assert reserved.result_document == {}
    assert reserved.selector_document["page_number"] == span["page_number"]

    started = begin_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )
    assert started.status == SearchAttemptStatus.RUNNING
    first = commit_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )
    repeated = commit_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )
    loaded = load_committed_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )

    assert first == repeated == loaded
    assert first.result.target_mention == disclosed_name
    assert first.result.target_name_kind == "FULL_LEGAL_NAME"
    assert first.result.relation_type == "DIRECT_CUSTOMER"
    assert first.result.assertion_scope == "SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION"
    assert first.result.qualification_grants == ()
    assert first.result.page_number == 1
    assert first.source_evidence_snapshot_hash == evidence.snapshot_hash
    assert first.source_text_span_set_hash == evidence.text_span_set_hash
    attempt = RelatedEntityObservationAttempt.objects.get(id=reserved.id)
    attempt.full_clean()
    public_projection = json.dumps(attempt.__dict__, ensure_ascii=False, default=repr)
    assert graph["exact_uri"] not in public_projection
    assert graph["network_observations"] == [graph["exact_uri"]]


def test_related_entity_selector_rejects_context_without_explicit_customer_marker(
    tmp_path,
) -> None:
    graph, evidence, _name, target_start, target_end, span = _committed_source(
        tmp_path,
        "related-entity-no-customer-context",
    )
    with pytest.raises(
        RelatedEntityObservationExactOperationConflict,
        match="RELATED_ENTITY_RELATION_NOT_EXPLICIT",
    ):
        reserve_related_entity_observation_v1(
            organization_id=graph["organization"].id,
            source_evidence_snapshot_id=evidence.id,
            span_ref=span["span_ref"],
            target_mention_start_char_offset=target_start,
            target_mention_end_char_offset=target_end,
            relation_context_start_char_offset=target_start,
            relation_context_end_char_offset=target_end,
        )
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()


def test_related_entity_postgres_guard_rejects_committed_result_tampering(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger coverage")
    graph, evidence, _name, target_start, target_end, span = _committed_source(
        tmp_path,
        "related-entity-pg-tamper",
    )
    reserved = reserve_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        span_ref=span["span_ref"],
        target_mention_start_char_offset=target_start,
        target_mention_end_char_offset=target_end,
        relation_context_start_char_offset=span["start_char_offset"],
        relation_context_end_char_offset=span["end_char_offset"],
    )
    begin_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )
    commit_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )

    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedEntityObservationAttempt.objects.filter(id=reserved.id).update(
            target_mention="伪造公司"
        )
