from __future__ import annotations

import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID

import pytest
from asgiref.sync import sync_to_async
from django.db import close_old_connections, connection, connections
from django.utils import timezone

from growth_runtime.live_shadow_activities import LiveShadowLedgerActivitiesV1
from growth_runtime.live_shadow_contracts import (
    LiveShadowBeginSearchAttemptRequestV1,
    LiveShadowReserveSearchAttemptRequestV1,
    LiveShadowRoundInputV1,
)
from growth_runtime.live_shadow_postgres_port import (
    DjangoPostgresLiveShadowLedgerPortV1,
    NoSocketConformanceLiveShadowNetworkPortV1,
)
from market_research.models import (
    LiveProviderQuotaWindow,
    SearchAttempt,
    SearchExecutionGrant,
    SearchExecutionGrantStatus,
    SearchProviderAdmission,
)
from market_research.services import (
    MarketResearchConflict,
    MarketResearchScopeError,
    _reserve_production_search_attempt,
    _validated_canonical_production_search_query_id,
    _validated_canonical_production_search_run_key,
    _validated_canonical_search_operation_key,
    _validated_production_search_identifier_pair,
    _validated_tenant_operation_ref,
    begin_production_search_attempt,
    begin_search_attempt_network,
    canonical_production_search_query_id,
    canonical_production_search_run_key,
    canonical_search_operation_key,
    fail_production_search_attempt,
    issue_search_provider_admission,
    reserve_production_search_dispatch,
)
from providers.pii_safety import contains_personal_data_in_identifier
from tests.test_market_research_ledger import (
    HASH_A,
    _binding,
    _organization,
    _start_search,
    _study,
)

pytestmark = pytest.mark.django_db


def _wait_for_dispatch_headroom(*, minimum_seconds: float = 20.0) -> None:
    """Keep wall-clock quota windows from making unrelated tests timing-sensitive."""

    now = timezone.now()
    remaining_seconds = 60.0 - now.second - (now.microsecond / 1_000_000)
    if remaining_seconds < minimum_seconds:
        threading.Event().wait(remaining_seconds + 0.1)


@pytest.mark.parametrize(
    "operation_key",
    [
        "live-search:ffc15ad8-b544-4d34-91fa-0431759279fc:page:1:attempt:1",
        "live-search:1aa8f6f5-0001-4857-8ecf-1b9e09d6f786:page:12:attempt:3",
        "live-search:3e261d2d-8463-45ab-91a4-9b0893107298:page:1:attempt:1",
    ],
)
def test_canonical_search_operation_key_does_not_treat_uuid_digits_as_phone(
    operation_key: str,
) -> None:
    assert _validated_canonical_search_operation_key(operation_key) == operation_key
    assert _validated_tenant_operation_ref(operation_key) == operation_key


def test_identifier_pii_gate_ignores_uuid_components_but_not_adjacent_phone() -> None:
    uuid_with_phone_like_digits = "79e382c5-0020-4273-91dd-b3a42732ea49"

    assert not contains_personal_data_in_identifier(
        f"no-result-successor:{uuid_with_phone_like_digits}:attempt:1"
    )
    assert contains_personal_data_in_identifier(
        f"no-result-successor:{uuid_with_phone_like_digits}:phone:13800138000"
    )


@pytest.mark.parametrize(
    "operation_key",
    [
        "live-search:FFC15AD8-B544-4D34-91FA-0431759279FC:page:1:attempt:1",
        "live-search:ffc15ad8-b544-4d34-91fa-0431759279fc:page:01:attempt:1",
        "live-search:ffc15ad8-b544-4d34-91fa-0431759279fc:page:1:attempt:01",
        "live-search:ffc15ad8-b544-4d34-91fa-0431759279fc:page:0:attempt:1",
        "live-search:ffc15ad8-b544-4d34-91fa-0431759279fc:page:1:attempt:0",
        "buyer@example.com",
        "13800138000",
        "11010519491231002X",
        "微信号:wxbuyer123",
        "https://example.com/contact?phone=13800138000",
    ],
)
def test_canonical_search_operation_key_rejects_noncanonical_and_contact_identifiers(
    operation_key: str,
) -> None:
    with pytest.raises(MarketResearchConflict, match="SEARCH_OPERATION_KEY_INVALID"):
        _validated_canonical_search_operation_key(operation_key)
    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_SHADOW_TENANT_OPERATION_REF_INVALID",
    ):
        _validated_tenant_operation_ref(operation_key)


