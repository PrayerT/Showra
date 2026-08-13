"""Ref-only production orchestration for canonical CNInfo SourceFetch V2.

The caller supplies tenant, Candidate, and encrypted-locator references only.
Every source fact, policy, URL, Provider setting, admission, and receipt is
rebuilt from immutable ledger rows and process-local secrets.  The exact URL
is never accepted or returned.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, NoReturn
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from growth_runtime.live_research_official_document_authority import (
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
    assert_live_official_research_cycle_consumption_v1,
    assert_official_public_document_fetch_request_v1,
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.live_shadow_encrypted_transfer import (
    ImmutableEncryptedTransferStoreV1,
)
from market_research.canonical_source_fetch_v2 import (
    CanonicalSourceFetchClaimV2,
    begin_canonical_source_fetch_v2,
    commit_source_fetch_receipt_v2,
    execute_preclaimed_source_fetch_v2,
    reserve_canonical_source_fetch_v2,
)
from market_research.models import (
    CanonicalSourceFetchV2AuthorityPin,
    EncryptedSourceLocator,
    EvidenceLevel,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
    SearchRunStatus,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    SourceLocatorRedemptionGrant,
    SourceLocatorRevocation,
    canonical_sha256,
    search_provider_binding_fingerprint,
)
from market_research.services import (
    MarketResearchConflict,
    _assert_live_shadow_preflight,
    _database_now,
    _set_live_shadow_organization_context,
    canonical_source_fetch_operation_key,
    fail_production_source_fetch_attempt,
)
from providers.cninfo_source_fetch_loader import (
    LoadedCninfoSourceFetchV2,
    load_cninfo_canonical_source_fetch_v2,
)
from providers.contracts import DataAuthorizationBasis, ExecutionMode
from providers.live_source_fetch_contracts import SourceFetchProviderConfigV2
from providers.registry import (
    ProviderRegistry,
    RegistryPurpose,
    SourceFetchAdmissionRecordV1,
)

CNINFO_CANONICAL_SOURCE_FETCH_NETWORK_AUDIENCE_V2 = "cninfo-source-fetch-network-v2"
_SOURCE_FETCH_ATTEMPT_ORDINAL_V1 = 1
_SOURCE_FETCH_ADMISSION_TTL = timedelta(minutes=10)
_SOURCE_LOCATOR_REDEMPTION_TTL = timedelta(seconds=20)
_SOURCE_FETCH_INTENT_PREFIX_V1 = "cninfo-source-fetch-v2:"


class CanonicalSourceFetchV2OrchestrationConflict(MarketResearchConflict):
    """Stable sanitized production-orchestration failure."""


@dataclass(frozen=True, slots=True)
class CanonicalSourceFetchV2PreflightV1:
    organization_id: UUID
    study_id: UUID
    search_run_id: UUID
    candidate_observation_id: UUID
    candidate_observation_hash: str
    source_locator_ref: str
    source_locator_hash: str
    source_ref: str
    source_fetch_intent_ref: str
    operation_key: str
    attempt_ordinal: int
    fetch_provider_binding_id: UUID
    fetch_provider_binding_hash: str
    provider_config_hash: str
    provider_registry_snapshot_hash: str
    source_fetch_admission_ref: str
    source_fetch_admission_hash: str
    source_fetch_admission_payload_hash: str
    mandate_document_authority_hash: str
    mandate_cycle_authority_hash: str | None
    locator_key_id: str | None
    locator_key_version: str | None
    locator_rotation_epoch: int
    admission_issuer_ref: str
    admission_issuer_key_id: str
    admission_issuer_key_version: str
    admission_revocation_epoch: int
    source_fetch_attempt_id: UUID | None
    authority_pin_id: UUID | None
    authority_pin_hash: str | None
    source_evidence_snapshot_id: UUID | None
    source_evidence_snapshot_hash: str | None
    preflight_hash: str
    state: Literal["READY", "RESERVED", "ALREADY_COMMITTED"]
    network_request_count: int = 0
    database_write_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class CanonicalSourceFetchV2ExecutionV1:
    organization_id: UUID
    study_id: UUID
    search_run_id: UUID
    candidate_observation_id: UUID
    source_fetch_attempt_id: UUID
    source_fetch_intent_ref: str
    operation_key: str
    authority_pin_id: UUID
    authority_pin_hash: str
    source_fetch_admission_ref: str
    source_fetch_admission_hash: str
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    source_text_span_set_hash: str
    state: Literal["COMMITTED", "ALREADY_COMMITTED"]
    provider_call_count: int
    network_request_count: int
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class _SourceFetchContext:
    organization_id: UUID
    run: SearchRun
    candidate: SearchCandidateObservation
    locator: EncryptedSourceLocator
    binding: SearchProviderBinding
    search_admission: SearchProviderAdmission | None
    source_fetch_intent_ref: str
    operation_key: str
    document_authority_hash: str
    cycle_authority_hash: str | None
    existing_attempt: SourceFetchAttempt | None


def _fail(code: str) -> NoReturn:
    raise CanonicalSourceFetchV2OrchestrationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _source_fetch_intent_ref(*, candidate_id: UUID, locator_ref: str) -> str:
    digest = canonical_sha256(
        {
            "schema_version": "showra.cninfo-canonical-source-fetch-intent.v1",
            "candidate_observation_ref": str(candidate_id),
            "source_locator_ref": locator_ref,
        }
    ).removeprefix("sha256:")
    return f"{_SOURCE_FETCH_INTENT_PREFIX_V1}{digest}"


_HEX_TO_OPAQUE_ALPHA = str.maketrans("0123456789abcdef", "abcdefghijklmnop")


def _pii_safe_opaque_digest(content_hash: str) -> str:
    """Encode a SHA-256 digest bijectively without decimal phone-like runs."""

    digest = content_hash.removeprefix("sha256:")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        _fail("SOURCE_FETCH_V2_ADMISSION_REF_HASH_INVALID")
    return digest.translate(_HEX_TO_OPAQUE_ALPHA)


def _admission_ref(*, context: _SourceFetchContext) -> str:
    digest = _pii_safe_opaque_digest(
        canonical_sha256(
            {
                "schema_version": "showra.cninfo-source-fetch-admission-ref.v1",
                "organization_ref": str(context.organization_id),
                "study_ref": str(context.run.study_id),
                "candidate_observation_ref": str(context.candidate.id),
                "candidate_observation_hash": context.candidate.observation_hash,
                "source_locator_ref": context.locator.locator_ref,
                "source_locator_hash": context.locator.locator_hash,
                "mandate_document_authority_hash": context.document_authority_hash,
            }
        )
    )
    return f"cninfo-source-fetch-admission:{digest}"


def _locator_matches_candidate(
    *,
    locator: EncryptedSourceLocator,
    candidate: SearchCandidateObservation,
    run: SearchRun,
    binding: SearchProviderBinding,
) -> bool:
    return (
        locator.organization_id == candidate.organization_id
        and locator.candidate_observation_id == candidate.id
        and locator.search_provider_binding_id == binding.id
        and locator.search_attempt_id == candidate.page_receipt.search_attempt_id
        and locator.search_result_id == candidate.page_receipt_id
        and locator.study_id == run.study_id
        and locator.source_ref
        in {
            item.get("source_ref")
            for item in candidate.source_ref_documents
            if isinstance(item, dict)
        }
    )


@transaction.atomic
def _load_context(
    *,
    organization_id: UUID,
    search_run_id: UUID,
    candidate_observation_id: UUID,
) -> _SourceFetchContext:
    organization_id = _set_live_shadow_organization_context(organization_id)
    try:
        candidate = SearchCandidateObservation.objects.select_related(
            "search_run__study__mandate",
            "search_run__study__runtime_binding",
            "search_run__provider_binding",
            "page_receipt__search_attempt",
        ).get(
            id=candidate_observation_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            search_run_id=search_run_id,
        )
        locators = tuple(
            EncryptedSourceLocator.objects.select_related(
                "runtime_binding",
                "study",
                "search_attempt",
                "search_result",
                "candidate_observation__search_run",
                "search_provider_binding",
            ).filter(
                organization_id=organization_id,
                candidate_observation=candidate,
            )
        )
    except SearchCandidateObservation.DoesNotExist:
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_INPUT_NOT_FOUND")
    run = candidate.search_run
    study = run.study
    binding = run.provider_binding
    try:
        candidate.full_clean()
    except ValidationError:
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_LINEAGE_INVALID")
    if (
        run.organization_id != organization_id
        or run.provider_binding_id != binding.id
        or not binding.supports_fetch
        or binding.customer_side_effects
        or binding.customer_write_operations
        or binding.persisted_personal_data
        or run.id != search_run_id
    ):
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_LINEAGE_INVALID")

    existing_attempts = tuple(
        SourceFetchAttempt.objects.select_related("provider_admission").filter(
            organization_id=organization_id,
            search_run=run,
            candidate_observation=candidate,
            attempt_ordinal=_SOURCE_FETCH_ATTEMPT_ORDINAL_V1,
            source_fetch_intent_ref__startswith=_SOURCE_FETCH_INTENT_PREFIX_V1,
            operation_key__isnull=False,
        )
    )
    if len(existing_attempts) > 1:
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_ATTEMPT_NOT_UNIQUE")
    existing = existing_attempts[0] if existing_attempts else None
    if existing is not None:
        locator_matches = tuple(
            locator
            for locator in locators
            if locator.locator_ref == existing.source_locator_capability_ref
        )
        if len(locator_matches) != 1:
            _fail("SOURCE_FETCH_V2_PERSISTED_LOCATOR_NOT_UNIQUE")
        locator = locator_matches[0]
    else:
        checked_at = _database_now()
        revoked_locator_ids = set(
            SourceLocatorRevocation.objects.filter(
                source_locator__in=locators,
            ).values_list("source_locator_id", flat=True)
        )
        active_locators = tuple(
            locator
            for locator in locators
            if locator.issued_at <= checked_at < locator.expires_at
            and locator.id not in revoked_locator_ids
        )
        if len(active_locators) != 1:
            _fail("SOURCE_FETCH_V2_ACTIVE_LOCATOR_NOT_UNIQUE")
        locator = active_locators[0]
    try:
        locator.full_clean()
    except ValidationError:
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_LINEAGE_INVALID")
    if not _locator_matches_candidate(
        locator=locator,
        candidate=candidate,
        run=run,
        binding=binding,
    ):
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_LINEAGE_INVALID")

    try:
        document_authority, cycle_authority = resolve_live_research_official_authorities_v1(
            study.mandate.portfolio_scope
        )
    except ValueError:
        _fail("SOURCE_FETCH_V2_MANDATE_AUTHORITY_INVALID")
    intent_ref = _source_fetch_intent_ref(
        candidate_id=candidate.id,
        locator_ref=locator.locator_ref,
    )
    operation_key = canonical_source_fetch_operation_key(
        search_run_id=run.id,
        source_fetch_intent_ref=intent_ref,
        attempt_ordinal=_SOURCE_FETCH_ATTEMPT_ORDINAL_V1,
    )
    if existing is not None and (
        existing.operation_key != operation_key
        or existing.search_run_id != run.id
        or existing.candidate_observation_id != candidate.id
        or existing.fetch_provider_binding_id != binding.id
        or existing.source_locator_capability_ref != locator.locator_ref
        or existing.source_locator_capability_hash != locator.locator_hash
        or existing.source_ref != locator.source_ref
        or existing.source_fetch_intent_ref != intent_ref
        or existing.attempt_ordinal != _SOURCE_FETCH_ATTEMPT_ORDINAL_V1
    ):
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_OPERATION_COLLISION")
    return _SourceFetchContext(
        organization_id=organization_id,
        run=run,
        candidate=candidate,
        locator=locator,
        binding=binding,
        search_admission=(existing.provider_admission if existing is not None else None),
        source_fetch_intent_ref=intent_ref,
        operation_key=operation_key,
        document_authority_hash=document_authority.content_hash,
        cycle_authority_hash=(
            cycle_authority.content_hash if cycle_authority is not None else None
        ),
        existing_attempt=existing,
    )


@transaction.atomic
def _assert_current_fetch_authority(
    *,
    context: _SourceFetchContext,
) -> _SourceFetchContext:
    """Apply gates which authorize a *new* external read, never replay."""

    _set_live_shadow_organization_context(context.organization_id)
    checked_at = _database_now()
    try:
        _assert_live_shadow_preflight(context.run.study, checked_at=checked_at)
    except MarketResearchConflict:
        _fail("SOURCE_FETCH_V2_CURRENT_AUTHORITY_INVALID")
    if context.run.status != SearchRunStatus.RUNNING:
        _fail("SOURCE_FETCH_V2_CURRENT_AUTHORITY_INVALID")
    revoked = SourceLocatorRevocation.objects.filter(
        source_locator=context.locator,
    ).exists()
    if not (context.locator.issued_at <= checked_at < context.locator.expires_at) or revoked:
        _fail("SOURCE_FETCH_V2_ACTIVE_LOCATOR_NOT_UNIQUE")
    active_locator_count = (
        EncryptedSourceLocator.objects.filter(
            organization_id=context.organization_id,
            candidate_observation=context.candidate,
            issued_at__lte=checked_at,
            expires_at__gt=checked_at,
        )
        .exclude(revocation__isnull=False)
        .count()
    )
    if active_locator_count != 1:
        _fail("SOURCE_FETCH_V2_ACTIVE_LOCATOR_NOT_UNIQUE")
    active_search_admissions = tuple(
        SearchProviderAdmission.objects.filter(
            organization_id=context.organization_id,
            provider_binding=context.binding,
            issued_at__lte=checked_at,
            expires_at__gt=checked_at,
        )
    )
    if len(active_search_admissions) != 1:
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_SEARCH_ADMISSION_INVALID")
    search_admission = active_search_admissions[0]
    try:
        search_admission.full_clean()
    except ValidationError:
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_SEARCH_ADMISSION_INVALID")
    if (
        search_admission.binding_fingerprint != search_provider_binding_fingerprint(context.binding)
        or search_admission.max_cost_micros_per_request != 0
        or (
            context.existing_attempt is not None
            and context.existing_attempt.provider_admission_id != search_admission.id
        )
        or (
            context.existing_attempt is not None
            and context.existing_attempt.reservation_expires_at is not None
            and checked_at >= context.existing_attempt.reservation_expires_at
        )
    ):
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_SEARCH_ADMISSION_INVALID")
    study = context.run.study
    try:
        document_authority, cycle_authority = resolve_live_research_official_authorities_v1(
            study.mandate.portfolio_scope
        )
    except ValueError:
        _fail("SOURCE_FETCH_V2_MANDATE_AUTHORITY_INVALID")
    planned_run_fetches = (
        SourceFetchAttempt.objects.filter(
            organization_id=context.organization_id,
            search_run=context.run,
        )
        .exclude(status=SearchAttemptStatus.CANCELLED)
        .count()
    )
    planned_cycle_fetches = (
        SourceFetchAttempt.objects.filter(
            organization_id=context.organization_id,
            search_run__study=study,
        )
        .exclude(status=SearchAttemptStatus.CANCELLED)
        .count()
    )
    if context.existing_attempt is None:
        planned_run_fetches += 1
        planned_cycle_fetches += 1
    try:
        assert_official_public_document_fetch_request_v1(
            document_authority,
            authority_hash=document_authority.content_hash,
            host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
            purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
            fetch_count=planned_run_fetches,
        )
        if cycle_authority is not None:
            completed_searches = SearchRun.objects.filter(
                organization_id=context.organization_id,
                study=study,
                status="COMPLETED",
            ).count()
            assert_live_official_research_cycle_consumption_v1(
                cycle_authority,
                authority_hash=cycle_authority.content_hash,
                round_count=max(context.run.round_number, completed_searches),
                search_call_count=max(context.run.round_number, completed_searches),
                document_count=planned_cycle_fetches,
                official_pdf_fetch_count=planned_cycle_fetches,
                issuer_verification_count=0,
                source_verifier_model_request_count=0,
            )
    except ValueError:
        _fail("SOURCE_FETCH_V2_MANDATE_BUDGET_EXCEEDED")
    return replace(
        context,
        search_admission=search_admission,
        document_authority_hash=document_authority.content_hash,
        cycle_authority_hash=(
            cycle_authority.content_hash if cycle_authority is not None else None
        ),
    )


def _admission_expiry(*, context: _SourceFetchContext, checked_at):
    if context.search_admission is None:
        _fail("SOURCE_FETCH_V2_ORCHESTRATION_SEARCH_ADMISSION_INVALID")
    candidates = [
        checked_at + _SOURCE_FETCH_ADMISSION_TTL,
        context.locator.expires_at,
        context.run.study.expires_at,
        context.search_admission.expires_at,
    ]
    if context.binding.expires_at is not None:
        candidates.append(context.binding.expires_at)
    if context.binding.source_policy_expires_at is not None:
        candidates.append(context.binding.source_policy_expires_at)
    expires_at = min(candidates)
    if expires_at - checked_at < timedelta(seconds=30):
        _fail("SOURCE_FETCH_V2_ADMISSION_WINDOW_UNAVAILABLE")
    return expires_at


def _new_admission(
    *,
    context: _SourceFetchContext,
    loaded: LoadedCninfoSourceFetchV2,
    checked_at,
) -> SourceFetchAdmissionRecordV1:
    config = loaded.fetch_provider.capabilities()
    return loaded.admission_issuer.issue(
        admission_ref=_admission_ref(context=context),
        provider_id=config.provider_id,
        provider_version=config.provider_version,
        origin_source_id=config.origin_source_id,
        provider_config_hash=config.config_hash,
        source_policy_hash=config.source_policy_hash,
        network_policy_hash=config.network_policy_hash,
        issued_at=checked_at,
        admitted_at=checked_at,
        expires_at=_admission_expiry(context=context, checked_at=checked_at),
    )


def _registry(
    *,
    context: _SourceFetchContext,
    loaded: LoadedCninfoSourceFetchV2,
    admission: SourceFetchAdmissionRecordV1,
) -> ProviderRegistry:
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=context.binding.network_policy_hash,
        source_fetch_admission_verifier=loaded.admission_issuer.verifier(
            clock=_database_now,
        ),
    )
    registry.register_live_search(loaded.search.provider)
    registry.register_live_source_fetch_v2(
        loaded.fetch_provider,
        admission=admission,
    )
    registry.seal()
    return registry


def _loaded_context(
    *,
    context: _SourceFetchContext,
    environment,
    transport,
):
    binding = context.binding
    policy = binding.source_policy_document
    raw_regions = policy.get("regions")
    if (
        not isinstance(raw_regions, list)
        or not raw_regions
        or any(not isinstance(region, str) or not region for region in raw_regions)
    ):
        _fail("SOURCE_FETCH_V2_SOURCE_POLICY_INVALID")
    try:
        authorization_basis = DataAuthorizationBasis(binding.authorization_basis)
    except ValueError:
        _fail("SOURCE_FETCH_V2_AUTHORIZATION_BASIS_INVALID")
    return load_cninfo_canonical_source_fetch_v2(
        provider_id=binding.provider_id,
        provider_version=binding.provider_version,
        origin_source_id=binding.source_id,
        response_receipt_key_id=binding.response_receipt_key_id,
        response_receipt_key_version=binding.response_receipt_key_version,
        terms_uri=policy.get("terms_uri", ""),
        terms_content_hash=policy.get("terms_content_hash", ""),
        source_policy_version=binding.source_policy_version,
        source_policy_hash=binding.source_policy_hash,
        network_policy_hash=binding.network_policy_hash,
        redaction_policy_version=binding.redaction_policy_version,
        authorization_basis=authorization_basis,
        regions=tuple(raw_regions),
        environment=environment,
        transport=transport,
        now=_database_now,
    )


@transaction.atomic
def _persisted_authority(
    *,
    context: _SourceFetchContext,
) -> tuple[
    CanonicalSourceFetchV2AuthorityPin,
    SourceFetchAdmissionRecordV1,
    SourceFetchProviderConfigV2,
]:
    _set_live_shadow_organization_context(context.organization_id)
    attempt = context.existing_attempt
    if attempt is None:
        _fail("SOURCE_FETCH_V2_RESERVED_ATTEMPT_MISSING")
    try:
        pin = CanonicalSourceFetchV2AuthorityPin.objects.get(
            organization_id=context.organization_id,
            source_fetch_attempt=attempt,
        )
        pin.full_clean()
        admission = SourceFetchAdmissionRecordV1.model_validate_json(
            json.dumps(pin.source_fetch_admission_document),
            strict=False,
        )
        config = SourceFetchProviderConfigV2.model_validate_json(
            json.dumps(pin.provider_config_document),
            strict=False,
        )
    except (
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        ValidationError,
        ValueError,
    ):
        _fail("SOURCE_FETCH_V2_PERSISTED_AUTHORITY_INVALID")
    return pin, admission, config


def _persisted_admission(
    *,
    context: _SourceFetchContext,
) -> SourceFetchAdmissionRecordV1:
    return _persisted_authority(context=context)[1]


@transaction.atomic
def _claim_from_persisted_attempt(
    *,
    context: _SourceFetchContext,
) -> CanonicalSourceFetchClaimV2:
    _set_live_shadow_organization_context(context.organization_id)
    attempt = context.existing_attempt
    if attempt is None:
        _fail("SOURCE_FETCH_V2_RESERVED_ATTEMPT_MISSING")
    try:
        pin = CanonicalSourceFetchV2AuthorityPin.objects.get(
            organization_id=context.organization_id,
            source_fetch_attempt=attempt,
        )
        grant = SourceLocatorRedemptionGrant.objects.get(
            organization_id=context.organization_id,
            source_fetch_attempt=attempt,
        )
        attempt.full_clean()
        pin.full_clean()
        grant.full_clean()
    except (
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        SourceLocatorRedemptionGrant.DoesNotExist,
        ValidationError,
    ):
        _fail("SOURCE_FETCH_V2_PERSISTED_CLAIM_INVALID")
    if grant.terminal_reason:
        _fail("SOURCE_FETCH_V2_RESERVED_CLAIM_TERMINAL")
    return CanonicalSourceFetchClaimV2(
        source_fetch_attempt_id=attempt.id,
        source_fetch_intent_ref=attempt.source_fetch_intent_ref,
        operation_key=attempt.operation_key or "",
        reservation_hash=attempt.reservation_hash,
        execution_request_hash=attempt.execution_request_hash,
        source_locator_ref=attempt.source_locator_capability_ref,
        source_locator_hash=attempt.source_locator_capability_hash,
        redemption_capability_ref=grant.capability_ref,
        redemption_capability_hash=grant.capability_hash,
        authority_pin_id=pin.id,
        authority_pin_hash=pin.authority_pin_hash,
        provider_registry_snapshot_hash=pin.registry_snapshot_hash,
        provider_capabilities_hash=pin.provider_capabilities_hash,
        source_fetch_admission_hash=pin.source_fetch_admission_hash,
    )


@transaction.atomic
def _committed_execution(
    *,
    context: _SourceFetchContext,
    attempt: SourceFetchAttempt,
    state: Literal["COMMITTED", "ALREADY_COMMITTED"],
    provider_call_count: int,
    network_request_count: int,
) -> CanonicalSourceFetchV2ExecutionV1:
    _set_live_shadow_organization_context(context.organization_id)
    try:
        pin = CanonicalSourceFetchV2AuthorityPin.objects.get(
            organization_id=context.organization_id,
            source_fetch_attempt=attempt,
        )
        evidence = SourceEvidenceSnapshot.objects.get(
            organization_id=context.organization_id,
            source_fetch_attempt=attempt,
            candidate_observation=context.candidate,
        )
        admission = SourceFetchAdmissionRecordV1.model_validate_json(
            json.dumps(pin.source_fetch_admission_document),
            strict=False,
        )
        attempt.full_clean()
        pin.full_clean()
        evidence.full_clean()
    except (
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        SourceEvidenceSnapshot.DoesNotExist,
        ValidationError,
        ValueError,
    ):
        _fail("SOURCE_FETCH_V2_COMMITTED_EVIDENCE_INVALID")
    if (
        attempt.status != SearchAttemptStatus.SUCCEEDED
        or not evidence.fetch_receipt_verified
        or evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
        or evidence.snapshot_hash != canonical_sha256(evidence.snapshot_document)
        or evidence.text_span_set_hash
        != canonical_sha256(
            {
                "schema_version": "showra.source-evidence-text-spans.v1",
                "text_spans": evidence.text_span_documents,
            }
        )
    ):
        _fail("SOURCE_FETCH_V2_COMMITTED_EVIDENCE_INVALID")
    return CanonicalSourceFetchV2ExecutionV1(
        organization_id=context.organization_id,
        study_id=context.run.study_id,
        search_run_id=context.run.id,
        candidate_observation_id=context.candidate.id,
        source_fetch_attempt_id=attempt.id,
        source_fetch_intent_ref=attempt.source_fetch_intent_ref,
        operation_key=attempt.operation_key or "",
        authority_pin_id=pin.id,
        authority_pin_hash=pin.authority_pin_hash,
        source_fetch_admission_ref=admission.admission_ref,
        source_fetch_admission_hash=pin.source_fetch_admission_hash,
        source_evidence_snapshot_id=evidence.id,
        source_evidence_snapshot_hash=evidence.snapshot_hash,
        source_text_span_set_hash=evidence.text_span_set_hash,
        state=state,
        provider_call_count=provider_call_count,
        network_request_count=network_request_count,
    )


@transaction.atomic
def _reload_attempt(
    *,
    organization_id: UUID,
    source_fetch_attempt_id: UUID,
) -> SourceFetchAttempt:
    _set_live_shadow_organization_context(organization_id)
    try:
        return SourceFetchAttempt.objects.get(
            id=source_fetch_attempt_id,
            organization_id=organization_id,
        )
    except SourceFetchAttempt.DoesNotExist:
        _fail("SOURCE_FETCH_V2_ATTEMPT_NOT_FOUND")


def _preflight_document(
    *,
    context: _SourceFetchContext,
    loaded: LoadedCninfoSourceFetchV2,
    admission: SourceFetchAdmissionRecordV1,
    registry: ProviderRegistry,
    state: str,
) -> dict[str, object]:
    config = loaded.fetch_provider.capabilities()
    return {
        "schema_version": "showra.cninfo-canonical-source-fetch-preflight.v1",
        "organization_ref": str(context.organization_id),
        "study_ref": str(context.run.study_id),
        "search_run_ref": str(context.run.id),
        "candidate_observation_ref": str(context.candidate.id),
        "candidate_observation_hash": context.candidate.observation_hash,
        "source_locator_ref": context.locator.locator_ref,
        "source_locator_hash": context.locator.locator_hash,
        "source_ref": context.locator.source_ref,
        "source_fetch_intent_ref": context.source_fetch_intent_ref,
        "operation_key": context.operation_key,
        "attempt_ordinal": _SOURCE_FETCH_ATTEMPT_ORDINAL_V1,
        "fetch_provider_binding_ref": str(context.binding.id),
        "fetch_provider_binding_hash": search_provider_binding_fingerprint(context.binding),
        "provider_config_hash": config.config_hash,
        "provider_registry_snapshot_hash": registry.snapshot().content_hash,
        "source_fetch_admission_ref": admission.admission_ref,
        "source_fetch_admission_hash": canonical_sha256(admission.model_dump(mode="json")),
        "source_fetch_admission_payload_hash": admission.payload_hash,
        "mandate_document_authority_hash": context.document_authority_hash,
        "mandate_cycle_authority_hash": context.cycle_authority_hash,
        "locator_key_id": loaded.locator_keyring.key_id,
        "locator_key_version": loaded.locator_keyring.key_version,
        "locator_rotation_epoch": loaded.locator_keyring.rotation_epoch,
        "admission_issuer_ref": loaded.admission_issuer.issuer_ref,
        "admission_issuer_key_id": loaded.admission_issuer.issuer_key_id,
        "admission_issuer_key_version": loaded.admission_issuer.issuer_key_version,
        "admission_revocation_epoch": loaded.admission_issuer.revocation_epoch,
        "source_fetch_attempt_ref": (
            str(context.existing_attempt.id) if context.existing_attempt is not None else None
        ),
        "authority_pin_ref": None,
        "authority_pin_hash": None,
        "source_evidence_snapshot_ref": None,
        "source_evidence_snapshot_hash": None,
        "state": state,
        "network_request_count": 0,
        "database_write_count": 0,
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }


@transaction.atomic
def _committed_preflight(
    *,
    context: _SourceFetchContext,
) -> CanonicalSourceFetchV2PreflightV1:
    """Rebuild a committed receipt only from immutable persisted authority."""

    _set_live_shadow_organization_context(context.organization_id)
    attempt = context.existing_attempt
    if attempt is None:
        _fail("SOURCE_FETCH_V2_COMMITTED_ATTEMPT_MISSING")
    execution = _committed_execution(
        context=context,
        attempt=attempt,
        state="ALREADY_COMMITTED",
        provider_call_count=0,
        network_request_count=0,
    )
    try:
        pin = CanonicalSourceFetchV2AuthorityPin.objects.get(
            organization_id=context.organization_id,
            source_fetch_attempt=attempt,
        )
        admission = SourceFetchAdmissionRecordV1.model_validate_json(
            json.dumps(pin.source_fetch_admission_document),
            strict=False,
        )
        config = SourceFetchProviderConfigV2.model_validate_json(
            json.dumps(pin.provider_config_document),
            strict=False,
        )
        pin.full_clean()
    except (
        CanonicalSourceFetchV2AuthorityPin.DoesNotExist,
        ValidationError,
        ValueError,
    ):
        _fail("SOURCE_FETCH_V2_PERSISTED_AUTHORITY_INVALID")
    document: dict[str, object] = {
        "schema_version": "showra.cninfo-canonical-source-fetch-preflight.v1",
        "organization_ref": str(context.organization_id),
        "study_ref": str(context.run.study_id),
        "search_run_ref": str(context.run.id),
        "candidate_observation_ref": str(context.candidate.id),
        "candidate_observation_hash": context.candidate.observation_hash,
        "source_locator_ref": context.locator.locator_ref,
        "source_locator_hash": context.locator.locator_hash,
        "source_ref": context.locator.source_ref,
        "source_fetch_intent_ref": context.source_fetch_intent_ref,
        "operation_key": context.operation_key,
        "attempt_ordinal": _SOURCE_FETCH_ATTEMPT_ORDINAL_V1,
        "fetch_provider_binding_ref": str(context.binding.id),
        "fetch_provider_binding_hash": search_provider_binding_fingerprint(context.binding),
        "provider_config_hash": config.config_hash,
        "provider_registry_snapshot_hash": pin.registry_snapshot_hash,
        "source_fetch_admission_ref": admission.admission_ref,
        "source_fetch_admission_hash": pin.source_fetch_admission_hash,
        "source_fetch_admission_payload_hash": admission.payload_hash,
        "mandate_document_authority_hash": context.document_authority_hash,
        "mandate_cycle_authority_hash": context.cycle_authority_hash,
        # Locator key identifiers were intentionally never persisted.  A
        # committed replay must not reload current key material merely to fill
        # presentation metadata.
        "locator_key_id": None,
        "locator_key_version": None,
        "locator_rotation_epoch": context.locator.revocation_epoch,
        "admission_issuer_ref": admission.issuer_ref,
        "admission_issuer_key_id": admission.issuer_key_id,
        "admission_issuer_key_version": admission.issuer_key_version,
        "admission_revocation_epoch": admission.revocation_epoch,
        "source_fetch_attempt_ref": str(attempt.id),
        "authority_pin_ref": str(pin.id),
        "authority_pin_hash": pin.authority_pin_hash,
        "source_evidence_snapshot_ref": str(execution.source_evidence_snapshot_id),
        "source_evidence_snapshot_hash": execution.source_evidence_snapshot_hash,
        "state": "ALREADY_COMMITTED",
        "network_request_count": 0,
        "database_write_count": 0,
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    return CanonicalSourceFetchV2PreflightV1(
        organization_id=context.organization_id,
        study_id=context.run.study_id,
        search_run_id=context.run.id,
        candidate_observation_id=context.candidate.id,
        candidate_observation_hash=context.candidate.observation_hash,
        source_locator_ref=context.locator.locator_ref,
        source_locator_hash=context.locator.locator_hash,
        source_ref=context.locator.source_ref,
        source_fetch_intent_ref=context.source_fetch_intent_ref,
        operation_key=context.operation_key,
        attempt_ordinal=_SOURCE_FETCH_ATTEMPT_ORDINAL_V1,
        fetch_provider_binding_id=context.binding.id,
        fetch_provider_binding_hash=search_provider_binding_fingerprint(context.binding),
        provider_config_hash=config.config_hash,
        provider_registry_snapshot_hash=pin.registry_snapshot_hash,
        source_fetch_admission_ref=admission.admission_ref,
        source_fetch_admission_hash=pin.source_fetch_admission_hash,
        source_fetch_admission_payload_hash=admission.payload_hash,
        mandate_document_authority_hash=context.document_authority_hash,
        mandate_cycle_authority_hash=context.cycle_authority_hash,
        locator_key_id=None,
        locator_key_version=None,
        locator_rotation_epoch=context.locator.revocation_epoch,
        admission_issuer_ref=admission.issuer_ref,
        admission_issuer_key_id=admission.issuer_key_id,
        admission_issuer_key_version=admission.issuer_key_version,
        admission_revocation_epoch=admission.revocation_epoch,
        source_fetch_attempt_id=attempt.id,
        authority_pin_id=pin.id,
        authority_pin_hash=pin.authority_pin_hash,
        source_evidence_snapshot_id=execution.source_evidence_snapshot_id,
        source_evidence_snapshot_hash=execution.source_evidence_snapshot_hash,
        preflight_hash=canonical_sha256(document),
        state="ALREADY_COMMITTED",
    )


def _preflight_canonical_source_fetch_v2_with_dependencies_v1(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    environment: dict[str, str] | None = None,
    transport: Any = None,
) -> CanonicalSourceFetchV2PreflightV1:
    """Validate every current gate without network, ledger writes, or files."""

    organization_uuid = _uuid(
        organization_id,
        code="SOURCE_FETCH_V2_ORCHESTRATION_ORGANIZATION_INVALID",
    )
    candidate_uuid = _uuid(
        candidate_observation_id,
        code="SOURCE_FETCH_V2_ORCHESTRATION_CANDIDATE_INVALID",
    )
    run_uuid = _uuid(
        search_run_id,
        code="SOURCE_FETCH_V2_ORCHESTRATION_RUN_INVALID",
    )
    context = _load_context(
        organization_id=organization_uuid,
        search_run_id=run_uuid,
        candidate_observation_id=candidate_uuid,
    )
    state: Literal["READY", "RESERVED", "ALREADY_COMMITTED"] = "READY"
    if context.existing_attempt is not None:
        if context.existing_attempt.status == SearchAttemptStatus.SUCCEEDED:
            return _committed_preflight(context=context)
        elif context.existing_attempt.status == SearchAttemptStatus.RESERVED:
            state = "RESERVED"
        else:
            _fail("SOURCE_FETCH_V2_RESPONSE_RECONCILIATION_REQUIRED")
    context = _assert_current_fetch_authority(context=context)
    with _loaded_context(
        context=context,
        environment=environment,
        transport=transport,
    ) as loaded:
        if loaded.locator_keyring.rotation_epoch != context.locator.revocation_epoch:
            _fail("SOURCE_FETCH_V2_LOCATOR_KEY_EPOCH_MISMATCH")
        checked_at = _database_now()
        persisted_pin: CanonicalSourceFetchV2AuthorityPin | None = None
        if state == "RESERVED":
            persisted_pin, admission, persisted_config = _persisted_authority(context=context)
        else:
            admission = _new_admission(
                context=context,
                loaded=loaded,
                checked_at=checked_at,
            )
        registry = _registry(
            context=context,
            loaded=loaded,
            admission=admission,
        )
        if persisted_pin is not None and (
            registry.snapshot().model_dump(mode="json") != persisted_pin.registry_snapshot_document
            or loaded.fetch_provider.capabilities().model_dump(mode="json")
            != persisted_config.model_dump(mode="json")
        ):
            _fail("SOURCE_FETCH_V2_PERSISTED_AUTHORITY_INVALID")
        document = _preflight_document(
            context=context,
            loaded=loaded,
            admission=admission,
            registry=registry,
            state=state,
        )
        if persisted_pin is not None:
            document.update(
                {
                    "authority_pin_ref": str(persisted_pin.id),
                    "authority_pin_hash": persisted_pin.authority_pin_hash,
                }
            )
    preflight_hash = canonical_sha256(document)
    return CanonicalSourceFetchV2PreflightV1(
        organization_id=context.organization_id,
        study_id=context.run.study_id,
        search_run_id=context.run.id,
        candidate_observation_id=context.candidate.id,
        candidate_observation_hash=context.candidate.observation_hash,
        source_locator_ref=context.locator.locator_ref,
        source_locator_hash=context.locator.locator_hash,
        source_ref=context.locator.source_ref,
        source_fetch_intent_ref=context.source_fetch_intent_ref,
        operation_key=context.operation_key,
        attempt_ordinal=_SOURCE_FETCH_ATTEMPT_ORDINAL_V1,
        fetch_provider_binding_id=context.binding.id,
        fetch_provider_binding_hash=search_provider_binding_fingerprint(context.binding),
        provider_config_hash=document["provider_config_hash"],
        provider_registry_snapshot_hash=document["provider_registry_snapshot_hash"],
        source_fetch_admission_ref=admission.admission_ref,
        source_fetch_admission_hash=canonical_sha256(admission.model_dump(mode="json")),
        source_fetch_admission_payload_hash=admission.payload_hash,
        mandate_document_authority_hash=context.document_authority_hash,
        mandate_cycle_authority_hash=context.cycle_authority_hash,
        locator_key_id=document["locator_key_id"],
        locator_key_version=document["locator_key_version"],
        locator_rotation_epoch=document["locator_rotation_epoch"],
        admission_issuer_ref=document["admission_issuer_ref"],
        admission_issuer_key_id=document["admission_issuer_key_id"],
        admission_issuer_key_version=document["admission_issuer_key_version"],
        admission_revocation_epoch=document["admission_revocation_epoch"],
        source_fetch_attempt_id=(
            context.existing_attempt.id if context.existing_attempt is not None else None
        ),
        authority_pin_id=(persisted_pin.id if persisted_pin is not None else None),
        authority_pin_hash=(
            persisted_pin.authority_pin_hash if persisted_pin is not None else None
        ),
        source_evidence_snapshot_id=None,
        source_evidence_snapshot_hash=None,
        preflight_hash=preflight_hash,
        state=state,
    )


def _run_canonical_source_fetch_v2_with_dependencies_v1(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    environment: dict[str, str] | None = None,
    transport: Any = None,
) -> CanonicalSourceFetchV2ExecutionV1:
    """Execute one preclaimed official PDF GET and atomically commit evidence."""

    organization_uuid = _uuid(
        organization_id,
        code="SOURCE_FETCH_V2_ORCHESTRATION_ORGANIZATION_INVALID",
    )
    candidate_uuid = _uuid(
        candidate_observation_id,
        code="SOURCE_FETCH_V2_ORCHESTRATION_CANDIDATE_INVALID",
    )
    run_uuid = _uuid(
        search_run_id,
        code="SOURCE_FETCH_V2_ORCHESTRATION_RUN_INVALID",
    )
    context = _load_context(
        organization_id=organization_uuid,
        search_run_id=run_uuid,
        candidate_observation_id=candidate_uuid,
    )
    existing = context.existing_attempt
    if existing is not None:
        if existing.status == SearchAttemptStatus.SUCCEEDED:
            return _committed_execution(
                context=context,
                attempt=existing,
                state="ALREADY_COMMITTED",
                provider_call_count=0,
                network_request_count=0,
            )
        if existing.status == SearchAttemptStatus.RUNNING:
            try:
                fail_production_source_fetch_attempt(
                    organization_id=context.organization_id,
                    operation_key=context.operation_key,
                    status=SearchAttemptStatus.AMBIGUOUS,
                    error_code="SOURCE_FETCH_V2_RESPONSE_RECONCILIATION_REQUIRED",
                )
            except Exception as settlement_error:
                raise CanonicalSourceFetchV2OrchestrationConflict(
                    "SOURCE_FETCH_V2_FAILURE_SETTLEMENT_REQUIRED"
                ) from settlement_error
            _fail("SOURCE_FETCH_V2_RESPONSE_RECONCILIATION_REQUIRED")
        if existing.status != SearchAttemptStatus.RESERVED:
            _fail("SOURCE_FETCH_V2_RESPONSE_RECONCILIATION_REQUIRED")
    context = _assert_current_fetch_authority(context=context)

    store: ImmutableEncryptedTransferStoreV1 | None = None
    with _loaded_context(
        context=context,
        environment=environment,
        transport=transport,
    ) as loaded:
        if loaded.locator_keyring.rotation_epoch != context.locator.revocation_epoch:
            _fail("SOURCE_FETCH_V2_LOCATOR_KEY_EPOCH_MISMATCH")
        # Validate and create the durable local transfer root before claiming
        # database capacity, so a filesystem configuration error cannot strand
        # a RESERVED attempt.
        store = ImmutableEncryptedTransferStoreV1(root=Path(loaded.transfer_root))
        checked_at = _database_now()
        admission = (
            _persisted_admission(context=context)
            if existing is not None
            else _new_admission(
                context=context,
                loaded=loaded,
                checked_at=checked_at,
            )
        )
        registry = _registry(
            context=context,
            loaded=loaded,
            admission=admission,
        )
        claim = (
            _claim_from_persisted_attempt(context=context)
            if existing is not None
            else reserve_canonical_source_fetch_v2(
                organization_id=context.organization_id,
                search_run_id=context.run.id,
                candidate_observation_id=context.candidate.id,
                fetch_provider_binding_id=context.binding.id,
                source_fetch_intent_ref=context.source_fetch_intent_ref,
                attempt_ordinal=_SOURCE_FETCH_ATTEMPT_ORDINAL_V1,
                source_ref=context.locator.source_ref,
                source_locator_ref=context.locator.locator_ref,
                source_locator_hash=context.locator.locator_hash,
                network_audience=(CNINFO_CANONICAL_SOURCE_FETCH_NETWORK_AUDIENCE_V2),
                redemption_ttl=_SOURCE_LOCATOR_REDEMPTION_TTL,
                provider_registry=registry,
                source_fetch_admission=admission,
            )
        )
        began = False
        try:
            begin_canonical_source_fetch_v2(
                organization_id=context.organization_id,
                claim=claim,
            )
            began = True
            staged = execute_preclaimed_source_fetch_v2(
                organization_id=context.organization_id,
                claim=claim,
                network_audience=(CNINFO_CANONICAL_SOURCE_FETCH_NETWORK_AUDIENCE_V2),
                source_locator_encryption_key=(loaded.locator_keyring.encryption_key),
                provider_registry=registry,
                transfer_store=store,
            )
            commit_source_fetch_receipt_v2(
                organization_id=context.organization_id,
                source_fetch_attempt_id=claim.source_fetch_attempt_id,
                staged_result=staged.commit_descriptor(),
                transfer_store=store,
                receipt_verifier=loaded.fetch_provider,
                source_locator_encryption_key=(loaded.locator_keyring.encryption_key),
                actual_cost_micros=0,
            )
        except Exception as execution_error:
            attempt = _reload_attempt(
                organization_id=context.organization_id,
                source_fetch_attempt_id=claim.source_fetch_attempt_id,
            )
            if attempt.status == SearchAttemptStatus.SUCCEEDED:
                return _committed_execution(
                    context=context,
                    attempt=attempt,
                    state="ALREADY_COMMITTED",
                    provider_call_count=1,
                    network_request_count=1,
                )
            if began and attempt.status == SearchAttemptStatus.RUNNING:
                try:
                    fail_production_source_fetch_attempt(
                        organization_id=context.organization_id,
                        operation_key=claim.operation_key,
                        status=SearchAttemptStatus.AMBIGUOUS,
                        error_code="SOURCE_FETCH_V2_EXECUTION_AMBIGUOUS",
                    )
                except Exception as settlement_error:
                    raise CanonicalSourceFetchV2OrchestrationConflict(
                        "SOURCE_FETCH_V2_FAILURE_SETTLEMENT_REQUIRED"
                    ) from settlement_error
            raise CanonicalSourceFetchV2OrchestrationConflict(
                "SOURCE_FETCH_V2_EXECUTION_FAILED_CLOSED"
            ) from execution_error
        finally:
            if store is not None:
                store.close()
    attempt = _reload_attempt(
        organization_id=context.organization_id,
        source_fetch_attempt_id=claim.source_fetch_attempt_id,
    )
    return _committed_execution(
        context=context,
        attempt=attempt,
        state="COMMITTED",
        provider_call_count=1,
        network_request_count=1,
    )


def preflight_canonical_source_fetch_v2(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
) -> CanonicalSourceFetchV2PreflightV1:
    """Production preflight; callers supply only exact opaque ledger refs."""

    return _preflight_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization_id,
        search_run_id=search_run_id,
        candidate_observation_id=candidate_observation_id,
    )


def run_canonical_source_fetch_v2(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
) -> CanonicalSourceFetchV2ExecutionV1:
    """Production execution; Provider and secret dependencies are server-owned."""

    return _run_canonical_source_fetch_v2_with_dependencies_v1(
        organization_id=organization_id,
        search_run_id=search_run_id,
        candidate_observation_id=candidate_observation_id,
    )


__all__ = [
    "CNINFO_CANONICAL_SOURCE_FETCH_NETWORK_AUDIENCE_V2",
    "CanonicalSourceFetchV2ExecutionV1",
    "CanonicalSourceFetchV2OrchestrationConflict",
    "CanonicalSourceFetchV2PreflightV1",
    "preflight_canonical_source_fetch_v2",
    "run_canonical_source_fetch_v2",
]
