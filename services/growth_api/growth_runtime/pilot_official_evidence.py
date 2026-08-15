"""Read-only official-document evidence preparation for the operator Pilot.

The bridge consumes an exact, receipt-backed discovery target, performs one
fetch through the existing ``OfficialPublicDocumentProvider`` V2 contract,
verifies that provider receipt, verifies the allowlisted CNINFO/SSE disclosure
route, and builds the bounded V3 evidence index consumed by SourceVerifier.

Transport provenance is not treated as a semantic fact.  Predicate entries
remain ``UNKNOWN``; the independent SourceVerifier receives only the selected
official excerpts and must form its own proposal.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field, field_validator, model_validator

from providers.contracts import ExecutionMode, canonical_sha256
from providers.live_source_fetch_contracts import (
    ADAPTER_FETCH_PROVENANCE_ONLY,
    LiveSourceFetchProviderV2,
    SourceFetchRequestV2,
    SourceFetchSnapshotV2,
    SourcePolicyState,
)
from providers.pii_safety import contains_personal_data

from .journey_contracts import Reference, StrictJourneyRuntimeDTO
from .pilot_account_discovery import (
    PilotOfficialEvidenceTarget,
    validate_pilot_official_pdf_url,
)
from .pilot_source_verifier import (
    PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1,
    PILOT_RECEIPT_VERIFIER_VERSION_V1,
    PilotSourceVerifierCitationV1,
    pilot_official_route_verification_hash_v1,
    pilot_receipt_verification_hash_v1,
)
from .source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceRefV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierOfficialEvidenceExcerptV3,
    SourceVerifierPredicateEvidenceIndexV3,
    SourceVerifierQualificationPredicateV3,
    source_verifier_evidence_index_hash_v3,
    source_verifier_receipt_bound_excerpt_hash_v3,
)


class PilotOfficialEvidenceError(RuntimeError):
    """Fail-closed discovery/fetch/receipt/excerpt preparation error."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class PilotPredicateEvidenceQueryV1(StrictJourneyRuntimeDTO):
    """Deterministic page selector; it grants no semantic predicate status."""

    schema_version: Literal["showra.growth.pilot-predicate-evidence-query.v1"] = (
        "showra.growth.pilot-predicate-evidence-query.v1"
    )
    predicate: SourceVerifierQualificationPredicateV3
    term_groups: tuple[tuple[str, ...], ...] = Field(min_length=1, max_length=4)
    max_excerpt_characters: int = Field(default=720, ge=160, le=760)

    @field_validator("term_groups")
    @classmethod
    def terms_are_bounded_and_unique(
        cls,
        groups: tuple[tuple[str, ...], ...],
    ) -> tuple[tuple[str, ...], ...]:
        normalized: list[tuple[str, ...]] = []
        for group in groups:
            if not group or len(group) > 12:
                raise ValueError("each term group must contain 1..12 terms")
            values = tuple(item.strip() for item in group)
            if any(
                not item or len(item) > 64 or contains_personal_data(item) for item in values
            ) or len(set(values)) != len(values):
                raise ValueError("query terms must be unique, bounded, and PII-free")
            normalized.append(values)
        if len(set(normalized)) != len(normalized):
            raise ValueError("term groups must be unique")
        return tuple(normalized)


