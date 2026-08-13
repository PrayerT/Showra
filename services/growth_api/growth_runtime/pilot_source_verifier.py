"""Operator-only SourceVerifier runner for the first real-buyer evidence Pilot.

This service starts *after* discovery and official-document fetching.  It has
no Search or SourceFetch provider and accepts only a validated, hash-bound V3
evidence index.  The result separates transport/official-source facts from the
Agent's non-authoritative predicate proposals and unknowns.

The runner deliberately does not write qualification, Journey, Campaign, or
delivery state.  Durable TeamRun persistence remains the responsibility of the
production Temporal/Django lane; this Pilot report says so explicitly rather
than presenting process-memory output as a persisted ArtifactApplication.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from pydantic import (
    AwareDatetime,
    Field,
    field_validator,
    model_validator,
)
from pydantic import (
    ValidationError as PydanticValidationError,
)
from pydantic_ai import UsageLimits, models
from pydantic_ai.models.function import FunctionModel

from providers.contracts import canonical_sha256
from providers.pii_safety import contains_personal_data

from .journey_contracts import ContentHash, Reference, StrictJourneyRuntimeDTO
from .llm import is_approved_live_llm_provider, llm_api_key, llm_model, llm_provider
from .pilot_account_discovery import validate_pilot_official_pdf_url
from .source_verifier_agents import source_verifier_agent_v3
from .source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceEvidenceSnapshotRef,
    SourceFetchAttemptRef,
    SourceVerificationArtifactV3,
    SourceVerifierAgentInputV3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierPredicateProposalV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierSemanticDecisionSetV3,
    TeamWorkItemRef,
    assert_source_verifier_artifact_evidence_boundary_v3,
    materialize_source_verification_artifact_v3,
    source_verifier_agent_evidence_index_v3,
)
from .source_verifier_workflows import SOURCE_VERIFIER_ALLOWED_REASON_CODES_V3

PilotProviderHash = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
PilotAgentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1 = "pilot-official-disclosure-route-verifier-v1"
PILOT_RECEIPT_VERIFIER_VERSION_V1 = "pilot-official-document-receipt-verifier-v1"


def _provider_hash(value: str) -> str:
    return value if value.startswith("sha256:") else f"sha256:{value}"


def pilot_receipt_verification_hash_v1(
    *,
    source_uri: str,
    provider_config_hash: str,
    provider_receipt_payload_hash: str,
    source_snapshot_hash: str,
    verified_at: datetime,
    verifier_version: str = PILOT_RECEIPT_VERIFIER_VERSION_V1,
) -> str:
    """Hash the exact adapter receipt verification projection."""

    return canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-fetch-receipt-verification.v1",
            "verified": True,
            "verified_at": verified_at.isoformat(),
            "source_uri": source_uri,
            "provider_config_hash": _provider_hash(provider_config_hash),
            "provider_receipt_payload_hash": _provider_hash(provider_receipt_payload_hash),
            "snapshot_hash": _provider_hash(source_snapshot_hash),
            "verifier_version": verifier_version,
        }
    ).removeprefix("sha256:")


def pilot_official_route_verification_hash_v1(
    *,
    source_uri: str,
    source_host: str,
    source_document_hash: str,
    source_locator_hash: str,
    discovery_candidate_ref: str,
    discovery_provider_id: str,
    discovery_provider_version: str,
    discovery_provider_kind: str,
    discovery_query_hash: str,
    discovery_receipt_ref: str,
    discovery_receipt_hash: str,
    discovery_result_set_hash: str,
    discovery_prompt_hash: str,
    discovery_query_plan_ref: str,
    discovery_query_plan_hash: str,
    discovery_query_plan_artifact_ref: str,
    discovery_query_plan_artifact_hash: str,
    discovery_variant_id: str,
    discovery_source_ref: str,
    provider_receipt_payload_hash: str,
    receipt_verification_hash: str,
    verifier_version: str = PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1,
) -> str:
    """Bind the official allowlisted route to complete discovery/fetch lineage."""

    return canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-official-route-verification.v1",
            "official_route_verified": True,
            "source_uri": source_uri,
            "source_host": source_host,
            "source_document_hash": source_document_hash,
            "source_locator_hash": source_locator_hash,
            "discovery_candidate_ref": discovery_candidate_ref,
            "discovery_provider_id": discovery_provider_id,
            "discovery_provider_version": discovery_provider_version,
            "discovery_provider_kind": discovery_provider_kind,
            "discovery_query_hash": discovery_query_hash,
            "discovery_receipt_ref": discovery_receipt_ref,
            "discovery_receipt_hash": discovery_receipt_hash,
            "discovery_result_set_hash": discovery_result_set_hash,
            "discovery_prompt_hash": discovery_prompt_hash,
            "discovery_query_plan_ref": discovery_query_plan_ref,
            "discovery_query_plan_hash": discovery_query_plan_hash,
            "discovery_query_plan_artifact_ref": discovery_query_plan_artifact_ref,
            "discovery_query_plan_artifact_hash": discovery_query_plan_artifact_hash,
            "discovery_variant_id": discovery_variant_id,
            "discovery_source_ref": discovery_source_ref,
            "provider_receipt_payload_hash": _provider_hash(provider_receipt_payload_hash),
            "receipt_verification_hash": _provider_hash(receipt_verification_hash),
            "verifier_version": verifier_version,
        }
    ).removeprefix("sha256:")


class PilotSourceVerifierError(RuntimeError):
    """Fail-closed Pilot input, model, or lineage error."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class PilotSourceVerifierContextV1(StrictJourneyRuntimeDTO):
    """Ephemeral control refs used only for one operator Pilot invocation."""

    schema_version: Literal["showra.growth.pilot-source-verifier-context.v1"] = (
        "showra.growth.pilot-source-verifier-context.v1"
    )
    team_run_id: Reference
    source_verifier_work_item_ref: TeamWorkItemRef
    prompt_bundle_version: Reference = "source-verifier-prompts-v3"
    model_bundle_version: Reference
    candidate_name_hint: str = Field(min_length=1, max_length=256)
    candidate_name_hint_kind: Literal["LEGAL_NAME_HINT", "ISSUER_NAME_HINT"]
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"


