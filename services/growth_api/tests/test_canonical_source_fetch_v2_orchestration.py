from __future__ import annotations

import base64
import inspect
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

import market_research.canonical_source_fetch_v2_orchestration as orchestration
from market_research.cninfo_canonical_exact_operation import (
    commit_cninfo_canonical_search_exact_operation_v1,
)
from market_research.models import (
    CanonicalSourceFetchV2AuthorityPin,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    SourceLocatorRedemptionGrant,
)
from market_research.source_locator_services import revoke_source_locator
from providers.pii_safety import contains_personal_data_in_identifier
from tests.test_canonical_source_fetch_v2 import FETCH_RECEIPT_KEY
from tests.test_cninfo_canonical_exact_operation import (
    ENCRYPTION_KEY,
    LOCATOR_HMAC_KEY,
    LOOKUP_KEY,
    SEARCH_RECEIPT_KEY,
    _graph,
)
from tests.test_live_shadow_production_ledger import _admission
from tests.test_official_public_document_provider import _pdf

pytestmark = pytest.mark.django_db(transaction=True)

ADMISSION_KEY = "source-fetch-admission-key-that-is-distinct-v1"


def _environment(tmp_path) -> dict[str, str]:
    return {
        "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY": LOOKUP_KEY.decode(),
        "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY": LOCATOR_HMAC_KEY.decode(),
        "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY": SEARCH_RECEIPT_KEY.decode(),
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64": base64.b64encode(ENCRYPTION_KEY).decode(),
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_ID": "source-locator-key",
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_VERSION": "v1",
        "GROWTH_LIVE_SOURCE_LOCATOR_ROTATION_EPOCH": "1",
        "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY": (FETCH_RECEIPT_KEY.decode()),
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY": ADMISSION_KEY,
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_REF": ("canonical-source-fetch-authority"),
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_ID": "source-fetch-admission-key",
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_VERSION": "v1",
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_REVOCATION_EPOCH": "1",
        "GROWTH_LIVE_SOURCE_FETCH_TRANSFER_ROOT": str(tmp_path / "transfer-v2"),
    }


def _search_graph(slug: str, *, controlled_private_page: bool = True):
    organization, search_attempt, search_provider, page, handoffs = _graph(
        slug,
        exact_two_rounds=True,
        controlled_private_page=controlled_private_page,
    )
    committed = commit_cninfo_canonical_search_exact_operation_v1(
        organization_id=organization.id,
        search_attempt_id=search_attempt.id,
        result_page=page,
        locator_handoffs=handoffs,
        receipt_verifier=search_provider,
        source_locator_encryption_key=ENCRYPTION_KEY,
        source_locator_ttl=timedelta(hours=1),
        actual_cost_micros=0,
    )
    candidate = SearchCandidateObservation.objects.get(
        id=committed.candidate_commits[0].candidate_observation_id
    )
    _admission(
        organization,
        candidate.search_run.provider_binding,
        request_limit_per_minute=10,
        max_cost_micros_per_request=0,
        max_source_fetches=5,
    )
    return organization, candidate


def test_admission_ref_digest_cannot_form_phone_like_identifier() -> None:
    phone_like_digest = "13800138000" * 5 + "012345678"

    encoded = orchestration._pii_safe_opaque_digest(f"sha256:{phone_like_digest}")
    admission_ref = f"cninfo-source-fetch-admission:{encoded}"

    assert len(encoded) == 64
    assert encoded.isalpha()
    assert set(encoded) <= set("abcdefghijklmnop")
    assert not contains_personal_data_in_identifier(admission_ref)


