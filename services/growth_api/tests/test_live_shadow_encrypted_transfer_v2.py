from __future__ import annotations

import base64
import hashlib
import json
import traceback
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from pydantic import BaseModel, ValidationError

from growth_runtime import live_shadow_encrypted_transfer as transfer_module
from growth_runtime.live_shadow_encrypted_transfer import (
    AuthorizedEncryptedSearchNetworkV2,
    CommittedNetworkDispatchStartV2,
    DeterministicHmacDispatchCapabilityDeriverV2,
    DeterministicNoSocketSearchProviderV1,
    EncryptedSearchTransferRefV1,
    EncryptedTransferError,
    FrozenSearchExecutionPayloadV2,
    ImmutableEncryptedTransferStoreV1,
    LedgerAuthorizedEncryptedSearchTransferV2,
    LedgerTransferKeyringV1,
    NetworkDispatchAuthorizationV2,
    NetworkDispatchBindingSigningKeyV2,
    NetworkDispatchBrokerAuthorityBundleV2,
    NetworkDispatchBrokerAuthorityRegistryV2,
    NetworkDispatchEnvelopeBindingRefV2,
    NetworkDispatchSearchOutcomeStatus,
    NetworkDispatchSearchProviderBindingManifestV2,
    NetworkDispatchSearchProviderDescriptorV2,
    NetworkDispatchSearchProviderRegistryV2,
    NetworkDispatchSearchProviderRuntimeV2,
    NetworkDispatchSearchReceiptVerificationKeyV2,
    NetworkDispatchSearchReceiptVerifierKeyringV2,
    NetworkTransferKeyringV1,
    SearchExecutionLineageV1,
    StagedNetworkDispatchRequestV2,
    StartedNetworkDispatchBindingEvidenceV2,
    TransferKeyRefV1,
    dispatch_capability_token_sha256_v2,
    ed25519_public_key_sha256_v2,
    network_dispatch_authorization_document_v2,
    network_dispatch_authorization_hash_v2,
    network_dispatch_envelope_binding_document_v2,
    network_dispatch_envelope_binding_hash_v2,
    network_dispatch_search_provider_binding_fingerprint_v2,
    network_dispatch_search_provider_descriptor_hash_v2,
    network_dispatch_search_provider_descriptor_set_hash_v2,
    provider_registry_snapshot_content_hash_v2,
    verify_frozen_search_execution_payload_v2,
    verify_network_dispatch_binding_for_request_v2,
)
from market_research.models import (
    SearchProviderBinding,
    search_provider_binding_fingerprint,
)
from providers.contracts import (
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
)
from providers.registry import (
    ProviderRegistry,
    ProviderRegistrySnapshot,
    RegistryPurpose,
)