def test_canonical_production_search_identifiers_exempt_only_their_uuid_segment() -> None:
    study_id = UUID("643c1779-7107-435b-8100-b82e2bccb1a3")
    run_key = canonical_production_search_run_key(study_id=study_id, round_number=1)
    query_id = canonical_production_search_query_id(study_id=study_id, round_number=1)

    assert run_key == f"live-search-run:{study_id}:round:1"
    assert query_id == f"live-search-query:{study_id}:round:1"
    assert (
        _validated_canonical_production_search_run_key(
            run_key,
            expected_study_id=study_id,
            expected_round_number=1,
        )
        == run_key
    )
    assert (
        _validated_canonical_production_search_query_id(
            query_id,
            expected_study_id=study_id,
            expected_round_number=1,
        )
        == query_id
    )
    assert _validated_production_search_identifier_pair(
        run_key=run_key,
        query_id=query_id,
    ) == (run_key, query_id)


@pytest.mark.parametrize(
    ("value", "expected_study_id", "expected_round_number"),
    [
        (
            "live-search-run:643c1779-7107-435b-8100-b82e2bccb1a3:round:1",
            UUID("743c1779-7107-435b-8100-b82e2bccb1a3"),
            1,
        ),
        (
            "live-search-run:643c1779-7107-435b-8100-b82e2bccb1a3:round:1",
            UUID("643c1779-7107-435b-8100-b82e2bccb1a3"),
            2,
        ),
        (
            "live-search-run:643C1779-7107-435B-8100-B82E2BCCB1A3:round:1",
            None,
            None,
        ),
        (
            "live-search-run:643c1779-7107-435b-8100-b82e2bccb1a3:round:01",
            None,
            None,
        ),
        ("live-search-run:13800138000:round:1", None, None),
        ("phone:13800138000", None, None),
    ],
)
def test_canonical_production_run_key_rejects_wrong_lineage_and_noncanonical_values(
    value: str,
    expected_study_id: UUID | None,
    expected_round_number: int | None,
) -> None:
    with pytest.raises(MarketResearchConflict, match="SEARCH_RUN_KEY_INVALID"):
        _validated_canonical_production_search_run_key(
            value,
            expected_study_id=expected_study_id,
            expected_round_number=expected_round_number,
        )


@pytest.mark.parametrize(
    ("run_key", "query_id"),
    [
        (
            "live-search-run:643c1779-7107-435b-8100-b82e2bccb1a3:round:1",
            "query-1",
        ),
        (
            "run-1",
            "live-search-query:643c1779-7107-435b-8100-b82e2bccb1a3:round:1",
        ),
    ],
)
def test_production_run_and_query_prefixes_must_be_an_exact_pair(
    run_key: str,
    query_id: str,
) -> None:
    with pytest.raises(
        MarketResearchConflict,
        match="SEARCH_PRODUCTION_IDENTIFIER_PAIR_INVALID",
    ):
        _validated_production_search_identifier_pair(
            run_key=run_key,
            query_id=query_id,
        )


@pytest.mark.parametrize(
    ("expected_study_id", "expected_round_number"),
    [
        (UUID("743c1779-7107-435b-8100-b82e2bccb1a3"), 1),
        (UUID("643c1779-7107-435b-8100-b82e2bccb1a3"), 2),
    ],
)
def test_canonical_production_query_id_rejects_wrong_loaded_study_lineage(
    expected_study_id: UUID,
    expected_round_number: int,
) -> None:
    with pytest.raises(MarketResearchConflict, match="SEARCH_QUERY_ID_INVALID"):
        _validated_canonical_production_search_query_id(
            "live-search-query:643c1779-7107-435b-8100-b82e2bccb1a3:round:1",
            expected_study_id=expected_study_id,
            expected_round_number=expected_round_number,
        )