def test_exact_two_round_study_without_document_authority_blocks_before_fetch_side_effects(
    tmp_path,
) -> None:
    organization, candidate = _search_graph(
        "source-fetch-missing-document-authority",
        controlled_private_page=False,
    )
    environment = _environment(tmp_path)
    transfer_root = tmp_path / "transfer-v2"
    before = (
        SourceFetchAttempt.objects.count(),
        CanonicalSourceFetchV2AuthorityPin.objects.count(),
        SourceLocatorRedemptionGrant.objects.count(),
        SourceEvidenceSnapshot.objects.count(),
    )

    with pytest.raises(
        orchestration.CanonicalSourceFetchV2OrchestrationConflict,
        match="SOURCE_FETCH_V2_MANDATE_AUTHORITY_INVALID",
    ):
        orchestration._preflight_canonical_source_fetch_v2_with_dependencies_v1(
            organization_id=organization.id,
            search_run_id=candidate.search_run_id,
            candidate_observation_id=candidate.id,
            environment=environment,
            transport=httpx.MockTransport(
                lambda _request: pytest.fail("blocked preflight performed network I/O")
            ),
        )

    assert not transfer_root.exists()
    assert before == (
        SourceFetchAttempt.objects.count(),
        CanonicalSourceFetchV2AuthorityPin.objects.count(),
        SourceLocatorRedemptionGrant.objects.count(),
        SourceEvidenceSnapshot.objects.count(),
    )


def test_ref_only_source_fetch_preflight_execute_and_expired_authority_replay(
    tmp_path,
    monkeypatch,
) -> None:
    organization, candidate = _search_graph("source-fetch-orchestration-success")
    environment = _environment(tmp_path)
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        running = SourceFetchAttempt.objects.get(
            candidate_observation=candidate,
            status=SearchAttemptStatus.RUNNING,
        )
        assert running.network_started_at is not None
        requests.append(str(request.url))
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=_pdf("主要客户 恒立液压，并向其供应粉末冶金零件"),
        )

    transport = httpx.MockTransport(handler)
    transfer_root = tmp_path / "transfer-v2"
    before = (
        SourceFetchAttempt.objects.count(),
        CanonicalSourceFetchV2AuthorityPin.objects.count(),
        SourceLocatorRedemptionGrant.objects.count(),
        SourceEvidenceSnapshot.objects.count(),
    )
    preview = orchestration._preflight_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization.id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        environment=environment,
        transport=transport,
    )
    assert preview.state == "READY"
    assert preview.source_fetch_attempt_id is None
    assert preview.network_request_count == 0
    assert preview.database_write_count == 0
    assert not transfer_root.exists()
    assert requests == []
    assert before == (
        SourceFetchAttempt.objects.count(),
        CanonicalSourceFetchV2AuthorityPin.objects.count(),
        SourceLocatorRedemptionGrant.objects.count(),
        SourceEvidenceSnapshot.objects.count(),
    )

    first = orchestration._run_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization.id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        environment=environment,
        transport=transport,
    )
    assert first.state == "COMMITTED"
    assert first.provider_call_count == first.network_request_count == 1
    assert len(requests) == 1
    assert transfer_root.is_dir()

    attempt = SourceFetchAttempt.objects.get(id=first.source_fetch_attempt_id)
    revoke_source_locator(
        organization_id=organization.id,
        locator_ref=attempt.source_locator_capability_ref,
        reason_code="SOURCE_AUTHORITY_REVOKED_AFTER_COMMIT",
    )
    future = candidate.search_run.study.expires_at + timedelta(days=1)
    monkeypatch.setattr(orchestration, "_database_now", lambda: future)
    repeated = orchestration._run_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization.id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        environment={},
        transport=httpx.MockTransport(
            lambda _request: pytest.fail("committed replay performed network I/O")
        ),
    )
    replay_preview = orchestration._preflight_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization.id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        environment={},
    )
    assert repeated.state == "ALREADY_COMMITTED"
    assert repeated.provider_call_count == repeated.network_request_count == 0
    assert repeated.source_evidence_snapshot_id == first.source_evidence_snapshot_id
    assert replay_preview.state == "ALREADY_COMMITTED"
    assert replay_preview.authority_pin_id == first.authority_pin_id
    assert replay_preview.source_evidence_snapshot_id == first.source_evidence_snapshot_id
    assert replay_preview.locator_key_id is None
    assert len(requests) == 1