def _hash(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


def _hash_bytes(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


@dataclass
class _Clock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value


@dataclass(frozen=True)
class _V2Fixture:
    now: datetime
    clock: _Clock
    organization_id: UUID
    authorization: NetworkDispatchAuthorizationV2
    execution_request: LiveSearchExecutionRequestV1
    binding_manifest: NetworkDispatchSearchProviderBindingManifestV2
    provider_descriptor: NetworkDispatchSearchProviderDescriptorV2
    provider_registry_snapshot: ProviderRegistrySnapshot
    provider_registry: NetworkDispatchSearchProviderRegistryV2
    receipt_keyring: NetworkDispatchSearchReceiptVerifierKeyringV2
    receipt_secret: bytes
    signing_key: NetworkDispatchBindingSigningKeyV2
    deriver: DeterministicHmacDispatchCapabilityDeriverV2
    registry: NetworkDispatchBrokerAuthorityRegistryV2
    store: ImmutableEncryptedTransferStoreV1
    ledger: LedgerAuthorizedEncryptedSearchTransferV2
    network: AuthorizedEncryptedSearchNetworkV2
    provider: DeterministicNoSocketSearchProviderV1


def _key_ref(name: str, *, epoch: int = 7) -> TransferKeyRefV1:
    return TransferKeyRefV1(key_id=name, key_version="v1", revocation_epoch=epoch)


def _provider_descriptor(
    *,
    provider_id: str = "no-socket-search-v1",
    provider_version: str = "conformance-v1",
    provider_capabilities_hash: str | None = None,
    response_receipt_key_id: str = "provider-receipt-v2",
    response_receipt_key_version: str = "v1",
    response_receipt_key_sha256: str,
) -> NetworkDispatchSearchProviderDescriptorV2:
    document: dict[str, object] = {
        "customer_side_effects": False,
        "no_socket": True,
        "provider_capabilities_hash": provider_capabilities_hash
        or _hash("provider-capabilities-v2"),
        "provider_id": provider_id,
        "provider_version": provider_version,
        "receipt_algorithm": "HMAC-SHA256",
        "response_receipt_key_id": response_receipt_key_id,
        "response_receipt_key_sha256": response_receipt_key_sha256,
        "response_receipt_key_version": response_receipt_key_version,
        "schema_version": "showra.growth.network-dispatch-search-provider.v2",
    }
    return NetworkDispatchSearchProviderDescriptorV2(
        **document,
        provider_descriptor_hash=(network_dispatch_search_provider_descriptor_hash_v2(document)),
    )


def _replace_provider_descriptor(
    descriptor: NetworkDispatchSearchProviderDescriptorV2,
    **updates: object,
) -> NetworkDispatchSearchProviderDescriptorV2:
    document = descriptor.model_dump(exclude={"provider_descriptor_hash"})
    document.update(updates)
    return NetworkDispatchSearchProviderDescriptorV2(
        **document,
        provider_descriptor_hash=(network_dispatch_search_provider_descriptor_hash_v2(document)),
    )


class _SnapshotOnlyLiveSearch:
    """Minimal formal registry input; execution remains in the no-socket provider."""

    def __init__(
        self,
        *,
        provider_id: str,
        provider_version: str,
        response_receipt_key_id: str,
        response_receipt_key_version: str,
    ) -> None:
        self.source_policy = LiveSourcePolicyV1(
            source_id="approved-public-source",
            policy_version="source-policy-v1",
            access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
            authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
            terms_uri="https://example.test/terms",
            terms_content_hash=_hash("source-terms-v1"),
            allowed_purposes=("buyer-evidence-research",),
            prohibited_purposes=("personal-contact-enrichment",),
            regions=("CN-JS",),
            languages=("zh-CN",),
            retention_days=30,
            max_requests_per_minute=10,
            max_page_size=10,
            max_response_bytes=100_000,
            upstream_may_return_personal_data=False,
            redaction_policy_version="redaction-v1",
        )
        self._capabilities = LiveSearchCapabilitiesV1(
            descriptor=ProviderDescriptor(
                provider_id=provider_id,
                provider_version=provider_version,
                provider_kind=ProviderKind.SEARCH,
                supported_modes=(ExecutionMode.LIVE,),
                simulation=False,
                network_access=True,
                customer_side_effects=False,
            ),
            source_policies=(self.source_policy,),
            supports_fetch=False,
            response_receipt_key_id=response_receipt_key_id,
            response_receipt_key_version=response_receipt_key_version,
        )

    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._capabilities

    def search(self, request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1:
        del request
        raise NotImplementedError

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        del page
        return False

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        del source
        raise NotImplementedError


def _provider_registry_snapshot(
    *,
    provider_id: str,
    provider_version: str,
    response_receipt_key_id: str,
    response_receipt_key_version: str,
    network_policy_hash: str,
) -> tuple[ProviderRegistrySnapshot, LiveSearchCapabilitiesV1, LiveSourcePolicyV1]:
    provider = _SnapshotOnlyLiveSearch(
        provider_id=provider_id,
        provider_version=provider_version,
        response_receipt_key_id=response_receipt_key_id,
        response_receipt_key_version=response_receipt_key_version,
    )
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=network_policy_hash,
    )
    registry.register_live_search(provider)
    snapshot = registry.seal()
    return snapshot, provider.capabilities(), provider.source_policy


def _binding_manifest(
    *,
    organization_id: UUID,
    provider_binding_id: UUID,
    descriptor: NetworkDispatchSearchProviderDescriptorV2,
    registry_snapshot: ProviderRegistrySnapshot,
    source_policy_hash: str,
    source_policy_set_hash: str,
    network_policy_hash: str,
) -> NetworkDispatchSearchProviderBindingManifestV2:
    return NetworkDispatchSearchProviderBindingManifestV2(
        access_method="OFFICIAL_PUBLIC_API",
        authorization_basis="PUBLIC_CORPORATE",
        binding_id=provider_binding_id,
        binding_version="binding-v1",
        capability_hash=descriptor.provider_capabilities_hash,
        network_policy_hash=network_policy_hash,
        organization_id=organization_id,
        provider_contract_version="live-search-contract-v1",
        provider_id=descriptor.provider_id,
        provider_version=descriptor.provider_version,
        redaction_policy_version="redaction-v1",
        registry_snapshot_hash=registry_snapshot.content_hash,
        response_receipt_key_id=descriptor.response_receipt_key_id,
        response_receipt_key_version=descriptor.response_receipt_key_version,
        source_id="approved-public-source",
        source_policy_hash=source_policy_hash,
        source_policy_id="approved-public-source-policy",
        source_policy_set_hash=source_policy_set_hash,
        source_policy_version="source-policy-v1",
        supports_fetch=False,
    )


def _authorization(
    *,
    now: datetime,
    organization_id: UUID,
    execution_request: LiveSearchExecutionRequestV1,
    binding_manifest: NetworkDispatchSearchProviderBindingManifestV2,
    provider_descriptor: NetworkDispatchSearchProviderDescriptorV2,
    provider_registry_snapshot: ProviderRegistrySnapshot,
) -> NetworkDispatchAuthorizationV2:
    authorization_id = UUID("10000000-0000-4000-8000-000000000001")
    study_id = UUID("20000000-0000-4000-8000-000000000001")
    search_run_id = UUID("30000000-0000-4000-8000-000000000001")
    search_attempt_id = UUID(execution_request.search_attempt_ref)
    execution_grant_id = UUID("50000000-0000-4000-8000-000000000001")
    dispatch_intent_id = UUID("60000000-0000-4000-8000-000000000001")
    dispatch_lease_id = UUID("70000000-0000-4000-8000-000000000001")
    provider_admission_id = UUID("80000000-0000-4000-8000-000000000001")
    provider_binding_id = UUID(execution_request.provider_binding_ref)
    signing_epoch = 3
    issued_at = now - timedelta(seconds=5)
    expires_at = now + timedelta(seconds=50)
    values: dict[str, object] = {
        "authorization_id": authorization_id,
        "authorization_ref": (f"network-dispatch-auth:{authorization_id}:epoch:{signing_epoch}"),
        "dispatch_intent_audit_id": dispatch_intent_id,
        "dispatch_intent_consumed_at": now - timedelta(seconds=7),
        "dispatch_lease_id": dispatch_lease_id,
        "dispatch_nonce": _hash("dispatch-nonce-v2"),
        "execution_grant_hash": _hash("execution-grant-v2"),
        "execution_grant_id": execution_grant_id,
        "execution_request_hash": canonical_sha256(execution_request),
        "expires_at": expires_at,
        "initial_status": "CLAIMED",
        "issued_at": issued_at,
        "jti": UUID("90000000-0000-4000-8000-000000000001"),
        "lease_revocation_epoch": 7,
        "network_policy_hash": binding_manifest.network_policy_hash,
        "network_worker_identity": "network-worker-v2",
        "operation_key": "live-search:run-v2:page:1:attempt:1",
        "organization_id": organization_id,
        "provider_admission_hash": _hash("provider-admission-v2"),
        "provider_admission_id": provider_admission_id,
        "provider_binding_fingerprint": (
            network_dispatch_search_provider_binding_fingerprint_v2(binding_manifest)
        ),
        "provider_binding_id": provider_binding_id,
        "provider_capability_hash": provider_descriptor.provider_capabilities_hash,
        "provider_id": provider_descriptor.provider_id,
        "provider_registry_hash": provider_registry_snapshot.content_hash,
        "provider_version": provider_descriptor.provider_version,
        "query_hash": execution_request.query_hash,
        "request_nonce": execution_request.request_nonce,
        "round_ordinal": 1,
        "search_attempt_id": search_attempt_id,
        "search_run_id": search_run_id,
        "signer_key_id": "network-dispatch-broker",
        "signer_key_version": "v3",
        "signing_epoch": signing_epoch,
        "source_policy_hash": binding_manifest.source_policy_hash,
        "source_policy_set_hash": binding_manifest.source_policy_set_hash,
        "study_id": study_id,
        "temporal_activity_attempt": 1,
        "temporal_activity_id": "execute-live-search-v2",
        "temporal_namespace": "showra-live",
        "temporal_scheduled_at": now - timedelta(seconds=6),
        "temporal_workflow_id": "live-search-workflow-v2",
        "temporal_workflow_run_id": "live-search-workflow-run-v2",
    }
    document = {
        key: value.isoformat()
        if isinstance(value, datetime)
        else str(value)
        if isinstance(value, UUID)
        else value
        for key, value in values.items()
    }
    document["schema_version"] = "showra.growth.network-dispatch-authorization.v2"
    return NetworkDispatchAuthorizationV2(
        **values,
        authorization_hash=network_dispatch_authorization_hash_v2(document),
    )


def _fixture(tmp_path: Path) -> _V2Fixture:
    now = datetime(2026, 8, 7, 14, tzinfo=UTC)
    clock = _Clock(now)
    organization_id = UUID("00000000-0000-4000-8000-000000000001")
    search_attempt_id = UUID("40000000-0000-4000-8000-000000000001")
    provider_binding_id = UUID("81000000-0000-4000-8000-000000000001")
    receipt_secret = b"provider-receipt-secret-v2-0000000000000000"
    network_policy_hash = _hash("network-policy-v2")
    provider_id = "no-socket-search-v1"
    provider_version = "conformance-v1"
    response_receipt_key_id = "provider-receipt-v2"
    response_receipt_key_version = "v1"
    (
        provider_registry_snapshot,
        formal_capabilities,
        source_policy,
    ) = _provider_registry_snapshot(
        provider_id=provider_id,
        provider_version=provider_version,
        response_receipt_key_id=response_receipt_key_id,
        response_receipt_key_version=response_receipt_key_version,
        network_policy_hash=network_policy_hash,
    )
    source_policy_hash = canonical_sha256(source_policy)
    source_policy_set_hash = provider_registry_snapshot.source_policy_set_hash
    assert source_policy_set_hash is not None
    provider_descriptor = _provider_descriptor(
        provider_id=provider_id,
        provider_version=provider_version,
        provider_capabilities_hash=canonical_sha256(formal_capabilities),
        response_receipt_key_id=response_receipt_key_id,
        response_receipt_key_version=response_receipt_key_version,
        response_receipt_key_sha256=_hash_bytes(receipt_secret),
    )
    assert provider_registry_snapshot.registrations[0].capabilities_hash == (
        provider_descriptor.provider_capabilities_hash
    )
    assert provider_registry_snapshot_content_hash_v2(provider_registry_snapshot) == (
        provider_registry_snapshot.content_hash
    )
    binding_manifest = _binding_manifest(
        organization_id=organization_id,
        provider_binding_id=provider_binding_id,
        descriptor=provider_descriptor,
        registry_snapshot=provider_registry_snapshot,
        source_policy_hash=source_policy_hash,
        source_policy_set_hash=source_policy_set_hash,
        network_policy_hash=network_policy_hash,
    )
    query = LiveBuyerEvidenceSearchQueryV1(
        query_id="query-network-dispatch-v2",
        # 注意：canary 必须与 provider manifest 的 source_id 不同值，
        # 否则 traceback 安全断言会把公开的 manifest 元数据误判为泄露。
        source_ids=("query-source-canary-001",),
        geographic_regions=("CN-JS",),
        product_snapshot_ref="product-snapshot-v2",
        product_terms=("powder metallurgy gear",),
        application_terms=("cordless drill transmission",),
        target_account_type_hypothesis="Power tool OEM",
        published_after=now - timedelta(days=90),
        published_before=now,
        page_size=10,
    )
    execution_request = LiveSearchExecutionRequestV1(
        search_attempt_ref=str(search_attempt_id),
        provider_binding_ref=str(provider_binding_id),
        request_nonce=_hash("request-nonce-v2"),
        provider_capabilities_hash=provider_descriptor.provider_capabilities_hash,
        query_hash=canonical_sha256(query),
        query=query,
    )
    authorization = _authorization(
        now=now,
        organization_id=organization_id,
        execution_request=execution_request,
        binding_manifest=binding_manifest,
        provider_descriptor=provider_descriptor,
        provider_registry_snapshot=provider_registry_snapshot,
    )

    broker_private_key = Ed25519PrivateKey.generate()
    public_key_pin = ed25519_public_key_sha256_v2(broker_private_key.public_key())
    signing_key = NetworkDispatchBindingSigningKeyV2(
        key_id=authorization.signer_key_id,
        key_version=authorization.signer_key_version,
        signing_epoch=authorization.signing_epoch,
        public_key_sha256=public_key_pin,
        private_key=broker_private_key,
    )
    capability_secret = b"network-dispatch-capability-secret-v2-000000000000"
    deriver = DeterministicHmacDispatchCapabilityDeriverV2(
        key_id=authorization.signer_key_id,
        key_version=authorization.signer_key_version,
        derivation_epoch=authorization.signing_epoch,
        secret_sha256=_hash_bytes(capability_secret),
        secret=capability_secret,
    )
    bundle = NetworkDispatchBrokerAuthorityBundleV2(
        signing_key=signing_key,
        capability_deriver=deriver,
    )
    registry = NetworkDispatchBrokerAuthorityRegistryV2(
        authorities=(bundle,),
        active_identity=bundle.identity,
    )

    ledger_request_signing = Ed25519PrivateKey.generate()
    network_request_decryption = X25519PrivateKey.generate()
    ledger_result_decryption = X25519PrivateKey.generate()
    network_result_signing = Ed25519PrivateKey.generate()
    ledger_signing_ref = _key_ref("ledger-request-signing-v2")
    network_request_ref = _key_ref("network-request-encryption-v2")
    ledger_result_ref = _key_ref("ledger-result-encryption-v2")
    network_result_ref = _key_ref("network-result-signing-v2")
    ledger_keys = LedgerTransferKeyringV1(
        request_signing_key_ref=ledger_signing_ref,
        request_signing_private_key=ledger_request_signing,
        network_request_encryption_key_ref=network_request_ref,
        network_request_encryption_public_key=network_request_decryption.public_key(),
        result_decryption_key_ref=ledger_result_ref,
        result_decryption_private_key=ledger_result_decryption,
        network_result_signing_key_ref=network_result_ref,
        network_result_signing_public_key=network_result_signing.public_key(),
        current_execution_revocation_epoch=7,
    )
    network_keys = NetworkTransferKeyringV1(
        ledger_request_signing_key_ref=ledger_signing_ref,
        ledger_request_signing_public_key=ledger_request_signing.public_key(),
        request_decryption_key_ref=network_request_ref,
        request_decryption_private_key=network_request_decryption,
        result_signing_key_ref=network_result_ref,
        result_signing_private_key=network_result_signing,
        ledger_result_encryption_key_ref=ledger_result_ref,
        ledger_result_encryption_public_key=ledger_result_decryption.public_key(),
        current_execution_revocation_epoch=7,
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "v2-transfer-store")
    verifier_keyring = registry.verifier_keyring()
    provider = DeterministicNoSocketSearchProviderV1(
        provider_id=provider_descriptor.provider_id,
        response_receipt_key_id=provider_descriptor.response_receipt_key_id,
        response_receipt_key_version=provider_descriptor.response_receipt_key_version,
        response_receipt_hmac_key=receipt_secret,
        provider_descriptor_v2=provider_descriptor,
    )
    provider_descriptor_set_hash = network_dispatch_search_provider_descriptor_set_hash_v2(
        ((binding_manifest, provider_descriptor),)
    )
    provider_registry = NetworkDispatchSearchProviderRegistryV2(
        registrations=(
            NetworkDispatchSearchProviderRuntimeV2(
                binding_manifest=binding_manifest,
                provider=provider,
            ),
        ),
        registry_snapshot=provider_registry_snapshot,
    )
    receipt_keyring = NetworkDispatchSearchReceiptVerifierKeyringV2(
        keys=(
            NetworkDispatchSearchReceiptVerificationKeyV2(
                binding_manifest=binding_manifest,
                provider_descriptor=provider_descriptor,
                response_receipt_hmac_key=receipt_secret,
            ),
        ),
        registry_snapshot=provider_registry_snapshot,
    )
    assert provider_registry.descriptor_set_hash == provider_descriptor_set_hash
    assert receipt_keyring.descriptor_set_hash == provider_descriptor_set_hash
    ledger = LedgerAuthorizedEncryptedSearchTransferV2(
        store=store,
        keys=ledger_keys,
        authority_registry=registry,
        verifier_keyring=verifier_keyring,
        provider_receipt_keyring=receipt_keyring,
        clock=clock,
    )
    network = AuthorizedEncryptedSearchNetworkV2(
        store=store,
        keys=network_keys,
        verifier_keyring=verifier_keyring,
        provider_registry=provider_registry,
        organization_id=organization_id,
        workload_identity=authorization.network_worker_identity,
        clock=clock,
    )
    return _V2Fixture(
        now=now,
        clock=clock,
        organization_id=organization_id,
        authorization=authorization,
        execution_request=execution_request,
        binding_manifest=binding_manifest,
        provider_descriptor=provider_descriptor,
        provider_registry_snapshot=provider_registry_snapshot,
        provider_registry=provider_registry,
        receipt_keyring=receipt_keyring,
        receipt_secret=receipt_secret,
        signing_key=signing_key,
        deriver=deriver,
        registry=registry,
        store=store,
        ledger=ledger,
        network=network,
        provider=provider,
    )


def _stage_and_start(
    fixture: _V2Fixture,
) -> tuple[
    StagedNetworkDispatchRequestV2,
    StartedNetworkDispatchBindingEvidenceV2,
]:
    staged = fixture.ledger.stage_execution_request(
        authorization=fixture.authorization,
        execution_request=fixture.execution_request,
        binding_id=UUID("a0000000-0000-4000-8000-000000000001"),
    )
    committed_start = CommittedNetworkDispatchStartV2(
        organization_id=fixture.authorization.organization_id,
        authorization_id=fixture.authorization.authorization_id,
        authorization_hash=fixture.authorization.authorization_hash,
        binding_id=staged.binding.binding_id,
        binding_hash=staged.binding.binding_hash,
        jti=fixture.authorization.jti,
        search_attempt_id=fixture.authorization.search_attempt_id,
        operation_key=fixture.authorization.operation_key,
        network_worker_identity=fixture.authorization.network_worker_identity,
        started_at=fixture.now,
        expires_at=fixture.authorization.expires_at,
        signer_key_id=fixture.authorization.signer_key_id,
        signer_key_version=fixture.authorization.signer_key_version,
        signing_epoch=fixture.authorization.signing_epoch,
    )
    started = fixture.registry.sign_committed_start(
        authorization=fixture.authorization,
        binding=staged.binding,
        committed_start=committed_start,
    )
    return staged, started


def _query_field_canaries(request: LiveSearchExecutionRequestV1) -> tuple[str, ...]:
    query = request.query
    return (
        query.query_id,
        query.source_ids[0],
        query.geographic_regions[0],
        query.product_snapshot_ref,
        query.product_terms[0],
        query.application_terms[0],
        query.target_account_type_hypothesis,
    )


def _assert_secrets_absent_from_exception_graph(
    error: BaseException,
    *secrets: str | bytes,
) -> None:
    rendered_secrets = tuple(
        secret.decode("utf-8") if isinstance(secret, bytes) else secret for secret in secrets
    )
    transfer_source = str(Path(transfer_module.__file__).resolve())
    seen: set[int] = set()
    pending: list[object] = [error]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        rendered = f"{current!s}\n{current!r}"
        for secret in rendered_secrets:
            assert secret not in rendered
        if isinstance(current, BaseException):
            formatted = "".join(
                traceback.format_exception(type(current), current, current.__traceback__)
            )
            for secret in rendered_secrets:
                assert secret not in formatted
            pending.extend(current.args)
            pending.append(vars(current))
            if current.__cause__ is not None:
                pending.append(current.__cause__)
            if current.__context__ is not None:
                pending.append(current.__context__)
            errors = getattr(current, "errors", None)
            if callable(errors):
                pending.append(errors(include_url=False, include_input=True))
            as_dict = getattr(current, "dict", None)
            if callable(as_dict):
                pending.append(as_dict())
            trace = current.__traceback__
            while trace is not None:
                if str(Path(trace.tb_frame.f_code.co_filename).resolve()) == transfer_source:
                    pending.append(dict(trace.tb_frame.f_locals))
                trace = trace.tb_next
        elif isinstance(current, Mapping):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, (list, tuple, set, frozenset)):
            pending.extend(current)
        else:
            if isinstance(current, BaseModel):
                pending.append(current.model_dump(mode="python"))
            if is_dataclass(current) and not isinstance(current, type):
                pending.extend(
                    getattr(current, field.name)
                    for field in fields(current)
                    if hasattr(current, field.name)
                )
            with suppress(TypeError):
                pending.append(vars(current))


def test_v2_actual_seal_open_stage_recovery_and_token_redaction(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)

    assert len(network_dispatch_authorization_document_v2(fixture.authorization)) == 44
    assert len(network_dispatch_envelope_binding_document_v2(staged.binding)) == 19
    token = fixture.deriver.derive(fixture.authorization)
    payload = FrozenSearchExecutionPayloadV2(
        lineage=staged.request_ref.lineage,
        dispatch_authorization=fixture.authorization,
        dispatch_capability_token=token,
        execution_request=fixture.execution_request,
    )
    assert dispatch_capability_token_sha256_v2(token) == staged.binding.capability_token_sha256
    assert fixture.registry.capability_token_sha256(fixture.authorization) == (
        staged.binding.capability_token_sha256
    )
    assert (
        fixture.registry.capability_token_sha256_for_bound_request(
            lineage=staged.request_ref.lineage,
            binding=staged.binding,
        )
        == staged.binding.capability_token_sha256
    )

    assert token not in repr(payload)
    assert token not in str(payload)
    assert token not in str(payload.model_dump())
    assert token not in payload.model_dump_json()
    assert token not in staged.model_dump_json()
    assert token not in staged.request_ref.model_dump_json()
    request_blob = fixture.store.read_verified(staged.request_ref)
    assert token.encode() not in request_blob

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_DIRECT_EXECUTION_PAYLOAD_ACCESS_BLOCKED",
    ):
        fixture.network.admit_execution(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_DIRECT_EXECUTION_PAYLOAD_ACCESS_BLOCKED",
    ):
        fixture.network.open_execution_request(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash) is None
    )

    first = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    assert first.status is NetworkDispatchSearchOutcomeStatus.RESULT_STAGED
    recovered = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    assert recovered.status is NetworkDispatchSearchOutcomeStatus.RESULT_RECOVERED
    assert recovered.result_ref == first.result_ref
    assert fixture.provider.search_call_count == 1
    with pytest.raises(
        TypeError,
        match="unexpected keyword argument 'receipt_verifier'",
    ):
        fixture.ledger.open_search_result(
            staged_request=staged,
            started_binding=started,
            result_ref=first.result_ref,
            receipt_verifier=fixture.provider,
        )
    opened_result = fixture.ledger.open_search_result(
        staged_request=staged,
        started_binding=started,
        result_ref=first.result_ref,
    )
    assert opened_result.result_page.provider_id == fixture.provider.provider_id


