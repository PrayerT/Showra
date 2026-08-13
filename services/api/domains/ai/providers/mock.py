import hashlib
import json

from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, ResolvedModelRoute, Usage


class MockProvider:
    """Deterministic provider used by local development and CI."""

    @property
    def name(self) -> str:
        return "mock"

    async def invoke(self, route: ResolvedModelRoute, request: ModelRequest) -> ModelResponse:
        canonical = json.dumps(request.payload, sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha256(canonical.encode()).hexdigest()[:16]
        if request.logical_task == LogicalTask.FINAL_ASR:
            parsed = {
                "text": request.payload.get("mock_text", "黑色产品，型号 M-1"),
                "language": request.payload.get("language", "zh-CN"),
            }
        elif request.logical_task == LogicalTask.STRUCTURED_EXTRACTION:
            parsed = {
                "product_identity": {"name": None, "model_number": None},
                "attributes": [],
                "conflicts": [],
                "missing_critical_fields": ["name", "model_number"],
                "inferred_marketing_fields": [],
            }
        elif request.logical_task == LogicalTask.BATCH_OBJECT_LOCALIZATION:
            parsed = {
                "objects": [
                    {
                        "object_id": "object-1",
                        "label": "液压泵候选",
                        "box_2d": [80, 180, 280, 460],
                    },
                    {
                        "object_id": "object-2",
                        "label": "液压泵候选",
                        "box_2d": [300, 190, 500, 470],
                    },
                    {
                        "object_id": "object-3",
                        "label": "液压泵候选",
                        "box_2d": [520, 200, 700, 460],
                    },
                    {
                        "object_id": "object-4",
                        "label": "阀体候选",
                        "box_2d": [690, 40, 960, 430],
                    },
                    {
                        "object_id": "object-5",
                        "label": "电机候选",
                        "box_2d": [700, 560, 960, 960],
                    },
                ],
                "warnings": [],
            }
        elif request.logical_task == LogicalTask.BATCH_EXACT_GROUPING:
            parsed = {
                "objects": [
                    {
                        "object_id": object_id,
                        "exact_group_key": "same-pump" if index < 3 else object_id,
                        "exact_match_confidence": 0.995 if index < 3 else 1,
                        "evidence_quality": "GOOD",
                        "product_type": ("hydraulic pump" if index < 3 else "distinct product"),
                        "outline_signature": (
                            "round body twin port" if index < 3 else f"outline {object_id}"
                        ),
                        "size_signature": (
                            "same relative size" if index < 3 else f"size {object_id}"
                        ),
                        "interface_signature": (
                            "two matching ports" if index < 3 else f"interface {object_id}"
                        ),
                        "marking_signature": (
                            "none-visible" if index < 3 else f"marking {object_id}"
                        ),
                        "variant_signature": (
                            "black matching variant" if index < 3 else f"variant {object_id}"
                        ),
                        "exact_match_checks": {
                            "same_product_type": True,
                            "same_outline": True,
                            "same_size": True,
                            "same_interface": True,
                            "same_marking": True,
                            "same_variant": True,
                            "no_visible_conflict": True,
                            "sufficient_evidence": True,
                        },
                        "conflicts": [],
                    }
                    for index, object_id in enumerate(
                        ["object-1", "object-2", "object-3", "object-4", "object-5"]
                    )
                ],
                "warnings": [],
            }
        elif request.logical_task == LogicalTask.ATTRIBUTE_RESOLUTION:
            candidate = request.payload.get("candidate", {})
            existing = request.payload.get("existing_attributes", [])
            parsed = {
                "decision": "MATCH_EXISTING" if existing else "PRODUCT_LOCAL_ONLY",
                "attribute_definition_id": (str(existing[0].get("id")) if existing else None),
                "proposed_definition": None,
                "category_applicability": None,
                "canonical_value": candidate.get("raw_value"),
                "canonical_unit": candidate.get("unit"),
                "confidence": 1,
            }
        elif request.logical_task == LogicalTask.ATTRIBUTE_BACKFILL:
            parsed = {
                "results": [
                    {
                        "attribute_definition_id": str(item["id"]),
                        "status": "MISSING",
                        "value": None,
                        "unit": item.get("canonical_unit") or None,
                        "confidence": 0,
                        "evidence_refs": [],
                    }
                    for item in request.payload.get("target_attributes", [])
                ]
            }
        elif request.logical_task == LogicalTask.CATEGORY_CLASSIFICATION:
            categories = request.payload.get("allowed_categories", [])
            parsed = {
                "category_id": str(categories[0]["id"]) if categories else None,
                "confidence": 1 if len(categories) == 1 else 0,
                "signals": [],
            }
        elif request.logical_task == LogicalTask.PROMOTION_PROFILE_DRAFT:
            evidence_ids = [
                str(item)
                for item in request.payload.get("allowed_evidence_ids", [])
                if isinstance(item, str) and item
            ]
            facts = request.payload.get("facts", [])
            first_fact = facts[0] if isinstance(facts, list) and facts else {}
            first_evidence = evidence_ids[:1]
            product_name = str(first_fact.get("value") or "该产品").strip() or "该产品"
            parsed = {
                "schema_version": "promotion-profile-draft.v1",
                "applications": (
                    [
                        {
                            "application_key": "application-validation",
                            "title": "应用场景待确认",
                            "hypothesis": f"{product_name}可能适用于与其已记录特征相符的工业场景。",
                            "evidence_refs": first_evidence,
                            "epistemic_status": "HYPOTHESIS",
                        }
                    ]
                    if first_evidence
                    else []
                ),
                "technical_constraints": [],
                "claim_candidates": (
                    [
                        {
                            "claim_key": "product-identity",
                            "claim_type": "PRODUCT_FACT",
                            "language": "zh-CN",
                            "draft_text": f"可进一步确认并对外说明的产品：{product_name}",
                            "evidence_refs": first_evidence,
                            "status": "DRAFT",
                            "epistemic_status": "HYPOTHESIS",
                        }
                    ]
                    if first_evidence
                    else []
                ),
                "capacity": {"status": "UNKNOWN", "evidence_refs": []},
                "certification": {"status": "NO_CLAIM", "evidence_refs": []},
                "cta_candidates": (
                    [
                        {
                            "cta_key": "request-technical-confirmation",
                            "cta_type": "TECHNICAL_CONFIRMATION",
                            "label": "申请技术确认",
                            "hypothesis": "建议由客户提交具体工况后再确认适配性。",
                            "evidence_refs": first_evidence,
                            "epistemic_status": "HYPOTHESIS",
                        }
                    ]
                    if first_evidence
                    else []
                ),
                "confirmation_questions": [
                    {
                        "question_key": "confirm-applications",
                        "topic": "APPLICATION",
                        "question": "该产品已实际验证过哪些应用场景？",
                        "evidence_refs": first_evidence,
                    },
                    {
                        "question_key": "confirm-capacity",
                        "topic": "CAPACITY",
                        "question": "当前可对外承诺的月产能和产能有效期是什么？",
                        "evidence_refs": [],
                    },
                    {
                        "question_key": "confirm-certification",
                        "topic": "CERTIFICATION",
                        "question": "哪些认证可以提供有效证书并允许对外宣传？",
                        "evidence_refs": [],
                    },
                ],
            }
        elif request.logical_task == LogicalTask.SCENE_PLANNING:
            parsed = {
                "concept_title": "Contextual product hero",
                "environment": "A realistic workspace appropriate for the product",
                "visual_story": "The product is ready for focused professional use",
                "camera": "Informative three-quarter hero view",
                "composition": "Product occupies 60 percent with layered environmental depth",
                "lighting": "Soft directional key, natural fill, restrained practical accent",
                "palette": ["charcoal", "natural wood", "muted brand accent"],
                "props": ["category-relevant work surface", "one secondary tool"],
                "must_show": ["silhouette", "primary controls", "brand mark"],
                "avoid": ["empty studio sweep", "duplicate product", "visual clutter"],
                "render_prompt": (
                    "Create a context-specific commercial product photograph in a realistic "
                    "workspace with layered depth, restrained props, and professional lighting. "
                    "Keep the single supplied product centered, complete, unobstructed, and true "
                    "to its reference image. Use an informative three-quarter camera view, soft "
                    "directional light, natural fill, and a clean work surface. Do not add "
                    "duplicate products, unsupported accessories, specifications, logos, or "
                    "compatibility claims."
                ),
            }
        elif request.logical_task == LogicalTask.COPY_GENERATION:
            product = request.payload.get("product", {})
            target = request.payload.get("target_language", "en")
            parsed = {
                "name": f"[{target}] {product.get('name') or 'Product'}",
                "description": f"[{target}] {product.get('description') or ''}".strip(),
                "selling_points": [
                    f"[{target}] {item}" for item in product.get("selling_points", [])[:5]
                ],
            }
        else:
            parsed = {
                "mock": True,
                "logical_task": request.logical_task,
                "quality_mode": request.quality_mode,
                "input_digest": digest,
            }
        return ModelResponse(
            raw={"output": parsed, "input_digest": digest},
            parsed=parsed,
            schema_valid=True,
            usage=Usage(),
            latency_ms=0,
            provider=self.name,
            model_id=f"mock/{request.logical_task}",
            region=route.region,
        )
