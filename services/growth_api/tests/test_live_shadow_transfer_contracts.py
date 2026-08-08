from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from temporalio.exceptions import ApplicationError

from growth_runtime.live_shadow_activities import InMemoryLiveShadowRuntimePortV1
from growth_runtime.live_shadow_contracts import (
    LiveNetworkAttemptStatus,
    LiveShadowCommitSearchRequestV1,
    LiveShadowCommitSourceFetchRequestV1,
    SearchAttemptRefV1,
    SearchNetworkAttemptOutcomeV1,
    SourceFetchAttemptRefV1,
    SourceFetchNetworkAttemptOutcomeV1,
    StagedSearchResultRefV1,
    StagedSourceFetchResultRefV1,
)


def _sha256(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


def _search_attempt(*, now: datetime) -> SearchAttemptRefV1:
    return SearchAttemptRefV1(
        search_attempt_ref="search-attempt:one",
        search_intent_ref="search-intent:one",
        attempt_ordinal=1,
        provider_binding_ref="provider-binding:search-v1",
        provider_capabilities_hash=_sha256("search-capabilities"),
        provider_registry_hash=_sha256("provider-registry"),
        source_policy_set_hash=_sha256("source-policy-set"),
        network_policy_hash=_sha256("network-policy"),
        query_hash=_sha256("query"),
        request_nonce=_sha256("search-request-nonce"),
        execution_request_hash=_sha256("search-execution-request"),
        reservation_hash=_sha256("search-reservation"),
        reserved_at=now,
        reservation_expires_at=now + timedelta(minutes=1),
    )


def _source_attempt(*, now: datetime) -> SourceFetchAttemptRefV1:
    return SourceFetchAttemptRefV1(
        source_fetch_attempt_ref="source-fetch-attempt:one",
        source_fetch_intent_ref="source-fetch-intent:one",
        attempt_ordinal=1,
        fetch_provider_binding_ref="provider-binding:source-fetch-v1",
        source_document_hash=_sha256("source-document"),
        source_locator_capability_ref="source-locator-capability:one",
        source_locator_capability_hash=_sha256("source-locator-capability"),
        source_policy_hash=_sha256("source-policy"),
        source_fetch_policy_set_hash=_sha256("source-fetch-policy-set"),
        network_policy_hash=_sha256("network-policy"),
        request_nonce=_sha256("source-request-nonce"),
        execution_request_hash=_sha256("source-execution-request"),
        reservation_hash=_sha256("source-reservation"),
        reserved_at=now,
        reservation_expires_at=now + timedelta(minutes=1),
    )


def _search_staged(
    attempt: SearchAttemptRefV1,
    *,
    created_at: datetime,
    expires_at: datetime | None = None,
) -> StagedSearchResultRefV1:
    payload: dict[str, object] = {
        "organization_id": "organization:one",
        "study_ref": "study:one",
        "round_ordinal": 1,
        "staged_result_ref": "staged-search-result:one",
        "search_intent_ref": attempt.search_intent_ref,
        "successful_attempt_ref": attempt.search_attempt_ref,
        "attempt_ordinal": attempt.attempt_ordinal,
        "provider_binding_ref": attempt.provider_binding_ref,
        "provider_registry_hash": attempt.provider_registry_hash,
        "source_policy_set_hash": attempt.source_policy_set_hash,
        "network_policy_hash": attempt.network_policy_hash,
        "query_hash": attempt.query_hash,
        "request_nonce": attempt.request_nonce,
        "execution_request_hash": attempt.execution_request_hash,
        "staged_result_hash": _sha256("staged-search-result"),
        "provider_receipt_payload_hash": _sha256("search-provider-receipt"),
        "transfer_store_ref": "transfer-store:live-shadow-memory-v1",
        "transfer_store_key_id": "transfer-key:live-shadow-memory-v1",
        "transfer_store_key_version": "v1",
        "transfer_capability_nonce": _sha256("search-transfer-nonce"),
        "transfer_capability_epoch": 1,
        "created_at": created_at,
        "expires_at": expires_at or created_at + timedelta(minutes=5),
        "byte_size": 512,
        "customer_write_operation_count": 0,
    }
    return StagedSearchResultRefV1(
        **payload,
        transfer_capability_hmac=InMemoryLiveShadowRuntimePortV1._transfer_hmac(payload),
    )


def _source_staged(
    attempt: SourceFetchAttemptRefV1,
    *,
    created_at: datetime,
    expires_at: datetime | None = None,
) -> StagedSourceFetchResultRefV1:
    payload: dict[str, object] = {
        "organization_id": "organization:one",
        "study_ref": "study:one",
        "round_ordinal": 1,
        "staged_result_ref": "staged-source-fetch-result:one",
        "source_fetch_intent_ref": attempt.source_fetch_intent_ref,
        "successful_attempt_ref": attempt.source_fetch_attempt_ref,
        "attempt_ordinal": attempt.attempt_ordinal,
        "fetch_provider_binding_ref": attempt.fetch_provider_binding_ref,
        "source_document_hash": attempt.source_document_hash,
        "source_locator_capability_hash": attempt.source_locator_capability_hash,
        "source_policy_hash": attempt.source_policy_hash,
        "source_fetch_policy_set_hash": attempt.source_fetch_policy_set_hash,
        "network_policy_hash": attempt.network_policy_hash,
        "request_nonce": attempt.request_nonce,
        "execution_request_hash": attempt.execution_request_hash,
        "staged_result_hash": _sha256("staged-source-result"),
        "provider_receipt_payload_hash": _sha256("source-provider-receipt"),
        "transfer_store_ref": "transfer-store:live-shadow-memory-v1",
        "transfer_store_key_id": "transfer-key:live-shadow-memory-v1",
        "transfer_store_key_version": "v1",
        "transfer_capability_nonce": _sha256("source-transfer-nonce"),
        "transfer_capability_epoch": 1,
        "created_at": created_at,
        "expires_at": expires_at or created_at + timedelta(minutes=5),
        "byte_size": 1_024,
        "customer_write_operation_count": 0,
    }
    return StagedSourceFetchResultRefV1(
        **payload,
        transfer_capability_hmac=InMemoryLiveShadowRuntimePortV1._transfer_hmac(payload),
    )


def _search_commit_payload(
    attempt: SearchAttemptRefV1,
    staged: StagedSearchResultRefV1,
) -> dict[str, object]:
    return {
        "organization_id": staged.organization_id,
        "study_ref": staged.study_ref,
        "round_ordinal": staged.round_ordinal,
        "search_attempt": attempt.model_dump(mode="python"),
        "staged_result": staged.model_dump(mode="python"),
    }


def _source_commit_payload(
    attempt: SourceFetchAttemptRefV1,
    staged: StagedSourceFetchResultRefV1,
) -> dict[str, object]:
    return {
        "organization_id": staged.organization_id,
        "study_ref": staged.study_ref,
        "round_ordinal": staged.round_ordinal,
        "source_fetch_attempt": attempt.model_dump(mode="python"),
        "staged_result": staged.model_dump(mode="python"),
    }


@pytest.mark.parametrize(
    ("target", "field", "tampered"),
    [
        ("outer", "organization_id", "organization:other"),
        ("outer", "study_ref", "study:other"),
        ("outer", "round_ordinal", 2),
        ("staged", "successful_attempt_ref", "search-attempt:other"),
        ("staged", "attempt_ordinal", 2),
        ("staged", "provider_binding_ref", "provider-binding:other"),
        ("staged", "provider_registry_hash", _sha256("other-registry")),
        ("staged", "source_policy_set_hash", _sha256("other-source-policy")),
        ("staged", "network_policy_hash", _sha256("other-network-policy")),
        ("staged", "query_hash", _sha256("other-query")),
        ("staged", "request_nonce", _sha256("other-request-nonce")),
        ("staged", "execution_request_hash", _sha256("other-execution")),
    ],
)
def test_search_commit_dto_rejects_cross_boundary_tampering(
    target: str,
    field: str,
    tampered: object,
) -> None:
    now = datetime(2026, 8, 6, 12, tzinfo=UTC)
    attempt = _search_attempt(now=now)
    payload = _search_commit_payload(attempt, _search_staged(attempt, created_at=now))
    if target == "outer":
        payload[field] = tampered
    else:
        payload["staged_result"][field] = tampered  # type: ignore[index]

    with pytest.raises(ValidationError, match="frozen attempt boundary"):
        LiveShadowCommitSearchRequestV1.model_validate(payload)


@pytest.mark.parametrize(
    ("target", "field", "tampered"),
    [
        ("outer", "organization_id", "organization:other"),
        ("outer", "study_ref", "study:other"),
        ("outer", "round_ordinal", 2),
        ("staged", "successful_attempt_ref", "source-fetch-attempt:other"),
        ("staged", "attempt_ordinal", 2),
        ("staged", "fetch_provider_binding_ref", "provider-binding:other"),
        ("staged", "source_document_hash", _sha256("other-document")),
        ("staged", "source_locator_capability_hash", _sha256("other-locator")),
        ("staged", "source_policy_hash", _sha256("other-source-policy")),
        ("staged", "source_fetch_policy_set_hash", _sha256("other-policy-set")),
        ("staged", "network_policy_hash", _sha256("other-network-policy")),
        ("staged", "request_nonce", _sha256("other-request-nonce")),
        ("staged", "execution_request_hash", _sha256("other-execution")),
    ],
)
def test_source_commit_dto_rejects_cross_boundary_tampering(
    target: str,
    field: str,
    tampered: object,
) -> None:
    now = datetime(2026, 8, 6, 12, tzinfo=UTC)
    attempt = _source_attempt(now=now)
    payload = _source_commit_payload(attempt, _source_staged(attempt, created_at=now))
    if target == "outer":
        payload[field] = tampered
    else:
        payload["staged_result"][field] = tampered  # type: ignore[index]

    with pytest.raises(ValidationError, match="frozen attempt boundary"):
        LiveShadowCommitSourceFetchRequestV1.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "tampered"),
    [
        ("transfer_capability_epoch", 0),
        ("transfer_store_key_id", ""),
        ("transfer_store_key_version", ""),
        ("transfer_capability_hmac", "hmac-sha256:not-a-valid-receipt"),
    ],
)
@pytest.mark.parametrize("kind", ["search", "source"])
def test_transfer_ref_dto_rejects_invalid_epoch_key_version_or_hmac_shape(
    kind: str,
    field: str,
    tampered: object,
) -> None:
    now = datetime(2026, 8, 6, 12, tzinfo=UTC)
    staged = (
        _search_staged(_search_attempt(now=now), created_at=now)
        if kind == "search"
        else _source_staged(_source_attempt(now=now), created_at=now)
    )
    payload = staged.model_dump(mode="python")
    payload[field] = tampered

    with pytest.raises(ValidationError):
        type(staged).model_validate(payload)


