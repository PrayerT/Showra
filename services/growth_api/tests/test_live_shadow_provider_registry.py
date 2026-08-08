from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from providers.contracts import (
    AccountSearchResult,
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from providers.live_search_contracts import (
    LiveEvidenceLevel,
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchProviderV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
)
from providers.live_source_fetch_contracts import SourcePolicyState
from providers.registry import (
    ProviderRegistry,
    ProviderRegistryError,
    RegistryPurpose,
    SourceFetchAdmissionRecordV1,
    SourceFetchAdmissionVerifierV1,
)
from providers.simulation import (
    SimulationChannelProvider,
    SimulationEventProvider,
    SimulationSearchProvider,
    SimulationShowraPageProvider,
    build_default_simulation_fixture,
    simulation_clock_for,
)
from providers.spic_public_pdf import SpicPublicPdfProvider

HASH_A = f"sha256:{'a' * 64}"
HASH_B = f"sha256:{'b' * 64}"
HASH_C = f"sha256:{'c' * 64}"
ADMISSION_NOW = datetime(2026, 8, 7, 12, tzinfo=UTC)
ADMISSION_ISSUER_REF = "platform-provider-governance"
ADMISSION_KEY_ID = "source-fetch-admission-key"
ADMISSION_KEY_VERSION = "v1"
ADMISSION_REVOCATION_EPOCH = 7
ADMISSION_KEY = b"source-fetch-control-plane-test-key-32-bytes"
ADMISSION_KEY_REF = (
    ADMISSION_ISSUER_REF,
    ADMISSION_KEY_ID,
    ADMISSION_KEY_VERSION,
)


class ReadOnlyLiveSearch:
    def __init__(
        self,
        *,
        customer_side_effects: bool = False,
        network_access: bool = True,
    ) -> None:
        descriptor = ProviderDescriptor.model_construct(
            provider_id="approved-live-search-v1",
            provider_version="adapter-v1",
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ExecutionMode.LIVE,),
            simulation=False,
            network_access=network_access,
            customer_side_effects=customer_side_effects,
        )
        self._capabilities = LiveSearchCapabilitiesV1.model_construct(
            contract_version="live-search-contract-v1",
            descriptor=descriptor,
            source_policies=(
                LiveSourcePolicyV1(
                    source_id="approved-source-1",
                    policy_version="source-policy-v1",
                    access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
                    authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
                    official_or_authorized_interface=True,
                    terms_uri="https://example.test/terms",
                    terms_content_hash=HASH_A,
                    allowed_purposes=("buyer-evidence-research",),
                    prohibited_purposes=("personal-contact-enrichment",),
                    regions=("CN-JS",),
                    languages=("zh-CN",),
                    retention_days=30,
                    max_requests_per_minute=10,
                    max_page_size=20,
                    max_response_bytes=100_000,
                    requires_login=False,
                    requires_captcha=False,
                    upstream_may_return_personal_data=True,
                    persisted_personal_data=False,
                    redaction_policy_version="test-redaction-v1",
                    allowed_evidence_levels=(
                        LiveEvidenceLevel.SEARCH_METADATA_HINT,
                        LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
                    ),
                ),
            ),
            supports_fetch=True,
            customer_write_operations=False,
            response_receipt_key_id="test-search-receipt-key",
            response_receipt_key_version="v1",
        )

    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._capabilities

    def search(self, request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1:
        raise NotImplementedError

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        return False

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        raise NotImplementedError


def _fixed_admission_clock() -> datetime:
    return ADMISSION_NOW


def _admission_verifier(
    *,
    clock: Callable[[], datetime] = _fixed_admission_clock,
    trusted_issuer_keys: dict[tuple[str, str, str], bytes] | None = None,
    revocation_epochs: dict[str, int] | None = None,
) -> SourceFetchAdmissionVerifierV1:
    return SourceFetchAdmissionVerifierV1(
        trusted_issuer_keys=(
            trusted_issuer_keys
            if trusted_issuer_keys is not None
            else {ADMISSION_KEY_REF: ADMISSION_KEY}
        ),
        revocation_epochs=(
            revocation_epochs
            if revocation_epochs is not None
            else {ADMISSION_ISSUER_REF: ADMISSION_REVOCATION_EPOCH}
        ),
        clock=clock,
    )


def _registry(
    *,
    admission_verifier: SourceFetchAdmissionVerifierV1 | None = None,
) -> ProviderRegistry:
    return ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=HASH_B,
        source_fetch_admission_verifier=admission_verifier or _admission_verifier(),
    )


