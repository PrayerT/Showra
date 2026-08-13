"""Bounded CNInfo issuer-profile lookup for resolving security short names.

This adapter is transport/provenance only.  ``ORGNAME`` may become a canonical
legal-name hint, but the profile is not an official registry record and grants
no registration identifier, operating status, domain ownership, or buyer fact.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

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
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error
from .official_disclosure_lookup import OfficialDisclosureDiscoveryTargetV1
from .pii_safety import contains_personal_data

CNINFO_ISSUER_PROFILE_CONTRACT_VERSION = "cninfo-issuer-profile-contract-v1"
CNINFO_ISSUER_PROFILE_PROVIDER_ID = "cninfo-official-issuer-profile-v1"
CNINFO_ISSUER_PROFILE_PROVIDER_VERSION = "company-overview-json-v1"
CNINFO_ISSUER_PROFILE_ENDPOINT = (
    "https://www.cninfo.com.cn/data20/companyOverview/getCompanyIntroduction"
)
CNINFO_ISSUER_PROFILE_REFERER_TEMPLATE = (
    "https://www.cninfo.com.cn/new/disclosure/stock?stockCode={security_code}"
    "&orgId={organization_id}&sjstsBond=false"
)
CNINFO_ISSUER_PROFILE_EVIDENCE_LEVEL = "ISSUER_PROFILE_ORIGIN_ONLY"

_RECEIPT_DOMAIN = b"showra-cninfo-issuer-profile-v1\0"
_IDENTIFIER_HEX_TRANSLATION = str.maketrans("0123456789", "ghijklmnop")
_CORPORATE_SUFFIX = re.compile(r"(?:股份有限公司|有限责任公司|集团有限公司|有限公司)$")
_BLOCKED_BODY = re.compile(
    r"(?:验证码|captcha|登录|login|sign[ -]?in|访问过于频繁)",
    re.IGNORECASE,
)
_DOMAIN = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_PROVINCE_REGIONS = {
    "北京": "CN-BJ",
    "天津": "CN-TJ",
    "河北": "CN-HE",
    "山西": "CN-SX",
    "内蒙古": "CN-NM",
    "辽宁": "CN-LN",
    "吉林": "CN-JL",
    "黑龙江": "CN-HL",
    "上海": "CN-SH",
    "江苏": "CN-JS",
    "浙江": "CN-ZJ",
    "安徽": "CN-AH",
    "福建": "CN-FJ",
    "江西": "CN-JX",
    "山东": "CN-SD",
    "河南": "CN-HA",
    "湖北": "CN-HB",
    "湖南": "CN-HN",
    "广东": "CN-GD",
    "广西": "CN-GX",
    "海南": "CN-HI",
    "重庆": "CN-CQ",
    "四川": "CN-SC",
    "贵州": "CN-GZ",
    "云南": "CN-YN",
    "西藏": "CN-XZ",
    "陕西": "CN-SN",
    "甘肃": "CN-GS",
    "青海": "CN-QH",
    "宁夏": "CN-NX",
    "新疆": "CN-XJ",
}


def cninfo_issuer_profile_target_document_v1(
    target: OfficialDisclosureDiscoveryTargetV1,
) -> dict[str, str]:
    """Freeze a discovery target without persisting its exact PDF URI."""

    if not isinstance(target, OfficialDisclosureDiscoveryTargetV1):
        raise TypeError("target must be OfficialDisclosureDiscoveryTargetV1")
    return {
        "schema_version": "showra.cninfo-issuer-profile-target.v1",
        "discovery_candidate_ref": target.candidate_ref,
        "security_code": target.security_code,
        "cninfo_organization_id": target.cninfo_organization_id,
        "issuer_name_hint": target.issuer_name_hint,
        "announcement_id": target.announcement_id,
        "lookup_receipt_ref": target.lookup_receipt_ref,
        "lookup_receipt_payload_hash": target.lookup_receipt_payload_hash,
        "source_locator_hash": target.source_locator_hash,
    }


def cninfo_issuer_profile_target_hash_v1(
    target: OfficialDisclosureDiscoveryTargetV1,
) -> str:
    return canonical_sha256(cninfo_issuer_profile_target_document_v1(target))


def cninfo_issuer_profile_target_ref_v1(
    target: OfficialDisclosureDiscoveryTargetV1,
) -> str:
    digest = cninfo_issuer_profile_target_hash_v1(target).removeprefix("sha256:")
    return f"cninfo-profile-target:{digest}"


def cninfo_issuer_profile_candidate_ref_v1(
    target: OfficialDisclosureDiscoveryTargetV1,
) -> str:
    digest = target.candidate_ref.rsplit(":", 1)[-1]
    return f"cninfo-candidate:{digest.translate(_IDENTIFIER_HEX_TRANSLATION)}"


def _allowlisted_profile_projection(
    *,
    legal_name: str,
    security_short_name: str,
    security_code: str,
    market: str,
    geographic_region: str,
    official_domain_hint: str | None,
    business_classification: str | None,
) -> dict[str, str | None]:
    """Return the only CNInfo profile fields admitted to a durable hash."""

    return {
        "schema_version": "showra.cninfo-issuer-profile-allowlist.v1",
        "legal_name": legal_name,
        "security_short_name": security_short_name,
        "security_code": security_code,
        "market": market,
        "geographic_region": geographic_region,
        "official_domain_hint": official_domain_hint,
        "business_classification": business_classification,
    }


class CninfoIssuerProfileRequestV1(StrictProviderDTO):
    contract_version: Literal["cninfo-issuer-profile-execution-v1"] = (
        "cninfo-issuer-profile-execution-v1"
    )
    profile_attempt_ref: Identifier
    parent_search_attempt_ref: Identifier
    provider_binding_ref: Identifier
    target_ref: Identifier
    target_hash: ContentHash
    canonical_candidate_ref: Identifier
    security_code: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9]{1,16}$")]
    cninfo_organization_id: Annotated[
        StrictStr,
        Field(pattern=r"^[A-Za-z0-9]{1,32}$"),
    ]
    issuer_name_hint: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    geographic_regions: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    request_nonce: ContentHash

    @field_validator("issuer_name_hint")
    @classmethod
    def short_name_is_public_corporate_text(cls, value: str) -> str:
        normalized = " ".join(unicodedata.normalize("NFKC", value).split())
        if (
            normalized != value
            or contains_personal_data(value)
            or any(unicodedata.category(character).startswith("C") for character in value)
        ):
            raise ValueError("issuer short name is unsafe")
        return value

    @field_validator("geographic_regions")
    @classmethod
    def regions_are_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("issuer-profile regions must be unique")
        return value


class CninfoIssuerProfileResultV1(StrictProviderDTO):
    contract_version: Literal["cninfo-issuer-profile-contract-v1"] = (
        CNINFO_ISSUER_PROFILE_CONTRACT_VERSION
    )
    provider_id: Literal["cninfo-official-issuer-profile-v1"] = CNINFO_ISSUER_PROFILE_PROVIDER_ID
    provider_version: Literal["company-overview-json-v1"] = CNINFO_ISSUER_PROFILE_PROVIDER_VERSION
    endpoint_origin: Literal["https://www.cninfo.com.cn/"] = "https://www.cninfo.com.cn/"
    profile_attempt_ref: Identifier
    parent_search_attempt_ref: Identifier
    provider_binding_ref: Identifier
    target_ref: Identifier
    target_hash: ContentHash
    canonical_candidate_ref: Identifier
    request_hash: ContentHash
    security_code: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9]{1,16}$")]
    cninfo_organization_id: Annotated[
        StrictStr,
        Field(pattern=r"^[A-Za-z0-9]{1,32}$"),
    ]
    issuer_name_hint: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    legal_name: Annotated[StrictStr, Field(min_length=6, max_length=200)]
    security_short_name: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    market: Annotated[StrictStr, Field(min_length=1, max_length=32)]
    geographic_region: Identifier
    official_domain_hint: Annotated[StrictStr, Field(min_length=4, max_length=253)] | None
    business_classification: Annotated[StrictStr, Field(min_length=1, max_length=160)] | None
    evidence_level: Literal["ISSUER_PROFILE_ORIGIN_ONLY"] = CNINFO_ISSUER_PROFILE_EVIDENCE_LEVEL
    semantic_grants: tuple[()] = ()
    allowlisted_profile_hash: ContentHash
    captured_at: AwareDatetime
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    cookies_persisted: Literal[False] = False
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
    def legal_name_is_explicit_and_complete(cls, value: str) -> str:
        normalized = "".join(unicodedata.normalize("NFKC", value).split())
        if (
            normalized != value
            or not _CORPORATE_SUFFIX.search(value)
            or contains_personal_data(value)
            or any(unicodedata.category(character).startswith("C") for character in value)
        ):
            raise ValueError("ORGNAME is not one explicit complete corporate legal name")
        return value

    @model_validator(mode="after")
    def receipt_and_result_are_closed(self) -> CninfoIssuerProfileResultV1:
        projection = _allowlisted_profile_projection(
            legal_name=self.legal_name,
            security_short_name=self.security_short_name,
            security_code=self.security_code,
            market=self.market,
            geographic_region=self.geographic_region,
            official_domain_hint=self.official_domain_hint,
            business_classification=self.business_classification,
        )
        if canonical_sha256(projection) != self.allowlisted_profile_hash:
            raise ValueError("issuer-profile allowlisted projection hash mismatch")
        unsigned = self.model_dump(
            mode="json",
            exclude={
                "provider_receipt_payload_hash",
                "provider_receipt_hmac",
                "result_hash",
            },
        )
        if canonical_sha256(unsigned) != self.provider_receipt_payload_hash:
            raise ValueError("issuer-profile receipt payload hash mismatch")
        result_document = self.model_dump(mode="json", exclude={"result_hash"})
        if canonical_sha256(result_document) != self.result_hash:
            raise ValueError("issuer-profile result hash mismatch")
        return self


class CninfoIssuerProfileProviderV1:
    """One exact JSON request; cookies are process-local and discarded."""

    def __init__(
        self,
        *,
        receipt_hmac_key: bytes | str,
        receipt_key_id: str,
        receipt_key_version: str,
        company_detail_referer_template: str = (CNINFO_ISSUER_PROFILE_REFERER_TEMPLATE),
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
        timeout_seconds: int = 20,
        max_response_bytes: int = 256_000,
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
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}",
            receipt_key_version,
        ):
            raise ValueError("receipt_key_version is invalid")
        if (
            not company_detail_referer_template.startswith("https://www.cninfo.com.cn/")
            or company_detail_referer_template.count("{security_code}") != 1
            or company_detail_referer_template.count("{organization_id}") != 1
        ):
            raise ValueError("company_detail_referer_template is not exact")
        if not 1 <= timeout_seconds <= 60 or not 1_024 <= max_response_bytes <= 1_000_000:
            raise ValueError("issuer-profile response bounds are invalid")
        self._receipt_key = bytes(key)
        self._receipt_key_id = receipt_key_id
        self._receipt_key_version = receipt_key_version
        self._referer_template = company_detail_referer_template
        self._now = now or (lambda: datetime.now(UTC))
        self._max_response_bytes = max_response_bytes
        self._client = httpx.Client(
            transport=transport,
            timeout=float(timeout_seconds),
            trust_env=False,
            follow_redirects=False,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Accept-Encoding": "identity",
                "User-Agent": "ShowraGrowth-CNInfoIssuerProfile/1.0",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> CninfoIssuerProfileProviderV1:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def fetch(self, request: CninfoIssuerProfileRequestV1) -> CninfoIssuerProfileResultV1:
        try:
            request = CninfoIssuerProfileRequestV1.model_validate_json(request.model_dump_json())
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_REQUEST_INVALID",
                "issuer-profile request failed validation",
            ) from None
        referer = self._referer_template.format(
            security_code=request.security_code,
            organization_id=request.cninfo_organization_id,
        )
        self._client.cookies.clear()
        try:
            response = self._client.get(
                CNINFO_ISSUER_PROFILE_ENDPOINT,
                params=(("scode", request.security_code),),
                headers={"Referer": referer},
            )
            raw = self._bounded_response(response)
        except LiveProviderError:
            raise
        except httpx.TimeoutException:
            raise LiveProviderError(
                "CNINFO_ISSUER_PROFILE_TIMEOUT",
                "issuer-profile request timed out",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        except httpx.TransportError:
            raise LiveProviderError(
                "CNINFO_ISSUER_PROFILE_TRANSPORT_ERROR",
                "issuer-profile transport failed",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        finally:
            self._client.cookies.clear()
        profile = self._parse_allowlisted_profile(raw)
        if (
            profile["security_short_name"] != request.issuer_name_hint
            or profile["security_code"] != request.security_code
        ):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_NAME_MISMATCH",
                "issuer profile does not exactly match the discovered security",
            )
        geographic_region = profile["geographic_region"]
        if not any(
            geographic_region == covered
            or ("-" not in covered and geographic_region.startswith(covered + "-"))
            for covered in request.geographic_regions
        ):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_REGION_MISMATCH",
                "issuer profile falls outside the frozen Search region",
            )
        captured_at = self._aware_now()
        allowlisted_projection = _allowlisted_profile_projection(**profile)
        unsigned = {
            "contract_version": CNINFO_ISSUER_PROFILE_CONTRACT_VERSION,
            "provider_id": CNINFO_ISSUER_PROFILE_PROVIDER_ID,
            "provider_version": CNINFO_ISSUER_PROFILE_PROVIDER_VERSION,
            "endpoint_origin": "https://www.cninfo.com.cn/",
            "profile_attempt_ref": request.profile_attempt_ref,
            "parent_search_attempt_ref": request.parent_search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "target_ref": request.target_ref,
            "target_hash": request.target_hash,
            "canonical_candidate_ref": request.canonical_candidate_ref,
            "request_hash": canonical_sha256(request),
            "security_code": request.security_code,
            "cninfo_organization_id": request.cninfo_organization_id,
            "issuer_name_hint": request.issuer_name_hint,
            **profile,
            "evidence_level": CNINFO_ISSUER_PROFILE_EVIDENCE_LEVEL,
            "semantic_grants": (),
            "allowlisted_profile_hash": canonical_sha256(allowlisted_projection),
            "captured_at": captured_at,
            "receipt_key_id": self._receipt_key_id,
            "receipt_key_version": self._receipt_key_version,
            "cookies_persisted": False,
            "simulation": False,
            "customer_side_effect_count": 0,
        }
        receipt_hash = canonical_sha256(unsigned)
        receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_key,
                _RECEIPT_DOMAIN + receipt_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        result_document = {
            **unsigned,
            "provider_receipt_payload_hash": receipt_hash,
            "provider_receipt_hmac": receipt_hmac,
        }
        return CninfoIssuerProfileResultV1(
            **result_document,
            result_hash=canonical_sha256(result_document),
        )

    def verify_receipt(self, result: CninfoIssuerProfileResultV1) -> bool:
        try:
            result = CninfoIssuerProfileResultV1.model_validate_json(result.model_dump_json())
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

    def _bounded_response(self, response: httpx.Response) -> bytes:
        if response.status_code in {401, 403} or response.headers.get("www-authenticate"):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_AUTH_REQUIRED",
                "issuer profile unexpectedly requires authentication",
            )
        if 300 <= response.status_code < 400 or response.headers.get("location"):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_REDIRECT_BLOCKED",
                "issuer-profile redirects are forbidden",
            )
        if response.status_code != 200:
            raise LiveProviderError(
                "CNINFO_ISSUER_PROFILE_UPSTREAM_REJECTED",
                "issuer-profile endpoint rejected the bounded request",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=response.status_code >= 500,
                status_code=response.status_code,
            )
        if response.headers.get_list("content-encoding") not in ([], ["identity"]):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_ENCODING_BLOCKED",
                "encoded issuer-profile responses are forbidden",
            )
        content_type = response.headers.get("content-type", "").lower()
        if not content_type.startswith("application/json"):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_CONTENT_TYPE_REJECTED",
                "issuer-profile response is not JSON",
            )
        raw = response.content
        if not raw or len(raw) > self._max_response_bytes:
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_RESPONSE_SIZE_REJECTED",
                "issuer-profile response exceeded its bound",
            )
        if _BLOCKED_BODY.search(raw[:16_384].decode("utf-8", errors="ignore")):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_LOGIN_OR_CAPTCHA_BLOCKED",
                "issuer-profile response contains a login or captcha challenge",
            )
        return raw

    @staticmethod
    def _parse_allowlisted_profile(raw: bytes) -> dict[str, str | None]:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_ENCODING_INVALID",
                "issuer-profile response is not UTF-8",
            ) from None
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_JSON_INVALID",
                "issuer-profile payload is not strict JSON",
            ) from None
        if not isinstance(payload, dict) or set(payload).intersection(
            {"login", "captcha", "error"}
        ):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_PAYLOAD_BLOCKED",
                "issuer-profile payload crossed its admitted shape",
            )
        if payload.get("code") != 200:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_RESULT_REJECTED",
                "issuer-profile response did not return code 200",
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_DATA_MISSING",
                "issuer-profile data object is missing",
            )
        if "total" not in data:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_TOTAL_MISSING",
                "issuer-profile result total is missing",
            )
        if type(data["total"]) is not int:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_TOTAL_TYPE_INVALID",
                "issuer-profile result total has an invalid type",
            )
        if data["total"] != 1:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_TOTAL_CARDINALITY_INVALID",
                "issuer-profile result total must equal one",
            )
        if "count" in data and type(data["count"]) is not int:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_COUNT_TYPE_INVALID",
                "issuer-profile result count has an invalid type",
            )
        if "count" in data and data["count"] != 1:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_COUNT_CARDINALITY_INVALID",
                "issuer-profile result count must equal one",
            )
        records = data.get("records")
        if not isinstance(records, list):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_RECORDS_TYPE_INVALID",
                "issuer-profile records must be a list",
            )
        if len(records) != 1:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_CARDINALITY_INVALID",
                "issuer-profile response must contain exactly one basicInformation row",
            )
        if not isinstance(records[0], dict):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_BASIC_INFORMATION_INVALID",
                "issuer-profile basicInformation row is missing or invalid",
            )
        basic_value = records[0].get("basicInformation")
        if isinstance(basic_value, dict):
            basic = basic_value
        elif (
            isinstance(basic_value, list)
            and len(basic_value) == 1
            and isinstance(basic_value[0], dict)
        ):
            basic = basic_value[0]
        else:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_BASIC_INFORMATION_INVALID",
                "issuer-profile basicInformation row is missing or invalid",
            )
        legal_name = CninfoIssuerProfileProviderV1._required_string(basic, "ORGNAME")
        security_short_name = CninfoIssuerProfileProviderV1._required_string(basic, "ASECNAME")
        security_code = CninfoIssuerProfileProviderV1._required_string(basic, "ASECCODE")
        market = CninfoIssuerProfileProviderV1._required_string(basic, "MARKET")
        registered_address = CninfoIssuerProfileProviderV1._required_string(basic, "F004V")
        try:
            legal_name = CninfoIssuerProfileResultV1.legal_name_is_explicit_and_complete(legal_name)
        except ValueError:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_ORGNAME_INVALID",
                "issuer-profile ORGNAME is not a complete legal name",
            ) from None
        geographic_region = next(
            (
                region
                for province, region in _PROVINCE_REGIONS.items()
                if registered_address.startswith((province, province + "省"))
            ),
            None,
        )
        if geographic_region is None:
            raise input_error(
                "CNINFO_ISSUER_PROFILE_REGION_UNRESOLVED",
                "issuer-profile registered address has no admitted province prefix",
            )
        domain = CninfoIssuerProfileProviderV1._optional_string(basic, "F011V")
        classification = CninfoIssuerProfileProviderV1._optional_string(basic, "F032V")
        return {
            "legal_name": legal_name,
            "security_short_name": security_short_name,
            "security_code": security_code,
            "market": market,
            "geographic_region": geographic_region,
            "official_domain_hint": (
                CninfoIssuerProfileProviderV1._normalized_domain(domain)
                if domain is not None
                else None
            ),
            "business_classification": classification,
        }

    @staticmethod
    def _required_string(source: dict[object, object], key: str) -> str:
        value = source.get(key)
        if (
            not isinstance(value, str)
            or not value
            or value != value.strip()
            or any(unicodedata.category(character).startswith("C") for character in value)
        ):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_ALLOWLIST_FIELD_INVALID",
                "issuer-profile required allowlist field is invalid",
            )
        return value

    @staticmethod
    def _optional_string(source: dict[object, object], key: str) -> str | None:
        value = source.get(key)
        if value in (None, ""):
            return None
        if (
            not isinstance(value, str)
            or value != value.strip()
            or len(value) > 160
            or any(unicodedata.category(character).startswith("C") for character in value)
        ):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_ALLOWLIST_FIELD_INVALID",
                "issuer-profile optional allowlist field is invalid",
            )
        return value

    @staticmethod
    def _normalized_domain(value: str) -> str:
        candidate = value.lower()
        if "://" not in candidate:
            candidate = "https://" + candidate
        split = urlsplit(candidate)
        if (
            split.scheme not in {"http", "https"}
            or split.username is not None
            or split.password is not None
            or split.port is not None
            or split.query
            or split.fragment
            or split.path not in {"", "/"}
            or split.hostname is None
            or not _DOMAIN.fullmatch(split.hostname)
        ):
            raise input_error(
                "CNINFO_ISSUER_PROFILE_DOMAIN_INVALID",
                "issuer-profile domain hint is invalid",
            )
        return split.hostname

    def _aware_now(self) -> datetime:
        value = self._now()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_CLOCK_INVALID",
                "issuer-profile clock must be timezone-aware",
            )
        return value.astimezone(UTC)


__all__ = [
    "CNINFO_ISSUER_PROFILE_CONTRACT_VERSION",
    "CNINFO_ISSUER_PROFILE_ENDPOINT",
    "CNINFO_ISSUER_PROFILE_EVIDENCE_LEVEL",
    "CNINFO_ISSUER_PROFILE_PROVIDER_ID",
    "CNINFO_ISSUER_PROFILE_PROVIDER_VERSION",
    "CNINFO_ISSUER_PROFILE_REFERER_TEMPLATE",
    "CninfoIssuerProfileProviderV1",
    "CninfoIssuerProfileRequestV1",
    "CninfoIssuerProfileResultV1",
    "cninfo_issuer_profile_target_document_v1",
    "cninfo_issuer_profile_target_hash_v1",
    "cninfo_issuer_profile_target_ref_v1",
    "cninfo_issuer_profile_candidate_ref_v1",
]
