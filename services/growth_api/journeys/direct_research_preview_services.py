"""Small, explicit research-candidate to Catalog private-preview fast path.

This is intentionally not a Journey admission path.  It reads one exact LIVE
research candidate and one exact ProductSnapshot, asks the dedicated content
generator for page modules, then uses the existing Catalog page provider's
create -> publish -> validate contract.  It never creates a message or invokes
a channel provider.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol
from urllib.parse import urljoin
from uuid import UUID

from django.conf import settings

from market_research.models import LiveShadowStudy, SearchCandidateObservation
from portfolio.models import ProductSnapshot
from providers.catalog_showra_page import (
    CATALOG_GROWTH_PAGE_TEMPLATE,
    catalog_showra_page_provider_from_settings,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import (
    PageCreateRequest,
    PageCtaIntent,
    PageModule,
    PageStatus,
    ShowraPageProvider,
)


class DirectResearchPreviewError(ValueError):
    pass


class GeneratedResearchPreviewContent(Protocol):
    modules: tuple[PageModule, ...]
    model_provider: str
    model_name: str
    model_request_count: int


ContentGenerator = Callable[[Mapping[str, object]], GeneratedResearchPreviewContent]


@dataclass(frozen=True, slots=True)
class DirectResearchPreviewResult:
    organization_id: UUID
    study_id: UUID
    search_run_id: UUID
    candidate_id: UUID
    source_evidence_snapshot_id: UUID
    growth_product_snapshot_id: UUID
    catalog_product_snapshot_id: UUID
    page_version_id: str
    controlled_preview_ref: str
    preview_url: str
    content_hash: str
    status: str
    model_provider: str
    model_name: str
    model_request_count: int
    page_provider_call_count: int
    message_count: int = 0
    delivery_attempt_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


def _uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise DirectResearchPreviewError(f"{field_name} must be a UUID") from exc


def _approved_claims(product: ProductSnapshot) -> tuple[dict[str, object], ...]:
    product_evidence_ids = {
        str(item.get("evidence_id"))
        for item in product.evidence_refs
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    claims: list[dict[str, object]] = []
    for item in product.approved_claims:
        if not isinstance(item, Mapping) or item.get("approval_scope") != "OUTBOUND":
            continue
        claim_id = str(item.get("claim_id") or "").strip()
        text = str(item.get("text") or "").strip()
        evidence_ids = tuple(str(value) for value in item.get("evidence_ids") or ())
        if claim_id and text and evidence_ids and set(evidence_ids).issubset(product_evidence_ids):
            claims.append(
                {
                    "claim_id": claim_id,
                    "text": text,
                    "evidence_ids": evidence_ids,
                }
            )
    claims.sort(key=lambda item: str(item["claim_id"]))
    if not claims:
        raise DirectResearchPreviewError("ProductSnapshot has no evidence-backed OUTBOUND Claim")
    return tuple(claims[:32])


def _source_excerpt(
    content: str,
    *,
    keywords: tuple[str, ...],
    max_chars: int = 6_000,
) -> str:
    normalized = re.sub(r"[ \t]+", " ", content).strip()
    if not normalized:
        raise DirectResearchPreviewError("candidate source evidence has no readable text")
    windows: list[str] = []
    seen: set[tuple[int, int]] = set()
    folded = normalized.casefold()
    for keyword in keywords:
        needle = keyword.strip().casefold()
        if not needle:
            continue
        start = 0
        while len("\n".join(windows)) < max_chars:
            position = folded.find(needle, start)
            if position < 0:
                break
            left = max(0, position - 360)
            right = min(len(normalized), position + len(needle) + 720)
            key = (left, right)
            if key not in seen:
                seen.add(key)
                windows.append(normalized[left:right].strip())
            start = position + len(needle)
            if len(windows) >= 8:
                break
    excerpt = "\n…\n".join(windows) if windows else normalized[:max_chars]
    return excerpt[:max_chars]


def _default_content_generator(
    payload: Mapping[str, object],
) -> GeneratedResearchPreviewContent:
    from growth_runtime.direct_research_preview_content import (
        generate_direct_research_preview_content,
    )

    return generate_direct_research_preview_content(payload)


def _preview_url(ref: str) -> str:
    origin = str(settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN).rstrip("/") + "/"
    return urljoin(origin, ref.lstrip("/"))


def create_direct_research_preview(
    *,
    organization_id: UUID | str,
    study_id: UUID | str,
    candidate_id: UUID | str,
    product_snapshot_id: UUID | str,
    content_generator: ContentGenerator | None = None,
    page_provider: ShowraPageProvider | None = None,
) -> DirectResearchPreviewResult:
    """Create one real Catalog private page from exact research refs."""

    organization_uuid = _uuid(organization_id, field_name="organization_id")
    study_uuid = _uuid(study_id, field_name="study_id")
    candidate_uuid = _uuid(candidate_id, field_name="candidate_id")
    product_uuid = _uuid(product_snapshot_id, field_name="product_snapshot_id")

    try:
        study = LiveShadowStudy.objects.get(
            id=study_uuid,
            organization_id=organization_uuid,
        )
        candidate = SearchCandidateObservation.objects.select_related("search_run__study").get(
            id=candidate_uuid, organization_id=organization_uuid
        )
        product = ProductSnapshot.objects.select_related(
            "portfolio_snapshot__catalog_organization_link"
        ).get(id=product_uuid, organization_id=organization_uuid)
    except (
        LiveShadowStudy.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        ProductSnapshot.DoesNotExist,
    ) as exc:
        raise DirectResearchPreviewError(
            "one or more exact research-preview refs do not exist in this organization"
        ) from exc

    if (
        candidate.search_run.study_id != study.id
        or study.product_snapshot_id != product.id
        or study.execution_mode != "LIVE"
        or candidate.execution_mode != "LIVE"
        or product.execution_mode != "LIVE"
        or study.simulation
        or candidate.simulation
        or product.simulation
    ):
        raise DirectResearchPreviewError(
            "candidate, Study, and ProductSnapshot do not share one LIVE lineage"
        )
    evidence = candidate.source_evidence_snapshots.order_by("-captured_at", "-id").first()
    if evidence is None:
        raise DirectResearchPreviewError("candidate has no fetched source evidence snapshot")
    candidate_name = candidate.legal_name_hint.strip()
    if not candidate_name:
        raise DirectResearchPreviewError("candidate has no company name")

    claims = _approved_claims(product)
    scope = study.research_scope_document if isinstance(study.research_scope_document, dict) else {}
    keyword_values = (
        candidate_name,
        product.product_name,
        *(str(value) for value in scope.get("product_terms", []) if value),
        *(str(value) for value in scope.get("application_terms", []) if value),
        "内外转子",
        "油泵",
        "粉末冶金",
    )
    payload: dict[str, object] = {
        "organization_ref": str(organization_uuid),
        "study_ref": str(study.id),
        "search_run_ref": str(candidate.search_run_id),
        "candidate_ref": str(candidate.id),
        "candidate_id": str(candidate.id),
        "candidate_name": candidate_name,
        "candidate_jurisdiction_hint": candidate.jurisdiction_hint or "UNKNOWN",
        "candidate_notice_title": candidate.notice_title,
        "source_snapshot_ref": str(evidence.id),
        "source_snapshot_hash": evidence.source_document_hash,
        "source_evidence_snapshot_id": str(evidence.id),
        "source_excerpt": _source_excerpt(
            evidence.sanitized_content,
            keywords=keyword_values,
        ),
        "product_snapshot_ref": str(product.id),
        "product_snapshot_id": str(product.id),
        "product_snapshot_hash": product.content_hash,
        "catalog_snapshot_ref": str(product.catalog_snapshot_id),
        "catalog_snapshot_id": str(product.catalog_snapshot_id),
        "product_name": product.product_name,
        "product_category": product.category or "",
        "approved_claims": claims,
        "technical_constraint_facts": product.technical_constraints,
        "technical_constraints": product.technical_constraints,
        "application_scenario": str(scope.get("application_scenario") or "待验证应用"),
        "target_account_type_hypothesis": str(scope.get("target_account_type") or "UNKNOWN"),
        "page_purpose": "INTERNAL_RESEARCH_PREVIEW",
    }
    generated = (content_generator or _default_content_generator)(payload)
    if generated.model_request_count != 1 or not generated.modules:
        raise DirectResearchPreviewError(
            "direct research preview requires exactly one real model request and modules"
        )

    digest = hashlib.sha256(
        (
            f"direct-research-preview-v1:{organization_uuid}:{study.id}:"
            f"{candidate.id}:{product.id}:{evidence.id}"
        ).encode()
    ).hexdigest()
    claim_refs = tuple(str(item["claim_id"]) for item in claims)
    request = PageCreateRequest(
        execution_mode=ProviderExecutionMode.LIVE,
        scenario_id=None,
        organization_id=str(organization_uuid),
        journey_id=f"research-preview:{candidate.id}",
        campaign_id=f"research-preview:{study.id}",
        # Catalog owns this UUID; the Growth ProductSnapshot PK is not accepted.
        product_snapshot_id=str(product.catalog_snapshot_id),
        template_version=CATALOG_GROWTH_PAGE_TEMPLATE,
        approved_claim_refs=claim_refs,
        modules=generated.modules,
        logical_operation_id=f"research-preview:{digest[:40]}",
        action_version=1,
        idempotency_key=f"research-preview:{digest[:40]}",
        recipient_name=candidate_name,
        recipient_label="",
        language="zh-CN",
        cta_intent=PageCtaIntent.DRAWING_REVIEW,
        expires_at=evidence.captured_at + timedelta(days=7),
    )

    catalog_organization_id = str(
        product.portfolio_snapshot.catalog_organization_link.catalog_organization_id
    )
    owns_provider = page_provider is None
    provider = page_provider or catalog_showra_page_provider_from_settings(
        catalog_organization_id=catalog_organization_id,
        execution_mode=ProviderExecutionMode.LIVE,
    )
    try:
        created = provider.create(request)
        published = provider.publish(created.page_version_id)
        validated = provider.validate(created.page_version_id)
    finally:
        if owns_provider and hasattr(provider, "close"):
            provider.close()  # type: ignore[attr-defined]
    if (
        created.status is not PageStatus.GENERATED
        or published.status is not PageStatus.VALIDATING
        or validated.status is not PageStatus.READY
        or not validated.reachable
    ):
        raise DirectResearchPreviewError("Catalog private preview did not become READY")

    return DirectResearchPreviewResult(
        organization_id=organization_uuid,
        study_id=study.id,
        search_run_id=candidate.search_run_id,
        candidate_id=candidate.id,
        source_evidence_snapshot_id=evidence.id,
        growth_product_snapshot_id=product.id,
        catalog_product_snapshot_id=product.catalog_snapshot_id,
        page_version_id=created.page_version_id,
        controlled_preview_ref=created.controlled_preview_ref,
        preview_url=_preview_url(created.controlled_preview_ref),
        content_hash=validated.content_hash,
        status=validated.status.value,
        model_provider=generated.model_provider,
        model_name=generated.model_name,
        model_request_count=generated.model_request_count,
        page_provider_call_count=3,
    )


__all__ = [
    "DirectResearchPreviewError",
    "DirectResearchPreviewResult",
    "create_direct_research_preview",
]