@pytest.mark.parametrize(
    ("descriptor_field", "manifest_field", "replacement", "replacement_secret"),
    [
        (
            "provider_capabilities_hash",
            "capability_hash",
            _hash("receipt-keyring-replacement-capabilities"),
            None,
        ),
        (
            "response_receipt_key_id",
            "response_receipt_key_id",
            "receipt-keyring-replacement-key",
            None,
        ),
        (
            "response_receipt_key_version",
            "response_receipt_key_version",
            "v2",
            None,
        ),
        (
            "response_receipt_key_sha256",
            None,
            _hash_bytes(b"receipt-keyring-replacement-secret-000000000000"),
            b"receipt-keyring-replacement-secret-000000000000",
        ),
    ],
)
def test_receipt_keyring_rejects_capability_or_receipt_key_replacement(
    tmp_path: Path,
    descriptor_field: str,
    manifest_field: str | None,
    replacement: object,
    replacement_secret: bytes | None,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    outcome = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    key = fixture.receipt_keyring.keys[0]
    replacement_descriptor = _replace_provider_descriptor(
        fixture.provider_descriptor,
        **{descriptor_field: replacement},
    )
    object.__setattr__(key, "provider_descriptor", replacement_descriptor)
    if manifest_field is not None:
        object.__setattr__(
            key,
            "binding_manifest",
            fixture.binding_manifest.model_copy(
                update={manifest_field: replacement},
            ),
        )
    if replacement_secret is not None:
        object.__setattr__(key, "response_receipt_hmac_key", replacement_secret)
    assert key._integrity()

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_DESCRIPTOR_SET_MISMATCH",
    ):
        fixture.ledger.open_search_result(
            staged_request=staged,
            started_binding=started,
            result_ref=outcome.result_ref,
        )


