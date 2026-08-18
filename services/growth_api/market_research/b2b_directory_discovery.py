"""B2B 目录搜索接成 canonical account-discovery Provider（世界工厂网/中国制造网公开页）。

与 Doubao（火山引擎 WebSearch，AUTHORIZED_COMMERCIAL）不同，B2B 目录是公开网页
（PUBLIC_WEB + PUBLIC_CORPORATE，official_or_authorized_interface=False），带 JS challenge，
因此 discover_accounts_v2 用 headless 浏览器渲染搜索页后解析候选。
只读、零发送、候选一律 UNVERIFIED。
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from pydantic import ValidationError

from market_research.b2b_directory_search_parse import (
    B2bSearchCandidate,
    parse_b2b_gongchang_search_results,
)
from providers.b2b_directory import build_b2b_gongchang_search_url
from providers.browser_fetch import fetch_rendered_html
from providers.contracts import (
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from providers.errors import input_error, safety_error
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
    LiveAccountDiscoveryCandidateObservationV1,
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceRefV1,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.live_search_contracts import (
    LiveBuyerSignalType,
    LiveEvidenceLevel,
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
    aware_datetime,
)

B2B_DIRECTORY_DISCOVERY_PROVIDER_ID = "b2b-directory-discovery-v1"
B2B_DIRECTORY_DISCOVERY_SOURCE_ID = "b2b-directory-public-web"
B2B_DIRECTORY_DISCOVERY_TERMS_URI = "https://www.gongchang.com/"

_PROVIDER_VERSION = "discovery-v1"
_RECEIPT_HMAC_DOMAIN = b"showra-live-b2b-directory-discovery-result-v1:"
_SOURCE_LOCATOR_HMAC_DOMAIN = b"showra-live-b2b-directory-source-locator-v1:"
_REDACTION_POLICY_VERSION = "direct-contact-redaction-v1"


class B2bDirectoryDiscoveryProvider:
    """Read-only canonical account-discovery Provider over the B2B public web."""

    def __init__(
        self,
        *,
        source_ref_hmac_key: bytes | str,
        response_receipt_hmac_key: bytes | str,
        response_receipt_key_id: str,
        response_receipt_key_version: str,
        terms_content_hash: str,
        regions: tuple[str, ...] = ("CN",),
        languages: tuple[str, ...] = ("zh-CN",),
        max_requests_per_minute: int = 10,
        max_page_size: int = 20,
        max_response_bytes: int = 2_000_000,
        fetch_html: Callable[[str], str] = fetch_rendered_html,
    ) -> None:
        hmac_key = (
            source_ref_hmac_key.encode("utf-8")
            if isinstance(source_ref_hmac_key, str)
            else source_ref_hmac_key
        )
        receipt_key = (
            response_receipt_hmac_key.encode("utf-8")
            if isinstance(response_receipt_hmac_key, str)
            else response_receipt_hmac_key
        )
        if not isinstance(hmac_key, bytes) or len(hmac_key) < 32:
            raise ValueError("source_ref_hmac_key must contain at least 32 bytes")
        if not isinstance(receipt_key, bytes) or len(receipt_key) < 32:
            raise ValueError("response_receipt_hmac_key must contain at least 32 bytes")
        if hmac.compare_digest(hmac_key, receipt_key):
            raise ValueError("response receipt key must be separate from the source-ref key")
        if not 1 <= max_page_size <= 100:
            raise ValueError("max_page_size must be between 1 and 100")
        self._hmac_key = hmac_key
        self._receipt_hmac_key = receipt_key
        self._fetch_html = fetch_html
        self._capabilities = LiveSearchCapabilitiesV1(
            descriptor=ProviderDescriptor(
                provider_id=B2B_DIRECTORY_DISCOVERY_PROVIDER_ID,
                provider_version=_PROVIDER_VERSION,
                provider_kind=ProviderKind.SEARCH,
                supported_modes=(ExecutionMode.LIVE,),
                simulation=False,
                network_access=True,
                customer_side_effects=False,
            ),
            source_policies=(
                LiveSourcePolicyV1(
                    source_id=B2B_DIRECTORY_DISCOVERY_SOURCE_ID,
                    policy_version="b2b-directory-public-web-policy-v1",
                    access_method=LiveSourceAccessMethod.PUBLIC_WEB,
                    authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
                    official_or_authorized_interface=False,
                    terms_uri=B2B_DIRECTORY_DISCOVERY_TERMS_URI,
                    terms_content_hash=terms_content_hash,
                    allowed_purposes=("buyer-evidence-research",),
                    prohibited_purposes=("personal-contact-enrichment", "customer-side-write"),
                    regions=regions,
                    languages=languages,
                    retention_days=30,
                    max_requests_per_minute=max_requests_per_minute,
                    max_page_size=max_page_size,
                    max_response_bytes=max_response_bytes,
                    requires_login=False,
                    requires_captcha=False,
                    upstream_may_return_personal_data=True,
                    persisted_personal_data=False,
                    redaction_policy_version=_REDACTION_POLICY_VERSION,
                    allowed_evidence_levels=(LiveEvidenceLevel.SEARCH_METADATA_HINT,),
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
                        "policy_version": "b2b-directory-account-discovery-policy-v1",
                        "allowed_purposes": ("account-discovery-research",),
                    }
                )
                for policy in self._capabilities.source_policies
            ),
            supported_source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
            supported_languages=tuple(
                language for language in languages if language in ("zh-CN", "en")
            ),
            max_page_size=max_page_size,
            max_cost_micros_per_execution=1_000_000,
            response_receipt_key_id=response_receipt_key_id,
            response_receipt_key_version=response_receipt_key_version,
        )

    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._capabilities

    def account_discovery_capabilities_v2(self) -> LiveAccountDiscoveryCapabilitiesV2:
        return self._account_discovery_capabilities_v2

    def close(self) -> None:
        pass

    # V1 buyer-evidence search/fetch stay fail-closed: B2B directory search is
    # account-discovery only (no publication timestamps), and its search metadata
    # is not a safely fetched primary-source document.
    def search(self, request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1:
        raise input_error(
            "B2B_DIRECTORY_BUYER_EVIDENCE_UNSUPPORTED",
            "B2B directory index has no publication timestamps; use account discovery",
        )

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        return False

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        raise safety_error(
            "LIVE_SOURCE_NOT_FETCHABLE",
            "B2B directory search metadata is not a safely fetched primary-source document",
        )

    def discover_accounts_v2(
        self,
        request: LiveAccountDiscoveryExecutionRequestV2,
    ) -> LiveAccountDiscoveryResultPageV2:
        query = request.query
        if query.source_ids != (B2B_DIRECTORY_DISCOVERY_SOURCE_ID,):
            raise input_error(
                "B2B_DIRECTORY_DISCOVERY_SOURCE_NOT_ADMITTED",
                "query source IDs do not match the admitted B2B directory source policy",
            )
        captured_at = aware_datetime(datetime.now(UTC)).astimezone(UTC)
        capabilities = self._account_discovery_capabilities_v2
        search_term = query.product_terms[0]
        html = self._fetch_html(build_b2b_gongchang_search_url(search_term))
        candidates = parse_b2b_gongchang_search_results(html)
        observations = tuple(
            self._account_discovery_observation(candidate, query=query, captured_at=captured_at)
            for candidate in candidates
        )
        result_document = {
            "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
            "query_id": query.query_id,
            "query_plan_ref": query.query_plan_ref,
            "query_plan_hash": query.query_plan_hash,
            "query_plan_artifact_ref": query.query_plan_artifact_ref,
            "query_plan_artifact_hash": query.query_plan_artifact_hash,
            "variant_id": query.variant_id,
            "provider_id": B2B_DIRECTORY_DISCOVERY_PROVIDER_ID,
            "execution_mode": ExecutionMode.LIVE.value,
            "scenario_id": None,
            "buyer_signal_type": LiveBuyerSignalType.UNKNOWN.value,
            "qualification_status": "UNVERIFIED",
            "observations": [item.model_dump(mode="json") for item in observations],
            "next_cursor": None,
            "raw_hit_count": len(observations),
            "accepted_hit_count": len(observations),
            "rejected_hit_count": 0,
            "rejection_reason_counts": [],
            "provider_response_hash": canonical_sha256(
                {"schema_version": "b2b-directory-discovery-response-v1"}
            ),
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
            "rejection_reason_counts": (),
            "result_set_hash": result_set_hash,
        }
        provider_receipt_payload_hash = canonical_sha256(page_payload)
        provider_receipt_hmac = self._receipt_hmac(
            _RECEIPT_HMAC_DOMAIN, provider_receipt_payload_hash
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
        expected = self._receipt_hmac(_RECEIPT_HMAC_DOMAIN, verified.provider_receipt_payload_hash)
        return hmac.compare_digest(expected, verified.provider_receipt_hmac)

    def _account_discovery_observation(
        self,
        candidate: B2bSearchCandidate,
        *,
        query: LiveAccountDiscoveryQueryV2,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryCandidateObservationV1:
        stable_hash = canonical_sha256(
            {
                "observation_kind": "ACCOUNT_DISCOVERY",
                "legal_name_hint": candidate.company_name,
                "source_uri": self._public_origin(candidate.profile_url),
            }
        )
        digest = stable_hash.removeprefix("sha256:")
        source_values = {
            "source_id": B2B_DIRECTORY_DISCOVERY_SOURCE_ID,
            "document_id": f"b2bdirectorydoc:{digest}",
            "source_uri": self._public_origin(candidate.profile_url),
            "source_locator_receipt": self._source_locator_receipt(
                candidate.profile_url,
                privacy_scope_ref=query.product_snapshot_ref,
            ),
            "authorization_basis": DataAuthorizationBasis.PUBLIC_CORPORATE,
            "access_method": LiveSourceAccessMethod.PUBLIC_WEB,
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
        return LiveAccountDiscoveryCandidateObservationV1(
            candidate_ref=f"b2bdirectoryaccount:{digest}",
            source_id=B2B_DIRECTORY_DISCOVERY_SOURCE_ID,
            legal_name_hint=candidate.company_name,
            jurisdiction_hint=None,
            registration_identifier_hint=None,
            official_domain_hint=None,
            notice_identifier=f"b2bdirectorynotice:{digest}",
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
        return "hmac-sha256:" + hmac.new(self._hmac_key, encoded, hashlib.sha256).hexdigest()

    @staticmethod
    def _public_origin(source_locator: str) -> str:
        parsed = urlsplit(source_locator)
        return urlunsplit(("https", parsed.netloc, "/", "", ""))

    def _source_locator_receipt(self, source_locator: str, *, privacy_scope_ref: str) -> str:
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


__all__ = [
    "B2B_DIRECTORY_DISCOVERY_PROVIDER_ID",
    "B2B_DIRECTORY_DISCOVERY_SOURCE_ID",
    "B2B_DIRECTORY_DISCOVERY_TERMS_URI",
    "B2bDirectoryDiscoveryProvider",
]
