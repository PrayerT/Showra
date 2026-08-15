"""火山引擎联网搜索（通用网页索引）的 canonical account-discovery Provider。

把火山引擎 WebSearch 返回的真实网页 Title/Url/Summary/SiteName 归一化为
LiveAccountDiscoveryCandidateObservationV1（UNVERIFIED 企业主体候选），作为
DashScope 之外的第二条「通用网页索引」只读搜索通道，接到同一套 canonical 账本链。

边界：只读检索、候选永久 UNVERIFIED、buyer_signal=UNKNOWN、零下游授权。
legal_name_hint 只从标题/摘要提取完整企业法人名，并由协议契约的
corporate-designator + PII 门确定性校验（代码验证，不是模型幻觉）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import ValidationError

from .contracts import (
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from .doubao_web_search import (
    DOUBAO_WEB_SEARCH_PROVIDER_ID,
    DOUBAO_WEB_SEARCH_SOURCE_ID,
    DoubaoWebSearchError,
    DoubaoWebSearchProvider,
)
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error
from .http_safety import require_safe_source_url, sanitize_search_text
from .live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
    LiveAccountDiscoveryCandidateObservationV1,
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryRejectionReasonCountV1,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceRefV1,
    LiveAccountDiscoverySourceTypeV2,
)
from .live_search_contracts import (
    LiveBuyerSignalType,
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
    aware_datetime,
)
from .pii_safety import (
    contains_personal_data,
    is_valid_cn_unified_social_credit_code,
)

DOUBAO_ACCOUNT_DISCOVERY_TERMS_URI = "https://www.volcengine.com/article/38309"

_PROVIDER_VERSION = "account-discovery-v1"
_ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN_V2 = b"showra-live-doubao-account-discovery-result-v2:"
_SOURCE_LOCATOR_HMAC_DOMAIN = b"showra-live-doubao-source-locator-v1:"

_LEGAL_ENTITY = re.compile(
    r"[\u4e00-\u9fffA-Za-z0-9（）()·&\-]{2,80}"
    r"(?:股份有限公司|有限责任公司|集团有限公司|有限公司)"
)
_LEGAL_NAME_PREFIX = re.compile(
    r"^(?:关于|采购人|招标人|采购单位|需求单位|项目单位|供应商|中标人)\s*[:：]?\s*"
)
# Doubao whole-web titles often prefix the real legal name with a sentence
# fragment (e.g. "国内主要供应商如浙江东睦科达磁电有限公司",
# "CA498柴油机是道依茨一汽(大连)柴油机有限公司").  Strip a leading fragment that
# ends in a sentence separator, but only when it is long enough to be a fragment
# (≥4 chars), so region-prefixed names like 如皋/如东/江苏如通 stay intact.
_LEGAL_NAME_FRAGMENT_PREFIX = re.compile(
    r"^[\u4e00-\u9fffA-Za-z0-9（）()·&\-]{4,60}[如是为]"
)


@dataclass(frozen=True, slots=True)
class _NormalizedAccountDiscoveryResult:
    source_locator: str
    source_uri: str
    source_locator_receipt: str
    legal_name_hint: str
    registration_identifier_hint: str | None

    def stable_document(self) -> dict[str, object]:
        return {
            "observation_kind": "ACCOUNT_DISCOVERY",
            "source_uri": self.source_uri,
            "source_locator_receipt": self.source_locator_receipt,
            "legal_name_hint": self.legal_name_hint,
            "registration_identifier_hint": self.registration_identifier_hint,
            "published_at": None,
            "expires_at": None,
            "buyer_signal_type": LiveBuyerSignalType.UNKNOWN.value,
        }


@dataclass(frozen=True, slots=True)
class _AccountDiscoveryNormalizationBatch:
    accepted: tuple[_NormalizedAccountDiscoveryResult, ...]
    raw_hit_count: int
    rejection_reason_counts: tuple[LiveAccountDiscoveryRejectionReasonCountV1, ...]
    provider_response_hash: str

    @property
    def rejected_hit_count(self) -> int:
        return sum(item.count for item in self.rejection_reason_counts)


class DoubaoAccountDiscoveryProvider:
    """火山引擎通用网页索引的只读 account-discovery Provider（V1 注册 + V2 发现）。"""

    def __init__(
        self,
        *,
        access_key_id: str,
        secret_access_key: str,
        source_ref_hmac_key: bytes | str,
        response_receipt_hmac_key: bytes | str,
        response_receipt_key_id: str,
        response_receipt_key_version: str,
        terms_content_hash: str,
        regions: tuple[str, ...] = ("CN",),
        languages: tuple[str, ...] = ("zh-CN",),
        retention_days: int = 30,
        max_requests_per_minute: int = 30,
        max_page_size: int = 20,
        max_response_bytes: int = 1_000_000,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        hmac_key = (
            source_ref_hmac_key.encode("utf-8")
            if isinstance(source_ref_hmac_key, str)
            else source_ref_hmac_key
        )
        if not isinstance(hmac_key, bytes) or len(hmac_key) < 32:
            raise ValueError("source_ref_hmac_key must contain at least 32 bytes")
        receipt_hmac_key = (
            response_receipt_hmac_key.encode("utf-8")
            if isinstance(response_receipt_hmac_key, str)
            else response_receipt_hmac_key
        )
        if not isinstance(receipt_hmac_key, bytes) or len(receipt_hmac_key) < 32:
            raise ValueError("response_receipt_hmac_key must contain at least 32 bytes")
        if hmac.compare_digest(hmac_key, receipt_hmac_key):
            raise ValueError("response receipt key must be separate from the source-ref key")
        if not 1 <= max_page_size <= 100:
            raise ValueError("max_page_size must be between 1 and 100")
        if not 1 <= max_requests_per_minute <= 600:
            raise ValueError("max_requests_per_minute must be between 1 and 600")
        if any(
            contains_personal_data(value)
            for value in (*regions, *languages)
            if isinstance(value, str)
        ):
            raise ValueError("provider regions and languages cannot contain personal data")

        self._hmac_key = hmac_key
        self._receipt_hmac_key = receipt_hmac_key
        self._now = now or (lambda: datetime.now(UTC))
        self._raw = DoubaoWebSearchProvider(
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            transport=transport,
        )

        self._capabilities = LiveSearchCapabilitiesV1(
            descriptor=ProviderDescriptor(
                provider_id=DOUBAO_WEB_SEARCH_PROVIDER_ID,
                provider_version=_PROVIDER_VERSION,
                provider_kind=ProviderKind.SEARCH,
                supported_modes=(ExecutionMode.LIVE,),
                simulation=False,
                network_access=True,
                customer_side_effects=False,
            ),
            source_policies=(
                LiveSourcePolicyV1(
                    source_id=DOUBAO_WEB_SEARCH_SOURCE_ID,
                    policy_version="doubao-web-search-source-policy-v1",
                    access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
                    authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
                    official_or_authorized_interface=True,
                    terms_uri=DOUBAO_ACCOUNT_DISCOVERY_TERMS_URI,
                    terms_content_hash=terms_content_hash,
                    allowed_purposes=("buyer-evidence-research",),
                    prohibited_purposes=(
                        "personal-contact-enrichment",
                        "customer-side-write",
                    ),
                    regions=regions,
                    languages=languages,
                    retention_days=retention_days,
                    max_requests_per_minute=max_requests_per_minute,
                    max_page_size=max_page_size,
                    max_response_bytes=max_response_bytes,
                    requires_login=False,
                    requires_captcha=False,
                    upstream_may_return_personal_data=True,
                    persisted_personal_data=False,
                    redaction_policy_version="direct-contact-redaction-v1",
                ),
            ),
            supports_fetch=False,
            customer_write_operations=False,
            response_receipt_key_id=response_receipt_key_id,
            response_receipt_key_version=response_receipt_key_version,
        )
        self._account_discovery_capabilities_v2 = LiveAccountDiscoveryCapabilitiesV2(
            descriptor=self._capabilities.descriptor,
            source_policies=tuple(
                LiveSourcePolicyV1.model_validate(
                    {
                        **policy.model_dump(mode="python"),
                        "policy_version": "doubao-account-discovery-source-policy-v2",
                        "allowed_purposes": ("account-discovery-research",),
                    }
                )
                for policy in self._capabilities.source_policies
            ),
            supported_source_types=(
                LiveAccountDiscoverySourceTypeV2.OFFICIAL_REGISTRY,
                LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
                LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
                LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
                LiveAccountDiscoverySourceTypeV2.INDUSTRY_STANDARD,
            ),
            supported_languages=tuple(
                language for language in languages if language in ("zh-CN", "en")
            ),
            max_page_size=max_page_size,
            max_cost_micros_per_execution=100_000_000,
            response_receipt_key_id=response_receipt_key_id,
            response_receipt_key_version=response_receipt_key_version,
        )

    # V1 registration surface (search/fetch stay fail-closed for Doubao index).
    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._capabilities

    def close(self) -> None:
        pass

    def __enter__(self) -> DoubaoAccountDiscoveryProvider:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def search(self, request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1:
        raise input_error(
            "DOUBAO_BUYER_EVIDENCE_UNSUPPORTED",
            "Doubao web index has no publication timestamps; use account discovery",
        )

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        return False

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        raise safety_error(
            "LIVE_SOURCE_NOT_FETCHABLE",
            "Doubao search metadata is not a safely fetched primary-source document",
        )

    def account_discovery_capabilities_v2(self) -> LiveAccountDiscoveryCapabilitiesV2:
        return self._account_discovery_capabilities_v2

    def account_discovery_execution_prompt_hash_v2(
        self,
        query: LiveAccountDiscoveryQueryV2,
    ) -> str:
        validated = LiveAccountDiscoveryQueryV2.model_validate(query.model_dump(mode="python"))
        search_string = self._search_query_string_v2(validated)
        return f"sha256:{hashlib.sha256(search_string.encode()).hexdigest()}"

    def discover_accounts_v2(
        self,
        request: LiveAccountDiscoveryExecutionRequestV2,
    ) -> LiveAccountDiscoveryResultPageV2:
        request = self._fully_validated_account_discovery_request_v2(request)
        capabilities = self._account_discovery_capabilities_v2
        if request.provider_capabilities_hash != canonical_sha256(capabilities):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_PROVIDER_BINDING_MISMATCH",
                "account discovery V2 attempt does not match this exact configuration",
            )
        query = request.query
        self._validate_account_discovery_query_v2(query)
        captured_at = aware_datetime(self._now()).astimezone(UTC)
        batch = self._search_and_normalize(
            self._search_query_string_v2(query),
            page_size=min(query.page_size, capabilities.max_page_size),
            product_snapshot_ref=query.product_snapshot_ref,
            captured_at=captured_at,
            redaction_version="doubao-account-discovery-redaction-v2",
        )
        observations = tuple(
            self._account_discovery_observation(item, query=query, captured_at=captured_at)
            for item in batch.accepted
        )
        result_document = {
            "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
            "query_id": query.query_id,
            "query_plan_ref": query.query_plan_ref,
            "query_plan_hash": query.query_plan_hash,
            "query_plan_artifact_ref": query.query_plan_artifact_ref,
            "query_plan_artifact_hash": query.query_plan_artifact_hash,
            "variant_id": query.variant_id,
            "provider_id": DOUBAO_WEB_SEARCH_PROVIDER_ID,
            "execution_mode": ExecutionMode.LIVE.value,
            "scenario_id": None,
            "buyer_signal_type": LiveBuyerSignalType.UNKNOWN.value,
            "qualification_status": "UNVERIFIED",
            "observations": [item.model_dump(mode="json") for item in observations],
            "next_cursor": None,
            "raw_hit_count": batch.raw_hit_count,
            "accepted_hit_count": len(observations),
            "rejected_hit_count": batch.rejected_hit_count,
            "rejection_reason_counts": [
                item.model_dump(mode="json") for item in batch.rejection_reason_counts
            ],
            "provider_response_hash": batch.provider_response_hash,
        }
        result_set_hash = canonical_sha256(result_document)
        page_payload = {
            **result_document,
            "search_attempt_ref": request.search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_nonce": request.request_nonce,
            "provider_capabilities_hash": request.provider_capabilities_hash,
            "query_hash": request.query_hash,
            "captured_at": captured_at,
            "response_receipt_key_id": capabilities.response_receipt_key_id,
            "response_receipt_key_version": capabilities.response_receipt_key_version,
            "execution_mode": ExecutionMode.LIVE,
            "buyer_signal_type": LiveBuyerSignalType.UNKNOWN,
            "observations": observations,
            "rejection_reason_counts": batch.rejection_reason_counts,
            "result_set_hash": result_set_hash,
        }
        provider_receipt_payload_hash = canonical_sha256(page_payload)
        provider_receipt_hmac = self._receipt_hmac(
            _ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN_V2,
            provider_receipt_payload_hash,
        )
        return LiveAccountDiscoveryResultPageV2(
            **page_payload,
            provider_receipt_payload_hash=provider_receipt_payload_hash,
            provider_receipt_hmac=provider_receipt_hmac,
        )

    def verify_account_discovery_receipt_v2(
        self,
        page: LiveAccountDiscoveryResultPageV2,
    ) -> bool:
        try:
            verified = LiveAccountDiscoveryResultPageV2.model_validate(
                page.model_dump(mode="python")
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        capabilities = self._account_discovery_capabilities_v2
        if (
            verified.provider_id != capabilities.descriptor.provider_id
            or verified.provider_capabilities_hash != canonical_sha256(capabilities)
            or verified.response_receipt_key_id != capabilities.response_receipt_key_id
            or verified.response_receipt_key_version != capabilities.response_receipt_key_version
        ):
            return False
        expected = self._receipt_hmac(
            _ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN_V2,
            verified.provider_receipt_payload_hash,
        )
        return hmac.compare_digest(expected, verified.provider_receipt_hmac)

    @classmethod
    def _fully_validated_account_discovery_request_v2(
        cls,
        request: object,
    ) -> LiveAccountDiscoveryExecutionRequestV2:
        try:
            if isinstance(request, LiveAccountDiscoveryExecutionRequestV2):
                raw_request: object = request.model_dump(mode="python")
            elif isinstance(request, Mapping):
                raw_request = dict(request)
            else:
                raise TypeError("request must be an account discovery V2 execution request")
            return LiveAccountDiscoveryExecutionRequestV2.model_validate(raw_request)
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_EXECUTION_REQUEST_INVALID",
                "account discovery V2 request failed complete boundary validation",
            ) from None

    def _validate_account_discovery_query_v2(self, query: LiveAccountDiscoveryQueryV2) -> None:
        capabilities = self._account_discovery_capabilities_v2
        if query.execution_mode is not ExecutionMode.LIVE or query.scenario_id is not None:
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_MODE_INVALID",
                "Doubao account discovery V2 accepts LIVE queries only",
            )
        if query.source_ids != (DOUBAO_WEB_SEARCH_SOURCE_ID,):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_SOURCE_NOT_ADMITTED",
                "query source IDs do not match the admitted Doubao source policy",
            )
        if query.page_size > capabilities.max_page_size:
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_PAGE_SIZE_EXCEEDED",
                "query page size exceeds the admitted V2 capability",
            )
        if (
            query.cursor_strategy is not LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY
            or query.cursor is not None
            or query.max_pages > capabilities.max_pages_per_execution
            or query.max_calls > capabilities.max_calls_per_execution
        ):
            raise input_error(
                "DOUBAO_ACCOUNT_DISCOVERY_V2_CURSOR_UNSUPPORTED",
                "Doubao V2 executes one frozen first page and has no stable cursor",
            )
        if query.max_cost_micros > capabilities.max_cost_micros_per_execution:
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_COST_LIMIT_EXCEEDED",
                "query cost ceiling exceeds the admitted V2 capability",
            )
        if query.language not in capabilities.supported_languages:
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_LANGUAGE_NOT_ADMITTED",
                "query language is outside the admitted V2 capability",
            )
        if not set(query.source_types).issubset(capabilities.supported_source_types):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_SOURCE_TYPE_NOT_ADMITTED",
                "query source types are outside the admitted V2 capability",
            )
        allowed_regions = capabilities.source_policies[0].regions
        if any(not self._region_is_allowed(region, allowed_regions) for region in query.regions):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_REGION_NOT_ADMITTED",
                "query region is outside the admitted source policy",
            )

    @staticmethod
    def _region_is_allowed(region: str, allowed_regions: tuple[str, ...]) -> bool:
        return any(
            region == allowed or region.startswith(f"{allowed}-") for allowed in allowed_regions
        )

    @staticmethod
    def _search_query_string_v2(query: LiveAccountDiscoveryQueryV2) -> str:
        terms = (
            *query.product_terms,
            *query.application_terms,
            *query.direct_account_role_terms,
        )
        return " ".join(dict.fromkeys(terms))[:100]

    def _search_and_normalize(
        self,
        search_string: str,
        *,
        page_size: int,
        product_snapshot_ref: str,
        captured_at: datetime,
        redaction_version: str,
    ) -> _AccountDiscoveryNormalizationBatch:
        raw_items = self._search_raw(search_string, count=min(page_size, 20))
        normalized: list[_NormalizedAccountDiscoveryResult] = []
        seen_source_locators: set[str] = set()
        rejection_counts: Counter[str] = Counter()
        redacted_projection: list[dict[str, object]] = []
        for ordinal, raw in enumerate(raw_items):
            redacted_projection.append(
                self._redacted_projection(
                    raw,
                    ordinal=ordinal,
                    product_snapshot_ref=product_snapshot_ref,
                )
            )
            item, rejection_reason = self._normalize_result(
                raw,
                product_snapshot_ref=product_snapshot_ref,
            )
            if rejection_reason is not None:
                rejection_counts[rejection_reason] += 1
                continue
            assert item is not None
            if item.source_locator_receipt in seen_source_locators:
                rejection_counts["DUPLICATE_SOURCE_URL"] += 1
                continue
            seen_source_locators.add(item.source_locator_receipt)
            normalized.append(item)
        if len(normalized) > page_size:
            rejection_counts["PAGE_SIZE_TRUNCATED"] += len(normalized) - page_size
            normalized = normalized[:page_size]
        reasons = tuple(
            LiveAccountDiscoveryRejectionReasonCountV1(reason_code=reason, count=count)
            for reason, count in sorted(rejection_counts.items())
        )
        provider_response_hash = canonical_sha256(
            {
                "projection_version": redaction_version,
                "provider_id": DOUBAO_WEB_SEARCH_PROVIDER_ID,
                "search_results": redacted_projection,
            }
        )
        return _AccountDiscoveryNormalizationBatch(
            accepted=tuple(normalized),
            raw_hit_count=len(raw_items),
            rejection_reason_counts=reasons,
            provider_response_hash=provider_response_hash,
        )

    def _search_raw(self, search_string: str, *, count: int) -> tuple[dict[str, Any], ...]:
        if not search_string.strip():
            raise input_error(
                "DOUBAO_SEARCH_QUERY_INVALID",
                "Doubao account discovery query is empty",
            )
        try:
            result = self._raw.search(search_string, count=count)
        except DoubaoWebSearchError as exc:
            raise self._map_doubao_error(exc) from exc
        return self._raw.web_results(result)

    @staticmethod
    def _map_doubao_error(exc: DoubaoWebSearchError) -> LiveProviderError:
        code = exc.code
        if code == "DOUBAO_SEARCH_AUTH_REJECTED":
            return LiveProviderError(
                "DOUBAO_SEARCH_AUTH_REJECTED",
                "Volcano Engine rejected provider authentication",
                category=LiveProviderErrorCategory.AUTHENTICATION,
                retryable=False,
            )
        if code == "DOUBAO_SEARCH_QUOTA_EXHAUSTED":
            return LiveProviderError(
                "DOUBAO_SEARCH_QUOTA_EXHAUSTED",
                "Volcano Engine web search quota is exhausted",
                category=LiveProviderErrorCategory.RATE_LIMIT,
                retryable=True,
            )
        if code == "DOUBAO_SEARCH_TRANSPORT_FAILED":
            return LiveProviderError(
                "DOUBAO_SEARCH_TRANSPORT_FAILED",
                "Volcano Engine web search request failed at the network boundary",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            )
        return LiveProviderError(
            code,
            "Volcano Engine web search rejected the request",
            category=LiveProviderErrorCategory.UPSTREAM_PERMANENT,
            retryable=False,
        )

    def _normalize_result(
        self,
        raw: Mapping[str, Any],
        *,
        product_snapshot_ref: str,
    ) -> tuple[_NormalizedAccountDiscoveryResult | None, str | None]:
        source_locator = require_safe_source_url(raw.get("url"))
        if source_locator is None:
            return None, "SOURCE_URL_UNSAFE_OR_INVALID"
        raw_title = raw.get("title")
        if not isinstance(raw_title, str):
            return None, "TITLE_MISSING_OR_INVALID"
        title = sanitize_search_text(raw_title, max_length=4_000).value
        if title is None:
            return None, "TITLE_MISSING_OR_INVALID"
        raw_snippet = raw.get("summary")
        snippet = (
            sanitize_search_text(raw_snippet, max_length=500).value
            if isinstance(raw_snippet, str)
            else None
        )
        legal_name = self._legal_name_hint(title=title, snippet=snippet)
        if legal_name is None:
            return None, "LEGAL_ENTITY_IDENTITY_HINT_MISSING"
        source_uri = self._public_origin(source_locator)
        source_locator_receipt = self._source_locator_receipt(
            source_locator,
            privacy_scope_ref=product_snapshot_ref,
        )
        return (
            _NormalizedAccountDiscoveryResult(
                source_locator=source_locator,
                source_uri=source_uri,
                source_locator_receipt=source_locator_receipt,
                legal_name_hint=legal_name,
                registration_identifier_hint=self._registration_identifier_hint(raw),
            ),
            None,
        )

    def _redacted_projection(
        self,
        raw: Mapping[str, Any],
        *,
        ordinal: int,
        product_snapshot_ref: str,
    ) -> dict[str, object]:
        source_locator = require_safe_source_url(raw.get("url"))
        source_uri = self._public_origin(source_locator) if source_locator else None
        source_locator_receipt = (
            self._source_locator_receipt(
                source_locator,
                privacy_scope_ref=product_snapshot_ref,
            )
            if source_locator
            else None
        )
        raw_title = raw.get("title")
        title = (
            sanitize_search_text(raw_title, max_length=4_000).value
            if isinstance(raw_title, str)
            else None
        )
        raw_snippet = raw.get("summary")
        snippet = (
            sanitize_search_text(raw_snippet, max_length=500).value
            if isinstance(raw_snippet, str)
            else None
        )
        raw_site = raw.get("site_name")
        site_name = (
            sanitize_search_text(raw_site, max_length=200).value
            if isinstance(raw_site, str)
            else None
        )
        return {
            "ordinal": ordinal,
            "observation_kind": "ACCOUNT_DISCOVERY",
            "source_uri": source_uri,
            "source_locator_receipt": source_locator_receipt,
            "legal_name_hint": self._legal_name_hint(title=title or "", snippet=snippet),
            "registration_identifier_hint": self._registration_identifier_hint(raw),
            "site_name": site_name,
            "sanitized_title": title,
            "sanitized_snippet": snippet,
            "published_at": None,
            "expires_at": None,
            "buyer_signal_type_hint": LiveBuyerSignalType.UNKNOWN.value,
        }

    @staticmethod
    def _legal_name_hint(*, title: str, snippet: str | None) -> str | None:
        for text in (title, snippet or ""):
            for match in _LEGAL_ENTITY.finditer(text):
                candidate = _LEGAL_NAME_PREFIX.sub("", match.group(0)).strip()
                candidate = _LEGAL_NAME_FRAGMENT_PREFIX.sub("", candidate).strip()
                if len(candidate) >= 4 and _LEGAL_ENTITY.fullmatch(candidate):
                    return candidate
        return None

    @staticmethod
    def _registration_identifier_hint(raw: Mapping[str, Any]) -> str | None:
        for field in ("registration_identifier", "unified_social_credit_code"):
            value = raw.get(field)
            if not isinstance(value, str):
                continue
            candidate = value.strip().upper()
            if is_valid_cn_unified_social_credit_code(candidate):
                return candidate
        return None

    def _account_discovery_observation(
        self,
        item: _NormalizedAccountDiscoveryResult,
        *,
        query: LiveAccountDiscoveryQueryV2,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryCandidateObservationV1:
        stable_hash = canonical_sha256(item.stable_document())
        digest = stable_hash.removeprefix("sha256:")
        document_id = f"doubaoaccountdoc:{digest}"
        source_values: dict[str, Any] = {
            "source_id": DOUBAO_WEB_SEARCH_SOURCE_ID,
            "document_id": document_id,
            "source_uri": item.source_uri,
            "source_locator_receipt": item.source_locator_receipt,
            "authorization_basis": DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
            "access_method": LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
            "terms_content_hash": self._capabilities.source_policies[0].terms_content_hash,
            "published_at": None,
            "expires_at": None,
            "captured_at": captured_at,
            "search_metadata_hash": stable_hash,
        }
        unsigned_source = LiveAccountDiscoverySourceRefV1(
            source_ref="unsigned-source-reference",
            **source_values,
        )
        signed_values = unsigned_source.model_dump()
        signed_values.pop("source_ref")
        source_ref = LiveAccountDiscoverySourceRefV1(
            source_ref=self._sign_source(signed_values),
            **signed_values,
        )
        jurisdiction = query.geographic_regions[0] if len(query.geographic_regions) == 1 else None
        return LiveAccountDiscoveryCandidateObservationV1(
            candidate_ref=f"doubaoaccount:{digest}",
            source_id=DOUBAO_WEB_SEARCH_SOURCE_ID,
            legal_name_hint=item.legal_name_hint,
            jurisdiction_hint=jurisdiction,
            registration_identifier_hint=item.registration_identifier_hint,
            official_domain_hint=None,
            notice_identifier=f"doubaoaccountnotice:{digest}",
            notice_title=LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
            buyer_signal_type_hint=LiveBuyerSignalType.UNKNOWN,
            published_at=None,
            expires_at=None,
            sanitized_snippet=None,
            source_refs=(source_ref,),
            simulation=False,
        )

    def _receipt_hmac(self, domain: bytes, payload_hash: str) -> str:
        return (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                domain + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )

    def _sign_source(self, values: Mapping[str, object]) -> str:
        encoded = self._canonical_bytes(values)
        digest = str(values["search_metadata_hash"]).removeprefix("sha256:")[:24]
        tag = self._b64(hmac.new(self._hmac_key, encoded, hashlib.sha256).digest())
        return f"dbso1:{digest}:{tag}"

    @staticmethod
    def _public_origin(source_locator: str) -> str:
        parsed = urlsplit(source_locator)
        return urlunsplit(("https", parsed.netloc, "/", "", ""))

    def _source_locator_receipt(
        self,
        source_locator: str,
        *,
        privacy_scope_ref: str,
    ) -> str:
        digest = hmac.new(
            self._hmac_key,
            _SOURCE_LOCATOR_HMAC_DOMAIN
            + privacy_scope_ref.encode("utf-8")
            + b":"
            + source_locator.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"hmac-sha256:{digest}"

    @staticmethod
    def _canonical_bytes(value: Mapping[str, object]) -> bytes:
        def default(item: object) -> object:
            if isinstance(item, datetime):
                return item.isoformat().replace("+00:00", "Z")
            if hasattr(item, "value"):
                return item.value
            raise TypeError(f"unsupported source signature type: {type(item).__name__}")

        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            default=default,
        ).encode("utf-8")

    @staticmethod
    def _b64(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


__all__ = [
    "DOUBAO_ACCOUNT_DISCOVERY_TERMS_URI",
    "DoubaoAccountDiscoveryProvider",
]