def test_receipt_keyring_rejects_secret_or_registry_runtime_tamper(
    tmp_path: Path,
) -> None:
    secret_fixture = _fixture(tmp_path / "secret")
    secret_staged, secret_started = _stage_and_start(secret_fixture)
    secret_outcome = secret_fixture.network.execute_search_once(
        request_ref=secret_staged.request_ref,
        started_binding=secret_started,
    )
    object.__setattr__(
        secret_fixture.receipt_keyring.keys[0],
        "response_receipt_hmac_key",
        b"unmatched-receipt-keyring-secret-00000000000000",
    )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_RECEIPT_KEY_MISMATCH",
    ):
        secret_fixture.ledger.open_search_result(
            staged_request=secret_staged,
            started_binding=secret_started,
            result_ref=secret_outcome.result_ref,
        )

    registry_fixture = _fixture(tmp_path / "registry")
    registry_staged, registry_started = _stage_and_start(registry_fixture)
    registry_outcome = registry_fixture.network.execute_search_once(
        request_ref=registry_staged.request_ref,
        started_binding=registry_started,
    )
    replacement_candidate = registry_fixture.provider_registry_snapshot.model_copy(
        update={"network_policy_hash": _hash("receipt-keyring-replacement-network")}
    )
    object.__setattr__(
        registry_fixture.receipt_keyring,
        "registry_snapshot",
        replacement_candidate.model_copy(
            update={
                "content_hash": provider_registry_snapshot_content_hash_v2(replacement_candidate)
            }
        ),
    )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_REGISTRY_MISMATCH",
    ):
        registry_fixture.ledger.open_search_result(
            staged_request=registry_staged,
            started_binding=registry_started,
            result_ref=registry_outcome.result_ref,
        )


def test_receipt_verifier_instance_replacement_is_rejected(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    outcome = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    replacement_key = NetworkDispatchSearchReceiptVerificationKeyV2(
        binding_manifest=fixture.binding_manifest,
        provider_descriptor=fixture.provider_descriptor,
        response_receipt_hmac_key=fixture.receipt_secret,
    )
    object.__setattr__(fixture.receipt_keyring, "keys", (replacement_key,))

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_RECEIPT_KEYRING_MISMATCH",
    ):
        fixture.ledger.open_search_result(
            staged_request=staged,
            started_binding=started,
            result_ref=outcome.result_ref,
        )


