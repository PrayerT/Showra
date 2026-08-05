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