def build_pilot_source_verifier_context_v1(
    evidence_index: SourceVerifierEvidenceIndexV3,
    *,
    candidate_name_hint: str | None = None,
    candidate_legal_name_hint: str | None = None,
    candidate_name_hint_kind: Literal["LEGAL_NAME_HINT", "ISSUER_NAME_HINT"] = ("LEGAL_NAME_HINT"),
    model_bundle_version: str | None = None,
) -> PilotSourceVerifierContextV1:
    """Create deterministic non-database refs for a report-only Pilot run."""

    run_uuid = uuid5(
        NAMESPACE_URL,
        f"showra:pilot-source-verifier:run:{evidence_index.evidence_index_hash}",
    )
    work_item_uuid = uuid5(
        NAMESPACE_URL,
        f"showra:pilot-source-verifier:work-item:{evidence_index.evidence_index_hash}",
    )
    resolved_name_hint = candidate_name_hint or candidate_legal_name_hint
    if not resolved_name_hint:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_CANDIDATE_NAME_HINT_REQUIRED",
            "an explicitly unverified candidate/issuer name hint is required",
        )
    return PilotSourceVerifierContextV1(
        team_run_id=f"pilot-team-run:{run_uuid}",
        source_verifier_work_item_ref=f"team-work-item:{work_item_uuid}",
        model_bundle_version=(
            model_bundle_version or f"source-verifier-approved-model:{llm_model()}"
        ),
        candidate_name_hint=resolved_name_hint,
        candidate_name_hint_kind=candidate_name_hint_kind,
    )