class PilotOfficialEvidenceBundleV1(StrictJourneyRuntimeDTO):
    """Receipt-verified handoff to the zero-network SourceVerifier runner."""

    schema_version: Literal["showra.growth.pilot-official-evidence-bundle.v1"] = (
        "showra.growth.pilot-official-evidence-bundle.v1"
    )
    discovery_candidate_ref: Reference
    candidate_name_hint: str
    candidate_name_hint_kind: Literal["LEGAL_NAME_HINT", "ISSUER_NAME_HINT"]
    candidate_identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    exact_source_uri: str
    provider_id: Reference
    provider_version: Reference
    provider_config_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    authorization_policy_fingerprint: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    authorization_policy_scope: Literal["LOCAL_FROZEN_PUBLIC_CORPORATE_READ_ONLY_DESCRIPTOR"] = (
        "LOCAL_FROZEN_PUBLIC_CORPORATE_READ_ONLY_DESCRIPTOR"
    )
    remote_terms_content_verified: Literal[False] = False
    provider_receipt_payload_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    provider_receipt_hmac: str = Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$")
    receipt_scope: Literal["ADAPTER_FETCH_AND_PROVENANCE_ONLY"]
    receipt_key_id: Reference
    receipt_key_version: Reference
    receipt_key_scope: Literal["PROCESS_EPHEMERAL", "CONFIGURED_DURABLE"]
    receipt_durable: bool
    publisher_identity_verified: Literal[False] = False
    publisher_signature_verified: Literal[False] = False
    semantic_extraction_verified: Literal[False] = False
    source_snapshot_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    source_content_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    captured_at: str
    receipt_verified_at: str
    response_bytes: int = Field(ge=1)
    page_count: int = Field(ge=1)
    projected_page_count: int = Field(ge=1)
    projection_parser_version: Reference
    projection_truncated: bool
    provider_receipt_verified: Literal[True] = True
    official_route_verified: Literal[True] = True
    evidence_index: SourceVerifierEvidenceIndexV3
    citations: tuple[PilotSourceVerifierCitationV1, ...]
    sanitized_text: str | None = Field(default=None, max_length=200_000)
    source_fetch_provider_call_count: Literal[1] = 1
    model_call_count: Literal[0] = 0
    qualification_grant_count: Literal[0] = 0
    journey_write_count: Literal[0] = 0
    external_send_count: Literal[0] = 0

    @model_validator(mode="after")
    def citations_match_visible_evidence(self) -> PilotOfficialEvidenceBundleV1:
        visible = {
            evidence.evidence_snapshot_ref
            for entry in self.evidence_index.predicate_evidence
            for evidence in entry.evidence
            if evidence.official_excerpt is not None
        }
        if visible != {item.evidence_snapshot_ref for item in self.citations}:
            raise ValueError("citations must cover exactly the Agent-visible evidence")
        ephemeral = self.receipt_key_version == "process-ephemeral-v1"
        if ephemeral != (self.receipt_key_scope == "PROCESS_EPHEMERAL"):
            raise ValueError("receipt key version and scope disagree")
        if self.receipt_durable == ephemeral:
            raise ValueError("process-ephemeral receipts cannot be marked durable")
        return self


def _plain_hash(value: str, *, field: str) -> str:
    candidate = value.removeprefix("sha256:")
    if len(candidate) != 64 or any(item not in "0123456789abcdef" for item in candidate):
        raise PilotOfficialEvidenceError(
            "PILOT_OFFICIAL_EVIDENCE_HASH_INVALID",
            f"{field} is not a SHA-256 fingerprint",
        )
    return candidate


def _stable_uuid(kind: str, value: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"showra:pilot-official-evidence:{kind}:{value}"))


