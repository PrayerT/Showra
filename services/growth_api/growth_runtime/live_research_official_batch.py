"""Bounded multi-issuer execution for the official-disclosure Pilot bridge.

This module deliberately stops at receipt-bound, unverified issuer evidence.
CNInfo's organization id and security code are useful for grouping multiple
documents returned for the same issuer, but they are not a verified legal
entity identity.  No object defined here grants qualification, creates a
Journey, or performs a customer-side action.

The executor is intentionally dependency-injected and single-attempt.  The
production adapter owns durable pre-I/O claims; this pure slice makes the
cardinality, grouping, exclusion, and terminal-result rules independently
testable without Django, Temporal, or network access.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, StrictInt, StrictStr, field_validator, model_validator

from providers.contracts import StrictProviderDTO, canonical_sha256
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryReceiptV1,
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureDiscoveryResultV1,
    OfficialDisclosureDiscoveryTargetV1,
)

from .live_research_official_document_authority import (
    LiveOfficialResearchCycleAuthorityV1,
    assert_live_official_research_cycle_consumption_v1,
)
from .pilot_official_evidence import PilotOfficialEvidenceBundleV1

LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2 = 10
LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2 = 5
LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2 = 5
LIVE_RESEARCH_OFFICIAL_BATCH_MAX_EXCLUDED_ISSUERS_V2 = 30

Reference = Annotated[
    StrictStr,
    Field(min_length=1, max_length=192, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
AgentContentHash = Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{64}$")]
ReasonCode = Annotated[
    StrictStr,
    Field(min_length=1, max_length=96, pattern=r"^[A-Z][A-Z0-9_]*$"),
]


class LiveResearchOfficialBatchClaimStateV2(StrEnum):
    PLANNED = "PLANNED"
    BEGUN = "BEGUN"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class LiveResearchOfficialBatchExecutionError(RuntimeError):
    """Fail-closed batch contract or receipt error."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class LiveResearchOfficialIssuerFetchError(RuntimeError):
    """Expected terminal result for one issuer; never retries another fetch."""

    def __init__(self, reason_code: str, message: str, *, ambiguous: bool = False) -> None:
        self.reason_code = reason_code
        self.ambiguous = ambiguous
        super().__init__(f"{reason_code}: {message}")


class LiveResearchOfficialBatchExecutionRequestV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-official-batch-request.v2"] = (
        "showra.growth.live-research-official-batch-request.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    query_plan_ref: Reference
    query_plan_hash: AgentContentHash
    query_plan_artifact_ref: Reference
    query_plan_artifact_hash: AgentContentHash
    variant_id: Reference
    allowed_regions: tuple[StrictStr, ...] = Field(min_length=1, max_length=8)
    discovery_request: OfficialDisclosureDiscoveryRequestV1
    discovery_document_limit: StrictInt = Field(
        default=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
        ge=1,
        le=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_DOCUMENTS_V2,
    )
    max_issuer_verifications: StrictInt = Field(
        default=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
        ge=1,
        le=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_ISSUERS_V2,
    )
    max_source_fetches: StrictInt = Field(
        default=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
        ge=1,
        le=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_FETCHES_V2,
    )
    source_fetch_authority_ref: Reference
    source_fetch_authority_hash: ContentHash
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1 | None = None
    official_research_cycle_authority_ref: Reference | None = None
    official_research_cycle_authority_hash: AgentContentHash | None = None
    excluded_issuer_key_refs: tuple[Reference, ...] = Field(
        default=(),
        max_length=LIVE_RESEARCH_OFFICIAL_BATCH_MAX_EXCLUDED_ISSUERS_V2,
    )
    monetary_cost_limit_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    page_write_count: Literal[0] = 0
    channel_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @field_validator("allowed_regions", "excluded_issuer_key_refs")
    @classmethod
    def ordered_values_are_unique(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("batch scope values must be unique")
        return values

    @field_validator("excluded_issuer_key_refs")
    @classmethod
    def exclusions_are_unverified_issuer_keys(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        if any(not value.startswith("cninfo-unverified-issuer:") for value in values):
            raise ValueError("excluded refs must be CNInfo unverified issuer keys")
        return values

    @model_validator(mode="after")
    def limits_are_closed(self) -> LiveResearchOfficialBatchExecutionRequestV2:
        if self.discovery_document_limit != self.discovery_request.max_results:
            raise ValueError("discovery document limit must equal the signed request limit")
        if self.max_source_fetches != self.max_issuer_verifications:
            raise ValueError("each selected issuer must have exactly one bounded fetch slot")
        cycle = self.official_research_cycle_authority
        cycle_ref = self.official_research_cycle_authority_ref
        cycle_hash = self.official_research_cycle_authority_hash
        if any(value is None for value in (cycle, cycle_ref, cycle_hash)) != all(
            value is None for value in (cycle, cycle_ref, cycle_hash)
        ):
            raise ValueError("official research cycle authority lineage must be atomic")
        if cycle is not None:
            if cycle_ref != cycle.authority_ref:
                raise ValueError("official research cycle authority ref drifted")
            assert_live_official_research_cycle_consumption_v1(
                cycle,
                authority_hash=cycle_hash,
                round_count=1,
                search_call_count=1,
                document_count=self.discovery_document_limit,
                official_pdf_fetch_count=self.max_source_fetches,
                issuer_verification_count=self.max_issuer_verifications,
                source_verifier_model_request_count=0,
            )
        return self


def live_research_official_batch_request_hash_v2(
    request: LiveResearchOfficialBatchExecutionRequestV2,
) -> str:
    return canonical_sha256(request)


class LiveResearchOfficialUnverifiedIssuerKeyV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-unverified-issuer-key.v2"] = (
        "showra.growth.live-research-unverified-issuer-key.v2"
    )
    cninfo_organization_id: Annotated[
        StrictStr,
        Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9]+$"),
    ]
    security_code: Annotated[
        StrictStr,
        Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9]+$"),
    ]
    issuer_key_ref: Reference
    issuer_key_hash: ContentHash
    deduplication_basis: Literal["CNINFO_ORGANIZATION_ID_SECURITY_CODE"] = (
        "CNINFO_ORGANIZATION_ID_SECURITY_CODE"
    )
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"

    @model_validator(mode="after")
    def key_is_hash_bound(self) -> LiveResearchOfficialUnverifiedIssuerKeyV2:
        body = self.model_dump(mode="json", exclude={"issuer_key_ref", "issuer_key_hash"})
        expected = canonical_sha256(body)
        if self.issuer_key_hash != expected or self.issuer_key_ref != (
            f"cninfo-unverified-issuer:{expected[7:39]}"
        ):
            raise ValueError("unverified issuer key hash is invalid")
        return self


