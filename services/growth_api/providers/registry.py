"""Fail-closed, execution-mode-bound Provider registry."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    model_validator,
)

from .contracts import (
    ChannelCapabilities,
    ChannelProvider,
    ContentHash,
    DeliveryCapability,
    EventProvider,
    ExecutionMode,
    Identifier,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderKind,
    SearchProvider,
    ShowraPageProvider,
    StrictProviderDTO,
    canonical_sha256,
)
from .live_account_discovery_contracts import (
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryProviderV1,
    LiveAccountDiscoveryProviderV2,
    LiveAccountDiscoveryResultPageV1,
    LiveAccountDiscoveryResultPageV2,
)
from .live_search_contracts import (
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchProviderV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceDocumentV1,
)
from .live_source_fetch_contracts import (
    LiveSourceFetchProviderV1,
    LiveSourceFetchProviderV2,
    SourceFetchProviderConfigV1,
    SourceFetchProviderConfigV2,
    SourceFetchRequestV1,
    SourceFetchRequestV2,
    SourceFetchSnapshotV1,
    SourceFetchSnapshotV2,
    SourcePolicyState,
)
from .pii_safety import contains_personal_data_in_identifier


class ProviderRegistryError(RuntimeError):
    """A provider was rejected before it could become callable."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class RegistryPurpose(StrEnum):
    EXECUTION = "EXECUTION"
    LIVE_SHADOW_READ_ONLY = "LIVE_SHADOW_READ_ONLY"


class ProviderRegistrationRecord(StrictProviderDTO):
    provider_id: Identifier
    provider_version: Identifier
    provider_kind: ProviderKind
    capabilities_hash: ContentHash


AdmissionHmac = Annotated[
    StrictStr,
    Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$"),
]
SourceFetchAdmissionIssuerKeyRef = tuple[str, str, str]
_SOURCE_FETCH_ADMISSION_HMAC_DOMAIN = b"showra-source-fetch-admission-v1\0"


class SourceFetchAdmissionRecordV1(StrictProviderDTO):
    """Signed control-plane decision bound to one exact source-fetch config."""

    schema_version: Literal["source-fetch-admission-v1"] = "source-fetch-admission-v1"
    admission_ref: Identifier
    issuer_ref: Identifier
    issuer_key_id: Identifier
    issuer_key_version: Identifier
    decision: Literal["ALLOW_READ_ONLY"] = "ALLOW_READ_ONLY"
    purpose: Literal["LIVE_SHADOW_READ_ONLY"] = "LIVE_SHADOW_READ_ONLY"
    provider_id: Identifier
    provider_version: Identifier
    origin_source_id: Identifier
    provider_config_hash: ContentHash
    source_policy_hash: ContentHash
    network_policy_hash: ContentHash
    issued_at: AwareDatetime
    admitted_at: AwareDatetime
    expires_at: AwareDatetime
    revocation_epoch: StrictInt = Field(ge=0)
    payload_hash: ContentHash
    admission_hmac: AdmissionHmac

    @model_validator(mode="before")
    @classmethod
    def identifiers_have_no_personal_data(cls, value: object) -> object:
        if isinstance(value, dict):
            for field_name in (
                "admission_ref",
                "issuer_ref",
                "issuer_key_id",
                "issuer_key_version",
                "provider_id",
                "provider_version",
                "origin_source_id",
            ):
                candidate = value.get(field_name)
                if isinstance(candidate, str) and contains_personal_data_in_identifier(candidate):
                    raise ValueError("source-fetch admission cannot contain personal data")
        return value

    @model_validator(mode="after")
    def signed_payload_is_consistent(self) -> SourceFetchAdmissionRecordV1:
        if self.issued_at > self.admitted_at:
            raise ValueError("source-fetch admission cannot be effective before issuance")
        if self.admitted_at >= self.expires_at:
            raise ValueError("source-fetch admission expiry must be after admission")
        projection = self.model_dump(
            mode="json",
            exclude={"payload_hash", "admission_hmac"},
        )
        if self.payload_hash != canonical_sha256(projection):
            raise ValueError("source-fetch admission payload hash does not match decision")
        return self