def test_raw_token_is_absent_from_validation_errors_and_exception_chain(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    token = fixture.deriver.derive(fixture.authorization)
    payload = FrozenSearchExecutionPayloadV2(
        lineage=staged.request_ref.lineage,
        dispatch_authorization=fixture.authorization,
        dispatch_capability_token=token,
        execution_request=fixture.execution_request,
    )
    wrong_request = fixture.execution_request.model_copy(
        update={"request_nonce": _hash("wrong-request-nonce")}
    )
    query_canaries = _query_field_canaries(fixture.execution_request)

    with pytest.raises(ValidationError) as direct_error:
        FrozenSearchExecutionPayloadV2(
            lineage=payload.lineage,
            dispatch_authorization=payload.dispatch_authorization,
            dispatch_capability_token=token,
            execution_request=wrong_request,
        )
    _assert_secrets_absent_from_exception_graph(
        direct_error.value,
        token,
        *query_canaries,
    )
    assert token not in str(direct_error.value.errors())

    forged = FrozenSearchExecutionPayloadV2.model_construct(
        lineage=payload.lineage,
        dispatch_authorization=payload.dispatch_authorization,
        dispatch_capability_token=token,
        execution_request=wrong_request,
    )
    with pytest.raises(EncryptedTransferError) as wrapped_error:
        verify_frozen_search_execution_payload_v2(
            payload=forged,
            binding=staged.binding,
        )
    _assert_secrets_absent_from_exception_graph(
        wrapped_error.value,
        token,
        *query_canaries,
    )

    invalid_token = f"!{token[1:]}"
    with pytest.raises(ValidationError) as invalid_token_error:
        FrozenSearchExecutionPayloadV2(
            lineage=payload.lineage,
            dispatch_authorization=payload.dispatch_authorization,
            dispatch_capability_token=invalid_token,
            execution_request=payload.execution_request,
        )
    _assert_secrets_absent_from_exception_graph(
        invalid_token_error.value,
        invalid_token,
        *query_canaries,
    )

    plaintext_document = json.loads(
        transfer_module._frozen_search_execution_payload_plaintext_v2(payload)
    )
    plaintext_document["dispatch_capability_token"] = invalid_token
    invalid_plaintext = json.dumps(plaintext_document, separators=(",", ":")).encode()
    with pytest.raises(EncryptedTransferError) as parser_error:
        transfer_module._parse_frozen_search_execution_payload_plaintext_v2(invalid_plaintext)
    _assert_secrets_absent_from_exception_graph(
        parser_error.value,
        invalid_token,
        invalid_plaintext,
        *query_canaries,
    )

    scalar_plaintext = json.dumps(invalid_token).encode()
    with pytest.raises(EncryptedTransferError) as scalar_parser_error:
        transfer_module._parse_frozen_search_execution_payload_plaintext_v2(scalar_plaintext)
    _assert_secrets_absent_from_exception_graph(
        scalar_parser_error.value,
        invalid_token,
        scalar_plaintext,
    )


def test_stage_store_failure_traceback_holds_no_raw_capability_or_plaintext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    token = fixture.deriver.derive(fixture.authorization)
    payload = FrozenSearchExecutionPayloadV2(
        lineage=transfer_module.search_execution_lineage_v2_from_authorization(
            fixture.authorization
        ),
        dispatch_authorization=fixture.authorization,
        dispatch_capability_token=token,
        execution_request=fixture.execution_request,
    )
    plaintext = transfer_module._frozen_search_execution_payload_plaintext_v2(payload)

    def fail_stage_once(*, object_ref: str, blob: bytes) -> None:
        del object_ref, blob
        raise EncryptedTransferError("TEST_STAGE_ONCE_FAILURE")

    monkeypatch.setattr(fixture.store, "stage_once", fail_stage_once)
    with pytest.raises(EncryptedTransferError) as stage_error:
        fixture.ledger.stage_execution_request(
            authorization=fixture.authorization,
            execution_request=fixture.execution_request,
            binding_id=UUID("a0000000-0000-4000-8000-000000000001"),
        )
    _assert_secrets_absent_from_exception_graph(
        stage_error.value,
        token,
        plaintext,
        *_query_field_canaries(fixture.execution_request),
    )


def test_provider_failure_traceback_holds_no_raw_capability_or_plaintext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    token = fixture.deriver.derive(fixture.authorization)
    request_blob = fixture.store.read_verified(staged.request_ref)
    plaintext = transfer_module._open_payload(
        transfer_ref=staged.request_ref,
        blob=request_blob,
        expected_direction=transfer_module.TransferDirection.EXECUTION_REQUEST,
        trusted_signing_key_ref=fixture.network._keys.ledger_request_signing_key_ref,
        trusted_signing_public_key=fixture.network._keys.ledger_request_signing_public_key,
        recipient_key_ref=fixture.network._keys.request_decryption_key_ref,
        recipient_private_key=fixture.network._keys.request_decryption_private_key,
        now=fixture.now,
        current_execution_revocation_epoch=(
            fixture.network._keys.current_execution_revocation_epoch
        ),
    )

    original_hmac_new = transfer_module.hmac.new

    def fail_provider_receipt_hmac(key, message=None, digestmod=""):
        if isinstance(message, bytes) and message.startswith(
            transfer_module._PROVIDER_RECEIPT_DOMAIN
        ):
            raise EncryptedTransferError("TEST_PROVIDER_FAILURE")
        return original_hmac_new(key, message, digestmod)

    monkeypatch.setattr(transfer_module.hmac, "new", fail_provider_receipt_hmac)
    with pytest.raises(EncryptedTransferError) as provider_error:
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    _assert_secrets_absent_from_exception_graph(
        provider_error.value,
        token,
        plaintext,
        *_query_field_canaries(fixture.execution_request),
    )


def test_provider_replacement_between_decrypt_and_search_is_revalidated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    original_open = transfer_module._open_authorized_execution_request_v2
    original_descriptor = fixture.provider.provider_descriptor_v2
    replacement_descriptor = _replace_provider_descriptor(
        fixture.provider_descriptor,
        provider_capabilities_hash=_hash("post-decrypt-replacement-capabilities"),
    )

    def open_then_replace_provider(**kwargs):
        opened = original_open(**kwargs)
        fixture.provider.provider_descriptor_v2 = replacement_descriptor
        return opened

    monkeypatch.setattr(
        transfer_module,
        "_open_authorized_execution_request_v2",
        open_then_replace_provider,
    )
    with pytest.raises(EncryptedTransferError) as mutation_error:
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert mutation_error.value.code == "TRANSFER_V2_PROVIDER_DESCRIPTOR_SET_MISMATCH"
    assert fixture.provider.search_call_count == 0
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash)
        is not None
    )
    _assert_secrets_absent_from_exception_graph(
        mutation_error.value,
        *_query_field_canaries(fixture.execution_request),
    )

    fixture.provider.provider_descriptor_v2 = original_descriptor
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_NETWORK_EXECUTION_AMBIGUOUS",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert fixture.provider.search_call_count == 0


def test_provider_mutation_during_search_is_revalidated_before_result_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    original_hmac_new = transfer_module.hmac.new

    def mutate_provider_during_receipt_hmac(key, message=None, digestmod=""):
        result = original_hmac_new(key, message, digestmod)
        if isinstance(message, bytes) and message.startswith(
            transfer_module._PROVIDER_RECEIPT_DOMAIN
        ):
            fixture.provider.search = lambda **_kwargs: None
        return result

    monkeypatch.setattr(
        transfer_module.hmac,
        "new",
        mutate_provider_during_receipt_hmac,
    )
    with pytest.raises(EncryptedTransferError) as mutation_error:
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert mutation_error.value.code == "TRANSFER_V2_PROVIDER_EXECUTABLE_MISMATCH"
    assert fixture.provider.search_call_count == 1
    result_claim_hash = transfer_module._network_dispatch_result_claim_hash_v2(
        request_ref=staged.request_ref,
        binding=started.binding,
    )
    assert fixture.store.read_claimed_object_ref(claim_hash=result_claim_hash) is None
    _assert_secrets_absent_from_exception_graph(
        mutation_error.value,
        *_query_field_canaries(fixture.execution_request),
    )

    del fixture.provider.search
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_NETWORK_EXECUTION_AMBIGUOUS",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert fixture.provider.search_call_count == 1


def test_result_parse_failure_traceback_holds_no_decrypted_plaintext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    outcome = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    invalid_result_plaintext = b'{"raw_result_marker":"result-plaintext-must-not-enter-exceptions"}'

    def return_invalid_result_plaintext(**_kwargs) -> bytes:
        return invalid_result_plaintext

    monkeypatch.setattr(
        transfer_module,
        "_open_payload",
        return_invalid_result_plaintext,
    )
    with pytest.raises(EncryptedTransferError) as result_error:
        fixture.ledger.open_search_result(
            staged_request=staged,
            started_binding=started,
            result_ref=outcome.result_ref,
        )
    assert result_error.value.code == "TRANSFER_V2_RESULT_PAYLOAD_INVALID"
    _assert_secrets_absent_from_exception_graph(
        result_error.value,
        invalid_result_plaintext,
        "result-plaintext-must-not-enter-exceptions",
    )


def test_receipt_failure_traceback_holds_no_verified_result_plaintext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    outcome = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    result_blob = fixture.store.read_verified(outcome.result_ref)
    result_plaintext = transfer_module._open_payload(
        transfer_ref=outcome.result_ref,
        blob=result_blob,
        expected_direction=transfer_module.TransferDirection.SEARCH_RESULT,
        trusted_signing_key_ref=fixture.ledger._keys.network_result_signing_key_ref,
        trusted_signing_public_key=fixture.ledger._keys.network_result_signing_public_key,
        recipient_key_ref=fixture.ledger._keys.result_decryption_key_ref,
        recipient_private_key=fixture.ledger._keys.result_decryption_private_key,
        now=fixture.now,
        current_execution_revocation_epoch=(
            fixture.ledger._keys.current_execution_revocation_epoch
        ),
    )

    def fail_receipt_verification(
        _self,
        *,
        lineage,
        page,
    ) -> None:
        del lineage, page
        raise EncryptedTransferError("TEST_RECEIPT_VERIFICATION_FAILURE")

    monkeypatch.setattr(
        NetworkDispatchSearchReceiptVerifierKeyringV2,
        "verify",
        fail_receipt_verification,
    )
    with pytest.raises(EncryptedTransferError) as receipt_error:
        fixture.ledger.open_search_result(
            staged_request=staged,
            started_binding=started,
            result_ref=outcome.result_ref,
        )
    assert receipt_error.value.code == "TEST_RECEIPT_VERIFICATION_FAILURE"
    _assert_secrets_absent_from_exception_graph(
        receipt_error.value,
        result_plaintext,
    )


