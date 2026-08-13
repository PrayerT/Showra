"""Canonical LIVE Search adapter for the bounded CNInfo disclosure lookup.

The underlying :mod:`official_disclosure_lookup` adapter returns an official
issuer key and an exact PDF locator.  This module projects only observations
that already contain a complete corporate legal-name hint into the existing
``live-search-contract-v1`` ledger contract.  A CNInfo security short name is
accepted only when an injected exact-operation resolver returns a signed,
allowlisted CNInfo issuer-profile receipt; without that receipt it remains an
unverified identity hint and is rejected.

Exact PDF URLs never enter the Search page.  They are exposed only through an
opt-in, process-local handoff so a ledger sink can encrypt them after the
signed page has been accepted.  The handoff is deliberately a dataclass, not
a Provider DTO, and must not be serialized into Temporal history or a public
API response.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError

from .cninfo_issuer_profile import (
    CninfoIssuerProfileResultV1,
    cninfo_issuer_profile_candidate_ref_v1,
    cninfo_issuer_profile_target_hash_v1,
    cninfo_issuer_profile_target_ref_v1,
)
from .contracts import (
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from .errors import LiveProviderError, input_error, safety_error
from .live_search_contracts import (
    LIVE_SEARCH_METADATA_NOTICE_TITLE,
    LiveBuyerSignalType,
    LiveEvidenceLevel,
    LiveRelatedTargetSearchQueryV1,
    LiveSearchCandidateObservationV1,
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchRejectionReasonCountV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
)
from .official_disclosure_lookup import (
    OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH,
    OFFICIAL_DISCLOSURE_PDF_ORIGIN,
    OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH,
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureDiscoveryTargetV1,
    OfficialDisclosureLookup,
    OfficialDisclosureTargetDiscoveryRequestV1,
)

CNINFO_CANONICAL_SEARCH_PROVIDER_ID = "cninfo-canonical-official-search-v1"
CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION = "adapter-v1"
CNINFO_CANONICAL_SOURCE_ID = "cninfo-official-disclosure"
CNINFO_CANONICAL_SOURCE_POLICY_VERSION = "cninfo-public-disclosure-policy-v1"
CNINFO_CANONICAL_TERMS_URI = "https://www.cninfo.com.cn/"

_SEARCH_RECEIPT_DOMAIN = b"showra-live-search-result-v1\0"
_LOCATOR_RECEIPT_DOMAIN = b"showra-cninfo-canonical-locator-v1\0"
_IDENTIFIER_HEX_TRANSLATION = str.maketrans("0123456789", "ghijklmnop")


@dataclass(frozen=True, slots=True)
class CninfoCanonicalLocatorHandoffV1:
    """One process-local exact-locator handoff for a committed Search item."""

    candidate_ref: str
    source_ref: str
    document_id: str
    issuer_name_hint: str
    security_code: str
    cninfo_organization_id: str
    announcement_id: str
    exact_source_uri: str
    source_locator_hash: str
    source_locator_receipt: str
    lookup_receipt_ref: str
    lookup_receipt_payload_hash: str
    provider_response_hash: str
    provider_receipt_payload_hash: str
    result_set_hash: str
    query_hash: str
    search_attempt_ref: str
    captured_at: datetime


def _resolved_key(value: bytes | str, *, name: str) -> bytes:
    resolved = value.encode("utf-8") if isinstance(value, str) else value
    if not isinstance(resolved, bytes) or len(resolved) < 32:
        raise ValueError(f"{name} must contain at least 32 bytes")
    return resolved


def _document_id(target: OfficialDisclosureDiscoveryTargetV1) -> str:
    digest = hashlib.sha256(target.announcement_id.encode("ascii")).hexdigest()
    return f"cninfo-document:{digest.translate(_IDENTIFIER_HEX_TRANSLATION)}"


def _source_ref(target: OfficialDisclosureDiscoveryTargetV1) -> str:
    digest = target.source_locator_hash.removeprefix("sha256:")
    return f"cninfo-source:{digest.translate(_IDENTIFIER_HEX_TRANSLATION)}"


def _notice_identifier(target: OfficialDisclosureDiscoveryTargetV1) -> str:
    digest = hashlib.sha256(
        f"{target.cninfo_organization_id}\0{target.announcement_id}".encode("ascii")
    ).hexdigest()
    return f"cninfo-notice:{digest.translate(_IDENTIFIER_HEX_TRANSLATION)}"


def build_cninfo_canonical_search_capabilities_v1(
    *,
    response_receipt_key_id: str,
    response_receipt_key_version: str,
    terms_content_hash: str,
    provider_id: str = CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
    provider_version: str = CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
    regions: tuple[str, ...] = ("CN",),
    retention_days: int = 30,
    max_requests_per_minute: int = 10,
    max_page_size: int = 10,
    max_response_bytes: int = 1_000_000,
) -> LiveSearchCapabilitiesV1:
    """Build the secret-free canonical capability projection used by binding plans."""

    return LiveSearchCapabilitiesV1(
        descriptor=ProviderDescriptor(
            provider_id=provider_id,
            provider_version=provider_version,
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ExecutionMode.LIVE,),
            simulation=False,
            network_access=True,
            customer_side_effects=False,
        ),
        source_policies=(
            LiveSourcePolicyV1(
                source_id=CNINFO_CANONICAL_SOURCE_ID,
                policy_version=CNINFO_CANONICAL_SOURCE_POLICY_VERSION,
                access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
                authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
                official_or_authorized_interface=True,
                terms_uri=CNINFO_CANONICAL_TERMS_URI,
                terms_content_hash=terms_content_hash,
                allowed_purposes=("buyer-evidence-research",),
                prohibited_purposes=("personal-contact-enrichment",),
                regions=regions,
                languages=("zh-CN",),
                retention_days=retention_days,
                max_requests_per_minute=max_requests_per_minute,
                max_page_size=max_page_size,
                max_response_bytes=max_response_bytes,
                requires_login=False,
                requires_captcha=False,
                upstream_may_return_personal_data=False,
                persisted_personal_data=False,
                redaction_policy_version="direct-contact-redaction-v1",
                allowed_evidence_levels=(
                    LiveEvidenceLevel.SEARCH_METADATA_HINT,
                    LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
                ),
            ),
        ),
        supports_fetch=True,
        customer_write_operations=False,
        response_receipt_key_id=response_receipt_key_id,
        response_receipt_key_version=response_receipt_key_version,
    )


class CninfoCanonicalSearchProviderV1:
    """Map one signed CNInfo discovery response to canonical Search V1."""

    def __init__(
        self,
        *,
        lookup: OfficialDisclosureLookup,
        source_locator_hmac_key: bytes | str,
        response_receipt_hmac_key: bytes | str,
        response_receipt_key_id: str,
        response_receipt_key_version: str,
        terms_content_hash: str,
        network_policy_hash: str,
        locator_handoff_sink: (
            Callable[[tuple[CninfoCanonicalLocatorHandoffV1, ...]], None] | None
        ) = None,
        provider_id: str = CNINFO_CANONICAL_SEARCH_PROVIDER_ID,
        provider_version: str = CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION,
        regions: tuple[str, ...] = ("CN",),
        retention_days: int = 30,
        max_requests_per_minute: int = 10,
        max_page_size: int = 10,
        max_response_bytes: int = 1_000_000,
    ) -> None:
        if not isinstance(lookup, OfficialDisclosureLookup):
            raise TypeError("lookup must be an OfficialDisclosureLookup")
        locator_key = _resolved_key(
            source_locator_hmac_key,
            name="source_locator_hmac_key",
        )
        receipt_key = _resolved_key(
            response_receipt_hmac_key,
            name="response_receipt_hmac_key",
        )
        if hmac.compare_digest(locator_key, receipt_key):
            raise ValueError("locator and Search receipt keys must be distinct")
        if re.fullmatch(r"sha256:[0-9a-f]{64}", network_policy_hash) is None:
            raise ValueError("network_policy_hash must be one canonical SHA-256 hash")
        self._lookup = lookup
        self._locator_hmac_key = locator_key
        self._receipt_hmac_key = receipt_key
        self._network_policy_hash = network_policy_hash
        self._locator_handoff_sink = locator_handoff_sink
        self._capabilities = build_cninfo_canonical_search_capabilities_v1(
            response_receipt_key_id=response_receipt_key_id,
            response_receipt_key_version=response_receipt_key_version,
            terms_content_hash=terms_content_hash,
            provider_id=provider_id,
            provider_version=provider_version,
            regions=regions,
            retention_days=retention_days,
            max_requests_per_minute=max_requests_per_minute,
            max_page_size=max_page_size,
            max_response_bytes=max_response_bytes,
        )

    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._capabilities

    def search(
        self,
        request: LiveSearchExecutionRequestV1,
        *,
        issuer_profile_resolver: (
            Callable[
                [LiveSearchExecutionRequestV1, OfficialDisclosureDiscoveryTargetV1],
                CninfoIssuerProfileResultV1,
            ]
            | None
        ) = None,
        issuer_profile_receipt_verifier: (
            Callable[[CninfoIssuerProfileResultV1], bool] | None
        ) = None,
    ) -> LiveSearchResultPageV1:
        try:
            request = LiveSearchExecutionRequestV1.model_validate_json(request.model_dump_json())
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "CNINFO_CANONICAL_SEARCH_REQUEST_INVALID",
                "canonical CNInfo Search request failed validation",
            ) from None
        query = request.query
        if (issuer_profile_resolver is None) != (issuer_profile_receipt_verifier is None):
            raise safety_error(
                "CNINFO_ISSUER_PROFILE_RESOLVER_INCOMPLETE",
                "issuer-profile resolver and receipt verifier must be supplied together",
            )
        capabilities_hash = canonical_sha256(self._capabilities)
        policy = self._capabilities.source_policies[0]
        if (
            request.provider_capabilities_hash != capabilities_hash
            or query.source_ids != (policy.source_id,)
            or query.cursor is not None
            or query.page_size > policy.max_page_size
            or any(
                not any(
                    region == covered or ("-" not in covered and region.startswith(covered + "-"))
                    for covered in policy.regions
                )
                for region in query.geographic_regions
            )
        ):
            raise safety_error(
                "CNINFO_CANONICAL_SEARCH_SCOPE_MISMATCH",
                "canonical CNInfo Search crossed its frozen capability",
            )
        terms = tuple(
            dict.fromkeys(
                (
                    *query.product_terms,
                    *(
                        query.target_entity_terms
                        if isinstance(query, LiveRelatedTargetSearchQueryV1)
                        else query.application_terms
                    ),
                )
            )
        )
        if not 2 <= len(terms) <= 8:
            raise input_error(
                "CNINFO_CANONICAL_SEARCH_TERMS_INVALID",
                "canonical CNInfo Search requires two to eight unique terms",
            )
        if isinstance(query, LiveRelatedTargetSearchQueryV1):
            discovery_request = OfficialDisclosureTargetDiscoveryRequestV1(
                product_terms=query.product_terms,
                target_entity_terms=query.target_entity_terms,
                related_entity_observation_ref=query.related_entity_observation_ref,
                related_entity_observation_result_hash=(
                    query.related_entity_observation_result_hash
                ),
                date_from=query.published_after.date(),
                date_to=query.published_before.date(),
                max_results=min(query.page_size, 10),
            )
            discovery = self._lookup.discover(discovery_request)
            receipt_verified = self._lookup.verify_target_discovery_receipt(discovery.receipt)
            discovery_prompt_hash = OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH
        else:
            discovery_request = OfficialDisclosureDiscoveryRequestV1(
                query_terms=terms,
                date_from=query.published_after.date(),
                date_to=query.published_before.date(),
                max_results=min(query.page_size, 10),
            )
            discovery = self._lookup.discover(discovery_request)
            receipt_verified = self._lookup.verify_discovery_receipt(discovery.receipt)
            discovery_prompt_hash = OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH
        if not receipt_verified:
            raise safety_error(
                "CNINFO_DISCOVERY_RECEIPT_INVALID",
                "CNInfo discovery receipt verification failed",
            )
        captured_at = discovery.receipt.looked_up_at
        observations: list[LiveSearchCandidateObservationV1] = []
        accepted_targets: list[OfficialDisclosureDiscoveryTargetV1] = []
        invalid_identity_count = 0
        profile_unresolved_count = 0
        duplicate_issuer_count = 0
        profile_outcomes: list[dict[str, str]] = []
        unique_targets: list[OfficialDisclosureDiscoveryTargetV1] = []
        seen_issuers: set[tuple[str, str]] = set()
        for target in discovery.targets:
            issuer_key = (target.security_code, target.cninfo_organization_id)
            if issuer_key in seen_issuers:
                duplicate_issuer_count += 1
                continue
            seen_issuers.add(issuer_key)
            unique_targets.append(target)
        for target in unique_targets:
            try:
                observation = self._observation(
                    request=request,
                    target=target,
                    captured_at=captured_at,
                    discovery_prompt_hash=discovery_prompt_hash,
                )
            except ValidationError as error:
                # Most CNInfo ``secName`` values are security short names.  A
                # short name remains useful for an issuer-resolution lane but
                # cannot enter the canonical legal-name candidate contract.
                if any(item["loc"] == ("legal_name_hint",) for item in error.errors()):
                    if issuer_profile_resolver is None:
                        invalid_identity_count += 1
                        continue
                    try:
                        profile = issuer_profile_resolver(request, target)
                    except LiveProviderError as profile_error:
                        profile_unresolved_count += 1
                        profile_outcomes.append(
                            {
                                "target_hash": cninfo_issuer_profile_target_hash_v1(target),
                                "outcome_hash": canonical_sha256(
                                    {
                                        "status": "UNRESOLVED",
                                        "error_code": profile_error.code,
                                    }
                                ),
                            }
                        )
                        continue
                    if (
                        not isinstance(profile, CninfoIssuerProfileResultV1)
                        or issuer_profile_receipt_verifier(profile) is not True
                        or profile.parent_search_attempt_ref != request.search_attempt_ref
                        or profile.provider_binding_ref != request.provider_binding_ref
                        or profile.target_ref != cninfo_issuer_profile_target_ref_v1(target)
                        or profile.target_hash != cninfo_issuer_profile_target_hash_v1(target)
                        or profile.canonical_candidate_ref
                        != cninfo_issuer_profile_candidate_ref_v1(target)
                        or profile.security_code != target.security_code
                        or profile.cninfo_organization_id != target.cninfo_organization_id
                        or profile.issuer_name_hint != target.issuer_name_hint
                        or profile.security_short_name != target.issuer_name_hint
                        or profile.captured_at < captured_at
                    ):
                        raise safety_error(
                            "CNINFO_ISSUER_PROFILE_RECEIPT_MISMATCH",
                            "issuer-profile result is outside the discovery lineage",
                        ) from None
                    captured_at = max(captured_at, profile.captured_at)
                    observation = self._observation(
                        request=request,
                        target=target,
                        captured_at=captured_at,
                        legal_name_hint=profile.legal_name,
                        jurisdiction_hint=profile.geographic_region,
                        issuer_profile_result_hash=profile.result_hash,
                        issuer_profile_allowlisted_hash=(profile.allowlisted_profile_hash),
                        discovery_prompt_hash=discovery_prompt_hash,
                    )
                    profile_outcomes.append(
                        {
                            "target_hash": profile.target_hash,
                            "outcome_hash": profile.result_hash,
                        }
                    )
                else:
                    raise
            observations.append(observation)
            accepted_targets.append(target)

        observations = [
            observation.model_copy(
                update={
                    "source_refs": tuple(
                        source.model_copy(update={"captured_at": captured_at})
                        for source in observation.source_refs
                    )
                }
            )
            for observation in observations
        ]

        upstream_filtered_count = max(
            0,
            discovery.receipt.returned_announcement_count - len(discovery.targets),
        )
        rejection_counts = []
        if invalid_identity_count:
            rejection_counts.append(
                LiveSearchRejectionReasonCountV1(
                    reason_code="CNINFO_ISSUER_LEGAL_NAME_UNVERIFIED",
                    count=invalid_identity_count,
                )
            )
        if profile_unresolved_count:
            rejection_counts.append(
                LiveSearchRejectionReasonCountV1(
                    reason_code="CNINFO_ISSUER_PROFILE_UNRESOLVED",
                    count=profile_unresolved_count,
                )
            )
        if duplicate_issuer_count:
            rejection_counts.append(
                LiveSearchRejectionReasonCountV1(
                    reason_code="CNINFO_DUPLICATE_ISSUER_TARGET_REJECTED",
                    count=duplicate_issuer_count,
                )
            )
        if upstream_filtered_count:
            rejection_counts.append(
                LiveSearchRejectionReasonCountV1(
                    reason_code="CNINFO_DISCLOSURE_TARGET_REJECTED",
                    count=upstream_filtered_count,
                )
            )
        rejection_counts.sort(key=lambda item: item.reason_code)
        rejected_hit_count = sum(item.count for item in rejection_counts)
        provider_response_hash = discovery.result_hash
        if profile_outcomes:
            provider_response_hash = canonical_sha256(
                {
                    "schema_version": "showra.cninfo-search-profile-composite.v1",
                    "discovery_result_hash": discovery.result_hash,
                    "issuer_profile_outcomes": profile_outcomes,
                }
            )
        result_projection = {
            "contract_version": "live-search-contract-v1",
            "query_id": query.query_id,
            "provider_id": self._capabilities.descriptor.provider_id,
            "execution_mode": ExecutionMode.LIVE.value,
            "scenario_id": None,
            "observations": [item.model_dump(mode="json") for item in observations],
            "next_cursor": None,
            "raw_hit_count": len(observations) + rejected_hit_count,
            "accepted_hit_count": len(observations),
            "rejected_hit_count": rejected_hit_count,
            "rejection_reason_counts": [item.model_dump(mode="json") for item in rejection_counts],
            "provider_response_hash": provider_response_hash,
        }
        result_set_hash = canonical_sha256(result_projection)
        page_payload = {
            "contract_version": "live-search-contract-v1",
            "query_id": query.query_id,
            "provider_id": self._capabilities.descriptor.provider_id,
            "search_attempt_ref": request.search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_nonce": request.request_nonce,
            "provider_capabilities_hash": request.provider_capabilities_hash,
            "query_hash": request.query_hash,
            "captured_at": captured_at,
            "response_receipt_key_id": self._capabilities.response_receipt_key_id,
            "response_receipt_key_version": (self._capabilities.response_receipt_key_version),
            "execution_mode": ExecutionMode.LIVE,
            "scenario_id": None,
            "observations": tuple(observations),
            "next_cursor": None,
            "raw_hit_count": len(observations) + rejected_hit_count,
            "accepted_hit_count": len(observations),
            "rejected_hit_count": rejected_hit_count,
            "rejection_reason_counts": tuple(rejection_counts),
            "provider_response_hash": provider_response_hash,
            "result_set_hash": result_set_hash,
        }
        receipt_payload_hash = canonical_sha256(page_payload)
        page = LiveSearchResultPageV1(
            **page_payload,
            provider_receipt_payload_hash=receipt_payload_hash,
            provider_receipt_hmac=self._sign_search_receipt(receipt_payload_hash),
        )
        if self._locator_handoff_sink is not None:
            handoffs = tuple(
                self._handoff(
                    request=request,
                    page=page,
                    observation=observation,
                    target=target,
                )
                for observation, target in zip(
                    page.observations,
                    accepted_targets,
                    strict=True,
                )
            )
            self._locator_handoff_sink(handoffs)
        return page

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        try:
            page = LiveSearchResultPageV1.model_validate_json(page.model_dump_json())
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            page.provider_id != self._capabilities.descriptor.provider_id
            or page.provider_capabilities_hash != canonical_sha256(self._capabilities)
            or page.response_receipt_key_id != self._capabilities.response_receipt_key_id
            or page.response_receipt_key_version != self._capabilities.response_receipt_key_version
        ):
            return False
        return hmac.compare_digest(
            self._sign_search_receipt(page.provider_receipt_payload_hash),
            page.provider_receipt_hmac,
        )

    def verify_locator_handoff(
        self,
        handoff: CninfoCanonicalLocatorHandoffV1,
    ) -> bool:
        """Verify the process-local exact locator before encrypted persistence."""

        if not isinstance(handoff, CninfoCanonicalLocatorHandoffV1):
            return False
        expected_hash = (
            "sha256:" + hashlib.sha256(handoff.exact_source_uri.encode("utf-8")).hexdigest()
        )
        if not hmac.compare_digest(expected_hash, handoff.source_locator_hash):
            return False
        return hmac.compare_digest(
            self._source_locator_receipt_from_handoff(handoff),
            handoff.source_locator_receipt,
        )

    def network_policy_hash(self) -> str:
        """Return the credential-free policy hash used to seal the registry."""

        return self._network_policy_hash

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        del source
        raise safety_error(
            "CNINFO_CANONICAL_FETCH_REQUIRES_EXACT_OPERATION",
            "SourceFetch must use a preclaimed attempt and encrypted locator",
        )

    def _observation(
        self,
        *,
        request: LiveSearchExecutionRequestV1,
        target: OfficialDisclosureDiscoveryTargetV1,
        captured_at: datetime,
        legal_name_hint: str | None = None,
        jurisdiction_hint: str = "CN",
        issuer_profile_result_hash: str | None = None,
        issuer_profile_allowlisted_hash: str | None = None,
        discovery_prompt_hash: str = OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH,
    ) -> LiveSearchCandidateObservationV1:
        source_ref = _source_ref(target)
        document_id = _document_id(target)
        candidate_ref = cninfo_issuer_profile_candidate_ref_v1(target)
        locator_receipt = self._source_locator_receipt(
            request=request,
            target=target,
            source_ref=source_ref,
            candidate_ref=candidate_ref,
            document_id=document_id,
            issuer_name_hint=legal_name_hint or target.issuer_name_hint,
        )
        search_metadata_hash = canonical_sha256(
            {
                "candidate_ref": candidate_ref,
                "discovery_candidate_ref_hash": canonical_sha256({"value": target.candidate_ref}),
                "cninfo_organization_id_hash": canonical_sha256(
                    {"value": target.cninfo_organization_id}
                ),
                "document_id": document_id,
                "lookup_prompt_hash": discovery_prompt_hash,
                "lookup_receipt_payload_hash": target.lookup_receipt_payload_hash,
                "lookup_receipt_ref": target.lookup_receipt_ref,
                "issuer_profile_result_hash": issuer_profile_result_hash,
                "issuer_profile_allowlisted_hash": issuer_profile_allowlisted_hash,
                "security_code_hash": canonical_sha256({"value": target.security_code}),
                "source_locator_hash": target.source_locator_hash,
                "title_hash": canonical_sha256({"value": target.title}),
            }
        )
        public_origin = f"{OFFICIAL_DISCLOSURE_PDF_ORIGIN}/"
        frozen_source = LiveSearchSourceRefV1(
            source_ref=source_ref,
            source_id=CNINFO_CANONICAL_SOURCE_ID,
            document_id=document_id,
            source_uri=public_origin,
            source_locator_receipt=locator_receipt,
            authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
            access_method=LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
            terms_content_hash=(self._capabilities.source_policies[0].terms_content_hash),
            published_at=target.published_at,
            expires_at=None,
            captured_at=captured_at,
            evidence_level=LiveEvidenceLevel.SEARCH_METADATA_HINT,
            search_metadata_hash=search_metadata_hash,
        )
        return LiveSearchCandidateObservationV1(
            candidate_ref=candidate_ref,
            source_id=CNINFO_CANONICAL_SOURCE_ID,
            legal_name_hint=legal_name_hint or target.issuer_name_hint,
            jurisdiction_hint=jurisdiction_hint,
            registration_identifier_hint=None,
            official_domain_hint=None,
            notice_identifier=_notice_identifier(target),
            notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
            buyer_signal_type_hint=LiveBuyerSignalType.UNKNOWN,
            published_at=target.published_at,
            expires_at=None,
            sanitized_snippet=None,
            source_refs=(frozen_source,),
            simulation=False,
        )

    def _handoff(
        self,
        *,
        request: LiveSearchExecutionRequestV1,
        page: LiveSearchResultPageV1,
        observation: LiveSearchCandidateObservationV1,
        target: OfficialDisclosureDiscoveryTargetV1,
    ) -> CninfoCanonicalLocatorHandoffV1:
        source = observation.source_refs[0]
        return CninfoCanonicalLocatorHandoffV1(
            candidate_ref=observation.candidate_ref,
            source_ref=source.source_ref,
            document_id=source.document_id,
            issuer_name_hint=observation.legal_name_hint,
            security_code=target.security_code,
            cninfo_organization_id=target.cninfo_organization_id,
            announcement_id=target.announcement_id,
            exact_source_uri=target.official_pdf_url,
            source_locator_hash=target.source_locator_hash,
            source_locator_receipt=source.source_locator_receipt,
            lookup_receipt_ref=target.lookup_receipt_ref,
            lookup_receipt_payload_hash=target.lookup_receipt_payload_hash,
            provider_response_hash=page.provider_response_hash,
            provider_receipt_payload_hash=page.provider_receipt_payload_hash,
            result_set_hash=page.result_set_hash,
            query_hash=page.query_hash,
            search_attempt_ref=request.search_attempt_ref,
            captured_at=page.captured_at,
        )

    def _source_locator_receipt(
        self,
        *,
        request: LiveSearchExecutionRequestV1,
        target: OfficialDisclosureDiscoveryTargetV1,
        source_ref: str,
        candidate_ref: str,
        document_id: str,
        issuer_name_hint: str,
    ) -> str:
        payload_hash = canonical_sha256(
            {
                "announcement_id": target.announcement_id,
                "candidate_ref": candidate_ref,
                "cninfo_organization_id": target.cninfo_organization_id,
                "document_id": document_id,
                "exact_source_uri": target.official_pdf_url,
                "issuer_name_hint": issuer_name_hint,
                "lookup_receipt_payload_hash": target.lookup_receipt_payload_hash,
                "lookup_receipt_ref": target.lookup_receipt_ref,
                "search_attempt_ref": request.search_attempt_ref,
                "security_code": target.security_code,
                "source_locator_hash": target.source_locator_hash,
                "source_ref": source_ref,
            }
        )
        return (
            "hmac-sha256:"
            + hmac.new(
                self._locator_hmac_key,
                _LOCATOR_RECEIPT_DOMAIN + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )

    def _source_locator_receipt_from_handoff(
        self,
        handoff: CninfoCanonicalLocatorHandoffV1,
    ) -> str:
        payload_hash = canonical_sha256(
            {
                "announcement_id": handoff.announcement_id,
                "candidate_ref": handoff.candidate_ref,
                "cninfo_organization_id": handoff.cninfo_organization_id,
                "document_id": handoff.document_id,
                "exact_source_uri": handoff.exact_source_uri,
                "issuer_name_hint": handoff.issuer_name_hint,
                "lookup_receipt_payload_hash": handoff.lookup_receipt_payload_hash,
                "lookup_receipt_ref": handoff.lookup_receipt_ref,
                "search_attempt_ref": handoff.search_attempt_ref,
                "security_code": handoff.security_code,
                "source_locator_hash": handoff.source_locator_hash,
                "source_ref": handoff.source_ref,
            }
        )
        return (
            "hmac-sha256:"
            + hmac.new(
                self._locator_hmac_key,
                _LOCATOR_RECEIPT_DOMAIN + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )

    def _sign_search_receipt(self, payload_hash: str) -> str:
        return (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                _SEARCH_RECEIPT_DOMAIN + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )


__all__ = [
    "CNINFO_CANONICAL_SEARCH_PROVIDER_ID",
    "CNINFO_CANONICAL_SEARCH_PROVIDER_VERSION",
    "CNINFO_CANONICAL_SOURCE_ID",
    "CNINFO_CANONICAL_SOURCE_POLICY_VERSION",
    "CNINFO_CANONICAL_TERMS_URI",
    "CninfoCanonicalLocatorHandoffV1",
    "CninfoCanonicalSearchProviderV1",
    "build_cninfo_canonical_search_capabilities_v1",
]
