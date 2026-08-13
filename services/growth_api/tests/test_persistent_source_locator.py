from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module
from inspect import getsource
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, connections, transaction
from django.utils import timezone

from market_research.models import (
    EncryptedSourceLocator,
    SearchCandidateObservation,
    SourceLocatorRedemptionGrant,
)
from market_research.services import (
    _reserve_production_source_fetch_attempt,
    begin_source_fetch_attempt_network,
)
from market_research.source_locator_services import (
    PersistentSourceLocatorError,
    issue_source_fetch_locator_redemption,
    persist_search_result_source_locator,
    redeem_source_fetch_locator,
    revoke_source_locator,
)
from tests.test_source_fetch_ledger import SOURCE_REF, _fetch_graph

pytestmark = pytest.mark.django_db(transaction=True)

KEY = bytes(range(32))
AUDIENCE = "source-fetch-network-worker-v2"


def _locator_graph(slug: str, *, ttl: timedelta = timedelta(minutes=5)):
    organization, binding, study, run, candidate, _admission = _fetch_graph(slug)
    capability = persist_search_result_source_locator(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        source_ref=SOURCE_REF,
        source_url="https://example.test/public/notices/notice-1.pdf?download=1",
        encryption_key=KEY,
        revocation_epoch=1,
        ttl=ttl,
    )
    return organization, binding, study, run, candidate, capability


def _reserve_for_locator(*, organization, binding, run, candidate, capability):
    return _reserve_production_source_fetch_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        candidate_observation_id=candidate.id,
        fetch_provider_binding_id=binding.id,
        source_fetch_intent_ref=f"source-fetch-intent:{run.id}:{candidate.id}:persistent",
        attempt_ordinal=1,
        source_ref=SOURCE_REF,
        source_locator_capability_ref=capability.locator_ref,
        source_locator_capability_hash=capability.locator_hash,
    )


def _issue_and_begin(slug: str, *, grant_ttl: timedelta = timedelta(seconds=20)):
    organization, binding, study, run, candidate, locator = _locator_graph(slug)
    attempt = _reserve_for_locator(
        organization=organization,
        binding=binding,
        run=run,
        candidate=candidate,
        capability=locator,
    )
    # PostgreSQL is the authority for reservation time and may be a few
    # milliseconds ahead of the application host clock.
    issued_at = max(timezone.now(), attempt.reserved_at)
    grant = issue_source_fetch_locator_redemption(
        organization_id=organization.id,
        locator_ref=locator.locator_ref,
        locator_hash=locator.locator_hash,
        source_fetch_attempt_id=attempt.id,
        audience=AUDIENCE,
        ttl=grant_ttl,
        issued_at=issued_at,
    )
    begin_source_fetch_attempt_network(
        organization_id=organization.id,
        source_fetch_attempt_id=attempt.id,
        network_started_at=timezone.now(),
    )
    attempt.refresh_from_db()
    return organization, study, candidate, locator, attempt, grant, issued_at


def test_stage_a_persists_ciphertext_only_and_is_idempotent() -> None:
    organization, _binding, _study, _run, candidate, capability = _locator_graph(
        "persistent-locator-stage-a"
    )
    locator = EncryptedSourceLocator.objects.get(locator_ref=capability.locator_ref)

    assert {field.name for field in locator._meta.concrete_fields}.isdisjoint(
        {"url", "uri", "source_url", "source_uri"}
    )
    assert b"https://example.test" not in bytes(locator.ciphertext)
    assert "https://example.test/public/notices" not in repr(locator.__dict__)
    assert locator.organization_id == organization.id
    assert locator.candidate_observation_id == candidate.id
    assert locator.runtime_activation_epoch == locator.study.runtime_activation_epoch
    assert locator.runtime_generation == locator.study.runtime_generation

    repeated = persist_search_result_source_locator(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        source_ref=SOURCE_REF,
        source_url="https://example.test/public/notices/notice-1.pdf?download=1",
        encryption_key=KEY,
        revocation_epoch=1,
        ttl=timedelta(minutes=5),
    )
    assert repeated == capability
    assert EncryptedSourceLocator.objects.count() == 1


