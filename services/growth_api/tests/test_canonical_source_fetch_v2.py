from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.utils import timezone

import market_research.canonical_source_fetch_v2 as source_fetch_v2
from growth_runtime.live_shadow_encrypted_transfer import ImmutableEncryptedTransferStoreV1
from market_research.cninfo_canonical_exact_operation import (
    commit_cninfo_canonical_search_exact_operation_v1,
)
from market_research.models import (
    CanonicalSourceFetchV2AuthorityPin,
    EncryptedSourceLocator,
    EvidenceLevel,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchPageReceipt,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    SourceLocatorRedemptionGrant,
)
from market_research.services import _database_now
from providers.contracts import ExecutionMode, canonical_sha256
from providers.live_source_fetch_contracts import SourceFetchRoutePolicyV2, SourcePolicyState
from providers.official_public_document import OfficialPublicDocumentProvider
from providers.registry import (
    ProviderRegistry,
    RegistryPurpose,
    SourceFetchAdmissionRecordV1,
    SourceFetchAdmissionVerifierV1,
)
from tests.test_cninfo_canonical_exact_operation import (
    ENCRYPTION_KEY,
    _graph,
)
from tests.test_live_shadow_production_ledger import _admission
from tests.test_official_public_document_provider import _pdf

pytestmark = pytest.mark.django_db(transaction=True)

NETWORK_AUDIENCE = "cninfo-source-fetch-network-v2"
FETCH_RECEIPT_KEY = b"cninfo-source-fetch-v2-receipt-key"
ADMISSION_KEY = b"cninfo-source-fetch-v2-admission-key"