def test_source_fetch_response_loss_reports_current_call_and_replay_is_zero(
    tmp_path,
    monkeypatch,
) -> None:
    organization, candidate = _search_graph("source-fetch-response-loss")
    environment = _environment(tmp_path)
    requests: list[str] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        requests.append("GET")
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=_pdf("主要客户 恒立液压"),
        )

    original_commit = orchestration.commit_source_fetch_receipt_v2

    def commit_then_lose_response(**kwargs):
        original_commit(**kwargs)
        raise RuntimeError("simulated response loss")

    monkeypatch.setattr(
        orchestration,
        "commit_source_fetch_receipt_v2",
        commit_then_lose_response,
    )
    recovered = orchestration._run_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization.id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        environment=environment,
        transport=httpx.MockTransport(handler),
    )
    assert recovered.state == "ALREADY_COMMITTED"
    assert recovered.provider_call_count == recovered.network_request_count == 1
    assert requests == ["GET"]

    replay = orchestration._run_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization.id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        environment={},
    )
    assert replay.provider_call_count == replay.network_request_count == 0
    assert requests == ["GET"]


def test_source_fetch_public_api_and_command_reject_operator_locator_or_url() -> None:
    expected_parameters = {
        "organization_id",
        "search_run_id",
        "candidate_observation_id",
    }
    for public_entrypoint in (
        orchestration.preflight_canonical_source_fetch_v2,
        orchestration.run_canonical_source_fetch_v2,
    ):
        signature = inspect.signature(public_entrypoint)
        assert set(signature.parameters) == expected_parameters
        for forbidden in (
            "environment",
            "transport",
            "source_ref",
            "source_locator_ref",
            "source_uri",
            "url",
        ):
            assert forbidden not in signature.parameters
    with pytest.raises((CommandError, TypeError)):
        call_command(
            "run_canonical_source_fetch_v2",
            organization_id="00000000-0000-0000-0000-000000000001",
            search_run_id="00000000-0000-0000-0000-000000000002",
            candidate_observation_id="00000000-0000-0000-0000-000000000003",
            source_locator_ref="forbidden",
            check_only=True,
        )


def test_reserved_preflight_rejects_persisted_registry_drift_without_network(
    tmp_path,
    monkeypatch,
) -> None:
    organization, candidate = _search_graph("source-fetch-reserved-drift")
    environment = _environment(tmp_path)

    def stop_after_reservation(**_kwargs):
        raise RuntimeError("stop before BEGIN")

    monkeypatch.setattr(
        orchestration,
        "begin_canonical_source_fetch_v2",
        stop_after_reservation,
    )
    with pytest.raises(
        orchestration.CanonicalSourceFetchV2OrchestrationConflict,
        match="SOURCE_FETCH_V2_EXECUTION_FAILED_CLOSED",
    ):
        orchestration._run_canonical_source_fetch_v2_with_dependencies_v1(
            organization_id=organization.id,
            search_run_id=candidate.search_run_id,
            candidate_observation_id=candidate.id,
            environment=environment,
            transport=httpx.MockTransport(
                lambda _request: pytest.fail("BEGIN failure reached network")
            ),
        )
    attempt = SourceFetchAttempt.objects.get(candidate_observation=candidate)
    assert attempt.status == SearchAttemptStatus.RESERVED
    pin = CanonicalSourceFetchV2AuthorityPin.objects.get(source_fetch_attempt=attempt)

    class DriftedRegistry:
        def snapshot(self):
            snapshot = pin.registry_snapshot_document.copy()
            snapshot["network_policy_hash"] = "sha256:" + "0" * 64

            class Snapshot:
                def model_dump(self, *, mode):
                    assert mode == "json"
                    return snapshot

            return Snapshot()

    @contextmanager
    def drifted_registry(**kwargs):
        with original_loaded_context(**kwargs) as loaded:
            original_registry = orchestration._registry
            monkeypatch.setattr(
                orchestration,
                "_registry",
                lambda **_registry_kwargs: DriftedRegistry(),
            )
            try:
                yield loaded
            finally:
                monkeypatch.setattr(orchestration, "_registry", original_registry)

    original_loaded_context = orchestration._loaded_context
    monkeypatch.setattr(orchestration, "_loaded_context", drifted_registry)
    with pytest.raises(
        orchestration.CanonicalSourceFetchV2OrchestrationConflict,
        match="SOURCE_FETCH_V2_PERSISTED_AUTHORITY_INVALID",
    ):
        orchestration._preflight_canonical_source_fetch_v2_with_dependencies_v1(
            organization_id=organization.id,
            search_run_id=candidate.search_run_id,
            candidate_observation_id=candidate.id,
            environment=environment,
            transport=httpx.MockTransport(
                lambda _request: pytest.fail("drift preflight performed network I/O")
            ),
        )
    monkeypatch.setattr(orchestration, "_loaded_context", original_loaded_context)
    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.RESERVED