def build_operator_official_evidence_target_v1(
    *,
    source_uri: str,
    issuer_name_hint: str,
) -> PilotOfficialEvidenceTarget:
    """Build a typed operator-only target without pretending it was AI discovery."""

    exact_uri = validate_pilot_official_pdf_url(source_uri)
    source_host = exact_uri.split("/", 3)[2]
    query_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.operator-official-url-query.v1",
            "source_uri": exact_uri,
            "issuer_name_hint": issuer_name_hint,
            "identity_status": "UNVERIFIED",
        }
    )
    prompt_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.operator-official-url-input.v1",
            "query_hash": query_hash,
            "model_used": False,
        }
    )
    locator_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-locator.v1",
            "source_uri": exact_uri,
        }
    )
    result_set_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.operator-official-url-result.v1",
            "query_hash": query_hash,
            "source_locator_hash": locator_hash,
        }
    )
    receipt_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.operator-official-url-receipt.v1",
            "provider_id": "operator-exact-official-url-v1",
            "provider_kind": "OFFICIAL_DISCLOSURE_SEARCH",
            "query_hash": query_hash,
            "result_set_hash": result_set_hash,
            "source_locator_hash": locator_hash,
            "customer_side_effect_count": 0,
        }
    )
    document_hash = canonical_sha256(
        {
            "schema_version": "showra.growth.pilot-source-document.v1",
            "source_uri": exact_uri,
            "source_locator_hash": locator_hash,
            "discovery_receipt_hash": receipt_hash,
        }
    )
    fingerprint = query_hash.removeprefix("sha256:")
    return PilotOfficialEvidenceTarget(
        candidate_ref=f"operatorcandidate:{fingerprint}",
        legal_name_hint=None,
        issuer_name_hint=issuer_name_hint,
        identity_status="UNVERIFIED",
        source_uri=exact_uri,
        source_host=source_host,
        source_document_hash=document_hash,
        source_locator_hash=locator_hash,
        discovery_provider_id="operator-exact-official-url-v1",
        discovery_provider_kind="OFFICIAL_DISCLOSURE_SEARCH",
        discovery_provider_version="operator-exact-official-url-v1",
        discovery_query_hash=query_hash,
        discovery_receipt_ref=f"operator-official-url-receipt:{fingerprint[:32]}",
        discovery_receipt_hash=receipt_hash,
        discovery_result_set_hash=result_set_hash,
        discovery_prompt_hash=prompt_hash,
        discovery_query_plan_ref=f"operator-official-url-query:{fingerprint[:32]}",
        discovery_query_plan_hash=_plain_hash(
            query_hash,
            field="operator.discovery_query_plan_hash",
        ),
        discovery_query_plan_artifact_ref=(f"operator-official-url-input:{fingerprint[:32]}"),
        discovery_query_plan_artifact_hash=_plain_hash(
            prompt_hash,
            field="operator.discovery_query_plan_artifact_hash",
        ),
        discovery_variant_id="operator-variant:exact-official-disclosure-url",
        discovery_source_ref=f"officialdoc:{document_hash.removeprefix('sha256:')}",
    )


def build_real_buyer_evidence_queries_v1(
    *,
    product_terms: Sequence[str],
    application_terms: Sequence[str],
) -> tuple[PilotPredicateEvidenceQueryV1, ...]:
    """Build generic buyer-evidence selectors from Agent-owned product terms."""

    products = tuple(dict.fromkeys(item.strip() for item in product_terms if item.strip()))
    applications = tuple(dict.fromkeys(item.strip() for item in application_terms if item.strip()))
    if not products or not applications:
        raise PilotOfficialEvidenceError(
            "PILOT_BUYER_EVIDENCE_TERMS_REQUIRED",
            "product and application terms must both be non-empty",
        )
    if len(products) > 8 or len(applications) > 8:
        raise PilotOfficialEvidenceError(
            "PILOT_BUYER_EVIDENCE_TERMS_OUT_OF_BOUNDS",
            "product and application terms must preserve the Agent plan limit of eight",
        )
    procurement_markers = ("采购", "购入", "主要原材料", "外购")
    manufacturing_markers = (
        "生产",
        "大批量生产",
        "主要产品",
        "产品包括",
        "produces",
        "manufactures",
        "products include",
    )
    # The one-shot CNINFO query deliberately keeps one specific product phrase
    # so relevance ranking is not diluted.  A filing can use the shorter
    # Catalog-derived CJK suffix for the same component (for example the
    # approved search phrase ``粉末冶金内外转子`` appears as ``内外转子`` in the
    # raw-material section).  Admit only that literal, bounded suffix as an OR
    # selector; it remains receipt-bound UNKNOWN evidence for SourceVerifier
    # and never becomes a fact or qualification grant on its own.
    # Preserve every original term first, then add at most the remaining
    # contract capacity as suffix aliases.  The evidence DTO admits 12 terms
    # per OR group while an Agent plan can contain eight product terms.
    evidence_product_terms = list(products)
    for product in products:
        if (
            len(product) > 4
            and all("\u3400" <= character <= "\u9fff" for character in product)
            and (suffix := product[-4:]) not in evidence_product_terms
        ):
            evidence_product_terms.append(suffix)
    return (
        PilotPredicateEvidenceQueryV1(
            predicate=SourceVerifierQualificationPredicateV3.DIRECT_ACCOUNT_ROLE,
            term_groups=(manufacturing_markers, applications),
        ),
        PilotPredicateEvidenceQueryV1(
            predicate=SourceVerifierQualificationPredicateV3.MAKE_OR_BUY,
            term_groups=(procurement_markers, tuple(evidence_product_terms[:12])),
        ),
    )


