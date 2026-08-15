"""One-time encrypted source-locator capabilities for LIVE source fetches.

The ordinary ledger/workflow boundary receives only ``locator_ref`` and
``locator_hash``.  The canonical HTTPS URL and every binding field live only
inside an AES-256-GCM encrypted object until the designated fetch attempt
redeems it.

This is deliberately a local capability store.  It performs no DNS lookup and
does not claim to solve DNS rebinding or the complete source-fetch SSRF
boundary.  A network worker must still resolve and pin an allowed public
address, re-check every redirect, and apply its egress policy.

Production key material is always injected explicitly.  There is no default
key and no environment-variable fallback in this module.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import tempfile
import threading
import unicodedata
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn
from urllib.parse import quote, urlsplit, urlunsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_SCHEMA_VERSION = "showra.growth.live-source-locator.v1"
_AAD_DOMAIN = b"showra-growth-live-source-locator-aes256gcm-v1\0"
_PERSISTENT_SCHEMA_VERSION = "showra.growth.persistent-source-locator.v2"
_PERSISTENT_AAD_DOMAIN = b"showra-growth-persistent-source-locator-aes256gcm-v2\0"
_MAX_TTL = timedelta(minutes=10)
_MAX_PERSISTENT_TTL = timedelta(days=7)
_AES256_KEY_BYTES = 32
_AES_GCM_NONCE_BYTES = 12
_SAFE_REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
_LEDGER_REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_LOCATOR_REF_PATTERN = re.compile(r"^source-locator:[A-Za-z0-9_-]{32}$")
_SHA256_PATTERN = re.compile(r"^sha256:[a-f0-9]{64}$")
_CAPABILITY_NONCE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32}$")
_PERCENT_ESCAPE_PATTERN = re.compile(r"%([0-9a-fA-F]{2})")
_INVALID_PERCENT_PATTERN = re.compile(r"%(?![0-9a-fA-F]{2})")
_PATH_SAFE = "/:@!$&'()*+,;=-._~%"
_QUERY_SAFE = "/?:@!$&'()*+,;=-._~%"


class SourceLocatorStoreError(RuntimeError):
    """A fail-closed error which never contains URL or key material."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _reject(code: str) -> NoReturn:
    """Raise from a frame which has never received URL or key material."""

    raise SourceLocatorStoreError(code)


@dataclass(frozen=True, slots=True)
class SourceLocatorBindingV1:
    """Exact authority which may redeem one encrypted source locator."""

    organization_id: str
    study_ref: str
    search_attempt_ref: str
    search_result_ref: str
    candidate_ref: str
    source_ref: str
    source_ref_document_hash: str
    provider_binding_ref: str
    provider_id: str
    provider_version: str
    provider_config_hash: str
    source_policy_hash: str
    network_policy_hash: str
    binding_epoch: int
    binding_generation: int
    revocation_epoch: int
    fetch_attempt_ref: str
    audience: str

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str) and _SAFE_REF_PATTERN.fullmatch(value)
            for value in (
                self.organization_id,
                self.study_ref,
                self.search_attempt_ref,
                self.search_result_ref,
                self.candidate_ref,
                self.source_ref,
                self.provider_binding_ref,
                self.provider_id,
                self.provider_version,
                self.fetch_attempt_ref,
                self.audience,
            )
        ):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")
        if not all(
            isinstance(value, str) and _SHA256_PATTERN.fullmatch(value)
            for value in (
                self.source_ref_document_hash,
                self.provider_config_hash,
                self.source_policy_hash,
                self.network_policy_hash,
            )
        ):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")
        if not all(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0
            for value in (
                self.binding_epoch,
                self.binding_generation,
                self.revocation_epoch,
            )
        ):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")

    def document(self) -> dict[str, str | int]:
        return {
            "organization_id": self.organization_id,
            "study_ref": self.study_ref,
            "search_attempt_ref": self.search_attempt_ref,
            "search_result_ref": self.search_result_ref,
            "candidate_ref": self.candidate_ref,
            "source_ref": self.source_ref,
            "source_ref_document_hash": self.source_ref_document_hash,
            "provider_binding_ref": self.provider_binding_ref,
            "provider_id": self.provider_id,
            "provider_version": self.provider_version,
            "provider_config_hash": self.provider_config_hash,
            "source_policy_hash": self.source_policy_hash,
            "network_policy_hash": self.network_policy_hash,
            "binding_epoch": self.binding_epoch,
            "binding_generation": self.binding_generation,
            "revocation_epoch": self.revocation_epoch,
            "fetch_attempt_ref": self.fetch_attempt_ref,
            "audience": self.audience,
        }