def build_live_research_official_unverified_issuer_key_v2(
    target: OfficialDisclosureDiscoveryTargetV1,
) -> LiveResearchOfficialUnverifiedIssuerKeyV2:
    body = {
        "schema_version": "showra.growth.live-research-unverified-issuer-key.v2",
        "cninfo_organization_id": target.cninfo_organization_id,
        "security_code": target.security_code,
        "deduplication_basis": "CNINFO_ORGANIZATION_ID_SECURITY_CODE",
        "identity_status": "UNVERIFIED",
    }
    digest = canonical_sha256(body)
    return LiveResearchOfficialUnverifiedIssuerKeyV2(
        **body,
        issuer_key_ref=f"cninfo-unverified-issuer:{digest[7:39]}",
        issuer_key_hash=digest,
    )


class LiveResearchOfficialIssuerCandidateV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-official-issuer-candidate.v2"] = (
        "showra.growth.live-research-official-issuer-candidate.v2"
    )
    issuer_group_ref: Reference
    issuer_group_hash: ContentHash
    issuer_key: LiveResearchOfficialUnverifiedIssuerKeyV2
    issuer_name_hints: tuple[StrictStr, ...] = Field(min_length=1, max_length=10)
    first_discovery_rank: StrictInt = Field(ge=1, le=10)
    document_ranks: tuple[StrictInt, ...] = Field(min_length=1, max_length=10)
    documents: tuple[OfficialDisclosureDiscoveryTargetV1, ...] = Field(
        min_length=1,
        max_length=10,
    )
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"

    @model_validator(mode="after")
    def group_is_closed(self) -> LiveResearchOfficialIssuerCandidateV2:
        if (
            len(self.document_ranks) != len(self.documents)
            or tuple(sorted(self.document_ranks)) != self.document_ranks
            or len(set(self.document_ranks)) != len(self.document_ranks)
            or self.first_discovery_rank != self.document_ranks[0]
            or len(set(self.issuer_name_hints)) != len(self.issuer_name_hints)
        ):
            raise ValueError("issuer candidate document ordering is invalid")
        for target in self.documents:
            if build_live_research_official_unverified_issuer_key_v2(target) != self.issuer_key:
                raise ValueError("issuer candidate crossed its unverified issuer key")
        body = self.model_dump(mode="json", exclude={"issuer_group_ref", "issuer_group_hash"})
        expected = canonical_sha256(body)
        if self.issuer_group_hash != expected or self.issuer_group_ref != (
            f"official-issuer-group:{expected[7:39]}"
        ):
            raise ValueError("issuer candidate group hash is invalid")
        return self


