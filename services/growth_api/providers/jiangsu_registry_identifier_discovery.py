"""Name-only Jiangsu registry lookup for an observation-derived legal name.

This Provider is a narrow precursor to the exact legal-name/USCC operation.
It accepts no caller-supplied registration identifier: the USCC must be
returned by one unique official registry row and is then suitable only as the
input authority for a second exact-pair verification.  Raw HTML and session
cookies remain process-local and are never represented by the result DTO.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, date
from typing import Annotated, Literal

import httpx
from pydantic import (
    AwareDatetime,
    Field,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from providers.contracts import ContentHash, Identifier, StrictProviderDTO, canonical_sha256
from providers.errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error
from providers.jiangsu_official_registry import (
    _ACTIVE_STATUSES,
    _BLOCKED_RESPONSE,
    _INACTIVE_STATUSES,
    _REGISTRATION_DATE,
    _TABLE_HEADER,
    JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    JIANGSU_OFFICIAL_REGISTRY_JURISDICTION,
    JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
    JiangsuOfficialRegistryProviderV1,
    _normalized_legal_name,
    _normalized_registration_identifier,
    _RegistryTableParser,
)

JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_ID = "jiangsu-public-credit-identifier-discovery-v1"
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_VERSION = "ucc-name-only-unique-table-v1"
JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_CONTRACT_VERSION = (
    "jiangsu-registry-identifier-discovery-contract-v1"
)
_RECEIPT_DOMAIN = b"showra-jiangsu-registry-identifier-discovery-v1\0"


def _allowlisted_identifier_document(
    *,
    legal_name: str,
    registration_identifier: str,
    jurisdiction: str,
    operating_status: str,
    registry_status_label: str,
    registered_on: date | None,
) -> dict[str, str | None]:
    return {
        "schema_version": "showra.jiangsu-registry-identifier-allowlist.v1",
        "legal_name": legal_name,
        "registration_identifier": registration_identifier,
        "jurisdiction": jurisdiction,
        "operating_status": operating_status,
        "registry_status_label": registry_status_label,
        "registered_on": registered_on.isoformat() if registered_on is not None else None,
    }


class JiangsuRegistryIdentifierDiscoveryRequestV1(StrictProviderDTO):
    contract_version: Literal["jiangsu-registry-identifier-discovery-execution-v1"] = (
        "jiangsu-registry-identifier-discovery-execution-v1"
    )
    identifier_lookup_attempt_ref: Identifier
    provider_binding_ref: Identifier
    related_entity_observation_ref: Identifier
    related_entity_observation_hash: ContentHash
    target_profile_attempt_ref: Identifier
    target_profile_result_hash: ContentHash
    target_candidate_observation_ref: Identifier
    target_candidate_observation_hash: ContentHash
    legal_name: Annotated[StrictStr, Field(min_length=6, max_length=200)]
    jurisdiction: Literal["CN-JS"] = JIANGSU_OFFICIAL_REGISTRY_JURISDICTION
    request_nonce: ContentHash

    @field_validator("legal_name")
    @classmethod
    def exact_corporate_name(cls, value: str) -> str:
        return _normalized_legal_name(value)


class JiangsuRegistryIdentifierDiscoveryResultV1(StrictProviderDTO):
    contract_version: Literal["jiangsu-registry-identifier-discovery-contract-v1"] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_CONTRACT_VERSION
    )
    provider_id: Literal["jiangsu-public-credit-identifier-discovery-v1"] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_ID
    )
    provider_version: Literal["ucc-name-only-unique-table-v1"] = (
        JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_VERSION
    )
    endpoint_origin: Literal["https://credit.jiangsu.gov.cn/"] = "https://credit.jiangsu.gov.cn/"
    identifier_lookup_attempt_ref: Identifier
    provider_binding_ref: Identifier
    related_entity_observation_ref: Identifier
    related_entity_observation_hash: ContentHash
    target_profile_attempt_ref: Identifier
    target_profile_result_hash: ContentHash
    target_candidate_observation_ref: Identifier
    target_candidate_observation_hash: ContentHash
    request_hash: ContentHash
    legal_name: Annotated[StrictStr, Field(min_length=6, max_length=200)]
    registration_identifier: Annotated[StrictStr, Field(min_length=18, max_length=18)]
    jurisdiction: Literal["CN-JS"] = JIANGSU_OFFICIAL_REGISTRY_JURISDICTION
    operating_status: Literal["ACTIVE", "INACTIVE", "UNKNOWN"]
    registry_status_label: Annotated[StrictStr, Field(min_length=1, max_length=32)]
    registered_on: date | None
    evidence_level: Literal["OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY"] = (
        "OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY"
    )
    semantic_grants: tuple[()] = ()
    official_domain: Literal[None] = None
    identifier_document_hash: ContentHash
    captured_at: AwareDatetime
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    cookies_persisted: Literal[False] = False
    raw_html_persisted: Literal[False] = False
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0
    provider_receipt_payload_hash: ContentHash
    provider_receipt_hmac: Annotated[
        StrictStr,
        Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$"),
    ]
    result_hash: ContentHash

    @field_validator("legal_name")
    @classmethod
    def exact_corporate_name(cls, value: str) -> str:
        return _normalized_legal_name(value)

    @field_validator("registration_identifier")
    @classmethod
    def exact_uscc(cls, value: str) -> str:
        return _normalized_registration_identifier(value)

    @model_validator(mode="after")
    def hashes_are_closed(self) -> JiangsuRegistryIdentifierDiscoveryResultV1:
        document = _allowlisted_identifier_document(
            legal_name=self.legal_name,
            registration_identifier=self.registration_identifier,
            jurisdiction=self.jurisdiction,
            operating_status=self.operating_status,
            registry_status_label=self.registry_status_label,
            registered_on=self.registered_on,
        )
        if canonical_sha256(document) != self.identifier_document_hash:
            raise ValueError("registry identifier allowlist hash mismatch")
        unsigned = self.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac", "result_hash"},
        )
        if canonical_sha256(unsigned) != self.provider_receipt_payload_hash:
            raise ValueError("registry identifier receipt payload hash mismatch")
        if canonical_sha256(self.model_dump(mode="json", exclude={"result_hash"})) != (
            self.result_hash
        ):
            raise ValueError("registry identifier result hash mismatch")
        return self


class JiangsuRegistryIdentifierDiscoveryProviderV1(JiangsuOfficialRegistryProviderV1):
    """Two bounded GETs; the query contains the derived full legal name only."""

    @staticmethod
    def _query_parameters(
        request: JiangsuRegistryIdentifierDiscoveryRequestV1,
    ) -> tuple[tuple[str, str], ...]:
        return (
            ("pageSize", "50"),
            ("currPage", "1"),
            ("webQueryCondition[0].fieldTitle", "企业名称"),
            ("webQueryCondition[0].fieldDBName", "QYMC"),
            ("webQueryCondition[0].fieldQueryValue", request.legal_name),
        )

    def fetch(
        self,
        request: JiangsuRegistryIdentifierDiscoveryRequestV1,
    ) -> JiangsuRegistryIdentifierDiscoveryResultV1:
        try:
            request = JiangsuRegistryIdentifierDiscoveryRequestV1.model_validate_json(
                request.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "JIANGSU_REGISTRY_IDENTIFIER_REQUEST_INVALID",
                "registry identifier request failed validation",
            ) from None
        request_hash = canonical_sha256(request)
        self._client.cookies.clear()
        try:
            index_response = self._client.get(JIANGSU_OFFICIAL_REGISTRY_INDEX_URL)
            self._read_response(
                index_response,
                limit=self._max_index_bytes,
                code="JIANGSU_REGISTRY_IDENTIFIER_INDEX",
            )
            query_response = self._client.get(
                JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
                params=self._query_parameters(request),
                headers={
                    "Accept": "*/*",
                    "Referer": JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            body = self._read_response(
                query_response,
                limit=self._max_response_bytes,
                code="JIANGSU_REGISTRY_IDENTIFIER_QUERY",
            )
        except LiveProviderError:
            raise
        except httpx.HTTPError as exc:
            raise LiveProviderError(
                "JIANGSU_REGISTRY_IDENTIFIER_UNAVAILABLE",
                "official registry identifier lookup is unavailable",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from exc
        finally:
            self._client.cookies.clear()
        try:
            text = body.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise safety_error(
                "JIANGSU_REGISTRY_IDENTIFIER_ENCODING_INVALID",
                "registry identifier response encoding is invalid",
            ) from None
        if _BLOCKED_RESPONSE.search(text):
            raise safety_error(
                "JIANGSU_REGISTRY_IDENTIFIER_ACCESS_CHALLENGE_BLOCKED",
                "registry identifier lookup requires an unsupported challenge",
            )
        parser = _RegistryTableParser()
        try:
            parser.feed(text)
            parser.close()
        except Exception:
            raise safety_error(
                "JIANGSU_REGISTRY_IDENTIFIER_HTML_INVALID",
                "registry identifier table could not be parsed",
            ) from None
        rows = [row for row in parser.rows if row]
        records = rows[1:] if rows and rows[0] == _TABLE_HEADER else rows
        if (
            not records
            or any(len(row) != len(_TABLE_HEADER) for row in records)
            or len(records) != 1
        ):
            raise safety_error(
                "JIANGSU_REGISTRY_IDENTIFIER_CARDINALITY_INVALID",
                "name-only registry lookup did not return one exact row",
            )
        legal_name, registration_identifier, registered_on_text, status_label = records[0]
        if legal_name != request.legal_name:
            raise safety_error(
                "JIANGSU_REGISTRY_IDENTIFIER_NAME_MISMATCH",
                "registry identifier row does not match the derived legal name",
            )
        try:
            registration_identifier = _normalized_registration_identifier(registration_identifier)
        except ValueError:
            raise safety_error(
                "JIANGSU_REGISTRY_IDENTIFIER_USCC_INVALID",
                "registry identifier row contains an invalid USCC",
            ) from None
        if status_label in _ACTIVE_STATUSES:
            operating_status = "ACTIVE"
        elif status_label in _INACTIVE_STATUSES:
            operating_status = "INACTIVE"
        else:
            operating_status = "UNKNOWN"
        registered_on = None
        if registered_on_text:
            if _REGISTRATION_DATE.fullmatch(registered_on_text) is None:
                raise safety_error(
                    "JIANGSU_REGISTRY_IDENTIFIER_DATE_INVALID",
                    "registry identifier registration date is invalid",
                )
            try:
                registered_on = date.fromisoformat(registered_on_text)
            except ValueError:
                raise safety_error(
                    "JIANGSU_REGISTRY_IDENTIFIER_DATE_INVALID",
                    "registry identifier registration date is invalid",
                ) from None
        captured_at = self._now().astimezone(UTC)
        identifier_document = _allowlisted_identifier_document(
            legal_name=legal_name,
            registration_identifier=registration_identifier,
            jurisdiction=request.jurisdiction,
            operating_status=operating_status,
            registry_status_label=status_label,
            registered_on=registered_on,
        )
        values = {
            **request.model_dump(
                mode="json",
                exclude={"contract_version", "request_nonce"},
            ),
            "request_hash": request_hash,
            "registration_identifier": registration_identifier,
            "operating_status": operating_status,
            "registry_status_label": status_label,
            "registered_on": registered_on,
            "identifier_document_hash": canonical_sha256(identifier_document),
            "captured_at": captured_at,
            "receipt_key_id": self._receipt_key_id,
            "receipt_key_version": self._receipt_key_version,
        }
        unsigned_document = JiangsuRegistryIdentifierDiscoveryResultV1.model_construct(
            **values,
            provider_receipt_payload_hash="sha256:" + "0" * 64,
            provider_receipt_hmac="hmac-sha256:" + "0" * 64,
            result_hash="sha256:" + "0" * 64,
        ).model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac", "result_hash"},
        )
        payload_hash = canonical_sha256(unsigned_document)
        receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_key,
                _RECEIPT_DOMAIN + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        typed_with_receipt = {
            **values,
            "provider_receipt_payload_hash": payload_hash,
            "provider_receipt_hmac": receipt_hmac,
        }
        result_document = JiangsuRegistryIdentifierDiscoveryResultV1.model_construct(
            **typed_with_receipt,
            result_hash="sha256:" + "0" * 64,
        ).model_dump(mode="json", exclude={"result_hash"})
        return JiangsuRegistryIdentifierDiscoveryResultV1(
            **typed_with_receipt,
            result_hash=canonical_sha256(result_document),
        )

    def verify_receipt(
        self,
        result: JiangsuRegistryIdentifierDiscoveryResultV1,
    ) -> bool:
        try:
            result = JiangsuRegistryIdentifierDiscoveryResultV1.model_validate_json(
                result.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            result.receipt_key_id != self._receipt_key_id
            or result.receipt_key_version != self._receipt_key_version
        ):
            return False
        expected = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_key,
                _RECEIPT_DOMAIN + result.provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(expected, result.provider_receipt_hmac)


__all__ = [
    "JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_CONTRACT_VERSION",
    "JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_ID",
    "JIANGSU_REGISTRY_IDENTIFIER_DISCOVERY_PROVIDER_VERSION",
    "JiangsuRegistryIdentifierDiscoveryProviderV1",
    "JiangsuRegistryIdentifierDiscoveryRequestV1",
    "JiangsuRegistryIdentifierDiscoveryResultV1",
]