def test_source_fetch_phase_transactions_set_tenant_context_for_non_bypass_role(
    tmp_path,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL RLS execution proof")

    organization, candidate = _search_graph("source-fetch-non-bypass-tenant")
    environment = _environment(tmp_path)
    requests: list[str] = []
    role_name = f"showra_exact_source_probe_{uuid4().hex[:12]}"
    quoted_role = connection.ops.quote_name(role_name)
    policy_name = f"source_fetch_probe_{uuid4().hex[:12]}"
    quoted_policy = connection.ops.quote_name(policy_name)
    scoped_tables: list[str] = []

    with connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {quoted_role} NOLOGIN NOBYPASSRLS NOSUPERUSER")
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {quoted_role}")
        cursor.execute(
            f"GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO {quoted_role}"
        )
        cursor.execute(
            f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {quoted_role}"
        )
        cursor.execute(f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO {quoted_role}")
        cursor.execute(
            "SELECT class.relname "
            "FROM pg_class AS class "
            "JOIN pg_namespace AS namespace ON namespace.oid = class.relnamespace "
            "JOIN pg_attribute AS attribute ON attribute.attrelid = class.oid "
            "WHERE namespace.nspname = 'public' "
            "AND class.relrowsecurity "
            "AND attribute.attname = 'organization_id' "
            "AND NOT attribute.attisdropped"
        )
        scoped_tables = [row[0] for row in cursor.fetchall()]
        for table_name in scoped_tables:
            quoted_table = connection.ops.quote_name(table_name)
            cursor.execute(
                f"CREATE POLICY {quoted_policy} ON public.{quoted_table} "
                f"AS PERMISSIVE FOR ALL TO {quoted_role} "
                "USING (organization_id = CASE "
                "WHEN current_setting('showra.organization_id', true) ~ "
                "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' "
                "THEN current_setting('showra.organization_id', true)::uuid "
                "ELSE NULL::uuid END) "
                "WITH CHECK (organization_id = CASE "
                "WHEN current_setting('showra.organization_id', true) ~ "
                "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' "
                "THEN current_setting('showra.organization_id', true)::uuid "
                "ELSE NULL::uuid END)"
            )
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SET SESSION AUTHORIZATION {quoted_role}")
            cursor.execute("RESET showra.organization_id")
            cursor.execute(
                "SELECT count(*) FROM market_research_searchcandidateobservation WHERE id = %s",
                [candidate.id],
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, false)",
                [str(uuid4())],
            )
            cursor.execute(
                "SELECT count(*) FROM market_research_searchcandidateobservation WHERE id = %s",
                [candidate.id],
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute("RESET showra.organization_id")

        preview = orchestration._preflight_canonical_source_fetch_v2_with_dependencies_v1(
            organization_id=organization.id,
            search_run_id=candidate.search_run_id,
            candidate_observation_id=candidate.id,
            environment=environment,
            transport=httpx.MockTransport(
                lambda _request: pytest.fail("preflight performed network I/O")
            ),
        )
        assert preview.state == "READY"

        def handler(_request: httpx.Request) -> httpx.Response:
            requests.append("GET")
            return httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=_pdf("主要客户 江苏恒立液压股份有限公司"),
            )

        committed = orchestration._run_canonical_source_fetch_v2_with_dependencies_v1(
            organization_id=organization.id,
            search_run_id=candidate.search_run_id,
            candidate_observation_id=candidate.id,
            environment=environment,
            transport=httpx.MockTransport(handler),
        )
        assert committed.state == "COMMITTED"
        assert committed.provider_call_count == committed.network_request_count == 1
        assert requests == ["GET"]
    finally:
        connection.rollback()
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute("RESET showra.organization_id")
            for table_name in scoped_tables:
                quoted_table = connection.ops.quote_name(table_name)
                cursor.execute(f"DROP POLICY IF EXISTS {quoted_policy} ON public.{quoted_table}")
            cursor.execute(f"DROP OWNED BY {quoted_role}")
            cursor.execute(f"DROP ROLE {quoted_role}")