class SourceFetchAdmissionVerifierV1:
    """Frozen HMAC trust root kept outside serializable provider DTOs.

    Keys are copied into immutable private storage.  The admission record and
    registry snapshot contain only key identifiers and signatures, never key
    material.  Revocation epochs are exact, deliberately making a verifier
    configuration update fail closed for every admission issued under an older
    or unexpectedly newer epoch.

    This symmetric HMAC is an integrity boundary only while the verifier stays
    in the trusted Ledger/control plane.  A process that can verify also holds
    the signing secret and can forge admissions, so this is not a defence
    against a compromised egress-capable Network worker.  Before runtime
    enablement, Network must receive only a single-attempt capability signed by
    Ledger/control plane, or verification must move to an asymmetric public-key
    scheme whose private key is never present in Network.
    """

    __slots__ = (
        "__clock",
        "__revocation_epochs",
        "__trusted_issuer_keys",
    )

    def __init__(
        self,
        *,
        trusted_issuer_keys: Mapping[SourceFetchAdmissionIssuerKeyRef, bytes],
        revocation_epochs: Mapping[str, int],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not trusted_issuer_keys:
            raise ValueError("at least one trusted source-fetch admission issuer key is required")
        if clock is not None and not callable(clock):
            raise TypeError("source-fetch admission verifier clock must be callable")

        copied_keys: dict[SourceFetchAdmissionIssuerKeyRef, bytes] = {}
        issuer_refs: set[str] = set()
        for raw_key_ref, raw_secret in trusted_issuer_keys.items():
            if not isinstance(raw_key_ref, tuple) or len(raw_key_ref) != 3:
                raise TypeError(
                    "trusted issuer key references must be "
                    "(issuer_ref, issuer_key_id, issuer_key_version) tuples"
                )
            if any(not isinstance(item, str) or not item for item in raw_key_ref):
                raise TypeError("trusted issuer key reference components must be non-empty strings")
            if any(contains_personal_data_in_identifier(item) for item in raw_key_ref):
                raise ValueError("trusted issuer key references cannot contain personal data")
            if type(raw_secret) is not bytes or len(raw_secret) < 32:
                raise ValueError("trusted issuer HMAC keys must be at least 32 immutable bytes")
            key_ref = (raw_key_ref[0], raw_key_ref[1], raw_key_ref[2])
            copied_keys[key_ref] = bytes(raw_secret)
            issuer_refs.add(raw_key_ref[0])

        copied_epochs: dict[str, int] = {}
        for issuer_ref, epoch in revocation_epochs.items():
            if not isinstance(issuer_ref, str) or not issuer_ref:
                raise TypeError("revocation epoch issuer references must be non-empty strings")
            if type(epoch) is not int or epoch < 0:
                raise ValueError("revocation epochs must be non-negative strict integers")
            copied_epochs[issuer_ref] = epoch
        if issuer_refs != set(copied_epochs):
            raise ValueError("every trusted issuer must have exactly one revocation epoch")

        object.__setattr__(
            self,
            "_SourceFetchAdmissionVerifierV1__trusted_issuer_keys",
            MappingProxyType(copied_keys),
        )
        object.__setattr__(
            self,
            "_SourceFetchAdmissionVerifierV1__revocation_epochs",
            MappingProxyType(copied_epochs),
        )
        object.__setattr__(self, "_SourceFetchAdmissionVerifierV1__clock", clock or _utc_now)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(trusted_issuer_key_count={len(self.__trusted_issuer_keys)})"

    def verify(self, admission: SourceFetchAdmissionRecordV1) -> SourceFetchAdmissionRecordV1:
        try:
            validated = SourceFetchAdmissionRecordV1.model_validate(
                admission.model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_INVALID",
                "source-fetch admission failed its signed payload contract",
            ) from exc

        key_ref = (
            validated.issuer_ref,
            validated.issuer_key_id,
            validated.issuer_key_version,
        )
        secret = self.__trusted_issuer_keys.get(key_ref)
        if secret is None:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_ISSUER_UNTRUSTED",
                "source-fetch admission issuer key is not trusted",
            )
        expected_hmac = _source_fetch_admission_hmac(secret, validated.payload_hash)
        if not hmac.compare_digest(validated.admission_hmac, expected_hmac):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_SIGNATURE_INVALID",
                "source-fetch admission HMAC does not authenticate its payload",
            )

        if validated.revocation_epoch != self.__revocation_epochs[validated.issuer_ref]:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_REVOKED",
                "source-fetch admission revocation epoch is no longer trusted",
            )

        now = self.__clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_CLOCK_INVALID",
                "source-fetch admission verifier requires an aware datetime clock",
            )
        now = now.astimezone(UTC)
        if now < validated.admitted_at:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_NOT_YET_VALID",
                "source-fetch admission is not effective yet",
            )
        if now >= validated.expires_at:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_EXPIRED",
                "source-fetch admission has expired",
            )
        return validated


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _source_fetch_admission_hmac(secret: bytes, payload_hash: str) -> str:
    digest = hmac.new(
        secret,
        _SOURCE_FETCH_ADMISSION_HMAC_DOMAIN + payload_hash.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"hmac-sha256:{digest}"


class ProviderRegistrySnapshot(StrictProviderDTO):
    execution_mode: ExecutionMode
    live_send_enabled: StrictBool
    registry_purpose: RegistryPurpose = RegistryPurpose.EXECUTION
    source_policy_set_hash: ContentHash | None = None
    source_fetch_policy_set_hash: ContentHash | None = None
    source_fetch_admission_set_hash: ContentHash | None = None
    network_policy_hash: ContentHash | None = None
    sealed: StrictBool
    registrations: tuple[ProviderRegistrationRecord, ...]
    content_hash: ContentHash

    @model_validator(mode="after")
    def unique_registration_slots(self) -> ProviderRegistrySnapshot:
        slots = tuple((item.provider_kind, item.provider_id) for item in self.registrations)
        if len(slots) != len(set(slots)):
            raise ValueError("registry registrations must be unique by kind and provider ID")
        if self.registry_purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            if self.execution_mode is not ExecutionMode.LIVE or self.live_send_enabled:
                raise ValueError("LIVE Shadow registry must be LIVE and send-disabled")
            if self.network_policy_hash is None:
                raise ValueError("LIVE Shadow registry requires a network policy hash")
            if self.sealed:
                search_count = sum(
                    item.provider_kind is ProviderKind.SEARCH for item in self.registrations
                )
                source_fetch_count = sum(
                    item.provider_kind is ProviderKind.SOURCE_FETCH for item in self.registrations
                )
                if (
                    search_count > 1
                    or source_fetch_count > 1
                    or search_count + source_fetch_count < 1
                ):
                    raise ValueError(
                        "sealed LIVE Shadow registry requires one read provider per kind"
                    )
                if (search_count == 1) != (self.source_policy_set_hash is not None):
                    raise ValueError("SEARCH registration and policy-set hash must appear together")
                if any(
                    item.provider_kind not in (ProviderKind.SEARCH, ProviderKind.SOURCE_FETCH)
                    for item in self.registrations
                ):
                    raise ValueError(
                        "LIVE Shadow registry can contain only SEARCH and SOURCE_FETCH"
                    )
                if (source_fetch_count == 1) != (self.source_fetch_policy_set_hash is not None):
                    raise ValueError(
                        "SOURCE_FETCH registration and policy-set hash must appear together"
                    )
                if (source_fetch_count == 1) != (self.source_fetch_admission_set_hash is not None):
                    raise ValueError(
                        "SOURCE_FETCH registration and control-plane admission must appear together"
                    )
        return self

    @property
    def source_policy_hash(self) -> str | None:
        """Deprecated compatibility alias; this hashes the complete policy set."""

        return self.source_policy_set_hash


ProviderInstance = (
    SearchProvider
    | LiveSearchProviderV1
    | LiveSourceFetchProviderV1
    | LiveSourceFetchProviderV2
    | ChannelProvider
    | ShowraPageProvider
    | EventProvider
)
RegistryCapabilities = (
    ProviderCapabilities
    | LiveSearchCapabilitiesV1
    | SourceFetchProviderConfigV1
    | SourceFetchProviderConfigV2
)


class _ProviderSlot:
    def __init__(self) -> None:
        self.providers: dict[str, ProviderInstance] = {}
        self.capabilities: dict[str, RegistryCapabilities] = {}


class _PinnedLiveSearchProvider:
    """Call gate that rejects post-seal capability drift on every operation."""

    def __init__(
        self,
        provider: LiveSearchProviderV1,
        capabilities: LiveSearchCapabilitiesV1,
        discovery_capabilities_v2: LiveAccountDiscoveryCapabilitiesV2 | None = None,
    ) -> None:
        self._provider = provider
        self._capabilities = capabilities
        self._capabilities_hash = canonical_sha256(capabilities)
        self._discovery_capabilities_v2 = discovery_capabilities_v2
        self._discovery_capabilities_hash_v2 = (
            canonical_sha256(discovery_capabilities_v2)
            if discovery_capabilities_v2 is not None
            else None
        )

    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._capabilities

    def account_discovery_capabilities_v2(self) -> LiveAccountDiscoveryCapabilitiesV2:
        capabilities = self._discovery_capabilities_v2
        if capabilities is None:
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_PROVIDER_UNSUPPORTED",
                "pinned LIVE provider does not implement account discovery V2",
            )
        return capabilities

    def search(self, request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1:
        self.assert_pinned()
        try:
            validated_request = LiveSearchExecutionRequestV1.model_validate(
                request.model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_SEARCH_EXECUTION_REQUEST_INVALID",
                "LIVE Search request failed the pinned registry boundary",
            ) from exc
        if validated_request.provider_capabilities_hash != self._capabilities_hash:
            raise ProviderRegistryError(
                "LIVE_SEARCH_PROVIDER_BINDING_MISMATCH",
                "LIVE Search request does not match the pinned capabilities",
            )
        result = self._provider.search(validated_request)
        self.assert_pinned()
        if (
            result.query_id != validated_request.query.query_id
            or result.search_attempt_ref != validated_request.search_attempt_ref
            or result.provider_binding_ref != validated_request.provider_binding_ref
            or result.request_nonce != validated_request.request_nonce
            or result.provider_capabilities_hash != self._capabilities_hash
            or result.query_hash != validated_request.query_hash
            or not self._provider.verify_search_receipt(result)
        ):
            raise ProviderRegistryError(
                "LIVE_SEARCH_RECEIPT_INVALID",
                "LIVE Search result failed exact attempt/provider verification",
            )
        return result

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        self.assert_pinned()
        return (
            page.provider_capabilities_hash == self._capabilities_hash
            and self._provider.verify_search_receipt(page)
        )

    def verify_account_discovery_receipt(
        self,
        page: LiveAccountDiscoveryResultPageV1,
    ) -> bool:
        self.assert_pinned()
        if not isinstance(self._provider, LiveAccountDiscoveryProviderV1):
            return False
        return (
            page.provider_capabilities_hash == self._capabilities_hash
            and self._provider.verify_account_discovery_receipt(page)
        )

    def discover_accounts(
        self,
        request: LiveAccountDiscoveryExecutionRequestV1,
    ) -> LiveAccountDiscoveryResultPageV1:
        """Pinned account-discovery call gate, mirroring ``search``.

        Only providers that implement the discovery protocol are callable;
        buyer-evidence-only providers fail closed.  The discovery result must
        pin to the exact attempt, binding, nonce, capabilities and query, and
        must pass the provider's own discovery receipt verification.
        """

        self.assert_pinned()
        try:
            validated_request = LiveAccountDiscoveryExecutionRequestV1.model_validate(
                request.model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_REQUEST_INVALID",
                "LIVE account discovery request failed the pinned registry boundary",
            ) from exc
        if validated_request.provider_capabilities_hash != self._capabilities_hash:
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_PROVIDER_BINDING_MISMATCH",
                "LIVE account discovery request does not match the pinned capabilities",
            )
        if not isinstance(self._provider, LiveAccountDiscoveryProviderV1):
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_PROVIDER_UNSUPPORTED",
                "pinned LIVE provider does not implement account discovery",
            )
        result = self._provider.discover_accounts(validated_request)
        self.assert_pinned()
        if (
            result.query_id != validated_request.query.query_id
            or result.search_attempt_ref != validated_request.search_attempt_ref
            or result.provider_binding_ref != validated_request.provider_binding_ref
            or result.request_nonce != validated_request.request_nonce
            or result.provider_capabilities_hash != self._capabilities_hash
            or result.query_hash != validated_request.query_hash
            or not self._provider.verify_account_discovery_receipt(result)
        ):
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_RECEIPT_INVALID",
                "LIVE account discovery result failed exact attempt/provider verification",
            )
        return result

    def discover_accounts_v2(
        self,
        request: LiveAccountDiscoveryExecutionRequestV2,
    ) -> LiveAccountDiscoveryResultPageV2:
        """Pinned V2 call gate for one exact Agent-owned query variant."""

        self.assert_discovery_v2_pinned()
        capabilities_hash = self._discovery_capabilities_hash_v2
        if capabilities_hash is None or not isinstance(
            self._provider,
            LiveAccountDiscoveryProviderV2,
        ):
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_PROVIDER_UNSUPPORTED",
                "pinned LIVE provider does not implement account discovery V2",
            )
        try:
            validated_request = LiveAccountDiscoveryExecutionRequestV2.model_validate(
                request.model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_REQUEST_INVALID",
                "LIVE account discovery V2 request failed the pinned registry boundary",
            ) from exc
        if validated_request.provider_capabilities_hash != capabilities_hash:
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_PROVIDER_BINDING_MISMATCH",
                "LIVE account discovery V2 request does not match pinned capabilities",
            )
        result = self._provider.discover_accounts_v2(validated_request)
        self.assert_discovery_v2_pinned()
        query = validated_request.query
        if (
            result.query_id != query.query_id
            or result.query_plan_ref != query.query_plan_ref
            or result.query_plan_hash != query.query_plan_hash
            or result.query_plan_artifact_ref != query.query_plan_artifact_ref
            or result.query_plan_artifact_hash != query.query_plan_artifact_hash
            or result.variant_id != query.variant_id
            or result.search_attempt_ref != validated_request.search_attempt_ref
            or result.provider_binding_ref != validated_request.provider_binding_ref
            or result.request_nonce != validated_request.request_nonce
            or result.provider_capabilities_hash != capabilities_hash
            or result.query_hash != validated_request.query_hash
            or not self._provider.verify_account_discovery_receipt_v2(result)
        ):
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_RECEIPT_INVALID",
                "LIVE account discovery V2 result failed exact lineage verification",
            )
        return result

    def verify_account_discovery_receipt_v2(
        self,
        page: LiveAccountDiscoveryResultPageV2,
    ) -> bool:
        self.assert_discovery_v2_pinned()
        capabilities_hash = self._discovery_capabilities_hash_v2
        if capabilities_hash is None or not isinstance(
            self._provider,
            LiveAccountDiscoveryProviderV2,
        ):
            return False
        return (
            page.provider_capabilities_hash == capabilities_hash
            and self._provider.verify_account_discovery_receipt_v2(page)
        )

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        self.assert_pinned()
        result = self._provider.fetch(source)
        self.assert_pinned()
        return result

    def assert_pinned(self) -> None:
        try:
            current = LiveSearchCapabilitiesV1.model_validate(
                self._provider.capabilities().model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_PROVIDER_CAPABILITY_DRIFT",
                "LIVE Search capabilities are no longer valid",
            ) from exc
        if canonical_sha256(current) != self._capabilities_hash:
            raise ProviderRegistryError(
                "LIVE_PROVIDER_CAPABILITY_DRIFT",
                "LIVE Search capabilities changed after registry admission",
            )

    def assert_discovery_v2_pinned(self) -> None:
        """Pin V2 independently so legacy V1 replay does not acquire new semantics."""

        self.assert_pinned()
        if self._discovery_capabilities_v2 is None or not isinstance(
            self._provider,
            LiveAccountDiscoveryProviderV2,
        ):
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_CAPABILITY_DRIFT",
                "LIVE provider lost its account discovery V2 protocol",
            )
        try:
            current_discovery = LiveAccountDiscoveryCapabilitiesV2.model_validate(
                self._provider.account_discovery_capabilities_v2().model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_CAPABILITY_DRIFT",
                "account discovery V2 capabilities are no longer valid",
            ) from exc
        if canonical_sha256(current_discovery) != self._discovery_capabilities_hash_v2:
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_CAPABILITY_DRIFT",
                "account discovery V2 capabilities changed after registry admission",
            )