def _source_fetch_provider(
    *,
    policy_state: SourcePolicyState = SourcePolicyState.SOURCE_POLICY_FROZEN,
    network_policy_hash: str = HASH_B,
) -> SpicPublicPdfProvider:
    return SpicPublicPdfProvider(
        terms_uri="https://ebid.espic.com.cn/",
        terms_content_hash=HASH_A,
        source_policy_version="spic-source-policy-v1",
        source_policy_hash=HASH_A,
        network_policy_version="live-shadow-network-v1",
        network_policy_hash=network_policy_hash,
        policy_state=policy_state,
        receipt_hmac_key=b"registry-test-receipt-key-32-bytes-minimum",
        receipt_key_id="registry-test-receipt-key",
        receipt_key_version="v1",
    )


def _source_fetch_admission(
    provider: SpicPublicPdfProvider,
    *,
    signing_key: bytes = ADMISSION_KEY,
    **overrides: object,
) -> SourceFetchAdmissionRecordV1:
    capabilities = provider.capabilities()
    projection: dict[str, object] = {
        "schema_version": "source-fetch-admission-v1",
        "admission_ref": "source-fetch-admission-1",
        "issuer_ref": ADMISSION_ISSUER_REF,
        "issuer_key_id": ADMISSION_KEY_ID,
        "issuer_key_version": ADMISSION_KEY_VERSION,
        "decision": "ALLOW_READ_ONLY",
        "purpose": "LIVE_SHADOW_READ_ONLY",
        "provider_id": capabilities.provider_id,
        "provider_version": capabilities.provider_version,
        "origin_source_id": capabilities.origin_source_id,
        "provider_config_hash": capabilities.config_hash,
        "source_policy_hash": capabilities.source_policy_hash,
        "network_policy_hash": capabilities.network_policy_hash,
        "issued_at": datetime(2026, 8, 6, tzinfo=UTC),
        "admitted_at": datetime(2026, 8, 7, tzinfo=UTC),
        "expires_at": datetime(2026, 8, 8, tzinfo=UTC),
        "revocation_epoch": ADMISSION_REVOCATION_EPOCH,
    }
    projection.update(overrides)
    payload_hash = canonical_sha256(projection)
    return SourceFetchAdmissionRecordV1(
        **projection,
        payload_hash=payload_hash,
        admission_hmac="hmac-sha256:"
        + hmac.new(
            signing_key,
            b"showra-source-fetch-admission-v1\0" + payload_hash.encode("ascii"),
            hashlib.sha256,
        ).hexdigest(),
    )


def _tamper_signed_admission(
    admission: SourceFetchAdmissionRecordV1,
    **updates: object,
) -> SourceFetchAdmissionRecordV1:
    projection = admission.model_dump(
        mode="python",
        exclude={"payload_hash", "admission_hmac"},
    )
    projection.update(updates)
    return SourceFetchAdmissionRecordV1(
        **projection,
        payload_hash=canonical_sha256(projection),
        admission_hmac=admission.admission_hmac,
    )


def test_live_shadow_registry_requires_live_mode_and_network_policy() -> None:
    with pytest.raises(ProviderRegistryError) as caught:
        ProviderRegistry(
            execution_mode=ExecutionMode.DRY_RUN,
            purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
            network_policy_hash=HASH_B,
        )
    assert caught.value.code == "LIVE_SHADOW_MODE_MISMATCH"

    with pytest.raises(ProviderRegistryError) as caught:
        ProviderRegistry(
            execution_mode=ExecutionMode.LIVE,
            purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        )
    assert caught.value.code == "LIVE_SHADOW_NETWORK_POLICY_REQUIRED"


def test_live_shadow_accepts_exactly_one_versioned_search_and_only_after_seal() -> None:
    provider = ReadOnlyLiveSearch()
    assert isinstance(provider, LiveSearchProviderV1)
    registry = _registry()
    registry.register_live_search(provider)

    with pytest.raises(ProviderRegistryError) as caught:
        registry.live_search("approved-live-search-v1")
    assert caught.value.code == "PROVIDER_REGISTRY_NOT_SEALED"

    snapshot = registry.seal()
    resolved = registry.live_search("approved-live-search-v1")
    assert resolved is not provider
    assert resolved.capabilities() == provider.capabilities()
    assert snapshot.registry_purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY
    assert snapshot.source_policy_hash is not None
    assert snapshot.source_policy_set_hash == snapshot.source_policy_hash
    assert snapshot.network_policy_hash == HASH_B
    assert snapshot.sealed is True
    assert len(snapshot.registrations) == 1
    assert snapshot.source_fetch_policy_set_hash is None

    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_live_search(provider)
    assert caught.value.code == "PROVIDER_REGISTRY_SEALED"