def group_live_research_official_issuers_v2(
    discovery_result: OfficialDisclosureDiscoveryResultV1,
) -> tuple[LiveResearchOfficialIssuerCandidateV2, ...]:
    grouped: dict[str, list[tuple[int, OfficialDisclosureDiscoveryTargetV1]]] = {}
    keys: dict[str, LiveResearchOfficialUnverifiedIssuerKeyV2] = {}
    for rank, target in enumerate(discovery_result.targets, start=1):
        issuer_key = build_live_research_official_unverified_issuer_key_v2(target)
        grouped.setdefault(issuer_key.issuer_key_ref, []).append((rank, target))
        keys[issuer_key.issuer_key_ref] = issuer_key

    candidates: list[LiveResearchOfficialIssuerCandidateV2] = []
    for issuer_key_ref, ranked_targets in grouped.items():
        issuer_key = keys[issuer_key_ref]
        ranks = tuple(rank for rank, _target in ranked_targets)
        documents = tuple(target for _rank, target in ranked_targets)
        name_hints = tuple(dict.fromkeys(target.issuer_name_hint for target in documents))
        hash_body = {
            "schema_version": "showra.growth.live-research-official-issuer-candidate.v2",
            "issuer_key": issuer_key.model_dump(mode="json"),
            "issuer_name_hints": name_hints,
            "first_discovery_rank": ranks[0],
            "document_ranks": ranks,
            "documents": tuple(item.model_dump(mode="json") for item in documents),
            "identity_status": "UNVERIFIED",
            "region_scope_status": "UNKNOWN",
        }
        digest = canonical_sha256(hash_body)
        candidates.append(
            LiveResearchOfficialIssuerCandidateV2(
                schema_version="showra.growth.live-research-official-issuer-candidate.v2",
                issuer_group_ref=f"official-issuer-group:{digest[7:39]}",
                issuer_group_hash=digest,
                issuer_key=issuer_key,
                issuer_name_hints=name_hints,
                first_discovery_rank=ranks[0],
                document_ranks=ranks,
                documents=documents,
                identity_status="UNVERIFIED",
                region_scope_status="UNKNOWN",
            )
        )
    return tuple(candidates)


class LiveResearchOfficialBatchDiscoveryClaimV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-batch-discovery-claim.v2"] = (
        "showra.growth.live-research-batch-discovery-claim.v2"
    )
    operation_ref: Reference
    idempotency_key: Reference
    request_hash: ContentHash
    operation_key_hash: ContentHash
    state: LiveResearchOfficialBatchClaimStateV2
    call_limit: Literal[1] = 1
    settled_provider_call_count: StrictInt = Field(ge=0, le=1)
    result_hash: ContentHash | None = None
    failure_code: ReasonCode | None = None
    claim_hash: ContentHash

    @model_validator(mode="after")
    def claim_is_closed(self) -> LiveResearchOfficialBatchDiscoveryClaimV2:
        _assert_claim_state(
            state=self.state,
            settled_provider_call_count=self.settled_provider_call_count,
            result_hash=self.result_hash,
            failure_code=self.failure_code,
        )
        expected = canonical_sha256(self.model_dump(mode="json", exclude={"claim_hash"}))
        if self.claim_hash != expected:
            raise ValueError("batch discovery claim hash is invalid")
        return self


class LiveResearchOfficialIssuerFetchRequestV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-issuer-fetch-request.v2"] = (
        "showra.growth.live-research-issuer-fetch-request.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    batch_request_hash: ContentHash
    query_plan_ref: Reference
    query_plan_hash: AgentContentHash
    variant_id: Reference
    issuer_group_ref: Reference
    issuer_group_hash: ContentHash
    issuer_key: LiveResearchOfficialUnverifiedIssuerKeyV2
    selected_document_rank: StrictInt = Field(ge=1, le=10)
    selected_target: OfficialDisclosureDiscoveryTargetV1
    source_fetch_authority_ref: Reference
    source_fetch_authority_hash: ContentHash
    idempotency_key: Reference
    request_hash: ContentHash
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def request_is_hash_bound(self) -> LiveResearchOfficialIssuerFetchRequestV2:
        if (
            build_live_research_official_unverified_issuer_key_v2(self.selected_target)
            != self.issuer_key
        ):
            raise ValueError("issuer fetch target crossed its unverified issuer key")
        expected = canonical_sha256(self.model_dump(mode="json", exclude={"request_hash"}))
        if self.request_hash != expected:
            raise ValueError("issuer fetch request hash is invalid")
        return self


class LiveResearchOfficialIssuerFetchClaimV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-issuer-fetch-claim.v2"] = (
        "showra.growth.live-research-issuer-fetch-claim.v2"
    )
    operation_ref: Reference
    idempotency_key: Reference
    request_hash: ContentHash
    operation_key_hash: ContentHash
    issuer_group_ref: Reference
    issuer_key_ref: Reference
    selected_source_locator_hash: ContentHash
    state: LiveResearchOfficialBatchClaimStateV2
    call_limit: Literal[1] = 1
    settled_provider_call_count: StrictInt = Field(ge=0, le=1)
    result_hash: ContentHash | None = None
    failure_code: ReasonCode | None = None
    claim_hash: ContentHash

    @model_validator(mode="after")
    def claim_is_closed(self) -> LiveResearchOfficialIssuerFetchClaimV2:
        _assert_claim_state(
            state=self.state,
            settled_provider_call_count=self.settled_provider_call_count,
            result_hash=self.result_hash,
            failure_code=self.failure_code,
        )
        expected = canonical_sha256(self.model_dump(mode="json", exclude={"claim_hash"}))
        if self.claim_hash != expected:
            raise ValueError("issuer fetch claim hash is invalid")
        return self