class PilotSourceVerifierCitationV1(StrictJourneyRuntimeDTO):
    """Exact public URL attached to one already verified evidence lineage."""

    schema_version: Literal["showra.growth.pilot-source-verifier-citation.v1"] = (
        "showra.growth.pilot-source-verifier-citation.v1"
    )
    source_uri: str = Field(min_length=1, max_length=2048)
    source_host: str = Field(min_length=1, max_length=253)
    source_fetch_attempt_ref: SourceFetchAttemptRef
    evidence_snapshot_ref: SourceEvidenceSnapshotRef
    evidence_content_hash: ContentHash
    provider_binding_ref: Reference
    provider_config_hash: ContentHash
    source_policy_hash: ContentHash
    provider_receipt_ref: Reference
    provider_receipt_payload_hash: ContentHash
    source_snapshot_hash: PilotProviderHash
    receipt_verification_ref: Reference
    receipt_verification_hash: ContentHash
    receipt_verifier_version: Reference
    receipt_verified_at: AwareDatetime
    official_source_verification_ref: Reference
    official_source_verification_hash: ContentHash
    official_source_verifier_version: Reference
    discovery_candidate_ref: Reference
    discovery_provider_id: Reference
    discovery_provider_version: Reference
    discovery_provider_kind: Literal["AI_WEB_SEARCH", "OFFICIAL_DISCLOSURE_SEARCH"]
    discovery_query_hash: PilotProviderHash
    discovery_receipt_ref: Reference
    discovery_receipt_hash: PilotProviderHash
    discovery_result_set_hash: PilotProviderHash
    discovery_prompt_hash: PilotProviderHash
    discovery_query_plan_ref: Reference
    discovery_query_plan_hash: PilotAgentHash
    discovery_query_plan_artifact_ref: Reference
    discovery_query_plan_artifact_hash: PilotAgentHash
    discovery_variant_id: Reference
    discovery_source_ref: Reference
    source_locator_hash: PilotProviderHash
    source_document_hash: PilotProviderHash

    @field_validator("source_uri")
    @classmethod
    def exact_public_url_is_safe_https(cls, value: str) -> str:
        return validate_pilot_official_pdf_url(value)

    @model_validator(mode="after")
    def host_matches_exact_url(self) -> PilotSourceVerifierCitationV1:
        if urlsplit(self.source_uri).hostname != self.source_host:
            raise ValueError("source_host does not match source_uri")
        expected_locator_hash = canonical_sha256(
            {
                "schema_version": "showra.growth.pilot-source-locator.v1",
                "source_uri": self.source_uri,
            }
        )
        if self.source_locator_hash != expected_locator_hash:
            raise ValueError("source_locator_hash does not bind the exact official PDF URL")
        expected_receipt_hash = pilot_receipt_verification_hash_v1(
            source_uri=self.source_uri,
            provider_config_hash=self.provider_config_hash,
            provider_receipt_payload_hash=self.provider_receipt_payload_hash,
            source_snapshot_hash=self.source_snapshot_hash,
            verified_at=self.receipt_verified_at,
            verifier_version=self.receipt_verifier_version,
        )
        if self.receipt_verification_hash != expected_receipt_hash:
            raise ValueError("receipt verification hash does not bind the source URL/receipt")
        if self.receipt_verification_ref != (
            f"source-fetch-receipt-verification:{expected_receipt_hash[:32]}"
        ):
            raise ValueError("receipt verification ref does not match its content hash")
        expected_official_hash = pilot_official_route_verification_hash_v1(
            source_uri=self.source_uri,
            source_host=self.source_host,
            source_document_hash=self.source_document_hash,
            source_locator_hash=self.source_locator_hash,
            discovery_candidate_ref=self.discovery_candidate_ref,
            discovery_provider_id=self.discovery_provider_id,
            discovery_provider_version=self.discovery_provider_version,
            discovery_provider_kind=self.discovery_provider_kind,
            discovery_query_hash=self.discovery_query_hash,
            discovery_receipt_ref=self.discovery_receipt_ref,
            discovery_receipt_hash=self.discovery_receipt_hash,
            discovery_result_set_hash=self.discovery_result_set_hash,
            discovery_prompt_hash=self.discovery_prompt_hash,
            discovery_query_plan_ref=self.discovery_query_plan_ref,
            discovery_query_plan_hash=self.discovery_query_plan_hash,
            discovery_query_plan_artifact_ref=(self.discovery_query_plan_artifact_ref),
            discovery_query_plan_artifact_hash=(self.discovery_query_plan_artifact_hash),
            discovery_variant_id=self.discovery_variant_id,
            discovery_source_ref=self.discovery_source_ref,
            provider_receipt_payload_hash=self.provider_receipt_payload_hash,
            receipt_verification_hash=self.receipt_verification_hash,
            verifier_version=self.official_source_verifier_version,
        )
        if self.official_source_verification_hash != expected_official_hash:
            raise ValueError("official verification hash does not bind discovery/fetch lineage")
        if self.official_source_verification_ref != (
            f"official-source-verification:{expected_official_hash[:32]}"
        ):
            raise ValueError("official verification ref does not match its content hash")
        return self