@pytest.mark.parametrize(
    "fault_site",
    ["seal", "stage_once", "metadata_verify", "tombstone_store"],
)
def test_result_stage_faults_do_not_leak_request_or_result_locals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault_site: str,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    expected_provider = DeterministicNoSocketSearchProviderV1(
        provider_id=fixture.provider_descriptor.provider_id,
        response_receipt_key_id=fixture.provider_descriptor.response_receipt_key_id,
        response_receipt_key_version=(fixture.provider_descriptor.response_receipt_key_version),
        response_receipt_hmac_key=fixture.receipt_secret,
        provider_descriptor_v2=fixture.provider_descriptor,
    )
    expected_page = expected_provider.search(
        request=fixture.execution_request,
        captured_at=staged.request_ref.created_at,
    )
    error_code = f"TEST_RESULT_{fault_site.upper()}_FAILURE"
    if fault_site == "seal":
        original_seal = transfer_module._seal_payload

        def fail_result_seal(**kwargs):
            if kwargs["direction"] is transfer_module.TransferDirection.SEARCH_RESULT:
                raise EncryptedTransferError(error_code)
            return original_seal(**kwargs)

        monkeypatch.setattr(transfer_module, "_seal_payload", fail_result_seal)
    elif fault_site == "stage_once":

        def fail_result_stage_once(*, object_ref: str, blob: bytes) -> None:
            del object_ref, blob
            raise EncryptedTransferError(error_code)

        monkeypatch.setattr(fixture.store, "stage_once", fail_result_stage_once)
    elif fault_site == "metadata_verify":
        original_verify = transfer_module._verify_envelope_metadata_and_signature

        def fail_result_metadata_verify(**kwargs):
            if kwargs["expected_direction"] is transfer_module.TransferDirection.SEARCH_RESULT:
                raise EncryptedTransferError(error_code)
            return original_verify(**kwargs)

        monkeypatch.setattr(
            transfer_module,
            "_verify_envelope_metadata_and_signature",
            fail_result_metadata_verify,
        )
    else:

        def fail_result_tombstone(**_kwargs) -> None:
            raise EncryptedTransferError(error_code)

        monkeypatch.setattr(fixture.store, "tombstone_once", fail_result_tombstone)

    with pytest.raises(EncryptedTransferError) as stage_error:
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert stage_error.value.code == error_code
    assert fixture.provider.search_call_count == 1
    result_plaintext = transfer_module._canonical_bytes(
        transfer_module.FrozenSearchResultPayloadV2(
            lineage=staged.request_ref.lineage,
            execution_request_hash=staged.request_ref.lineage.execution_request_hash,
            dispatch_binding=started,
            result_page=expected_page,
        )
    )
    _assert_secrets_absent_from_exception_graph(
        stage_error.value,
        expected_page.provider_receipt_hmac,
        result_plaintext,
        *_query_field_canaries(fixture.execution_request),
    )


def test_provider_exception_group_is_sanitized_before_public_raise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    request_canaries = _query_field_canaries(fixture.execution_request)
    result_canary = "provider-result-canary-must-not-enter-exceptions"
    original_hmac_new = transfer_module.hmac.new

    def fail_with_exception_group(key, message=None, digestmod=""):
        if isinstance(message, bytes) and message.startswith(
            transfer_module._PROVIDER_RECEIPT_DOMAIN
        ):
            raise ExceptionGroup(
                "provider failure",
                (
                    RuntimeError(request_canaries[0]),
                    ValueError(result_canary),
                ),
            )
        return original_hmac_new(key, message, digestmod)

    monkeypatch.setattr(transfer_module.hmac, "new", fail_with_exception_group)
    with pytest.raises(EncryptedTransferError) as group_error:
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert group_error.value.code == "TRANSFER_V2_PROVIDER_EXECUTION_FAILED"
    _assert_secrets_absent_from_exception_graph(
        group_error.value,
        result_canary,
        *request_canaries,
    )


def test_forged_start_permit_fails_before_any_store_read_or_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    forged = started.model_copy(
        update={"signature_b64": base64.b64encode(bytes(64)).decode("ascii")}
    )
    calls = {"claim": 0, "read": 0}
    original_claim = fixture.store.claim_network_execution_once
    original_read = fixture.store.read_verified

    def counted_claim(*args, **kwargs):
        calls["claim"] += 1
        return original_claim(*args, **kwargs)

    def counted_read(*args, **kwargs):
        calls["read"] += 1
        return original_read(*args, **kwargs)

    monkeypatch.setattr(fixture.store, "claim_network_execution_once", counted_claim)
    monkeypatch.setattr(fixture.store, "read_verified", counted_read)
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_DISPATCH_START_SIGNATURE_INVALID",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=forged,
        )
    assert calls == {"claim": 0, "read": 0}
    assert fixture.provider.search_call_count == 0


def test_caller_cannot_inject_provider_per_execution(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    wrong_provider = DeterministicNoSocketSearchProviderV1(
        provider_id="different-no-socket-provider-v1",
        response_receipt_key_id="different-provider-receipt-v1",
        response_receipt_key_version="v1",
        response_receipt_hmac_key=b"different-provider-receipt-secret-000000000000",
    )

    with pytest.raises(TypeError, match="unexpected keyword argument 'provider'"):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
            provider=wrong_provider,
        )
    assert wrong_provider.search_call_count == 0
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash) is None
    )

    outcome = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=started,
    )
    assert outcome.status is NetworkDispatchSearchOutcomeStatus.RESULT_STAGED
    assert fixture.provider.search_call_count == 1


@pytest.mark.parametrize("replacement_scope", ["instance", "class"])
def test_provider_executable_replacement_is_rejected_before_claim_or_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replacement_scope: str,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    replacement_calls = 0

    def replacement_search(*_args, **_kwargs):
        nonlocal replacement_calls
        replacement_calls += 1
        raise AssertionError("replacement Provider executable must never run")

    if replacement_scope == "instance":
        monkeypatch.setattr(fixture.provider, "search", replacement_search)
    else:
        monkeypatch.setattr(
            DeterministicNoSocketSearchProviderV1,
            "search",
            replacement_search,
        )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_EXECUTABLE_MISMATCH",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert replacement_calls == 0
    assert fixture.provider.search_call_count == 0
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash) is None
    )


@pytest.mark.parametrize("replacement_scope", ["instance", "class"])
def test_provider_descriptor_integrity_callable_replacement_is_rejected_before_claim_or_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replacement_scope: str,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    replacement_calls = 0

    def replacement_descriptor_integrity(*_args, **_kwargs):
        nonlocal replacement_calls
        replacement_calls += 1
        return True

    if replacement_scope == "instance":
        monkeypatch.setattr(
            fixture.provider,
            "_v2_descriptor_integrity",
            replacement_descriptor_integrity,
        )
    else:
        monkeypatch.setattr(
            DeterministicNoSocketSearchProviderV1,
            "_v2_descriptor_integrity",
            replacement_descriptor_integrity,
        )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_EXECUTABLE_MISMATCH",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert replacement_calls == 0
    assert fixture.provider.search_call_count == 0
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash) is None
    )


@pytest.mark.parametrize(
    ("field", "replacement", "replacement_secret"),
    [
        ("provider_id", "same-name-replacement-provider", None),
        ("provider_version", "conformance-v2", None),
        ("provider_capabilities_hash", _hash("replacement-capabilities"), None),
        ("response_receipt_key_id", "replacement-receipt-key", None),
        ("response_receipt_key_version", "v2", None),
        (
            "response_receipt_key_sha256",
            _hash_bytes(b"replacement-receipt-secret-v2-00000000000000"),
            b"replacement-receipt-secret-v2-00000000000000",
        ),
    ],
)
def test_pinned_provider_registry_blocks_cross_instance_descriptor_replacement_before_io(
    tmp_path: Path,
    field: str,
    replacement: object,
    replacement_secret: bytes | None,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    replacement_descriptor = _replace_provider_descriptor(
        fixture.provider_descriptor,
        **{field: replacement},
    )
    fixture.provider.provider_descriptor_v2 = replacement_descriptor
    fixture.provider.provider_id = replacement_descriptor.provider_id
    fixture.provider.response_receipt_key_id = replacement_descriptor.response_receipt_key_id
    fixture.provider.response_receipt_key_version = (
        replacement_descriptor.response_receipt_key_version
    )
    if replacement_secret is not None:
        fixture.provider._DeterministicNoSocketSearchProviderV1__receipt_key = replacement_secret
    assert fixture.provider._v2_descriptor_integrity()

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_DESCRIPTOR_SET_MISMATCH",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert fixture.provider.search_call_count == 0
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash) is None
    )


