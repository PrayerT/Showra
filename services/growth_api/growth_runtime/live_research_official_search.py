"""Approved official-disclosure Search -> fetch bridge for LIVE TeamRun V2.

The bridge is invoked by the Search-stage Temporal Activity only after the
AccountResearcher QueryPlan and the independent RiskReviewer ALLOW decision
have both been persisted and revalidated.  It performs public, read-only I/O
and returns a bounded receipt/evidence document for a later PostgreSQL CAS.

It deliberately does not create a legal entity, qualify an account, infer a
candidate region, create a Journey, or perform a customer-side write.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from datetime import date, datetime, timedelta
from typing import Literal, Protocol

from pydantic import Field, model_validator

from providers.contracts import DataAuthorizationBasis, canonical_sha256
from providers.errors import LiveProviderError
from providers.live_source_fetch_contracts import (
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.official_disclosure_lookup import OfficialDisclosureLookup
from providers.official_public_document import OfficialPublicDocumentProvider

from .journey_contracts import Reference, StrictJourneyRuntimeDTO
from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    AccountDiscoverySourceTypeV2,
    canonical_live_research_agent_hash,
)
from .live_research_exact_search_contracts import (
    ExactSearchExecutionDispositionV1,
    ExactSearchPreparationStatusV1,
    LiveResearchExactSearchPreparationReceiptV1,
    LiveResearchExactSearchProviderSnapshotV1,
)
from .live_research_official_document_authority import (
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
    LiveOfficialResearchCycleAuthorityV1,
    OfficialPublicDocumentFetchAuthorityV1,
    assert_live_official_research_cycle_consumption_v1,
    assert_official_public_document_fetch_request_v1,
)
from .pilot_account_discovery import (
    PilotOfficialDisclosureDiscoveryBatch,
    PilotOfficialEvidenceTarget,
    run_pilot_official_disclosure_discovery,
)
from .pilot_official_evidence import (
    PilotOfficialEvidenceBundleV1,
    PilotOfficialEvidenceError,
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)

LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_SCHEMA_V1 = (
    "showra.growth.live-research-official-search-result.v1"
)
LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1 = "cninfo-query-first-official-pdf-fetch-v1"
LIVE_RESEARCH_OFFICIAL_SEARCH_MAX_TARGET_FETCHES_V1 = 6
LIVE_RESEARCH_OFFICIAL_PROVIDER_AUTHORITY_WINDOW_V2 = timedelta(hours=4)
LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_SCHEMA_V1 = (
    "showra.growth.live-research-official-execution-admission.v1"
)

_TERMS_URI = "https://www.cninfo.com.cn/new/index"
_ROUTES = (
    SourceFetchRoutePolicyV2(
        host="static.cninfo.com.cn",
        allowed_path_prefixes=("/finalpage/",),
        allowed_query_keys=(),
    ),
)
_TERMS_HASH = canonical_sha256(
    {
        "schema_version": "showra.growth.live-official-disclosure-terms.v1",
        "terms_uri": _TERMS_URI,
        "authorization_basis": "PUBLIC_CORPORATE",
        "purpose": "buyer-evidence-research",
        "remote_terms_content_verified": False,
        "publisher_signature_claimed": False,
    }
)
LIVE_RESEARCH_OFFICIAL_TERMS_CONTENT_HASH_V1 = _TERMS_HASH
_SOURCE_POLICY_HASH = canonical_sha256(
    {
        "schema_version": "showra.growth.live-official-disclosure-source-policy.v1",
        "routes": [item.model_dump(mode="json") for item in _ROUTES],
        "allowed_media_types": ["application/pdf"],
        "requires_login": False,
        "requires_captcha": False,
        "personal_data_persistence": False,
        "semantic_grants": [],
    }
)
_NETWORK_POLICY_HASH = canonical_sha256(
    {
        "schema_version": "showra.growth.live-official-disclosure-network-policy.v1",
        "lookup": "GET https://www.cninfo.com.cn/new/fulltextSearch/full",
        "fetch_routes": [item.model_dump(mode="json") for item in _ROUTES],
        "https_only": True,
        "redirects": 0,
        "proxy_environment_trusted": False,
        "customer_side_effects": 0,
    }
)


class LiveResearchOfficialSearchConfigurationError(RuntimeError):
    """A production receipt-key or immutable adapter configuration is absent."""


class LiveResearchOfficialSearchExecutionError(RuntimeError):
    """The bounded official route could not produce a safe execution result."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class LiveResearchOfficialSourceFetchAuthorityV1(StrictJourneyRuntimeDTO):
    """Independent bounded authority for official PDF reads after Search."""

    schema_version: Literal["showra.growth.live-research-official-source-fetch-authority.v1"] = (
        "showra.growth.live-research-official-source-fetch-authority.v1"
    )
    authority_ref: Reference
    authority_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    mandate_authority_ref: Reference
    mandate_authority_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_policy_set_ref: Reference = "source-policy-set:cninfo-official-pdf-v1"
    source_policy_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    network_policy_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    allowed_hosts: tuple[Literal["static.cninfo.com.cn"], ...] = ("static.cninfo.com.cn",)
    allowed_path_prefixes: tuple[Literal["/finalpage/"], ...] = ("/finalpage/",)
    authorization_basis: Literal["PUBLIC_CORPORATE"] = "PUBLIC_CORPORATE"
    purpose: Literal["buyer-evidence-research"] = OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1
    max_fetch_attempts: int = Field(ge=1, le=6)
    max_response_bytes: Literal[5_000_000] = 5_000_000
    max_pdf_pages: Literal[200] = 200
    max_projection_pages: Literal[60] = 60
    receipt_key_id: Reference = "live-official-document-fetch-receipt-key"
    receipt_key_version: Reference
    receipt_key_sha256: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    persisted_personal_data: Literal[False] = False
    customer_write_operations: Literal[False] = False
    customer_side_effects: Literal[False] = False

    @model_validator(mode="after")
    def authority_is_hash_bound(self) -> LiveResearchOfficialSourceFetchAuthorityV1:
        expected = canonical_sha256(
            self.model_dump(mode="json", exclude={"authority_ref", "authority_hash"})
        )
        if (
            self.authority_hash != expected
            or self.authority_ref != f"official-source-fetch-authority:{expected[7:39]}"
        ):
            raise ValueError("official SourceFetch authority hash is invalid")
        return self