class PilotSourceVerifierEvidenceFactV1(StrictJourneyRuntimeDTO):
    """A provenance fact, not a buyer/legal-entity fact or qualification grant."""

    fact_type: Literal["RECEIPT_VERIFIED_OFFICIAL_EXCERPT"] = "RECEIPT_VERIFIED_OFFICIAL_EXCERPT"
    predicate: SourceVerifierQualificationPredicateV3
    source_uri: str
    source_host: str
    source_locator_hash: PilotProviderHash
    source_document_hash: PilotProviderHash
    discovery_candidate_ref: Reference
    discovery_provider_id: Reference
    discovery_provider_kind: Literal["AI_WEB_SEARCH", "OFFICIAL_DISCLOSURE_SEARCH"]
    discovery_receipt_ref: Reference
    discovery_receipt_hash: PilotProviderHash
    source_fetch_attempt_ref: SourceFetchAttemptRef
    evidence_snapshot_ref: SourceEvidenceSnapshotRef
    evidence_content_hash: ContentHash
    provider_receipt_ref: Reference
    provider_receipt_payload_hash: ContentHash
    receipt_verification_ref: Reference
    receipt_verification_hash: ContentHash
    receipt_verified_at: str
    official_source_verification_ref: Reference
    official_source_verification_hash: ContentHash
    excerpt_location: str
    excerpt_text: str
    buyer_fact_granted: Literal[False] = False


class PilotSourceVerifierInferenceV1(StrictJourneyRuntimeDTO):
    """One evidence-bound Agent proposal, explicitly non-authoritative."""

    predicate: SourceVerifierQualificationPredicateV3
    status: Literal["SUPPORTED", "REFUTED", "CONFLICTED"]
    source_fetch_attempt_refs: tuple[SourceFetchAttemptRef, ...]
    evidence_snapshot_refs: tuple[SourceEvidenceSnapshotRef, ...]
    evidence_content_hashes: tuple[ContentHash, ...]
    reason_codes: tuple[str, ...]
    authoritative: Literal[False] = False


class PilotSourceVerifierUnknownV1(StrictJourneyRuntimeDTO):
    predicate: SourceVerifierQualificationPredicateV3
    reason_codes: tuple[str, ...]


class PilotSourceVerifierReportV1(StrictJourneyRuntimeDTO):
    """Fact/inference/unknown report suitable for operator inspection."""

    schema_version: Literal["showra.growth.pilot-source-verifier-report.v1"] = (
        "showra.growth.pilot-source-verifier-report.v1"
    )
    run_status: Literal["PROPOSAL_READY", "DEFERRED_NO_VERIFIED_OFFICIAL_EVIDENCE"]
    candidate_observation_ref: Reference
    candidate_name_hint: str
    candidate_name_hint_kind: Literal["LEGAL_NAME_HINT", "ISSUER_NAME_HINT"]
    candidate_identity_status: Literal["UNVERIFIED"]
    evidence_index_ref: Reference
    evidence_index_hash: ContentHash
    facts: tuple[PilotSourceVerifierEvidenceFactV1, ...]
    inferences: tuple[PilotSourceVerifierInferenceV1, ...]
    unknowns: tuple[PilotSourceVerifierUnknownV1, ...]
    artifact: SourceVerificationArtifactV3 | None = None
    artifact_content_hash: ContentHash | None = None
    model_provider: str | None = None
    model_request_count: int = Field(default=0, ge=0, le=1)
    model_tool_call_count: Literal[0] = 0
    model_input_tokens: int = Field(default=0, ge=0)
    model_output_tokens: int = Field(default=0, ge=0)
    artifact_persisted: Literal[False] = False
    application_persisted: Literal[False] = False
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    external_send_count: Literal[0] = 0
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PilotSourceVerifierModelResultV1:
    semantic_decisions: SourceVerifierSemanticDecisionSetV3
    provider: str
    request_count: int
    tool_call_count: int
    input_tokens: int
    output_tokens: int


PilotSourceVerifierModelRunnerV1 = Callable[
    [SourceVerifierAgentInputV3],
    Awaitable[PilotSourceVerifierModelResultV1],
]

PILOT_SOURCE_VERIFIER_INPUT_TOKEN_LIMIT_V1 = 8192
PILOT_SOURCE_VERIFIER_OUTPUT_TOKEN_LIMIT_V1 = 4096
PILOT_SOURCE_VERIFIER_TOTAL_TOKEN_LIMIT_V1 = 12288
PILOT_SOURCE_VERIFIER_MAX_INPUT_JSON_BYTES_V1 = 64_000