def test_provider_registry_snapshot_hash_is_existing_registry_content_hash(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    snapshot = fixture.provider_registry_snapshot

    assert snapshot.sealed is True
    assert snapshot.registry_purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY
    assert snapshot.registrations == (snapshot.registrations[0].model_copy(),)
    assert provider_registry_snapshot_content_hash_v2(snapshot) == snapshot.content_hash
    assert fixture.provider_registry.registry_snapshot == snapshot
    assert fixture.receipt_keyring.registry_snapshot == snapshot
    assert fixture.provider_registry.registry_snapshot_hash == snapshot.content_hash
    assert fixture.receipt_keyring.registry_snapshot_hash == snapshot.content_hash
    assert fixture.provider_registry.descriptor_set_hash != snapshot.content_hash


def test_binding_manifest_fingerprint_is_byte_compatible_with_django_model(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    manifest = fixture.binding_manifest
    django_binding = SearchProviderBinding(
        id=manifest.binding_id,
        organization_id=manifest.organization_id,
        execution_mode=manifest.execution_mode,
        simulation=manifest.simulation,
        provider_id=manifest.provider_id,
        provider_version=manifest.provider_version,
        provider_contract_version=manifest.provider_contract_version,
        binding_version=manifest.binding_version,
        source_id=manifest.source_id,
        source_policy_id=manifest.source_policy_id,
        source_policy_version=manifest.source_policy_version,
        source_policy_document={"fingerprint-only": True},
        source_policy_hash=manifest.source_policy_hash,
        source_policy_set_hash=manifest.source_policy_set_hash,
        network_policy_hash=manifest.network_policy_hash,
        capability_hash=manifest.capability_hash,
        response_receipt_key_id=manifest.response_receipt_key_id,
        response_receipt_key_version=manifest.response_receipt_key_version,
        registry_snapshot_hash=manifest.registry_snapshot_hash,
        supports_fetch=manifest.supports_fetch,
        persisted_personal_data=manifest.persisted_personal_data,
        redaction_policy_version=manifest.redaction_policy_version,
        authorization_basis=manifest.authorization_basis,
        access_method=manifest.access_method,
        admitted_at=fixture.now,
        customer_side_effects=manifest.customer_side_effects,
        customer_write_operations=manifest.customer_write_operations,
    )

    assert len(NetworkDispatchSearchProviderBindingManifestV2.model_fields) == 25
    assert len(transfer_module.network_dispatch_search_provider_binding_document_v2(manifest)) == 25
    assert network_dispatch_search_provider_binding_fingerprint_v2(manifest) == (
        search_provider_binding_fingerprint(django_binding)
    )


def test_provider_tcb_rejects_unsealed_snapshot_and_wrong_receipt_secret_at_startup(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    unsealed_snapshot = ProviderRegistry(execution_mode=ExecutionMode.LIVE).snapshot()
    registration = fixture.provider_registry.registrations[0]

    with pytest.raises(ValueError, match="sealed LIVE Shadow snapshot"):
        NetworkDispatchSearchProviderRegistryV2(
            registrations=(registration,),
            registry_snapshot=unsealed_snapshot,
        )
    with pytest.raises(ValueError, match="does not match its descriptor pin"):
        NetworkDispatchSearchReceiptVerificationKeyV2(
            binding_manifest=fixture.binding_manifest,
            provider_descriptor=fixture.provider_descriptor,
            response_receipt_hmac_key=(b"wrong-startup-receipt-secret-000000000000000"),
        )


def test_registry_snapshot_replacement_fails_before_claim_or_provider_io(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    replacement_candidate = fixture.provider_registry_snapshot.model_copy(
        update={"network_policy_hash": _hash("replacement-network-policy")}
    )
    replacement_snapshot = replacement_candidate.model_copy(
        update={"content_hash": provider_registry_snapshot_content_hash_v2(replacement_candidate)}
    )
    object.__setattr__(
        fixture.provider_registry,
        "registry_snapshot",
        replacement_snapshot,
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_REGISTRY_MISMATCH",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert fixture.provider.search_call_count == 0
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash) is None
    )


def test_provider_runtime_instance_replacement_is_rejected_before_io(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    replacement_provider = DeterministicNoSocketSearchProviderV1(
        provider_id=fixture.provider_descriptor.provider_id,
        response_receipt_key_id=fixture.provider_descriptor.response_receipt_key_id,
        response_receipt_key_version=(fixture.provider_descriptor.response_receipt_key_version),
        response_receipt_hmac_key=fixture.receipt_secret,
        provider_descriptor_v2=fixture.provider_descriptor,
    )
    object.__setattr__(
        fixture.provider_registry,
        "registrations",
        (
            NetworkDispatchSearchProviderRuntimeV2(
                binding_manifest=fixture.binding_manifest,
                provider=replacement_provider,
            ),
        ),
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_PROVIDER_INSTANCE_MISMATCH",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert replacement_provider.search_call_count == 0
    assert fixture.provider.search_call_count == 0
    assert (
        fixture.store.read_network_execution_claim(binding_hash=staged.binding.binding_hash) is None
    )


@pytest.mark.parametrize("worker_count", [2, 8])
def test_signed_start_permit_has_one_durable_execution_admission(
    tmp_path: Path,
    worker_count: int,
) -> None:
    fixture = _fixture(tmp_path / str(worker_count))
    staged, started = _stage_and_start(fixture)

    def execute() -> str:
        try:
            outcome = fixture.network.execute_search_once(
                request_ref=staged.request_ref,
                started_binding=started,
            )
        except EncryptedTransferError as error:
            return error.code
        return outcome.status.value

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        outcomes = tuple(executor.map(lambda _index: execute(), range(worker_count)))

    assert outcomes.count("RESULT_STAGED") == 1
    assert fixture.provider.search_call_count == 1
    assert (
        outcomes.count("RESULT_RECOVERED")
        + outcomes.count("TRANSFER_V2_NETWORK_EXECUTION_AMBIGUOUS")
        == worker_count - 1
    )


def test_same_binding_with_two_valid_start_permits_executes_provider_once(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    staged, first_started = _stage_and_start(fixture)
    first = fixture.network.execute_search_once(
        request_ref=staged.request_ref,
        started_binding=first_started,
    )
    assert first.status is NetworkDispatchSearchOutcomeStatus.RESULT_STAGED
    assert fixture.provider.search_call_count == 1

    second_started_at = fixture.now + timedelta(seconds=1)
    second_committed_start = CommittedNetworkDispatchStartV2(
        organization_id=fixture.authorization.organization_id,
        authorization_id=fixture.authorization.authorization_id,
        authorization_hash=fixture.authorization.authorization_hash,
        binding_id=staged.binding.binding_id,
        binding_hash=staged.binding.binding_hash,
        jti=fixture.authorization.jti,
        search_attempt_id=fixture.authorization.search_attempt_id,
        operation_key=fixture.authorization.operation_key,
        network_worker_identity=fixture.authorization.network_worker_identity,
        started_at=second_started_at,
        expires_at=fixture.authorization.expires_at,
        signer_key_id=fixture.authorization.signer_key_id,
        signer_key_version=fixture.authorization.signer_key_version,
        signing_epoch=fixture.authorization.signing_epoch,
    )
    second_started = fixture.registry.sign_committed_start(
        authorization=fixture.authorization,
        binding=staged.binding,
        committed_start=second_committed_start,
    )
    assert second_started.start_permit_hash != first_started.start_permit_hash
    fixture.clock.value = second_started_at

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_NETWORK_EXECUTION_CLAIM_CONFLICT",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=second_started,
        )
    assert fixture.provider.search_call_count == 1


def test_committed_start_is_exact_strict_rpc_result(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    staged, _started = _stage_and_start(fixture)
    assert len(CommittedNetworkDispatchStartV2.model_fields) == 16

    committed = CommittedNetworkDispatchStartV2(
        organization_id=fixture.authorization.organization_id,
        authorization_id=fixture.authorization.authorization_id,
        authorization_hash=fixture.authorization.authorization_hash,
        binding_id=staged.binding.binding_id,
        binding_hash=staged.binding.binding_hash,
        jti=fixture.authorization.jti,
        search_attempt_id=fixture.authorization.search_attempt_id,
        operation_key=fixture.authorization.operation_key,
        network_worker_identity=fixture.authorization.network_worker_identity,
        started_at=fixture.now,
        expires_at=fixture.authorization.expires_at,
        signer_key_id=fixture.authorization.signer_key_id,
        signer_key_version=fixture.authorization.signer_key_version,
        signing_epoch=fixture.authorization.signing_epoch,
    )
    with pytest.raises(ValidationError):
        CommittedNetworkDispatchStartV2.model_validate(
            {**committed.model_dump(), "uncommitted_input": "forbidden"}
        )

    wrong_committed = committed.model_copy(update={"binding_hash": _hash("wrong-binding")})
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_DISPATCH_START_AUTHORITY_MISMATCH",
    ):
        fixture.registry.sign_committed_start(
            authorization=fixture.authorization,
            binding=staged.binding,
            committed_start=wrong_committed,
        )


def test_retry_after_execution_claim_without_result_is_ambiguous(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    original_open = transfer_module._open_payload

    def crash_after_claim(**_kwargs):
        raise EncryptedTransferError("TEST_CRASH_AFTER_EXECUTION_CLAIM")

    monkeypatch.setattr(transfer_module, "_open_payload", crash_after_claim)
    with pytest.raises(
        EncryptedTransferError,
        match="TEST_CRASH_AFTER_EXECUTION_CLAIM",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    monkeypatch.setattr(transfer_module, "_open_payload", original_open)

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_NETWORK_EXECUTION_AMBIGUOUS",
    ):
        fixture.network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )
    assert fixture.provider.search_call_count == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("authorization_hash", _hash("wrong-authorization")),
        ("jti", UUID("90000000-0000-4000-8000-000000000099")),
        ("request_object_ref", f"transfer-object:{'1' * 64}"),
        ("request_object_hash", _hash("wrong-request-object")),
        ("request_plaintext_hash", _hash("wrong-request-plaintext")),
        ("request_lineage_hash", _hash("wrong-request-lineage")),
    ],
)
def test_validly_resigned_wrong_a_or_request_binding_is_rejected(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    fixture = _fixture(tmp_path)
    staged, _started = _stage_and_start(fixture)
    document = network_dispatch_envelope_binding_document_v2(staged.binding)
    document[field] = str(value) if isinstance(value, UUID) else value
    binding_hash = network_dispatch_envelope_binding_hash_v2(document)
    wrong_binding = NetworkDispatchEnvelopeBindingRefV2.model_validate_json(
        json.dumps(
            {
                **document,
                "binding_hash": binding_hash,
                "signature_b64": fixture.signing_key.sign_binding_hash(binding_hash),
            }
        )
    )

    with pytest.raises(EncryptedTransferError, match="TRANSFER_V2_DISPATCH_BINDING_MISMATCH"):
        verify_network_dispatch_binding_for_request_v2(
            request_ref=staged.request_ref,
            binding=wrong_binding,
            verifier_keyring=fixture.registry.verifier_keyring(),
            now=fixture.now,
        )


def test_wrong_token_signature_tenant_and_v1_production_boundary_fail_closed(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    staged, started = _stage_and_start(fixture)
    wrong_token_payload = FrozenSearchExecutionPayloadV2(
        lineage=staged.request_ref.lineage,
        dispatch_authorization=fixture.authorization,
        dispatch_capability_token="A" * 43,
        execution_request=fixture.execution_request,
    )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_EXECUTION_AUTHORITY_MISMATCH",
    ):
        verify_frozen_search_execution_payload_v2(
            payload=wrong_token_payload,
            binding=staged.binding,
        )

    forged_binding = staged.binding.model_copy(
        update={"signature_b64": base64.b64encode(bytes(64)).decode("ascii")}
    )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_DISPATCH_BINDING_SIGNATURE_INVALID",
    ):
        verify_network_dispatch_binding_for_request_v2(
            request_ref=staged.request_ref,
            binding=forged_binding,
            verifier_keyring=fixture.registry.verifier_keyring(),
            now=fixture.now,
        )

    other_tenant_network = AuthorizedEncryptedSearchNetworkV2(
        store=fixture.store,
        keys=fixture.network._keys,
        verifier_keyring=fixture.registry.verifier_keyring(),
        provider_registry=fixture.provider_registry,
        organization_id=UUID("00000000-0000-4000-8000-000000000099"),
        workload_identity=fixture.authorization.network_worker_identity,
        clock=fixture.clock,
    )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_V2_NETWORK_TENANT_OR_WORKLOAD_MISMATCH",
    ):
        other_tenant_network.execute_search_once(
            request_ref=staged.request_ref,
            started_binding=started,
        )

    v2_lineage = staged.request_ref.lineage
    v1_lineage = SearchExecutionLineageV1(
        organization_id=v2_lineage.organization_id,
        study_ref=v2_lineage.study_ref,
        search_run_ref=v2_lineage.search_run_ref,
        round_ordinal=v2_lineage.round_ordinal,
        search_attempt_ref=v2_lineage.search_attempt_ref,
        operation_key=v2_lineage.operation_key,
        provider_admission_ref=v2_lineage.provider_admission_ref,
        provider_admission_hash=v2_lineage.provider_admission_hash,
        provider_binding_ref=v2_lineage.provider_binding_ref,
        provider_id=v2_lineage.provider_id,
        provider_version=v2_lineage.provider_version,
        provider_capabilities_hash=v2_lineage.provider_capabilities_hash,
        provider_registry_hash=v2_lineage.provider_registry_hash,
        source_policy_set_hash=v2_lineage.source_policy_set_hash,
        source_policy_hash=v2_lineage.source_policy_hash,
        network_policy_hash=v2_lineage.network_policy_hash,
        query_hash=v2_lineage.query_hash,
        execution_request_hash=v2_lineage.execution_request_hash,
        request_nonce=v2_lineage.request_nonce,
        temporal_namespace=v2_lineage.temporal_namespace,
        temporal_workflow_id=v2_lineage.temporal_workflow_id,
        temporal_workflow_run_id=v2_lineage.temporal_workflow_run_id,
        temporal_activity_id=v2_lineage.temporal_activity_id,
        dispatch_nonce=v2_lineage.dispatch_nonce,
        network_workload_identity=v2_lineage.network_workload_identity,
        issued_at=v2_lineage.issued_at,
        expires_at=v2_lineage.expires_at,
        revocation_epoch=v2_lineage.revocation_epoch,
    )
    v1_ref = EncryptedSearchTransferRefV1(
        direction=staged.request_ref.direction,
        object_ref=staged.request_ref.object_ref,
        object_hash=staged.request_ref.object_hash,
        plaintext_hash=staged.request_ref.plaintext_hash,
        lineage=v1_lineage,
        lineage_hash=canonical_sha256(v1_lineage),
        sender_signing_key=staged.request_ref.sender_signing_key,
        recipient_encryption_key=staged.request_ref.recipient_encryption_key,
        created_at=staged.request_ref.created_at,
        expires_at=staged.request_ref.expires_at,
        byte_size=staged.request_ref.byte_size,
        object_epoch=staged.request_ref.object_epoch,
    )
    with pytest.raises(EncryptedTransferError, match="TRANSFER_V1_PRODUCTION_HARD_BLOCKED"):
        verify_network_dispatch_binding_for_request_v2(
            request_ref=v1_ref,
            binding=staged.binding,
            verifier_keyring=fixture.registry.verifier_keyring(),
            now=fixture.now,
        )


def test_authority_registry_rejects_key_or_kdf_replacement_under_same_identity() -> None:
    private_key = Ed25519PrivateKey.generate()
    public_pin = ed25519_public_key_sha256_v2(private_key.public_key())
    secret = b"authority-kdf-secret-000000000000000000000000"
    signing_key = NetworkDispatchBindingSigningKeyV2(
        key_id="broker-key",
        key_version="v1",
        signing_epoch=1,
        public_key_sha256=public_pin,
        private_key=private_key,
    )
    deriver = DeterministicHmacDispatchCapabilityDeriverV2(
        key_id="broker-key",
        key_version="v1",
        derivation_epoch=1,
        secret_sha256=_hash_bytes(secret),
        secret=secret,
    )
    bundle = NetworkDispatchBrokerAuthorityBundleV2(
        signing_key=signing_key,
        capability_deriver=deriver,
    )

    with pytest.raises(ValueError, match="duplicate identity"):
        NetworkDispatchBrokerAuthorityRegistryV2(
            authorities=(bundle, bundle),
            active_identity=bundle.identity,
        )
    with pytest.raises(ValueError, match="pinned public key"):
        NetworkDispatchBindingSigningKeyV2(
            key_id="broker-key",
            key_version="v1",
            signing_epoch=1,
            public_key_sha256=public_pin,
            private_key=Ed25519PrivateKey.generate(),
        )
    with pytest.raises(ValueError, match="does not match its pin"):
        DeterministicHmacDispatchCapabilityDeriverV2(
            key_id="broker-key",
            key_version="v1",
            derivation_epoch=1,
            secret_sha256=_hash_bytes(secret),
            secret=b"replaced-kdf-secret-000000000000000000000",
        )