def test_stage_a_expiry_rotates_append_only_instead_of_dead_ending() -> None:
    organization, _binding, _study, _run, candidate, _admission = _fetch_graph(
        "persistent-locator-expiry-rotation"
    )
    issued_at = timezone.now()
    first = persist_search_result_source_locator(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        source_ref=SOURCE_REF,
        source_url="https://example.test/public/notices/notice-1.pdf?download=1",
        encryption_key=KEY,
        revocation_epoch=1,
        ttl=timedelta(seconds=1),
        issued_at=issued_at,
    )
    repeated = persist_search_result_source_locator(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        source_ref=SOURCE_REF,
        source_url="https://example.test/public/notices/notice-1.pdf?download=1",
        encryption_key=KEY,
        revocation_epoch=1,
        ttl=timedelta(seconds=1),
        issued_at=issued_at + timedelta(milliseconds=500),
    )
    rotated = persist_search_result_source_locator(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        source_ref=SOURCE_REF,
        source_url="https://example.test/public/notices/notice-1.pdf?download=1",
        encryption_key=KEY,
        revocation_epoch=1,
        ttl=timedelta(seconds=1),
        issued_at=issued_at + timedelta(seconds=2),
    )

    assert repeated == first
    assert rotated != first
    locators = list(
        EncryptedSourceLocator.objects.filter(candidate_observation=candidate).order_by(
            "rotation_ordinal"
        )
    )
    assert [locator.rotation_ordinal for locator in locators] == [1, 2]
    assert locators[0].expires_at == issued_at + timedelta(seconds=1)
    assert locators[1].issued_at == issued_at + timedelta(seconds=2)
    assert locators[0].locator_ref == first.locator_ref
    assert locators[1].locator_ref == rotated.locator_ref
    with pytest.raises(PersistentSourceLocatorError) as stale_revocation:
        revoke_source_locator(
            organization_id=organization.id,
            locator_ref=first.locator_ref,
            reason_code="STALE_ROTATION",
            revoked_at=issued_at + timedelta(seconds=3),
        )
    assert stale_revocation.value.code == "SOURCE_LOCATOR_REVOCATION_REJECTED"


def test_stage_a_lifetime_is_separate_from_short_stage_b_grant() -> None:
    organization, binding, _study, run, candidate, capability = _locator_graph(
        "persistent-locator-split-lifetime",
        ttl=timedelta(hours=2),
    )
    locator = EncryptedSourceLocator.objects.get(locator_ref=capability.locator_ref)
    assert locator.expires_at - locator.issued_at == timedelta(hours=2)
    attempt = _reserve_for_locator(
        organization=organization,
        binding=binding,
        run=run,
        candidate=candidate,
        capability=capability,
    )

    with pytest.raises(PersistentSourceLocatorError) as excessive_grant:
        issue_source_fetch_locator_redemption(
            organization_id=organization.id,
            locator_ref=capability.locator_ref,
            locator_hash=capability.locator_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            ttl=timedelta(minutes=10, seconds=1),
        )
    assert excessive_grant.value.code == "SOURCE_LOCATOR_TTL_REJECTED"


def test_stage_a_revocation_requires_epoch_advance_before_rotation() -> None:
    organization, _binding, _study, _run, candidate, first = _locator_graph(
        "persistent-locator-revocation-rotation"
    )
    first_locator = EncryptedSourceLocator.objects.get(locator_ref=first.locator_ref)
    revoked_at = first_locator.issued_at + timedelta(seconds=1)
    revoke_source_locator(
        organization_id=organization.id,
        locator_ref=first.locator_ref,
        reason_code="SOURCE_AUTHORITY_REVOKED",
        revoked_at=revoked_at,
    )

    with pytest.raises(PersistentSourceLocatorError) as stale_epoch:
        persist_search_result_source_locator(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_ref=SOURCE_REF,
            source_url="https://example.test/public/notices/notice-1.pdf?download=1",
            encryption_key=KEY,
            revocation_epoch=1,
            ttl=timedelta(minutes=5),
            issued_at=revoked_at + timedelta(seconds=1),
        )
    assert stale_epoch.value.code == "SOURCE_LOCATOR_REVOCATION_EPOCH_REJECTED"

    rotated = persist_search_result_source_locator(
        organization_id=organization.id,
        candidate_observation_id=candidate.id,
        source_ref=SOURCE_REF,
        source_url="https://example.test/public/notices/notice-1.pdf?download=1",
        encryption_key=KEY,
        revocation_epoch=2,
        ttl=timedelta(minutes=5),
        issued_at=revoked_at + timedelta(seconds=1),
    )
    second_locator = EncryptedSourceLocator.objects.get(locator_ref=rotated.locator_ref)
    assert second_locator.rotation_ordinal == 2
    assert second_locator.revocation_epoch == 2