class _PinnedLiveSourceFetchProvider:
    """Source-fetch call gate pinned to one admitted config and receipt verifier."""

    def __init__(
        self,
        provider: LiveSourceFetchProviderV1,
        capabilities: SourceFetchProviderConfigV1,
    ) -> None:
        self._provider = provider
        self._capabilities = capabilities
        self._capabilities_hash = canonical_sha256(capabilities)

    def capabilities(self) -> SourceFetchProviderConfigV1:
        return self._capabilities

    def fetch(self, request: SourceFetchRequestV1) -> SourceFetchSnapshotV1:
        self.assert_pinned()
        try:
            validated_request = SourceFetchRequestV1.model_validate_json(request.model_dump_json())
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_REQUEST_INVALID",
                "source-fetch request failed the pinned registry boundary",
            ) from exc
        result = self._provider.fetch(validated_request)
        self.assert_pinned()
        if (
            result.provider_config_hash != self._capabilities.config_hash
            or result.request_id != validated_request.request_id
            or result.fetch_attempt_ref != validated_request.fetch_attempt_ref
            or result.provider_binding_ref != validated_request.provider_binding_ref
            or result.discovery_source_id != validated_request.discovery_source_id
            or result.origin_source_id != validated_request.origin_source_id
            or result.source_ref != validated_request.source_ref
            or result.source_ref_document_hash != validated_request.source_ref_document_hash
            or result.source_uri != validated_request.source_uri
            or not self._provider.verify_receipt(result)
        ):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_RECEIPT_INVALID",
                "source-fetch result failed exact provider-binding verification",
            )
        return result

    def verify_receipt(self, snapshot: SourceFetchSnapshotV1) -> bool:
        self.assert_pinned()
        return (
            snapshot.provider_config_hash == self._capabilities.config_hash
            and self._provider.verify_receipt(snapshot)
        )

    def assert_pinned(self) -> None:
        try:
            current = SourceFetchProviderConfigV1.model_validate(
                self._provider.capabilities().model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_PROVIDER_CAPABILITY_DRIFT",
                "LIVE SourceFetch capabilities are no longer valid",
            ) from exc
        if canonical_sha256(current) != self._capabilities_hash:
            raise ProviderRegistryError(
                "LIVE_PROVIDER_CAPABILITY_DRIFT",
                "LIVE SourceFetch capabilities changed after registry admission",
            )


