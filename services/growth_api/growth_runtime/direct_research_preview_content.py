"""One-request ContentSpecialist for a direct, private research preview.

This is the narrow Pilot happy path used before a candidate has a canonical
qualification/Journey.  The model owns only enum and Claim-ordinal choices;
all visible copy is rebuilt deterministically from one real ProductSnapshot
projection.  Candidate identity remains explicitly UNVERIFIED and the result
grants no interaction, delivery, or send capability.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.settings import ModelSettings

from providers.contracts import PageModule

from .live_page_content_contracts import (
    ApprovedLandingClaimProjectionV1,
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from .llm import is_approved_live_llm_provider, llm_model, llm_provider, real_model_or

Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ContentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
BoundedText = Annotated[str, Field(min_length=1, max_length=500)]

DIRECT_RESEARCH_PREVIEW_CONTENT_AGENT_V1 = (
    "showra_growth_direct_research_preview_content_specialist_v1"
)
DIRECT_RESEARCH_PREVIEW_CONTENT_MODEL_V1 = "showra-direct-research-preview-content-regression-v1"
DIRECT_RESEARCH_PREVIEW_CONTENT_INSTRUCTIONS_V1 = (
    "你是 Showra 的候选企业研究预览 ContentSpecialist。候选企业身份固定为 UNVERIFIED，"
    "账户类型、应用技术适配和排除项固定为 UNKNOWN。你只能选择已批准 Claim 的序号、"
    "DFM_REVIEW 或 EVIDENCE_TRACEABILITY 强调角度、DRAWING_REVIEW，以及 EXPLICIT_BOTH。"
    "不得写正文、事实、URL、联系方式或发布指令，不得称候选为买家、客户或采购方，"
    "不得把 UNKNOWN 升级为事实。你没有工具、渠道、发送或客户交互权限。"
)

_CONTACT_OR_URL = re.compile(
    r"(?:https?://|www\.|\b[^\s@]+@[^\s@]+\.[^\s@]+\b|\+\d[\d\s()-]{7,}\d)",
    re.IGNORECASE,
)


class _StrictDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class DirectResearchPreviewContentInputV1(_StrictDTO):
    """Secret-free projection passed to the one-request ContentSpecialist."""

    schema_version: Literal["showra.growth.direct-research-preview-content.v1"] = (
        "showra.growth.direct-research-preview-content.v1"
    )
    organization_ref: Reference
    candidate_ref: Reference
    candidate_display_name: BoundedText
    candidate_identity_state: Literal["UNVERIFIED"] = "UNVERIFIED"
    source_snapshot_ref: Reference
    source_snapshot_hash: ContentHash
    source_receipt_state: Literal["VERIFIED_FETCH_RECEIPT"] = "VERIFIED_FETCH_RECEIPT"
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    catalog_snapshot_ref: Reference
    product_name: BoundedText
    product_category: BoundedText
    supported_product_inferences: tuple[BoundedText, ...] = Field(
        default=(),
        max_length=8,
    )
    technical_constraint_facts: tuple[BoundedText, ...] = Field(
        min_length=1,
        max_length=8,
    )
    approved_claims: tuple[ApprovedLandingClaimProjectionV1, ...] = Field(
        min_length=1,
        max_length=4,
    )
    unknown_codes: tuple[
        Literal["ACCOUNT_IDENTITY", "ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"],
        ...,
    ] = (
        "ACCOUNT_IDENTITY",
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    )
    allowed_page_emphases: tuple[PageEmphasisV1, ...] = (
        PageEmphasisV1.DFM_REVIEW,
        PageEmphasisV1.EVIDENCE_TRACEABILITY,
    )
    allowed_cta_intents: tuple[LandingCTAIntentV1, ...] = (LandingCTAIntentV1.DRAWING_REVIEW,)
    allowed_unknown_disclosures: tuple[UnknownDisclosureV1, ...] = (
        UnknownDisclosureV1.EXPLICIT_BOTH,
    )
    public_access: Literal[False] = False
    interaction_authorization: Literal["NONE"] = "NONE"
    delivery_authorization: Literal["NONE"] = "NONE"
    provider_send_limit: Literal[0] = 0
    customer_side_effect_limit: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_research_projection(self) -> DirectResearchPreviewContentInputV1:
        if _CONTACT_OR_URL.search(self.candidate_display_name):
            raise ValueError("candidate display name contains contact data or a URL")
        if tuple(item.ordinal for item in self.approved_claims) != tuple(
            range(1, len(self.approved_claims) + 1)
        ):
            raise ValueError("approved Claim ordinals must be contiguous")
        if tuple(sorted(item.claim_ref for item in self.approved_claims)) != tuple(
            item.claim_ref for item in self.approved_claims
        ):
            raise ValueError("approved Claims must use canonical ref order")
        for item in self.approved_claims:
            _uuid_text(item.claim_ref, field_name="claim_ref")
            for evidence_ref in item.evidence_refs:
                _uuid_text(evidence_ref, field_name="evidence_ref")
        if self.unknown_codes != (
            "ACCOUNT_IDENTITY",
            "ACCOUNT_TYPE",
            "APPLICATION_TECHNICAL_FIT",
            "EXCLUSION",
        ):
            raise ValueError("direct research preview must preserve all candidate unknowns")
        return self


class DirectResearchPreviewContentPlanV1(_StrictDTO):
    schema_version: Literal["showra.growth.direct-research-preview-plan.v1"] = (
        "showra.growth.direct-research-preview-plan.v1"
    )
    content_input_hash: ContentHash
    candidate_ref: Reference
    source_snapshot_ref: Reference
    product_snapshot_ref: Reference
    catalog_snapshot_ref: Reference
    selected_claim_refs: tuple[Reference, ...] = Field(min_length=1, max_length=4)
    selected_claim_hashes: tuple[ContentHash, ...] = Field(min_length=1, max_length=4)
    page_emphasis: Literal[PageEmphasisV1.DFM_REVIEW, PageEmphasisV1.EVIDENCE_TRACEABILITY]
    cta_intent: Literal[LandingCTAIntentV1.DRAWING_REVIEW]
    unknown_disclosure: Literal[UnknownDisclosureV1.EXPLICIT_BOTH]
    modules: tuple[PageModule, ...] = Field(min_length=1, max_length=1)
    candidate_identity_state: Literal["UNVERIFIED"] = "UNVERIFIED"
    account_type_state: Literal["UNKNOWN"] = "UNKNOWN"
    application_fit_state: Literal["UNKNOWN"] = "UNKNOWN"
    exclusion_state: Literal["UNKNOWN"] = "UNKNOWN"
    public_access: Literal[False] = False
    interaction_authorization: Literal["NONE"] = "NONE"
    delivery_authorization: Literal["NONE"] = "NONE"
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def aligned_claims(self) -> DirectResearchPreviewContentPlanV1:
        if len(self.selected_claim_refs) != len(self.selected_claim_hashes):
            raise ValueError("selected Claim refs and hashes do not align")
        return self


class DirectResearchPreviewGenerationV1(_StrictDTO):
    plan: DirectResearchPreviewContentPlanV1
    modules: tuple[PageModule, ...] = Field(min_length=1, max_length=1)
    model_provider: Reference
    model_name: Reference
    model_request_count: Literal[1] = 1
    tool_call_count: Literal[0] = 0
    page_provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def modules_match_plan(self) -> DirectResearchPreviewGenerationV1:
        if self.modules != self.plan.modules:
            raise ValueError("top-level modules must match the hydrated plan")
        return self


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _unprefixed_hash(value: object, *, fallback_text: str) -> str:
    normalized = str(value or "").strip().lower().removeprefix("sha256:")
    return normalized or _hash_text(fallback_text)


def _uuid_text(value: object, *, field_name: str) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a UUID") from exc


def _bounded_values(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    values: list[str] = []
    for item in value:
        if isinstance(item, Mapping):
            text = next(
                (str(item[key]).strip() for key in ("text", "value", "name") if item.get(key)),
                "",
            )
        else:
            text = str(item).strip()
        if text and text not in values:
            values.append(text[:500])
    return tuple(values)


def direct_research_preview_input_from_payload_v1(
    payload: Mapping[str, object],
) -> DirectResearchPreviewContentInputV1:
    """Adapt the DB-owned happy-path projection without forwarding source prose.

    ``source_excerpt`` may be present because the caller uses it to bind the source
    hash, but it is deliberately excluded from the model input. Catalog Claim and
    evidence references remain their original UUID strings.
    """

    candidate_name = str(
        payload.get("candidate_display_name") or payload.get("candidate_name") or ""
    ).strip()
    product_name = str(payload.get("product_name") or "").strip()
    source_snapshot_id = _uuid_text(
        payload.get("source_snapshot_ref") or payload.get("source_evidence_snapshot_id"),
        field_name="source_evidence_snapshot_id",
    )
    raw_claims = payload.get("approved_claims")
    if not isinstance(raw_claims, Sequence) or isinstance(raw_claims, (str, bytes)):
        raise ValueError("approved_claims must be a sequence")
    normalized_claims: list[tuple[str, str, tuple[str, ...], str]] = []
    for raw_claim in raw_claims:
        if not isinstance(raw_claim, Mapping):
            raise ValueError("approved_claims must contain mappings")
        claim_id = _uuid_text(
            raw_claim.get("claim_ref") or raw_claim.get("claim_id"),
            field_name="claim_id",
        )
        claim_text = str(raw_claim.get("text") or "").strip()
        raw_evidence = raw_claim.get("evidence_refs") or raw_claim.get("evidence_ids")
        if not isinstance(raw_evidence, Sequence) or isinstance(raw_evidence, (str, bytes)):
            raise ValueError("Claim evidence refs must be a sequence")
        evidence_ids = tuple(_uuid_text(value, field_name="evidence_id") for value in raw_evidence)
        claim_hash = _unprefixed_hash(
            raw_claim.get("claim_content_hash") or raw_claim.get("content_hash"),
            fallback_text=json.dumps(
                {
                    "claim_id": claim_id,
                    "evidence_ids": evidence_ids,
                    "text": claim_text,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
        normalized_claims.append((claim_id, claim_text, evidence_ids, claim_hash))
    normalized_claims.sort(key=lambda item: item[0])
    normalized_claims = normalized_claims[:4]
    claims = tuple(
        ApprovedLandingClaimProjectionV1(
            ordinal=ordinal,
            claim_ref=claim_id,
            claim_content_hash=claim_hash,
            text=claim_text,
            evidence_refs=evidence_ids,
        )
        for ordinal, (claim_id, claim_text, evidence_ids, claim_hash) in enumerate(
            normalized_claims,
            start=1,
        )
    )
    if not claims:
        raise ValueError("at least one approved Claim is required")

    source_excerpt = str(payload.get("source_excerpt") or "")
    product_projection = json.dumps(
        {
            "approved_claims": [item.model_dump(mode="json") for item in claims],
            "product_name": product_name,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    technical_constraints = _bounded_values(
        payload.get("technical_constraint_facts") or payload.get("technical_constraints")
    )
    if not technical_constraints:
        # The Claim is already Catalog-approved and carries the explicit fit boundary.
        technical_constraints = tuple(item.text for item in claims)
    application_scenario = str(payload.get("application_scenario") or "").strip()
    supported_inferences = (application_scenario,) if application_scenario else ()
    organization_ref = str(payload.get("organization_ref") or "organization:research-preview")
    candidate_ref = str(
        payload.get("candidate_ref")
        or payload.get("candidate_id")
        or f"candidate:{_hash_text(candidate_name)[:32]}"
    )
    product_snapshot_ref = str(
        payload.get("product_snapshot_ref")
        or payload.get("product_snapshot_id")
        or f"product:{_hash_text(product_projection)[:32]}"
    )
    catalog_snapshot_ref = str(
        payload.get("catalog_snapshot_ref")
        or payload.get("catalog_snapshot_id")
        or product_snapshot_ref
    )
    return DirectResearchPreviewContentInputV1(
        organization_ref=organization_ref,
        candidate_ref=candidate_ref,
        candidate_display_name=candidate_name,
        source_snapshot_ref=source_snapshot_id,
        source_snapshot_hash=_unprefixed_hash(
            payload.get("source_snapshot_hash"),
            fallback_text=source_excerpt,
        ),
        product_snapshot_ref=product_snapshot_ref,
        product_snapshot_hash=_unprefixed_hash(
            payload.get("product_snapshot_hash"),
            fallback_text=product_projection,
        ),
        catalog_snapshot_ref=catalog_snapshot_ref,
        product_name=product_name,
        product_category=str(payload.get("product_category") or "未分类"),
        supported_product_inferences=supported_inferences,
        technical_constraint_facts=technical_constraints,
        approved_claims=claims,
    )


def _prompt(messages: list[ModelMessage]) -> dict[str, Any]:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    value = json.loads(part.content)
                    if isinstance(value, dict):
                        return value
    raise ValueError("direct research preview input is missing")


def _response(info: AgentInfo, decision: LandingSemanticDecisionV1) -> ModelResponse:
    if len(info.output_tools) != 1:
        raise ValueError("direct research preview requires one output tool")
    tool = info.output_tools[0]
    return ModelResponse(
        parts=[
            ToolCallPart(
                tool.name,
                decision.model_dump(mode="json"),
                tool_call_id=f"direct_research_preview__{tool.name}",
            )
        ]
    )


def _regression_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    content_input = DirectResearchPreviewContentInputV1.model_validate(_prompt(messages))
    return _response(
        info,
        LandingSemanticDecisionV1(
            selected_claim_ordinals=tuple(item.ordinal for item in content_input.approved_claims),
            page_emphasis=content_input.allowed_page_emphases[0],
            cta_intent=content_input.allowed_cta_intents[0],
            unknown_disclosure=content_input.allowed_unknown_disclosures[0],
        ),
    )


direct_research_preview_regression_model_v1 = FunctionModel(
    _regression_model,
    model_name=DIRECT_RESEARCH_PREVIEW_CONTENT_MODEL_V1,
)

direct_research_preview_content_agent_v1 = Agent(
    real_model_or(direct_research_preview_regression_model_v1),
    output_type=LandingSemanticDecisionV1,
    name=DIRECT_RESEARCH_PREVIEW_CONTENT_AGENT_V1,
    instructions=DIRECT_RESEARCH_PREVIEW_CONTENT_INSTRUCTIONS_V1,
    model_settings=ModelSettings(temperature=0.0, max_tokens=256),
    tools=(),
    retries=0,
)


def hydrate_direct_research_preview_content_v1(
    content_input: DirectResearchPreviewContentInputV1,
    decision: LandingSemanticDecisionV1,
) -> DirectResearchPreviewContentPlanV1:
    """Rebuild visible modules without accepting model-authored prose or refs."""

    if (
        decision.page_emphasis not in content_input.allowed_page_emphases
        or decision.cta_intent not in content_input.allowed_cta_intents
        or decision.unknown_disclosure not in content_input.allowed_unknown_disclosures
    ):
        raise ValueError("ContentSpecialist decision escaped the direct-preview allowlist")
    claims_by_ordinal = {item.ordinal: item for item in content_input.approved_claims}
    try:
        selected = tuple(claims_by_ordinal[value] for value in decision.selected_claim_ordinals)
    except KeyError as exc:
        raise ValueError("ContentSpecialist selected an unavailable Claim ordinal") from exc
    heading = (
        f"{content_input.candidate_display_name} · 产品与图纸评审"
        if decision.page_emphasis is PageEmphasisV1.DFM_REVIEW
        else f"{content_input.candidate_display_name} · 产品证据与图纸评审"
    )
    claim_text = " ".join(item.text for item in selected)
    technical_boundary = "；".join(content_input.technical_constraint_facts)
    body = (
        f"候选产品：{content_input.product_name}。{claim_text} "
        f"技术边界：{technical_boundary}。企业主体、账户类型、应用技术适配与排除项"
        "仍为 UNKNOWN；本页仅供内部研究与图纸评审，不构成买家认定、联系或发送授权。"
    )
    evidence_refs = tuple(
        sorted({reference for item in selected for reference in item.evidence_refs})
    )
    return DirectResearchPreviewContentPlanV1(
        content_input_hash=canonical_live_page_content_hash(content_input),
        candidate_ref=content_input.candidate_ref,
        source_snapshot_ref=content_input.source_snapshot_ref,
        product_snapshot_ref=content_input.product_snapshot_ref,
        catalog_snapshot_ref=content_input.catalog_snapshot_ref,
        selected_claim_refs=tuple(item.claim_ref for item in selected),
        selected_claim_hashes=tuple(item.claim_content_hash for item in selected),
        page_emphasis=decision.page_emphasis,
        cta_intent=decision.cta_intent,
        unknown_disclosure=decision.unknown_disclosure,
        modules=(
            PageModule(
                module_key="direct-research-preview",
                heading=heading,
                body=body,
                evidence_refs=evidence_refs,
            ),
        ),
    )


async def generate_direct_research_preview_content_v1(
    content_input: DirectResearchPreviewContentInputV1,
) -> DirectResearchPreviewGenerationV1:
    """Run exactly one approved-model request and return deterministic modules."""

    result = await direct_research_preview_content_agent_v1.run(
        content_input.model_dump_json(),
        usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
    )
    if result.usage.requests != 1 or result.usage.tool_calls != 0:
        raise RuntimeError("DIRECT_RESEARCH_PREVIEW_MODEL_USAGE_INVALID")
    plan = hydrate_direct_research_preview_content_v1(content_input, result.output)
    return DirectResearchPreviewGenerationV1(
        plan=plan,
        modules=plan.modules,
        model_provider=llm_provider(),
        model_name=(
            llm_model()
            if is_approved_live_llm_provider()
            else DIRECT_RESEARCH_PREVIEW_CONTENT_MODEL_V1
        ),
    )


def generate_direct_research_preview_content(
    payload: Mapping[str, object],
) -> DirectResearchPreviewGenerationV1:
    """Synchronous production adapter used by the direct Catalog fast path."""

    provider = llm_provider()
    if not is_approved_live_llm_provider(provider):
        raise RuntimeError("DIRECT_RESEARCH_PREVIEW_REQUIRES_APPROVED_REAL_MODEL_PROVIDER")
    content_input = direct_research_preview_input_from_payload_v1(payload)
    result = direct_research_preview_content_agent_v1.run_sync(
        content_input.model_dump_json(),
        usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
    )
    if result.usage.requests != 1 or result.usage.tool_calls != 0:
        raise RuntimeError("DIRECT_RESEARCH_PREVIEW_MODEL_USAGE_INVALID")
    plan = hydrate_direct_research_preview_content_v1(content_input, result.output)
    return DirectResearchPreviewGenerationV1(
        plan=plan,
        modules=plan.modules,
        model_provider=provider,
        model_name=llm_model(),
    )


__all__ = [
    "DIRECT_RESEARCH_PREVIEW_CONTENT_AGENT_V1",
    "DIRECT_RESEARCH_PREVIEW_CONTENT_INSTRUCTIONS_V1",
    "DirectResearchPreviewContentInputV1",
    "DirectResearchPreviewContentPlanV1",
    "DirectResearchPreviewGenerationV1",
    "direct_research_preview_input_from_payload_v1",
    "direct_research_preview_content_agent_v1",
    "direct_research_preview_regression_model_v1",
    "generate_direct_research_preview_content",
    "generate_direct_research_preview_content_v1",
    "hydrate_direct_research_preview_content_v1",
]