def test_stage_a_rejects_cross_tenant_and_wrong_candidate_origin() -> None:
    organization, _binding, _study, _run, candidate, _admission = _fetch_graph(
        "persistent-locator-scope"
    )
    other, *_ = _fetch_graph("persistent-locator-other-tenant")

    with pytest.raises(PersistentSourceLocatorError) as cross_tenant:
        persist_search_result_source_locator(
            organization_id=other.id,
            candidate_observation_id=candidate.id,
            source_ref=SOURCE_REF,
            source_url="https://example.test/document.pdf",
            encryption_key=KEY,
            revocation_epoch=1,
            ttl=timedelta(minutes=5),
        )
    assert cross_tenant.value.code == "SOURCE_LOCATOR_CAPABILITY_REJECTED" or (
        cross_tenant.value.code == "SOURCE_LOCATOR_PERSIST_REJECTED"
    )

    with pytest.raises(PersistentSourceLocatorError) as wrong_origin:
        persist_search_result_source_locator(
            organization_id=organization.id,
            candidate_observation_id=candidate.id,
            source_ref=SOURCE_REF,
            source_url="https://different.example/document.pdf",
            encryption_key=KEY,
            revocation_epoch=1,
            ttl=timedelta(minutes=5),
        )
    assert wrong_origin.value.code == "SOURCE_LOCATOR_SOURCE_REF_REJECTED"


def test_stage_b_is_attempt_audience_bound_and_success_is_not_replayable() -> None:
    organization, _study, _candidate, _locator, attempt, grant, _issued_at = _issue_and_begin(
        "persistent-locator-redeem"
    )

    with pytest.raises(PersistentSourceLocatorError) as wrong_audience:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience="different-worker",
            encryption_key=KEY,
        )
    assert wrong_audience.value.code == "SOURCE_LOCATOR_CAPABILITY_REJECTED"

    url = redeem_source_fetch_locator(
        organization_id=organization.id,
        capability_ref=grant.capability_ref,
        capability_hash=grant.capability_hash,
        source_fetch_attempt_id=attempt.id,
        audience=AUDIENCE,
        encryption_key=KEY,
    )
    assert url == "https://example.test/public/notices/notice-1.pdf?download=1"
    persisted = SourceLocatorRedemptionGrant.objects.get(capability_ref=grant.capability_ref)
    assert persisted.terminal_reason == "REDEEMED"

    with pytest.raises(PersistentSourceLocatorError) as replay:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
        )
    assert replay.value.code == "SOURCE_LOCATOR_CAPABILITY_REPLAYED"


def test_tamper_wrong_candidate_and_capability_hash_fail_closed() -> None:
    organization, _study, candidate, locator_ref, attempt, grant, _issued_at = _issue_and_begin(
        "persistent-locator-tamper"
    )
    locator = EncryptedSourceLocator.objects.get(locator_ref=locator_ref.locator_ref)
    ciphertext = bytes(locator.ciphertext)

    with pytest.raises(PersistentSourceLocatorError) as wrong_hash:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash="sha256:" + "0" * 64,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
        )
    assert wrong_hash.value.code == "SOURCE_LOCATOR_CAPABILITY_REJECTED"

    if connection.vendor == "postgresql":
        with pytest.raises(DatabaseError), transaction.atomic():
            EncryptedSourceLocator.objects.filter(id=locator.id).update(
                ciphertext=ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
            )
        # PostgreSQL rejects both immutable locator mutation and an attempt
        # rebind before the application-level cryptographic checks can run.
        with pytest.raises(DatabaseError), transaction.atomic():
            type(attempt).objects.filter(id=attempt.id).update(candidate_observation_id=uuid4())
        return

    EncryptedSourceLocator.objects.filter(id=locator.id).update(
        ciphertext=ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
    )

    with pytest.raises(PersistentSourceLocatorError) as tamper:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
        )
    assert tamper.value.code == "SOURCE_LOCATOR_CAPABILITY_REJECTED"
    EncryptedSourceLocator.objects.filter(id=locator.id).update(ciphertext=ciphertext)

    wrong_candidate = SearchCandidateObservation.objects.get(id=candidate.id)
    wrong_candidate.id = uuid4()
    wrong_candidate.provider_candidate_ref = "wrong-candidate"
    wrong_candidate.resolved_identity_id = None
    wrong_candidate.save(force_insert=True)
    type(attempt).objects.filter(id=attempt.id).update(candidate_observation_id=wrong_candidate.id)
    attempt.refresh_from_db()
    assert attempt.candidate_observation_id != locator.candidate_observation_id

    with pytest.raises(PersistentSourceLocatorError) as wrong_candidate_error:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
        )
    assert wrong_candidate_error.value.code == "SOURCE_LOCATOR_FETCH_ATTEMPT_MISMATCH"