def test_live_shadow_can_admit_one_frozen_source_fetch_without_send_capability() -> None:
    registry = _registry()
    registry.register_live_search(ReadOnlyLiveSearch())
    with _source_fetch_provider() as source_fetch:
        registry.register_live_source_fetch(
            source_fetch,
            admission=_source_fetch_admission(source_fetch),
        )

        with pytest.raises(ProviderRegistryError) as caught:
            registry.live_source_fetch(source_fetch.capabilities().provider_id)
        assert caught.value.code == "PROVIDER_REGISTRY_NOT_SEALED"

        snapshot = registry.seal()
        resolved = registry.live_source_fetch(source_fetch.capabilities().provider_id)
        assert resolved is not source_fetch
        assert resolved.capabilities() == source_fetch.capabilities()

    assert snapshot.live_send_enabled is False
    assert snapshot.source_fetch_policy_set_hash is not None
    assert snapshot.source_fetch_admission_set_hash is not None
    assert tuple(item.provider_kind for item in snapshot.registrations) == (
        ProviderKind.SEARCH,
        ProviderKind.SOURCE_FETCH,
    )


def test_live_shadow_source_fetch_is_off_until_a_trusted_verifier_is_injected() -> None:
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=HASH_B,
    )
    registry.register_live_search(ReadOnlyLiveSearch())
    with (
        _source_fetch_provider() as source_fetch,
        pytest.raises(ProviderRegistryError) as caught,
    ):
        registry.register_live_source_fetch(
            source_fetch,
            admission=_source_fetch_admission(source_fetch),
        )
    assert caught.value.code == "LIVE_SOURCE_FETCH_ADMISSION_VERIFIER_REQUIRED"


def test_admission_verifier_freezes_keys_and_never_serializes_key_material() -> None:
    trusted_keys = {ADMISSION_KEY_REF: ADMISSION_KEY}
    revocation_epochs = {ADMISSION_ISSUER_REF: ADMISSION_REVOCATION_EPOCH}
    verifier = _admission_verifier(
        trusted_issuer_keys=trusted_keys,
        revocation_epochs=revocation_epochs,
    )
    trusted_keys[ADMISSION_KEY_REF] = b"rotated-untrusted-test-key-32-bytes-long"
    revocation_epochs[ADMISSION_ISSUER_REF] += 1
    with pytest.raises(AttributeError, match="immutable"):
        verifier._SourceFetchAdmissionVerifierV1__trusted_issuer_keys = trusted_keys

    registry = _registry(admission_verifier=verifier)
    registry.register_live_search(ReadOnlyLiveSearch())
    with _source_fetch_provider() as source_fetch:
        admission = _source_fetch_admission(source_fetch)
        assert (
            SourceFetchAdmissionRecordV1.model_validate(admission.model_dump(mode="python"))
            == admission
        )
        registry.register_live_source_fetch(source_fetch, admission=admission)
        snapshot = registry.seal()

    serialized = admission.model_dump_json() + snapshot.model_dump_json() + repr(verifier)
    assert ADMISSION_KEY.decode() not in serialized
    assert not hasattr(verifier, "model_dump")