@dataclass(frozen=True, slots=True)
class SourceLocatorCapabilityV1:
    """Ref-only capability safe for ordinary ledgers and Workflow history."""

    locator_ref: str
    locator_hash: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.locator_ref, str)
            or _LOCATOR_REF_PATTERN.fullmatch(self.locator_ref) is None
            or not isinstance(self.locator_hash, str)
            or _SHA256_PATTERN.fullmatch(self.locator_hash) is None
        ):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")


@dataclass(frozen=True, slots=True)
class _EncryptedSourceLocatorObjectV1:
    locator_ref: str
    encryption_nonce: bytes
    ciphertext: bytes
    object_hash: str


@dataclass(frozen=True, slots=True)
class PersistentSourceLocatorBindingV2:
    """Stage-A search-result lineage, before any fetch attempt exists."""

    organization_id: str
    runtime_binding_ref: str
    binding_epoch: int
    binding_generation: int
    study_ref: str
    search_attempt_ref: str
    search_result_ref: str
    candidate_ref: str
    source_ref: str
    source_ref_document_hash: str
    provider_binding_ref: str
    provider_id: str
    provider_version: str
    provider_config_hash: str
    provider_registry_hash: str
    source_policy_set_hash: str
    source_policy_hash: str
    network_policy_hash: str
    revocation_epoch: int
    rotation_ordinal: int

    def __post_init__(self) -> None:
        references = (
            self.organization_id,
            self.runtime_binding_ref,
            self.study_ref,
            self.search_attempt_ref,
            self.search_result_ref,
            self.candidate_ref,
            self.source_ref,
            self.provider_binding_ref,
            self.provider_id,
            self.provider_version,
        )
        hashes = (
            self.source_ref_document_hash,
            self.provider_config_hash,
            self.provider_registry_hash,
            self.source_policy_set_hash,
            self.source_policy_hash,
            self.network_policy_hash,
        )
        fences = (
            self.binding_epoch,
            self.binding_generation,
            self.revocation_epoch,
            self.rotation_ordinal,
        )
        if not all(
            isinstance(value, str) and _LEDGER_REF_PATTERN.fullmatch(value) for value in references
        ):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")
        if not all(isinstance(value, str) and _SHA256_PATTERN.fullmatch(value) for value in hashes):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")
        if not all(
            isinstance(value, int) and not isinstance(value, bool) and value >= 1
            for value in fences
        ):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")

    def document(self) -> dict[str, str | int]:
        return {
            "schema_version": "showra.growth.persistent-source-locator-binding.v2",
            "organization_id": self.organization_id,
            "runtime_binding_ref": self.runtime_binding_ref,
            "binding_epoch": self.binding_epoch,
            "binding_generation": self.binding_generation,
            "study_ref": self.study_ref,
            "search_attempt_ref": self.search_attempt_ref,
            "search_result_ref": self.search_result_ref,
            "candidate_ref": self.candidate_ref,
            "source_ref": self.source_ref,
            "source_ref_document_hash": self.source_ref_document_hash,
            "provider_binding_ref": self.provider_binding_ref,
            "provider_id": self.provider_id,
            "provider_version": self.provider_version,
            "provider_config_hash": self.provider_config_hash,
            "provider_registry_hash": self.provider_registry_hash,
            "source_policy_set_hash": self.source_policy_set_hash,
            "source_policy_hash": self.source_policy_hash,
            "network_policy_hash": self.network_policy_hash,
            "revocation_epoch": self.revocation_epoch,
            "rotation_ordinal": self.rotation_ordinal,
        }


@dataclass(frozen=True, slots=True)
class EncryptedPersistentSourceLocatorV2:
    """Encrypted object persisted by the trusted Stage-A result sink."""

    locator_ref: str
    locator_hash: str
    binding_hash: str
    encryption_nonce: bytes
    ciphertext: bytes
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class PersistentSourceLocatorRefV2:
    """The only Stage-A locator shape exposed outside the trusted store."""

    locator_ref: str
    locator_hash: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.locator_ref, str)
            or _LOCATOR_REF_PATTERN.fullmatch(self.locator_ref) is None
            or not isinstance(self.locator_hash, str)
            or _SHA256_PATTERN.fullmatch(self.locator_hash) is None
        ):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")


