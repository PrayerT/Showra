import re

from domains.ai.providers import ProviderResponseError, ProviderTransportError
from domains.ai.types import ModelResponse, Usage


class FixtureTranslationProvider:
    """Deterministic translation sandbox with explicit QA and failure fixtures."""

    name = "fixture_translation"
    model_id = "fixture-translation-v1"
    glossary = {
        "工业": "Industrial",
        "无线": "Wireless",
        "鼠标": "Mouse",
        "防水": "Waterproof",
        "不锈钢": "Stainless Steel",
    }

    @classmethod
    def invoke(cls, request):
        behavior = str(request.metadata.get("fixture_behavior", "success"))
        if behavior == "timeout":
            raise ProviderTransportError("Fixture translation timed out", retryable=True)
        if behavior in {"failure", "partial_failure"}:
            raise ProviderResponseError("Fixture translation failed")

        product = request.payload.get("product", {})
        target = str(request.payload.get("target_language", "en"))
        glossary = {**cls.glossary, **request.metadata.get("fixture_glossary", {})}
        protected_terms = [
            str(value)
            for value in (
                request.payload.get("organization_name"),
                product.get("model_number"),
                *(product.get("certifications") or []),
            )
            if value
        ]

        def translate(value):
            text = str(value or "")
            dynamic_terms = re.findall(
                r"\b(?:ISO\s?\d[\w-]*|CE|\d+(?:\.\d+)?\s?(?:mm|cm|m|g|kg|V|W|Hz|A))\b",
                text,
            )
            replacements = {}
            for index, term in enumerate(dict.fromkeys([*protected_terms, *dynamic_terms])):
                placeholder = f"__PROTECTED_{index}__"
                if term in text:
                    text = text.replace(term, placeholder)
                    replacements[placeholder] = term
            if target == "en":
                for source, translated in sorted(
                    glossary.items(), key=lambda item: len(item[0]), reverse=True
                ):
                    text = text.replace(source, translated)
            for placeholder, term in replacements.items():
                text = text.replace(placeholder, term)
            return text

        name = translate(product.get("name"))
        description = translate(product.get("description"))
        points = [translate(item) for item in product.get("selling_points", [])]
        if not points:
            points = [f"{name} - verified fixture translation"]
        if behavior == "low_quality":
            description = ""
            points = []
        parsed = {
            "name": name,
            "description": description,
            "selling_points": points,
            "terminology_sources": {
                "provider": cls.name,
                "glossary_version": "fixture-v1",
                "glossary": glossary,
                "protected_terms": protected_terms,
                "protection_rules": ["brand", "model", "standard", "unit"],
            },
        }
        return ModelResponse(
            raw={"fixture": True, "behavior": behavior},
            parsed=parsed,
            schema_valid=bool(name and description and points),
            usage=Usage(),
            latency_ms=0,
            provider=cls.name,
            model_id=cls.model_id,
            region="local",
        )
