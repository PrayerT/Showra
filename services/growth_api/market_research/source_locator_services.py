"""Trusted two-stage persistence and redemption for LIVE source locators.

The search Network sink calls ``persist_search_result_source_locator`` only
after the accepted candidate and page receipt exist.  Ordinary control-plane
code receives a ref/hash pair, never the URL or ciphertext.  After a real
``SourceFetchAttempt`` reservation freezes that pair,
``issue_source_fetch_locator_redemption`` creates a second, short-lived
attempt/audience-bound capability.  Only a RUNNING fetch attempt may redeem it.

These services intentionally perform no network or DNS work.  The source-fetch
Network worker must still resolve and pin public addresses, revalidate every
redirect, and enforce its egress policy.
"""

from __future__ import annotations

import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import NoReturn
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from growth_runtime.live_source_locator_store import (
    EncryptedPersistentSourceLocatorV2,
    PersistentSourceLocatorBindingV2,
    PersistentSourceLocatorRefV2,
    SourceLocatorRedemptionCapabilityV2,
    SourceLocatorStoreError,
    canonicalize_https_source_url,
    open_persistent_source_locator_v2,
    seal_persistent_source_locator_v2,
)
from market_research.models import (
    EncryptedSourceLocator,
    LiveShadowLineageState,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SourceFetchAttempt,
    SourceLocatorRedemptionGrant,
    SourceLocatorRedemptionTerminalReason,
    SourceLocatorRevocation,
    canonical_sha256,
    persistent_source_locator_binding_document,
    source_locator_redemption_document,
)
from market_research.services import _set_live_shadow_organization_context

_MAX_PERSISTENT_LOCATOR_TTL = timedelta(days=7)
_MAX_REDEMPTION_TTL = timedelta(minutes=10)