def _admission(
    organization,
    binding,
    *,
    request_limit_per_minute: int = 2,
    max_cost_micros_per_request: int = 1_000,
    max_source_fetches: int = 0,
):
    scope_key = "public-read" if max_source_fetches else "search"
    return issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"admission:{organization.slug}:{scope_key}:v1",
        issuer_id="platform-policy-authority-v1",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=request_limit_per_minute,
        cost_limit_micros_per_minute=(max_cost_micros_per_request * request_limit_per_minute),
        max_cost_micros_per_request=max_cost_micros_per_request,
        max_source_fetches=max_source_fetches,
        reservation_ttl_seconds=30,
    )


def test_provider_admission_can_freeze_bounded_public_read_capacity() -> None:
    organization = _organization("public-read-provider-admission")
    binding = _binding(organization)

    admission = _admission(
        organization,
        binding,
        max_source_fetches=3,
    )

    assert admission.operation_scope == "PUBLIC_READ"
    assert admission.max_source_fetches == 3
    assert admission.admission_document["operation_scope"] == "PUBLIC_READ"
    assert admission.admission_document["max_source_fetches"] == 3


def test_provider_admission_rejects_public_read_for_non_fetch_binding() -> None:
    organization = _organization("public-read-non-fetch-binding")
    binding = _binding(organization)
    binding.__class__.objects.filter(id=binding.id).update(supports_fetch=False)
    binding.refresh_from_db()

    with pytest.raises(
        MarketResearchConflict,
        match="SEARCH_PROVIDER_NOT_ADMISSIBLE_READ_ONLY",
    ):
        _admission(
            organization,
            binding,
            max_source_fetches=1,
        )


def _production_graph(slug: str):
    organization = _organization(slug)
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    admission = _admission(organization, binding)
    _wait_for_dispatch_headroom()
    return organization, binding, study, run, admission


def test_admission_ttl_below_dispatch_headroom_has_zero_ledger_allocation() -> None:
    organization = _organization("production-ledger-short-admission")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )

    with pytest.raises(MarketResearchConflict, match="SEARCH_PROVIDER_ADMISSION_LIMIT_INVALID"):
        issue_search_provider_admission(
            organization_id=organization.id,
            provider_binding_id=binding.id,
            admission_key=f"admission:{organization.slug}:too-short:v1",
            issuer_id="platform-policy-authority-v1",
            expires_at=timezone.now() + timedelta(days=1),
            request_limit_per_minute=2,
            cost_limit_micros_per_minute=2_000,
            max_cost_micros_per_request=1_000,
            reservation_ttl_seconds=5,
        )

    study.refresh_from_db()
    assert not SearchProviderAdmission.objects.filter(organization=organization).exists()
    assert not SearchAttempt.objects.filter(search_run=run).exists()
    assert not LiveProviderQuotaWindow.objects.exists()
    assert study.reserved_cost_micros == 0
    assert study.charged_cost_micros == 0


