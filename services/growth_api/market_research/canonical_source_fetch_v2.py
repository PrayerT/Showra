"""Canonical exact-operation bridge for signed SourceFetch V2 receipts.

Durable state contains only the Search-frozen origin URI and encrypted locator
capabilities.  The exact document URI is redeemed only after the attempt is
durably RUNNING, is passed directly to the allowlisted Provider in memory, and
appears only inside the isolated staged transfer object.  Canonical
``SourceEvidenceSnapshot`` rows deliberately project the origin URI instead.

For allowlisted public HTML, the same receipt commit path also accepts an
explicit direct-public-read mode whose full URL was frozen on the discovery
observation.  It keeps every admission, budget, receipt and redaction gate but
does not require the optional encrypted locator/transfer hardening.

The legacy V1 loader and commit service are not changed by this module.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, NoReturn
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from django.db import transaction
from pydantic import ValidationError as PydanticValidationError

from market_research.models import (
    CanonicalSourceFetchV2AuthorityPin,
    EvidenceAuthorizationBasis,
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    SearchAttemptStatus,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
    SourceAccessMethod,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    canonical_sha256,
    canonical_source_fetch_v2_authority_pin_document,
)
from market_research.services import (
    MarketResearchConflict,
    MarketResearchScopeError,
    _clean_save,
    _database_now,
    _frozen_source_ref_document,
    _get_scoped,
    _reserve_production_source_fetch_attempt,
    _set_live_shadow_organization_context,
    _settle_source_fetch_capacity,
    begin_source_fetch_attempt_network,
    load_frozen_source_fetch_execution_request,
)
from market_research.source_locator_services import (
    PersistentSourceLocatorError,
    issue_source_fetch_locator_redemption,
    redeem_source_fetch_locator,
    verify_source_fetch_snapshot_locator_v2,
)
from providers.contracts import ExecutionMode, ProviderKind
from providers.live_source_fetch_contracts import (
    ADAPTER_FETCH_PROVENANCE_ONLY,
    LiveSourceFetchProviderV2,
    SourceFetchProviderConfigV2,
    SourceFetchRequestV2,
    SourceFetchSnapshotV2,
)
from providers.registry import (
    ProviderRegistry,
    RegistryPurpose,
    SourceFetchAdmissionRecordV1,
)


class CanonicalSourceFetchV2Conflict(MarketResearchConflict):
    """Sanitized V2 exact-operation failure."""


@dataclass(frozen=True, slots=True)
class CanonicalSourceFetchClaimV2:
    source_fetch_attempt_id: UUID
    source_fetch_intent_ref: str
    operation_key: str
    reservation_hash: str
    execution_request_hash: str
    source_locator_ref: str
    source_locator_hash: str
    redemption_capability_ref: str
    redemption_capability_hash: str
    authority_pin_id: UUID
    authority_pin_hash: str
    provider_registry_snapshot_hash: str
    provider_capabilities_hash: str
    source_fetch_admission_hash: str


@dataclass(frozen=True, slots=True)
class CanonicalSourceFetchStagedResultV2:
    source_fetch_attempt_id: UUID
    staged_result_ref: str
    staged_result_hash: str
    provider_receipt_payload_hash: str
    byte_size: int
    snapshot_hash: str

    def commit_descriptor(self) -> dict[str, str | int]:
        return {
            "staged_result_ref": self.staged_result_ref,
            "staged_result_hash": self.staged_result_hash,
            "provider_receipt_payload_hash": self.provider_receipt_payload_hash,
            "byte_size": self.byte_size,
        }


def _fail(code: str) -> NoReturn:
    raise CanonicalSourceFetchV2Conflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _origin(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.hostname is None:
        _fail("SOURCE_FETCH_V2_ORIGIN_INVALID")
    port = parsed.port
    if port not in (None, 443):
        _fail("SOURCE_FETCH_V2_ORIGIN_INVALID")
    return urlunsplit(("https", parsed.hostname, "/", "", ""))


def _validated_registry_authority(
    *,
    provider_registry: ProviderRegistry,
    source_fetch_admission: SourceFetchAdmissionRecordV1,
    binding: SearchProviderBinding,
) -> tuple[Any, SourceFetchProviderConfigV2, SourceFetchAdmissionRecordV1]:
    if type(provider_registry) is not ProviderRegistry:
        _fail("SOURCE_FETCH_V2_PROVIDER_REGISTRY_INVALID")
    try:
        snapshot = provider_registry.snapshot()
        provider = provider_registry.live_source_fetch_v2(binding.provider_id)
        config = SourceFetchProviderConfigV2.model_validate(
            provider.capabilities().model_dump(mode="python")
        )
        admission = SourceFetchAdmissionRecordV1.model_validate(
            source_fetch_admission.model_dump(mode="python")
        )
    except Exception as error:
        raise CanonicalSourceFetchV2Conflict(
            "SOURCE_FETCH_V2_PROVIDER_AUTHORITY_REJECTED"
        ) from error
    fetch_registrations = tuple(
        item for item in snapshot.registrations if item.provider_kind is ProviderKind.SOURCE_FETCH
    )
    config_document = config.model_dump(mode="json")
    admission_document = admission.model_dump(mode="json")
    if (
        not snapshot.sealed
        or snapshot.registry_purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY
        or snapshot.execution_mode is not ExecutionMode.LIVE
        or snapshot.live_send_enabled
        or snapshot.network_policy_hash != binding.network_policy_hash
        or (
            snapshot.source_fetch_policy_set_hash
            if binding.provider_contract_version == "live-source-fetch-contract-v2"
            else snapshot.source_policy_set_hash
        )
        != binding.source_policy_set_hash
        or len(fetch_registrations) != 1
        or fetch_registrations[0].provider_id != config.provider_id
        or fetch_registrations[0].provider_version != config.provider_version
        or fetch_registrations[0].capabilities_hash != canonical_sha256(config_document)
        or snapshot.source_fetch_admission_set_hash != canonical_sha256([admission_document])
        or config.provider_id != binding.provider_id
        or config.provider_version != binding.provider_version
        or config.origin_source_id != binding.source_id
        or config.source_policy_version != binding.source_policy_version
        or config.source_policy_hash != binding.source_policy_hash
        or config.network_policy_hash != binding.network_policy_hash
        or config.receipt_key_id != binding.response_receipt_key_id
        or config.receipt_key_version != binding.response_receipt_key_version
        or config.redaction_policy_version != binding.redaction_policy_version
        or admission.provider_id != config.provider_id
        or admission.provider_version != config.provider_version
        or admission.origin_source_id != config.origin_source_id
        or admission.provider_config_hash != config.config_hash
        or admission.source_policy_hash != config.source_policy_hash
        or admission.network_policy_hash != config.network_policy_hash
    ):
        _fail("SOURCE_FETCH_V2_PROVIDER_AUTHORITY_MISMATCH")
    return snapshot, config, admission


@transaction.atomic
def _load_authority_pin(
    *,
    organization_id: UUID,
    source_fetch_attempt_id: UUID,
) -> CanonicalSourceFetchV2AuthorityPin:
    _set_live_shadow_organization_context(organization_id)
    try:
        pin = CanonicalSourceFetchV2AuthorityPin.objects.select_related(
            "source_fetch_attempt",
            "fetch_provider_binding",
        ).get(
            organization_id=organization_id,
            source_fetch_attempt_id=source_fetch_attempt_id,
        )
        pin.full_clean()
    except CanonicalSourceFetchV2AuthorityPin.DoesNotExist:
        _fail("SOURCE_FETCH_V2_AUTHORITY_PIN_MISSING")
    except Exception as error:
        raise CanonicalSourceFetchV2Conflict("SOURCE_FETCH_V2_AUTHORITY_PIN_INVALID") from error
    return pin


def _pinned_provider_for_execution(
    *,
    provider_registry: ProviderRegistry,
    pin: CanonicalSourceFetchV2AuthorityPin,
) -> LiveSourceFetchProviderV2:
    try:
        snapshot = provider_registry.snapshot()
        config = SourceFetchProviderConfigV2.model_validate_json(
            json.dumps(pin.provider_config_document),
            strict=False,
        )
        provider = provider_registry.live_source_fetch_v2(config.provider_id)
        current_config = SourceFetchProviderConfigV2.model_validate(
            provider.capabilities().model_dump(mode="python")
        )
    except Exception as error:
        raise CanonicalSourceFetchV2Conflict(
            "SOURCE_FETCH_V2_PROVIDER_AUTHORITY_REJECTED"
        ) from error
    if (
        snapshot.model_dump(mode="json") != pin.registry_snapshot_document
        or snapshot.content_hash != pin.registry_snapshot_hash
        or current_config.model_dump(mode="json") != pin.provider_config_document
        or canonical_sha256(current_config.model_dump(mode="json"))
        != pin.provider_capabilities_hash
    ):
        _fail("SOURCE_FETCH_V2_PROVIDER_AUTHORITY_MISMATCH")
    return provider


@transaction.atomic
def reserve_canonical_source_fetch_v2(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    fetch_provider_binding_id: UUID | str,
    source_fetch_intent_ref: str,
    attempt_ordinal: int,
    source_ref: str,
    source_locator_ref: str,
    source_locator_hash: str,
    network_audience: str,
    redemption_ttl: timedelta,
    provider_registry: ProviderRegistry,
    source_fetch_admission: SourceFetchAdmissionRecordV1,
) -> CanonicalSourceFetchClaimV2:
    """Atomically reserve the attempt and issue its one-time locator grant."""

    organization_uuid = _uuid(
        organization_id,
        code="SOURCE_FETCH_V2_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    binding_uuid = _uuid(
        fetch_provider_binding_id,
        code="SOURCE_FETCH_V2_BINDING_INVALID",
    )
    try:
        binding = SearchProviderBinding.objects.get(
            id=binding_uuid,
            organization_id=organization_uuid,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except SearchProviderBinding.DoesNotExist:
        _fail("SOURCE_FETCH_V2_BINDING_INVALID")
    registry_snapshot, provider_config, admission = _validated_registry_authority(
        provider_registry=provider_registry,
        source_fetch_admission=source_fetch_admission,
        binding=binding,
    )
    attempt = _reserve_production_source_fetch_attempt(
        organization_id=organization_uuid,
        search_run_id=_uuid(search_run_id, code="SOURCE_FETCH_V2_RUN_INVALID"),
        candidate_observation_id=_uuid(
            candidate_observation_id,
            code="SOURCE_FETCH_V2_CANDIDATE_INVALID",
        ),
        fetch_provider_binding_id=binding_uuid,
        source_fetch_intent_ref=source_fetch_intent_ref,
        attempt_ordinal=attempt_ordinal,
        source_ref=source_ref,
        source_locator_capability_ref=source_locator_ref,
        source_locator_capability_hash=source_locator_hash,
    )
    registry_document = registry_snapshot.model_dump(mode="json")
    config_document = provider_config.model_dump(mode="json")
    admission_document = admission.model_dump(mode="json")
    provider_capabilities_hash = canonical_sha256(config_document)
    source_fetch_admission_hash = canonical_sha256(admission_document)
    if (
        registry_snapshot.source_fetch_policy_set_hash is None
        or registry_snapshot.source_fetch_admission_set_hash is None
    ):
        _fail("SOURCE_FETCH_V2_PROVIDER_AUTHORITY_MISMATCH")
    authority_document = canonical_source_fetch_v2_authority_pin_document(
        source_fetch_attempt_id=attempt.id,
        fetch_provider_binding_id=binding.id,
        reservation_hash=attempt.reservation_hash,
        execution_request_hash=attempt.execution_request_hash,
        registry_snapshot_hash=registry_snapshot.content_hash,
        provider_capabilities_hash=provider_capabilities_hash,
        provider_config_hash=provider_config.config_hash,
        source_fetch_policy_set_hash=registry_snapshot.source_fetch_policy_set_hash,
        source_fetch_admission_set_hash=(registry_snapshot.source_fetch_admission_set_hash),
        source_fetch_admission_hash=source_fetch_admission_hash,
        source_fetch_admission_payload_hash=admission.payload_hash,
        source_fetch_admission_ref=admission.admission_ref,
    )
    existing_pin = CanonicalSourceFetchV2AuthorityPin.objects.filter(
        source_fetch_attempt=attempt
    ).first()
    if existing_pin is None:
        pin = _clean_save(
            CanonicalSourceFetchV2AuthorityPin(
                organization_id=organization_uuid,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                correlation_id=attempt.correlation_id,
                source_fetch_attempt=attempt,
                fetch_provider_binding=binding,
                registry_snapshot_document=registry_document,
                registry_snapshot_hash=registry_snapshot.content_hash,
                provider_config_document=config_document,
                provider_capabilities_hash=provider_capabilities_hash,
                source_fetch_admission_document=admission_document,
                source_fetch_admission_hash=source_fetch_admission_hash,
                authority_pin_document=authority_document,
                authority_pin_hash=canonical_sha256(authority_document),
                customer_side_effects=False,
                customer_write_operations=False,
            )
        )
    else:
        pin = existing_pin
        if (
            pin.registry_snapshot_document != registry_document
            or pin.provider_config_document != config_document
            or pin.source_fetch_admission_document != admission_document
            or pin.authority_pin_document != authority_document
            or pin.authority_pin_hash != canonical_sha256(authority_document)
        ):
            _fail("SOURCE_FETCH_V2_AUTHORITY_PIN_REPLAY_CONFLICT")
    try:
        redemption = issue_source_fetch_locator_redemption(
            organization_id=organization_uuid,
            locator_ref=source_locator_ref,
            locator_hash=source_locator_hash,
            source_fetch_attempt_id=attempt.id,
            audience=network_audience,
            ttl=redemption_ttl,
        )
    except PersistentSourceLocatorError as error:
        raise CanonicalSourceFetchV2Conflict(error.code) from None
    if attempt.operation_key is None:
        _fail("SOURCE_FETCH_V2_ATTEMPT_NOT_PRODUCTION_SHAPE")
    return CanonicalSourceFetchClaimV2(
        source_fetch_attempt_id=attempt.id,
        source_fetch_intent_ref=attempt.source_fetch_intent_ref,
        operation_key=attempt.operation_key,
        reservation_hash=attempt.reservation_hash,
        execution_request_hash=attempt.execution_request_hash,
        source_locator_ref=attempt.source_locator_capability_ref,
        source_locator_hash=attempt.source_locator_capability_hash,
        redemption_capability_ref=redemption.capability_ref,
        redemption_capability_hash=redemption.capability_hash,
        authority_pin_id=pin.id,
        authority_pin_hash=pin.authority_pin_hash,
        provider_registry_snapshot_hash=pin.registry_snapshot_hash,
        provider_capabilities_hash=pin.provider_capabilities_hash,
        source_fetch_admission_hash=pin.source_fetch_admission_hash,
    )


def begin_canonical_source_fetch_v2(
    *,
    organization_id: UUID | str,
    claim: CanonicalSourceFetchClaimV2,
) -> None:
    """Commit the START transition in its own transaction before any URI read."""

    if not isinstance(claim, CanonicalSourceFetchClaimV2):
        _fail("SOURCE_FETCH_V2_CLAIM_INVALID")
    attempt = begin_source_fetch_attempt_network(
        organization_id=_uuid(
            organization_id,
            code="SOURCE_FETCH_V2_ORGANIZATION_INVALID",
        ),
        source_fetch_attempt_id=claim.source_fetch_attempt_id,
        network_started_at=_database_now(),
    )
    if (
        attempt.operation_key != claim.operation_key
        or attempt.reservation_hash != claim.reservation_hash
        or attempt.execution_request_hash != claim.execution_request_hash
        or attempt.source_locator_capability_ref != claim.source_locator_ref
        or attempt.source_locator_capability_hash != claim.source_locator_hash
    ):
        _fail("SOURCE_FETCH_V2_CLAIM_LINEAGE_MISMATCH")


def execute_preclaimed_source_fetch_v2(
    *,
    organization_id: UUID | str,
    claim: CanonicalSourceFetchClaimV2,
    network_audience: str,
    source_locator_encryption_key: bytes,
    provider_registry: ProviderRegistry,
    transfer_store: Any,
) -> CanonicalSourceFetchStagedResultV2:
    """Redeem, fetch and stage a signed V2 receipt; return refs/hashes only."""

    if not isinstance(claim, CanonicalSourceFetchClaimV2):
        _fail("SOURCE_FETCH_V2_CLAIM_INVALID")
    organization_uuid = _uuid(
        organization_id,
        code="SOURCE_FETCH_V2_ORGANIZATION_INVALID",
    )
    pin = _load_authority_pin(
        organization_id=organization_uuid,
        source_fetch_attempt_id=claim.source_fetch_attempt_id,
    )
    if (
        pin.id != claim.authority_pin_id
        or pin.authority_pin_hash != claim.authority_pin_hash
        or pin.registry_snapshot_hash != claim.provider_registry_snapshot_hash
        or pin.provider_capabilities_hash != claim.provider_capabilities_hash
        or pin.source_fetch_admission_hash != claim.source_fetch_admission_hash
    ):
        _fail("SOURCE_FETCH_V2_AUTHORITY_PIN_MISMATCH")
    provider = _pinned_provider_for_execution(
        provider_registry=provider_registry,
        pin=pin,
    )
    frozen_v1 = load_frozen_source_fetch_execution_request(
        organization_id=organization_uuid,
        source_fetch_attempt_id=claim.source_fetch_attempt_id,
    )
    try:
        exact_uri = redeem_source_fetch_locator(
            organization_id=organization_uuid,
            capability_ref=claim.redemption_capability_ref,
            capability_hash=claim.redemption_capability_hash,
            source_fetch_attempt_id=claim.source_fetch_attempt_id,
            audience=network_audience,
            encryption_key=source_locator_encryption_key,
        )
    except PersistentSourceLocatorError as error:
        raise CanonicalSourceFetchV2Conflict(error.code) from None
    if _origin(exact_uri) != _origin(frozen_v1.source_uri):
        _fail("SOURCE_FETCH_V2_LOCATOR_ORIGIN_MISMATCH")
    request = SourceFetchRequestV2(
        request_id=frozen_v1.request_id,
        fetch_attempt_ref=frozen_v1.fetch_attempt_ref,
        provider_binding_ref=frozen_v1.provider_binding_ref,
        discovery_source_id=frozen_v1.discovery_source_id,
        origin_source_id=frozen_v1.origin_source_id,
        source_ref=frozen_v1.source_ref,
        source_ref_document_hash=frozen_v1.source_ref_document_hash,
        source_uri=exact_uri,
    )
    try:
        snapshot = provider.fetch(request)
    except Exception:
        # The caller owns deterministic terminal settlement.  Do not turn an
        # unknown network outcome into a success or manufacture a receipt.
        raise
    if not isinstance(snapshot, SourceFetchSnapshotV2):
        _fail("LIVE_SOURCE_FETCH_V2_SNAPSHOT_INVALID")
    blob = snapshot.model_dump_json().encode()
    staged_result_ref = f"source-fetch-v2-result:{claim.source_fetch_attempt_id}"
    object_ref = f"transfer-object:{hashlib.sha256(staged_result_ref.encode()).hexdigest()}"
    stage_once = getattr(transfer_store, "stage_once", None)
    if not callable(stage_once):
        _fail("SOURCE_FETCH_V2_TRANSFER_STORE_UNAVAILABLE")
    try:
        stage_once(object_ref=object_ref, blob=blob)
    except Exception as error:
        raise CanonicalSourceFetchV2Conflict("SOURCE_FETCH_V2_RESULT_STAGE_FAILED") from error
    return CanonicalSourceFetchStagedResultV2(
        source_fetch_attempt_id=claim.source_fetch_attempt_id,
        staged_result_ref=staged_result_ref,
        staged_result_hash=f"sha256:{hashlib.sha256(blob).hexdigest()}",
        provider_receipt_payload_hash=snapshot.provider_receipt_payload_hash,
        byte_size=len(blob),
        snapshot_hash=snapshot.snapshot_hash,
    )


def _read_v2_snapshot(
    *,
    staged_result: dict[str, str | int],
    transfer_store: Any,
) -> tuple[SourceFetchSnapshotV2, str, str, str, int]:
    staged_result_ref = staged_result.get("staged_result_ref")
    staged_result_hash = staged_result.get("staged_result_hash")
    receipt_hash = staged_result.get("provider_receipt_payload_hash")
    byte_size = staged_result.get("byte_size")
    if (
        not isinstance(staged_result_ref, str)
        or not staged_result_ref
        or not isinstance(staged_result_hash, str)
        or not staged_result_hash
        or not isinstance(receipt_hash, str)
        or not receipt_hash
        or not isinstance(byte_size, int)
        or isinstance(byte_size, bool)
        or byte_size < 1
    ):
        _fail("SOURCE_FETCH_V2_STAGED_RESULT_INVALID")
    read_blob = getattr(transfer_store, "read_verified_blob", None)
    if not callable(read_blob):
        _fail("SOURCE_FETCH_V2_TRANSFER_STORE_UNAVAILABLE")
    try:
        blob = read_blob(
            object_ref=(
                f"transfer-object:{hashlib.sha256(staged_result_ref.encode()).hexdigest()}"
            ),
            byte_size=byte_size,
            object_hash=staged_result_hash,
        )
    except Exception as error:
        raise CanonicalSourceFetchV2Conflict("SOURCE_FETCH_V2_STAGED_BLOB_READ_FAILED") from error
    try:
        snapshot = SourceFetchSnapshotV2.model_validate_json(blob)
    except (PydanticValidationError, TypeError, ValueError) as error:
        raise CanonicalSourceFetchV2Conflict("LIVE_SOURCE_FETCH_V2_SNAPSHOT_INVALID") from error
    if snapshot.provider_receipt_payload_hash != receipt_hash:
        _fail("SOURCE_FETCH_V2_STAGED_RECEIPT_HASH_MISMATCH")
    return snapshot, staged_result_ref, staged_result_hash, receipt_hash, byte_size


@transaction.atomic
def commit_source_fetch_receipt_v2(
    *,
    organization_id: UUID | str,
    source_fetch_attempt_id: UUID | str,
    staged_result: dict[str, str | int],
    transfer_store: Any,
    receipt_verifier: LiveSourceFetchProviderV2,
    source_locator_encryption_key: bytes | None,
    direct_public_read: bool = False,
    actual_cost_micros: int | None = None,
) -> SourceEvidenceSnapshot:
    """Verify a signed V2 transfer and project only its frozen origin to DB."""

    organization_uuid = _uuid(
        organization_id,
        code="SOURCE_FETCH_V2_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(
        source_fetch_attempt_id,
        code="SOURCE_FETCH_V2_ATTEMPT_INVALID",
    )
    if not isinstance(staged_result, dict):
        _fail("SOURCE_FETCH_V2_STAGED_RESULT_INVALID")
    snapshot, staged_ref, staged_hash, receipt_hash, _byte_size = _read_v2_snapshot(
        staged_result=staged_result,
        transfer_store=transfer_store,
    )
    scoped = _get_scoped(
        SourceFetchAttempt,
        organization_id=organization_uuid,
        object_id=attempt_uuid,
    )
    attempt = (
        SourceFetchAttempt.objects.select_for_update(of=("self",))
        .select_related("candidate_observation")
        .get(id=scoped.id)
    )
    run = (
        SearchRun.objects.select_for_update(of=("self",))
        .select_related("study__mandate", "study__runtime_binding", "provider_binding")
        .get(id=attempt.search_run_id)
    )
    attempt.search_run = run
    binding = SearchProviderBinding.objects.get(id=attempt.fetch_provider_binding_id)
    attempt.fetch_provider_binding = binding
    admission = SearchProviderAdmission.objects.get(id=attempt.provider_admission_id)
    attempt.provider_admission = admission
    pin = _load_authority_pin(
        organization_id=organization_uuid,
        source_fetch_attempt_id=attempt.id,
    )
    if pin.fetch_provider_binding_id != binding.id:
        _fail("SOURCE_FETCH_V2_AUTHORITY_PIN_MISMATCH")
    frozen_document, frozen_ref = _frozen_source_ref_document(
        attempt.candidate_observation,
        source_ref=attempt.source_ref,
    )
    if (
        snapshot.evidence_level != ADAPTER_FETCH_PROVENANCE_ONLY
        or snapshot.provider_binding_ref != str(binding.id)
        or snapshot.fetch_attempt_ref != str(attempt.id)
        or snapshot.source_ref != attempt.source_ref
        or snapshot.origin_source_id != binding.source_id
        or snapshot.discovery_source_id != run.source_id
        or snapshot.source_policy_hash != binding.source_policy_hash
        or snapshot.redaction_policy_version != binding.redaction_policy_version
        or snapshot.network_policy_hash != run.study.network_policy_hash
        or snapshot.terms_content_hash != binding.source_policy_document.get("terms_content_hash")
        or snapshot.source_ref_document_hash != canonical_sha256(frozen_document)
        or _origin(snapshot.source_uri) != _origin(frozen_ref.source_uri)
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_V2_SNAPSHOT_BINDING_MISMATCH")
    if attempt.network_started_at is None or snapshot.captured_at < attempt.network_started_at:
        _fail("SOURCE_FETCH_V2_RECEIPT_PREDATES_NETWORK")
    if direct_public_read:
        if (
            source_locator_encryption_key is not None
            or binding.provider_contract_version != "live-source-fetch-contract-v2"
            or binding.access_method != SourceAccessMethod.PUBLIC_WEB
            or admission.operation_scope != "PUBLIC_READ"
            or snapshot.source_uri != frozen_ref.source_uri
        ):
            _fail("SOURCE_FETCH_V2_DIRECT_PUBLIC_READ_INVALID")
    else:
        if source_locator_encryption_key is None:
            _fail("SOURCE_FETCH_V2_LOCATOR_KEY_MISSING")
        try:
            verify_source_fetch_snapshot_locator_v2(
                organization_id=organization_uuid,
                source_fetch_attempt_id=attempt.id,
                exact_source_uri=snapshot.source_uri,
                encryption_key=source_locator_encryption_key,
                captured_at=snapshot.captured_at,
            )
        except PersistentSourceLocatorError as error:
            raise CanonicalSourceFetchV2Conflict(error.code) from None
    try:
        verifier_config = SourceFetchProviderConfigV2.model_validate(
            receipt_verifier.capabilities().model_dump(mode="python")
        )
        pinned_admission = SourceFetchAdmissionRecordV1.model_validate_json(
            json.dumps(pin.source_fetch_admission_document),
            strict=False,
        )
    except (AttributeError, PydanticValidationError, TypeError, ValueError) as error:
        raise CanonicalSourceFetchV2Conflict(
            "LIVE_SOURCE_FETCH_V2_RECEIPT_VERIFIER_INVALID"
        ) from error
    if (
        verifier_config.provider_id != binding.provider_id
        or verifier_config.provider_version != binding.provider_version
        or verifier_config.origin_source_id != binding.source_id
        or verifier_config.source_policy_version != binding.source_policy_version
        or verifier_config.source_policy_hash != binding.source_policy_hash
        or verifier_config.network_policy_hash != run.study.network_policy_hash
        or verifier_config.config_hash != snapshot.provider_config_hash
        or verifier_config.receipt_key_id != snapshot.receipt_key_id
        or verifier_config.receipt_key_version != snapshot.receipt_key_version
        or verifier_config.model_dump(mode="json") != pin.provider_config_document
        or canonical_sha256(verifier_config.model_dump(mode="json"))
        != pin.provider_capabilities_hash
        or not pinned_admission.admitted_at <= snapshot.captured_at < pinned_admission.expires_at
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_V2_SNAPSHOT_BINDING_MISMATCH")
    try:
        verified = receipt_verifier.verify_receipt(snapshot)
    except Exception as error:
        raise CanonicalSourceFetchV2Conflict(
            "LIVE_SOURCE_FETCH_V2_RECEIPT_VERIFICATION_FAILED"
        ) from error
    if verified is not True:
        _fail("LIVE_SOURCE_FETCH_V2_RECEIPT_VERIFICATION_FAILED")

    fetched_level = EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
    if fetched_level.value not in binding.source_policy_document.get(
        "allowed_evidence_levels",
        [],
    ):
        raise MarketResearchScopeError("SOURCE_FETCH_V2_EVIDENCE_LEVEL_NOT_ALLOWED")
    canonical_source_uri = frozen_ref.source_uri
    source_document = {
        "document_id": frozen_ref.document_id,
        "source_id": binding.source_id,
        "source_policy_hash": binding.source_policy_hash,
        "source_ref": attempt.source_ref,
        "source_uri": canonical_source_uri,
        "evidence_level": fetched_level.value,
        "source_content_hash": snapshot.snapshot_hash,
        "sanitized_content_hash": snapshot.sanitized_text_hash,
        "persisted_personal_data": False,
        "redaction_policy_version": binding.redaction_policy_version,
    }
    source_document_hash = canonical_sha256(source_document)
    snapshot_document = {
        "access_method": binding.access_method,
        "authorization_basis": binding.authorization_basis,
        "captured_at": snapshot.captured_at.isoformat(),
        "document_id": frozen_ref.document_id,
        "expires_at": None,
        "fetch_receipt_verified": True,
        "media_type": snapshot.media_type,
        "personal_data_present": False,
        "published_at": None,
        "removed_contact_count": snapshot.removed_personal_data_count,
        "sanitized_content_hash": snapshot.sanitized_text_hash,
        "source_content_hash": snapshot.snapshot_hash,
        "source_id": binding.source_id,
        "source_policy_hash": binding.source_policy_hash,
        "source_policy_version": binding.source_policy_version,
        "source_ref": attempt.source_ref,
        "source_ref_document_hash": canonical_sha256(frozen_document),
        "source_uri": canonical_source_uri,
        "evidence_level": fetched_level.value,
        "source_document_hash": source_document_hash,
    }
    sanitized_text = snapshot.sanitized_text
    if sanitized_text is None:  # the V2 inline contract already forbids this
        _fail("SOURCE_FETCH_V2_SANITIZED_PROJECTION_MISSING")
    text_span_documents = [span.model_dump(mode="json") for span in snapshot.text_spans]
    if not text_span_documents:
        _fail("SOURCE_FETCH_V2_TEXT_SPANS_MISSING")
    previous_end = -1
    previous_page = 0
    seen_span_refs: set[str] = set()
    for index, span in enumerate(snapshot.text_spans):
        if (
            span.span_ref in seen_span_refs
            or span.start_char_offset < previous_end
            or (index == 0 and span.start_char_offset != 0)
            or (index > 0 and sanitized_text[previous_end : span.start_char_offset] != "\n")
            or span.end_char_offset > len(sanitized_text)
            or (
                "sha256:"
                + hashlib.sha256(
                    sanitized_text[span.start_char_offset : span.end_char_offset].encode()
                ).hexdigest()
            )
            != span.text_hash
            or (span.page_number is not None and span.page_number <= previous_page)
        ):
            _fail("SOURCE_FETCH_V2_TEXT_SPAN_REVALIDATION_FAILED")
        if span.page_number is not None:
            previous_page = span.page_number
        previous_end = span.end_char_offset
        seen_span_refs.add(span.span_ref)
    if previous_end != len(sanitized_text):
        _fail("SOURCE_FETCH_V2_TEXT_SPAN_REVALIDATION_FAILED")
    text_span_set_hash = canonical_sha256(
        {
            "schema_version": "showra.source-evidence-text-spans.v1",
            "text_spans": text_span_documents,
        }
    )
    snapshot_document["text_span_set_hash"] = text_span_set_hash
    snapshot_document["text_spans"] = text_span_documents

    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        existing = SourceEvidenceSnapshot.objects.filter(
            organization_id=organization_uuid,
            source_fetch_attempt=attempt,
        ).first()
        if (
            existing is not None
            and attempt.staged_result_ref == staged_ref
            and attempt.staged_result_hash == staged_hash
            and attempt.provider_receipt_payload_hash == receipt_hash
            and existing.fetch_receipt_verified
            and existing.source_document == source_document
            and existing.snapshot_document == snapshot_document
        ):
            return existing
        _fail("SOURCE_FETCH_V2_RESPONSE_LOSS_REPLAY_CONFLICT")
    if attempt.status != SearchAttemptStatus.RUNNING:
        _fail("SOURCE_FETCH_V2_ATTEMPT_NOT_RUNNING")

    boundary_checked_at = _database_now()
    study = run.study
    if (
        boundary_checked_at < study.admitted_at
        or boundary_checked_at >= study.expires_at
        or study.mandate.status != "ACTIVE"
        or study.runtime_binding.desired_state != "RUNNING"
        or study.runtime_binding.observed_state != "RUNNING"
        or study.runtime_binding.activation_epoch != study.runtime_activation_epoch
        or study.runtime_binding.generation != study.runtime_generation
    ):
        _fail("LIVE_SHADOW_RUNTIME_FENCE_CHANGED")
    if (
        boundary_checked_at < admission.issued_at
        or boundary_checked_at >= admission.expires_at
        or (binding.expires_at is not None and boundary_checked_at >= binding.expires_at)
        or (
            binding.source_policy_expires_at is not None
            and boundary_checked_at >= binding.source_policy_expires_at
        )
    ):
        _fail("SOURCE_FETCH_V2_ADMISSION_EXPIRED")
    charge = attempt.reserved_cost_micros if actual_cost_micros is None else actual_cost_micros
    if (
        not isinstance(charge, int)
        or isinstance(charge, bool)
        or charge < 0
        or charge > attempt.reserved_cost_micros
    ):
        _fail("SOURCE_FETCH_V2_ACTUAL_COST_INVALID")
    verified_at = _database_now()
    if verified_at < snapshot.captured_at:
        _fail("SOURCE_FETCH_V2_VERIFICATION_PREDATES_CAPTURE")
    _settle_source_fetch_capacity(
        attempt=attempt,
        charged_cost_micros=charge,
        network_consumed=True,
    )
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.charged_cost_micros = charge
    attempt.completed_at = snapshot.captured_at
    attempt.staged_result_ref = staged_ref
    attempt.staged_result_hash = staged_hash
    attempt.provider_receipt_payload_hash = receipt_hash
    if attempt.operation_key:
        attempt.ledger_completed_at = _database_now()
    attempt.save(
        update_fields=[
            "status",
            "charged_cost_micros",
            "completed_at",
            "ledger_completed_at",
            "staged_result_ref",
            "staged_result_hash",
            "provider_receipt_payload_hash",
            "updated_at",
        ]
    )
    existing = SourceEvidenceSnapshot.objects.filter(
        organization_id=organization_uuid,
        candidate_observation=attempt.candidate_observation,
        source_ref=attempt.source_ref,
    ).first()
    if existing is not None:
        _fail("SOURCE_EVIDENCE_SNAPSHOT_CONFLICT")
    evidence = _clean_save(
        SourceEvidenceSnapshot(
            organization_id=organization_uuid,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=attempt.correlation_id,
            candidate_observation=attempt.candidate_observation,
            source_fetch_attempt=attempt,
            receipt_lineage_kind=EvidenceReceiptLineageKind.SOURCE_FETCH,
            source_ref=attempt.source_ref,
            source_ref_document_hash=canonical_sha256(frozen_document),
            source_id=binding.source_id,
            document_id=frozen_ref.document_id,
            source_uri=canonical_source_uri,
            source_policy_version=binding.source_policy_version,
            source_policy_hash=binding.source_policy_hash,
            authorization_basis=EvidenceAuthorizationBasis(binding.authorization_basis),
            access_method=SourceAccessMethod(binding.access_method),
            captured_at=snapshot.captured_at,
            media_type=snapshot.media_type,
            evidence_level=fetched_level,
            source_content_hash=snapshot.snapshot_hash,
            sanitized_content=sanitized_text,
            sanitized_content_hash=snapshot.sanitized_text_hash,
            text_span_documents=text_span_documents,
            text_span_set_hash=text_span_set_hash,
            snapshot_hash=canonical_sha256(snapshot_document),
            snapshot_document=snapshot_document,
            source_document=source_document,
            source_document_hash=source_document_hash,
            personal_data_present=False,
            fetch_receipt_verified=True,
            removed_contact_count=snapshot.removed_personal_data_count,
        )
    )
    attempt.full_clean()
    attempt.save()
    return evidence


__all__ = [
    "CanonicalSourceFetchClaimV2",
    "CanonicalSourceFetchStagedResultV2",
    "CanonicalSourceFetchV2Conflict",
    "begin_canonical_source_fetch_v2",
    "commit_source_fetch_receipt_v2",
    "execute_preclaimed_source_fetch_v2",
    "reserve_canonical_source_fetch_v2",
]
