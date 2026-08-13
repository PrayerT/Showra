from __future__ import annotations

import inspect

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from market_research.models import RelatedEntityObservationAttempt
from market_research.related_entity_observation_exact_operation import (
    load_committed_related_entity_observation_v1,
)
from market_research.related_entity_observation_orchestration import (
    RelatedEntityObservationOrchestrationConflict,
    _company_candidates_in_span,
    preflight_related_entity_observation_from_snapshot_v1,
    run_related_entity_observation_from_snapshot_v1,
)
from tests.test_canonical_source_fetch_v2 import _commit, _execute, _v2_graph

pytestmark = pytest.mark.django_db(transaction=True)


def _source(tmp_path, slug: str, text: str):
    graph = _v2_graph(slug, tmp_path, pdf_text=text, exact_two_rounds=True)
    evidence = _commit(graph, _execute(graph))
    return graph, evidence


@pytest.mark.parametrize(
    "text,expected_name,expected_kind",
    [
        (
            "主要客户 示例液压股份有限公司",
            "示例液压股份有限公司",
            "FULL_LEGAL_NAME",
        ),
    ],
)
def test_selector_preflight_commit_and_replay_are_ref_only(
    tmp_path,
    text,
    expected_name,
    expected_kind,
) -> None:
    graph, evidence = _source(
        tmp_path,
        f"related-producer-{expected_kind.lower()}-{len(text)}",
        text,
    )
    network_count = len(graph["network_observations"])
    attempt_count = RelatedEntityObservationAttempt.objects.count()

    preview = preflight_related_entity_observation_from_snapshot_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
    )
    assert preview.state == "READY"
    assert preview.observation_attempt_id is None
    assert preview.database_write_count == 0
    assert preview.network_request_count == preview.model_request_count == 0
    assert RelatedEntityObservationAttempt.objects.count() == attempt_count
    assert len(graph["network_observations"]) == network_count

    first = run_related_entity_observation_from_snapshot_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
    )
    repeated = run_related_entity_observation_from_snapshot_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
    )
    committed = load_committed_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=first.observation_attempt_id,
    )
    assert first.state == "COMMITTED"
    assert repeated.state == "ALREADY_COMMITTED"
    assert repeated.observation_attempt_id == first.observation_attempt_id
    assert committed.result.target_mention == expected_name
    assert committed.result.target_name_kind == expected_kind
    assert committed.result.relation_type == "DIRECT_CUSTOMER"
    assert committed.result.qualification_grants == ()
    assert first.network_request_count == first.model_request_count == 0
    assert len(graph["network_observations"]) == network_count


@pytest.mark.parametrize(
    "text,reason",
    [
        ("主要客户 恒立液压，并向其供应粉末冶金零件", "FULL_LEGAL_NAME_REQUIRED"),
        ("主要客户包括恒立液压等", "FULL_LEGAL_NAME_REQUIRED"),
        ("主要客户 恒立液压、三一重工", "FULL_LEGAL_NAME_REQUIRED"),
        ("主要客户 工程机械", "FULL_LEGAL_NAME_REQUIRED"),
        ("主要客户 汽车", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户需求持续增长", "SELECTION_NOT_UNIQUE"),
        ("客户结构保持稳定", "SELECTION_NOT_UNIQUE"),
        ("客户集中度有所下降", "SELECTION_NOT_UNIQUE"),
        ("客户服务持续升级", "SELECTION_NOT_UNIQUE"),
        ("客户关系保持良好", "SELECTION_NOT_UNIQUE"),
        ("客户满意度较高", "SELECTION_NOT_UNIQUE"),
        ("主要客户 A123", "FULL_LEGAL_NAME_REQUIRED"),
        ("主要客户 http://evil.example", "FULL_LEGAL_NAME_REQUIRED"),
        ("主要客户。恒立液压", "SELECTION_NOT_UNIQUE"),
        (
            "主要客户 恒立液压。主要客户 恒立液压",
            "FULL_LEGAL_NAME_REQUIRED",
        ),
        ("主要客户 江苏雷利电机股份有限公司", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 华东地区", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 本公司", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 合作伙伴", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 上市公司", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 A公司", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 公司", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 OEM", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 液压系统", "FULL_LEGAL_NAME_REQUIRED"),
        ("客户 国有单位", "FULL_LEGAL_NAME_REQUIRED"),
    ],
)
def test_selector_rejects_ambiguous_generic_unsafe_or_source_self(
    tmp_path,
    text,
    reason,
) -> None:
    graph, evidence = _source(
        tmp_path,
        f"related-producer-reject-{abs(hash(text))}",
        text,
    )
    network_count = len(graph["network_observations"])
    with pytest.raises(
        RelatedEntityObservationOrchestrationConflict,
        match=f"RELATED_ENTITY_PRODUCER_{reason}",
    ):
        preflight_related_entity_observation_from_snapshot_v1(
            organization_id=graph["organization"].id,
            source_evidence_snapshot_id=evidence.id,
        )
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()
    assert len(graph["network_observations"]) == network_count


def test_selector_deduplicates_overlapping_marker_but_rejects_cross_span_repeat() -> None:
    assert _company_candidates_in_span(
        text="主要客户包括示例液压股份有限公司",
        span_start=0,
        source_legal_name="湖南美湖智造股份有限公司",
    ) == ((6, 16, 0, 16),)
    first = _company_candidates_in_span(
        text="主要客户 示例液压股份有限公司",
        span_start=0,
        source_legal_name="湖南美湖智造股份有限公司",
    )
    second = _company_candidates_in_span(
        text="主要客户 示例液压股份有限公司",
        span_start=100,
        source_legal_name="湖南美湖智造股份有限公司",
    )
    assert len((*first, *second)) == 2


def test_observation_public_api_and_command_forbid_truth_or_offsets() -> None:
    signature = inspect.signature(run_related_entity_observation_from_snapshot_v1)
    assert set(signature.parameters) == {
        "organization_id",
        "source_evidence_snapshot_id",
    }
    for forbidden in (
        "target_mention",
        "legal_name",
        "span_ref",
        "offset",
        "relation_type",
        "source_uri",
    ):
        assert forbidden not in signature.parameters
    with pytest.raises((CommandError, TypeError)):
        call_command(
            "run_related_entity_observation_from_snapshot",
            organization_id="00000000-0000-0000-0000-000000000001",
            source_evidence_snapshot_id="00000000-0000-0000-0000-000000000002",
            target_mention="恒立液压",
            check_only=True,
        )