def _assert_claim_state(
    *,
    state: LiveResearchOfficialBatchClaimStateV2,
    settled_provider_call_count: int,
    result_hash: str | None,
    failure_code: str | None,
) -> None:
    if state in {
        LiveResearchOfficialBatchClaimStateV2.PLANNED,
        LiveResearchOfficialBatchClaimStateV2.BEGUN,
    }:
        if settled_provider_call_count != 0 or result_hash is not None or failure_code is not None:
            raise ValueError("open claims cannot report a settled provider call")
    elif state is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED:
        if settled_provider_call_count != 1 or result_hash is None or failure_code is not None:
            raise ValueError("successful claims require one call and one result hash")
    elif settled_provider_call_count != 1 or result_hash is not None or failure_code is None:
        raise ValueError("failed or unknown claims require one call and one failure code")


def _claim_values(
    *,
    schema_version: str,
    operation_ref: str,
    idempotency_key: str,
    request_hash: str,
    operation_key_hash: str,
    state: LiveResearchOfficialBatchClaimStateV2,
    settled_provider_call_count: int,
    result_hash: str | None,
    failure_code: str | None,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    values: dict[str, object] = {
        "schema_version": schema_version,
        "operation_ref": operation_ref,
        "idempotency_key": idempotency_key,
        "request_hash": request_hash,
        "operation_key_hash": operation_key_hash,
        "state": state,
        "call_limit": 1,
        "settled_provider_call_count": settled_provider_call_count,
        "result_hash": result_hash,
        "failure_code": failure_code,
    }
    values.update(extra or {})
    values["claim_hash"] = canonical_sha256(values)
    return values


def build_live_research_official_batch_discovery_claim_v2(
    request: LiveResearchOfficialBatchExecutionRequestV2,
) -> LiveResearchOfficialBatchDiscoveryClaimV2:
    request_hash = live_research_official_batch_request_hash_v2(request)
    operation_key_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.live-research-batch-discovery-operation-key.v2",
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "request_hash": request_hash,
        }
    )
    return LiveResearchOfficialBatchDiscoveryClaimV2(
        **_claim_values(
            schema_version="showra.growth.live-research-batch-discovery-claim.v2",
            operation_ref=f"official-batch-discovery:{operation_key_hash[7:39]}",
            idempotency_key=f"official-batch-discovery:{operation_key_hash[7:39]}",
            request_hash=request_hash,
            operation_key_hash=operation_key_hash,
            state=LiveResearchOfficialBatchClaimStateV2.PLANNED,
            settled_provider_call_count=0,
            result_hash=None,
            failure_code=None,
        )
    )


def build_live_research_official_issuer_fetch_request_v2(
    request: LiveResearchOfficialBatchExecutionRequestV2,
    issuer_candidate: LiveResearchOfficialIssuerCandidateV2,
    selected_document_rank: int | None = None,
) -> LiveResearchOfficialIssuerFetchRequestV2:
    if selected_document_rank is None:
        report_ranks = tuple(
            rank
            for rank, target in zip(
                issuer_candidate.document_ranks,
                issuer_candidate.documents,
                strict=True,
            )
            if "年度报告" in target.title
        )
        rank = report_ranks[0] if report_ranks else issuer_candidate.first_discovery_rank
    else:
        rank = selected_document_rank
    ranked = dict(zip(issuer_candidate.document_ranks, issuer_candidate.documents, strict=True))
    target = ranked.get(rank)
    if target is None:
        raise LiveResearchOfficialBatchExecutionError(
            "OFFICIAL_BATCH_DOCUMENT_RANK_INVALID",
            "selected document rank is absent from the issuer group",
        )
    batch_request_hash = live_research_official_batch_request_hash_v2(request)
    key_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.live-research-issuer-fetch-operation-key.v2",
            "organization_id": request.organization_id,
            "team_run_id": request.team_run_id,
            "batch_request_hash": batch_request_hash,
            "issuer_group_hash": issuer_candidate.issuer_group_hash,
            "issuer_key_hash": issuer_candidate.issuer_key.issuer_key_hash,
            "selected_document_rank": rank,
            "source_locator_hash": target.source_locator_hash,
            "source_fetch_authority_hash": request.source_fetch_authority_hash,
        }
    )
    body = {
        "schema_version": "showra.growth.live-research-issuer-fetch-request.v2",
        "organization_id": request.organization_id,
        "team_run_id": request.team_run_id,
        "batch_request_hash": batch_request_hash,
        "query_plan_ref": request.query_plan_ref,
        "query_plan_hash": request.query_plan_hash,
        "variant_id": request.variant_id,
        "issuer_group_ref": issuer_candidate.issuer_group_ref,
        "issuer_group_hash": issuer_candidate.issuer_group_hash,
        "issuer_key": issuer_candidate.issuer_key,
        "selected_document_rank": rank,
        "selected_target": target,
        "source_fetch_authority_ref": request.source_fetch_authority_ref,
        "source_fetch_authority_hash": request.source_fetch_authority_hash,
        "idempotency_key": f"official-issuer-fetch:{key_hash[7:39]}",
        "identity_status": "UNVERIFIED",
        "region_scope_status": "UNKNOWN",
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }
    request_hash = canonical_sha256(body)
    return LiveResearchOfficialIssuerFetchRequestV2(**body, request_hash=request_hash)


