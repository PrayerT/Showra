from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from django.db import connection, transaction
from django.utils import timezone

import market_research.cninfo_canonical_exact_operation as exact_operation
from market_research.models import (
    EncryptedSourceLocator,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchPageReceipt,
)
from market_research.services import (
    begin_search_attempt_network,
    create_search_provider_binding,
    load_frozen_search_execution_request,
    reserve_search_attempt,
    start_search_run,
)
from providers.cninfo_canonical_search import CninfoCanonicalSearchProviderV1
from providers.contracts import ExecutionMode
from providers.official_disclosure_lookup import OfficialDisclosureLookup
from providers.registry import ProviderRegistry, RegistryPurpose
from tests.test_market_research_ledger import _organization, _study

pytestmark = pytest.mark.django_db(transaction=True)

LOOKUP_KEY = b"cninfo-exact-operation-lookup-key-v1"
LOCATOR_HMAC_KEY = b"cninfo-exact-operation-locator-key-v1"
SEARCH_RECEIPT_KEY = b"cninfo-exact-operation-search-key-v1"
ENCRYPTION_KEY = bytes(range(32))
TERMS_HASH = "sha256:" + "1" * 64
NETWORK_POLICY_HASH = "sha256:" + "2" * 64


def _response(captured_at) -> bytes:
    return json.dumps(
        {
            "totalRecordNum": 1,
            "announcements": [
                {
                    "secCode": "300660",
                    "secName": "江苏雷利电机股份有限公司",
                    "orgId": "9900000001",
                    "announcementId": "1225000001",
                    "shortTitle": "2026年向特定对象发行证券募集说明书",
                    "announcementTime": int(
                        (captured_at - timedelta(seconds=1)).timestamp() * 1000
                    ),
                    "adjunctUrl": "finalpage/2026-08-11/1225000001.PDF",
                    "adjunctType": "PDF",
                }
            ],
        },
        ensure_ascii=False,
    ).encode()


def _graph(
    slug: str,
    *,
    exact_two_rounds: bool = False,
    controlled_private_page: bool = False,
):
    organization = _organization(slug)
    attempted: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        attempt = SearchAttempt.objects.get(id=attempted["attempt_id"])
        assert attempt.status == SearchAttemptStatus.RUNNING
        assert attempt.network_started_at is not None
        assert request.method == "GET"
        assert request.url.host == "www.cninfo.com.cn"
        captured_at = timezone.now()
        attempted["captured_at"] = captured_at
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=_response(captured_at),
        )

    lookup = OfficialDisclosureLookup(
        receipt_hmac_key=LOOKUP_KEY,
        receipt_key_id="cninfo-official-lookup-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=timezone.now,
    )
    handoffs = []
    provider = CninfoCanonicalSearchProviderV1(
        lookup=lookup,
        source_locator_hmac_key=LOCATOR_HMAC_KEY,
        response_receipt_hmac_key=SEARCH_RECEIPT_KEY,
        response_receipt_key_id="cninfo-canonical-search-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        network_policy_hash=NETWORK_POLICY_HASH,
        locator_handoff_sink=handoffs.extend,
    )
    capabilities = provider.capabilities()
    source_policy = capabilities.source_policies[0]
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=provider.network_policy_hash(),
    )
    registry.register_live_search(provider)
    registry_snapshot = registry.seal()
    now = timezone.now()
    binding = create_search_provider_binding(
        organization_id=organization.id,
        registry_snapshot=registry_snapshot,
        registration=registry_snapshot.registrations[0],
        capabilities=capabilities,
        source_policy=source_policy,
        binding_version="cninfo-canonical-search-binding-v1",
        admitted_at=now - timedelta(minutes=10),
        expires_at=now + timedelta(days=10),
    )
    study, scheduled_for = _study(
        organization,
        now=now,
        exact_two_rounds=exact_two_rounds,
        controlled_private_page=controlled_private_page,
    )
    query_document = {
        "contract_version": "live-search-contract-v1",
        "query_id": f"query-{slug}",
        "execution_mode": "LIVE",
        "scenario_id": None,
        "source_ids": [source_policy.source_id],
        "geographic_regions": ["CN-JS"],
        "product_snapshot_ref": str(study.product_snapshot_id),
        "product_terms": ["粉末冶金齿轮"],
        "application_terms": ["无刷电钻传动"],
        "target_account_type_hypothesis": "电动工具整机厂",
        "published_after": (now - timedelta(days=30)).isoformat(),
        "published_before": now.isoformat(),
        "page_size": 10,
        "cursor": None,
    }
    run = start_search_run(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{slug}-round-1",
        round_number=1,
        scheduled_for=scheduled_for,
        query_strategy_hash=study.initial_query_strategy_hash,
        query_document=query_document,
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=now,
    )
    reserved_at = timezone.now()
    window_start = reserved_at.replace(second=0, microsecond=0)
    attempt = reserve_search_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        reservation_key=f"{run.run_key}:page:1:attempt:1",
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        reserved_cost_micros=0,
        quota_window_start=window_start,
        quota_window_end=window_start + timedelta(minutes=1),
        quota_request_limit=10,
        quota_cost_limit_micros=0,
        reserved_at=reserved_at,
    )
    begin_search_attempt_network(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        network_started_at=timezone.now(),
    )
    attempted["attempt_id"] = attempt.id
    frozen = load_frozen_search_execution_request(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
    )
    with lookup:
        page = provider.search(frozen)
    return organization, attempt, provider, page, tuple(handoffs)


