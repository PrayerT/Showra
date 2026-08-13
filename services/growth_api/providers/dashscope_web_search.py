"""Read-only DashScope web-search adapter for LIVE Shadow.

Only ``output.search_info.search_results`` is admitted.  Model prose is
ignored even when present, and search snippets can create candidate
observations only; this adapter never represents them as fetched primary
source documents.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import threading
import time
import unicodedata
import uuid
from collections import Counter, deque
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
from .errors import (
    LiveProviderError,
    LiveProviderErrorCategory,
    input_error,
    safety_error,
)
from .http_safety import require_safe_source_url, sanitize_search_text
from .live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
    LiveAccountDiscoveryCandidateObservationV1,
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryRejectionReasonCountV1,
    LiveAccountDiscoveryResultPageV1,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceRefV1,
    LiveAccountDiscoverySourceTypeV2,
)
from .live_search_contracts import (
    LIVE_SEARCH_CONTRACT_VERSION,
    LIVE_SEARCH_METADATA_NOTICE_TITLE,
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
    LiveSearchCandidateObservationV1,
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchRejectionReasonCountV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
    aware_datetime,
)
from .pii_safety import (
    contains_personal_data,
    contains_personal_data_in_identifier,
    is_valid_cn_unified_social_credit_code,
)

DASHSCOPE_WEB_SEARCH_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation"
)
DASHSCOPE_WEB_SEARCH_PROVIDER_ID = "dashscope-web-search-v1"
DASHSCOPE_WEB_SEARCH_SOURCE_ID = "dashscope-authorized-web-search"
DASHSCOPE_WEB_SEARCH_TERMS_URI = "https://help.aliyun.com/zh/model-studio/web-search/"

_PROVIDER_VERSION = "adapter-v1.qwen-plus"
_MODEL = "qwen-plus"
_MAX_RAW_RESULTS = 100
_SEARCH_RECEIPT_HMAC_DOMAIN = b"showra-live-search-result-v1\0"
_ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN = b"showra-live-account-discovery-result-v1\0"
_ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN_V2 = b"showra-live-account-discovery-result-v2\0"
_LEGAL_ENTITY = re.compile(
    r"[\u4e00-\u9fffA-Za-z0-9（）()·&\-]{2,80}"
    r"(?:股份有限公司|有限责任公司|集团有限公司|有限公司)"
)
_LEGAL_NAME_PREFIX = re.compile(
    r"^(?:关于|采购人|招标人|采购单位|需求单位|项目单位|供应商|中标人)\s*[:：]?\s*"
)


@dataclass(frozen=True, slots=True)
class _NormalizedResult:
    source_uri: str
    source_locator_receipt: str
    notice_title: str
    sanitized_snippet: str | None
    legal_name_hint: str | None
    registration_identifier_hint: str | None
    published_at: datetime
    expires_at: datetime | None
    buyer_signal_type: LiveBuyerSignalType

    def stable_document(self) -> dict[str, object]:
        return {
            "source_uri": self.source_uri,
            "source_locator_receipt": self.source_locator_receipt,
            "notice_title": self.notice_title,
            "sanitized_snippet": self.sanitized_snippet,
            "legal_name_hint": self.legal_name_hint,
            "registration_identifier_hint": self.registration_identifier_hint,
            "published_at": self.published_at,
            "expires_at": self.expires_at,
            "buyer_signal_type": self.buyer_signal_type.value,
        }


@dataclass(frozen=True, slots=True)
class _NormalizedAccountDiscoveryResult:
    # The exact locator is deliberately process-local.  It is never included
    # in ``stable_document`` or in a Provider DTO; the normal AccountDiscovery
    # output continues to expose only the public origin plus an opaque HMAC.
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
class AccountDiscoveryLocatorHandoffV1:
    """One operator-only, in-process locator handoff for the LIVE Pilot.

    This object is intentionally not a Pydantic Provider DTO and must never be
    serialized into candidate records or returned by an API.  It exists only
    so a synchronous, zero-send Pilot orchestrator can independently refetch
    an accepted public source before the exact URL is discarded.
    """

    candidate_ref: str
    source_ref: str
    legal_name_hint: str
    exact_source_uri: str
    source_locator_hash: str
    source_locator_receipt: str
    query_id: str
    query_plan_ref: str
    query_plan_hash: str
    query_plan_artifact_ref: str
    query_plan_artifact_hash: str
    variant_id: str
    search_attempt_ref: str
    provider_id: str
    provider_version: str
    provider_receipt_payload_hash: str
    provider_receipt_ref: str
    result_set_hash: str
    query_hash: str
    execution_prompt_hash: str
    captured_at: datetime


@dataclass(frozen=True, slots=True)
class _NormalizationBatch:
    accepted: tuple[_NormalizedResult, ...]
    raw_hit_count: int
    rejection_reason_counts: tuple[LiveSearchRejectionReasonCountV1, ...]
    provider_response_hash: str

    @property
    def rejected_hit_count(self) -> int:
        return sum(item.count for item in self.rejection_reason_counts)


@dataclass(frozen=True, slots=True)
class _AccountDiscoveryNormalizationBatch:
    accepted: tuple[_NormalizedAccountDiscoveryResult, ...]
    raw_hit_count: int
    rejection_reason_counts: tuple[LiveAccountDiscoveryRejectionReasonCountV1, ...]
    provider_response_hash: str

    @property
    def rejected_hit_count(self) -> int:
        return sum(item.count for item in self.rejection_reason_counts)


class DashScopeWebSearchProvider:
    """DashScope native text-generation web search, without hidden retries."""

    def __init__(
        self,
        *,
        api_key: str,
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
        max_request_bytes: int = 64_000,
        max_response_bytes: int = 1_000_000,
        timeout_seconds: float = 45.0,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        operator_locator_handoff: bool = False,
        operator_locator_sink: (
            Callable[[tuple[AccountDiscoveryLocatorHandoffV1, ...]], None] | None
        ) = None,
    ) -> None:
        if (
            not isinstance(api_key, str)
            or not api_key
            or any(
                character.isspace() or unicodedata.category(character).startswith("C")
                for character in api_key
            )
        ):
            raise ValueError("api_key must be a non-empty, whitespace-free secret")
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
        if hmac.compare_digest(api_key.encode("utf-8"), hmac_key):
            raise ValueError("source_ref_hmac_key must be separate from the API key")
        if hmac.compare_digest(api_key.encode("utf-8"), receipt_hmac_key) or hmac.compare_digest(
            hmac_key,
            receipt_hmac_key,
        ):
            raise ValueError("response receipt key must be separate from API/source-ref keys")
        if not 1_024 <= max_request_bytes <= 1_000_000:
            raise ValueError("max_request_bytes must be between 1024 and 1000000")
        if not 1_024 <= max_response_bytes <= 10_000_000:
            raise ValueError("max_response_bytes must be between 1024 and 10000000")
        if not 1 <= max_page_size <= 100:
            raise ValueError("max_page_size must be between 1 and 100")
        if not 1 <= max_requests_per_minute <= 600:
            raise ValueError("max_requests_per_minute must be between 1 and 600")
        if not 1.0 <= timeout_seconds <= 120.0:
            raise ValueError("timeout_seconds must be between 1 and 120")
        if any(
            contains_personal_data(value)
            for value in (*regions, *languages)
            if isinstance(value, str)
        ):
            raise ValueError("provider regions and languages cannot contain personal data")
        if operator_locator_handoff != (operator_locator_sink is not None):
            raise ValueError(
                "operator_locator_handoff and operator_locator_sink must be enabled together"
            )

        self._api_key = api_key
        self._hmac_key = hmac_key
        self._receipt_hmac_key = receipt_hmac_key
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._max_page_size = max_page_size
        self._max_requests_per_minute = max_requests_per_minute
        self._now = now or (lambda: datetime.now(UTC))
        self._monotonic = monotonic or time.monotonic
        self._operator_locator_handoff = operator_locator_handoff
        self._operator_locator_sink = operator_locator_sink
        self._request_times: deque[float] = deque()
        self._rate_lock = threading.Lock()
        self._capabilities = LiveSearchCapabilitiesV1(
            descriptor=ProviderDescriptor(
                provider_id=DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
                provider_version=_PROVIDER_VERSION,
                provider_kind=ProviderKind.SEARCH,
                supported_modes=(ExecutionMode.LIVE,),
                simulation=False,
                network_access=True,
                customer_side_effects=False,
            ),
            source_policies=(
                LiveSourcePolicyV1(
                    source_id=DASHSCOPE_WEB_SEARCH_SOURCE_ID,
                    policy_version="dashscope-web-search-source-policy-v1",
                    access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
                    authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
                    official_or_authorized_interface=True,
                    terms_uri=DASHSCOPE_WEB_SEARCH_TERMS_URI,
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
                        "policy_version": "dashscope-account-discovery-source-policy-v2",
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
        timeout = httpx.Timeout(
            timeout_seconds,
            connect=min(timeout_seconds, 10.0),
            read=timeout_seconds,
            write=min(timeout_seconds, 10.0),
            pool=min(timeout_seconds, 10.0),
        )
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
        )

    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._capabilities

    def account_discovery_capabilities_v2(self) -> LiveAccountDiscoveryCapabilitiesV2:
        return self._account_discovery_capabilities_v2

    def account_discovery_execution_prompt_hash_v2(
        self,
        query: LiveAccountDiscoveryQueryV2,
    ) -> str:
        """Hash the exact deterministic prompt without exposing its text."""

        validated = LiveAccountDiscoveryQueryV2.model_validate(query.model_dump(mode="python"))
        request_body = self._build_account_discovery_request_v2(validated)
        prompt = request_body["input"]["messages"][0]["content"]  # type: ignore[index]
        if not isinstance(prompt, str):
            raise RuntimeError("account discovery V2 prompt must be text")
        return f"sha256:{hashlib.sha256(prompt.encode()).hexdigest()}"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> DashScopeWebSearchProvider:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def search(self, request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1:
        request = self._fully_validated_execution_request(request)
        if request.provider_capabilities_hash != canonical_sha256(self._capabilities):
            raise input_error(
                "LIVE_SEARCH_PROVIDER_BINDING_MISMATCH",
                "search attempt does not match this exact provider configuration",
            )
        query = request.query
        self._validate_query(query)
        request_body = self._build_request(query)
        response_payload = self._post_once(request_body)
        raw_results = self._structured_search_results(response_payload)
        captured_at = aware_datetime(self._now()).astimezone(UTC)
        batch = self._normalize_results(
            raw_results,
            query=query,
            captured_at=captured_at,
        )
        observations = tuple(
            self._observation(item, query=query, captured_at=captured_at) for item in batch.accepted
        )
        result_set_hash = canonical_sha256(
            {
                "contract_version": LIVE_SEARCH_CONTRACT_VERSION,
                "query_id": query.query_id,
                "provider_id": DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
                "execution_mode": ExecutionMode.LIVE.value,
                "scenario_id": None,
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
        )
        page_payload = {
            "contract_version": LIVE_SEARCH_CONTRACT_VERSION,
            "query_id": query.query_id,
            "provider_id": DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
            "search_attempt_ref": request.search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_nonce": request.request_nonce,
            "provider_capabilities_hash": request.provider_capabilities_hash,
            "query_hash": request.query_hash,
            "captured_at": captured_at,
            "response_receipt_key_id": self._capabilities.response_receipt_key_id,
            "response_receipt_key_version": self._capabilities.response_receipt_key_version,
            "execution_mode": ExecutionMode.LIVE,
            "scenario_id": None,
            "observations": observations,
            "next_cursor": None,
            "raw_hit_count": batch.raw_hit_count,
            "accepted_hit_count": len(observations),
            "rejected_hit_count": batch.rejected_hit_count,
            "rejection_reason_counts": batch.rejection_reason_counts,
            "provider_response_hash": batch.provider_response_hash,
            "result_set_hash": result_set_hash,
        }
        provider_receipt_payload_hash = canonical_sha256(page_payload)
        provider_receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                _SEARCH_RECEIPT_HMAC_DOMAIN + provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return LiveSearchResultPageV1(
            **page_payload,
            provider_receipt_payload_hash=provider_receipt_payload_hash,
            provider_receipt_hmac=provider_receipt_hmac,
        )

    def discover_accounts(
        self,
        request: LiveAccountDiscoveryExecutionRequestV1,
    ) -> LiveAccountDiscoveryResultPageV1:
        """Discover named corporate candidates without asserting buyer intent.

        This is an explicit, separately signed operation.  It does not loosen
        :meth:`search`; the V1 buyer-evidence route still rejects missing
        publication timestamps.
        """

        request = self._fully_validated_account_discovery_request(request)
        if request.provider_capabilities_hash != canonical_sha256(self._capabilities):
            raise input_error(
                "LIVE_SEARCH_PROVIDER_BINDING_MISMATCH",
                "account discovery attempt does not match this exact provider configuration",
            )
        query = request.query
        self._validate_query(query)
        request_body = self._build_account_discovery_request(query)
        response_payload = self._post_once(request_body)
        raw_results = self._structured_search_results(response_payload)
        captured_at = aware_datetime(self._now()).astimezone(UTC)
        batch = self._normalize_account_discovery_results(
            raw_results,
            query=query,
            captured_at=captured_at,
        )
        observations = tuple(
            self._account_discovery_observation(item, query=query, captured_at=captured_at)
            for item in batch.accepted
        )
        result_set_hash = canonical_sha256(
            {
                "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
                "query_id": query.query_id,
                "provider_id": DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
                "execution_mode": ExecutionMode.LIVE.value,
                "scenario_id": None,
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
        )
        page_payload = {
            "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
            "query_id": query.query_id,
            "provider_id": DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
            "search_attempt_ref": request.search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_nonce": request.request_nonce,
            "provider_capabilities_hash": request.provider_capabilities_hash,
            "query_hash": request.query_hash,
            "captured_at": captured_at,
            "response_receipt_key_id": self._capabilities.response_receipt_key_id,
            "response_receipt_key_version": self._capabilities.response_receipt_key_version,
            "execution_mode": ExecutionMode.LIVE,
            "scenario_id": None,
            "observations": observations,
            "next_cursor": None,
            "raw_hit_count": batch.raw_hit_count,
            "accepted_hit_count": len(observations),
            "rejected_hit_count": batch.rejected_hit_count,
            "rejection_reason_counts": batch.rejection_reason_counts,
            "provider_response_hash": batch.provider_response_hash,
            "result_set_hash": result_set_hash,
        }
        provider_receipt_payload_hash = canonical_sha256(page_payload)
        provider_receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                _ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN
                + provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return LiveAccountDiscoveryResultPageV1(
            **page_payload,
            provider_receipt_payload_hash=provider_receipt_payload_hash,
            provider_receipt_hmac=provider_receipt_hmac,
        )

    def discover_accounts_v2(
        self,
        request: LiveAccountDiscoveryExecutionRequestV2,
    ) -> LiveAccountDiscoveryResultPageV2:
        """Execute exactly one frozen Agent-owned V2 query variant."""

        request = self._fully_validated_account_discovery_request_v2(request)
        capabilities = self._account_discovery_capabilities_v2
        if request.provider_capabilities_hash != canonical_sha256(capabilities):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_PROVIDER_BINDING_MISMATCH",
                "account discovery V2 attempt does not match this exact configuration",
            )
        query = request.query
        self._validate_account_discovery_query_v2(query)
        request_body = self._build_account_discovery_request_v2(query)
        execution_prompt_hash = self.account_discovery_execution_prompt_hash_v2(query)
        response_payload = self._post_once(request_body)
        raw_results = self._structured_search_results(response_payload)
        captured_at = aware_datetime(self._now()).astimezone(UTC)
        batch = self._normalize_account_discovery_results(
            raw_results,
            query=query,
            captured_at=captured_at,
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
            "provider_id": DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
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
        provider_receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                _ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN_V2
                + provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        page = LiveAccountDiscoveryResultPageV2(
            **page_payload,
            provider_receipt_payload_hash=provider_receipt_payload_hash,
            provider_receipt_hmac=provider_receipt_hmac,
        )
        if self._operator_locator_handoff:
            assert self._operator_locator_sink is not None
            handoffs = tuple(
                AccountDiscoveryLocatorHandoffV1(
                    candidate_ref=observation.candidate_ref,
                    source_ref=observation.source_refs[0].source_ref,
                    legal_name_hint=observation.legal_name_hint,
                    exact_source_uri=item.source_locator,
                    source_locator_hash=canonical_sha256(
                        {
                            "schema_version": "showra.growth.pilot-source-locator.v1",
                            "source_uri": item.source_locator,
                        }
                    ),
                    source_locator_receipt=item.source_locator_receipt,
                    query_id=query.query_id,
                    query_plan_ref=query.query_plan_ref,
                    query_plan_hash=query.query_plan_hash,
                    query_plan_artifact_ref=query.query_plan_artifact_ref,
                    query_plan_artifact_hash=query.query_plan_artifact_hash,
                    variant_id=query.variant_id,
                    search_attempt_ref=request.search_attempt_ref,
                    provider_id=DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
                    provider_version=self._capabilities.descriptor.provider_version,
                    provider_receipt_payload_hash=page.provider_receipt_payload_hash,
                    provider_receipt_ref=(
                        "dashaccountreceipt:"
                        f"{page.provider_receipt_payload_hash.removeprefix('sha256:')[:32]}"
                    ),
                    result_set_hash=page.result_set_hash,
                    query_hash=page.query_hash,
                    execution_prompt_hash=execution_prompt_hash,
                    captured_at=page.captured_at,
                )
                for item, observation in zip(batch.accepted, page.observations, strict=True)
            )
            self._operator_locator_sink(handoffs)
        return page

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        try:
            verified = LiveSearchResultPageV1.model_validate(page.model_dump(mode="python"))
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            verified.provider_id != self._capabilities.descriptor.provider_id
            or verified.provider_capabilities_hash != canonical_sha256(self._capabilities)
            or verified.response_receipt_key_id != self._capabilities.response_receipt_key_id
            or verified.response_receipt_key_version
            != self._capabilities.response_receipt_key_version
        ):
            return False
        expected = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                _SEARCH_RECEIPT_HMAC_DOMAIN
                + verified.provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(expected, verified.provider_receipt_hmac)

    def verify_account_discovery_receipt(
        self,
        page: LiveAccountDiscoveryResultPageV1,
    ) -> bool:
        try:
            verified = LiveAccountDiscoveryResultPageV1.model_validate(
                page.model_dump(mode="python")
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            verified.provider_id != self._capabilities.descriptor.provider_id
            or verified.provider_capabilities_hash != canonical_sha256(self._capabilities)
            or verified.response_receipt_key_id != self._capabilities.response_receipt_key_id
            or verified.response_receipt_key_version
            != self._capabilities.response_receipt_key_version
        ):
            return False
        expected = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                _ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN
                + verified.provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(expected, verified.provider_receipt_hmac)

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
        expected = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                _ACCOUNT_DISCOVERY_RECEIPT_HMAC_DOMAIN_V2
                + verified.provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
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

    @classmethod
    def _fully_validated_account_discovery_request(
        cls,
        request: object,
    ) -> LiveAccountDiscoveryExecutionRequestV1:
        try:
            if isinstance(request, LiveAccountDiscoveryExecutionRequestV1):
                raw_request: object = request.model_dump(mode="python")
            elif isinstance(request, Mapping):
                raw_request = dict(request)
            else:
                raise TypeError("request must be an account discovery execution request")
            query = raw_request.get("query") if isinstance(raw_request, Mapping) else None
            if isinstance(query, LiveBuyerEvidenceSearchQueryV1):
                query = dict(query.__dict__)
            if isinstance(query, Mapping) and cls._query_contains_personal_data(query):
                raise input_error(
                    "LIVE_SEARCH_QUERY_PERSONAL_DATA_FORBIDDEN",
                    "account discovery request cannot contain personal data",
                )
            return LiveAccountDiscoveryExecutionRequestV1.model_validate(raw_request)
        except LiveProviderError:
            raise
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_EXECUTION_REQUEST_INVALID",
                "account discovery request failed complete boundary validation",
            ) from None

    @classmethod
    def _fully_validated_execution_request(
        cls,
        request: object,
    ) -> LiveSearchExecutionRequestV1:
        try:
            if isinstance(request, LiveSearchExecutionRequestV1):
                raw_request: object = request.model_dump(mode="python")
            elif isinstance(request, Mapping):
                raw_request = dict(request)
            else:
                raise TypeError("request must be a LIVE search execution request or mapping")
            # Query fields need the human-text PII gate, while request nonces,
            # UUIDs and content hashes need their field-specific contract
            # validators.  Scanning cryptographic strings as prose makes valid
            # random hashes fail whenever their digits happen to resemble a
            # phone number.
            query = raw_request.get("query") if isinstance(raw_request, Mapping) else None
            if isinstance(query, LiveBuyerEvidenceSearchQueryV1):
                query = dict(query.__dict__)
            if isinstance(query, Mapping) and cls._query_contains_personal_data(query):
                raise input_error(
                    "LIVE_SEARCH_QUERY_PERSONAL_DATA_FORBIDDEN",
                    "search execution request cannot contain personal data",
                )
            return LiveSearchExecutionRequestV1.model_validate(raw_request)
        except LiveProviderError:
            raise
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "LIVE_SEARCH_EXECUTION_REQUEST_INVALID",
                "search execution request failed complete boundary validation",
            ) from None

    @classmethod
    def _fully_validated_query(cls, query: object) -> LiveBuyerEvidenceSearchQueryV1:
        """Revalidate a complete query before rate admission or network I/O.

        Pydantic's ``model_construct`` and ``model_copy(update=...)`` are useful
        trusted-code escape hatches, so a Provider boundary must not assume a
        model instance has actually run its validators.
        """

        try:
            if isinstance(query, LiveBuyerEvidenceSearchQueryV1):
                raw_query: object = dict(query.__dict__)
            elif isinstance(query, Mapping):
                raw_query = dict(query)
            else:
                raise TypeError("query must be a LIVE search query or mapping")
        except (AttributeError, TypeError, ValueError):
            raise input_error(
                "LIVE_SEARCH_QUERY_INVALID",
                "search query failed complete boundary validation",
            ) from None

        if cls._query_contains_personal_data(raw_query):
            raise input_error(
                "LIVE_SEARCH_QUERY_PERSONAL_DATA_FORBIDDEN",
                "search query cannot contain personal or direct-contact data",
            )
        try:
            validated = LiveBuyerEvidenceSearchQueryV1.model_validate(raw_query)
        except (TypeError, ValueError, ValidationError):
            raise input_error(
                "LIVE_SEARCH_QUERY_INVALID",
                "search query failed complete boundary validation",
            ) from None
        if cls._query_contains_personal_data(validated.model_dump(mode="python")):
            raise input_error(
                "LIVE_SEARCH_QUERY_PERSONAL_DATA_FORBIDDEN",
                "search query cannot contain personal or direct-contact data",
            )
        return validated

    @classmethod
    def _query_contains_personal_data(cls, raw_query: Mapping[str, object]) -> bool:
        human_fields = (
            raw_query.get("product_terms"),
            raw_query.get("application_terms"),
            raw_query.get("target_account_type_hypothesis"),
        )
        if any(
            contains_personal_data(value)
            for field in human_fields
            for value in cls._string_values(field)
        ):
            return True

        identifier_fields = (
            raw_query.get("source_ids"),
            raw_query.get("geographic_regions"),
            raw_query.get("product_snapshot_ref"),
            raw_query.get("cursor"),
        )
        if any(
            contains_personal_data_in_identifier(value)
            for field in identifier_fields
            for value in cls._string_values(field)
        ):
            return True

        query_id = raw_query.get("query_id")
        if not isinstance(query_id, str):
            return False
        parts = query_id.split(":")
        if len(parts) == 4 and parts[0] == "live-search-query" and parts[2] == "round":
            try:
                uuid.UUID(parts[1])
                round_number = int(parts[3])
            except (TypeError, ValueError):
                pass
            else:
                if round_number >= 1:
                    return False
        return contains_personal_data_in_identifier(query_id)

    @classmethod
    def _string_values(cls, value: object) -> tuple[str, ...]:
        if isinstance(value, str):
            return (value,)
        if isinstance(value, Mapping):
            return tuple(item for nested in value.values() for item in cls._string_values(nested))
        if isinstance(value, tuple | list | set | frozenset):
            return tuple(item for nested in value for item in cls._string_values(nested))
        return ()

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        self._verify_source_ref(source)
        raise LiveProviderError(
            "LIVE_SOURCE_NOT_FETCHABLE",
            "DashScope search metadata is not a safely fetched primary-source document",
            category=LiveProviderErrorCategory.NOT_FETCHABLE,
            retryable=False,
        )

    def _validate_query(self, query: LiveBuyerEvidenceSearchQueryV1) -> None:
        if query.execution_mode is not ExecutionMode.LIVE or query.scenario_id is not None:
            raise input_error(
                "LIVE_SEARCH_MODE_INVALID",
                "DashScope search accepts LIVE queries only",
            )
        if query.cursor is not None:
            raise input_error(
                "DASHSCOPE_CURSOR_UNSUPPORTED",
                "DashScope web search has no provider-issued stable cursor",
            )
        prompt_values = (
            *query.product_terms,
            *query.application_terms,
            query.target_account_type_hypothesis,
        )
        if any(contains_personal_data(value) for value in prompt_values):
            raise input_error(
                "LIVE_SEARCH_QUERY_PERSONAL_DATA_FORBIDDEN",
                "search query cannot contain direct-contact data",
            )
        if query.source_ids != (DASHSCOPE_WEB_SEARCH_SOURCE_ID,):
            raise input_error(
                "LIVE_SEARCH_SOURCE_NOT_ADMITTED",
                "query source IDs do not match the admitted DashScope source policy",
            )
        if query.page_size > self._max_page_size:
            raise input_error(
                "LIVE_SEARCH_PAGE_SIZE_EXCEEDED",
                "query page size exceeds the admitted source policy",
            )
        allowed_regions = self._capabilities.source_policies[0].regions
        if any(
            not self._region_is_allowed(region, allowed_regions)
            for region in query.geographic_regions
        ):
            raise input_error(
                "LIVE_SEARCH_REGION_NOT_ADMITTED",
                "query region is outside the admitted source policy",
            )

    def _validate_account_discovery_query_v2(
        self,
        query: LiveAccountDiscoveryQueryV2,
    ) -> None:
        capabilities = self._account_discovery_capabilities_v2
        if query.execution_mode is not ExecutionMode.LIVE or query.scenario_id is not None:
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_MODE_INVALID",
                "DashScope account discovery V2 accepts LIVE queries only",
            )
        if query.source_ids != (DASHSCOPE_WEB_SEARCH_SOURCE_ID,):
            raise input_error(
                "LIVE_ACCOUNT_DISCOVERY_V2_SOURCE_NOT_ADMITTED",
                "query source IDs do not match the admitted DashScope source policy",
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
                "DASHSCOPE_ACCOUNT_DISCOVERY_V2_CURSOR_UNSUPPORTED",
                "DashScope V2 executes one frozen first page and has no stable cursor",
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
    def _build_request(query: LiveBuyerEvidenceSearchQueryV1) -> dict[str, object]:
        product_terms = "、".join(query.product_terms)
        application_terms = "、".join(query.application_terms)
        regions = "、".join(query.geographic_regions)
        after = query.published_after.isoformat()
        before = query.published_before.isoformat()
        prompt = (
            "仅检索公开网页中的企业采购证据，不生成或补全个人联系人、邮箱、手机号。\n"
            f"产品词：{product_terms}\n"
            f"应用词：{application_terms}\n"
            f"目标企业类型假设：{query.target_account_type_hypothesis}\n"
            f"地区：{regions}\n"
            f"发布时间范围：{after} 至 {before}\n"
            "优先检索询价、招标、供应商招募和采购公告。"
            "搜索结果的标题或摘要应明确包含采购方完整企业名称（如有限公司或股份有限公司）；"
            "无法识别企业主体的行业文章和产品介绍不应返回。"
        )
        return {
            "model": _MODEL,
            "input": {"messages": [{"role": "user", "content": prompt}]},
            "parameters": {
                "result_format": "message",
                "enable_search": True,
                "search_options": {
                    "forced_search": True,
                    "enable_source": True,
                    "search_strategy": "turbo",
                },
            },
        }

    @staticmethod
    def _build_account_discovery_request(
        query: LiveBuyerEvidenceSearchQueryV1,
    ) -> dict[str, object]:
        product_terms = "、".join(query.product_terms)
        application_terms = "、".join(query.application_terms)
        regions = "、".join(query.geographic_regions)
        prompt = (
            "仅检索公开网页中的企业主体候选，不生成或补全个人联系人、邮箱、手机号。\n"
            f"供应匹配产品词：{product_terms}\n"
            f"应用词：{application_terms}\n"
            f"目标企业类型假设：{query.target_account_type_hypothesis}\n"
            f"地区：{regions}\n"
            "请基于产品词自行构造多个不同的企业检索词并逐一检索，例如"
            "「{产品} 生产厂家」「{产品} 生产企业」「{产品} 制造商」「生产{产品}的公司」"
            "「{产品} 有限公司」，不要把所有词缩减成一个词。"
            "返回本次检索到的全部企业主体，至少 5 个，不要只返回 1 个。"
            "优先返回企业官方网站首页、公司介绍或公开企业档案等常青页面。"
            "标题或摘要必须明确包含完整企业名称（如有限公司或股份有限公司）。"
            "这只是企业主体发现，不要把企业存在、产品介绍或行业文章描述为采购意向。"
        )
        return {
            "model": _MODEL,
            "input": {"messages": [{"role": "user", "content": prompt}]},
            "parameters": {
                "result_format": "message",
                "enable_search": True,
                "search_options": {
                    "forced_search": True,
                    "enable_source": True,
                    "search_strategy": "turbo",
                },
            },
        }

    @staticmethod
    def _build_account_discovery_request_v2(
        query: LiveAccountDiscoveryQueryV2,
    ) -> dict[str, object]:
        """Explain and execute the exact, Agent-owned query without expanding it."""

        query_document = json.dumps(
            query.model_dump(mode="json"),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        prompt = (
            "你是只读企业公开来源检索执行器。FROZEN_QUERY_JSON 是 AccountResearcher "
            "已经冻结的唯一查询变体；只能逐字段执行，不得修改、补充、合并或推测其中的产品词、"
            "应用词、直接客户角色词、排除词、地区、语言和来源类型，也不得加入已知企业种子。\n"
            "请用 product_terms、application_terms 与 direct_account_role_terms 的交集寻找可能直接"
            "使用或采购该品类的企业主体，并严格排除 negative_terms。source_types 决定优先来源："
            "REGULATORY_DISCLOSURE 优先证券交易所或法定披露平台的原始 PDF，PUBLIC_PROCUREMENT "
            "优先采购方官方公告，OFFICIAL_WEBSITE 优先企业官网，OFFICIAL_REGISTRY 优先官方登记。\n"
            "只返回搜索系统的结构化来源。每条来源的标题或摘要必须明确包含完整企业法人名称（例如"
            "以“有限公司”或“股份有限公司”结尾），URL 必须是该具体公开页面或 PDF 的 HTTPS 地址。"
            "不得生成联系人、邮箱、手机号，不得把供应商、经销商、行业文章或搜索摘要说成买家事实；"
            "找不到时返回空结果。\n"
            f"FROZEN_QUERY_JSON={query_document}"
        )
        return {
            "model": _MODEL,
            "input": {"messages": [{"role": "user", "content": prompt}]},
            "parameters": {
                "result_format": "message",
                "enable_search": True,
                "search_options": {
                    "forced_search": True,
                    "enable_source": True,
                    "search_strategy": "turbo",
                },
            },
        }

    def _post_once(self, request_body: Mapping[str, object]) -> dict[str, object]:
        encoded = json.dumps(
            request_body,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(encoded) > self._max_request_bytes:
            raise input_error(
                "DASHSCOPE_REQUEST_TOO_LARGE",
                "DashScope request exceeds the configured byte limit",
            )
        self._admit_rate_slot()
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            # httpx otherwise advertises gzip/deflate/br automatically.  This
            # adapter deliberately accepts only identity responses so its byte
            # limit is applied to the exact upstream payload and a compressed
            # response cannot create a decompression-bomb ambiguity.
            "Accept-Encoding": "identity",
            "X-DashScope-SSE": "disable",
        }
        # This adapter is intentionally stateless.  Never send cookies left by
        # a transport and never retain cookies returned by an upstream.
        self._client.cookies.clear()
        try:
            with self._client.stream(
                "POST",
                DASHSCOPE_WEB_SEARCH_URL,
                content=encoded,
                headers=headers,
            ) as response:
                self._classify_status(response.status_code)
                if response.headers.get_list("set-cookie"):
                    raise safety_error(
                        "DASHSCOPE_RESPONSE_COOKIE_BLOCKED",
                        "DashScope response attempted to establish cookie state",
                    )
                encodings = tuple(
                    token.strip().lower()
                    for value in response.headers.get_list("content-encoding")
                    for token in value.split(",")
                )
                if encodings and any(value != "identity" for value in encodings):
                    raise safety_error(
                        "DASHSCOPE_RESPONSE_CONTENT_ENCODING_BLOCKED",
                        "encoded DashScope responses are forbidden",
                    )
                content_types = response.headers.get_list("content-type")
                if len(content_types) != 1:
                    raise LiveProviderError(
                        "DASHSCOPE_RESPONSE_CONTENT_TYPE_INVALID",
                        "DashScope response must declare one JSON content type",
                        category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                        retryable=False,
                        status_code=response.status_code,
                    )
                media_type = content_types[0].split(";", 1)[0].strip().lower()
                if media_type != "application/json":
                    raise LiveProviderError(
                        "DASHSCOPE_RESPONSE_CONTENT_TYPE_INVALID",
                        "DashScope response is not application/json",
                        category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                        retryable=False,
                        status_code=response.status_code,
                    )
                body = self._read_limited(response)
        except LiveProviderError:
            raise
        except httpx.TimeoutException:
            raise LiveProviderError(
                "DASHSCOPE_TIMEOUT",
                "DashScope request timed out",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        except httpx.TransportError:
            raise LiveProviderError(
                "DASHSCOPE_NETWORK_ERROR",
                "DashScope request failed at the network boundary",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        finally:
            self._client.cookies.clear()

        try:
            payload = json.loads(
                body,
                object_pairs_hook=self._reject_duplicate_json_keys,
                parse_constant=self._reject_non_finite_json_number,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise LiveProviderError(
                "DASHSCOPE_RESPONSE_JSON_INVALID",
                "DashScope response is not valid UTF-8 JSON",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            ) from None
        if not isinstance(payload, dict):
            raise LiveProviderError(
                "DASHSCOPE_RESPONSE_SCHEMA_INVALID",
                "DashScope response must be a JSON object",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        return payload

    @staticmethod
    def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result

    @staticmethod
    def _reject_non_finite_json_number(_value: str) -> object:
        raise ValueError("non-finite JSON number")

    def _admit_rate_slot(self) -> None:
        now = self._monotonic()
        with self._rate_lock:
            cutoff = now - 60.0
            while self._request_times and self._request_times[0] <= cutoff:
                self._request_times.popleft()
            if len(self._request_times) >= self._max_requests_per_minute:
                raise LiveProviderError(
                    "DASHSCOPE_LOCAL_RATE_LIMIT",
                    "local DashScope source-policy rate limit is exhausted",
                    category=LiveProviderErrorCategory.RATE_LIMIT,
                    retryable=True,
                )
            self._request_times.append(now)

    def _read_limited(self, response: httpx.Response) -> bytes:
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                raise LiveProviderError(
                    "DASHSCOPE_RESPONSE_LENGTH_INVALID",
                    "DashScope response Content-Length is invalid",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                ) from None
            if declared_length < 0 or declared_length > self._max_response_bytes:
                raise LiveProviderError(
                    "DASHSCOPE_RESPONSE_TOO_LARGE",
                    "DashScope response exceeds the configured byte limit",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                )
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > self._max_response_bytes:
                raise LiveProviderError(
                    "DASHSCOPE_RESPONSE_TOO_LARGE",
                    "DashScope response exceeds the configured byte limit",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                )
            chunks.append(chunk)
        return b"".join(chunks)

    @staticmethod
    def _classify_status(status_code: int) -> None:
        if status_code == 200:
            return
        if 300 <= status_code < 400:
            raise safety_error(
                "DASHSCOPE_REDIRECT_FORBIDDEN",
                "DashScope endpoint redirects are forbidden",
            )
        if status_code in (401, 403):
            raise LiveProviderError(
                "DASHSCOPE_AUTHENTICATION_FAILED",
                "DashScope rejected provider authentication",
                category=LiveProviderErrorCategory.AUTHENTICATION,
                retryable=False,
                status_code=status_code,
            )
        if status_code == 429:
            raise LiveProviderError(
                "DASHSCOPE_RATE_LIMITED",
                "DashScope rate limited the request",
                category=LiveProviderErrorCategory.RATE_LIMIT,
                retryable=True,
                status_code=status_code,
            )
        if status_code in (408, 425) or 500 <= status_code < 600:
            raise LiveProviderError(
                "DASHSCOPE_UPSTREAM_TRANSIENT",
                "DashScope returned a transient upstream status",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
                status_code=status_code,
            )
        if 400 <= status_code < 500:
            raise LiveProviderError(
                "DASHSCOPE_UPSTREAM_REJECTED",
                "DashScope rejected the request",
                category=LiveProviderErrorCategory.UPSTREAM_PERMANENT,
                retryable=False,
                status_code=status_code,
            )
        raise LiveProviderError(
            "DASHSCOPE_STATUS_INVALID",
            "DashScope returned an unsupported HTTP status",
            category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
            retryable=False,
            status_code=status_code,
        )

    @staticmethod
    def _structured_search_results(payload: Mapping[str, object]) -> list[dict[str, object]]:
        output = payload.get("output")
        if not isinstance(output, dict):
            raise LiveProviderError(
                "DASHSCOPE_RESPONSE_SCHEMA_INVALID",
                "DashScope output.search_info.search_results is missing",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        search_info = output.get("search_info")
        if not isinstance(search_info, dict) or not isinstance(
            search_info.get("search_results"), list
        ):
            raise LiveProviderError(
                "DASHSCOPE_RESPONSE_SCHEMA_INVALID",
                "DashScope output.search_info.search_results is missing",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        results = search_info["search_results"]
        if len(results) > _MAX_RAW_RESULTS or any(not isinstance(item, dict) for item in results):
            raise LiveProviderError(
                "DASHSCOPE_RESPONSE_SCHEMA_INVALID",
                "DashScope search_results has an invalid shape",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        return results

    def _normalize_results(
        self,
        raw_results: list[dict[str, object]],
        *,
        query: LiveBuyerEvidenceSearchQueryV1,
        captured_at: datetime,
    ) -> _NormalizationBatch:
        normalized: list[_NormalizedResult] = []
        seen_source_locators: set[str] = set()
        rejection_counts: Counter[str] = Counter()
        redacted_projection: list[dict[str, object]] = []
        for ordinal, raw in enumerate(raw_results):
            redacted_projection.append(self._redacted_projection(raw, query=query, ordinal=ordinal))
            item, rejection_reason = self._normalize_result(
                raw,
                query=query,
                captured_at=captured_at,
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
        if len(normalized) > query.page_size:
            rejection_counts["PAGE_SIZE_TRUNCATED"] += len(normalized) - query.page_size
            normalized = normalized[: query.page_size]
        reasons = tuple(
            LiveSearchRejectionReasonCountV1(reason_code=reason, count=count)
            for reason, count in sorted(rejection_counts.items())
        )
        provider_response_hash = canonical_sha256(
            {
                "projection_version": "dashscope-search-response-redaction-v2",
                "provider_id": DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
                "search_results": redacted_projection,
            }
        )
        return _NormalizationBatch(
            accepted=tuple(normalized),
            raw_hit_count=len(raw_results),
            rejection_reason_counts=reasons,
            provider_response_hash=provider_response_hash,
        )

    def _normalize_account_discovery_results(
        self,
        raw_results: list[dict[str, object]],
        *,
        query: LiveBuyerEvidenceSearchQueryV1 | LiveAccountDiscoveryQueryV2,
        captured_at: datetime,
    ) -> _AccountDiscoveryNormalizationBatch:
        normalized: list[_NormalizedAccountDiscoveryResult] = []
        seen_source_locators: set[str] = set()
        rejection_counts: Counter[str] = Counter()
        redacted_projection: list[dict[str, object]] = []
        for ordinal, raw in enumerate(raw_results):
            redacted_projection.append(
                self._redacted_account_discovery_projection(
                    raw,
                    query=query,
                    ordinal=ordinal,
                )
            )
            item, rejection_reason = self._normalize_account_discovery_result(
                raw,
                query=query,
                captured_at=captured_at,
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
        if len(normalized) > query.page_size:
            rejection_counts["PAGE_SIZE_TRUNCATED"] += len(normalized) - query.page_size
            normalized = normalized[: query.page_size]
        reasons = tuple(
            LiveAccountDiscoveryRejectionReasonCountV1(reason_code=reason, count=count)
            for reason, count in sorted(rejection_counts.items())
        )
        provider_response_hash = canonical_sha256(
            {
                "projection_version": (
                    "dashscope-account-discovery-redaction-v2"
                    if isinstance(query, LiveAccountDiscoveryQueryV2)
                    else "dashscope-account-discovery-redaction-v1"
                ),
                "provider_id": DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
                "search_results": redacted_projection,
            }
        )
        return _AccountDiscoveryNormalizationBatch(
            accepted=tuple(normalized),
            raw_hit_count=len(raw_results),
            rejection_reason_counts=reasons,
            provider_response_hash=provider_response_hash,
        )

    def _normalize_account_discovery_result(
        self,
        raw: Mapping[str, object],
        *,
        query: LiveBuyerEvidenceSearchQueryV1 | LiveAccountDiscoveryQueryV2,
        captured_at: datetime,
    ) -> tuple[_NormalizedAccountDiscoveryResult | None, str | None]:
        source_locator = require_safe_source_url(raw.get("url", raw.get("link")))
        if source_locator is None:
            return None, "SOURCE_URL_UNSAFE_OR_INVALID"
        raw_title = raw.get("title")
        if not isinstance(raw_title, str):
            return None, "TITLE_MISSING_OR_INVALID"
        title = sanitize_search_text(raw_title, max_length=4_000).value
        if title is None:
            return None, "TITLE_MISSING_OR_INVALID"
        raw_snippet = raw.get("snippet", raw.get("summary"))
        snippet = (
            sanitize_search_text(raw_snippet, max_length=500).value
            if isinstance(raw_snippet, str)
            else None
        )
        legal_name = self._legal_name_hint(raw, title=title, snippet=snippet)
        if legal_name is None:
            return None, "LEGAL_ENTITY_IDENTITY_HINT_MISSING"

        published_at, published_at_conflict, published_at_invalid = (
            self._optional_account_discovery_datetime(
                raw,
                ("published_at", "published_time", "publish_time", "date"),
            )
        )
        if published_at_conflict:
            return None, "PUBLISHED_AT_CONFLICT"
        if published_at_invalid:
            return None, "PUBLISHED_AT_INVALID"
        if published_at is not None:
            return None, "PUBLISHED_AT_PRESENT_USE_BUYER_EVIDENCE_SEARCH"

        expires_at, expires_at_conflict, expires_at_invalid = (
            self._optional_account_discovery_datetime(
                raw,
                ("expires_at", "deadline", "closing_time"),
            )
        )
        if expires_at_conflict:
            return None, "EXPIRES_AT_CONFLICT"
        if expires_at_invalid:
            return None, "EXPIRES_AT_INVALID"
        if expires_at is not None:
            return None, "EVERGREEN_PAGE_EXPIRY_PRESENT"

        source_uri = self._public_origin(source_locator)
        source_locator_receipt = self._source_locator_receipt(
            source_locator,
            privacy_scope_ref=query.product_snapshot_ref,
        )
        return (
            _NormalizedAccountDiscoveryResult(
                source_locator=source_locator,
                source_uri=source_uri,
                source_locator_receipt=source_locator_receipt,
                legal_name_hint=legal_name,
                registration_identifier_hint=self._registration_identifier_hint(
                    raw,
                    query=query,
                ),
            ),
            None,
        )

    def _redacted_account_discovery_projection(
        self,
        raw: Mapping[str, object],
        *,
        query: LiveBuyerEvidenceSearchQueryV1 | LiveAccountDiscoveryQueryV2,
        ordinal: int,
    ) -> dict[str, object]:
        source_locator = require_safe_source_url(raw.get("url", raw.get("link")))
        source_uri = self._public_origin(source_locator) if source_locator else None
        source_locator_receipt = (
            self._source_locator_receipt(
                source_locator,
                privacy_scope_ref=query.product_snapshot_ref,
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
        raw_snippet = raw.get("snippet", raw.get("summary"))
        snippet = (
            sanitize_search_text(raw_snippet, max_length=500).value
            if isinstance(raw_snippet, str)
            else None
        )
        published_at, published_at_conflict, published_at_invalid = (
            self._optional_account_discovery_datetime(
                raw,
                ("published_at", "published_time", "publish_time", "date"),
            )
        )
        expires_at, expires_at_conflict, expires_at_invalid = (
            self._optional_account_discovery_datetime(
                raw,
                ("expires_at", "deadline", "closing_time"),
            )
        )
        return {
            "ordinal": ordinal,
            "observation_kind": "ACCOUNT_DISCOVERY",
            "source_uri": source_uri,
            "source_locator_receipt": source_locator_receipt,
            "notice_title": LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
            "sanitized_snippet": None,
            "legal_name_hint": self._legal_name_hint(
                raw,
                title=title or "",
                snippet=snippet,
            ),
            "registration_identifier_hint": self._registration_identifier_hint(
                raw,
                query=query,
            ),
            "published_at": published_at,
            "published_at_conflict": published_at_conflict,
            "published_at_invalid": published_at_invalid,
            "expires_at": expires_at,
            "expires_at_conflict": expires_at_conflict,
            "expires_at_invalid": expires_at_invalid,
            "buyer_signal_type_hint": LiveBuyerSignalType.UNKNOWN.value,
        }

    def _normalize_result(
        self,
        raw: Mapping[str, object],
        *,
        query: LiveBuyerEvidenceSearchQueryV1,
        captured_at: datetime,
    ) -> tuple[_NormalizedResult | None, str | None]:
        source_locator = require_safe_source_url(raw.get("url", raw.get("link")))
        raw_title = raw.get("title")
        if source_locator is None:
            return None, "SOURCE_URL_UNSAFE_OR_INVALID"
        source_uri = self._public_origin(source_locator)
        source_locator_receipt = self._source_locator_receipt(
            source_locator,
            privacy_scope_ref=query.product_snapshot_ref,
        )
        if not isinstance(raw_title, str):
            return None, "TITLE_MISSING_OR_INVALID"
        title = sanitize_search_text(raw_title, max_length=4_000).value
        if title is None:
            return None, "TITLE_MISSING_OR_INVALID"
        raw_snippet = raw.get("snippet", raw.get("summary"))
        snippet = (
            sanitize_search_text(raw_snippet, max_length=500).value
            if isinstance(raw_snippet, str)
            else None
        )
        legal_name = self._legal_name_hint(raw, title=title, snippet=snippet)
        registration_id = self._registration_identifier_hint(raw, query=query)
        if legal_name is None and registration_id is None:
            return None, "LEGAL_ENTITY_IDENTITY_HINT_MISSING"

        published_at, published_at_conflict, published_at_invalid = self._result_datetime(
            raw,
            ("published_at", "published_time", "publish_time", "date"),
        )
        if published_at_conflict:
            return None, "PUBLISHED_AT_CONFLICT"
        if published_at is None or published_at_invalid:
            return None, "PUBLISHED_AT_MISSING_OR_INVALID"
        if published_at < query.published_after or published_at >= query.published_before:
            return None, "PUBLISHED_AT_OUTSIDE_QUERY_WINDOW"
        if published_at > captured_at:
            return None, "PUBLISHED_AT_AFTER_CAPTURE"
        expires_at, expires_at_conflict, expires_at_invalid = self._result_datetime(
            raw,
            ("expires_at", "deadline", "closing_time"),
        )
        if expires_at_conflict:
            return None, "EXPIRES_AT_CONFLICT"
        if expires_at_invalid:
            return None, "EXPIRES_AT_MISSING_OR_INVALID"
        if expires_at is not None and expires_at <= published_at:
            return None, "EXPIRES_AT_NOT_AFTER_PUBLISHED"
        signal = self._buyer_signal(f"{title} {snippet or ''}")
        return (
            _NormalizedResult(
                source_uri=source_uri,
                source_locator_receipt=source_locator_receipt,
                notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
                sanitized_snippet=None,
                legal_name_hint=legal_name,
                registration_identifier_hint=registration_id,
                published_at=published_at,
                expires_at=expires_at,
                buyer_signal_type=signal,
            ),
            None,
        )

    def _redacted_projection(
        self,
        raw: Mapping[str, object],
        *,
        query: LiveBuyerEvidenceSearchQueryV1,
        ordinal: int,
    ) -> dict[str, object]:
        source_locator = require_safe_source_url(raw.get("url", raw.get("link")))
        source_uri = self._public_origin(source_locator) if source_locator else None
        source_locator_receipt = (
            self._source_locator_receipt(
                source_locator,
                privacy_scope_ref=query.product_snapshot_ref,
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
        raw_snippet = raw.get("snippet", raw.get("summary"))
        snippet = (
            sanitize_search_text(raw_snippet, max_length=500).value
            if isinstance(raw_snippet, str)
            else None
        )
        published_at, published_at_conflict, published_at_invalid = self._result_datetime(
            raw,
            ("published_at", "published_time", "publish_time", "date"),
        )
        expires_at, expires_at_conflict, expires_at_invalid = self._result_datetime(
            raw,
            ("expires_at", "deadline", "closing_time"),
        )
        return {
            "ordinal": ordinal,
            "source_uri": source_uri,
            "source_locator_receipt": source_locator_receipt,
            "notice_title": LIVE_SEARCH_METADATA_NOTICE_TITLE,
            "sanitized_snippet": None,
            "legal_name_hint": self._legal_name_hint(
                raw,
                title=title or "",
                snippet=snippet,
            ),
            "registration_identifier_hint": self._registration_identifier_hint(
                raw,
                query=query,
            ),
            "published_at": published_at,
            "published_at_conflict": published_at_conflict,
            "published_at_invalid": published_at_invalid,
            "expires_at": expires_at,
            "expires_at_conflict": expires_at_conflict,
            "expires_at_invalid": expires_at_invalid,
        }

    @staticmethod
    def _legal_name_hint(
        raw: Mapping[str, object],
        *,
        title: str,
        snippet: str | None,
    ) -> str | None:
        for field in (
            "legal_name",
            "company_name",
            "organization_name",
            "buyer_name",
            "purchaser_name",
            "tenderee",
        ):
            value = raw.get(field)
            if not isinstance(value, str):
                continue
            sanitized = sanitize_search_text(value, max_length=500).value
            if sanitized and _LEGAL_ENTITY.fullmatch(sanitized):
                return sanitized
        for text in (title, snippet or ""):
            for match in _LEGAL_ENTITY.finditer(text):
                candidate = _LEGAL_NAME_PREFIX.sub("", match.group(0)).strip()
                if len(candidate) >= 4 and _LEGAL_ENTITY.fullmatch(candidate):
                    return candidate
        return None

    @staticmethod
    def _registration_identifier_hint(
        raw: Mapping[str, object],
        *,
        query: LiveBuyerEvidenceSearchQueryV1 | LiveAccountDiscoveryQueryV2,
    ) -> str | None:
        if not query.geographic_regions or any(
            region != "CN" and not region.startswith("CN-") for region in query.geographic_regions
        ):
            return None
        for field in (
            "registration_identifier",
            "unified_social_credit_code",
        ):
            value = raw.get(field)
            if not isinstance(value, str):
                continue
            candidate = value.strip().upper()
            if is_valid_cn_unified_social_credit_code(candidate):
                return candidate
        return None

    @staticmethod
    def _result_datetime(
        raw: Mapping[str, object],
        fields: tuple[str, ...],
    ) -> tuple[datetime | None, bool, bool]:
        parsed_values: list[datetime] = []
        invalid_present = False
        for field in fields:
            if field not in raw:
                continue
            parsed = DashScopeWebSearchProvider._parse_datetime(raw[field])
            if parsed is not None:
                parsed_values.append(parsed)
            else:
                invalid_present = True
        if not parsed_values:
            return None, False, invalid_present
        first = parsed_values[0]
        if any(value != first for value in parsed_values[1:]):
            return None, True, invalid_present
        return first, False, invalid_present

    @staticmethod
    def _optional_account_discovery_datetime(
        raw: Mapping[str, object],
        fields: tuple[str, ...],
    ) -> tuple[datetime | None, bool, bool]:
        """Treat absent/null timestamps as unknown, never malformed text as unknown."""

        parsed_values: list[datetime] = []
        invalid_present = False
        for field in fields:
            if field not in raw or raw[field] is None:
                continue
            parsed = DashScopeWebSearchProvider._parse_datetime(raw[field])
            if parsed is None:
                invalid_present = True
            else:
                parsed_values.append(parsed)
        if not parsed_values:
            return None, False, invalid_present
        first = parsed_values[0]
        if any(value != first for value in parsed_values[1:]):
            return None, True, invalid_present
        return first, False, invalid_present

    @staticmethod
    def _parse_datetime(value: object) -> datetime | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int | float):
            try:
                return datetime.fromtimestamp(value, tz=UTC)
            except (OverflowError, OSError, ValueError):
                return None
        if not isinstance(value, str) or not value.strip():
            return None
        candidate = value.strip()
        try:
            parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(UTC)

    @staticmethod
    def _buyer_signal(text: str) -> LiveBuyerSignalType:
        lowered = text.lower()
        if any(term in lowered for term in ("供应商招募", "供应商征集", "supplier recruitment")):
            return LiveBuyerSignalType.SUPPLIER_RECRUITMENT
        if any(term in lowered for term in ("招标", "投标", "tender")):
            return LiveBuyerSignalType.PUBLIC_TENDER
        if any(term in lowered for term in ("询价", "询比", "rfq")):
            return LiveBuyerSignalType.PUBLIC_RFQ
        if any(term in lowered for term in ("采购", "procurement")):
            return LiveBuyerSignalType.PROCUREMENT_NOTICE
        return LiveBuyerSignalType.UNKNOWN

    def _observation(
        self,
        item: _NormalizedResult,
        *,
        query: LiveBuyerEvidenceSearchQueryV1,
        captured_at: datetime,
    ) -> LiveSearchCandidateObservationV1:
        stable_hash = canonical_sha256(item.stable_document())
        digest = stable_hash.removeprefix("sha256:")
        document_id = f"dashdoc:{digest}"
        source_values: dict[str, Any] = {
            "source_id": DASHSCOPE_WEB_SEARCH_SOURCE_ID,
            "document_id": document_id,
            "source_uri": item.source_uri,
            "source_locator_receipt": item.source_locator_receipt,
            "authorization_basis": DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
            "access_method": LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
            "terms_content_hash": self._capabilities.source_policies[0].terms_content_hash,
            "published_at": item.published_at,
            "expires_at": item.expires_at,
            "captured_at": captured_at,
            "search_metadata_hash": stable_hash,
        }
        unsigned_source = LiveSearchSourceRefV1(
            source_ref="unsigned-source-reference",
            **source_values,
        )
        signed_values = unsigned_source.model_dump()
        signed_values.pop("source_ref")
        source_ref = LiveSearchSourceRefV1(
            source_ref=self._sign_source(signed_values),
            **signed_values,
        )
        jurisdiction = query.geographic_regions[0] if len(query.geographic_regions) == 1 else None
        return LiveSearchCandidateObservationV1(
            candidate_ref=f"dashcandidate:{digest}",
            source_id=DASHSCOPE_WEB_SEARCH_SOURCE_ID,
            legal_name_hint=item.legal_name_hint,
            jurisdiction_hint=jurisdiction,
            registration_identifier_hint=item.registration_identifier_hint,
            official_domain_hint=None,
            notice_identifier=f"dashnotice:{digest}",
            notice_title=item.notice_title,
            buyer_signal_type_hint=item.buyer_signal_type,
            published_at=item.published_at,
            expires_at=item.expires_at,
            sanitized_snippet=item.sanitized_snippet,
            source_refs=(source_ref,),
            simulation=False,
        )

    def _account_discovery_observation(
        self,
        item: _NormalizedAccountDiscoveryResult,
        *,
        query: LiveBuyerEvidenceSearchQueryV1 | LiveAccountDiscoveryQueryV2,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryCandidateObservationV1:
        stable_hash = canonical_sha256(item.stable_document())
        digest = stable_hash.removeprefix("sha256:")
        document_id = f"dashaccountdoc:{digest}"
        source_values: dict[str, Any] = {
            "source_id": DASHSCOPE_WEB_SEARCH_SOURCE_ID,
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
            candidate_ref=f"dashaccount:{digest}",
            source_id=DASHSCOPE_WEB_SEARCH_SOURCE_ID,
            legal_name_hint=item.legal_name_hint,
            jurisdiction_hint=jurisdiction,
            registration_identifier_hint=item.registration_identifier_hint,
            official_domain_hint=None,
            notice_identifier=f"dashaccountnotice:{digest}",
            notice_title=LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
            buyer_signal_type_hint=LiveBuyerSignalType.UNKNOWN,
            published_at=None,
            expires_at=None,
            sanitized_snippet=None,
            source_refs=(source_ref,),
            simulation=False,
        )

    def _sign_source(self, values: Mapping[str, object]) -> str:
        encoded = self._canonical_bytes(values)
        digest = str(values["search_metadata_hash"]).removeprefix("sha256:")[:24]
        tag = self._b64(hmac.new(self._hmac_key, encoded, hashlib.sha256).digest())
        return f"dss1:{digest}:{tag}"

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
            b"showra-live-search-source-locator-v1\0"
            + privacy_scope_ref.encode("utf-8")
            + b"\0"
            + source_locator.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"hmac-sha256:{digest}"

    def _verify_source_ref(self, source: LiveSearchSourceRefV1) -> None:
        if (
            source.source_id != DASHSCOPE_WEB_SEARCH_SOURCE_ID
            or source.authorization_basis is not DataAuthorizationBasis.AUTHORIZED_COMMERCIAL
            or source.access_method is not LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API
            or source.terms_content_hash != self._capabilities.source_policies[0].terms_content_hash
        ):
            raise safety_error(
                "LIVE_SOURCE_REF_INVALID",
                "source reference is outside this Provider admission",
            )
        values = source.model_dump()
        supplied = values.pop("source_ref")
        expected = self._sign_source(values)
        if not hmac.compare_digest(supplied, expected):
            raise safety_error("LIVE_SOURCE_REF_INVALID", "source reference signature is invalid")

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