def build_live_research_official_source_fetch_authority_v1(
    *,
    mandate_authority: OfficialPublicDocumentFetchAuthorityV1,
    mandate_authority_hash: str,
    receipt_key_version: str,
    receipt_key_sha256: str,
) -> LiveResearchOfficialSourceFetchAuthorityV1:
    assert_official_public_document_fetch_request_v1(
        mandate_authority,
        authority_hash=mandate_authority_hash,
        host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
        purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
        fetch_count=mandate_authority.max_fetches_per_search,
    )
    body = {
        "schema_version": ("showra.growth.live-research-official-source-fetch-authority.v1"),
        "mandate_authority_ref": (
            f"official-public-document-fetch-authority:{mandate_authority_hash[:32]}"
        ),
        "mandate_authority_hash": mandate_authority_hash,
        "source_policy_set_ref": "source-policy-set:cninfo-official-pdf-v1",
        "source_policy_hash": _SOURCE_POLICY_HASH,
        "network_policy_hash": _NETWORK_POLICY_HASH,
        "allowed_hosts": ("static.cninfo.com.cn",),
        "allowed_path_prefixes": ("/finalpage/",),
        "authorization_basis": "PUBLIC_CORPORATE",
        "purpose": OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
        "max_fetch_attempts": mandate_authority.max_fetches_per_search,
        "max_response_bytes": 5_000_000,
        "max_pdf_pages": 200,
        "max_projection_pages": 60,
        "receipt_key_id": "live-official-document-fetch-receipt-key",
        "receipt_key_version": receipt_key_version,
        "receipt_key_sha256": receipt_key_sha256,
        "persisted_personal_data": False,
        "customer_write_operations": False,
        "customer_side_effects": False,
    }
    authority_hash = canonical_sha256(body)
    return LiveResearchOfficialSourceFetchAuthorityV1(
        **body,
        authority_ref=f"official-source-fetch-authority:{authority_hash[7:39]}",
        authority_hash=authority_hash,
    )