def build_live_research_official_issuer_fetch_claim_v2(
    fetch_request: LiveResearchOfficialIssuerFetchRequestV2,
) -> LiveResearchOfficialIssuerFetchClaimV2:
    operation_key_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.live-research-issuer-fetch-claim-key.v2",
            "idempotency_key": fetch_request.idempotency_key,
            "request_hash": fetch_request.request_hash,
        }
    )
    return LiveResearchOfficialIssuerFetchClaimV2(
        **_claim_values(
            schema_version="showra.growth.live-research-issuer-fetch-claim.v2",
            operation_ref=f"official-issuer-fetch:{operation_key_hash[7:39]}",
            idempotency_key=fetch_request.idempotency_key,
            request_hash=fetch_request.request_hash,
            operation_key_hash=operation_key_hash,
            state=LiveResearchOfficialBatchClaimStateV2.PLANNED,
            settled_provider_call_count=0,
            result_hash=None,
            failure_code=None,
            extra={
                "issuer_group_ref": fetch_request.issuer_group_ref,
                "issuer_key_ref": fetch_request.issuer_key.issuer_key_ref,
                "selected_source_locator_hash": (fetch_request.selected_target.source_locator_hash),
            },
        )
    )


ClaimV2 = LiveResearchOfficialBatchDiscoveryClaimV2 | LiveResearchOfficialIssuerFetchClaimV2


def reduce_live_research_official_batch_claim_v2(
    claim: ClaimV2,
    *,
    next_state: LiveResearchOfficialBatchClaimStateV2,
    result_hash: str | None = None,
    failure_code: str | None = None,
) -> ClaimV2:
    if next_state is claim.state:
        if result_hash == claim.result_hash and failure_code == claim.failure_code:
            return claim
        raise LiveResearchOfficialBatchExecutionError(
            "OFFICIAL_BATCH_CLAIM_REPLAY_CONFLICT",
            "same-state replay changed the terminal payload",
        )
    allowed = {
        LiveResearchOfficialBatchClaimStateV2.PLANNED: {
            LiveResearchOfficialBatchClaimStateV2.BEGUN,
        },
        LiveResearchOfficialBatchClaimStateV2.BEGUN: {
            LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
            LiveResearchOfficialBatchClaimStateV2.FAILED,
            LiveResearchOfficialBatchClaimStateV2.UNKNOWN,
        },
    }
    if next_state not in allowed.get(claim.state, set()):
        raise LiveResearchOfficialBatchExecutionError(
            "OFFICIAL_BATCH_CLAIM_TRANSITION_INVALID",
            f"cannot transition {claim.state} to {next_state}",
        )
    settled_count = 0 if next_state is LiveResearchOfficialBatchClaimStateV2.BEGUN else 1
    values = claim.model_dump(mode="json", exclude={"claim_hash"})
    values.update(
        state=next_state,
        settled_provider_call_count=settled_count,
        result_hash=result_hash,
        failure_code=failure_code,
    )
    values["claim_hash"] = canonical_sha256(values)
    return type(claim).model_validate(values)