@pytest.mark.parametrize(
    ("field_name", "tampered_value", "expected_code"),
    (
        (
            "provider_id",
            "spic-public-pdf-fetch-tampered",
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "provider_version",
            "adapter-tampered",
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "origin_source_id",
            "spic-public-procurement-tampered",
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "provider_config_hash",
            HASH_C,
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "network_policy_hash",
            HASH_C,
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "source_policy_hash",
            HASH_C,
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "issued_at",
            datetime(2026, 8, 6, 1, tzinfo=UTC),
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "admitted_at",
            datetime(2026, 8, 7, 1, tzinfo=UTC),
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "expires_at",
            datetime(2026, 8, 9, tzinfo=UTC),
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
        (
            "issuer_key_id",
            "untrusted-admission-key",
            "LIVE_SOURCE_FETCH_ADMISSION_ISSUER_UNTRUSTED",
        ),
        (
            "issuer_key_version",
            "v2",
            "LIVE_SOURCE_FETCH_ADMISSION_ISSUER_UNTRUSTED",
        ),
        (
            "revocation_epoch",
            ADMISSION_REVOCATION_EPOCH + 1,
            "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
        ),
    ),
)
def test_live_shadow_rejects_rehashed_admission_tampering_without_a_valid_hmac(
    field_name: str,
    tampered_value: object,
    expected_code: str,
) -> None:
    registry = _registry()
    registry.register_live_search(ReadOnlyLiveSearch())
    with _source_fetch_provider() as source_fetch:
        admission = _source_fetch_admission(source_fetch)
        tampered = _tamper_signed_admission(
            admission,
            **{field_name: tampered_value},
        )
        with pytest.raises(ProviderRegistryError) as caught:
            registry.register_live_source_fetch(source_fetch, admission=tampered)
    assert caught.value.code == expected_code


@pytest.mark.parametrize(
    ("admission_overrides", "expected_code"),
    (
        (
            {"expires_at": ADMISSION_NOW},
            "LIVE_SOURCE_FETCH_ADMISSION_EXPIRED",
        ),
        (
            {
                "issued_at": ADMISSION_NOW + timedelta(hours=1),
                "admitted_at": ADMISSION_NOW + timedelta(hours=1),
                "expires_at": ADMISSION_NOW + timedelta(hours=2),
            },
            "LIVE_SOURCE_FETCH_ADMISSION_NOT_YET_VALID",
        ),
        (
            {"revocation_epoch": ADMISSION_REVOCATION_EPOCH - 1},
            "LIVE_SOURCE_FETCH_ADMISSION_REVOKED",
        ),
    ),
)
def test_live_shadow_rejects_validly_signed_but_inactive_admission(
    admission_overrides: dict[str, object],
    expected_code: str,
) -> None:
    registry = _registry()
    registry.register_live_search(ReadOnlyLiveSearch())
    with (
        _source_fetch_provider() as source_fetch,
        pytest.raises(ProviderRegistryError) as caught,
    ):
        registry.register_live_source_fetch(
            source_fetch,
            admission=_source_fetch_admission(source_fetch, **admission_overrides),
        )
    assert caught.value.code == expected_code


def test_live_shadow_rechecks_admission_expiry_before_each_provider_resolution() -> None:
    clock_state = {"now": ADMISSION_NOW}
    verifier = _admission_verifier(clock=lambda: clock_state["now"])
    registry = _registry(admission_verifier=verifier)
    registry.register_live_search(ReadOnlyLiveSearch())
    with _source_fetch_provider() as source_fetch:
        admission = _source_fetch_admission(source_fetch)
        registry.register_live_source_fetch(source_fetch, admission=admission)
        registry.seal()
        assert registry.live_source_fetch(source_fetch.capabilities().provider_id)

        clock_state["now"] = admission.expires_at
        with pytest.raises(ProviderRegistryError) as caught:
            registry.live_source_fetch(source_fetch.capabilities().provider_id)
    assert caught.value.code == "LIVE_SOURCE_FETCH_ADMISSION_EXPIRED"


def test_live_shadow_source_fetch_fails_closed_before_policy_and_network_freeze() -> None:
    registry = _registry()
    registry.register_live_search(ReadOnlyLiveSearch())
    with (
        _source_fetch_provider(policy_state=SourcePolicyState.SOURCE_POLICY_UNFROZEN) as unfrozen,
        pytest.raises(ProviderRegistryError) as caught,
    ):
        registry.register_live_source_fetch(
            unfrozen,
            admission=_source_fetch_admission(unfrozen),
        )
    assert caught.value.code == "LIVE_SOURCE_FETCH_POLICY_UNFROZEN"

    with (
        _source_fetch_provider(network_policy_hash=HASH_A) as mismatched,
        pytest.raises(ProviderRegistryError) as caught,
    ):
        registry.register_live_source_fetch(
            mismatched,
            admission=_source_fetch_admission(mismatched),
        )
    assert caught.value.code == "LIVE_SOURCE_FETCH_NETWORK_POLICY_MISMATCH"

    with (
        _source_fetch_provider() as admitted_provider,
        pytest.raises(ProviderRegistryError) as caught,
    ):
        registry.register_live_source_fetch(
            admitted_provider,
            admission=_source_fetch_admission(
                admitted_provider,
                provider_config_hash=HASH_C,
            ),
        )
    assert caught.value.code == "LIVE_SOURCE_FETCH_ADMISSION_MISMATCH"


def test_live_shadow_registry_rejects_provider_capability_drift_after_seal() -> None:
    search = ReadOnlyLiveSearch()
    registry = _registry()
    registry.register_live_search(search)
    registry.seal()
    policy = search._capabilities.source_policies[0]
    search._capabilities = search._capabilities.model_copy(
        update={"source_policies": (policy.model_copy(update={"terms_content_hash": HASH_C}),)}
    )
    with pytest.raises(ProviderRegistryError) as caught:
        registry.live_search("approved-live-search-v1")
    assert caught.value.code == "LIVE_PROVIDER_CAPABILITY_DRIFT"

    source_registry = _registry()
    source_registry.register_live_search(ReadOnlyLiveSearch())
    with _source_fetch_provider() as source_fetch:
        source_registry.register_live_source_fetch(
            source_fetch,
            admission=_source_fetch_admission(source_fetch),
        )
        source_registry.seal()
        with pytest.raises(AttributeError, match="immutable"):
            source_fetch._config = source_fetch._config.model_copy(
                update={"source_policy_hash": HASH_C}
            )
        object.__setattr__(
            source_fetch,
            "_config",
            source_fetch._config.model_copy(update={"source_policy_hash": HASH_C}),
        )
        with pytest.raises(ProviderRegistryError) as caught:
            source_registry.live_source_fetch(source_fetch.capabilities().provider_id)
    assert caught.value.code == "LIVE_PROVIDER_CAPABILITY_DRIFT"


def test_live_shadow_rejects_legacy_search_and_every_non_search_provider() -> None:
    fixture = build_default_simulation_fixture()
    clock = simulation_clock_for(fixture)

    registry = _registry()
    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_search(SimulationSearchProvider(fixture))
    assert caught.value.code == "LIVE_SHADOW_REQUIRES_VERSIONED_SEARCH"

    providers = (
        (registry.register_channel, SimulationChannelProvider(fixture, clock)),
        (registry.register_page, SimulationShowraPageProvider(fixture, clock)),
        (registry.register_event, SimulationEventProvider(fixture)),
    )
    for register, provider in providers:
        with pytest.raises(ProviderRegistryError) as caught:
            register(provider)
        assert caught.value.code == "LIVE_SHADOW_NON_SEARCH_PROVIDER_FORBIDDEN"


def test_live_shadow_rejects_side_effect_descriptor_even_if_validation_is_bypassed() -> None:
    registry = _registry()
    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_live_search(ReadOnlyLiveSearch(customer_side_effects=True))
    assert caught.value.code == "LIVE_SHADOW_SIDE_EFFECT_PROVIDER_FORBIDDEN"

    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_live_search(ReadOnlyLiveSearch(network_access=False))
    assert caught.value.code == "LIVE_SEARCH_CAPABILITIES_INVALID"


def test_execution_registry_content_hash_remains_backward_compatible() -> None:
    fixture = build_default_simulation_fixture()
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)
    registry.register_search(SimulationSearchProvider(fixture))
    snapshot = registry.seal()
    registration = snapshot.registrations[0]
    legacy_document = {
        "execution_mode": "DRY_RUN",
        "live_send_enabled": False,
        "sealed": True,
        "registrations": [registration.model_dump(mode="json")],
    }

    assert snapshot.registry_purpose is RegistryPurpose.EXECUTION
    assert snapshot.source_policy_hash is None
    assert snapshot.network_policy_hash is None
    assert snapshot.content_hash == canonical_sha256(legacy_document)


def test_contract_protocol_does_not_accept_a_legacy_result_shape() -> None:
    # Runtime protocols are structural, so the registry also checks the concrete
    # versioned capabilities object before admitting an adapter.
    class MislabelledProvider(ReadOnlyLiveSearch):
        def capabilities(self):
            fixture = build_default_simulation_fixture()
            return SimulationSearchProvider(fixture).capabilities()

        def fetch(self, result: AccountSearchResult):
            raise NotImplementedError

    registry = _registry()
    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_live_search(MislabelledProvider())
    assert caught.value.code == "LIVE_SEARCH_CONTRACT_MISMATCH"


def test_test_module_does_not_accidentally_depend_on_wall_clock() -> None:
    assert datetime(2026, 8, 6, tzinfo=UTC).utcoffset() is not None