async def _run_approved_source_verifier_model_v1(
    agent_input: SourceVerifierAgentInputV3,
) -> PilotSourceVerifierModelResultV1:
    provider = llm_provider().strip().lower()
    model = source_verifier_agent_v3.model
    test_model_loaded = isinstance(model, FunctionModel) or model.__class__.__module__.startswith(
        "pydantic_ai.models.test"
    )
    if not is_approved_live_llm_provider(provider) or not llm_api_key() or test_model_loaded:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_APPROVED_MODEL_REQUIRED",
            "approved real SourceVerifier model/key is required; offline fallback is forbidden",
        )
    models.ALLOW_MODEL_REQUESTS = True
    result = await source_verifier_agent_v3.run(
        agent_input.model_dump_json(),
        usage_limits=UsageLimits(
            request_limit=1,
            tool_calls_limit=0,
            input_tokens_limit=PILOT_SOURCE_VERIFIER_INPUT_TOKEN_LIMIT_V1,
            output_tokens_limit=PILOT_SOURCE_VERIFIER_OUTPUT_TOKEN_LIMIT_V1,
            total_tokens_limit=PILOT_SOURCE_VERIFIER_TOTAL_TOKEN_LIMIT_V1,
        ),
    )
    usage = result.usage
    return PilotSourceVerifierModelResultV1(
        semantic_decisions=result.output,
        provider=provider,
        request_count=usage.requests,
        tool_call_count=usage.tool_calls,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
    )


def _citation_map(
    citations: Sequence[PilotSourceVerifierCitationV1],
) -> dict[str, PilotSourceVerifierCitationV1]:
    try:
        validated = tuple(
            PilotSourceVerifierCitationV1.model_validate(item.model_dump(mode="json"))
            for item in citations
        )
    except (AttributeError, PydanticValidationError) as exc:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_CITATION_INVALID",
            "source URL citation failed its allowlist/hash-bound closure",
        ) from exc
    mapped = {item.evidence_snapshot_ref: item for item in validated}
    if len(mapped) != len(citations):
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_CITATION_DUPLICATE",
            "each evidence snapshot must have exactly one source URL citation",
        )
    return mapped


def _evidence_facts(
    evidence_index: SourceVerifierEvidenceIndexV3,
    citations: Sequence[PilotSourceVerifierCitationV1],
) -> tuple[PilotSourceVerifierEvidenceFactV1, ...]:
    citation_by_snapshot = _citation_map(citations)
    facts: list[PilotSourceVerifierEvidenceFactV1] = []
    referenced_citations: set[str] = set()
    for indexed in evidence_index.predicate_evidence:
        for evidence in indexed.evidence:
            excerpt = evidence.official_excerpt
            if excerpt is None:
                continue
            if contains_personal_data(excerpt.excerpt_text):
                raise PilotSourceVerifierError(
                    "PILOT_SOURCE_VERIFIER_PERSONAL_DATA_FORBIDDEN",
                    "official excerpt contains personal/contact data",
                )
            citation = citation_by_snapshot.get(evidence.evidence_snapshot_ref)
            if citation is None:
                raise PilotSourceVerifierError(
                    "PILOT_SOURCE_VERIFIER_SOURCE_URL_CITATION_REQUIRED",
                    "every Agent-visible official excerpt requires its exact public URL",
                )
            if (
                citation.source_fetch_attempt_ref != evidence.source_fetch_attempt_ref
                or citation.evidence_content_hash != evidence.evidence_content_hash
                or citation.provider_binding_ref != evidence.provider_binding_ref
                or citation.provider_config_hash != evidence.provider_config_hash
                or citation.source_policy_hash != evidence.source_policy_hash
                or citation.provider_receipt_ref != evidence.provider_receipt_ref
                or citation.provider_receipt_payload_hash != evidence.provider_receipt_payload_hash
                or citation.receipt_verification_ref != evidence.receipt_verification_ref
                or citation.receipt_verification_hash != evidence.receipt_verification_hash
                or citation.receipt_verifier_version != evidence.receipt_verifier_version
                or citation.receipt_verified_at != evidence.receipt_verified_at
                or citation.official_source_verification_ref
                != excerpt.official_source_verification_ref
                or citation.official_source_verification_hash
                != excerpt.official_source_verification_hash
                or citation.official_source_verifier_version
                != excerpt.official_source_verifier_version
            ):
                raise PilotSourceVerifierError(
                    "PILOT_SOURCE_VERIFIER_CITATION_LINEAGE_MISMATCH",
                    "source URL citation does not match the verified evidence hashes",
                )
            referenced_citations.add(citation.evidence_snapshot_ref)
            facts.append(
                PilotSourceVerifierEvidenceFactV1(
                    predicate=indexed.predicate,
                    source_uri=citation.source_uri,
                    source_host=citation.source_host,
                    source_locator_hash=citation.source_locator_hash,
                    source_document_hash=citation.source_document_hash,
                    discovery_candidate_ref=citation.discovery_candidate_ref,
                    discovery_provider_id=citation.discovery_provider_id,
                    discovery_provider_kind=citation.discovery_provider_kind,
                    discovery_receipt_ref=citation.discovery_receipt_ref,
                    discovery_receipt_hash=citation.discovery_receipt_hash,
                    source_fetch_attempt_ref=evidence.source_fetch_attempt_ref,
                    evidence_snapshot_ref=evidence.evidence_snapshot_ref,
                    evidence_content_hash=evidence.evidence_content_hash,
                    provider_receipt_ref=evidence.provider_receipt_ref,
                    provider_receipt_payload_hash=evidence.provider_receipt_payload_hash,
                    receipt_verification_ref=evidence.receipt_verification_ref,
                    receipt_verification_hash=evidence.receipt_verification_hash,
                    receipt_verified_at=evidence.receipt_verified_at.isoformat(),
                    official_source_verification_ref=(excerpt.official_source_verification_ref),
                    official_source_verification_hash=(excerpt.official_source_verification_hash),
                    excerpt_location=excerpt.excerpt_location,
                    excerpt_text=excerpt.excerpt_text,
                )
            )
    if set(citation_by_snapshot) != referenced_citations:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_UNUSED_CITATION_FORBIDDEN",
            "citations may reference only Agent-visible evidence in this exact index",
        )
    return tuple(facts)