def _signed_admission(provider, *, now) -> SourceFetchAdmissionRecordV1:
    config = provider.capabilities()
    projection = {
        "schema_version": "source-fetch-admission-v1",
        "admission_ref": "cninfo-source-fetch-v2-admission",
        "issuer_ref": "canonical-source-authority",
        "issuer_key_id": "canonical-source-authority-key",
        "issuer_key_version": "v1",
        "decision": "ALLOW_READ_ONLY",
        "purpose": "LIVE_SHADOW_READ_ONLY",
        "provider_id": config.provider_id,
        "provider_version": config.provider_version,
        "origin_source_id": config.origin_source_id,
        "provider_config_hash": config.config_hash,
        "source_policy_hash": config.source_policy_hash,
        "network_policy_hash": config.network_policy_hash,
        "issued_at": now - timedelta(minutes=1),
        "admitted_at": now - timedelta(seconds=30),
        "expires_at": now + timedelta(hours=1),
        "revocation_epoch": 1,
    }
    payload_hash = canonical_sha256(projection)
    return SourceFetchAdmissionRecordV1(
        **projection,
        payload_hash=payload_hash,
        admission_hmac=(
            "hmac-sha256:"
            + hmac.new(
                ADMISSION_KEY,
                b"showra-source-fetch-admission-v1\0" + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        ),
    )


def _v2_graph(
    slug: str,
    tmp_path,
    *,
    pdf_text: str = "Public corporate motor disclosure",
    exact_two_rounds: bool = False,
    controlled_private_page: bool = False,
):
    organization, search_attempt, search_provider, page, handoffs = _graph(
        slug,
        exact_two_rounds=exact_two_rounds,
        controlled_private_page=controlled_private_page,
    )
    committed_search = commit_cninfo_canonical_search_exact_operation_v1(
        organization_id=organization.id,
        search_attempt_id=search_attempt.id,
        result_page=page,
        locator_handoffs=handoffs,
        receipt_verifier=search_provider,
        source_locator_encryption_key=ENCRYPTION_KEY,
        source_locator_ttl=timedelta(hours=1),
        actual_cost_micros=0,
    )
    assert len(committed_search.candidate_commits) == 1
    candidate_commit = committed_search.candidate_commits[0]
    candidate = SearchCandidateObservation.objects.get(id=candidate_commit.candidate_observation_id)
    run = candidate.search_run
    binding = run.provider_binding
    if exact_two_rounds:
        _admission(
            organization,
            binding,
            request_limit_per_minute=10,
            max_cost_micros_per_request=0,
        )
    _admission(
        organization,
        binding,
        request_limit_per_minute=(10 if exact_two_rounds else 2),
        max_cost_micros_per_request=(0 if exact_two_rounds else 1_000),
        max_source_fetches=5,
    )

    provider_clock: dict[str, object] = {"captured_at": timezone.now()}
    network_observations: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempt = SourceFetchAttempt.objects.get(id=provider_clock["source_fetch_attempt_id"])
        grant = SourceLocatorRedemptionGrant.objects.get(source_fetch_attempt=attempt)
        assert attempt.status == SearchAttemptStatus.RUNNING
        assert attempt.network_started_at is not None
        assert grant.terminal_reason == "REDEEMED"
        assert request.method == "GET"
        assert request.url.host == "static.cninfo.com.cn"
        network_observations.append(str(request.url))
        # The Provider captures after the response body is read.  Advance the
        # deterministic test clock after the durable locator redemption so the
        # signed capture timestamp preserves the real operation order.
        provider_clock["captured_at"] = _database_now()
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=_pdf(pdf_text),
        )

    fetch_provider = OfficialPublicDocumentProvider(
        provider_id=binding.provider_id,
        provider_version=binding.provider_version,
        origin_source_id=binding.source_id,
        terms_uri=binding.source_policy_document["terms_uri"],
        terms_content_hash=binding.source_policy_document["terms_content_hash"],
        source_policy_version=binding.source_policy_version,
        source_policy_hash=binding.source_policy_hash,
        network_policy_version="cninfo-network-policy-v1",
        network_policy_hash=binding.network_policy_hash,
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=(
            SourceFetchRoutePolicyV2(
                host="static.cninfo.com.cn",
                allowed_path_prefixes=("/finalpage/",),
                allowed_query_keys=(),
            ),
        ),
        receipt_hmac_key=FETCH_RECEIPT_KEY,
        receipt_key_id=binding.response_receipt_key_id,
        receipt_key_version=binding.response_receipt_key_version,
        transport=httpx.MockTransport(handler),
        now=lambda: provider_clock["captured_at"],
    )
    now = timezone.now()
    verifier = SourceFetchAdmissionVerifierV1(
        trusted_issuer_keys={
            (
                "canonical-source-authority",
                "canonical-source-authority-key",
                "v1",
            ): ADMISSION_KEY
        },
        revocation_epochs={"canonical-source-authority": 1},
        clock=lambda: now,
    )
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=binding.network_policy_hash,
        source_fetch_admission_verifier=verifier,
    )
    registry.register_live_search(search_provider)
    source_fetch_admission = _signed_admission(fetch_provider, now=now)
    registry.register_live_source_fetch_v2(
        fetch_provider,
        admission=source_fetch_admission,
    )
    registry_snapshot = registry.seal()
    pinned_provider = registry.live_source_fetch_v2(binding.provider_id)
    claim = source_fetch_v2.reserve_canonical_source_fetch_v2(
        organization_id=organization.id,
        search_run_id=run.id,
        candidate_observation_id=candidate.id,
        fetch_provider_binding_id=binding.id,
        source_fetch_intent_ref=f"cninfo-source-fetch:{candidate.id}",
        attempt_ordinal=1,
        source_ref=candidate_commit.source_ref,
        source_locator_ref=candidate_commit.source_locator_ref,
        source_locator_hash=candidate_commit.source_locator_hash,
        network_audience=NETWORK_AUDIENCE,
        redemption_ttl=timedelta(seconds=20),
        provider_registry=registry,
        source_fetch_admission=source_fetch_admission,
    )
    source_fetch_v2.begin_canonical_source_fetch_v2(
        organization_id=organization.id,
        claim=claim,
    )
    provider_clock["source_fetch_attempt_id"] = claim.source_fetch_attempt_id
    provider_clock["captured_at"] = _database_now()
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "source-fetch-v2-transfer")
    return {
        "organization": organization,
        "candidate": candidate,
        "binding": binding,
        "claim": claim,
        "provider": pinned_provider,
        "registry": registry,
        "raw_provider": fetch_provider,
        "search_provider": search_provider,
        "registry_snapshot": registry_snapshot,
        "store": store,
        "network_observations": network_observations,
        "exact_uri": handoffs[0].exact_source_uri,
    }


def _execute(graph):
    return source_fetch_v2.execute_preclaimed_source_fetch_v2(
        organization_id=graph["organization"].id,
        claim=graph["claim"],
        network_audience=NETWORK_AUDIENCE,
        source_locator_encryption_key=ENCRYPTION_KEY,
        provider_registry=graph["registry"],
        transfer_store=graph["store"],
    )