def test_expiry_and_revocation_are_terminal_and_not_replayable() -> None:
    organization, _study, _candidate, _locator, attempt, grant, issued_at = _issue_and_begin(
        "persistent-locator-expiry",
        grant_ttl=timedelta(seconds=5),
    )
    with pytest.raises(PersistentSourceLocatorError) as expired:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
            redeemed_at=issued_at + timedelta(seconds=6),
        )
    assert expired.value.code == "SOURCE_LOCATOR_CAPABILITY_EXPIRED"
    persisted = SourceLocatorRedemptionGrant.objects.get(
        id=attempt.source_locator_redemption_grant.id
    )
    assert persisted.terminal_reason == "EXPIRED"

    organization, _study, _candidate, locator, attempt, grant, _ = _issue_and_begin(
        "persistent-locator-revoked"
    )
    revoke_source_locator(
        organization_id=organization.id,
        locator_ref=locator.locator_ref,
        reason_code="SOURCE_AUTHORITY_REVOKED",
    )
    with pytest.raises(PersistentSourceLocatorError) as revoked:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
        )
    assert revoked.value.code == "SOURCE_LOCATOR_REVOKED"
    with pytest.raises(PersistentSourceLocatorError) as replay:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
        )
    assert replay.value.code == "SOURCE_LOCATOR_CAPABILITY_REPLAYED"


def test_runtime_generation_change_revokes_redemption() -> None:
    organization, study, _candidate, _locator, attempt, grant, _ = _issue_and_begin(
        "persistent-locator-generation"
    )
    type(study.runtime_binding).objects.filter(id=study.runtime_binding_id).update(generation=2)

    with pytest.raises(PersistentSourceLocatorError) as changed:
        redeem_source_fetch_locator(
            organization_id=organization.id,
            capability_ref=grant.capability_ref,
            capability_hash=grant.capability_hash,
            source_fetch_attempt_id=attempt.id,
            audience=AUDIENCE,
            encryption_key=KEY,
        )
    assert changed.value.code == "SOURCE_LOCATOR_REVOKED"


def test_concurrent_double_redemption_has_exactly_one_winner_on_postgres() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock semantics are covered in the production DB gate")
    organization, _study, _candidate, _locator, attempt, grant, _ = _issue_and_begin(
        "persistent-locator-concurrent"
    )

    def redeem() -> str:
        connections.close_all()
        try:
            return redeem_source_fetch_locator(
                organization_id=organization.id,
                capability_ref=grant.capability_ref,
                capability_hash=grant.capability_hash,
                source_fetch_attempt_id=attempt.id,
                audience=AUDIENCE,
                encryption_key=KEY,
            )
        except PersistentSourceLocatorError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = (executor.submit(redeem), executor.submit(redeem))
        outcomes = sorted(future.result() for future in futures)
    assert outcomes == [
        "SOURCE_LOCATOR_CAPABILITY_REPLAYED",
        "https://example.test/public/notices/notice-1.pdf?download=1",
    ]


def test_migration_is_private_append_only_and_has_no_plaintext_url_column() -> None:
    migration = import_module(
        "market_research.migrations.0026_persistent_source_locator_capability"
    )
    assert migration.LOCATOR_PRIVATE_TABLES == (
        "market_research_encryptedsourcelocator",
        "market_research_sourcelocatorredemptiongrant",
        "market_research_sourcelocatorrevocation",
    )
    sql = migration.LOCATOR_FENCE_SQL + migration.TRIGGER_SQL
    installer = getsource(migration.install_locator_fence)
    assert "ENABLE ROW LEVEL SECURITY" in installer
    assert "REVOKE ALL PRIVILEGES" in installer
    assert {
        "showra_growth_live_shadow_network",
        "showra_growth_live_shadow_ledger",
        "showra_growth_live_shadow_broker",
    } <= set(migration.DENIED_WORKER_ROLES)
    assert "Source locator records are append-only" in sql
    assert "Source locator redemption terminal transition rejected" in sql
    assert "octet_length(NEW.encryption_nonce) <> 12" in sql
    assert "NEW.rotation_ordinal = 1" in sql
    assert "interval '7 days'" in sql
    assert "interval '10 minutes'" in sql
    assert "canonical_url" not in sql
    assert all(
        field.name not in {"url", "uri", "source_url", "source_uri"}
        for field in EncryptedSourceLocator._meta.concrete_fields
    )