def _unknowns_without_model() -> tuple[PilotSourceVerifierUnknownV1, ...]:
    return tuple(
        PilotSourceVerifierUnknownV1(
            predicate=predicate,
            reason_codes=("NO_FETCH_VERIFIED_OFFICIAL_EVIDENCE",),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )


def _split_proposals(
    proposals: tuple[SourceVerifierPredicateProposalV3, ...],
) -> tuple[
    tuple[PilotSourceVerifierInferenceV1, ...],
    tuple[PilotSourceVerifierUnknownV1, ...],
]:
    inferences: list[PilotSourceVerifierInferenceV1] = []
    unknowns: list[PilotSourceVerifierUnknownV1] = []
    for proposal in proposals:
        if proposal.status.value == "UNKNOWN":
            unknowns.append(
                PilotSourceVerifierUnknownV1(
                    predicate=proposal.predicate,
                    reason_codes=proposal.reason_codes,
                )
            )
            continue
        inferences.append(
            PilotSourceVerifierInferenceV1(
                predicate=proposal.predicate,
                status=proposal.status.value,
                source_fetch_attempt_refs=proposal.source_fetch_attempt_refs,
                evidence_snapshot_refs=proposal.evidence_snapshot_refs,
                evidence_content_hashes=proposal.evidence_content_hashes,
                reason_codes=proposal.reason_codes,
            )
        )
    return tuple(inferences), tuple(unknowns)


async def run_pilot_source_verifier(
    evidence_index: SourceVerifierEvidenceIndexV3,
    *,
    context: PilotSourceVerifierContextV1,
    citations: Sequence[PilotSourceVerifierCitationV1],
    model_runner: PilotSourceVerifierModelRunnerV1 | None = None,
) -> PilotSourceVerifierReportV1:
    """Run one bounded proposal or return DEFER before any model call."""

    facts = _evidence_facts(evidence_index, citations)
    if not facts:
        return PilotSourceVerifierReportV1(
            run_status="DEFERRED_NO_VERIFIED_OFFICIAL_EVIDENCE",
            candidate_observation_ref=evidence_index.candidate_observation_ref,
            candidate_name_hint=context.candidate_name_hint,
            candidate_name_hint_kind=context.candidate_name_hint_kind,
            candidate_identity_status=context.candidate_identity_status,
            evidence_index_ref=evidence_index.evidence_index_ref,
            evidence_index_hash=evidence_index.evidence_index_hash,
            facts=(),
            inferences=(),
            unknowns=_unknowns_without_model(),
            reason_codes=(
                "NO_FETCH_VERIFIED_OFFICIAL_EVIDENCE",
                "MODEL_CALL_SKIPPED",
                "QUALIFICATION_REMAINS_UNVERIFIED",
            ),
        )

    agent_input = SourceVerifierAgentInputV3(
        organization_id=evidence_index.organization_id,
        team_run_id=context.team_run_id,
        source_verifier_work_item_ref=context.source_verifier_work_item_ref,
        candidate_observation_ref=evidence_index.candidate_observation_ref,
        search_run_ref=evidence_index.search_run_ref,
        prompt_bundle_version=context.prompt_bundle_version,
        model_bundle_version=context.model_bundle_version,
        evidence_index=source_verifier_agent_evidence_index_v3(evidence_index),
        allowed_reason_codes=SOURCE_VERIFIER_ALLOWED_REASON_CODES_V3,
    )
    serialized_input_size = len(agent_input.model_dump_json().encode("utf-8"))
    if serialized_input_size > PILOT_SOURCE_VERIFIER_MAX_INPUT_JSON_BYTES_V1:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_MODEL_INPUT_TOO_LARGE",
            "bounded SourceVerifier input exceeds its Temporal-history payload ceiling",
        )
    result = await (model_runner or _run_approved_source_verifier_model_v1)(agent_input)
    if result.request_count != 1 or result.tool_call_count != 0:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_MODEL_USAGE_INVALID",
            "SourceVerifier must issue exactly one request and zero tool calls",
        )
    try:
        artifact = materialize_source_verification_artifact_v3(
            agent_input=agent_input,
            semantic_decisions=result.semantic_decisions,
        )
    except ValueError as exc:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_SEMANTIC_DECISION_INVALID",
            "Agent semantic decision cited evidence outside its predicate input",
        ) from exc
    if (
        artifact.organization_id != evidence_index.organization_id
        or artifact.team_run_id != context.team_run_id
        or artifact.source_verifier_work_item_ref != context.source_verifier_work_item_ref
        or artifact.prompt_bundle_version != context.prompt_bundle_version
        or artifact.model_bundle_version != context.model_bundle_version
    ):
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_ARTIFACT_SCOPE_MISMATCH",
            "Agent output changed immutable Pilot lineage",
        )
    try:
        assert_source_verifier_artifact_evidence_boundary_v3(artifact, evidence_index)
    except ValueError as exc:
        raise PilotSourceVerifierError(
            "PILOT_SOURCE_VERIFIER_ARTIFACT_EVIDENCE_INVALID",
            "Agent output cites evidence outside the verified official index",
        ) from exc
    inferences, unknowns = _split_proposals(artifact.predicate_proposals)
    from .journey_contracts import canonical_payload_hash

    return PilotSourceVerifierReportV1(
        run_status="PROPOSAL_READY",
        candidate_observation_ref=evidence_index.candidate_observation_ref,
        candidate_name_hint=context.candidate_name_hint,
        candidate_name_hint_kind=context.candidate_name_hint_kind,
        candidate_identity_status=context.candidate_identity_status,
        evidence_index_ref=evidence_index.evidence_index_ref,
        evidence_index_hash=evidence_index.evidence_index_hash,
        facts=facts,
        inferences=inferences,
        unknowns=unknowns,
        artifact=artifact,
        artifact_content_hash=canonical_payload_hash(artifact),
        model_provider=result.provider,
        model_request_count=result.request_count,
        model_tool_call_count=0,
        model_input_tokens=result.input_tokens,
        model_output_tokens=result.output_tokens,
        reason_codes=(
            "FETCH_VERIFIED_OFFICIAL_EVIDENCE_REVIEWED",
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "QUALIFICATION_REMAINS_UNVERIFIED",
        ),
    )


__all__ = [
    "PILOT_SOURCE_VERIFIER_INPUT_TOKEN_LIMIT_V1",
    "PILOT_SOURCE_VERIFIER_MAX_INPUT_JSON_BYTES_V1",
    "PILOT_SOURCE_VERIFIER_OUTPUT_TOKEN_LIMIT_V1",
    "PILOT_SOURCE_VERIFIER_TOTAL_TOKEN_LIMIT_V1",
    "PilotSourceVerifierCitationV1",
    "PilotSourceVerifierContextV1",
    "PilotSourceVerifierError",
    "PilotSourceVerifierModelResultV1",
    "PilotSourceVerifierReportV1",
    "build_pilot_source_verifier_context_v1",
    "run_pilot_source_verifier",
]