class _PinnedLiveSourceFetchProviderV2:
    """V2 transport gate pinned to one admitted config and signed receipt key."""

    def __init__(
        self,
        provider: LiveSourceFetchProviderV2,
        capabilities: SourceFetchProviderConfigV2,
    ) -> None:
        self._provider = provider
        self._capabilities = capabilities
        self._capabilities_hash = canonical_sha256(capabilities)

    def capabilities(self) -> SourceFetchProviderConfigV2:
        return self._capabilities

    def fetch(self, request: SourceFetchRequestV2) -> SourceFetchSnapshotV2:
        self.assert_pinned()
        try:
            validated_request = SourceFetchRequestV2.model_validate_json(request.model_dump_json())
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_V2_REQUEST_INVALID",
                "source-fetch V2 request failed the pinned registry boundary",
            ) from exc
        result = self._provider.fetch(validated_request)
        self.assert_pinned()
        if (
            not isinstance(result, SourceFetchSnapshotV2)
            or result.provider_config_hash != self._capabilities.config_hash
            or result.request_id != validated_request.request_id
            or result.fetch_attempt_ref != validated_request.fetch_attempt_ref
            or result.provider_binding_ref != validated_request.provider_binding_ref
            or result.discovery_source_id != validated_request.discovery_source_id
            or result.origin_source_id != validated_request.origin_source_id
            or result.source_ref != validated_request.source_ref
            or result.source_ref_document_hash != validated_request.source_ref_document_hash
            or result.source_uri != validated_request.source_uri
            or not self._provider.verify_receipt(result)
        ):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_V2_RECEIPT_INVALID",
                "source-fetch V2 result failed exact provider-binding verification",
            )
        return result

    def verify_receipt(self, snapshot: SourceFetchSnapshotV2) -> bool:
        self.assert_pinned()
        return (
            isinstance(snapshot, SourceFetchSnapshotV2)
            and snapshot.provider_config_hash == self._capabilities.config_hash
            and self._provider.verify_receipt(snapshot)
        )

    def assert_pinned(self) -> None:
        try:
            current = SourceFetchProviderConfigV2.model_validate(
                self._provider.capabilities().model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_PROVIDER_CAPABILITY_DRIFT",
                "LIVE SourceFetch V2 capabilities are no longer valid",
            ) from exc
        if canonical_sha256(current) != self._capabilities_hash:
            raise ProviderRegistryError(
                "LIVE_PROVIDER_CAPABILITY_DRIFT",
                "LIVE SourceFetch V2 capabilities changed after registry admission",
            )


