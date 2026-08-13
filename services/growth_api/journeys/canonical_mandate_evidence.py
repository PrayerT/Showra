"""Exact admission for the current Growth Mandate control-plane evidence.

Enterprise facts used by LIVE Journey/page gates still require public-corporate
or authorized-commercial evidence.  The standard REGION, ACCOUNT_TYPE and
EXCLUSION gates additionally cite the Mandate that defines their allowed
scope.  That one internal control-plane row is admissible only when every
field can be rebuilt from the currently locked Mandate.
"""

from __future__ import annotations

from typing import Any, Protocol

from providers.contracts import canonical_sha256


class _MandateLike(Protocol):
    id: Any
    version: int
    allowed_account_types: list[Any]
    allowed_regions: list[Any]
    blocked_industries: list[Any]
    blocked_regions: list[Any]
    updated_at: Any
    expires_at: Any


class _EvidenceLike(Protocol):
    evidence_ref: str
    scope: str
    source_type: str
    source_tier: str
    provider_name: str
    provider_version: str
    source_url: str
    canonical_url: str
    external_source_id: str
    fetched_at: Any
    published_at: Any
    observed_at: Any
    content_hash: str
    locator: str
    excerpt: str
    legal_basis: str
    license_ref: str
    retention_policy: str
    language: str
    country: str
    subject_entity_ref: str
    predicate: str
    object_value: Any
    epistemic_type: str
    confidence: Any
    valid_until: Any
    contradiction_refs: Any
    extraction_model_version: str
    extraction_prompt_version: str


def canonical_mandate_scope_document_v1(mandate: _MandateLike) -> dict[str, object]:
    """Rebuild the only Mandate document accepted by account/page gates."""

    return {
        "allowed_account_types": mandate.allowed_account_types,
        "allowed_regions": mandate.allowed_regions,
        "blocked_industries": mandate.blocked_industries,
        "blocked_regions": mandate.blocked_regions,
        "mandate_id": str(mandate.id),
        "mandate_version": mandate.version,
    }


def is_exact_current_mandate_scope_evidence_v1(
    evidence: _EvidenceLike,
    mandate: _MandateLike,
) -> bool:
    """Return true only for the exact current-Mandate authority row.

    This is deliberately narrower than admitting ``INTERNAL_CONTROL_PLANE``
    as a general legal basis.  A forged, stale, cross-version or repurposed
    control-plane row remains unauthorized.
    """

    mandate_id = str(mandate.id)
    document = canonical_mandate_scope_document_v1(mandate)
    authority_url = f"https://growth.showra.internal/mandates/{mandate_id}"
    try:
        confidence = float(evidence.confidence)
        object_hash = canonical_sha256(evidence.object_value)
    except (TypeError, ValueError):
        return False
    expected_hash = canonical_sha256(document)
    return (
        evidence.evidence_ref == f"growth-mandate:{mandate_id}:v{mandate.version}"
        and str(evidence.scope) == "DIRECT_CHAIN"
        and evidence.source_type == "GROWTH_MANDATE"
        and evidence.source_tier == "CONTROL_PLANE"
        and evidence.provider_name == "showra-growth-control-plane"
        and evidence.provider_version == "growth-mandate-v1"
        and evidence.source_url == authority_url
        and evidence.canonical_url == authority_url
        and evidence.external_source_id == mandate_id
        and evidence.fetched_at == mandate.updated_at
        and evidence.published_at is None
        and evidence.observed_at == mandate.updated_at
        and evidence.content_hash == expected_hash
        and evidence.locator == f"mandate:{mandate_id}:v{mandate.version}"
        and evidence.excerpt == ""
        and evidence.legal_basis == "INTERNAL_CONTROL_PLANE"
        and evidence.license_ref == ""
        and evidence.retention_policy == "MANDATE_LIFETIME"
        and evidence.language == ""
        and evidence.country == ""
        and evidence.subject_entity_ref == f"growth-mandate:{mandate_id}"
        and evidence.predicate == "mandate_account_scope"
        and evidence.object_value == document
        and object_hash == expected_hash
        and str(evidence.epistemic_type) == "VERIFIED_FACT"
        and confidence == 1.0
        and evidence.valid_until == mandate.expires_at
        and evidence.contradiction_refs == []
        and evidence.extraction_model_version == ""
        and evidence.extraction_prompt_version == ""
    )


__all__ = [
    "canonical_mandate_scope_document_v1",
    "is_exact_current_mandate_scope_evidence_v1",
]