class PersistentSourceLocatorError(RuntimeError):
    """Sanitized fail-closed error; values, URL and key are never rendered."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _fail(code: str) -> NoReturn:
    raise PersistentSourceLocatorError(code)


def _validated_now(value: datetime | None) -> datetime:
    if value is None and connection.vendor == "postgresql":
        # Locator authority is compared with reservation timestamps written by
        # the LIVE Shadow monotonic database clock.  Raw ``clock_timestamp()``
        # can lag that logical clock after an earlier boundary was persisted,
        # making a freshly reserved attempt appear to start in the future.
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.growth_live_shadow_monotonic_now()")
            row = cursor.fetchone()
        resolved = row[0] if row else None
    else:
        resolved = value or timezone.now()
    if not isinstance(resolved, datetime) or resolved.tzinfo is None:
        _fail("SOURCE_LOCATOR_CLOCK_REJECTED")
    return resolved.astimezone(UTC)


def _validate_ttl(ttl: timedelta, *, maximum: timedelta) -> None:
    if not isinstance(ttl, timedelta) or ttl <= timedelta(0) or ttl > maximum:
        _fail("SOURCE_LOCATOR_TTL_REJECTED")


def _origin(source_url: str) -> str:
    canonical = canonicalize_https_source_url(source_url)
    parsed = urlsplit(canonical)
    return urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))


def _binding_from_graph(
    *,
    candidate: SearchCandidateObservation,
    source_ref: str,
    source_document_hash: str,
    revocation_epoch: int,
    rotation_ordinal: int,
) -> PersistentSourceLocatorBindingV2:
    run = candidate.search_run
    study = run.study
    binding = run.provider_binding
    return PersistentSourceLocatorBindingV2(
        organization_id=str(candidate.organization_id),
        runtime_binding_ref=str(study.runtime_binding_id),
        binding_epoch=study.runtime_activation_epoch,
        binding_generation=study.runtime_generation,
        study_ref=str(study.id),
        search_attempt_ref=str(candidate.page_receipt.search_attempt_id),
        search_result_ref=str(candidate.page_receipt_id),
        candidate_ref=str(candidate.id),
        source_ref=source_ref,
        source_ref_document_hash=source_document_hash,
        provider_binding_ref=str(binding.id),
        provider_id=binding.provider_id,
        provider_version=binding.provider_version,
        provider_config_hash=binding.capability_hash,
        provider_registry_hash=binding.registry_snapshot_hash,
        source_policy_set_hash=binding.source_policy_set_hash,
        source_policy_hash=binding.source_policy_hash,
        network_policy_hash=binding.network_policy_hash,
        revocation_epoch=revocation_epoch,
        rotation_ordinal=rotation_ordinal,
    )


def _binding_from_locator(locator: EncryptedSourceLocator) -> PersistentSourceLocatorBindingV2:
    document = persistent_source_locator_binding_document(locator)
    document.pop("schema_version")
    return PersistentSourceLocatorBindingV2(**document)  # type: ignore[arg-type]


def _encrypted_from_locator(locator: EncryptedSourceLocator) -> EncryptedPersistentSourceLocatorV2:
    return EncryptedPersistentSourceLocatorV2(
        locator_ref=locator.locator_ref,
        locator_hash=locator.locator_hash,
        binding_hash=locator.binding_hash,
        encryption_nonce=bytes(locator.encryption_nonce),
        ciphertext=bytes(locator.ciphertext),
        issued_at=locator.issued_at,
        expires_at=locator.expires_at,
    )


def _active_locator_lineage(locator: EncryptedSourceLocator, *, now: datetime) -> bool:
    runtime = locator.runtime_binding
    study = locator.study
    binding = locator.search_provider_binding
    return (
        runtime.activation_epoch == locator.runtime_activation_epoch
        and runtime.generation == locator.runtime_generation
        and runtime.desired_state == "RUNNING"
        and runtime.observed_state == "RUNNING"
        and study.lineage_state == LiveShadowLineageState.BOUND
        and study.runtime_binding_id == locator.runtime_binding_id
        and study.runtime_activation_epoch == locator.runtime_activation_epoch
        and study.runtime_generation == locator.runtime_generation
        and study.admitted_at <= now < study.expires_at
        and binding.admitted_at <= now
        and (binding.expires_at is None or now < binding.expires_at)
        and (binding.source_policy_expires_at is None or now < binding.source_policy_expires_at)
    )


def _existing_locator_ref(
    *,
    locator: EncryptedSourceLocator,
    expected_binding: PersistentSourceLocatorBindingV2,
    canonical_url: str,
    encryption_key: bytes,
    now: datetime,
) -> PersistentSourceLocatorRefV2:
    if persistent_source_locator_binding_document(locator) != expected_binding.document():
        _fail("SOURCE_LOCATOR_LINEAGE_MISMATCH")
    try:
        stored_url = open_persistent_source_locator_v2(
            encrypted=_encrypted_from_locator(locator),
            binding=expected_binding,
            encryption_key=encryption_key,
            now=now,
        )
    except SourceLocatorStoreError:
        _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    if not hmac.compare_digest(stored_url, canonical_url):
        _fail("SOURCE_LOCATOR_LINEAGE_MISMATCH")
    return PersistentSourceLocatorRefV2(
        locator_ref=locator.locator_ref,
        locator_hash=locator.locator_hash,
    )


def persist_search_result_source_locator(
    *,
    organization_id: UUID,
    candidate_observation_id: UUID,
    source_ref: str,
    source_url: str,
    encryption_key: bytes,
    revocation_epoch: int,
    ttl: timedelta,
    issued_at: datetime | None = None,
) -> PersistentSourceLocatorRefV2:
    """Stage A: encrypt one accepted result URL and persist only ciphertext."""

    _validate_ttl(ttl, maximum=_MAX_PERSISTENT_LOCATOR_TTL)
    now = _validated_now(issued_at)
    try:
        canonical_url = canonicalize_https_source_url(source_url)
    except SourceLocatorStoreError:
        _fail("SOURCE_LOCATOR_URL_REJECTED")
    if not isinstance(revocation_epoch, int) or isinstance(revocation_epoch, bool):
        _fail("SOURCE_LOCATOR_REVOCATION_EPOCH_REJECTED")
    if revocation_epoch < 1:
        _fail("SOURCE_LOCATOR_REVOCATION_EPOCH_REJECTED")

    try:
        with transaction.atomic():
            candidate = (
                SearchCandidateObservation.objects.select_for_update()
                .select_related(
                    "search_run__study__runtime_binding",
                    "search_run__provider_binding",
                    "page_receipt__search_attempt",
                )
                .get(id=candidate_observation_id, organization_id=organization_id)
            )
            run = candidate.search_run
            study = run.study
            binding = run.provider_binding
            page = candidate.page_receipt
            if (
                page.search_attempt.status != SearchAttemptStatus.SUCCEEDED
                or page.search_attempt.search_run_id != run.id
                or page.search_run_id != run.id
                or study.lineage_state != LiveShadowLineageState.BOUND
                or study.runtime_binding.activation_epoch != study.runtime_activation_epoch
                or study.runtime_binding.generation != study.runtime_generation
                or study.runtime_binding.desired_state != "RUNNING"
                or study.runtime_binding.observed_state != "RUNNING"
                or not (study.admitted_at <= now < study.expires_at)
                or not (binding.admitted_at <= now)
                or (binding.expires_at is not None and now >= binding.expires_at)
                or (
                    binding.source_policy_expires_at is not None
                    and now >= binding.source_policy_expires_at
                )
            ):
                _fail("SOURCE_LOCATOR_AUTHORITY_REJECTED")
            frozen = next(
                (
                    item
                    for item in candidate.source_ref_documents
                    if isinstance(item, dict) and item.get("source_ref") == source_ref
                ),
                None,
            )
            if frozen is None or not isinstance(frozen.get("source_uri"), str):
                _fail("SOURCE_LOCATOR_SOURCE_REF_REJECTED")
            try:
                if _origin(canonical_url) != _origin(frozen["source_uri"]):
                    _fail("SOURCE_LOCATOR_SOURCE_REF_REJECTED")
            except SourceLocatorStoreError:
                _fail("SOURCE_LOCATOR_SOURCE_REF_REJECTED")
            source_document_hash = canonical_sha256(
                {
                    "document_id": frozen.get("document_id"),
                    "source_id": frozen.get("source_id"),
                    "source_policy_hash": binding.source_policy_hash,
                    "source_ref": frozen.get("source_ref"),
                    "source_uri": frozen.get("source_uri"),
                }
            )
            latest = (
                EncryptedSourceLocator.objects.filter(
                    organization_id=organization_id,
                    candidate_observation=candidate,
                    source_ref=source_ref,
                    source_document_hash=source_document_hash,
                )
                .order_by("-rotation_ordinal")
                .first()
            )
            rotation_ordinal = 1
            if latest is None:
                if revocation_epoch != 1:
                    _fail("SOURCE_LOCATOR_REVOCATION_EPOCH_REJECTED")
            else:
                revocation = SourceLocatorRevocation.objects.filter(source_locator=latest).first()
                if revocation is None and now < latest.expires_at:
                    persistent_binding = _binding_from_graph(
                        candidate=candidate,
                        source_ref=source_ref,
                        source_document_hash=source_document_hash,
                        revocation_epoch=revocation_epoch,
                        rotation_ordinal=latest.rotation_ordinal,
                    )
                    return _existing_locator_ref(
                        locator=latest,
                        expected_binding=persistent_binding,
                        canonical_url=canonical_url,
                        encryption_key=encryption_key,
                        now=now,
                    )
                expected_epoch = (
                    revocation.revocation_epoch
                    if revocation is not None
                    else latest.revocation_epoch
                )
                if (
                    revocation_epoch != expected_epoch
                    or now < latest.issued_at
                    or (revocation is not None and now < revocation.revoked_at)
                ):
                    _fail("SOURCE_LOCATOR_REVOCATION_EPOCH_REJECTED")
                _existing_locator_ref(
                    locator=latest,
                    expected_binding=_binding_from_locator(latest),
                    canonical_url=canonical_url,
                    encryption_key=encryption_key,
                    now=latest.expires_at - timedelta(microseconds=1),
                )
                rotation_ordinal = latest.rotation_ordinal + 1
            persistent_binding = _binding_from_graph(
                candidate=candidate,
                source_ref=source_ref,
                source_document_hash=source_document_hash,
                revocation_epoch=revocation_epoch,
                rotation_ordinal=rotation_ordinal,
            )
            sealed = seal_persistent_source_locator_v2(
                source_url=canonical_url,
                binding=persistent_binding,
                encryption_key=encryption_key,
                issued_at=now,
                ttl=ttl,
            )
            locator = EncryptedSourceLocator(
                organization_id=organization_id,
                correlation_id=candidate.correlation_id,
                runtime_binding=study.runtime_binding,
                runtime_activation_epoch=study.runtime_activation_epoch,
                runtime_generation=study.runtime_generation,
                study=study,
                search_attempt=page.search_attempt,
                search_result=page,
                candidate_observation=candidate,
                search_provider_binding=binding,
                source_ref=source_ref,
                source_document_hash=source_document_hash,
                provider_id=binding.provider_id,
                provider_version=binding.provider_version,
                provider_config_hash=binding.capability_hash,
                provider_registry_hash=binding.registry_snapshot_hash,
                source_policy_set_hash=binding.source_policy_set_hash,
                source_policy_hash=binding.source_policy_hash,
                network_policy_hash=binding.network_policy_hash,
                revocation_epoch=revocation_epoch,
                rotation_ordinal=rotation_ordinal,
                locator_ref=sealed.locator_ref,
                locator_hash=sealed.locator_hash,
                binding_hash=sealed.binding_hash,
                encryption_nonce=sealed.encryption_nonce,
                ciphertext=sealed.ciphertext,
                issued_at=sealed.issued_at,
                expires_at=sealed.expires_at,
            )
            locator.full_clean()
            locator.save(force_insert=True)
    except PersistentSourceLocatorError:
        raise
    except SearchCandidateObservation.DoesNotExist:
        _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    except (IntegrityError, ValidationError, SourceLocatorStoreError):
        _fail("SOURCE_LOCATOR_PERSIST_REJECTED")
    return PersistentSourceLocatorRefV2(
        locator_ref=locator.locator_ref,
        locator_hash=locator.locator_hash,
    )


def issue_source_fetch_locator_redemption(
    *,
    organization_id: UUID,
    locator_ref: str,
    locator_hash: str,
    source_fetch_attempt_id: UUID,
    audience: str,
    ttl: timedelta,
    issued_at: datetime | None = None,
) -> SourceLocatorRedemptionCapabilityV2:
    """Stage B: issue one attempt/audience-bound redemption capability."""

    _validate_ttl(ttl, maximum=_MAX_REDEMPTION_TTL)
    now = _validated_now(issued_at)
    try:
        locator_capability = PersistentSourceLocatorRefV2(
            locator_ref=locator_ref,
            locator_hash=locator_hash,
        )
    except SourceLocatorStoreError:
        _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    if not isinstance(audience, str) or not audience:
        _fail("SOURCE_LOCATOR_AUDIENCE_REJECTED")

    try:
        with transaction.atomic():
            organization_id = _set_live_shadow_organization_context(organization_id)
            locator = (
                EncryptedSourceLocator.objects.select_for_update()
                .select_related("runtime_binding", "study", "search_provider_binding")
                .get(locator_ref=locator_capability.locator_ref, organization_id=organization_id)
            )
            attempt = (
                SourceFetchAttempt.objects.select_for_update()
                .select_related("search_run", "candidate_observation")
                .get(id=source_fetch_attempt_id, organization_id=organization_id)
            )
            if not hmac.compare_digest(locator.locator_hash, locator_capability.locator_hash):
                _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            if SourceLocatorRevocation.objects.filter(source_locator=locator).exists():
                _fail("SOURCE_LOCATOR_REVOKED")
            if not _active_locator_lineage(locator, now=now) or now >= locator.expires_at:
                _fail("SOURCE_LOCATOR_AUTHORITY_REJECTED")
            if (
                attempt.status != SearchAttemptStatus.RESERVED
                or attempt.operation_key is None
                or attempt.provider_admission_id is None
                or attempt.reservation_expires_at is None
                or now < attempt.reserved_at
                or now >= attempt.reservation_expires_at
                or locator.candidate_observation_id != attempt.candidate_observation_id
                or locator.study_id != attempt.search_run.study_id
                or locator.source_ref != attempt.source_ref
                or locator.source_document_hash != attempt.source_document_hash
                or locator.locator_ref != attempt.source_locator_capability_ref
                or locator.locator_hash != attempt.source_locator_capability_hash
            ):
                _fail("SOURCE_LOCATOR_FETCH_ATTEMPT_MISMATCH")
            existing = SourceLocatorRedemptionGrant.objects.filter(
                source_fetch_attempt=attempt
            ).first()
            if existing is not None:
                if (
                    existing.terminal_at is not None
                    or existing.source_locator_id != locator.id
                    or existing.audience != audience
                ):
                    _fail("SOURCE_LOCATOR_CAPABILITY_REPLAYED")
                return SourceLocatorRedemptionCapabilityV2(
                    capability_ref=existing.capability_ref,
                    capability_hash=existing.capability_hash,
                )
            expires_at = now + ttl
            if expires_at > locator.expires_at or expires_at > attempt.reservation_expires_at:
                _fail("SOURCE_LOCATOR_TTL_REJECTED")
            capability_ref = f"source-locator-redemption:{secrets.token_urlsafe(24)}"
            issuance_nonce = canonical_sha256(
                {"nonce": secrets.token_urlsafe(32), "capability_ref": capability_ref}
            )
            grant = SourceLocatorRedemptionGrant(
                organization_id=organization_id,
                correlation_id=locator.correlation_id,
                source_locator=locator,
                source_fetch_attempt=attempt,
                capability_ref=capability_ref,
                capability_hash="sha256:" + "0" * 64,
                issuance_nonce=issuance_nonce,
                audience=audience,
                runtime_activation_epoch=locator.runtime_activation_epoch,
                runtime_generation=locator.runtime_generation,
                locator_revocation_epoch=locator.revocation_epoch,
                fetch_attempt_reservation_hash=attempt.reservation_hash,
                fetch_execution_request_hash=attempt.execution_request_hash,
                issued_at=now,
                expires_at=expires_at,
                terminal_reason="",
            )
            grant.capability_hash = canonical_sha256(source_locator_redemption_document(grant))
            grant.full_clean()
            grant.save(force_insert=True)
    except PersistentSourceLocatorError:
        raise
    except (EncryptedSourceLocator.DoesNotExist, SourceFetchAttempt.DoesNotExist):
        _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    except (IntegrityError, ValidationError):
        _fail("SOURCE_LOCATOR_ISSUE_REJECTED")
    return SourceLocatorRedemptionCapabilityV2(
        capability_ref=grant.capability_ref,
        capability_hash=grant.capability_hash,
    )


def _terminalize(
    grant: SourceLocatorRedemptionGrant,
    *,
    now: datetime,
    reason: str,
) -> None:
    grant.terminal_at = now
    grant.terminal_reason = reason
    grant.full_clean()
    grant.save(update_fields=["terminal_at", "terminal_reason", "updated_at"])


def redeem_source_fetch_locator(
    *,
    organization_id: UUID,
    capability_ref: str,
    capability_hash: str,
    source_fetch_attempt_id: UUID,
    audience: str,
    encryption_key: bytes,
    redeemed_at: datetime | None = None,
) -> str:
    """Atomically consume Stage B and return the URL only to the fetch layer."""

    now = _validated_now(redeemed_at)
    try:
        presented = SourceLocatorRedemptionCapabilityV2(
            capability_ref=capability_ref,
            capability_hash=capability_hash,
        )
    except SourceLocatorStoreError:
        _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    terminal_error: str | None = None
    canonical_url: str | None = None
    try:
        with transaction.atomic():
            organization_id = _set_live_shadow_organization_context(organization_id)
            grant = (
                SourceLocatorRedemptionGrant.objects.select_for_update()
                .select_related("source_locator", "source_fetch_attempt")
                .get(capability_ref=presented.capability_ref)
            )
            locator = (
                EncryptedSourceLocator.objects.select_for_update()
                .select_related("runtime_binding", "study", "search_provider_binding")
                .get(id=grant.source_locator_id)
            )
            attempt = SourceFetchAttempt.objects.select_for_update().get(
                id=grant.source_fetch_attempt_id
            )
            grant.source_locator = locator
            grant.source_fetch_attempt = attempt
            if (
                grant.organization_id != organization_id
                or attempt.id != source_fetch_attempt_id
                or grant.audience != audience
                or not hmac.compare_digest(grant.capability_hash, presented.capability_hash)
                or canonical_sha256(source_locator_redemption_document(grant))
                != grant.capability_hash
            ):
                _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            if grant.terminal_at is not None:
                _fail("SOURCE_LOCATOR_CAPABILITY_REPLAYED")
            revoked = SourceLocatorRevocation.objects.filter(source_locator=locator).exists()
            if revoked or not _active_locator_lineage(locator, now=now):
                _terminalize(
                    grant,
                    now=now,
                    reason=SourceLocatorRedemptionTerminalReason.REVOKED,
                )
                terminal_error = "SOURCE_LOCATOR_REVOKED"
            elif (
                attempt.reservation_expires_at is None
                or now >= locator.expires_at
                or now >= grant.expires_at
                or now >= attempt.reservation_expires_at
            ):
                _terminalize(
                    grant,
                    now=now,
                    reason=SourceLocatorRedemptionTerminalReason.EXPIRED,
                )
                terminal_error = "SOURCE_LOCATOR_CAPABILITY_EXPIRED"
            elif (
                attempt.status != SearchAttemptStatus.RUNNING
                or attempt.network_started_at is None
                or locator.candidate_observation_id != attempt.candidate_observation_id
                or locator.source_ref != attempt.source_ref
                or locator.source_document_hash != attempt.source_document_hash
                or locator.locator_ref != attempt.source_locator_capability_ref
                or locator.locator_hash != attempt.source_locator_capability_hash
                or grant.fetch_attempt_reservation_hash != attempt.reservation_hash
                or grant.fetch_execution_request_hash != attempt.execution_request_hash
            ):
                _fail("SOURCE_LOCATOR_FETCH_ATTEMPT_MISMATCH")
            else:
                try:
                    canonical_url = open_persistent_source_locator_v2(
                        encrypted=_encrypted_from_locator(locator),
                        binding=_binding_from_locator(locator),
                        encryption_key=encryption_key,
                        now=now,
                    )
                except SourceLocatorStoreError:
                    _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
                _terminalize(
                    grant,
                    now=now,
                    reason=SourceLocatorRedemptionTerminalReason.REDEEMED,
                )
    except PersistentSourceLocatorError:
        raise
    except SourceLocatorRedemptionGrant.DoesNotExist:
        _fail("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    except (IntegrityError, ValidationError):
        _fail("SOURCE_LOCATOR_REDEEM_REJECTED")
    if terminal_error is not None:
        _fail(terminal_error)
    if canonical_url is None:
        _fail("SOURCE_LOCATOR_REDEEM_REJECTED")
    return canonical_url


def verify_source_fetch_snapshot_locator_v2(
    *,
    organization_id: UUID,
    source_fetch_attempt_id: UUID,
    exact_source_uri: str,
    encryption_key: bytes,
    captured_at: datetime,
) -> None:
    """Match a signed V2 snapshot URI to its redeemed encrypted sidecar.

    The exact URI is accepted only in process memory and is never returned or
    written.  Verification reopens the immutable locator at the Provider's
    capture timestamp and requires the one-time grant to have reached
    ``REDEEMED`` before that capture.  Both a first commit (RUNNING) and an
    exact response-loss replay (SUCCEEDED) are admitted.
    """

    now = _validated_now(captured_at)
    try:
        canonical_uri = canonicalize_https_source_url(exact_source_uri)
    except SourceLocatorStoreError:
        _fail("SOURCE_LOCATOR_SNAPSHOT_URI_REJECTED")
    try:
        with transaction.atomic():
            organization_id = _set_live_shadow_organization_context(organization_id)
            attempt = SourceFetchAttempt.objects.select_for_update().get(
                id=source_fetch_attempt_id,
                organization_id=organization_id,
            )
            grant = (
                SourceLocatorRedemptionGrant.objects.select_for_update()
                .select_related("source_locator")
                .get(source_fetch_attempt=attempt)
            )
            locator = (
                EncryptedSourceLocator.objects.select_for_update()
                .select_related("runtime_binding", "study", "search_provider_binding")
                .get(id=grant.source_locator_id)
            )
            if (
                attempt.status not in {SearchAttemptStatus.RUNNING, SearchAttemptStatus.SUCCEEDED}
                or attempt.network_started_at is None
                or now < attempt.network_started_at
                or grant.terminal_reason != SourceLocatorRedemptionTerminalReason.REDEEMED
                or grant.terminal_at is None
                or grant.terminal_at > now
                or locator.candidate_observation_id != attempt.candidate_observation_id
                or locator.source_ref != attempt.source_ref
                or locator.source_document_hash != attempt.source_document_hash
                or locator.locator_ref != attempt.source_locator_capability_ref
                or locator.locator_hash != attempt.source_locator_capability_hash
                or grant.fetch_attempt_reservation_hash != attempt.reservation_hash
                or grant.fetch_execution_request_hash != attempt.execution_request_hash
            ):
                _fail("SOURCE_LOCATOR_SNAPSHOT_LINEAGE_MISMATCH")
            try:
                stored_uri = open_persistent_source_locator_v2(
                    encrypted=_encrypted_from_locator(locator),
                    binding=_binding_from_locator(locator),
                    encryption_key=encryption_key,
                    now=now,
                )
            except SourceLocatorStoreError:
                _fail("SOURCE_LOCATOR_SNAPSHOT_LINEAGE_MISMATCH")
            if not hmac.compare_digest(stored_uri, canonical_uri):
                _fail("SOURCE_LOCATOR_SNAPSHOT_LINEAGE_MISMATCH")
    except PersistentSourceLocatorError:
        raise
    except (
        SourceFetchAttempt.DoesNotExist,
        SourceLocatorRedemptionGrant.DoesNotExist,
        EncryptedSourceLocator.DoesNotExist,
    ):
        _fail("SOURCE_LOCATOR_SNAPSHOT_LINEAGE_MISMATCH")


def revoke_source_locator(
    *,
    organization_id: UUID,
    locator_ref: str,
    reason_code: str,
    revoked_at: datetime | None = None,
) -> None:
    """Append one durable revocation; the encrypted locator is never mutated."""

    now = _validated_now(revoked_at)
    try:
        with transaction.atomic():
            locator_pointer = EncryptedSourceLocator.objects.only("candidate_observation_id").get(
                organization_id=organization_id,
                locator_ref=locator_ref,
            )
            SearchCandidateObservation.objects.select_for_update().get(
                id=locator_pointer.candidate_observation_id,
                organization_id=organization_id,
            )
            locator = EncryptedSourceLocator.objects.select_for_update().get(
                organization_id=organization_id,
                locator_ref=locator_ref,
            )
            if EncryptedSourceLocator.objects.filter(
                organization_id=organization_id,
                candidate_observation_id=locator.candidate_observation_id,
                source_ref=locator.source_ref,
                source_document_hash=locator.source_document_hash,
                rotation_ordinal__gt=locator.rotation_ordinal,
            ).exists():
                _fail("SOURCE_LOCATOR_REVOCATION_REJECTED")
            if SourceLocatorRevocation.objects.filter(source_locator=locator).exists():
                return
            revocation = SourceLocatorRevocation(
                organization_id=organization_id,
                correlation_id=locator.correlation_id,
                source_locator=locator,
                revocation_epoch=locator.revocation_epoch + 1,
                revoked_at=now,
                reason_code=reason_code,
            )
            revocation.full_clean()
            revocation.save(force_insert=True)
    except PersistentSourceLocatorError:
        raise
    except (
        EncryptedSourceLocator.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        IntegrityError,
        ValidationError,
    ):
        _fail("SOURCE_LOCATOR_REVOCATION_REJECTED")


__all__ = [
    "PersistentSourceLocatorError",
    "issue_source_fetch_locator_redemption",
    "persist_search_result_source_locator",
    "redeem_source_fetch_locator",
    "revoke_source_locator",
    "verify_source_fetch_snapshot_locator_v2",
]