def _request_for_target(
    target: PilotOfficialEvidenceTarget,
    *,
    provider: LiveSourceFetchProviderV2,
) -> SourceFetchRequestV2:
    config = provider.capabilities()
    seed = target.source_document_hash
    return SourceFetchRequestV2(
        request_id=f"source-fetch-request:{_stable_uuid('request', seed)}",
        fetch_attempt_ref=f"source-fetch-attempt:{_stable_uuid('attempt', seed)}",
        provider_binding_ref=(
            f"source-fetch-provider-binding:{_stable_uuid('binding', config.config_hash)}"
        ),
        execution_mode=ExecutionMode.LIVE,
        scenario_id=None,
        discovery_source_id=target.discovery_provider_id,
        origin_source_id=config.origin_source_id,
        source_ref=target.discovery_source_ref,
        source_ref_document_hash=target.source_document_hash,
        source_uri=target.source_uri,
        purpose="buyer-evidence-research",
    )


def _assert_fetch_boundary(
    target: PilotOfficialEvidenceTarget,
    *,
    provider: LiveSourceFetchProviderV2,
    request: SourceFetchRequestV2,
    snapshot: SourceFetchSnapshotV2,
) -> None:
    config = provider.capabilities()
    if (
        target.execution_mode is not ExecutionMode.LIVE
        or target.simulation
        or target.customer_side_effect_count != 0
        or target.identity_status != "UNVERIFIED"
        or validate_pilot_official_pdf_url(target.source_uri) != target.source_uri
        or config.execution_mode is not ExecutionMode.LIVE
        or config.policy_state is not SourcePolicyState.SOURCE_POLICY_FROZEN
        or config.publisher_identity_verified
        or config.upstream_signature_verified
        or config.semantic_extraction_verified
        or snapshot.source_uri != target.source_uri
        or snapshot.source_host != target.source_host
        or snapshot.source_ref != target.discovery_source_ref
        or snapshot.source_ref_document_hash != target.source_document_hash
        or snapshot.discovery_source_id != target.discovery_provider_id
        or snapshot.fetch_attempt_ref != request.fetch_attempt_ref
        or snapshot.provider_binding_ref != request.provider_binding_ref
        or snapshot.provider_config_hash != config.config_hash
        or snapshot.evidence_level != ADAPTER_FETCH_PROVENANCE_ONLY
        or snapshot.persisted_personal_data
        or snapshot.publisher_identity_verified
        or snapshot.upstream_signature_verified
        or snapshot.semantic_extraction_verified
        or snapshot.semantic_grants
        or snapshot.sanitized_text is None
        or not snapshot.text_spans
    ):
        raise PilotOfficialEvidenceError(
            "PILOT_OFFICIAL_FETCH_BOUNDARY_INVALID",
            "official document fetch crossed target, policy, privacy, or non-grant scope",
        )
    if not provider.verify_receipt(snapshot):
        raise PilotOfficialEvidenceError(
            "PILOT_OFFICIAL_FETCH_RECEIPT_INVALID",
            "official document Provider receipt verification failed",
        )


def _matching_page_texts(
    snapshot: SourceFetchSnapshotV2,
    query: PilotPredicateEvidenceQueryV1,
) -> tuple[tuple[int | None, str], ...]:
    assert snapshot.sanitized_text is not None
    matches: list[tuple[int | None, str]] = []
    for span in snapshot.text_spans:
        page_text = snapshot.sanitized_text[span.start_char_offset : span.end_char_offset]
        folded = page_text.casefold()
        if all(any(term.casefold() in folded for term in group) for group in query.term_groups):
            matches.append((span.page_number, page_text))
        if len(matches) == 2:
            break
    return tuple(matches)