class LiveResearchOfficialIssuerTerminalResultV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-issuer-terminal-result.v2"] = (
        "showra.growth.live-research-issuer-terminal-result.v2"
    )
    issuer_group_ref: Reference
    issuer_group_hash: ContentHash
    issuer_key: LiveResearchOfficialUnverifiedIssuerKeyV2
    selected_document_rank: StrictInt = Field(ge=1, le=10)
    selected_target: OfficialDisclosureDiscoveryTargetV1
    terminal_fetch_claim: LiveResearchOfficialIssuerFetchClaimV2
    official_evidence: PilotOfficialEvidenceBundleV1 | None = None
    failure_code: ReasonCode | None = None
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    source_fetch_provider_call_count: Literal[1] = 1
    verified_document_count: StrictInt = Field(ge=0, le=1)
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0
    result_hash: ContentHash

    @model_validator(mode="after")
    def terminal_result_is_closed(self) -> LiveResearchOfficialIssuerTerminalResultV2:
        claim = self.terminal_fetch_claim
        if (
            claim.issuer_group_ref != self.issuer_group_ref
            or claim.issuer_key_ref != self.issuer_key.issuer_key_ref
            or claim.selected_source_locator_hash != self.selected_target.source_locator_hash
        ):
            raise ValueError("issuer terminal result crossed its fetch claim")
        if claim.state is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED:
            evidence = self.official_evidence
            if (
                evidence is None
                or self.failure_code is not None
                or self.verified_document_count != 1
                or evidence.discovery_candidate_ref != self.selected_target.candidate_ref
                or evidence.exact_source_uri != self.selected_target.official_pdf_url
                or evidence.qualification_grant_count != 0
                or evidence.journey_write_count != 0
                or evidence.external_send_count != 0
                or evidence.source_fetch_provider_call_count != 1
            ):
                raise ValueError("successful issuer result lacks exact zero-effect evidence")
        elif (
            claim.state
            not in {
                LiveResearchOfficialBatchClaimStateV2.FAILED,
                LiveResearchOfficialBatchClaimStateV2.UNKNOWN,
            }
            or self.official_evidence is not None
            or self.failure_code != claim.failure_code
            or self.verified_document_count != 0
        ):
            raise ValueError("failed issuer result is not terminal and zero-evidence")
        expected = canonical_sha256(self.model_dump(mode="json", exclude={"result_hash"}))
        expected_claim_result = (
            canonical_sha256(self.official_evidence) if self.official_evidence is not None else None
        )
        if self.result_hash != expected or claim.result_hash != expected_claim_result:
            raise ValueError("issuer terminal result hash is invalid")
        return self


class LiveResearchOfficialBatchExecutionResultV2(StrictProviderDTO):
    schema_version: Literal["showra.growth.live-research-official-batch-result.v2"] = (
        "showra.growth.live-research-official-batch-result.v2"
    )
    request: LiveResearchOfficialBatchExecutionRequestV2
    request_hash: ContentHash
    terminal_discovery_claim: LiveResearchOfficialBatchDiscoveryClaimV2
    discovery_result: OfficialDisclosureDiscoveryResultV1
    discovery_result_hash: ContentHash
    issuer_groups: tuple[LiveResearchOfficialIssuerCandidateV2, ...] = Field(max_length=10)
    excluded_issuer_count: StrictInt = Field(ge=0, le=10)
    additional_document_count_after_issuer_grouping: StrictInt = Field(ge=0, le=9)
    selected_issuer_refs: tuple[Reference, ...] = Field(max_length=5)
    issuer_terminal_results: tuple[LiveResearchOfficialIssuerTerminalResultV2, ...] = Field(
        max_length=5
    )
    raw_document_count: StrictInt = Field(ge=0, le=10)
    issuer_group_count: StrictInt = Field(ge=0, le=10)
    selected_issuer_count: StrictInt = Field(ge=0, le=5)
    successful_issuer_count: StrictInt = Field(ge=0, le=5)
    failed_issuer_count: StrictInt = Field(ge=0, le=5)
    unknown_issuer_count: StrictInt = Field(ge=0, le=5)
    discovery_provider_call_count: Literal[1] = 1
    source_fetch_provider_call_count: StrictInt = Field(ge=0, le=5)
    verified_document_count: StrictInt = Field(ge=0, le=5)
    research_provider_call_count: StrictInt = Field(ge=1, le=6)
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    candidate_region_scope_status: Literal["UNKNOWN"] = "UNKNOWN"
    monetary_cost_micros: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    page_write_count: Literal[0] = 0
    channel_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0
    result_hash: ContentHash

    @model_validator(mode="after")
    def result_is_closed(self) -> LiveResearchOfficialBatchExecutionResultV2:
        request_hash = live_research_official_batch_request_hash_v2(self.request)
        if self.request_hash != request_hash:
            raise ValueError("batch result request hash drifted")
        discovery_claim = self.terminal_discovery_claim
        if (
            discovery_claim.request_hash != request_hash
            or discovery_claim.state is not LiveResearchOfficialBatchClaimStateV2.SUCCEEDED
            or discovery_claim.result_hash != self.discovery_result.result_hash
            or self.discovery_result_hash != self.discovery_result.result_hash
        ):
            raise ValueError("batch discovery result crossed its terminal claim")
        raw = len(self.discovery_result.targets)
        groups = len(self.issuer_groups)
        selected = len(self.issuer_terminal_results)
        states = tuple(item.terminal_fetch_claim.state for item in self.issuer_terminal_results)
        expected_groups = group_live_research_official_issuers_v2(self.discovery_result)
        excluded = set(self.request.excluded_issuer_key_refs)
        expected_selected = tuple(
            item for item in expected_groups if item.issuer_key.issuer_key_ref not in excluded
        )[: self.request.max_issuer_verifications]
        if (
            self.issuer_groups != expected_groups
            or self.raw_document_count != raw
            or self.issuer_group_count != groups
            or self.additional_document_count_after_issuer_grouping != raw - groups
            or self.selected_issuer_count != selected
            or self.selected_issuer_refs
            != tuple(item.issuer_group_ref for item in self.issuer_terminal_results)
            or self.source_fetch_provider_call_count != selected
            or self.research_provider_call_count != 1 + selected
            or self.verified_document_count
            != sum(item.verified_document_count for item in self.issuer_terminal_results)
            or self.successful_issuer_count
            != states.count(LiveResearchOfficialBatchClaimStateV2.SUCCEEDED)
            or self.failed_issuer_count
            != states.count(LiveResearchOfficialBatchClaimStateV2.FAILED)
            or self.unknown_issuer_count
            != states.count(LiveResearchOfficialBatchClaimStateV2.UNKNOWN)
            or tuple(item.issuer_group_ref for item in self.issuer_terminal_results)
            != tuple(item.issuer_group_ref for item in expected_selected)
            or any(
                item.issuer_group_hash != candidate.issuer_group_hash
                or item.issuer_key != candidate.issuer_key
                or item.selected_document_rank not in candidate.document_ranks
                or item.selected_target
                != candidate.documents[candidate.document_ranks.index(item.selected_document_rank)]
                for item, candidate in zip(
                    self.issuer_terminal_results,
                    expected_selected,
                    strict=True,
                )
            )
        ):
            raise ValueError("batch result counters or ordered refs are invalid")
        if self.excluded_issuer_count != sum(
            item.issuer_key.issuer_key_ref in excluded for item in self.issuer_groups
        ) or any(
            item.issuer_key.issuer_key_ref in excluded for item in self.issuer_terminal_results
        ):
            raise ValueError("excluded issuer entered the selected batch")
        expected = canonical_sha256(self.model_dump(mode="json", exclude={"result_hash"}))
        if self.result_hash != expected:
            raise ValueError("batch result hash is invalid")
        return self