def test_quota_window_without_dispatch_headroom_has_zero_ledger_allocation(
    monkeypatch,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("Atomic dispatch capabilities require PostgreSQL")
    organization, _binding_row, study, run, _admission_row = _production_graph(
        "production-ledger-quota-window-headroom"
    )
    fake_now = timezone.now().replace(second=0, microsecond=0) + timedelta(
        minutes=1,
        seconds=55,
    )
    monkeypatch.setattr("market_research.services._database_now", lambda: fake_now)

    with pytest.raises(MarketResearchConflict, match="SEARCH_RESERVATION_WINDOW_UNAVAILABLE"):
        reserve_production_search_dispatch(
            organization_id=organization.id,
            search_run_id=run.id,
            page_ordinal=1,
            attempt_ordinal=1,
            request_cursor=None,
            ledger_worker_identity="live-shadow-ledger-worker-v1",
        )

    study.refresh_from_db()
    assert not SearchAttempt.objects.filter(search_run=run).exists()
    assert not SearchExecutionGrant.objects.filter(search_attempt__search_run=run).exists()
    assert not LiveProviderQuotaWindow.objects.exclude(
        reserved_request_count=0,
        consumed_request_count=0,
        reserved_cost_micros=0,
        charged_cost_micros=0,
    ).exists()
    assert study.reserved_cost_micros == 0
    assert study.charged_cost_micros == 0


def test_production_search_reserve_succeeds_but_legacy_start_is_disabled() -> None:
    organization, binding, _study_row, run, admission = _production_graph("production-ledger-shape")

    attempt, grant = _reserve_production_search_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
    )

    assert attempt.operation_key == canonical_search_operation_key(
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
    )
    assert attempt.provider_admission_id == admission.id
    assert attempt.reserved_at < attempt.reservation_expires_at
    assert attempt.reservation_expires_at <= admission.expires_at
    assert grant.operation_key == attempt.operation_key
    assert grant.status == SearchExecutionGrantStatus.ISSUED
    assert grant.provider_admission.binding_fingerprint
    assert grant.provider_admission.provider_binding_id == binding.id
    assert grant.provider_admission.max_source_fetches == 0

    with pytest.raises(
        MarketResearchConflict,
        match="LEGACY_PRODUCTION_SEARCH_START_DISABLED_USE_V2",
    ):
        begin_production_search_attempt(
            organization_id=organization.id,
            operation_key=attempt.operation_key,
            network_worker_identity="no-socket-network-worker-v1",
        )


def test_production_search_services_do_not_accept_activity_timestamps_or_keys() -> None:
    reserve_parameters = inspect.signature(reserve_production_search_dispatch).parameters
    begin_parameters = inspect.signature(begin_production_search_attempt).parameters
    fail_parameters = inspect.signature(fail_production_search_attempt).parameters

    assert "operation_key" not in reserve_parameters
    assert "reserved_at" not in reserve_parameters
    assert "quota_window_start" not in reserve_parameters
    assert "ledger_worker_identity" in reserve_parameters
    assert "dispatch_lease_ttl_seconds" in reserve_parameters
    assert "network_started_at" not in begin_parameters
    assert "completed_at" not in fail_parameters


def test_production_ledger_worker_requires_explicit_startup_identity(monkeypatch) -> None:
    monkeypatch.delenv("GROWTH_LIVE_SHADOW_LEDGER_WORKER_IDENTITY", raising=False)
    port = DjangoPostgresLiveShadowLedgerPortV1(
        network_worker_identity="no-socket-network-worker-v1"
    )

    with pytest.raises(RuntimeError, match="identity is missing or mismatched"):
        port.assert_startup_identity()

    activities = LiveShadowLedgerActivitiesV1(port)
    names = {item.__name__ for item in activities.search_only_registered_activities}
    assert len(names) == 7
    assert "reserve_source_fetch_attempt" not in names
    assert "begin_source_fetch_attempt" not in names
    assert "commit_source_fetch_result" not in names
    assert "commit_search_result" not in names


def test_production_search_attempt_is_strictly_tenant_scoped() -> None:
    organization, _binding_row, _study_row, run, _admission_row = _production_graph(
        "production-ledger-scope-own"
    )
    other = _organization("production-ledger-scope-other")
    attempt, _grant = _reserve_production_search_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
    )

    with pytest.raises(MarketResearchScopeError, match="outside LIVE organization scope"):
        begin_search_attempt_network(
            organization_id=other.id,
            search_attempt_id=attempt.id,
            network_started_at=timezone.now(),
        )


