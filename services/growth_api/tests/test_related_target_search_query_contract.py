from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from providers.contracts import canonical_sha256
from providers.live_search_contracts import (
    LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
    LiveBuyerEvidenceSearchQueryV1,
    LiveRelatedTargetSearchQueryV1,
    LiveSearchExecutionRequestV1,
)


def _base() -> dict[str, object]:
    study_id = uuid4()
    return {
        "query_id": f"live-search-query:{study_id}:round:2",
        "source_ids": ("cninfo-official-disclosure",),
        "geographic_regions": ("CN-JS",),
        "product_snapshot_ref": str(uuid4()),
        "product_terms": ("粉末冶金",),
        "published_after": datetime(2024, 1, 1, tzinfo=UTC),
        "published_before": datetime(2026, 8, 1, tzinfo=UTC),
        "page_size": 10,
        "cursor": None,
    }


def test_related_target_query_has_a_dedicated_observation_bound_term() -> None:
    observation_id = uuid4()
    query = LiveRelatedTargetSearchQueryV1(
        **_base(),
        target_entity_terms=("江苏恒立液压股份有限公司",),
        related_entity_observation_ref=str(observation_id),
        related_entity_observation_result_hash="sha256:" + "a" * 64,
    )

    document = query.model_dump(mode="json")

    assert query.contract_version == LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1
    assert document["target_entity_terms"] == ["江苏恒立液压股份有限公司"]
    assert document["related_entity_observation_ref"] == str(observation_id)
    assert "application_terms" not in document
    request = LiveSearchExecutionRequestV1(
        search_attempt_ref=str(uuid4()),
        provider_binding_ref=str(uuid4()),
        request_nonce="sha256:" + "b" * 64,
        provider_capabilities_hash="sha256:" + "c" * 64,
        query_hash=canonical_sha256(query),
        query=query,
    )
    assert isinstance(request.query, LiveRelatedTargetSearchQueryV1)


def test_legacy_application_query_rejects_a_corporate_legal_name_term() -> None:
    with pytest.raises(ValidationError, match="corporate legal-entity name"):
        LiveBuyerEvidenceSearchQueryV1(
            **_base(),
            application_terms=("江苏恒立液压股份有限公司",),
            target_account_type_hypothesis="液压设备 OEM",
        )


def test_related_target_query_rejects_application_term_smuggling() -> None:
    with pytest.raises(ValidationError):
        LiveRelatedTargetSearchQueryV1(
            **_base(),
            target_entity_terms=("恒立液压",),
            related_entity_observation_ref=str(uuid4()),
            related_entity_observation_result_hash="sha256:" + "d" * 64,
            application_terms=("恒立液压",),
        )


def test_related_target_query_requires_one_target_entity_term() -> None:
    with pytest.raises(ValidationError):
        LiveRelatedTargetSearchQueryV1(
            **_base(),
            target_entity_terms=("恒立液压", "江苏恒立液压股份有限公司"),
            related_entity_observation_ref=str(uuid4()),
            related_entity_observation_result_hash="sha256:" + "e" * 64,
        )