def _terminal_issuer_result(
    *,
    candidate: LiveResearchOfficialIssuerCandidateV2,
    fetch_request: LiveResearchOfficialIssuerFetchRequestV2,
    begun_claim: LiveResearchOfficialIssuerFetchClaimV2,
    evidence: PilotOfficialEvidenceBundleV1 | None,
    failure_code: str | None,
    state: LiveResearchOfficialBatchClaimStateV2,
) -> LiveResearchOfficialIssuerTerminalResultV2:
    base = {
        "schema_version": "showra.growth.live-research-issuer-terminal-result.v2",
        "issuer_group_ref": candidate.issuer_group_ref,
        "issuer_group_hash": candidate.issuer_group_hash,
        "issuer_key": candidate.issuer_key,
        "selected_document_rank": fetch_request.selected_document_rank,
        "selected_target": fetch_request.selected_target,
        "official_evidence": evidence,
        "failure_code": failure_code,
        "identity_status": "UNVERIFIED",
        "region_scope_status": "UNKNOWN",
        "source_fetch_provider_call_count": 1,
        "verified_document_count": 1 if evidence is not None else 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }
    if state is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED:
        assert evidence is not None
        terminal_claim = reduce_live_research_official_batch_claim_v2(
            begun_claim,
            next_state=state,
            result_hash=canonical_sha256(evidence),
        )
    else:
        terminal_claim = reduce_live_research_official_batch_claim_v2(
            begun_claim,
            next_state=state,
            failure_code=failure_code,
        )
    values = {**base, "terminal_fetch_claim": terminal_claim}
    values["result_hash"] = canonical_sha256(values)
    return LiveResearchOfficialIssuerTerminalResultV2(**values)