def _commit(graph, staged):
    return source_fetch_v2.commit_source_fetch_receipt_v2(
        organization_id=graph["organization"].id,
        source_fetch_attempt_id=graph["claim"].source_fetch_attempt_id,
        staged_result=staged.commit_descriptor(),
        transfer_store=graph["store"],
        receipt_verifier=graph["provider"],
        source_locator_encryption_key=ENCRYPTION_KEY,
        actual_cost_micros=0,
    )


def test_v2_exact_operation_preclaims_redeems_commits_origin_and_recovers_response_loss(
    tmp_path,
) -> None:
    graph = _v2_graph("canonical-source-fetch-v2-success", tmp_path)
    staged = _execute(graph)
    first = _commit(graph, staged)
    repeated = _commit(graph, staged)

    attempt = SourceFetchAttempt.objects.get(id=graph["claim"].source_fetch_attempt_id)
    assert attempt.status == SearchAttemptStatus.SUCCEEDED
    assert repeated.id == first.id
    assert SourceEvidenceSnapshot.objects.filter(source_fetch_attempt=attempt).count() == 1
    assert first.evidence_level == EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
    assert first.source_uri == "https://static.cninfo.com.cn/"
    assert first.source_document["source_uri"] == "https://static.cninfo.com.cn/"
    assert first.snapshot_document["source_uri"] == "https://static.cninfo.com.cn/"
    assert first.text_span_documents
    assert first.snapshot_document["text_spans"] == first.text_span_documents
    assert first.snapshot_document["text_span_set_hash"] == first.text_span_set_hash
    assert first.text_span_set_hash == canonical_sha256(
        {
            "schema_version": "showra.source-evidence-text-spans.v1",
            "text_spans": first.text_span_documents,
        }
    )
    for span in first.text_span_documents:
        assert set(span) == {
            "span_ref",
            "page_status",
            "page_number",
            "start_char_offset",
            "end_char_offset",
            "text_hash",
        }
        projection = first.sanitized_content[span["start_char_offset"] : span["end_char_offset"]]
        assert span["text_hash"] == ("sha256:" + hashlib.sha256(projection.encode()).hexdigest())
    first.full_clean()
    assert graph["network_observations"] == [graph["exact_uri"]]
    assert graph["registry_snapshot"].source_fetch_policy_set_hash is not None
    assert graph["registry_snapshot"].source_fetch_admission_set_hash is not None
    authority_pin = CanonicalSourceFetchV2AuthorityPin.objects.get(source_fetch_attempt=attempt)
    assert authority_pin.registry_snapshot_hash == (graph["registry_snapshot"].content_hash)
    assert authority_pin.authority_pin_hash == graph["claim"].authority_pin_hash

    exact_uri = graph["exact_uri"]
    public_rows = (
        list(SearchPageReceipt.objects.filter(organization=graph["organization"]))
        + list(SearchCandidateObservation.objects.filter(organization=graph["organization"]))
        + [attempt, first]
        + [authority_pin]
        + list(SourceLocatorRedemptionGrant.objects.filter(organization=graph["organization"]))
    )
    public_projection = json.dumps(
        [row.__dict__ for row in public_rows],
        ensure_ascii=False,
        default=repr,
        sort_keys=True,
    )
    locator = EncryptedSourceLocator.objects.get(
        organization=graph["organization"],
        candidate_observation=graph["candidate"],
    )
    assert exact_uri not in public_projection
    assert exact_uri.encode() not in bytes(locator.ciphertext)
    assert exact_uri not in repr(locator.__dict__)


def test_v2_span_migration_state_accepts_canonical_hash() -> None:
    state = MigrationLoader(connection).project_state(
        ("market_research", "0030_source_evidence_text_spans_v1")
    )
    historical_snapshot = state.apps.get_model("market_research", "SourceEvidenceSnapshot")
    field = historical_snapshot._meta.get_field("text_span_set_hash")

    field.run_validators("sha256:" + "a" * 64)
    with pytest.raises(ValidationError):
        field.run_validators("sha256:" + "a" * 63)