@pytest.mark.django_db(transaction=True)
def test_postgres_production_quota_reservation_is_atomic_across_tenants() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("Production quota concurrency is PostgreSQL-only")
    graphs = []
    for suffix in ("a", "b"):
        organization = _organization(f"production-ledger-concurrent-{suffix}")
        binding = _binding(organization)
        now = timezone.now()
        study, scheduled_for = _study(organization, now=now)
        run = _start_search(
            organization=organization,
            binding=binding,
            study=study,
            scheduled_for=scheduled_for,
            now=now,
        )
        _admission(organization, binding, request_limit_per_minute=1)
        graphs.append((organization, run))

    barrier = threading.Barrier(2)

    def reserve(graph):
        organization, run = graph
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            _reserve_production_search_attempt(
                organization_id=organization.id,
                search_run_id=run.id,
                page_ordinal=1,
                attempt_ordinal=1,
                request_cursor=None,
            )
        except MarketResearchConflict as error:
            return "blocked", str(error)
        finally:
            connections["default"].close()
        return "reserved", ""

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reserve, graphs))

    assert sorted(item[0] for item in results) == ["blocked", "reserved"]
    assert any("SEARCH_GLOBAL_REQUEST_QUOTA_EXHAUSTED" in item[1] for item in results)


def _port_fixture():
    organization = _organization("production-ledger-port")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    _admission(organization, binding)
    port = DjangoPostgresLiveShadowLedgerPortV1(
        network_worker_identity="no-socket-network-worker-v1"
    )
    network = NoSocketConformanceLiveShadowNetworkPortV1()
    run_input = LiveShadowRoundInputV1(
        organization_id=str(organization.id),
        team_id=str(study.runtime_binding.team_id),
        runtime_binding_id=str(study.runtime_binding_id),
        supervisor_workflow_id=f"live-shadow-supervisor:{study.id}",
        study_ref=str(study.id),
        round_ordinal=1,
        scheduled_at=scheduled_for,
        activation_epoch=study.runtime_activation_epoch,
        binding_generation=study.runtime_generation,
        domain_revision=1,
        mandate_ref=str(study.mandate_id),
        mandate_version=study.mandate_version,
        mandate_hash=HASH_A,
        product_snapshot_ref=str(study.product_snapshot_id),
        catalog_snapshot_id=str(study.product_snapshot.catalog_snapshot_id),
        catalog_snapshot_version=study.product_snapshot.catalog_snapshot_version,
        catalog_snapshot_hash=study.product_snapshot_hash,
        hypothesis_ref=str(study.product_market_hypothesis_id),
        hypothesis_hash=study.product_market_hypothesis_hash,
        provider_registry_hash=study.provider_registry_snapshot_hash,
        source_policy_set_hash=study.source_policy_set_hash,
        source_fetch_policy_set_hash=None,
        network_policy_hash=study.network_policy_hash,
        request_hard_limit=1,
        cost_limit_microunits=study.budget_limit_micros,
        max_source_fetches=0,
    )
    return organization, port, network, run_input


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_postgres_no_socket_port_reserves_but_begin_is_disabled() -> None:
    _wait_for_dispatch_headroom()
    organization, port, _network, run_input = await sync_to_async(
        _port_fixture,
        thread_sensitive=True,
    )()
    plan = await port.plan_round(run_input)
    attempt = await port.reserve_search_attempt(
        LiveShadowReserveSearchAttemptRequestV1(
            organization_id=run_input.organization_id,
            study_ref=run_input.study_ref,
            round_ordinal=1,
            search_intent=plan.search_intent,
            attempt_ordinal=1,
        )
    )
    with pytest.raises(
        MarketResearchConflict,
        match="LEGACY_PRODUCTION_SEARCH_START_DISABLED_USE_V2",
    ):
        await port.begin_search_attempt(
            LiveShadowBeginSearchAttemptRequestV1(
                organization_id=run_input.organization_id,
                study_ref=run_input.study_ref,
                round_ordinal=1,
                search_attempt=attempt,
            )
        )
    admission_count = await sync_to_async(
        lambda: SearchProviderAdmission.objects.filter(organization=organization).count(),
        thread_sensitive=True,
    )()
    assert admission_count == 1
    await sync_to_async(connections.close_all, thread_sensitive=True)()
