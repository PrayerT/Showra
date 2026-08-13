from __future__ import annotations

import json
from uuid import uuid4

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction

import market_research.jiangsu_registry_identity_application as identity_application
from market_research.jiangsu_registry_identity_application import (
    JiangsuRegistryIdentityApplicationConflict,
    apply_jiangsu_registry_identity_evidence_v1,
    load_applied_jiangsu_registry_identity_evidence_v1,
)
from market_research.models import (
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    SourceEvidenceSnapshot,
)
from tests.test_jiangsu_registry_identifier_exact_operation import (
    LEGAL_NAME,
    USCC,
    _committed_identifier_registry,
)

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)


def _committed_registry(tmp_path, slug: str):
    (
        graph,
        _target,
        profile,
        candidate,
        _identifier,
        attempt,
        registry,
        _identifier_calls,
        registry_calls,
    ) = _committed_identifier_registry(tmp_path, slug)
    return graph, profile, candidate, attempt, registry, registry_calls


def _application_kwargs(*, graph, profile, candidate, attempt, registry):
    return {
        "organization_id": graph["organization"].id,
        "registry_attempt_id": attempt.id,
        "expected_registry_result_hash": registry.registry_result_hash,
        "expected_registry_document_hash": registry.registry_document_hash,
        "expected_registry_authority_hash": registry.authority_hash,
        "expected_profile_attempt_id": profile.id,
        "expected_profile_result_hash": profile.result_hash,
        "expected_profile_allowlist_hash": profile.result_document["allowlisted_profile_hash"],
        "expected_candidate_observation_id": candidate.id,
        "expected_candidate_observation_hash": candidate.observation_hash,
    }


def test_identity_application_materializes_distinct_sources_and_replays(tmp_path) -> None:
    graph, profile, candidate, attempt, registry, calls = _committed_registry(
        tmp_path, "jiangsu-identity-commit"
    )
    kwargs = _application_kwargs(
        graph=graph,
        profile=profile,
        candidate=candidate,
        attempt=attempt,
        registry=registry,
    )

    first = apply_jiangsu_registry_identity_evidence_v1(**kwargs)
    repeated = apply_jiangsu_registry_identity_evidence_v1(**kwargs)
    loaded = load_applied_jiangsu_registry_identity_evidence_v1(
        organization_id=graph["organization"].id,
        registry_attempt_id=attempt.id,
        source_evidence_snapshot_id=first.source_evidence_snapshot_id,
        legal_entity_id=first.legal_entity_id,
    )

    assert repeated == loaded == first
    assert first.receipt_lineage_kind == "JIANGSU_OFFICIAL_REGISTRY"
    assert (
        first.official_domain_profile_hash == (profile.result_document["allowlisted_profile_hash"])
    )
    assert first.registry_snapshot_id == first.source_evidence_snapshot_id
    assert first.legal_entity_hash == first.legal_entity_identity_hash
    assert len(calls) == 2
    assert SourceEvidenceSnapshot.objects.filter(official_registry_attempt=attempt).count() == 1
    assert LegalEntityIdentity.objects.count() == 1
    assert LegalEntityIdentityEvidenceBundle.objects.count() == 1

    snapshot = SourceEvidenceSnapshot.objects.get(id=first.source_evidence_snapshot_id)
    entity = LegalEntityIdentity.objects.get(id=first.legal_entity_id)
    bundle = LegalEntityIdentityEvidenceBundle.objects.get(id=first.identity_bundle_id)
    candidate.refresh_from_db()
    assert snapshot.source_fetch_attempt_id is None
    assert snapshot.official_registry_attempt_id == attempt.id
    assert snapshot.receipt_lineage_kind == (EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY)
    assert snapshot.evidence_level == EvidenceLevel.OFFICIAL_REGISTRY_RECORD
    assert snapshot.source_id == attempt.source_id
    assert snapshot.source_policy_hash == attempt.source_policy_hash
    assert snapshot.source_document == {
        "schema_version": "showra.jiangsu-official-registry-allowlist.v1",
        "legal_name": LEGAL_NAME,
        "registration_identifier": USCC,
        "jurisdiction": "CN-JS",
        "operating_status": "ACTIVE",
        "registry_status_label": "在业",
        "registered_on": None,
    }
    assert snapshot.source_document_hash == registry.registry_document_hash
    assert snapshot.sanitized_content_hash == registry.registry_document_hash
    assert snapshot.text_span_documents == []
    assert entity.legal_name == LEGAL_NAME
    assert entity.registration_identifier == USCC
    assert entity.operating_status == "ACTIVE"
    assert entity.official_domain == "www.example-hydraulic.test"
    assert entity.verification_evidence_id == snapshot.id
    assert candidate.resolved_identity_id == entity.id
    assert bundle.registry_snapshot_id == snapshot.id
    assert bundle.issuer_profile_attempt_id == profile.id

    registry_projection = json.dumps(snapshot.source_document, ensure_ascii=False)
    application_projection = json.dumps(bundle.application_document, ensure_ascii=False)
    for forbidden in (
        "www.example-hydraulic.test",
        "通用设备制造业",
        "JSESSIONID",
        "process-only",
        "<table",
        "webPageList.do",
    ):
        assert forbidden not in registry_projection
        assert forbidden not in application_projection


