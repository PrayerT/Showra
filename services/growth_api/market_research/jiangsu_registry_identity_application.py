"""Owner-backed application of distinct Jiangsu registry and CNInfo profile facts.

The Jiangsu exact operation proves the legal name, USCC, jurisdiction, and
operating status.  The CNInfo issuer profile independently supplies the
registered region and official-domain hint.  This module never merges those
two upstream documents: it creates one registry-only ``SourceEvidenceSnapshot``
and records the two-source conjunction in an immutable application bundle.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, NoReturn
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from market_research.cninfo_issuer_profile_exact_operation import (
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    JiangsuOfficialRegistryExactOperationConflict,
    load_committed_jiangsu_official_registry_evidence_v1,
)
from market_research.models import (
    EMPTY_SHA256,
    EvidenceAuthorizationBasis,
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    JiangsuOfficialRegistryAttempt,
    LegalEntityIdentity,
    LegalEntityIdentityEvidenceBundle,
    SearchCandidateObservation,
    SourceAccessMethod,
    SourceEvidenceSnapshot,
    canonical_sha256,
)
from market_research.services import (
    _database_now,
    _normalize_domain,
    _normalize_text,
)
from teams.models import ExecutionMode

IDENTITY_APPLICATION_SCHEMA_V1 = "showra.jiangsu-registry-identity-application.v1"
REGISTRY_SOURCE_POLICY_VERSION_V1 = "showra.jiangsu-registry-source-policy.v1"
REGISTRY_MEDIA_TYPE_V1 = "application/vnd.showra.official-registry-record+json"
REGISTRY_FACT_SCOPE_V1 = (
    "JURISDICTION",
    "LEGAL_NAME",
    "OPERATING_STATUS",
    "REGISTRATION_IDENTIFIER",
)
ISSUER_PROFILE_FACT_SCOPE_V1 = (
    "GEOGRAPHIC_REGION",
    "OFFICIAL_DOMAIN_HINT",
)


class JiangsuRegistryIdentityApplicationConflict(JiangsuOfficialRegistryExactOperationConflict):
    """Stable fail-closed conflict at the owner-backed identity boundary."""


@dataclass(frozen=True, slots=True)
class AppliedJiangsuRegistryIdentityEvidenceV1:
    organization_id: UUID
    registry_attempt_id: UUID
    registry_result_hash: str
    registry_document_hash: str
    registry_authority_hash: str
    profile_attempt_id: UUID
    profile_result_hash: str
    issuer_profile_allowlist_hash: str
    official_domain_profile_hash: str
    candidate_observation_id: UUID
    candidate_observation_hash: str
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    legal_entity_id: UUID
    legal_entity_identity_hash: str
    identity_bundle_id: UUID
    identity_bundle_hash: str
    receipt_lineage_kind: Literal["JIANGSU_OFFICIAL_REGISTRY"] = "JIANGSU_OFFICIAL_REGISTRY"
    customer_side_effect_count: int = 0
    external_write_count: int = 0

    @property
    def registry_snapshot_id(self) -> UUID:
        return self.source_evidence_snapshot_id

    @property
    def registry_snapshot_hash(self) -> str:
        return self.source_evidence_snapshot_hash

    @property
    def legal_entity_hash(self) -> str:
        return self.legal_entity_identity_hash


def _fail(code: str) -> NoReturn:
    raise JiangsuRegistryIdentityApplicationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _registry_document(result: object) -> dict[str, object]:
    document = {
        "schema_version": "showra.jiangsu-official-registry-allowlist.v1",
        "legal_name": result.legal_name,
        "registration_identifier": result.registration_identifier,
        "jurisdiction": result.jurisdiction,
        "operating_status": result.operating_status,
        "registry_status_label": result.registry_status_label,
        "registered_on": (
            result.registered_on.isoformat() if result.registered_on is not None else None
        ),
    }
    if canonical_sha256(document) != result.registry_document_hash:
        _fail("JIANGSU_IDENTITY_REGISTRY_DOCUMENT_MISMATCH")
    return document


def _canonical_json_text(document: dict[str, object]) -> str:
    return json.dumps(
        document,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _snapshot_document(
    *,
    snapshot: SourceEvidenceSnapshot,
    registry_result_hash: str,
    registry_document_hash: str,
) -> dict[str, object]:
    return {
        "access_method": snapshot.access_method,
        "authorization_basis": snapshot.authorization_basis,
        "captured_at": snapshot.captured_at.isoformat(),
        "document_id": snapshot.document_id,
        "expires_at": None,
        "fetch_receipt_verified": True,
        "media_type": snapshot.media_type,
        "personal_data_present": False,
        "published_at": None,
        "removed_contact_count": 0,
        "sanitized_content_hash": snapshot.sanitized_content_hash,
        "source_content_hash": snapshot.source_content_hash,
        "source_id": snapshot.source_id,
        "source_policy_hash": snapshot.source_policy_hash,
        "source_policy_version": snapshot.source_policy_version,
        "source_ref": snapshot.source_ref,
        "source_ref_document_hash": snapshot.source_ref_document_hash,
        "source_uri": snapshot.source_uri,
        "evidence_level": snapshot.evidence_level,
        "source_document_hash": snapshot.source_document_hash,
        "receipt_lineage_kind": "JIANGSU_OFFICIAL_REGISTRY",
        "official_registry_attempt_ref": str(snapshot.official_registry_attempt_id),
        "official_registry_result_hash": registry_result_hash,
        "official_registry_document_hash": registry_document_hash,
    }


def _identity_document(
    *,
    evidence_id: UUID,
    jurisdiction: str,
    legal_name: str,
    normalized_legal_name: str,
    official_domain: str | None,
    operating_status: str,
    registration_identifier: str,
    verified_at,
) -> dict[str, object]:
    return {
        "jurisdiction": jurisdiction,
        "legal_name": legal_name,
        "normalized_legal_name": normalized_legal_name,
        "official_domain": official_domain,
        "operating_status": operating_status,
        "registration_identifier": registration_identifier,
        "verification_evidence_id": str(evidence_id),
        "verified_at": verified_at.isoformat(),
    }


def _application_document(
    *,
    candidate: SearchCandidateObservation,
    registry_attempt_id: UUID,
    registry_result_hash: str,
    registry_document_hash: str,
    profile_attempt_id: UUID,
    profile_result_hash: str,
    profile_allowlist_hash: str,
    snapshot: SourceEvidenceSnapshot,
    entity: LegalEntityIdentity,
    applied_at,
) -> dict[str, object]:
    return {
        "schema_version": IDENTITY_APPLICATION_SCHEMA_V1,
        "candidate_observation_ref": str(candidate.id),
        "candidate_observation_hash": candidate.observation_hash,
        "registry_attempt_ref": str(registry_attempt_id),
        "registry_result_hash": registry_result_hash,
        "registry_document_hash": registry_document_hash,
        "issuer_profile_attempt_ref": str(profile_attempt_id),
        "issuer_profile_result_hash": profile_result_hash,
        "issuer_profile_allowlist_hash": profile_allowlist_hash,
        "registry_snapshot_ref": str(snapshot.id),
        "registry_snapshot_hash": snapshot.snapshot_hash,
        "legal_entity_ref": str(entity.id),
        "legal_entity_hash": entity.identity_hash,
        "receipt_lineage_kind": "JIANGSU_OFFICIAL_REGISTRY",
        "registry_fact_scope": list(REGISTRY_FACT_SCOPE_V1),
        "issuer_profile_fact_scope": list(ISSUER_PROFILE_FACT_SCOPE_V1),
        "applied_at": applied_at.isoformat(),
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }


def _assert_expected_inputs(
    *,
    registry,
    profile,
    expected_registry_result_hash: str,
    expected_registry_document_hash: str,
    expected_registry_authority_hash: str,
    expected_profile_attempt_id: UUID,
    expected_profile_result_hash: str,
    expected_profile_allowlist_hash: str,
    expected_candidate_observation_id: UUID,
    expected_candidate_observation_hash: str,
) -> None:
    if (
        registry.registry_result_hash != expected_registry_result_hash
        or registry.registry_document_hash != expected_registry_document_hash
        or registry.authority_hash != expected_registry_authority_hash
        or registry.profile_attempt_id != expected_profile_attempt_id
        or registry.profile_result_hash != expected_profile_result_hash
        or registry.candidate_observation_id != expected_candidate_observation_id
        or registry.candidate_observation_hash != expected_candidate_observation_hash
        or profile.profile_attempt_id != expected_profile_attempt_id
        or profile.profile_result_hash != expected_profile_result_hash
        or profile.result.allowlisted_profile_hash != expected_profile_allowlist_hash
        or profile.candidate_observation_id != expected_candidate_observation_id
        or profile.candidate_observation_hash != expected_candidate_observation_hash
    ):
        _fail("JIANGSU_IDENTITY_EXPECTED_LINEAGE_MISMATCH")


def _load_bundle(
    *,
    organization_id: UUID,
    registry_attempt_id: UUID,
    source_evidence_snapshot_id: UUID | None = None,
    legal_entity_id: UUID | None = None,
    for_update: bool,
) -> LegalEntityIdentityEvidenceBundle:
    queryset = LegalEntityIdentityEvidenceBundle.objects.select_related(
        "candidate_observation__resolved_identity",
        "issuer_profile_attempt",
        "legal_entity__verification_evidence",
        "registry_attempt",
        "registry_snapshot__official_registry_attempt",
    )
    if for_update:
        queryset = queryset.select_for_update(of=("self",))
    filters: dict[str, object] = {
        "organization_id": organization_id,
        "registry_attempt_id": registry_attempt_id,
    }
    if source_evidence_snapshot_id is not None:
        filters["registry_snapshot_id"] = source_evidence_snapshot_id
    if legal_entity_id is not None:
        filters["legal_entity_id"] = legal_entity_id
    try:
        return queryset.get(**filters)
    except LegalEntityIdentityEvidenceBundle.DoesNotExist:
        _fail("JIANGSU_IDENTITY_APPLICATION_NOT_FOUND")


def _result(bundle: LegalEntityIdentityEvidenceBundle) -> AppliedJiangsuRegistryIdentityEvidenceV1:
    registry = load_committed_jiangsu_official_registry_evidence_v1(
        organization_id=bundle.organization_id,
        registry_attempt_id=bundle.registry_attempt_id,
    )
    load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=bundle.organization_id,
        profile_attempt_id=bundle.issuer_profile_attempt_id,
        candidate_observation_id=bundle.candidate_observation_id,
    )
    try:
        bundle.registry_snapshot.full_clean()
        bundle.legal_entity.full_clean()
        bundle.full_clean()
    except ValidationError:
        _fail("JIANGSU_IDENTITY_APPLICATION_CORRUPT")
    return AppliedJiangsuRegistryIdentityEvidenceV1(
        organization_id=bundle.organization_id,
        registry_attempt_id=bundle.registry_attempt_id,
        registry_result_hash=bundle.registry_result_hash,
        registry_document_hash=bundle.registry_document_hash,
        registry_authority_hash=registry.authority_hash,
        profile_attempt_id=bundle.issuer_profile_attempt_id,
        profile_result_hash=bundle.issuer_profile_result_hash,
        issuer_profile_allowlist_hash=bundle.issuer_profile_allowlist_hash,
        official_domain_profile_hash=bundle.issuer_profile_allowlist_hash,
        candidate_observation_id=bundle.candidate_observation_id,
        candidate_observation_hash=bundle.candidate_observation_hash,
        source_evidence_snapshot_id=bundle.registry_snapshot_id,
        source_evidence_snapshot_hash=bundle.registry_snapshot_hash,
        legal_entity_id=bundle.legal_entity_id,
        legal_entity_identity_hash=bundle.legal_entity_hash,
        identity_bundle_id=bundle.id,
        identity_bundle_hash=bundle.application_hash,
    )


@transaction.atomic
def load_applied_jiangsu_registry_identity_evidence_v1(
    *,
    organization_id: UUID | str,
    registry_attempt_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
    legal_entity_id: UUID | str,
) -> AppliedJiangsuRegistryIdentityEvidenceV1:
    """Load and fully revalidate one immutable two-source identity application."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTITY_ORGANIZATION_INVALID",
    )
    registry_attempt_uuid = _uuid(
        registry_attempt_id,
        code="JIANGSU_IDENTITY_REGISTRY_ATTEMPT_INVALID",
    )
    snapshot_uuid = _uuid(
        source_evidence_snapshot_id,
        code="JIANGSU_IDENTITY_REGISTRY_SNAPSHOT_INVALID",
    )
    entity_uuid = _uuid(
        legal_entity_id,
        code="JIANGSU_IDENTITY_LEGAL_ENTITY_INVALID",
    )
    bundle = _load_bundle(
        organization_id=organization_uuid,
        registry_attempt_id=registry_attempt_uuid,
        source_evidence_snapshot_id=snapshot_uuid,
        legal_entity_id=entity_uuid,
        for_update=False,
    )
    return _result(bundle)