class LiveResearchOfficialExecutionAdmissionV1(StrictJourneyRuntimeDTO):
    """Explicit authority for the narrow TeamRun-only official bridge.

    The generic exact-search V1 receipt intentionally remains fail closed for
    legacy Study/SearchRun materialization.  This separate admission proves
    that only one public official Search GET and up to six independently
    authorized official PDF GETs may run, with no legacy materialization,
    monetary spend, qualification, Journey, or customer-side write.
    """

    schema_version: Literal["showra.growth.live-research-official-execution-admission.v1"] = (
        LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    admission_ref: Reference
    admission_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    exact_search_preparation_ref: Reference
    exact_search_preparation_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    generic_preparation_execution_disposition: Literal["BLOCKED_CONTRACT_GAP"] = (
        "BLOCKED_CONTRACT_GAP"
    )
    generic_preparation_execution_admitted: Literal[False] = False
    query_plan_ref: Reference
    query_plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    variant_id: Reference
    frozen_regions: tuple[str, ...] = Field(min_length=1, max_length=8)
    search_provider_binding_ref: Reference
    search_provider_binding_fingerprint: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    search_provider_admission_ref: Reference
    search_provider_admission_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    search_provider_operation_scope: Literal["SEARCH_ONLY"] = "SEARCH_ONLY"
    search_provider_call_limit: Literal[1] = 1
    mandate_official_document_fetch_authority_ref: Reference
    mandate_official_document_fetch_authority_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    mandate_official_research_cycle_authority_ref: Reference | None = None
    mandate_official_research_cycle_authority_hash: str | None = Field(
        default=None,
        pattern=r"^[a-f0-9]{64}$",
    )
    source_fetch_authority_ref: Reference
    source_fetch_authority_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    source_fetch_attempt_limit: int = Field(ge=1, le=6)
    authorized_network_operations: tuple[
        Literal[
            "CNINFO_OFFICIAL_DISCLOSURE_SEARCH_GET",
            "CNINFO_OFFICIAL_PDF_FETCH_GET",
        ],
        ...,
    ] = (
        "CNINFO_OFFICIAL_DISCLOSURE_SEARCH_GET",
        "CNINFO_OFFICIAL_PDF_FETCH_GET",
    )
    monetary_cost_limit_micros: Literal[0] = 0
    legacy_hypothesis_write_count: Literal[0] = 0
    legacy_study_write_count: Literal[0] = 0
    legacy_search_run_write_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    admitted: Literal[True] = True
    reason_codes: tuple[str, ...] = (
        "TEAM_RUN_OFFICIAL_PUBLIC_DISCLOSURE_BRIDGE_ADMITTED",
        "GENERIC_LEGACY_MATERIALIZATION_REMAINS_BLOCKED",
        "SEARCH_AND_SOURCE_FETCH_AUTHORITIES_FROZEN_SEPARATELY",
        "ZERO_COST_READ_ONLY_NETWORK_SCOPE",
    )

    @model_validator(mode="after")
    def admission_is_hash_bound(self) -> LiveResearchOfficialExecutionAdmissionV1:
        cycle_values = (
            self.mandate_official_research_cycle_authority_ref,
            self.mandate_official_research_cycle_authority_hash,
        )
        if any(value is None for value in cycle_values) != all(
            value is None for value in cycle_values
        ):
            raise ValueError("official cycle admission lineage must be atomic")
        if self.authorized_network_operations != (
            "CNINFO_OFFICIAL_DISCLOSURE_SEARCH_GET",
            "CNINFO_OFFICIAL_PDF_FETCH_GET",
        ):
            raise ValueError("official execution admission operations drifted")
        body = self.model_dump(mode="json", exclude={"admission_ref", "admission_hash"})
        expected_hashes = [canonical_sha256(body)]
        if all(value is None for value in cycle_values):
            legacy = dict(body)
            legacy.pop("mandate_official_research_cycle_authority_ref")
            legacy.pop("mandate_official_research_cycle_authority_hash")
            expected_hashes.append(canonical_sha256(legacy))
        if not any(
            self.admission_hash == expected
            and self.admission_ref == f"official-execution-admission:{expected[7:39]}"
            for expected in expected_hashes
        ):
            raise ValueError("official execution admission hash is invalid")
        return self


def build_live_research_official_execution_admission_v1(
    *,
    preparation_receipt: LiveResearchExactSearchPreparationReceiptV1,
    provider_snapshot: LiveResearchExactSearchProviderSnapshotV1,
    execution_request: LiveResearchOfficialSearchExecutionRequestV1,
) -> LiveResearchOfficialExecutionAdmissionV1:
    """Admit only the exact public bridge that closes V1's declared gaps."""

    if (
        preparation_receipt.status is not ExactSearchPreparationStatusV1.PREPARED
        or preparation_receipt.execution_disposition
        is not ExactSearchExecutionDispositionV1.BLOCKED_CONTRACT_GAP
        or preparation_receipt.execution_admitted
    ):
        raise ValueError("official bridge requires a fail-closed PREPARED V1 receipt")
    variant = _selected_official_variant(execution_request.query_plan)
    assert variant is not None  # request validation already proves this.
    plans = tuple(
        item for item in preparation_receipt.variant_plans if item.variant_id == variant.variant_id
    )
    if len(plans) != 1:
        raise ValueError("official bridge variant is absent from exact preparation")
    exact_query = plans[0].search_run_plan.query_document
    if (
        exact_query.query_plan_ref != execution_request.query_plan.plan_ref
        or exact_query.query_plan_hash
        != canonical_live_research_agent_hash(execution_request.query_plan)
        or plans[0].study_plan.query_plan_artifact_ref != execution_request.query_plan_artifact_ref
        or plans[0].study_plan.query_plan_artifact_hash
        != execution_request.query_plan_artifact_hash
        or exact_query.variant_id != variant.variant_id
        or exact_query.product_terms != variant.product_terms
        or exact_query.application_terms != variant.application_terms
        or exact_query.direct_account_role_terms != variant.direct_account_role_terms
        or exact_query.negative_terms != variant.negative_terms
        or exact_query.regions != execution_request.allowed_regions
        or exact_query.source_types != (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
        or exact_query.max_pages != 1
        or exact_query.max_calls != 1
        or exact_query.max_cost_micros != 0
        or (
            execution_request.official_research_cycle_authority is None
            and (
                exact_query.published_after.date() != execution_request.date_from
                or exact_query.published_before.date() != execution_request.date_to
            )
        )
        or (
            execution_request.official_research_cycle_authority is not None
            and (
                execution_request.date_from < exact_query.published_after.date()
                or execution_request.date_to > exact_query.published_before.date()
            )
        )
    ):
        raise ValueError("official execution request drifted from exact Agent plan")
    if (
        provider_snapshot.organization_id != execution_request.organization_id
        or provider_snapshot.provider_binding_ref != exact_query.provider_binding_ref
        or provider_snapshot.provider_binding_fingerprint
        != exact_query.provider_binding_fingerprint
        or provider_snapshot.provider_admission_ref != exact_query.provider_admission_ref
        or provider_snapshot.provider_admission_hash != exact_query.provider_admission_hash
        or provider_snapshot.provider_id != "cninfo-official-disclosure-lookup-v1"
        or provider_snapshot.provider_version != LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1
        or provider_snapshot.authorization_basis != "PUBLIC_CORPORATE"
        or provider_snapshot.access_method != "OFFICIAL_PUBLIC_API"
        or provider_snapshot.operation_scope != "SEARCH_ONLY"
        or provider_snapshot.max_source_fetches != 0
        or provider_snapshot.source_types != (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
        or provider_snapshot.stage_call_limit != 1
        or provider_snapshot.stage_cost_limit_micros != 0
        or provider_snapshot.max_cost_micros_per_request != 0
        or provider_snapshot.response_receipt_key_sha256 is None
    ):
        raise ValueError("official public Search authority is not exact or zero-cost")
    fetch = execution_request.source_fetch_authority
    mandate_authority = execution_request.official_public_document_fetch_authority
    mandate_authority_hash = execution_request.official_public_document_fetch_authority_hash
    assert_official_public_document_fetch_request_v1(
        mandate_authority,
        authority_hash=mandate_authority_hash,
        host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
        purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
        fetch_count=fetch.max_fetch_attempts,
    )
    if fetch.mandate_authority_hash != mandate_authority_hash or fetch.mandate_authority_ref != (
        f"official-public-document-fetch-authority:{mandate_authority_hash[:32]}"
    ):
        raise ValueError("official SourceFetch authority is not Mandate-rooted")
    body = {
        "schema_version": LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_SCHEMA_V1,
        "organization_id": execution_request.organization_id,
        "team_run_id": execution_request.team_run_id,
        "exact_search_preparation_ref": preparation_receipt.preparation_ref,
        "exact_search_preparation_hash": preparation_receipt.receipt_hash,
        "generic_preparation_execution_disposition": "BLOCKED_CONTRACT_GAP",
        "generic_preparation_execution_admitted": False,
        "query_plan_ref": execution_request.query_plan.plan_ref,
        "query_plan_hash": canonical_live_research_agent_hash(execution_request.query_plan),
        "query_plan_artifact_ref": execution_request.query_plan_artifact_ref,
        "query_plan_artifact_hash": execution_request.query_plan_artifact_hash,
        "variant_id": variant.variant_id,
        "frozen_regions": execution_request.allowed_regions,
        "search_provider_binding_ref": provider_snapshot.provider_binding_ref,
        "search_provider_binding_fingerprint": (provider_snapshot.provider_binding_fingerprint),
        "search_provider_admission_ref": provider_snapshot.provider_admission_ref,
        "search_provider_admission_hash": provider_snapshot.provider_admission_hash,
        "search_provider_operation_scope": "SEARCH_ONLY",
        "search_provider_call_limit": 1,
        "mandate_official_document_fetch_authority_ref": (fetch.mandate_authority_ref),
        "mandate_official_document_fetch_authority_hash": mandate_authority_hash,
        "mandate_official_research_cycle_authority_ref": (
            execution_request.official_research_cycle_authority.authority_ref
            if execution_request.official_research_cycle_authority is not None
            else None
        ),
        "mandate_official_research_cycle_authority_hash": (
            execution_request.official_research_cycle_authority_hash
        ),
        "source_fetch_authority_ref": fetch.authority_ref,
        "source_fetch_authority_hash": fetch.authority_hash,
        "source_fetch_attempt_limit": fetch.max_fetch_attempts,
        "authorized_network_operations": (
            "CNINFO_OFFICIAL_DISCLOSURE_SEARCH_GET",
            "CNINFO_OFFICIAL_PDF_FETCH_GET",
        ),
        "monetary_cost_limit_micros": 0,
        "legacy_hypothesis_write_count": 0,
        "legacy_study_write_count": 0,
        "legacy_search_run_write_count": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "admitted": True,
        "reason_codes": (
            "TEAM_RUN_OFFICIAL_PUBLIC_DISCLOSURE_BRIDGE_ADMITTED",
            "GENERIC_LEGACY_MATERIALIZATION_REMAINS_BLOCKED",
            "SEARCH_AND_SOURCE_FETCH_AUTHORITIES_FROZEN_SEPARATELY",
            "ZERO_COST_READ_ONLY_NETWORK_SCOPE",
        ),
    }
    admission_hash = canonical_sha256(body)
    return LiveResearchOfficialExecutionAdmissionV1(
        **body,
        admission_ref=f"official-execution-admission:{admission_hash[7:39]}",
        admission_hash=admission_hash,
    )


class LiveResearchOfficialSearchExecutionRequestV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-research-official-search-request.v1"] = (
        "showra.growth.live-research-official-search-request.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    query_plan: AccountDiscoveryQueryPlanV2
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    date_from: date
    date_to: date
    allowed_regions: tuple[str, ...] = Field(min_length=1, max_length=8)
    official_public_document_fetch_authority: OfficialPublicDocumentFetchAuthorityV1
    official_public_document_fetch_authority_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1 | None = None
    official_research_cycle_authority_hash: str | None = Field(
        default=None,
        pattern=r"^[a-f0-9]{64}$",
    )
    source_fetch_authority: LiveResearchOfficialSourceFetchAuthorityV1
    max_target_fetches: int = Field(
        default=LIVE_RESEARCH_OFFICIAL_SEARCH_MAX_TARGET_FETCHES_V1,
        ge=1,
        le=6,
    )
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def request_is_agent_owned_and_bounded(
        self,
    ) -> LiveResearchOfficialSearchExecutionRequestV1:
        if self.date_from >= self.date_to:
            raise ValueError("official disclosure publication window is invalid")
        if self.query_plan_artifact_hash != canonical_live_research_agent_hash(self.query_plan):
            raise ValueError("query-plan Artifact hash does not bind the Agent plan")
        variant = _selected_official_variant(self.query_plan)
        if variant is None:
            raise ValueError("Agent QueryPlan has no regulatory-disclosure variant")
        if tuple(variant.regions) != self.allowed_regions:
            raise ValueError("official variant regions changed after deterministic admission")
        if (
            variant.source_types != (AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,)
            or variant.max_cost_micros != 0
            or variant.max_pages != 1
            or variant.max_calls != 1
            or variant.cursor_strategy != "FIRST_PAGE_ONLY"
        ):
            raise ValueError("official discovery requires one zero-cost bounded regulatory call")
        if self.max_target_fetches != self.source_fetch_authority.max_fetch_attempts:
            raise ValueError("official SourceFetch count exceeds its separate authority")
        assert_official_public_document_fetch_request_v1(
            self.official_public_document_fetch_authority,
            authority_hash=self.official_public_document_fetch_authority_hash,
            host=OFFICIAL_PUBLIC_DOCUMENT_FETCH_HOST_V1,
            purpose=OFFICIAL_PUBLIC_DOCUMENT_FETCH_PURPOSE_V1,
            fetch_count=self.max_target_fetches,
        )
        if (
            self.source_fetch_authority.mandate_authority_hash
            != self.official_public_document_fetch_authority_hash
            or self.source_fetch_authority.mandate_authority_ref
            != (
                "official-public-document-fetch-authority:"
                f"{self.official_public_document_fetch_authority_hash[:32]}"
            )
        ):
            raise ValueError("official SourceFetch authority crossed its Mandate root")
        cycle = self.official_research_cycle_authority
        cycle_hash = self.official_research_cycle_authority_hash
        if (cycle is None) != (cycle_hash is None):
            raise ValueError("official research cycle authority and hash must appear together")
        if cycle is not None:
            assert_live_official_research_cycle_consumption_v1(
                cycle,
                authority_hash=cycle_hash,
                round_count=1,
                search_call_count=1,
                document_count=10,
                official_pdf_fetch_count=self.max_target_fetches,
                issuer_verification_count=self.max_target_fetches,
                source_verifier_model_request_count=0,
            )
            if (
                self.official_public_document_fetch_authority.max_fetches_per_search > 5
                or self.max_target_fetches > 5
            ):
                raise ValueError("multi-round official request exceeds five issuer fetches")
        return self


class LiveResearchOfficialSearchExecutionResultV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.live-research-official-search-result.v1"] = (
        LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    execution_provider_version: Literal["cninfo-query-first-official-pdf-fetch-v1"] = (
        LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1
    )
    query_plan_ref: Reference
    query_plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    mandate_official_document_fetch_authority_ref: Reference
    mandate_official_document_fetch_authority_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    mandate_official_research_cycle_authority_ref: Reference | None = None
    mandate_official_research_cycle_authority_hash: str | None = Field(
        default=None,
        pattern=r"^[a-f0-9]{64}$",
    )
    source_fetch_authority_ref: Reference
    source_fetch_authority_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    variant_id: Reference
    frozen_regions: tuple[str, ...] = Field(min_length=1, max_length=8)
    candidate_region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    discovery: PilotOfficialDisclosureDiscoveryBatch
    selected_target: PilotOfficialEvidenceTarget | None = None
    official_evidence: PilotOfficialEvidenceBundleV1 | None = None
    verified_evidence_bundles: tuple[PilotOfficialEvidenceBundleV1, ...] = Field(
        default=(),
        max_length=6,
    )
    discovery_provider_call_count: Literal[1] = 1
    source_fetch_attempt_count: int = Field(ge=0, le=6)
    source_fetch_verified_document_count: int = Field(ge=0, le=6)
    selected_target_rank: int | None = Field(default=None, ge=1, le=6)
    attempted_target_count: int = Field(ge=0, le=6)
    target_failure_codes: tuple[str, ...] = Field(default=(), max_length=6)
    research_provider_call_count: int = Field(ge=1, le=7)
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    result_hash: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def result_reconciles_signed_discovery_and_fetch(
        self,
    ) -> LiveResearchOfficialSearchExecutionResultV1:
        cycle_values = (
            self.mandate_official_research_cycle_authority_ref,
            self.mandate_official_research_cycle_authority_hash,
        )
        if any(value is None for value in cycle_values) != all(
            value is None for value in cycle_values
        ):
            raise ValueError("official cycle result lineage must be atomic")
        if (
            self.query_plan_ref != self.discovery.query_plan_ref
            or self.query_plan_hash != self.discovery.query_plan_hash
            or self.query_plan_artifact_ref != self.discovery.query_plan_artifact_ref
            or self.query_plan_artifact_hash != self.discovery.query_plan_artifact_hash
            or self.variant_id != self.discovery.variant_id
            or self.attempted_target_count
            != self.research_provider_call_count - self.discovery.provider_call_count
            or self.discovery_provider_call_count != self.discovery.provider_call_count
            or self.source_fetch_attempt_count != self.attempted_target_count
            or self.source_fetch_verified_document_count != len(self.verified_evidence_bundles)
            or len(self.target_failure_codes) > self.attempted_target_count
        ):
            raise ValueError("official Search/fetch result counters or lineage drifted")
        selected = (self.selected_target, self.official_evidence)
        if any(value is None for value in selected) != all(value is None for value in selected):
            raise ValueError("selected official target and evidence must coexist")
        if (self.selected_target_rank is None) != (self.official_evidence is None):
            raise ValueError("selected target rank must coexist with selected evidence")
        if self.selected_target_rank is not None and (
            self.selected_target_rank > self.source_fetch_attempt_count
        ):
            raise ValueError("selected target rank exceeds the bounded fetch attempts")
        if self.official_evidence is not None:
            assert self.selected_target is not None
            if (
                self.official_evidence.discovery_candidate_ref != self.selected_target.candidate_ref
                or self.official_evidence.evidence_index.organization_id != self.organization_id
                or not self.official_evidence.citations
            ):
                raise ValueError("official evidence crossed discovery or tenant lineage")
            if self.official_evidence not in self.verified_evidence_bundles:
                raise ValueError("selected evidence is absent from verified fetch receipts")
        body = self.model_dump(mode="json", exclude={"result_hash"})
        expected_hashes = [canonical_sha256(body).removeprefix("sha256:")]
        if all(value is None for value in cycle_values):
            legacy = dict(body)
            legacy.pop("mandate_official_research_cycle_authority_ref")
            legacy.pop("mandate_official_research_cycle_authority_hash")
            expected_hashes.append(canonical_sha256(legacy).removeprefix("sha256:"))
        if self.result_hash not in expected_hashes:
            raise ValueError("official Search/fetch result hash is invalid")
        return self


class LiveResearchOfficialSearchExecutorV1(Protocol):
    @property
    def receipt_key_version(self) -> str: ...

    @property
    def receipt_key_sha256(self) -> str: ...

    def execute(
        self,
        request: LiveResearchOfficialSearchExecutionRequestV1,
    ) -> LiveResearchOfficialSearchExecutionResultV1: ...


def _selected_official_variant(
    query_plan: AccountDiscoveryQueryPlanV2,
) -> AccountDiscoveryQueryVariantV2 | None:
    eligible = tuple(
        variant
        for variant in query_plan.variants
        if AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE in variant.source_types
    )
    return next(
        (item for item in eligible if item.intent_code == "OFFICIAL_BUYER_EVIDENCE_DISCOVERY"),
        eligible[0] if eligible else None,
    )


def _has_required_buyer_evidence(bundle: PilotOfficialEvidenceBundleV1) -> bool:
    required = {"DIRECT_ACCOUNT_ROLE", "MAKE_OR_BUY"}
    supported = {
        item.predicate.value
        for item in bundle.evidence_index.predicate_evidence
        if any(evidence.official_excerpt is not None for evidence in item.evidence)
    }
    return required.issubset(supported)


def _root_receipt_key() -> tuple[bytes, str]:
    configured = (
        os.environ.get("GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY", "").strip()
        or os.environ.get("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", "").strip()
    )
    if len(configured.encode("utf-8")) < 32:
        raise LiveResearchOfficialSearchConfigurationError(
            "LIVE_RESEARCH_OFFICIAL_RECEIPT_KEY_REQUIRED: configure a durable "
            "official-document or LIVE Search receipt HMAC key of at least 32 bytes"
        )
    version = os.environ.get(
        "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_KEY_VERSION",
        "v1",
    ).strip()
    if not version:
        raise LiveResearchOfficialSearchConfigurationError(
            "LIVE_RESEARCH_OFFICIAL_RECEIPT_KEY_VERSION_REQUIRED"
        )
    return configured.encode("utf-8"), version


def _derived_receipt_key(root: bytes, label: bytes) -> bytes:
    return hmac.new(root, b"showra-live-official-research-v1\0" + label, hashlib.sha256).digest()


def build_live_research_official_provider_snapshot_v1(
    *,
    organization_id: str,
    regions: tuple[str, ...],
    admitted_at: datetime,
    expires_at: datetime,
    stage_call_limit: int,
    receipt_key_version: str,
    receipt_key_sha256: str,
) -> LiveResearchExactSearchProviderSnapshotV1:
    """Freeze the zero-cost public CNInfo adapter without a paid admission."""

    authority = {
        "schema_version": "showra.growth.cninfo-public-search-authority.v1",
        "organization_id": organization_id,
        "regions": list(regions),
        "admitted_at": admitted_at.isoformat(),
        "expires_at": expires_at.isoformat(),
        "provider_id": "cninfo-official-disclosure-lookup-v1",
        "provider_version": LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1,
        "authorization_basis": "PUBLIC_CORPORATE",
        "access_method": "OFFICIAL_PUBLIC_API",
        "customer_side_effects": False,
        "monetary_cost_micros": 0,
    }
    authority_hash = canonical_sha256(authority)
    registry_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.cninfo-public-provider-registry.v1",
            "provider_id": authority["provider_id"],
            "provider_version": authority["provider_version"],
        }
    )
    capabilities_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.cninfo-public-provider-capabilities.v1",
            "source_types": ["REGULATORY_DISCLOSURE"],
            "page_size": 10,
            "first_page_only": True,
            "monetary_cost_micros": 0,
        }
    )
    return LiveResearchExactSearchProviderSnapshotV1(
        organization_id=organization_id,
        provider_binding_ref=f"official-provider-binding:{authority_hash[7:39]}",
        provider_binding_fingerprint=authority_hash,
        provider_admission_ref=f"official-provider-admission:{authority_hash[39:71]}",
        provider_admission_hash=authority_hash,
        provider_id="cninfo-official-disclosure-lookup-v1",
        provider_version=LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1,
        binding_version="cninfo-public-read-only-binding-v1",
        provider_registry_hash=registry_hash,
        provider_capabilities_hash=capabilities_hash,
        source_id="cninfo-official-disclosures",
        source_policy_set_hash=_SOURCE_POLICY_HASH,
        source_policy_hash=_SOURCE_POLICY_HASH,
        network_policy_hash=_NETWORK_POLICY_HASH,
        authorization_basis="PUBLIC_CORPORATE",
        access_method="OFFICIAL_PUBLIC_API",
        allowed_purposes=("buyer-evidence-research",),
        prohibited_purposes=("personal-data-enrichment",),
        regions=regions,
        languages=("zh-CN",),
        source_types=(AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,),
        max_page_size=10,
        request_page_size=10,
        stage_call_limit=stage_call_limit,
        stage_cost_limit_micros=0,
        max_cost_micros_per_request=0,
        admitted_at=admitted_at,
        expires_at=expires_at,
        source_policy_expires_at=expires_at,
        response_receipt_key_id="live-official-disclosure-receipt-key",
        response_receipt_key_version=receipt_key_version,
        response_receipt_key_sha256=receipt_key_sha256,
    )


