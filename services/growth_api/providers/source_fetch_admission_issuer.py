"""Fail-closed issuer for canonical SourceFetch V2 admission receipts.

The signing key is an independent control-plane secret.  It is never reused
as a Search, locator, Provider-receipt, model, or API key, and it is never
serialized into the admission record or a public representation.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from providers.contracts import canonical_sha256
from providers.registry import (
    SourceFetchAdmissionRecordV1,
    SourceFetchAdmissionVerifierV1,
)

_ISSUER_KEY_ENV = "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY"
_ISSUER_REF_ENV = "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_REF"
_ISSUER_KEY_ID_ENV = "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_ID"
_ISSUER_KEY_VERSION_ENV = "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_VERSION"
_REVOCATION_EPOCH_ENV = "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_REVOCATION_EPOCH"
_HMAC_DOMAIN = b"showra-source-fetch-admission-v1\0"
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")


class SourceFetchAdmissionIssuerConfigurationError(RuntimeError):
    """Stable configuration failure which never contains key material."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "")
    if not isinstance(value, str) or not value.strip():
        raise SourceFetchAdmissionIssuerConfigurationError(
            "SOURCE_FETCH_ADMISSION_ISSUER_CONFIGURATION_MISSING"
        )
    return value.strip()


@dataclass(frozen=True, slots=True, repr=False)
class SourceFetchAdmissionIssuerV1:
    issuer_ref: str
    issuer_key_id: str
    issuer_key_version: str
    revocation_epoch: int
    _signing_key: bytes = field(repr=False)

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(issuer_ref={self.issuer_ref!r}, "
            f"issuer_key_id={self.issuer_key_id!r}, "
            f"issuer_key_version={self.issuer_key_version!r}, "
            f"revocation_epoch={self.revocation_epoch}, signing_key=<redacted>)"
        )

    def issue(
        self,
        *,
        admission_ref: str,
        provider_id: str,
        provider_version: str,
        origin_source_id: str,
        provider_config_hash: str,
        source_policy_hash: str,
        network_policy_hash: str,
        issued_at: datetime,
        admitted_at: datetime,
        expires_at: datetime,
    ) -> SourceFetchAdmissionRecordV1:
        projection = {
            "schema_version": "source-fetch-admission-v1",
            "admission_ref": admission_ref,
            "issuer_ref": self.issuer_ref,
            "issuer_key_id": self.issuer_key_id,
            "issuer_key_version": self.issuer_key_version,
            "decision": "ALLOW_READ_ONLY",
            "purpose": "LIVE_SHADOW_READ_ONLY",
            "provider_id": provider_id,
            "provider_version": provider_version,
            "origin_source_id": origin_source_id,
            "provider_config_hash": provider_config_hash,
            "source_policy_hash": source_policy_hash,
            "network_policy_hash": network_policy_hash,
            "issued_at": issued_at,
            "admitted_at": admitted_at,
            "expires_at": expires_at,
            "revocation_epoch": self.revocation_epoch,
        }
        payload_hash = canonical_sha256(projection)
        signature = hmac.new(
            self._signing_key,
            _HMAC_DOMAIN + payload_hash.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return SourceFetchAdmissionRecordV1(
            **projection,
            payload_hash=payload_hash,
            admission_hmac=f"hmac-sha256:{signature}",
        )

    def verifier(
        self,
        *,
        clock: Callable[[], datetime],
    ) -> SourceFetchAdmissionVerifierV1:
        return SourceFetchAdmissionVerifierV1(
            trusted_issuer_keys={
                (
                    self.issuer_ref,
                    self.issuer_key_id,
                    self.issuer_key_version,
                ): self._signing_key,
            },
            revocation_epochs={self.issuer_ref: self.revocation_epoch},
            clock=clock,
        )


def load_source_fetch_admission_issuer_v1(
    *,
    environment: Mapping[str, str] | None = None,
    forbidden_secret_material: Sequence[bytes | str] = (),
) -> SourceFetchAdmissionIssuerV1:
    source = os.environ if environment is None else environment
    signing_key = _required(source, _ISSUER_KEY_ENV).encode()
    issuer_ref = _required(source, _ISSUER_REF_ENV)
    key_id = _required(source, _ISSUER_KEY_ID_ENV)
    key_version = _required(source, _ISSUER_KEY_VERSION_ENV)
    raw_epoch = _required(source, _REVOCATION_EPOCH_ENV)
    if len(signing_key) < 32:
        raise SourceFetchAdmissionIssuerConfigurationError(
            "SOURCE_FETCH_ADMISSION_ISSUER_KEY_TOO_SHORT"
        )
    if any(_IDENTIFIER.fullmatch(value) is None for value in (issuer_ref, key_id, key_version)):
        raise SourceFetchAdmissionIssuerConfigurationError(
            "SOURCE_FETCH_ADMISSION_ISSUER_METADATA_INVALID"
        )
    try:
        revocation_epoch = int(raw_epoch, 10)
    except ValueError:
        raise SourceFetchAdmissionIssuerConfigurationError(
            "SOURCE_FETCH_ADMISSION_ISSUER_METADATA_INVALID"
        ) from None
    if str(revocation_epoch) != raw_epoch or revocation_epoch < 1:
        raise SourceFetchAdmissionIssuerConfigurationError(
            "SOURCE_FETCH_ADMISSION_ISSUER_METADATA_INVALID"
        )
    for forbidden in forbidden_secret_material:
        candidate = forbidden.encode() if isinstance(forbidden, str) else forbidden
        if not isinstance(candidate, bytes):
            raise SourceFetchAdmissionIssuerConfigurationError(
                "SOURCE_FETCH_ADMISSION_DISTINCTNESS_INPUT_INVALID"
            )
        if len(candidate) == len(signing_key) and hmac.compare_digest(
            candidate,
            signing_key,
        ):
            raise SourceFetchAdmissionIssuerConfigurationError(
                "SOURCE_FETCH_ADMISSION_ISSUER_KEY_REUSE_FORBIDDEN"
            )
    return SourceFetchAdmissionIssuerV1(
        issuer_ref=issuer_ref,
        issuer_key_id=key_id,
        issuer_key_version=key_version,
        revocation_epoch=revocation_epoch,
        _signing_key=bytes(signing_key),
    )


__all__ = [
    "SourceFetchAdmissionIssuerConfigurationError",
    "SourceFetchAdmissionIssuerV1",
    "load_source_fetch_admission_issuer_v1",
]