@transaction.atomic
def apply_jiangsu_registry_identity_evidence_v1(
    *,
    organization_id: UUID | str,
    registry_attempt_id: UUID | str,
    expected_registry_result_hash: str,
    expected_registry_document_hash: str,
    expected_registry_authority_hash: str,
    expected_profile_attempt_id: UUID | str,
    expected_profile_result_hash: str,
    expected_profile_allowlist_hash: str,
    expected_candidate_observation_id: UUID | str,
    expected_candidate_observation_hash: str,
) -> AppliedJiangsuRegistryIdentityEvidenceV1:
    """Atomically materialize registry evidence, identity, binding, and receipt."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTITY_ORGANIZATION_INVALID",
    )
    registry_attempt_uuid = _uuid(
        registry_attempt_id,
        code="JIANGSU_IDENTITY_REGISTRY_ATTEMPT_INVALID",
    )
    profile_attempt_uuid = _uuid(
        expected_profile_attempt_id,
        code="JIANGSU_IDENTITY_PROFILE_ATTEMPT_INVALID",
    )
    candidate_uuid = _uuid(
        expected_candidate_observation_id,
        code="JIANGSU_IDENTITY_CANDIDATE_INVALID",
    )
    registry = load_committed_jiangsu_official_registry_evidence_v1(
        organization_id=organization_uuid,
        registry_attempt_id=registry_attempt_uuid,
    )
    profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=organization_uuid,
        profile_attempt_id=profile_attempt_uuid,
        candidate_observation_id=candidate_uuid,
    )
    _assert_expected_inputs(
        registry=registry,
        profile=profile,
        expected_registry_result_hash=expected_registry_result_hash,
        expected_registry_document_hash=expected_registry_document_hash,
        expected_registry_authority_hash=expected_registry_authority_hash,
        expected_profile_attempt_id=profile_attempt_uuid,
        expected_profile_result_hash=expected_profile_result_hash,
        expected_profile_allowlist_hash=expected_profile_allowlist_hash,
        expected_candidate_observation_id=candidate_uuid,
        expected_candidate_observation_hash=expected_candidate_observation_hash,
    )

    existing = (
        LegalEntityIdentityEvidenceBundle.objects.select_for_update(of=("self",))
        .filter(
            organization_id=organization_uuid,
            registry_attempt_id=registry_attempt_uuid,
        )
        .first()
    )
    if existing is not None:
        result = _result(existing)
        if (
            result.registry_result_hash != expected_registry_result_hash
            or result.registry_document_hash != expected_registry_document_hash
            or result.registry_authority_hash != expected_registry_authority_hash
            or result.profile_attempt_id != profile_attempt_uuid
            or result.profile_result_hash != expected_profile_result_hash
            or result.issuer_profile_allowlist_hash != expected_profile_allowlist_hash
            or result.candidate_observation_id != candidate_uuid
            or result.candidate_observation_hash != expected_candidate_observation_hash
        ):
            _fail("JIANGSU_IDENTITY_REPLAY_MISMATCH")
        return result

    try:
        candidate = (
            SearchCandidateObservation.objects.select_for_update(of=("self",))
            .select_related("resolved_identity", "search_run", "page_receipt")
            .get(id=candidate_uuid, organization_id=organization_uuid)
        )
    except SearchCandidateObservation.DoesNotExist:
        _fail("JIANGSU_IDENTITY_CANDIDATE_NOT_FOUND")
    if (
        candidate.observation_hash != expected_candidate_observation_hash
        or candidate.search_run_id != profile.search_run_id
        or candidate.execution_mode != ExecutionMode.LIVE
        or candidate.simulation
    ):
        _fail("JIANGSU_IDENTITY_CANDIDATE_LINEAGE_MISMATCH")
    try:
        registry_attempt = JiangsuOfficialRegistryAttempt.objects.select_for_update(
            of=("self",)
        ).get(
            id=registry_attempt_uuid,
            organization_id=organization_uuid,
            candidate_observation_id=candidate.id,
            issuer_profile_attempt_id=profile_attempt_uuid,
        )
    except JiangsuOfficialRegistryAttempt.DoesNotExist:
        _fail("JIANGSU_IDENTITY_REGISTRY_ATTEMPT_NOT_FOUND")

    result = registry.result
    profile_result = profile.result
    applied_at = _database_now()
    if applied_at < result.captured_at or applied_at < profile_result.captured_at:
        _fail("JIANGSU_IDENTITY_EVIDENCE_POSTDATES_APPLICATION")

    registry_document = _registry_document(result)
    registry_content = _canonical_json_text(registry_document)
    source_ref = f"jiangsu-registry-record:{registry_attempt_uuid}"
    snapshot = SourceEvidenceSnapshot(
        organization_id=organization_uuid,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=candidate.correlation_id,
        candidate_observation=candidate,
        source_fetch_attempt=None,
        official_registry_attempt_id=registry_attempt_uuid,
        receipt_lineage_kind=EvidenceReceiptLineageKind.JIANGSU_OFFICIAL_REGISTRY,
        source_ref=source_ref,
        source_ref_document_hash=result.request_hash,
        source_id=registry_attempt.source_id,
        document_id=source_ref,
        source_uri=result.endpoint_origin,
        source_policy_version=REGISTRY_SOURCE_POLICY_VERSION_V1,
        source_policy_hash=registry_attempt.source_policy_hash,
        authorization_basis=EvidenceAuthorizationBasis.PUBLIC_CORPORATE,
        access_method=SourceAccessMethod.OFFICIAL_PUBLIC_API,
        published_at=None,
        expires_at=None,
        captured_at=result.captured_at,
        media_type=REGISTRY_MEDIA_TYPE_V1,
        evidence_level=EvidenceLevel.OFFICIAL_REGISTRY_RECORD,
        source_content_hash=result.registry_document_hash,
        sanitized_content=registry_content,
        sanitized_content_hash=result.registry_document_hash,
        text_span_documents=[],
        text_span_set_hash=EMPTY_SHA256,
        source_document=registry_document,
        source_document_hash=result.registry_document_hash,
        personal_data_present=False,
        fetch_receipt_verified=True,
        removed_contact_count=0,
    )
    snapshot.snapshot_document = _snapshot_document(
        snapshot=snapshot,
        registry_result_hash=registry.registry_result_hash,
        registry_document_hash=registry.registry_document_hash,
    )
    snapshot.snapshot_hash = canonical_sha256(snapshot.snapshot_document)
    snapshot.full_clean()
    snapshot.save(force_insert=True)

    normalized_legal_name = _normalize_text(result.legal_name)
    official_domain = _normalize_domain(profile_result.official_domain_hint)
    identity_document = _identity_document(
        evidence_id=snapshot.id,
        jurisdiction=result.jurisdiction,
        legal_name=result.legal_name,
        normalized_legal_name=normalized_legal_name,
        official_domain=official_domain,
        operating_status=result.operating_status,
        registration_identifier=result.registration_identifier,
        verified_at=applied_at,
    )
    if (
        LegalEntityIdentity.objects.select_for_update()
        .filter(
            Q(
                organization_id=organization_uuid,
                jurisdiction=result.jurisdiction,
                registration_identifier=result.registration_identifier,
            )
            | (
                Q(organization_id=organization_uuid, official_domain=official_domain)
                if official_domain is not None
                else Q(pk__isnull=True)
            )
        )
        .exists()
    ):
        _fail("JIANGSU_IDENTITY_STABLE_KEY_ALREADY_APPLIED")
    entity = LegalEntityIdentity(
        organization_id=organization_uuid,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=candidate.correlation_id,
        legal_name=result.legal_name,
        normalized_legal_name=normalized_legal_name,
        jurisdiction=result.jurisdiction,
        registration_identifier=result.registration_identifier,
        official_domain=official_domain,
        operating_status=result.operating_status,
        verification_evidence=snapshot,
        verified_at=applied_at,
        identity_hash=canonical_sha256(identity_document),
    )
    entity.full_clean()
    entity.save(force_insert=True)

    if candidate.resolved_identity_id is not None:
        _fail("JIANGSU_IDENTITY_CANDIDATE_ALREADY_RESOLVED")
    candidate.resolved_identity = entity
    candidate.full_clean()
    candidate.save(update_fields=["resolved_identity", "updated_at"])

    application_document = _application_document(
        candidate=candidate,
        registry_attempt_id=registry_attempt_uuid,
        registry_result_hash=registry.registry_result_hash,
        registry_document_hash=registry.registry_document_hash,
        profile_attempt_id=profile_attempt_uuid,
        profile_result_hash=profile.profile_result_hash,
        profile_allowlist_hash=profile_result.allowlisted_profile_hash,
        snapshot=snapshot,
        entity=entity,
        applied_at=applied_at,
    )
    bundle = LegalEntityIdentityEvidenceBundle(
        organization_id=organization_uuid,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=candidate.correlation_id,
        candidate_observation=candidate,
        legal_entity=entity,
        registry_snapshot=snapshot,
        registry_attempt_id=registry_attempt_uuid,
        issuer_profile_attempt_id=profile_attempt_uuid,
        candidate_observation_hash=candidate.observation_hash,
        registry_result_hash=registry.registry_result_hash,
        registry_document_hash=registry.registry_document_hash,
        issuer_profile_result_hash=profile.profile_result_hash,
        issuer_profile_allowlist_hash=profile_result.allowlisted_profile_hash,
        registry_snapshot_hash=snapshot.snapshot_hash,
        legal_entity_hash=entity.identity_hash,
        application_document=application_document,
        application_hash=canonical_sha256(application_document),
        applied_at=applied_at,
        customer_side_effects=False,
        customer_write_operations=False,
    )
    bundle.full_clean()
    bundle.save(force_insert=True)
    return _result(bundle)


__all__ = [
    "AppliedJiangsuRegistryIdentityEvidenceV1",
    "JiangsuRegistryIdentityApplicationConflict",
    "apply_jiangsu_registry_identity_evidence_v1",
    "load_applied_jiangsu_registry_identity_evidence_v1",
]