def execute_live_research_official_batch_v2(
    request: LiveResearchOfficialBatchExecutionRequestV2,
    *,
    lookup: Callable[[OfficialDisclosureDiscoveryRequestV1], OfficialDisclosureDiscoveryResultV1],
    verify_discovery_receipt: Callable[[OfficialDisclosureDiscoveryReceiptV1], bool],
    fetch: Callable[[LiveResearchOfficialIssuerFetchRequestV2], PilotOfficialEvidenceBundleV1],
) -> LiveResearchOfficialBatchExecutionResultV2:
    """Execute one discovery call and at most five independent issuer fetches."""

    # Re-run strict validation before any I/O.  Internal callers can otherwise
    # bypass Pydantic construction with ``model_construct`` and enlarge the
    # network budget before the terminal result notices the cardinality drift.
    request = LiveResearchOfficialBatchExecutionRequestV2.model_validate(
        request.model_dump(mode="python")
    )
    planned_discovery = build_live_research_official_batch_discovery_claim_v2(request)
    begun_discovery = reduce_live_research_official_batch_claim_v2(
        planned_discovery,
        next_state=LiveResearchOfficialBatchClaimStateV2.BEGUN,
    )
    discovery = lookup(request.discovery_request)
    receipt = discovery.receipt
    if verify_discovery_receipt(receipt) is not True:
        raise LiveResearchOfficialBatchExecutionError(
            "OFFICIAL_BATCH_DISCOVERY_RECEIPT_INVALID",
            "official discovery receipt verification failed",
        )
    if (
        receipt.query_terms != request.discovery_request.query_terms
        or receipt.date_from != request.discovery_request.date_from
        or receipt.date_to != request.discovery_request.date_to
        or len(discovery.targets) > request.discovery_document_limit
        or discovery.customer_side_effect_count != 0
    ):
        raise LiveResearchOfficialBatchExecutionError(
            "OFFICIAL_BATCH_DISCOVERY_SCOPE_MISMATCH",
            "official discovery result crossed the frozen request",
        )
    terminal_discovery = reduce_live_research_official_batch_claim_v2(
        begun_discovery,
        next_state=LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
        result_hash=discovery.result_hash,
    )
    issuer_groups = group_live_research_official_issuers_v2(discovery)
    excluded = set(request.excluded_issuer_key_refs)
    eligible = tuple(
        item for item in issuer_groups if item.issuer_key.issuer_key_ref not in excluded
    )
    selected = eligible[: request.max_issuer_verifications]

    terminal_results: list[LiveResearchOfficialIssuerTerminalResultV2] = []
    for candidate in selected:
        fetch_request = build_live_research_official_issuer_fetch_request_v2(request, candidate)
        begun_fetch = reduce_live_research_official_batch_claim_v2(
            build_live_research_official_issuer_fetch_claim_v2(fetch_request),
            next_state=LiveResearchOfficialBatchClaimStateV2.BEGUN,
        )
        try:
            evidence = fetch(fetch_request)
        except LiveResearchOfficialIssuerFetchError as error:
            terminal_results.append(
                _terminal_issuer_result(
                    candidate=candidate,
                    fetch_request=fetch_request,
                    begun_claim=begun_fetch,
                    evidence=None,
                    failure_code=error.reason_code,
                    state=(
                        LiveResearchOfficialBatchClaimStateV2.UNKNOWN
                        if error.ambiguous
                        else LiveResearchOfficialBatchClaimStateV2.FAILED
                    ),
                )
            )
            continue
        terminal_results.append(
            _terminal_issuer_result(
                candidate=candidate,
                fetch_request=fetch_request,
                begun_claim=begun_fetch,
                evidence=evidence,
                failure_code=None,
                state=LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
            )
        )

    states = tuple(item.terminal_fetch_claim.state for item in terminal_results)
    body = {
        "schema_version": "showra.growth.live-research-official-batch-result.v2",
        "request": request,
        "request_hash": live_research_official_batch_request_hash_v2(request),
        "terminal_discovery_claim": terminal_discovery,
        "discovery_result": discovery,
        "discovery_result_hash": discovery.result_hash,
        "issuer_groups": issuer_groups,
        "excluded_issuer_count": sum(
            item.issuer_key.issuer_key_ref in excluded for item in issuer_groups
        ),
        "additional_document_count_after_issuer_grouping": (
            len(discovery.targets) - len(issuer_groups)
        ),
        "selected_issuer_refs": tuple(item.issuer_group_ref for item in terminal_results),
        "issuer_terminal_results": tuple(terminal_results),
        "raw_document_count": len(discovery.targets),
        "issuer_group_count": len(issuer_groups),
        "selected_issuer_count": len(terminal_results),
        "successful_issuer_count": states.count(LiveResearchOfficialBatchClaimStateV2.SUCCEEDED),
        "failed_issuer_count": states.count(LiveResearchOfficialBatchClaimStateV2.FAILED),
        "unknown_issuer_count": states.count(LiveResearchOfficialBatchClaimStateV2.UNKNOWN),
        "discovery_provider_call_count": 1,
        "source_fetch_provider_call_count": len(terminal_results),
        "verified_document_count": sum(item.verified_document_count for item in terminal_results),
        "research_provider_call_count": 1 + len(terminal_results),
        "candidate_identity_status": "UNVERIFIED",
        "candidate_region_scope_status": "UNKNOWN",
        "monetary_cost_micros": 0,
        "qualification_grant_count": 0,
        "journey_write_count": 0,
        "page_write_count": 0,
        "channel_write_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
        "external_side_effect_count": 0,
    }
    return LiveResearchOfficialBatchExecutionResultV2(
        **body,
        result_hash=canonical_sha256(body),
    )