@dataclass(frozen=True, slots=True)
class SourceLocatorRedemptionCapabilityV2:
    """Attempt/audience-bound Stage-B capability; it never contains a URL."""

    capability_ref: str
    capability_hash: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.capability_ref, str)
            or _LEDGER_REF_PATTERN.fullmatch(self.capability_ref) is None
            or not isinstance(self.capability_hash, str)
            or _SHA256_PATTERN.fullmatch(self.capability_hash) is None
        ):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")


def _canonical_sha256(value: Mapping[str, object]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _canonical_datetime(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _validate_clock_value(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        _reject("SOURCE_LOCATOR_CLOCK_REJECTED")
    return value.astimezone(UTC)


def _normalize_component(value: str, *, safe: str) -> str:
    if _INVALID_PERCENT_PATTERN.search(value):
        _reject("SOURCE_LOCATOR_URL_REJECTED")
    for matched in _PERCENT_ESCAPE_PATTERN.finditer(value):
        if int(matched.group(1), 16) < 0x20 or int(matched.group(1), 16) == 0x7F:
            _reject("SOURCE_LOCATOR_URL_REJECTED")
    normalized = unicodedata.normalize("NFC", value)
    encoded = quote(normalized, safe=safe, encoding="utf-8", errors="strict")
    return _PERCENT_ESCAPE_PATTERN.sub(lambda item: f"%{item.group(1).upper()}", encoded)


def _canonical_host(hostname: str) -> tuple[str, bool]:
    host = hostname.rstrip(".").lower()
    if not host or "\\" in host:
        _reject("SOURCE_LOCATOR_URL_REJECTED")

    try:
        parsed_ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        parsed_ip = None

    if parsed_ip is not None:
        if "%" in host or not parsed_ip.is_global:
            _reject("SOURCE_LOCATOR_URL_REJECTED")
        return parsed_ip.compressed, parsed_ip.version == 6

    # Reject legacy/ambiguous numeric IPv4 spellings which different clients
    # can interpret as an address (for example 127.1 or 2130706433).
    numeric_label = r"(?:0[xX][0-9a-fA-F]+|[0-9]+)"
    if re.fullmatch(rf"{numeric_label}(?:\.{numeric_label}){{0,3}}", host):
        _reject("SOURCE_LOCATOR_URL_REJECTED")

    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        _reject("SOURCE_LOCATOR_URL_REJECTED")
    if (
        not ascii_host
        or len(ascii_host) > 253
        or ascii_host == "localhost"
        or ascii_host.endswith(".localhost")
        or any(
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or re.fullmatch(r"[a-z0-9-]+", label) is None
            for label in ascii_host.split(".")
        )
    ):
        _reject("SOURCE_LOCATOR_URL_REJECTED")
    return ascii_host, False


def canonicalize_https_source_url(source_url: str) -> str:
    """Return a stable HTTPS URL after local syntax and IP-literal checks."""

    if (
        not isinstance(source_url, str)
        or not source_url
        or len(source_url) > 8_192
        or "#" in source_url
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in source_url)
    ):
        _reject("SOURCE_LOCATOR_URL_REJECTED")

    try:
        parsed = urlsplit(source_url)
        port = parsed.port
        hostname = parsed.hostname
    except (TypeError, UnicodeError, ValueError):
        _reject("SOURCE_LOCATOR_URL_REJECTED")

    if (
        parsed.scheme.lower() != "https"
        or not parsed.netloc
        or hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or (port is not None and port != 443)
    ):
        _reject("SOURCE_LOCATOR_URL_REJECTED")

    canonical_host, is_ipv6 = _canonical_host(hostname)
    netloc = f"[{canonical_host}]" if is_ipv6 else canonical_host
    try:
        path = _normalize_component(parsed.path or "/", safe=_PATH_SAFE)
        query = _normalize_component(parsed.query, safe=_QUERY_SAFE)
    except (UnicodeError, ValueError):
        _reject("SOURCE_LOCATOR_URL_REJECTED")
    return urlunsplit(("https", netloc, path, query, ""))


def persistent_source_locator_binding_hash(
    binding: PersistentSourceLocatorBindingV2,
) -> str:
    if not isinstance(binding, PersistentSourceLocatorBindingV2):
        _reject("SOURCE_LOCATOR_BINDING_REJECTED")
    return _canonical_sha256(binding.document())


def _persistent_aad_document(
    *,
    locator_ref: str,
    binding_hash: str,
    issued_at: datetime,
    expires_at: datetime,
) -> dict[str, str]:
    return {
        "schema_version": _PERSISTENT_SCHEMA_VERSION,
        "locator_ref": locator_ref,
        "binding_hash": binding_hash,
        "issued_at": _canonical_datetime(issued_at),
        "expires_at": _canonical_datetime(expires_at),
    }


def _persistent_aad(aad_document: Mapping[str, object]) -> bytes:
    canonical = json.dumps(
        aad_document,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _PERSISTENT_AAD_DOMAIN + canonical


def persistent_source_locator_object_hash(
    *,
    locator_ref: str,
    binding_hash: str,
    encryption_nonce: bytes,
    ciphertext: bytes,
    issued_at: datetime,
    expires_at: datetime,
) -> str:
    aad_document = _persistent_aad_document(
        locator_ref=locator_ref,
        binding_hash=binding_hash,
        issued_at=issued_at,
        expires_at=expires_at,
    )
    return _canonical_sha256(
        {
            **aad_document,
            "encryption_nonce_b64": base64.b64encode(encryption_nonce).decode("ascii"),
            "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        }
    )


def seal_persistent_source_locator_v2(
    *,
    source_url: str,
    binding: PersistentSourceLocatorBindingV2,
    encryption_key: bytes,
    issued_at: datetime,
    ttl: timedelta,
) -> EncryptedPersistentSourceLocatorV2:
    """Seal a Stage-A URL without introducing a fetch-attempt dependency."""

    if not isinstance(encryption_key, bytes) or len(encryption_key) != _AES256_KEY_BYTES:
        _reject("SOURCE_LOCATOR_KEY_REJECTED")
    if not isinstance(binding, PersistentSourceLocatorBindingV2):
        _reject("SOURCE_LOCATOR_BINDING_REJECTED")
    if not isinstance(ttl, timedelta) or ttl <= timedelta(0) or ttl > _MAX_PERSISTENT_TTL:
        _reject("SOURCE_LOCATOR_TTL_REJECTED")
    issued_at = _validate_clock_value(issued_at)
    expires_at = issued_at + ttl
    canonical_url = canonicalize_https_source_url(source_url)
    locator_ref = f"source-locator:{secrets.token_urlsafe(24)}"
    binding_hash = persistent_source_locator_binding_hash(binding)
    encryption_nonce = secrets.token_bytes(_AES_GCM_NONCE_BYTES)
    aad_document = _persistent_aad_document(
        locator_ref=locator_ref,
        binding_hash=binding_hash,
        issued_at=issued_at,
        expires_at=expires_at,
    )
    plaintext = json.dumps(
        {
            "schema_version": _PERSISTENT_SCHEMA_VERSION,
            "canonical_url": canonical_url,
            "capability_nonce": secrets.token_urlsafe(24),
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    ciphertext = AESGCM(bytes(encryption_key)).encrypt(
        encryption_nonce,
        plaintext,
        _persistent_aad(aad_document),
    )
    locator_hash = persistent_source_locator_object_hash(
        locator_ref=locator_ref,
        binding_hash=binding_hash,
        encryption_nonce=encryption_nonce,
        ciphertext=ciphertext,
        issued_at=issued_at,
        expires_at=expires_at,
    )
    return EncryptedPersistentSourceLocatorV2(
        locator_ref=locator_ref,
        locator_hash=locator_hash,
        binding_hash=binding_hash,
        encryption_nonce=encryption_nonce,
        ciphertext=ciphertext,
        issued_at=issued_at,
        expires_at=expires_at,
    )


def open_persistent_source_locator_v2(
    *,
    encrypted: EncryptedPersistentSourceLocatorV2,
    binding: PersistentSourceLocatorBindingV2,
    encryption_key: bytes,
    now: datetime,
) -> str:
    """Authenticate and decrypt a Stage-A locator for a Stage-B redemption."""

    if not isinstance(encryption_key, bytes) or len(encryption_key) != _AES256_KEY_BYTES:
        _reject("SOURCE_LOCATOR_KEY_REJECTED")
    if not isinstance(encrypted, EncryptedPersistentSourceLocatorV2):
        _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    expected_binding_hash = persistent_source_locator_binding_hash(binding)
    if not hmac.compare_digest(encrypted.binding_hash, expected_binding_hash):
        _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    expected_locator_hash = persistent_source_locator_object_hash(
        locator_ref=encrypted.locator_ref,
        binding_hash=encrypted.binding_hash,
        encryption_nonce=encrypted.encryption_nonce,
        ciphertext=encrypted.ciphertext,
        issued_at=encrypted.issued_at,
        expires_at=encrypted.expires_at,
    )
    if not hmac.compare_digest(encrypted.locator_hash, expected_locator_hash):
        _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    now = _validate_clock_value(now)
    if (
        encrypted.expires_at <= encrypted.issued_at
        or encrypted.expires_at - encrypted.issued_at > _MAX_PERSISTENT_TTL
        or now < encrypted.issued_at
    ):
        _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    if now >= encrypted.expires_at:
        _reject("SOURCE_LOCATOR_CAPABILITY_EXPIRED")
    aad_document = _persistent_aad_document(
        locator_ref=encrypted.locator_ref,
        binding_hash=encrypted.binding_hash,
        issued_at=encrypted.issued_at,
        expires_at=encrypted.expires_at,
    )
    try:
        plaintext = AESGCM(bytes(encryption_key)).decrypt(
            encrypted.encryption_nonce,
            encrypted.ciphertext,
            _persistent_aad(aad_document),
        )
        payload = json.loads(plaintext)
    except (InvalidTag, UnicodeDecodeError, ValueError, TypeError):
        _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    if (
        not isinstance(payload, dict)
        or set(payload) != {"schema_version", "canonical_url", "capability_nonce"}
        or payload.get("schema_version") != _PERSISTENT_SCHEMA_VERSION
        or not isinstance(payload.get("canonical_url"), str)
        or not isinstance(payload.get("capability_nonce"), str)
        or _CAPABILITY_NONCE_PATTERN.fullmatch(payload["capability_nonce"]) is None
    ):
        _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    canonical_url = payload["canonical_url"]
    try:
        if canonicalize_https_source_url(canonical_url) != canonical_url:
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    except SourceLocatorStoreError:
        _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
    return canonical_url


class InMemoryEncryptedSourceLocatorStoreV1:
    """Process-local AES-GCM locator store with atomic one-time redemption."""

    def __init__(
        self,
        *,
        encryption_key: bytes,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(encryption_key, bytes) or len(encryption_key) != _AES256_KEY_BYTES:
            _reject("SOURCE_LOCATOR_KEY_REJECTED")
        self._cipher = AESGCM(bytes(encryption_key))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._objects: dict[str, _EncryptedSourceLocatorObjectV1] = {}
        self._redeemed_refs: set[str] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _aad(locator_ref: str) -> bytes:
        return _AAD_DOMAIN + locator_ref.encode("ascii")

    @staticmethod
    def _object_hash(
        *,
        locator_ref: str,
        encryption_nonce: bytes,
        ciphertext: bytes,
    ) -> str:
        return _canonical_sha256(
            {
                "schema_version": _SCHEMA_VERSION,
                "locator_ref": locator_ref,
                "encryption_nonce_b64": base64.b64encode(encryption_nonce).decode("ascii"),
                "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            }
        )

    def issue(
        self,
        *,
        source_url: str,
        binding: SourceLocatorBindingV1,
        ttl: timedelta,
    ) -> SourceLocatorCapabilityV1:
        """Encrypt a locator and return only its opaque ref/hash capability."""

        if not isinstance(binding, SourceLocatorBindingV1):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")
        if not isinstance(ttl, timedelta) or ttl <= timedelta(0) or ttl > _MAX_TTL:
            _reject("SOURCE_LOCATOR_TTL_REJECTED")

        canonical_url = canonicalize_https_source_url(source_url)
        issued_at = _validate_clock_value(self._clock())
        expires_at = issued_at + ttl
        capability_nonce = secrets.token_urlsafe(24)
        locator_ref = f"source-locator:{secrets.token_urlsafe(24)}"
        encryption_nonce = secrets.token_bytes(_AES_GCM_NONCE_BYTES)
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "canonical_url": canonical_url,
            "binding": binding.document(),
            "issued_at": _canonical_datetime(issued_at),
            "expires_at": _canonical_datetime(expires_at),
            "capability_nonce": capability_nonce,
        }
        plaintext = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        ciphertext = self._cipher.encrypt(
            encryption_nonce,
            plaintext,
            self._aad(locator_ref),
        )
        object_hash = self._object_hash(
            locator_ref=locator_ref,
            encryption_nonce=encryption_nonce,
            ciphertext=ciphertext,
        )
        encrypted_object = _EncryptedSourceLocatorObjectV1(
            locator_ref=locator_ref,
            encryption_nonce=encryption_nonce,
            ciphertext=ciphertext,
            object_hash=object_hash,
        )
        with self._lock:
            if locator_ref in self._objects or locator_ref in self._redeemed_refs:
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            self._objects[locator_ref] = encrypted_object
        return SourceLocatorCapabilityV1(locator_ref=locator_ref, locator_hash=object_hash)

    def redeem(
        self,
        capability: SourceLocatorCapabilityV1,
        *,
        binding: SourceLocatorBindingV1,
    ) -> str:
        """Atomically redeem one locator for its exact bound fetch authority."""

        if not isinstance(capability, SourceLocatorCapabilityV1):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        if not isinstance(binding, SourceLocatorBindingV1):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")

        with self._lock:
            encrypted_object = self._objects.get(capability.locator_ref)
            if encrypted_object is None:
                if capability.locator_ref in self._redeemed_refs:
                    _reject("SOURCE_LOCATOR_CAPABILITY_REPLAYED")
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            expected_hash = self._object_hash(
                locator_ref=encrypted_object.locator_ref,
                encryption_nonce=encrypted_object.encryption_nonce,
                ciphertext=encrypted_object.ciphertext,
            )
            if not hmac.compare_digest(encrypted_object.object_hash, expected_hash) or not (
                hmac.compare_digest(capability.locator_hash, expected_hash)
            ):
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            try:
                plaintext = self._cipher.decrypt(
                    encrypted_object.encryption_nonce,
                    encrypted_object.ciphertext,
                    self._aad(capability.locator_ref),
                )
                payload = json.loads(plaintext)
            except (InvalidTag, UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError):
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            if not self._valid_payload(payload, binding=binding):
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")

            issued_at = self._parse_bound_datetime(payload["issued_at"])
            expires_at = self._parse_bound_datetime(payload["expires_at"])
            now = _validate_clock_value(self._clock())
            if issued_at is None or expires_at is None or now < issued_at:
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            if expires_at <= issued_at or expires_at - issued_at > _MAX_TTL:
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            if now >= expires_at:
                self._objects.pop(capability.locator_ref, None)
                self._redeemed_refs.add(capability.locator_ref)
                _reject("SOURCE_LOCATOR_CAPABILITY_EXPIRED")

            canonical_url = payload["canonical_url"]
            try:
                if canonicalize_https_source_url(canonical_url) != canonical_url:
                    _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            except SourceLocatorStoreError:
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
            self._objects.pop(capability.locator_ref, None)
            self._redeemed_refs.add(capability.locator_ref)
            return canonical_url

    @staticmethod
    def _parse_bound_datetime(value: object) -> datetime | None:
        if not isinstance(value, str) or not value.endswith("Z"):
            return None
        try:
            parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
            return None
        return parsed

    @staticmethod
    def _valid_payload(payload: object, *, binding: SourceLocatorBindingV1) -> bool:
        if not isinstance(payload, dict) or set(payload) != {
            "schema_version",
            "canonical_url",
            "binding",
            "issued_at",
            "expires_at",
            "capability_nonce",
        }:
            return False
        return (
            payload["schema_version"] == _SCHEMA_VERSION
            and isinstance(payload["canonical_url"], str)
            and payload["binding"] == binding.document()
            and isinstance(payload["issued_at"], str)
            and isinstance(payload["expires_at"], str)
            and isinstance(payload["capability_nonce"], str)
            and _CAPABILITY_NONCE_PATTERN.fullmatch(payload["capability_nonce"]) is not None
        )


class FilesystemEncryptedSourceLocatorStoreV1:
    """Durable filesystem-backed AES-GCM locator store with atomic one-time redemption.

    Objects are written atomically (temp file + fsync + rename) under
    <directory>/objects and are consumed by an atomic rename to a tombstone
    file, so one locator can be redeemed at most once across processes.  This
    store changes only persistence; the encryption, binding, and clock contracts
    are identical to InMemoryEncryptedSourceLocatorStoreV1.
    """

    _FS_SCHEMA_VERSION = "showra.growth.filesystem-locator-object.v1"

    def __init__(
        self,
        *,
        directory: str,
        encryption_key: bytes,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(encryption_key, bytes) or len(encryption_key) != _AES256_KEY_BYTES:
            _reject("SOURCE_LOCATOR_KEY_REJECTED")
        if not isinstance(directory, str) or not directory.strip():
            _reject("SOURCE_LOCATOR_DIRECTORY_REJECTED")
        self._cipher = AESGCM(bytes(encryption_key))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._objects_dir = os.path.join(os.path.abspath(directory), "objects")
        os.makedirs(self._objects_dir, exist_ok=True)

    @staticmethod
    def _aad(locator_ref: str) -> bytes:
        return _AAD_DOMAIN + locator_ref.encode("ascii")

    @staticmethod
    def _object_hash(*, locator_ref: str, encryption_nonce: bytes, ciphertext: bytes) -> str:
        return _canonical_sha256(
            {
                "schema_version": _SCHEMA_VERSION,
                "locator_ref": locator_ref,
                "encryption_nonce_b64": base64.b64encode(encryption_nonce).decode("ascii"),
                "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            }
        )

    @staticmethod
    def _safe_name(locator_ref: str) -> str:
        return locator_ref.replace(":", "_")

    def _object_path(self, locator_ref: str) -> str:
        return os.path.join(self._objects_dir, self._safe_name(locator_ref))

    def _tombstone_path(self, locator_ref: str) -> str:
        return os.path.join(self._objects_dir, self._safe_name(locator_ref) + ".tombstone")

    def _write_atomic(self, *, locator_ref: str, data: bytes) -> None:
        target = self._object_path(locator_ref)
        fd, tmp_path = tempfile.mkstemp(dir=self._objects_dir, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp_path)
            raise

    @staticmethod
    def _parse_bound_datetime(value: object) -> datetime | None:
        if not isinstance(value, str) or not value.endswith("Z"):
            return None
        try:
            parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
            return None
        return parsed

    @staticmethod
    def _valid_payload(payload: object, *, binding: SourceLocatorBindingV1) -> bool:
        if not isinstance(payload, dict) or set(payload) != {
            "schema_version",
            "canonical_url",
            "binding",
            "issued_at",
            "expires_at",
            "capability_nonce",
        }:
            return False
        return (
            payload["schema_version"] == _SCHEMA_VERSION
            and isinstance(payload["canonical_url"], str)
            and payload["binding"] == binding.document()
            and isinstance(payload["issued_at"], str)
            and isinstance(payload["expires_at"], str)
            and isinstance(payload["capability_nonce"], str)
            and _CAPABILITY_NONCE_PATTERN.fullmatch(payload["capability_nonce"]) is not None
        )

    def issue(
        self,
        *,
        source_url: str,
        binding: SourceLocatorBindingV1,
        ttl: timedelta,
    ) -> SourceLocatorCapabilityV1:
        if not isinstance(binding, SourceLocatorBindingV1):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")
        if not isinstance(ttl, timedelta) or ttl <= timedelta(0) or ttl > _MAX_TTL:
            _reject("SOURCE_LOCATOR_TTL_REJECTED")

        canonical_url = canonicalize_https_source_url(source_url)
        issued_at = _validate_clock_value(self._clock())
        expires_at = issued_at + ttl
        locator_ref = f"source-locator:{secrets.token_urlsafe(24)}"
        encryption_nonce = secrets.token_bytes(_AES_GCM_NONCE_BYTES)
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "canonical_url": canonical_url,
            "binding": binding.document(),
            "issued_at": _canonical_datetime(issued_at),
            "expires_at": _canonical_datetime(expires_at),
            "capability_nonce": secrets.token_urlsafe(24),
        }
        plaintext = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        ciphertext = self._cipher.encrypt(encryption_nonce, plaintext, self._aad(locator_ref))
        object_hash = self._object_hash(
            locator_ref=locator_ref,
            encryption_nonce=encryption_nonce,
            ciphertext=ciphertext,
        )
        document = {
            "schema_version": self._FS_SCHEMA_VERSION,
            "locator_ref": locator_ref,
            "encryption_nonce_b64": base64.b64encode(encryption_nonce).decode("ascii"),
            "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            "object_hash": object_hash,
            "expires_at": _canonical_datetime(expires_at),
        }
        if os.path.exists(self._object_path(locator_ref)) or os.path.exists(
            self._tombstone_path(locator_ref)
        ):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        self._write_atomic(
            locator_ref=locator_ref,
            data=json.dumps(
                document,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
        )
        return SourceLocatorCapabilityV1(locator_ref=locator_ref, locator_hash=object_hash)

    def redeem(
        self,
        capability: SourceLocatorCapabilityV1,
        *,
        binding: SourceLocatorBindingV1,
    ) -> str:
        if not isinstance(capability, SourceLocatorCapabilityV1):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        if not isinstance(binding, SourceLocatorBindingV1):
            _reject("SOURCE_LOCATOR_BINDING_REJECTED")

        object_path = self._object_path(capability.locator_ref)
        tombstone_path = self._tombstone_path(capability.locator_ref)
        try:
            with open(object_path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            if os.path.exists(tombstone_path):
                _reject("SOURCE_LOCATOR_CAPABILITY_REPLAYED")
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")

        try:
            document = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        if (
            not isinstance(document, dict)
            or document.get("schema_version") != self._FS_SCHEMA_VERSION
            or document.get("locator_ref") != capability.locator_ref
        ):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        try:
            encryption_nonce = base64.b64decode(document["encryption_nonce_b64"], validate=True)
            ciphertext = base64.b64decode(document["ciphertext_b64"], validate=True)
        except (binascii.Error, KeyError, TypeError, ValueError):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        encrypted_object = _EncryptedSourceLocatorObjectV1(
            locator_ref=capability.locator_ref,
            encryption_nonce=encryption_nonce,
            ciphertext=ciphertext,
            object_hash=document.get("object_hash", ""),
        )
        expected_hash = self._object_hash(
            locator_ref=encrypted_object.locator_ref,
            encryption_nonce=encrypted_object.encryption_nonce,
            ciphertext=encrypted_object.ciphertext,
        )
        if not hmac.compare_digest(encrypted_object.object_hash, expected_hash) or not (
            hmac.compare_digest(capability.locator_hash, expected_hash)
        ):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        try:
            plaintext = self._cipher.decrypt(
                encrypted_object.encryption_nonce,
                encrypted_object.ciphertext,
                self._aad(capability.locator_ref),
            )
            payload = json.loads(plaintext)
        except (InvalidTag, UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        if not self._valid_payload(payload, binding=binding):
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")

        issued_at = self._parse_bound_datetime(payload["issued_at"])
        expires_at = self._parse_bound_datetime(payload["expires_at"])
        now = _validate_clock_value(self._clock())
        if issued_at is None or expires_at is None or now < issued_at:
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        if expires_at <= issued_at or expires_at - issued_at > _MAX_TTL:
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        if now >= expires_at:
            with suppress(FileNotFoundError):
                os.replace(object_path, tombstone_path)
            _reject("SOURCE_LOCATOR_CAPABILITY_EXPIRED")

        canonical_url = payload["canonical_url"]
        try:
            if canonicalize_https_source_url(canonical_url) != canonical_url:
                _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        except SourceLocatorStoreError:
            _reject("SOURCE_LOCATOR_CAPABILITY_REJECTED")
        try:
            os.replace(object_path, tombstone_path)
        except FileNotFoundError:
            _reject("SOURCE_LOCATOR_CAPABILITY_REPLAYED")
        return canonical_url

    def gc_expired(self, *, now: datetime | None = None) -> int:
        """Tombstone expired, unredeemed objects and return the number removed.

        Expiry is read from the clear ``expires_at`` field of each object
        document (not a secret), so garbage collection never decrypts payloads.
        Objects that cannot be parsed are left in place for a later reconciler.
        """

        now = _validate_clock_value(now if now is not None else self._clock())
        try:
            names = os.listdir(self._objects_dir)
        except OSError:
            return 0
        removed = 0
        for name in names:
            if name.startswith(".tmp-") or name.endswith(".tombstone"):
                continue
            object_path = os.path.join(self._objects_dir, name)
            try:
                with open(object_path, "rb") as handle:
                    raw = handle.read()
            except OSError:
                continue
            try:
                document = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if (
                not isinstance(document, dict)
                or document.get("schema_version") != self._FS_SCHEMA_VERSION
            ):
                continue
            expires_at = self._parse_bound_datetime(document.get("expires_at"))
            if expires_at is None or now < expires_at:
                continue
            try:
                os.replace(object_path, object_path + ".tombstone")
            except OSError:
                continue
            removed += 1
        return removed


__all__ = [
    "EncryptedPersistentSourceLocatorV2",
    "FilesystemEncryptedSourceLocatorStoreV1",
    "InMemoryEncryptedSourceLocatorStoreV1",
    "PersistentSourceLocatorBindingV2",
    "PersistentSourceLocatorRefV2",
    "SourceLocatorBindingV1",
    "SourceLocatorCapabilityV1",
    "SourceLocatorRedemptionCapabilityV2",
    "SourceLocatorStoreError",
    "canonicalize_https_source_url",
    "open_persistent_source_locator_v2",
    "persistent_source_locator_binding_hash",
    "persistent_source_locator_object_hash",
    "seal_persistent_source_locator_v2",
]