@pytest.mark.parametrize("kind", ["search", "source"])
@pytest.mark.parametrize(
    ("created_offset", "expires_offset"),
    [
        (timedelta(), timedelta()),
        (timedelta(), timedelta(minutes=-1)),
        (timedelta(), timedelta(minutes=10, microseconds=1)),
    ],
)
def test_transfer_ref_dto_rejects_nonpositive_or_overlong_ttl(
    kind: str,
    created_offset: timedelta,
    expires_offset: timedelta,
) -> None:
    now = datetime(2026, 8, 6, 12, tzinfo=UTC)
    created_at = now + created_offset
    attempt = _search_attempt(now=now) if kind == "search" else _source_attempt(now=now)

    with pytest.raises(ValidationError, match="expire|lifetime"):
        if kind == "search":
            _search_staged(
                attempt,  # type: ignore[arg-type]
                created_at=created_at,
                expires_at=created_at + expires_offset,
            )
        else:
            _source_staged(
                attempt,  # type: ignore[arg-type]
                created_at=created_at,
                expires_at=created_at + expires_offset,
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "tampered"),
    [
        ("transfer_store_key_id", "transfer-key:other"),
        ("transfer_store_key_version", "v2"),
        ("transfer_capability_epoch", 2),
        ("transfer_capability_hmac", f"hmac-sha256:{'0' * 64}"),
    ],
)
@pytest.mark.parametrize("kind", ["search", "source"])
async def test_commit_rejects_well_formed_transfer_capability_tampering_before_commit(
    kind: str,
    field: str,
    tampered: object,
) -> None:
    now = datetime.now(UTC)
    port = InMemoryLiveShadowRuntimePortV1()
    if kind == "search":
        attempt = _search_attempt(now=now)
        staged = _search_staged(attempt, created_at=now)
        port.search_attempts[attempt.search_attempt_ref] = attempt
        port.search_attempt_statuses[attempt.search_attempt_ref] = "RUNNING"
        port.staged_search_results[staged.staged_result_ref] = staged
        payload = staged.model_dump(mode="python")
        payload[field] = tampered
        request = LiveShadowCommitSearchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            search_attempt=attempt,
            staged_result=StagedSearchResultRefV1.model_validate(payload),
        )
        commit = port.commit_search_result(request)
    else:
        attempt = _source_attempt(now=now)
        staged = _source_staged(attempt, created_at=now)
        port.source_fetch_attempts[attempt.source_fetch_attempt_ref] = attempt
        port.source_fetch_attempt_statuses[attempt.source_fetch_attempt_ref] = "RUNNING"
        port.staged_source_results[staged.staged_result_ref] = staged
        payload = staged.model_dump(mode="python")
        payload[field] = tampered
        request = LiveShadowCommitSourceFetchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            source_fetch_attempt=attempt,
            staged_result=StagedSourceFetchResultRefV1.model_validate(payload),
        )
        commit = port.commit_source_fetch_result(request)

    with pytest.raises(ApplicationError, match="transfer-store reconciliation"):
        await commit


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["search", "source"])
async def test_commit_rejects_expired_transfer_capability(kind: str) -> None:
    now = datetime.now(UTC)
    created_at = now - timedelta(minutes=6)
    port = InMemoryLiveShadowRuntimePortV1()
    if kind == "search":
        attempt = _search_attempt(now=now)
        staged = _search_staged(attempt, created_at=created_at)
        port.search_attempts[attempt.search_attempt_ref] = attempt
        port.search_attempt_statuses[attempt.search_attempt_ref] = "RUNNING"
        port.staged_search_results[staged.staged_result_ref] = staged
        request = LiveShadowCommitSearchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            search_attempt=attempt,
            staged_result=staged,
        )
        commit = port.commit_search_result(request)
    else:
        attempt = _source_attempt(now=now)
        staged = _source_staged(attempt, created_at=created_at)
        port.source_fetch_attempts[attempt.source_fetch_attempt_ref] = attempt
        port.source_fetch_attempt_statuses[attempt.source_fetch_attempt_ref] = "RUNNING"
        port.staged_source_results[staged.staged_result_ref] = staged
        request = LiveShadowCommitSourceFetchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            source_fetch_attempt=attempt,
            staged_result=staged,
        )
        commit = port.commit_source_fetch_result(request)

    with pytest.raises(ApplicationError, match="transfer-store reconciliation"):
        await commit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "tampered"),
    [
        ("transfer_store_key_version", "v2"),
        ("transfer_capability_hmac", f"hmac-sha256:{'0' * 64}"),
    ],
)
@pytest.mark.parametrize("kind", ["search", "source"])
async def test_idempotent_commit_replay_requires_the_exact_original_transfer_ref(
    kind: str,
    field: str,
    tampered: object,
) -> None:
    now = datetime.now(UTC)
    port = InMemoryLiveShadowRuntimePortV1()
    if kind == "search":
        attempt = _search_attempt(now=now)
        staged = _search_staged(attempt, created_at=now)
        port.search_attempts[attempt.search_attempt_ref] = attempt
        port.search_attempt_statuses[attempt.search_attempt_ref] = "RUNNING"
        port.staged_search_results[staged.staged_result_ref] = staged
        original = LiveShadowCommitSearchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            search_attempt=attempt,
            staged_result=staged,
        )
        first_receipt = await port.commit_search_result(original)
        assert await port.commit_search_result(original) == first_receipt
        payload = staged.model_dump(mode="python")
        payload[field] = tampered
        replay = LiveShadowCommitSearchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            search_attempt=attempt,
            staged_result=StagedSearchResultRefV1.model_validate(payload),
        )
        commit = port.commit_search_result(replay)
    else:
        attempt = _source_attempt(now=now)
        staged = _source_staged(attempt, created_at=now)
        port.source_fetch_attempts[attempt.source_fetch_attempt_ref] = attempt
        port.source_fetch_attempt_statuses[attempt.source_fetch_attempt_ref] = "RUNNING"
        port.staged_source_results[staged.staged_result_ref] = staged
        original = LiveShadowCommitSourceFetchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            source_fetch_attempt=attempt,
            staged_result=staged,
        )
        first_receipt = await port.commit_source_fetch_result(original)
        assert await port.commit_source_fetch_result(original) == first_receipt
        payload = staged.model_dump(mode="python")
        payload[field] = tampered
        replay = LiveShadowCommitSourceFetchRequestV1(
            organization_id=staged.organization_id,
            study_ref=staged.study_ref,
            round_ordinal=staged.round_ordinal,
            source_fetch_attempt=attempt,
            staged_result=StagedSourceFetchResultRefV1.model_validate(payload),
        )
        commit = port.commit_source_fetch_result(replay)

    with pytest.raises(
        ApplicationError,
        match="conflict|reconciliation|changed its staged request",
    ):
        await commit