def test_v2_postgres_span_guard_rejects_hash_consistent_invalid_offsets(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger coverage")
    graph = _v2_graph("canonical-source-fetch-v2-span-pg-guard", tmp_path)
    first = _commit(graph, _execute(graph))
    duplicate_spans = [*first.text_span_documents, *first.text_span_documents]
    duplicate_set_hash = canonical_sha256(
        {
            "schema_version": "showra.source-evidence-text-spans.v1",
            "text_spans": duplicate_spans,
        }
    )
    tampered_source_ref = f"tampered:{first.id}"
    tampered_document = {
        **first.snapshot_document,
        "fetch_receipt_verified": False,
        "source_ref": tampered_source_ref,
        "text_spans": duplicate_spans,
        "text_span_set_hash": duplicate_set_hash,
    }

    with pytest.raises(DatabaseError), transaction.atomic():
        SourceEvidenceSnapshot.objects.create(
            organization=first.organization,
            execution_mode=first.execution_mode,
            simulation=first.simulation,
            correlation_id=first.correlation_id,
            candidate_observation=first.candidate_observation,
            source_fetch_attempt=None,
            source_ref=tampered_source_ref,
            source_ref_document_hash=first.source_ref_document_hash,
            source_id=first.source_id,
            document_id=first.document_id,
            source_uri=first.source_uri,
            source_policy_version=first.source_policy_version,
            source_policy_hash=first.source_policy_hash,
            authorization_basis=first.authorization_basis,
            access_method=first.access_method,
            published_at=first.published_at,
            expires_at=first.expires_at,
            captured_at=first.captured_at,
            media_type=first.media_type,
            evidence_level=first.evidence_level,
            source_content_hash=first.source_content_hash,
            sanitized_content=first.sanitized_content,
            sanitized_content_hash=first.sanitized_content_hash,
            text_span_documents=duplicate_spans,
            text_span_set_hash=duplicate_set_hash,
            snapshot_hash=canonical_sha256(tampered_document),
            snapshot_document=tampered_document,
            source_document=first.source_document,
            source_document_hash=first.source_document_hash,
            personal_data_present=False,
            fetch_receipt_verified=False,
            removed_contact_count=first.removed_contact_count,
        )


def test_v2_hash_failure_and_sink_rollback_leave_attempt_running(tmp_path, monkeypatch) -> None:
    graph = _v2_graph("canonical-source-fetch-v2-rollback", tmp_path)
    tampered_claim = replace(
        graph["claim"],
        authority_pin_hash="sha256:" + "0" * 64,
    )
    with pytest.raises(
        source_fetch_v2.CanonicalSourceFetchV2Conflict,
        match="SOURCE_FETCH_V2_AUTHORITY_PIN_MISMATCH",
    ):
        source_fetch_v2.execute_preclaimed_source_fetch_v2(
            organization_id=graph["organization"].id,
            claim=tampered_claim,
            network_audience=NETWORK_AUDIENCE,
            source_locator_encryption_key=ENCRYPTION_KEY,
            provider_registry=graph["registry"],
            transfer_store=graph["store"],
        )
    grant = SourceLocatorRedemptionGrant.objects.get(
        source_fetch_attempt_id=graph["claim"].source_fetch_attempt_id
    )
    assert grant.terminal_reason == ""
    staged = _execute(graph)
    tampered = staged.commit_descriptor()
    tampered["staged_result_hash"] = "sha256:" + "0" * 64

    with pytest.raises(
        source_fetch_v2.CanonicalSourceFetchV2Conflict,
        match="SOURCE_FETCH_V2_STAGED_BLOB_READ_FAILED",
    ):
        source_fetch_v2.commit_source_fetch_receipt_v2(
            organization_id=graph["organization"].id,
            source_fetch_attempt_id=graph["claim"].source_fetch_attempt_id,
            staged_result=tampered,
            transfer_store=graph["store"],
            receipt_verifier=graph["provider"],
            source_locator_encryption_key=ENCRYPTION_KEY,
            actual_cost_micros=0,
        )
    attempt = SourceFetchAttempt.objects.get(id=graph["claim"].source_fetch_attempt_id)
    assert attempt.status == SearchAttemptStatus.RUNNING
    assert not SourceEvidenceSnapshot.objects.filter(source_fetch_attempt=attempt).exists()

    original_clean_save = source_fetch_v2._clean_save

    def fail_evidence(instance):
        if isinstance(instance, SourceEvidenceSnapshot):
            raise RuntimeError("injected V2 canonical sink failure")
        return original_clean_save(instance)

    monkeypatch.setattr(source_fetch_v2, "_clean_save", fail_evidence)
    with pytest.raises(RuntimeError, match="injected V2 canonical sink failure"):
        _commit(graph, staged)

    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.RUNNING
    assert attempt.staged_result_ref == ""
    assert not SourceEvidenceSnapshot.objects.filter(source_fetch_attempt=attempt).exists()