def _bounded_page_excerpt(
    page_number: int | None,
    page_text: str,
    *,
    query: PilotPredicateEvidenceQueryV1,
) -> str:
    folded = page_text.casefold()
    positions = [
        position
        for group in query.term_groups
        for term in group
        if (position := folded.find(term.casefold())) >= 0
    ]
    if not positions:
        raise PilotOfficialEvidenceError(
            "PILOT_OFFICIAL_EXCERPT_SELECTION_INVALID",
            "matched page has no query term position",
        )
    prefix = f"第{page_number}页：" if page_number is not None else "页码未知："
    budget = query.max_excerpt_characters - len(prefix)
    left = max(0, min(positions) - budget // 3)
    right = min(len(page_text), left + budget)
    if right - left < budget:
        left = max(0, right - budget)
    excerpt = prefix + " ".join(page_text[left:right].split())
    if contains_personal_data(excerpt):
        raise PilotOfficialEvidenceError(
            "PILOT_OFFICIAL_EXCERPT_PERSONAL_DATA_FORBIDDEN",
            "selected official excerpt contains personal/contact data",
        )
    return excerpt[: query.max_excerpt_characters].strip()


def _official_and_receipt_verification(
    target: PilotOfficialEvidenceTarget,
    snapshot: SourceFetchSnapshotV2,
    *,
    verified_at: datetime,
) -> tuple[str, str, str, str]:
    receipt_hash = pilot_receipt_verification_hash_v1(
        source_uri=snapshot.source_uri,
        provider_config_hash=snapshot.provider_config_hash,
        provider_receipt_payload_hash=snapshot.provider_receipt_payload_hash,
        source_snapshot_hash=snapshot.snapshot_hash,
        verified_at=verified_at,
    )
    receipt_ref = f"source-fetch-receipt-verification:{receipt_hash[:32]}"
    official_hash = pilot_official_route_verification_hash_v1(
        source_uri=target.source_uri,
        source_host=target.source_host,
        source_document_hash=target.source_document_hash,
        source_locator_hash=target.source_locator_hash,
        discovery_candidate_ref=target.candidate_ref,
        discovery_provider_id=target.discovery_provider_id,
        discovery_provider_version=target.discovery_provider_version,
        discovery_provider_kind=target.discovery_provider_kind,
        discovery_query_hash=target.discovery_query_hash,
        discovery_receipt_ref=target.discovery_receipt_ref,
        discovery_receipt_hash=target.discovery_receipt_hash,
        discovery_result_set_hash=target.discovery_result_set_hash,
        discovery_prompt_hash=target.discovery_prompt_hash,
        discovery_query_plan_ref=target.discovery_query_plan_ref,
        discovery_query_plan_hash=target.discovery_query_plan_hash,
        discovery_query_plan_artifact_ref=target.discovery_query_plan_artifact_ref,
        discovery_query_plan_artifact_hash=(target.discovery_query_plan_artifact_hash),
        discovery_variant_id=target.discovery_variant_id,
        discovery_source_ref=target.discovery_source_ref,
        provider_receipt_payload_hash=snapshot.provider_receipt_payload_hash,
        receipt_verification_hash=receipt_hash,
    )
    official_ref = f"official-source-verification:{official_hash[:32]}"
    return (
        receipt_ref,
        receipt_hash,
        official_ref,
        official_hash,
    )


def _evidence_for_query(
    query: PilotPredicateEvidenceQueryV1,
    *,
    target: PilotOfficialEvidenceTarget,
    provider: LiveSourceFetchProviderV2,
    snapshot: SourceFetchSnapshotV2,
    evidence_snapshot_ref: str,
    receipt_ref: str,
    receipt_hash: str,
    official_ref: str,
    official_hash: str,
    verified_at: datetime,
) -> SourceVerifierEvidenceRefV3 | None:
    pages = _matching_page_texts(snapshot, query)
    if not pages:
        return None
    excerpts = tuple(_bounded_page_excerpt(page, text, query=query) for page, text in pages)
    combined = "\n".join(excerpts)
    if len(combined) > 800:
        combined = combined[:800].rstrip()
    locations = tuple(f"{page}" if page is not None else "unknown" for page, _text in pages)
    attempt_ref = snapshot.fetch_attempt_ref
    evidence_hash = _plain_hash(snapshot.content_hash, field="snapshot.content_hash")
    provider_receipt_hash = _plain_hash(
        snapshot.provider_receipt_payload_hash,
        field="snapshot.provider_receipt_payload_hash",
    )
    excerpt = SourceVerifierOfficialEvidenceExcerptV3(
        excerpt_ref=(
            f"official-evidence-excerpt:{query.predicate.value.lower()}:"
            f"{_plain_hash(snapshot.snapshot_hash, field='snapshot.snapshot_hash')[:24]}"
        ),
        excerpt_location=f"PDF pages {','.join(locations)}",
        excerpt_text=combined,
        official_source_verification_ref=official_ref,
        official_source_verification_hash=official_hash,
        official_source_verifier_version=PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1,
        receipt_bound_excerpt_hash="0" * 64,
    )
    excerpt = excerpt.model_copy(
        update={
            "receipt_bound_excerpt_hash": source_verifier_receipt_bound_excerpt_hash_v3(
                source_fetch_attempt_ref=attempt_ref,
                evidence_snapshot_ref=evidence_snapshot_ref,
                evidence_content_hash=evidence_hash,
                provider_receipt_payload_hash=provider_receipt_hash,
                receipt_verification_hash=receipt_hash,
                excerpt=excerpt,
            )
        }
    )
    return SourceVerifierEvidenceRefV3(
        source_fetch_attempt_ref=attempt_ref,
        evidence_snapshot_ref=evidence_snapshot_ref,
        evidence_content_hash=evidence_hash,
        provider_binding_ref=snapshot.provider_binding_ref,
        provider_config_hash=_plain_hash(
            snapshot.provider_config_hash,
            field="snapshot.provider_config_hash",
        ),
        source_policy_hash=_plain_hash(
            snapshot.source_policy_hash,
            field="snapshot.source_policy_hash",
        ),
        provider_receipt_ref=(
            "source-fetch-provider-receipt:"
            f"{_plain_hash(snapshot.provider_receipt_payload_hash, field='receipt')[:32]}"
        ),
        provider_receipt_payload_hash=provider_receipt_hash,
        receipt_verification_ref=receipt_ref,
        receipt_verification_hash=receipt_hash,
        receipt_verifier_version=PILOT_RECEIPT_VERIFIER_VERSION_V1,
        receipt_verified_at=verified_at,
        official_excerpt=excerpt,
    )


def fetch_pilot_official_evidence_v1(
    target: PilotOfficialEvidenceTarget,
    *,
    provider: LiveSourceFetchProviderV2,
    queries: Sequence[PilotPredicateEvidenceQueryV1],
    organization_id: str = "organization:operator-real-buyer-pilot",
    verified_at: datetime | None = None,
) -> PilotOfficialEvidenceBundleV1:
    """Fetch once, verify, and construct one status-free semantic index."""

    query_by_predicate = {item.predicate: item for item in queries}
    if len(query_by_predicate) != len(queries):
        raise PilotOfficialEvidenceError(
            "PILOT_PREDICATE_EVIDENCE_QUERY_DUPLICATE",
            "each predicate may have only one selector",
        )
    request = _request_for_target(target, provider=provider)
    snapshot = provider.fetch(request)
    checked_at = (verified_at or datetime.now(UTC)).astimezone(UTC)
    _assert_fetch_boundary(
        target,
        provider=provider,
        request=request,
        snapshot=snapshot,
    )
    if checked_at < snapshot.captured_at:
        raise PilotOfficialEvidenceError(
            "PILOT_RECEIPT_VERIFICATION_TIME_INVALID",
            "receipt cannot be verified before the snapshot was captured",
        )
    receipt_ref, receipt_hash, official_ref, official_hash = _official_and_receipt_verification(
        target, snapshot, verified_at=checked_at
    )
    evidence_snapshot_ref = (
        f"source-evidence-snapshot:{_stable_uuid('snapshot', snapshot.snapshot_hash)}"
    )
    predicate_entries: list[SourceVerifierPredicateEvidenceIndexV3] = []
    has_evidence = False
    for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3:
        query = query_by_predicate.get(predicate)
        evidence = (
            None
            if query is None
            else _evidence_for_query(
                query,
                target=target,
                provider=provider,
                snapshot=snapshot,
                evidence_snapshot_ref=evidence_snapshot_ref,
                receipt_ref=receipt_ref,
                receipt_hash=receipt_hash,
                official_ref=official_ref,
                official_hash=official_hash,
                verified_at=checked_at,
            )
        )
        has_evidence = has_evidence or evidence is not None
        predicate_entries.append(
            SourceVerifierPredicateEvidenceIndexV3(
                predicate=predicate,
                evidence_status=SourceVerifierEvidenceStatusV3.UNKNOWN,
                evidence=(evidence,) if evidence is not None else (),
                reason_codes=(
                    "FETCH_VERIFIED_OFFICIAL_EXCERPT_AVAILABLE"
                    if evidence is not None
                    else "FETCH_VERIFIED_EVIDENCE_UNKNOWN",
                ),
            )
        )
    predicate_evidence = tuple(predicate_entries)
    candidate_uuid = _stable_uuid("candidate", target.candidate_ref)
    search_run_uuid = _stable_uuid("search-run", target.discovery_receipt_hash)
    candidate_ref = f"search-candidate-observation:{candidate_uuid}"
    search_run_ref = f"search-run:{search_run_uuid}"
    evidence_index_ref = (
        "source-verifier-evidence-index:"
        f"{_plain_hash(snapshot.snapshot_hash, field='snapshot.snapshot_hash')[:32]}"
    )
    source_policy_set_ref = f"source-policy-set:{provider.capabilities().source_policy_version}"
    source_policy_set_hash = _plain_hash(
        provider.capabilities().source_policy_hash,
        field="provider.source_policy_hash",
    )
    reason_codes = (
        ("PILOT_FETCH_VERIFIED_OFFICIAL_EVIDENCE_READY",)
        if has_evidence
        else ("NO_MATCHING_OFFICIAL_EXCERPT",)
    )
    evidence_index_hash = source_verifier_evidence_index_hash_v3(
        organization_id=organization_id,
        candidate_observation_ref=candidate_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )
    evidence_index = SourceVerifierEvidenceIndexV3(
        organization_id=organization_id,
        candidate_observation_ref=candidate_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=evidence_index_hash,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )
    citation = PilotSourceVerifierCitationV1(
        source_uri=target.source_uri,
        source_host=target.source_host,
        source_fetch_attempt_ref=snapshot.fetch_attempt_ref,
        evidence_snapshot_ref=evidence_snapshot_ref,
        evidence_content_hash=_plain_hash(snapshot.content_hash, field="snapshot.content_hash"),
        provider_binding_ref=snapshot.provider_binding_ref,
        provider_config_hash=_plain_hash(
            snapshot.provider_config_hash,
            field="snapshot.provider_config_hash",
        ),
        source_policy_hash=_plain_hash(
            snapshot.source_policy_hash,
            field="snapshot.source_policy_hash",
        ),
        provider_receipt_ref=(
            "source-fetch-provider-receipt:"
            f"{_plain_hash(snapshot.provider_receipt_payload_hash, field='receipt')[:32]}"
        ),
        provider_receipt_payload_hash=_plain_hash(
            snapshot.provider_receipt_payload_hash,
            field="snapshot.provider_receipt_payload_hash",
        ),
        source_snapshot_hash=snapshot.snapshot_hash,
        receipt_verification_ref=receipt_ref,
        receipt_verification_hash=receipt_hash,
        receipt_verifier_version=PILOT_RECEIPT_VERIFIER_VERSION_V1,
        receipt_verified_at=checked_at,
        official_source_verification_ref=official_ref,
        official_source_verification_hash=official_hash,
        official_source_verifier_version=PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1,
        discovery_candidate_ref=target.candidate_ref,
        discovery_provider_id=target.discovery_provider_id,
        discovery_provider_version=target.discovery_provider_version,
        discovery_provider_kind=target.discovery_provider_kind,
        discovery_query_hash=target.discovery_query_hash,
        discovery_receipt_ref=target.discovery_receipt_ref,
        discovery_receipt_hash=target.discovery_receipt_hash,
        discovery_result_set_hash=target.discovery_result_set_hash,
        discovery_prompt_hash=target.discovery_prompt_hash,
        discovery_query_plan_ref=target.discovery_query_plan_ref,
        discovery_query_plan_hash=target.discovery_query_plan_hash,
        discovery_query_plan_artifact_ref=target.discovery_query_plan_artifact_ref,
        discovery_query_plan_artifact_hash=(target.discovery_query_plan_artifact_hash),
        discovery_variant_id=target.discovery_variant_id,
        discovery_source_ref=target.discovery_source_ref,
        source_locator_hash=target.source_locator_hash,
        source_document_hash=target.source_document_hash,
    )
    return PilotOfficialEvidenceBundleV1(
        discovery_candidate_ref=target.candidate_ref,
        candidate_name_hint=target.legal_name_hint or target.issuer_name_hint or "",
        candidate_name_hint_kind=(
            "LEGAL_NAME_HINT" if target.legal_name_hint is not None else "ISSUER_NAME_HINT"
        ),
        exact_source_uri=target.source_uri,
        provider_id=snapshot.provider_id,
        provider_version=snapshot.provider_version,
        provider_config_hash=snapshot.provider_config_hash,
        authorization_policy_fingerprint=snapshot.terms_content_hash,
        provider_receipt_payload_hash=snapshot.provider_receipt_payload_hash,
        provider_receipt_hmac=snapshot.provider_receipt_hmac,
        receipt_scope=snapshot.receipt_scope,
        receipt_key_id=snapshot.receipt_key_id,
        receipt_key_version=snapshot.receipt_key_version,
        receipt_key_scope=(
            "PROCESS_EPHEMERAL"
            if snapshot.receipt_key_version == "process-ephemeral-v1"
            else "CONFIGURED_DURABLE"
        ),
        receipt_durable=snapshot.receipt_key_version != "process-ephemeral-v1",
        publisher_identity_verified=snapshot.publisher_identity_verified,
        publisher_signature_verified=snapshot.upstream_signature_verified,
        semantic_extraction_verified=snapshot.semantic_extraction_verified,
        source_snapshot_hash=snapshot.snapshot_hash,
        source_content_hash=snapshot.content_hash,
        captured_at=snapshot.captured_at.isoformat(),
        receipt_verified_at=checked_at.isoformat(),
        response_bytes=snapshot.response_bytes,
        page_count=snapshot.page_count,
        projected_page_count=snapshot.projected_page_count,
        projection_parser_version=snapshot.projection_parser_version,
        projection_truncated=snapshot.projection_truncated,
        evidence_index=evidence_index,
        citations=(citation,) if has_evidence else (),
        sanitized_text=snapshot.sanitized_text,
    )


__all__ = [
    "PILOT_OFFICIAL_ROUTE_VERIFIER_VERSION_V1",
    "PILOT_RECEIPT_VERIFIER_VERSION_V1",
    "PilotOfficialEvidenceBundleV1",
    "PilotOfficialEvidenceError",
    "PilotPredicateEvidenceQueryV1",
    "build_operator_official_evidence_target_v1",
    "build_real_buyer_evidence_queries_v1",
    "fetch_pilot_official_evidence_v1",
]