@pytest.mark.parametrize("kind", ["search", "source"])
def test_network_outcome_enforces_success_failure_and_ambiguous_shapes(kind: str) -> None:
    now = datetime(2026, 8, 6, 12, tzinfo=UTC)
    if kind == "search":
        attempt = _search_attempt(now=now)
        staged = _search_staged(attempt, created_at=now)
        outcome_type = SearchNetworkAttemptOutcomeV1
        attempt_field = "search_attempt_ref"
        attempt_ref = attempt.search_attempt_ref
    else:
        attempt = _source_attempt(now=now)
        staged = _source_staged(attempt, created_at=now)
        outcome_type = SourceFetchNetworkAttemptOutcomeV1
        attempt_field = "source_fetch_attempt_ref"
        attempt_ref = attempt.source_fetch_attempt_ref

    succeeded = outcome_type.model_validate(
        {
            "status": "SUCCEEDED",
            attempt_field: attempt_ref,
            "staged_result": staged.model_dump(mode="python"),
            "reason_codes": ["RESULT_STAGED"],
        }
    )
    assert succeeded.status is LiveNetworkAttemptStatus.SUCCEEDED
    retryable = outcome_type.model_validate(
        {
            "status": "FAILED_RETRYABLE",
            attempt_field: attempt_ref,
            "staged_result": None,
            "reason_codes": ["PROVIDER_TRANSIENT"],
        }
    )
    assert retryable.status is LiveNetworkAttemptStatus.FAILED_RETRYABLE

    with pytest.raises(ValidationError, match="requires a staged result"):
        outcome_type.model_validate(
            {
                "status": "SUCCEEDED",
                attempt_field: attempt_ref,
                "staged_result": None,
                "reason_codes": ["RESULT_MISSING"],
            }
        )
    with pytest.raises(ValidationError, match="failed.*cannot carry"):
        outcome_type.model_validate(
            {
                "status": "FAILED_TERMINAL",
                attempt_field: attempt_ref,
                "staged_result": staged.model_dump(mode="python"),
                "reason_codes": ["PROVIDER_TERMINAL"],
            }
        )
    with pytest.raises(ValidationError, match="not Provider results, are ambiguous"):
        outcome_type.model_validate(
            {
                "status": "AMBIGUOUS",
                attempt_field: attempt_ref,
                "staged_result": None,
                "reason_codes": ["ACTIVITY_OUTCOME_UNKNOWN"],
            }
        )


@pytest.mark.parametrize("kind", ["search", "source"])
def test_successful_network_outcome_rejects_a_different_staged_attempt(kind: str) -> None:
    now = datetime(2026, 8, 6, 12, tzinfo=UTC)
    if kind == "search":
        attempt = _search_attempt(now=now)
        staged = _search_staged(attempt, created_at=now)
        outcome_type = SearchNetworkAttemptOutcomeV1
        attempt_field = "search_attempt_ref"
    else:
        attempt = _source_attempt(now=now)
        staged = _source_staged(attempt, created_at=now)
        outcome_type = SourceFetchNetworkAttemptOutcomeV1
        attempt_field = "source_fetch_attempt_ref"

    with pytest.raises(ValidationError, match="staged attempt"):
        outcome_type.model_validate(
            {
                "status": "SUCCEEDED",
                attempt_field: "attempt:other",
                "staged_result": staged.model_dump(mode="python"),
                "reason_codes": ["RESULT_STAGED"],
            }
        )