def test_preclaimed_cninfo_search_commits_page_candidates_and_locator_atomically() -> None:
    organization, attempt, provider, page, handoffs = _graph("cninfo-canonical-exact-operation")

    committed = exact_operation.commit_cninfo_canonical_search_exact_operation_v1(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        result_page=page,
        locator_handoffs=handoffs,
        receipt_verifier=provider,
        source_locator_encryption_key=ENCRYPTION_KEY,
        source_locator_ttl=timedelta(hours=1),
        actual_cost_micros=0,
    )

    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.SUCCEEDED
    assert SearchPageReceipt.objects.filter(id=committed.search_page_receipt_id).exists()
    assert len(committed.candidate_commits) == 1
    candidate_ref = committed.candidate_commits[0]
    candidate = SearchCandidateObservation.objects.get(id=candidate_ref.candidate_observation_id)
    locator = EncryptedSourceLocator.objects.get(locator_ref=candidate_ref.source_locator_ref)
    assert candidate.legal_name_hint == "江苏雷利电机股份有限公司"
    assert candidate.registration_identifier_hint == ""
    assert candidate.official_domain_hint == ""
    assert b"https://static.cninfo.com.cn" not in bytes(locator.ciphertext)
    assert "1225000001.PDF" not in repr(locator.__dict__)


def test_page_receipt_uses_monotonic_clock_when_logical_floor_leads_wall() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL logical-clock trigger coverage")

    with transaction.atomic(), connection.cursor() as cursor:
        # PostgreSQL DDL is transactional.  This temporary implementation
        # models a committed logical floor ahead of raw wall time, then the
        # surrounding rollback restores the production function exactly.
        cursor.execute(
            """
            CREATE OR REPLACE FUNCTION public.growth_live_shadow_monotonic_now()
            RETURNS timestamptz
            LANGUAGE sql
            VOLATILE
            PARALLEL UNSAFE
            SECURITY DEFINER
            SET search_path = pg_catalog, public
            SET row_security = off
            AS $clock$
                SELECT pg_catalog.clock_timestamp() + interval '2 seconds'
            $clock$
            """
        )
        organization, attempt, provider, page, handoffs = _graph("cninfo-page-monotonic-floor")
        committed = exact_operation.commit_cninfo_canonical_search_exact_operation_v1(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=page,
            locator_handoffs=handoffs,
            receipt_verifier=provider,
            source_locator_encryption_key=ENCRYPTION_KEY,
            source_locator_ttl=timedelta(hours=1),
            actual_cost_micros=0,
        )
        assert SearchPageReceipt.objects.filter(id=committed.search_page_receipt_id).exists()
        transaction.set_rollback(True)


def test_locator_failure_rolls_back_page_and_candidate(monkeypatch) -> None:
    organization, attempt, provider, page, handoffs = _graph(
        "cninfo-canonical-exact-operation-rollback"
    )
    assert len(page.observations) == 1
    assert len(handoffs) == 1

    def fail_locator(**_kwargs):
        raise RuntimeError("injected locator persistence failure")

    monkeypatch.setattr(
        exact_operation,
        "persist_search_result_source_locator",
        fail_locator,
    )
    with pytest.raises(RuntimeError, match="injected locator persistence failure"):
        exact_operation.commit_cninfo_canonical_search_exact_operation_v1(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=page,
            locator_handoffs=handoffs,
            receipt_verifier=provider,
            source_locator_encryption_key=ENCRYPTION_KEY,
            source_locator_ttl=timedelta(hours=1),
            actual_cost_micros=0,
        )

    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.RUNNING
    assert not SearchPageReceipt.objects.filter(search_attempt=attempt).exists()
    assert not SearchCandidateObservation.objects.filter(search_run=attempt.search_run).exists()
    assert not EncryptedSourceLocator.objects.filter(organization=organization).exists()