class CninfoOfficialSearchExecutorV1:
    """One CNInfo query plus at most five bounded official PDF fetches."""

    def __init__(self, *, root_receipt_key: bytes, receipt_key_version: str) -> None:
        if len(root_receipt_key) < 32:
            raise ValueError("root_receipt_key must contain at least 32 bytes")
        self._root_receipt_key = bytes(root_receipt_key)
        self._receipt_key_version = receipt_key_version

    @property
    def receipt_key_version(self) -> str:
        return self._receipt_key_version

    @property
    def receipt_key_sha256(self) -> str:
        return f"sha256:{hashlib.sha256(self._root_receipt_key).hexdigest()}"

    def execute(
        self,
        request: LiveResearchOfficialSearchExecutionRequestV1,
    ) -> LiveResearchOfficialSearchExecutionResultV1:
        # Re-validate a serialized copy so injected callers cannot bypass the
        # frozen Agent-owned regulatory variant or region projection.
        request = LiveResearchOfficialSearchExecutionRequestV1.model_validate(
            request.model_dump(mode="json")
        )
        selected_variant = _selected_official_variant(request.query_plan)
        assert selected_variant is not None
        fetch_authority = request.source_fetch_authority
        with OfficialDisclosureLookup(
            receipt_hmac_key=_derived_receipt_key(
                self._root_receipt_key,
                b"cninfo-discovery",
            ),
            receipt_key_id="live-official-disclosure-search-receipt-key",
            receipt_key_version=self._receipt_key_version,
        ) as lookup:
            discovery = run_pilot_official_disclosure_discovery(
                request.query_plan,
                query_plan_artifact_ref=request.query_plan_artifact_ref,
                query_plan_artifact_hash=request.query_plan_artifact_hash,
                date_from=request.date_from,
                date_to=request.date_to,
                provider=lookup,
                max_results=10,
            )
        if discovery.variant_id != selected_variant.variant_id:
            raise LiveResearchOfficialSearchExecutionError(
                "LIVE_RESEARCH_OFFICIAL_VARIANT_DRIFT",
                "official discovery selected a different Agent-owned variant",
            )

        selected_target: PilotOfficialEvidenceTarget | None = None
        selected_evidence: PilotOfficialEvidenceBundleV1 | None = None
        selected_rank: int | None = None
        verified_bundles: list[PilotOfficialEvidenceBundleV1] = []
        failures: list[str] = []
        attempted = 0
        queries = None
        if discovery.targets:
            variant = selected_variant
            queries = build_real_buyer_evidence_queries_v1(
                product_terms=variant.product_terms,
                application_terms=variant.application_terms,
            )
        with OfficialPublicDocumentProvider(
            provider_id="official-public-document-v2",
            origin_source_id="cninfo-official-public-documents",
            terms_uri=_TERMS_URI,
            terms_content_hash=_TERMS_HASH,
            source_policy_version="live-official-disclosure-pdf-policy-v1",
            source_policy_hash=_SOURCE_POLICY_HASH,
            network_policy_version="live-official-disclosure-read-only-egress-v1",
            network_policy_hash=_NETWORK_POLICY_HASH,
            policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
            routes=_ROUTES,
            receipt_hmac_key=_derived_receipt_key(
                self._root_receipt_key,
                b"official-pdf-fetch",
            ),
            receipt_key_id="live-official-document-fetch-receipt-key",
            receipt_key_version=self._receipt_key_version,
            authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
            max_response_bytes=5_000_000,
            max_pdf_pages=fetch_authority.max_pdf_pages,
            max_projection_pages=fetch_authority.max_projection_pages,
            max_sanitized_text_bytes=200_000,
            timeout_seconds=30,
            retention_days=30,
        ) as fetch_provider:
            for rank, target in enumerate(
                discovery.targets[: request.max_target_fetches],
                start=1,
            ):
                attempted += 1
                try:
                    assert queries is not None
                    bundle = fetch_pilot_official_evidence_v1(
                        target,
                        provider=fetch_provider,
                        queries=queries,
                        organization_id=request.organization_id,
                    )
                except LiveProviderError as exc:
                    if exc.retryable:
                        raise
                    failures.append(exc.code)
                    continue
                except PilotOfficialEvidenceError as exc:
                    failures.append(exc.reason_code)
                    continue
                verified_bundles.append(bundle)
                if not _has_required_buyer_evidence(bundle):
                    failures.append("REQUIRED_BUYER_EVIDENCE_INCOMPLETE")
                    continue
                selected_target = target
                selected_evidence = bundle
                selected_rank = rank
                break

        payload = {
            "schema_version": LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_SCHEMA_V1,
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "execution_provider_version": (LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1),
            "query_plan_ref": request.query_plan.plan_ref,
            "query_plan_hash": canonical_live_research_agent_hash(request.query_plan),
            "query_plan_artifact_ref": request.query_plan_artifact_ref,
            "query_plan_artifact_hash": request.query_plan_artifact_hash,
            "mandate_official_document_fetch_authority_ref": (
                fetch_authority.mandate_authority_ref
            ),
            "mandate_official_document_fetch_authority_hash": (
                fetch_authority.mandate_authority_hash
            ),
            "mandate_official_research_cycle_authority_ref": (
                request.official_research_cycle_authority.authority_ref
                if request.official_research_cycle_authority is not None
                else None
            ),
            "mandate_official_research_cycle_authority_hash": (
                request.official_research_cycle_authority_hash
            ),
            "source_fetch_authority_ref": fetch_authority.authority_ref,
            "source_fetch_authority_hash": fetch_authority.authority_hash,
            "variant_id": discovery.variant_id,
            "frozen_regions": request.allowed_regions,
            # CNInfo full-text Search has no province filter and an issuer name
            # hint is not a verified operating/ship-to region.  Preserve the
            # Mandate scope as UNKNOWN; the TeamRun may produce a verifier
            # proposal but cannot report buyer-evidence progress.
            "candidate_region_scope_status": "UNKNOWN",
            "candidate_identity_status": "UNVERIFIED",
            "discovery": discovery,
            "selected_target": selected_target,
            "official_evidence": selected_evidence,
            "verified_evidence_bundles": tuple(verified_bundles),
            "discovery_provider_call_count": discovery.provider_call_count,
            "source_fetch_attempt_count": attempted,
            "source_fetch_verified_document_count": len(verified_bundles),
            "selected_target_rank": selected_rank,
            "attempted_target_count": attempted,
            "target_failure_codes": tuple(failures[:5]),
            "research_provider_call_count": discovery.provider_call_count + attempted,
            "qualification_grant_count": 0,
            "journey_write_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
        return LiveResearchOfficialSearchExecutionResultV1(
            **payload,
            result_hash=canonical_sha256(payload).removeprefix("sha256:"),
        )


def build_live_research_official_search_executor_v1() -> CninfoOfficialSearchExecutorV1:
    root, version = _root_receipt_key()
    return CninfoOfficialSearchExecutorV1(
        root_receipt_key=root,
        receipt_key_version=version,
    )


__all__ = [
    "LIVE_RESEARCH_OFFICIAL_TERMS_CONTENT_HASH_V1",
    "CninfoOfficialSearchExecutorV1",
    "LIVE_RESEARCH_OFFICIAL_EXECUTION_ADMISSION_SCHEMA_V1",
    "LIVE_RESEARCH_OFFICIAL_SEARCH_MAX_TARGET_FETCHES_V1",
    "LIVE_RESEARCH_OFFICIAL_SEARCH_PROVIDER_VERSION_V1",
    "LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_SCHEMA_V1",
    "LiveResearchOfficialSearchConfigurationError",
    "LiveResearchOfficialExecutionAdmissionV1",
    "LiveResearchOfficialSearchExecutionError",
    "LiveResearchOfficialSearchExecutionRequestV1",
    "LiveResearchOfficialSearchExecutionResultV1",
    "LiveResearchOfficialSearchExecutorV1",
    "LiveResearchOfficialSourceFetchAuthorityV1",
    "build_live_research_official_execution_admission_v1",
    "build_live_research_official_provider_snapshot_v1",
    "build_live_research_official_source_fetch_authority_v1",
    "build_live_research_official_search_executor_v1",
]