def test_identity_application_expected_hash_mismatch_rolls_back_every_sink(
    tmp_path,
) -> None:
    graph, profile, candidate, attempt, registry, _calls = _committed_registry(
        tmp_path, "jiangsu-identity-rollback"
    )
    kwargs = _application_kwargs(
        graph=graph,
        profile=profile,
        candidate=candidate,
        attempt=attempt,
        registry=registry,
    )
    kwargs["expected_profile_allowlist_hash"] = "sha256:" + "0" * 64

    with pytest.raises(JiangsuRegistryIdentityApplicationConflict) as error:
        apply_jiangsu_registry_identity_evidence_v1(**kwargs)

    assert "JIANGSU_IDENTITY_EXPECTED_LINEAGE_MISMATCH" in str(error.value)
    candidate.refresh_from_db()
    assert candidate.resolved_identity_id is None
    assert not SourceEvidenceSnapshot.objects.filter(official_registry_attempt=attempt).exists()
    assert not LegalEntityIdentity.objects.exists()
    assert not LegalEntityIdentityEvidenceBundle.objects.exists()


def test_identity_application_late_validation_failure_rolls_back_all_rows(
    tmp_path,
    monkeypatch,
) -> None:
    graph, profile, candidate, attempt, registry, _calls = _committed_registry(
        tmp_path, "jiangsu-identity-late-rollback"
    )
    original = identity_application._application_document

    def invalid_application_document(**kwargs):
        document = original(**kwargs)
        return {**document, "receipt_lineage_kind": "SOURCE_FETCH"}

    monkeypatch.setattr(
        identity_application,
        "_application_document",
        invalid_application_document,
    )

    with pytest.raises(ValidationError):
        apply_jiangsu_registry_identity_evidence_v1(
            **_application_kwargs(
                graph=graph,
                profile=profile,
                candidate=candidate,
                attempt=attempt,
                registry=registry,
            )
        )

    candidate.refresh_from_db()
    assert candidate.resolved_identity_id is None
    assert not SourceEvidenceSnapshot.objects.filter(official_registry_attempt=attempt).exists()
    assert not LegalEntityIdentity.objects.exists()
    assert not LegalEntityIdentityEvidenceBundle.objects.exists()


def test_identity_loader_rejects_explicit_ref_mismatch(tmp_path) -> None:
    graph, profile, candidate, attempt, registry, _calls = _committed_registry(
        tmp_path, "jiangsu-identity-loader-tamper"
    )
    applied = apply_jiangsu_registry_identity_evidence_v1(
        **_application_kwargs(
            graph=graph,
            profile=profile,
            candidate=candidate,
            attempt=attempt,
            registry=registry,
        )
    )
    with pytest.raises(JiangsuRegistryIdentityApplicationConflict) as error:
        load_applied_jiangsu_registry_identity_evidence_v1(
            organization_id=graph["organization"].id,
            registry_attempt_id=attempt.id,
            source_evidence_snapshot_id=uuid4(),
            legal_entity_id=applied.legal_entity_id,
        )

    assert "JIANGSU_IDENTITY_APPLICATION_NOT_FOUND" in str(error.value)


@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="PostgreSQL trigger contract",
)
def test_identity_postgres_guards_reject_bundle_tampering_and_delete(tmp_path) -> None:
    graph, profile, candidate, attempt, registry, _calls = _committed_registry(
        tmp_path, "jiangsu-identity-pg-guard"
    )
    applied = apply_jiangsu_registry_identity_evidence_v1(
        **_application_kwargs(
            graph=graph,
            profile=profile,
            candidate=candidate,
            attempt=attempt,
            registry=registry,
        )
    )

    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE market_research_legalentityidentityevidencebundle "
            "SET application_hash = %s WHERE id = %s",
            ["sha256:" + "f" * 64, applied.identity_bundle_id],
        )
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM market_research_legalentityidentityevidencebundle WHERE id = %s",
            [applied.identity_bundle_id],
        )
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE market_research_sourceevidencesnapshot "
            "SET receipt_lineage_kind = 'SOURCE_FETCH' WHERE id = %s",
            [applied.source_evidence_snapshot_id],
        )
