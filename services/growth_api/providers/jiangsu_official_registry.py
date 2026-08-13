"""Exact, read-only Jiangsu public corporate-registry lookup.

The provincial public credit portal exposes a bounded company search table.
This adapter performs the same two public GET requests as the browser UI: it
first establishes a process-local anonymous session and then queries one exact
legal-name/USCC pair.  Only the four allowlisted table fields are parsed; raw
HTML, cookies, contact data, and unrelated rows never enter a DTO, hash,
exception, Temporal history, or PostgreSQL ledger.

The result is deliberately a *partial* identity authority.  It can prove the
legal name, unified social credit code, current registry status, and the
provider's CN-JS jurisdiction.  It does not prove an official website, account
type, procurement relationship, technical fit, buyer signal, or send right.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
from collections.abc import Callable
from datetime import UTC, date, datetime
from html.parser import HTMLParser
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

from .contracts import ContentHash, Identifier, StrictProviderDTO, canonical_sha256
from .errors import (
    LiveProviderError,
    LiveProviderErrorCategory,
    input_error,
    safety_error,
)
from .pii_safety import contains_personal_data, is_valid_cn_unified_social_credit_code

JIANGSU_OFFICIAL_REGISTRY_PROVIDER_ID = "jiangsu-public-credit-registry-v1"
JIANGSU_OFFICIAL_REGISTRY_PROVIDER_VERSION = "ucc-exact-company-table-v1"
JIANGSU_OFFICIAL_REGISTRY_CONTRACT_VERSION = "jiangsu-official-registry-contract-v1"
JIANGSU_OFFICIAL_REGISTRY_INDEX_URL = (
    "https://credit.jiangsu.gov.cn/credit/credit/p/common/ucc/webIndex.do"
)
JIANGSU_OFFICIAL_REGISTRY_QUERY_URL = (
    "https://credit.jiangsu.gov.cn/credit/credit/p/common/ucc/webPageList.do"
)
JIANGSU_OFFICIAL_REGISTRY_JURISDICTION = "CN-JS"

_RECEIPT_DOMAIN = b"showra-jiangsu-official-registry-v1\0"
_CORPORATE_SUFFIX = re.compile(r"(?:股份有限公司|有限责任公司|集团有限公司|有限公司)$")
_REGISTRATION_DATE = re.compile(r"^20\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])$")
_BLOCKED_RESPONSE = re.compile(
    r"(?:验证码|captcha|访问过于频繁|password|type\s*=\s*[\"']password)",
    re.IGNORECASE,
)
_SAFE_CONTENT_TYPES = ("text/html", "application/xhtml+xml")
_TABLE_HEADER = ("企业名称", "统一社会信用代码", "工商注册登记日期", "企业状态")
_ACTIVE_STATUSES = frozenset({"在业", "存续"})
_INACTIVE_STATUSES = frozenset({"注销", "吊销", "撤销", "迁出", "清算"})


class _RegistryTableParser(HTMLParser):
    """Extract text cells without retaining markup or response bytes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[tuple[str, ...]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        normalized = tag.lower()
        if normalized == "tr":
            self._row = []
        elif normalized in {"th", "td"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        normalized = tag.lower()
        if normalized in {"th", "td"} and self._cell is not None:
            value = " ".join("".join(self._cell).split())
            if len(value) > 500:
                value = value[:501]
            if self._row is not None:
                self._row.append(value)
            self._cell = None
        elif normalized == "tr" and self._row is not None:
            self.rows.append(tuple(self._row))
            self._row = None
            self._cell = None


def _normalized_legal_name(value: str) -> str:
    normalized = "".join(unicodedata.normalize("NFKC", value).split())
    if (
        normalized != value
        or not 6 <= len(value) <= 200
        or _CORPORATE_SUFFIX.search(value) is None
        or contains_personal_data(value)
        or any(unicodedata.category(character).startswith("C") for character in value)
    ):
        raise ValueError("legal_name must be one explicit public corporate legal name")
    return value


def _normalized_registration_identifier(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip().upper()
    if normalized != value or not is_valid_cn_unified_social_credit_code(value):
        raise ValueError("registration_identifier must be one valid uppercase USCC")
    return value


def _allowlisted_registry_document(
    *,
    legal_name: str,
    registration_identifier: str,
    jurisdiction: str,
    operating_status: str,
    registry_status_label: str,
    registered_on: date | None,
) -> dict[str, str | None]:
    return {
        "schema_version": "showra.jiangsu-official-registry-allowlist.v1",
        "legal_name": legal_name,
        "registration_identifier": registration_identifier,
        "jurisdiction": jurisdiction,
        "operating_status": operating_status,
        "registry_status_label": registry_status_label,
        "registered_on": registered_on.isoformat() if registered_on is not None else None,
    }


class JiangsuOfficialRegistryRequestV1(StrictProviderDTO):
    contract_version: Literal["jiangsu-official-registry-execution-v1"] = (
        "jiangsu-official-registry-execution-v1"
    )
    registry_attempt_ref: Identifier
    provider_binding_ref: Identifier
    legal_name: Annotated[StrictStr, Field(min_length=6, max_length=200)]
    registration_identifier: Annotated[StrictStr, Field(min_length=18, max_length=18)]
    jurisdiction: Literal["CN-JS"] = JIANGSU_OFFICIAL_REGISTRY_JURISDICTION
    request_nonce: ContentHash

    @field_validator("legal_name")
    @classmethod
    def exact_corporate_name(cls, value: str) -> str:
        return _normalized_legal_name(value)

    @field_validator("registration_identifier")
    @classmethod
    def exact_uscc(cls, value: str) -> str:
        return _normalized_registration_identifier(value)


class JiangsuOfficialRegistryResultV1(StrictProviderDTO):
    contract_version: Literal["jiangsu-official-registry-contract-v1"] = (
        JIANGSU_OFFICIAL_REGISTRY_CONTRACT_VERSION
    )
    provider_id: Literal["jiangsu-public-credit-registry-v1"] = (
        JIANGSU_OFFICIAL_REGISTRY_PROVIDER_ID
    )
    provider_version: Literal["ucc-exact-company-table-v1"] = (
        JIANGSU_OFFICIAL_REGISTRY_PROVIDER_VERSION
    )
    endpoint_origin: Literal["https://credit.jiangsu.gov.cn/"] = "https://credit.jiangsu.gov.cn/"
    registry_attempt_ref: Identifier
    provider_binding_ref: Identifier
    request_hash: ContentHash
    legal_name: Annotated[StrictStr, Field(min_length=6, max_length=200)]
    registration_identifier: Annotated[StrictStr, Field(min_length=18, max_length=18)]
    jurisdiction: Literal["CN-JS"] = JIANGSU_OFFICIAL_REGISTRY_JURISDICTION
    operating_status: Literal["ACTIVE", "INACTIVE", "UNKNOWN"]
    registry_status_label: Annotated[StrictStr, Field(min_length=1, max_length=32)]
    registered_on: date | None
    evidence_level: Literal["OFFICIAL_REGISTRY_RECORD"] = "OFFICIAL_REGISTRY_RECORD"
    verified_fact_codes: tuple[
        Literal["LEGAL_NAME"],
        Literal["REGISTRATION_IDENTIFIER"],
        Literal["OPERATING_STATUS"],
        Literal["JURISDICTION"],
    ] = (
        "LEGAL_NAME",
        "REGISTRATION_IDENTIFIER",
        "OPERATING_STATUS",
        "JURISDICTION",
    )
    semantic_grants: tuple[()] = ()
    official_domain: Literal[None] = None
    registry_document_hash: ContentHash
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
    def hashes_are_closed(self) -> JiangsuOfficialRegistryResultV1:
        document = _allowlisted_registry_document(
            legal_name=self.legal_name,
            registration_identifier=self.registration_identifier,
            jurisdiction=self.jurisdiction,
            operating_status=self.operating_status,
            registry_status_label=self.registry_status_label,
            registered_on=self.registered_on,
        )
        if canonical_sha256(document) != self.registry_document_hash:
            raise ValueError("registry allowlist hash mismatch")
        unsigned = self.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac", "result_hash"},
        )
        if canonical_sha256(unsigned) != self.provider_receipt_payload_hash:
            raise ValueError("registry receipt payload hash mismatch")
        if canonical_sha256(self.model_dump(mode="json", exclude={"result_hash"})) != (
            self.result_hash
        ):
            raise ValueError("registry result hash mismatch")
        return self


class JiangsuOfficialRegistryProviderV1:
    """One bounded anonymous session and one exact company-table request."""

    def __init__(
        self,
        *,
        receipt_hmac_key: bytes | str,
        receipt_key_id: str,
        receipt_key_version: str,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
        timeout_seconds: int = 20,
        max_index_bytes: int = 512_000,
        max_response_bytes: int = 128_000,
    ) -> None:
        key = (
            receipt_hmac_key.encode("utf-8")
            if isinstance(receipt_hmac_key, str)
            else receipt_hmac_key
        )
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("receipt_hmac_key must contain at least 32 bytes")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", receipt_key_id):
            raise ValueError("receipt_key_id is invalid")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", receipt_key_version):
            raise ValueError("receipt_key_version is invalid")
        if (
            not 1 <= timeout_seconds <= 60
            or not 16_384 <= max_index_bytes <= 1_000_000
            or not 4_096 <= max_response_bytes <= 512_000
        ):
            raise ValueError("registry response bounds are invalid")
        self._receipt_key = bytes(key)
        self._receipt_key_id = receipt_key_id
        self._receipt_key_version = receipt_key_version
        self._now = now or (lambda: datetime.now(UTC))
        self._max_index_bytes = max_index_bytes
        self._max_response_bytes = max_response_bytes
        self._client = httpx.Client(
            transport=transport,
            timeout=float(timeout_seconds),
            trust_env=False,
            follow_redirects=False,
            headers={
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Encoding": "identity",
                "User-Agent": "ShowraGrowth-JiangsuPublicRegistry/1.0",
            },
        )

    def close(self) -> None:
        self._client.cookies.clear()
        self._client.close()

    def __enter__(self) -> JiangsuOfficialRegistryProviderV1:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    @staticmethod
    def _read_response(response: httpx.Response, *, limit: int, code: str) -> bytes:
        if 300 <= response.status_code < 400:
            raise safety_error(f"{code}_REDIRECT_FORBIDDEN", "registry redirect is forbidden")
        if response.status_code != 200:
            raise LiveProviderError(
                f"{code}_HTTP_ERROR",
                "official registry returned a non-success status",
                category=(
                    LiveProviderErrorCategory.UPSTREAM_TRANSIENT
                    if response.status_code >= 500
                    else LiveProviderErrorCategory.UPSTREAM_PERMANENT
                ),
                retryable=response.status_code >= 500,
                status_code=response.status_code,
            )
        content_type = response.headers.get("content-type", "").lower()
        if not any(content_type.startswith(value) for value in _SAFE_CONTENT_TYPES):
            raise safety_error(f"{code}_CONTENT_TYPE_REJECTED", "registry content type is invalid")
        body = response.content
        if not body or len(body) > limit:
            raise safety_error(f"{code}_BODY_INVALID", "registry response size is invalid")
        return body

    @staticmethod
    def _query_parameters(request: JiangsuOfficialRegistryRequestV1) -> tuple[tuple[str, str], ...]:
        return (
            ("pageSize", "50"),
            ("currPage", "1"),
            ("webQueryCondition[0].fieldTitle", "企业名称"),
            ("webQueryCondition[0].fieldDBName", "QYMC"),
            ("webQueryCondition[0].fieldQueryValue", request.legal_name),
            ("webQueryCondition[1].fieldTitle", "统一社会信用代码"),
            ("webQueryCondition[1].fieldDBName", "QYZCH"),
            (
                "webQueryCondition[1].fieldQueryValue",
                request.registration_identifier,
            ),
        )

    def fetch(
        self,
        request: JiangsuOfficialRegistryRequestV1,
    ) -> JiangsuOfficialRegistryResultV1:
        try:
            request = JiangsuOfficialRegistryRequestV1.model_validate_json(
                request.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "JIANGSU_REGISTRY_REQUEST_INVALID",
                "official registry request failed validation",
            ) from None
        request_hash = canonical_sha256(request.model_dump(mode="json"))
        self._client.cookies.clear()
        try:
            index_response = self._client.get(JIANGSU_OFFICIAL_REGISTRY_INDEX_URL)
            self._read_response(
                index_response,
                limit=self._max_index_bytes,
                code="JIANGSU_REGISTRY_INDEX",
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
                code="JIANGSU_REGISTRY_QUERY",
            )
        except LiveProviderError:
            raise
        except httpx.HTTPError as exc:
            raise LiveProviderError(
                "JIANGSU_REGISTRY_UNAVAILABLE",
                "official registry is unavailable",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from exc
        finally:
            self._client.cookies.clear()
        try:
            text = body.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise safety_error(
                "JIANGSU_REGISTRY_ENCODING_INVALID",
                "official registry response encoding is invalid",
            ) from None
        if _BLOCKED_RESPONSE.search(text):
            raise safety_error(
                "JIANGSU_REGISTRY_ACCESS_CHALLENGE_BLOCKED",
                "official registry requires an unsupported access challenge",
            )
        parser = _RegistryTableParser()
        try:
            parser.feed(text)
            parser.close()
        except Exception:
            raise safety_error(
                "JIANGSU_REGISTRY_HTML_INVALID",
                "official registry table could not be parsed",
            ) from None
        rows = [row for row in parser.rows if row]
        if not rows:
            raise safety_error(
                "JIANGSU_REGISTRY_TABLE_SCHEMA_INVALID",
                "official registry table schema changed",
            )
        # The live endpoint returns a headerless four-cell fragment, while its
        # browser template and captured fixtures may include the same explicit
        # header row.  These are the only two accepted shapes; field order is
        # then closed again by the exact legal-name/USCC checks below plus the
        # strict date/status projections.
        records = rows[1:] if rows[0] == _TABLE_HEADER else rows
        if any(len(row) != len(_TABLE_HEADER) for row in records):
            raise safety_error(
                "JIANGSU_REGISTRY_TABLE_SCHEMA_INVALID",
                "official registry table schema changed",
            )
        if len(records) != 1:
            raise safety_error(
                "JIANGSU_REGISTRY_CARDINALITY_INVALID",
                "official registry exact query did not return one company",
            )
        legal_name, registration_identifier, registered_on_text, status_label = records[0]
        if (
            legal_name != request.legal_name
            or registration_identifier != request.registration_identifier
        ):
            raise safety_error(
                "JIANGSU_REGISTRY_IDENTITY_MISMATCH",
                "official registry row does not match the exact query",
            )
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
                    "JIANGSU_REGISTRY_DATE_INVALID",
                    "official registry registration date is invalid",
                )
            try:
                registered_on = date.fromisoformat(registered_on_text)
            except ValueError:
                raise safety_error(
                    "JIANGSU_REGISTRY_DATE_INVALID",
                    "official registry registration date is invalid",
                ) from None
        captured_at = self._now().astimezone(UTC)
        registry_document = _allowlisted_registry_document(
            legal_name=legal_name,
            registration_identifier=registration_identifier,
            jurisdiction=request.jurisdiction,
            operating_status=operating_status,
            registry_status_label=status_label,
            registered_on=registered_on,
        )
        values = {
            "registry_attempt_ref": request.registry_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_hash": request_hash,
            "legal_name": legal_name,
            "registration_identifier": registration_identifier,
            "jurisdiction": request.jurisdiction,
            "operating_status": operating_status,
            "registry_status_label": status_label,
            "registered_on": registered_on,
            "registry_document_hash": canonical_sha256(registry_document),
            "captured_at": captured_at,
            "receipt_key_id": self._receipt_key_id,
            "receipt_key_version": self._receipt_key_version,
        }
        # ``model_construct`` is used only to obtain the canonical JSON shape
        # (including Literal defaults) before the receipt hashes exist.  The
        # final object below goes through every strict field/hash validator.
        unsigned_document = JiangsuOfficialRegistryResultV1.model_construct(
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
        result_document = JiangsuOfficialRegistryResultV1.model_construct(
            **typed_with_receipt,
            result_hash="sha256:" + "0" * 64,
        ).model_dump(mode="json", exclude={"result_hash"})
        return JiangsuOfficialRegistryResultV1(
            **typed_with_receipt,
            result_hash=canonical_sha256(result_document),
        )

    def verify_receipt(self, result: JiangsuOfficialRegistryResultV1) -> bool:
        try:
            result = JiangsuOfficialRegistryResultV1.model_validate_json(result.model_dump_json())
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
    "JIANGSU_OFFICIAL_REGISTRY_CONTRACT_VERSION",
    "JIANGSU_OFFICIAL_REGISTRY_INDEX_URL",
    "JIANGSU_OFFICIAL_REGISTRY_JURISDICTION",
    "JIANGSU_OFFICIAL_REGISTRY_PROVIDER_ID",
    "JIANGSU_OFFICIAL_REGISTRY_PROVIDER_VERSION",
    "JIANGSU_OFFICIAL_REGISTRY_QUERY_URL",
    "JiangsuOfficialRegistryProviderV1",
    "JiangsuOfficialRegistryRequestV1",
    "JiangsuOfficialRegistryResultV1",
]