class ProviderRegistry:
    """Registry that treats mode and side-effect capability as admission fences.

    A DRY_RUN registry accepts only no-network simulation providers.  A LIVE
    registry is shadow-only by default; registering a channel with LIVE_SEND
    requires constructing the registry with ``live_send_enabled=True`` after a
    higher-level admission decision.
    """

    def __init__(
        self,
        *,
        execution_mode: ExecutionMode,
        live_send_enabled: bool = False,
        purpose: RegistryPurpose = RegistryPurpose.EXECUTION,
        network_policy_hash: str | None = None,
        source_fetch_admission_verifier: SourceFetchAdmissionVerifierV1 | None = None,
    ) -> None:
        if live_send_enabled and execution_mode is not ExecutionMode.LIVE:
            raise ProviderRegistryError(
                "LIVE_SEND_MODE_MISMATCH",
                "live_send_enabled is valid only for a LIVE registry",
            )
        if (
            source_fetch_admission_verifier is not None
            and type(source_fetch_admission_verifier) is not SourceFetchAdmissionVerifierV1
        ):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_VERIFIER_INVALID",
                "source-fetch admission verifier must be the frozen built-in verifier",
            )
        if purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            if execution_mode is not ExecutionMode.LIVE:
                raise ProviderRegistryError(
                    "LIVE_SHADOW_MODE_MISMATCH",
                    "LIVE_SHADOW_READ_ONLY requires a LIVE registry",
                )
            if live_send_enabled:
                raise ProviderRegistryError(
                    "LIVE_SHADOW_SEND_FORBIDDEN",
                    "LIVE Shadow can never enable customer-side sending",
                )
            if network_policy_hash is None:
                raise ProviderRegistryError(
                    "LIVE_SHADOW_NETWORK_POLICY_REQUIRED",
                    "LIVE Shadow requires a frozen network policy hash",
                )
        self.execution_mode = execution_mode
        self.live_send_enabled = live_send_enabled
        self.purpose = purpose
        self.network_policy_hash = network_policy_hash
        self._source_fetch_admission_verifier = source_fetch_admission_verifier
        self._search = _ProviderSlot()
        self._source_fetch = _ProviderSlot()
        self._source_fetch_admissions: dict[str, SourceFetchAdmissionRecordV1] = {}
        self._channel = _ProviderSlot()
        self._page = _ProviderSlot()
        self._event = _ProviderSlot()
        self._sealed = False

    def register_search(self, provider: SearchProvider) -> None:
        if self.purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SHADOW_REQUIRES_VERSIONED_SEARCH",
                "use register_live_search with the observation-only LIVE contract",
            )
        if not isinstance(provider, SearchProvider):
            self._wrong_protocol(ProviderKind.SEARCH)
        capabilities = provider.capabilities()
        self._register(self._search, provider, capabilities, ProviderKind.SEARCH)

    def register_live_search(self, provider: LiveSearchProviderV1) -> None:
        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SEARCH_PURPOSE_MISMATCH",
                "versioned LIVE search is admitted only by a read-only Shadow registry",
            )
        if self._sealed:
            raise ProviderRegistryError(
                "PROVIDER_REGISTRY_SEALED",
                "provider registry is sealed",
            )
        if not isinstance(provider, LiveSearchProviderV1):
            self._wrong_protocol(ProviderKind.SEARCH)
        capabilities = provider.capabilities()
        if not isinstance(capabilities, LiveSearchCapabilitiesV1):
            raise ProviderRegistryError(
                "LIVE_SEARCH_CONTRACT_MISMATCH",
                "provider must return LiveSearchCapabilitiesV1",
            )
        if capabilities.descriptor.customer_side_effects:
            raise ProviderRegistryError(
                "LIVE_SHADOW_SIDE_EFFECT_PROVIDER_FORBIDDEN",
                "LIVE Shadow rejects every customer-side-effect provider",
            )
        try:
            capabilities = LiveSearchCapabilitiesV1.model_validate(
                capabilities.model_dump(mode="python")
            )
        except ValidationError as exc:
            raise ProviderRegistryError(
                "LIVE_SEARCH_CAPABILITIES_INVALID",
                "LIVE Search capabilities failed the frozen read-only contract",
            ) from exc
        if self._search.providers:
            raise ProviderRegistryError(
                "LIVE_SHADOW_SEARCH_PROVIDER_LIMIT",
                "LIVE Shadow admits exactly one Search provider",
            )
        discovery_capabilities_v2: LiveAccountDiscoveryCapabilitiesV2 | None = None
        if isinstance(provider, LiveAccountDiscoveryProviderV2):
            try:
                discovery_capabilities_v2 = LiveAccountDiscoveryCapabilitiesV2.model_validate(
                    provider.account_discovery_capabilities_v2().model_dump(mode="python")
                )
            except (AttributeError, ValidationError) as exc:
                raise ProviderRegistryError(
                    "LIVE_ACCOUNT_DISCOVERY_V2_CAPABILITIES_INVALID",
                    "account discovery V2 capabilities failed the frozen contract",
                ) from exc
            v1_policies_by_source = {
                policy.source_id: policy for policy in capabilities.source_policies
            }
            v2_policies_by_source = {
                policy.source_id: policy for policy in discovery_capabilities_v2.source_policies
            }
            policy_identity_exclusions = {"policy_version", "allowed_purposes"}
            source_policy_identity_matches = (
                v1_policies_by_source.keys() == v2_policies_by_source.keys()
                and all(
                    v1_policies_by_source[source_id].model_dump(
                        mode="json",
                        exclude=policy_identity_exclusions,
                    )
                    == v2_policies_by_source[source_id].model_dump(
                        mode="json",
                        exclude=policy_identity_exclusions,
                    )
                    for source_id in v1_policies_by_source
                )
            )
            if (
                discovery_capabilities_v2.descriptor != capabilities.descriptor
                or not source_policy_identity_matches
                or discovery_capabilities_v2.response_receipt_key_id
                != capabilities.response_receipt_key_id
                or discovery_capabilities_v2.response_receipt_key_version
                != capabilities.response_receipt_key_version
            ):
                raise ProviderRegistryError(
                    "LIVE_ACCOUNT_DISCOVERY_V2_CAPABILITIES_MISMATCH",
                    "account discovery V2 must share the registered provider/source/key identity",
                )
        self._register(
            self._search,
            _PinnedLiveSearchProvider(
                provider,
                capabilities,
                discovery_capabilities_v2,
            ),
            capabilities,
            ProviderKind.SEARCH,
        )

    def register_channel(self, provider: ChannelProvider) -> None:
        self._reject_non_search_in_shadow(ProviderKind.CHANNEL)
        if not isinstance(provider, ChannelProvider):
            self._wrong_protocol(ProviderKind.CHANNEL)
        capabilities = provider.capabilities()
        self._validate_channel_capability(capabilities)
        self._register(self._channel, provider, capabilities, ProviderKind.CHANNEL)

    def register_live_source_fetch(
        self,
        provider: LiveSourceFetchProviderV1,
        *,
        admission: SourceFetchAdmissionRecordV1,
    ) -> None:
        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_PURPOSE_MISMATCH",
                "versioned source fetch is admitted only by a read-only Shadow registry",
            )
        if self._sealed:
            raise ProviderRegistryError(
                "PROVIDER_REGISTRY_SEALED",
                "provider registry is sealed",
            )
        if not isinstance(provider, LiveSourceFetchProviderV1):
            self._wrong_protocol(ProviderKind.SOURCE_FETCH)
        try:
            capabilities = SourceFetchProviderConfigV1.model_validate(
                provider.capabilities().model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_CAPABILITIES_INVALID",
                "source-fetch capabilities failed the frozen read-only contract",
            ) from exc
        verifier = self._source_fetch_admission_verifier
        if verifier is None:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_VERIFIER_REQUIRED",
                "source fetch is disabled until an independent admission verifier is configured",
            )
        admission = verifier.verify(admission)
        if (
            admission.provider_id != capabilities.provider_id
            or admission.provider_version != capabilities.provider_version
            or admission.origin_source_id != capabilities.origin_source_id
            or admission.provider_config_hash != capabilities.config_hash
            or admission.source_policy_hash != capabilities.source_policy_hash
            or admission.network_policy_hash != capabilities.network_policy_hash
        ):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_MISMATCH",
                "control-plane admission does not match the exact source-fetch binding",
            )
        if capabilities.policy_state is not SourcePolicyState.SOURCE_POLICY_FROZEN:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_POLICY_UNFROZEN",
                "source fetch cannot enter a callable registry before policy freeze",
            )
        if capabilities.customer_side_effects:
            raise ProviderRegistryError(
                "LIVE_SHADOW_SIDE_EFFECT_PROVIDER_FORBIDDEN",
                "LIVE Shadow rejects every customer-side-effect provider",
            )
        if capabilities.network_policy_hash != self.network_policy_hash:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_NETWORK_POLICY_MISMATCH",
                "source fetch must bind to the registry network policy",
            )
        if self._source_fetch.providers:
            raise ProviderRegistryError(
                "LIVE_SHADOW_SOURCE_FETCH_PROVIDER_LIMIT",
                "LIVE Shadow admits at most one SourceFetch provider",
            )
        provider_id = capabilities.provider_id
        self._source_fetch.providers[provider_id] = _PinnedLiveSourceFetchProvider(
            provider,
            capabilities,
        )
        self._source_fetch.capabilities[provider_id] = capabilities
        self._source_fetch_admissions[provider_id] = admission

    def register_live_source_fetch_v2(
        self,
        provider: LiveSourceFetchProviderV2,
        *,
        admission: SourceFetchAdmissionRecordV1,
    ) -> None:
        """Admit the V2 official-document transport without widening V1 replay."""

        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_PURPOSE_MISMATCH",
                "versioned source fetch is admitted only by a read-only Shadow registry",
            )
        if self._sealed:
            raise ProviderRegistryError(
                "PROVIDER_REGISTRY_SEALED",
                "provider registry is sealed",
            )
        if not isinstance(provider, LiveSourceFetchProviderV2):
            self._wrong_protocol(ProviderKind.SOURCE_FETCH)
        try:
            capabilities = SourceFetchProviderConfigV2.model_validate(
                provider.capabilities().model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_V2_CAPABILITIES_INVALID",
                "source-fetch V2 capabilities failed the frozen read-only contract",
            ) from exc
        verifier = self._source_fetch_admission_verifier
        if verifier is None:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_VERIFIER_REQUIRED",
                "source fetch is disabled until an independent admission verifier is configured",
            )
        admission = verifier.verify(admission)
        if (
            admission.provider_id != capabilities.provider_id
            or admission.provider_version != capabilities.provider_version
            or admission.origin_source_id != capabilities.origin_source_id
            or admission.provider_config_hash != capabilities.config_hash
            or admission.source_policy_hash != capabilities.source_policy_hash
            or admission.network_policy_hash != capabilities.network_policy_hash
        ):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_MISMATCH",
                "control-plane admission does not match the exact source-fetch binding",
            )
        if capabilities.policy_state is not SourcePolicyState.SOURCE_POLICY_FROZEN:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_POLICY_UNFROZEN",
                "source fetch cannot enter a callable registry before policy freeze",
            )
        if capabilities.customer_side_effects:
            raise ProviderRegistryError(
                "LIVE_SHADOW_SIDE_EFFECT_PROVIDER_FORBIDDEN",
                "LIVE Shadow rejects every customer-side-effect provider",
            )
        if capabilities.network_policy_hash != self.network_policy_hash:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_NETWORK_POLICY_MISMATCH",
                "source fetch must bind to the registry network policy",
            )
        if self._source_fetch.providers:
            raise ProviderRegistryError(
                "LIVE_SHADOW_SOURCE_FETCH_PROVIDER_LIMIT",
                "LIVE Shadow admits at most one SourceFetch provider",
            )
        provider_id = capabilities.provider_id
        self._source_fetch.providers[provider_id] = _PinnedLiveSourceFetchProviderV2(
            provider,
            capabilities,
        )
        self._source_fetch.capabilities[provider_id] = capabilities
        self._source_fetch_admissions[provider_id] = admission

    def register_page(self, provider: ShowraPageProvider) -> None:
        self._reject_non_search_in_shadow(ProviderKind.SHOWRA_PAGE)
        if not isinstance(provider, ShowraPageProvider):
            self._wrong_protocol(ProviderKind.SHOWRA_PAGE)
        capabilities = provider.capabilities()
        if self.execution_mode is ExecutionMode.DRY_RUN and capabilities.supports_public_publish:
            raise ProviderRegistryError(
                "DRY_RUN_PUBLIC_PAGE_CAPABILITY",
                "DRY_RUN page providers cannot expose public publishing",
            )
        self._register(self._page, provider, capabilities, ProviderKind.SHOWRA_PAGE)

    def register_event(self, provider: EventProvider) -> None:
        self._reject_non_search_in_shadow(ProviderKind.EVENT)
        if not isinstance(provider, EventProvider):
            self._wrong_protocol(ProviderKind.EVENT)
        capabilities = provider.capabilities()
        self._register(self._event, provider, capabilities, ProviderKind.EVENT)

    def search(self, provider_id: str) -> SearchProvider:
        if self.purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SHADOW_REQUIRES_VERSIONED_SEARCH",
                "use live_search for a read-only Shadow provider",
            )
        return self._resolve(self._search, provider_id, ProviderKind.SEARCH)

    def live_search(self, provider_id: str) -> LiveSearchProviderV1:
        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SEARCH_PURPOSE_MISMATCH",
                "live_search is available only in a read-only Shadow registry",
            )
        if not self._sealed:
            raise ProviderRegistryError(
                "PROVIDER_REGISTRY_NOT_SEALED",
                "LIVE Shadow providers are not callable until the registry is sealed",
            )
        provider = self._resolve(self._search, provider_id, ProviderKind.SEARCH)
        if not isinstance(provider, _PinnedLiveSearchProvider):
            raise ProviderRegistryError(
                "LIVE_SEARCH_CONTRACT_MISMATCH",
                "LIVE Search registry slot lost its pinned call gate",
            )
        provider.assert_pinned()
        return provider

    def live_account_discovery_v2(self, provider_id: str) -> LiveAccountDiscoveryProviderV2:
        """Resolve a sealed provider through the separately pinned V2 capability."""

        provider = self.live_search(provider_id)
        if not isinstance(provider, _PinnedLiveSearchProvider):
            raise ProviderRegistryError(
                "LIVE_ACCOUNT_DISCOVERY_V2_CONTRACT_MISMATCH",
                "LIVE Search registry slot lost its pinned V2 call gate",
            )
        provider.account_discovery_capabilities_v2()
        provider.assert_discovery_v2_pinned()
        return provider

    def live_source_fetch(self, provider_id: str) -> LiveSourceFetchProviderV1:
        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_PURPOSE_MISMATCH",
                "source fetch is available only in a read-only Shadow registry",
            )
        if not self._sealed:
            raise ProviderRegistryError(
                "PROVIDER_REGISTRY_NOT_SEALED",
                "LIVE Shadow providers are not callable until the registry is sealed",
            )
        provider = self._resolve(self._source_fetch, provider_id, ProviderKind.SOURCE_FETCH)
        if not isinstance(provider, _PinnedLiveSourceFetchProvider):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_CAPABILITIES_INVALID",
                "LIVE SourceFetch registry slot lost its pinned call gate",
            )
        verifier = self._source_fetch_admission_verifier
        if verifier is None:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_VERIFIER_REQUIRED",
                "source fetch is disabled until an independent admission verifier is configured",
            )
        try:
            admission = self._source_fetch_admissions[provider_id]
        except KeyError as exc:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_REQUIRED",
                "LIVE SourceFetch registry slot lost its control-plane admission",
            ) from exc
        verifier.verify(admission)
        provider.assert_pinned()
        return provider

    def live_source_fetch_v2(self, provider_id: str) -> LiveSourceFetchProviderV2:
        """Resolve an admitted V2 fetcher only after seal and admission recheck."""

        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_PURPOSE_MISMATCH",
                "source fetch is available only in a read-only Shadow registry",
            )
        if not self._sealed:
            raise ProviderRegistryError(
                "PROVIDER_REGISTRY_NOT_SEALED",
                "LIVE Shadow providers are not callable until the registry is sealed",
            )
        provider = self._resolve(self._source_fetch, provider_id, ProviderKind.SOURCE_FETCH)
        if not isinstance(provider, _PinnedLiveSourceFetchProviderV2):
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_V2_CAPABILITIES_INVALID",
                "LIVE SourceFetch registry slot lost its pinned V2 call gate",
            )
        verifier = self._source_fetch_admission_verifier
        if verifier is None:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_VERIFIER_REQUIRED",
                "source fetch is disabled until an independent admission verifier is configured",
            )
        try:
            admission = self._source_fetch_admissions[provider_id]
        except KeyError as exc:
            raise ProviderRegistryError(
                "LIVE_SOURCE_FETCH_ADMISSION_REQUIRED",
                "LIVE SourceFetch registry slot lost its control-plane admission",
            ) from exc
        verifier.verify(admission)
        provider.assert_pinned()
        return provider

    def channel(
        self,
        provider_id: str,
        *,
        required_delivery_capability: DeliveryCapability,
    ) -> ChannelProvider:
        self._reject_non_search_in_shadow(ProviderKind.CHANNEL)
        provider = self._resolve(self._channel, provider_id, ProviderKind.CHANNEL)
        capabilities = self._channel.capabilities[provider_id]
        if capabilities.delivery_capability is not required_delivery_capability:
            raise ProviderRegistryError(
                "CHANNEL_DELIVERY_CAPABILITY_MISMATCH",
                f"channel {provider_id!r} does not provide {required_delivery_capability.value}",
            )
        return provider

    def page(self, provider_id: str) -> ShowraPageProvider:
        self._reject_non_search_in_shadow(ProviderKind.SHOWRA_PAGE)
        return self._resolve(self._page, provider_id, ProviderKind.SHOWRA_PAGE)

    def event(self, provider_id: str) -> EventProvider:
        self._reject_non_search_in_shadow(ProviderKind.EVENT)
        return self._resolve(self._event, provider_id, ProviderKind.EVENT)

    def seal(self) -> ProviderRegistrySnapshot:
        if (
            self.purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY
            and len(self._search.providers) + len(self._source_fetch.providers) < 1
        ):
            raise ProviderRegistryError(
                "LIVE_SHADOW_READ_PROVIDER_REQUIRED",
                "LIVE Shadow must contain an admitted read provider",
            )
        if self._source_fetch_admissions:
            verifier = self._source_fetch_admission_verifier
            if verifier is None:
                raise ProviderRegistryError(
                    "LIVE_SOURCE_FETCH_ADMISSION_VERIFIER_REQUIRED",
                    "source fetch is disabled until an independent admission verifier "
                    "is configured",
                )
            for admission in self._source_fetch_admissions.values():
                verifier.verify(admission)
        self._sealed = True
        return self.snapshot()

    def snapshot(self) -> ProviderRegistrySnapshot:
        registrations: list[ProviderRegistrationRecord] = []
        for slot in (
            self._search,
            self._source_fetch,
            self._channel,
            self._page,
            self._event,
        ):
            for provider_id, capabilities in slot.capabilities.items():
                if isinstance(
                    capabilities,
                    (SourceFetchProviderConfigV1, SourceFetchProviderConfigV2),
                ):
                    provider_version = capabilities.provider_version
                    provider_kind = ProviderKind.SOURCE_FETCH
                else:
                    descriptor = capabilities.descriptor
                    provider_version = descriptor.provider_version
                    provider_kind = descriptor.provider_kind
                registrations.append(
                    ProviderRegistrationRecord(
                        provider_id=provider_id,
                        provider_version=provider_version,
                        provider_kind=provider_kind,
                        capabilities_hash=canonical_sha256(capabilities),
                    )
                )
        ordered = tuple(
            sorted(
                registrations,
                key=lambda item: (item.provider_kind.value, item.provider_id),
            )
        )
        source_policy_set_hash = self._source_policy_set_hash()
        source_fetch_policy_set_hash = self._source_fetch_policy_set_hash()
        source_fetch_admission_set_hash = self._source_fetch_admission_set_hash()
        hash_document = {
            "execution_mode": self.execution_mode.value,
            "live_send_enabled": self.live_send_enabled,
            "sealed": self._sealed,
            "registrations": [item.model_dump(mode="json") for item in ordered],
        }
        # Keep the frozen execution-registry hash byte-for-byte compatible.
        if self.purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            hash_document.update(
                {
                    "registry_purpose": self.purpose.value,
                    "source_policy_set_hash": source_policy_set_hash,
                    "source_fetch_policy_set_hash": source_fetch_policy_set_hash,
                    "source_fetch_admission_set_hash": source_fetch_admission_set_hash,
                    "network_policy_hash": self.network_policy_hash,
                }
            )
        content_hash = canonical_sha256(hash_document)
        return ProviderRegistrySnapshot(
            execution_mode=self.execution_mode,
            live_send_enabled=self.live_send_enabled,
            registry_purpose=self.purpose,
            source_policy_set_hash=source_policy_set_hash,
            source_fetch_policy_set_hash=source_fetch_policy_set_hash,
            source_fetch_admission_set_hash=source_fetch_admission_set_hash,
            network_policy_hash=self.network_policy_hash,
            sealed=self._sealed,
            registrations=ordered,
            content_hash=content_hash,
        )

    def _register(
        self,
        slot: _ProviderSlot,
        provider,
        capabilities: RegistryCapabilities,
        expected_kind: ProviderKind,
    ) -> None:
        if self._sealed:
            raise ProviderRegistryError(
                "PROVIDER_REGISTRY_SEALED",
                "provider registry is sealed",
            )
        descriptor = capabilities.descriptor
        self._validate_descriptor(descriptor, expected_kind)
        if descriptor.provider_id in slot.providers:
            raise ProviderRegistryError(
                "DUPLICATE_PROVIDER_ID",
                f"provider {descriptor.provider_id!r} is already registered for "
                f"{expected_kind.value}",
            )
        slot.providers[descriptor.provider_id] = provider
        slot.capabilities[descriptor.provider_id] = capabilities

    def _validate_descriptor(
        self,
        descriptor: ProviderDescriptor,
        expected_kind: ProviderKind,
    ) -> None:
        if descriptor.provider_kind is not expected_kind:
            raise ProviderRegistryError(
                "PROVIDER_KIND_MISMATCH",
                f"expected {expected_kind.value}, got {descriptor.provider_kind.value}",
            )
        if self.execution_mode not in descriptor.supported_modes:
            raise ProviderRegistryError(
                "PROVIDER_MODE_MISMATCH",
                f"provider does not support {self.execution_mode.value}",
            )
        if self.execution_mode is ExecutionMode.DRY_RUN:
            if not descriptor.simulation:
                raise ProviderRegistryError(
                    "DRY_RUN_REQUIRES_SIMULATION_PROVIDER",
                    "DRY_RUN accepts only simulation providers",
                )
            if ExecutionMode.LIVE in descriptor.supported_modes:
                raise ProviderRegistryError(
                    "DRY_RUN_PROVIDER_EXPOSES_LIVE_MODE",
                    "a DRY_RUN provider cannot also advertise LIVE mode",
                )
            if descriptor.network_access:
                raise ProviderRegistryError(
                    "DRY_RUN_PROVIDER_NETWORK_CAPABILITY",
                    "DRY_RUN providers must not require network access",
                )
            if descriptor.customer_side_effects:
                raise ProviderRegistryError(
                    "DRY_RUN_PROVIDER_SIDE_EFFECT_CAPABILITY",
                    "DRY_RUN providers must have zero customer-side effects",
                )
        elif self.execution_mode is ExecutionMode.LIVE and descriptor.simulation:
            raise ProviderRegistryError(
                "LIVE_REJECTS_SIMULATION_PROVIDER",
                "LIVE registries cannot load simulation providers",
            )
        if self.purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            if expected_kind is not ProviderKind.SEARCH:
                self._reject_non_search_in_shadow(expected_kind)
            if descriptor.customer_side_effects:
                raise ProviderRegistryError(
                    "LIVE_SHADOW_SIDE_EFFECT_PROVIDER_FORBIDDEN",
                    "LIVE Shadow rejects every customer-side-effect provider",
                )

    def _validate_channel_capability(self, capabilities: ChannelCapabilities) -> None:
        delivery_capability = capabilities.delivery_capability
        if (
            self.execution_mode is not ExecutionMode.LIVE
            and delivery_capability is DeliveryCapability.LIVE_SEND
        ):
            raise ProviderRegistryError(
                "LIVE_SEND_MODE_MISMATCH",
                "LIVE_SEND capability cannot be loaded outside LIVE",
            )
        if self.execution_mode is ExecutionMode.DRY_RUN and (
            delivery_capability is not DeliveryCapability.SIMULATION_LEDGER
        ):
            raise ProviderRegistryError(
                "DRY_RUN_CHANNEL_CAPABILITY_MISMATCH",
                "DRY_RUN requires the SIMULATION_LEDGER delivery capability",
            )
        if (
            self.execution_mode is ExecutionMode.LIVE
            and delivery_capability is DeliveryCapability.LIVE_SEND
            and not self.live_send_enabled
        ):
            raise ProviderRegistryError(
                "LIVE_SEND_NOT_ADMITTED",
                "this LIVE registry is shadow-only and cannot load send capability",
            )

    @staticmethod
    def _resolve(slot: _ProviderSlot, provider_id: str, kind: ProviderKind):
        try:
            return slot.providers[provider_id]
        except KeyError as exc:
            raise ProviderRegistryError(
                "PROVIDER_NOT_REGISTERED",
                f"{kind.value} provider {provider_id!r} is not registered",
            ) from exc

    @staticmethod
    def _wrong_protocol(kind: ProviderKind) -> None:
        raise ProviderRegistryError(
            "PROVIDER_PROTOCOL_MISMATCH",
            f"object does not implement the {kind.value} provider protocol",
        )

    def _reject_non_search_in_shadow(self, kind: ProviderKind) -> None:
        if self.purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            raise ProviderRegistryError(
                "LIVE_SHADOW_NON_SEARCH_PROVIDER_FORBIDDEN",
                f"LIVE Shadow cannot register or resolve {kind.value} providers",
            )

    def _source_policy_set_hash(self) -> str | None:
        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            return None
        policies: list[dict[str, object]] = []
        for capabilities in self._search.capabilities.values():
            if not isinstance(capabilities, LiveSearchCapabilitiesV1):
                raise ProviderRegistryError(
                    "LIVE_SEARCH_CONTRACT_MISMATCH",
                    "Shadow registry contains a non-versioned Search capability",
                )
            policies.extend(item.model_dump(mode="json") for item in capabilities.source_policies)
        return canonical_sha256(policies) if policies else None

    def _source_fetch_policy_set_hash(self) -> str | None:
        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            return None
        policies = [
            {
                "provider_id": capabilities.provider_id,
                "provider_version": capabilities.provider_version,
                "origin_source_id": capabilities.origin_source_id,
                "terms_content_hash": capabilities.terms_content_hash,
                "source_policy_version": capabilities.source_policy_version,
                "source_policy_hash": capabilities.source_policy_hash,
                "network_policy_version": capabilities.network_policy_version,
                "network_policy_hash": capabilities.network_policy_hash,
                "policy_state": capabilities.policy_state.value,
            }
            for capabilities in self._source_fetch.capabilities.values()
            if isinstance(
                capabilities,
                (SourceFetchProviderConfigV1, SourceFetchProviderConfigV2),
            )
        ]
        return canonical_sha256(policies) if policies else None

    def _source_fetch_admission_set_hash(self) -> str | None:
        if self.purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY:
            return None
        admissions = [
            admission.model_dump(mode="json")
            for _provider_id, admission in sorted(self._source_fetch_admissions.items())
        ]
        return canonical_sha256(admissions) if admissions else None
