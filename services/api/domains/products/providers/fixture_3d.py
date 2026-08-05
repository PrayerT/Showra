import json
import struct

from domains.ai.providers.base import ModelProviderError, ProviderResponseError
from domains.ai.types import ModelResponse, Usage


class Fixture3DTimeout(ModelProviderError):
    code = "fixture_3d_timeout"


class Fixture3DProviderFailure(ModelProviderError):
    code = "fixture_3d_failure"


class Fixture3DOversize(ProviderResponseError):
    code = "fixture_3d_oversize"


def fixture_glb(*, product_id: str, wrong_product: bool = False) -> bytes:
    represented_product_id = "fixture-wrong-product" if wrong_product else product_id
    document = {
        "asset": {"version": "2.0", "generator": "showra-fixture-3d-v1"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "ShowraFixtureProduct", "scale": [1, 1, 1]}],
        "extras": {
            "showra_fixture": True,
            "product_id": represented_product_id,
            "bounds_meters": [0.42, 0.28, 0.18],
            "orientation": "Y_UP_FRONT_NEGATIVE_Z",
        },
    }
    json_chunk = json.dumps(document, separators=(",", ":"), sort_keys=True).encode()
    json_chunk += b" " * ((4 - len(json_chunk) % 4) % 4)
    total_length = 12 + 8 + len(json_chunk)
    return (
        struct.pack("<4sII", b"glTF", 2, total_length)
        + struct.pack("<II", len(json_chunk), 0x4E4F534A)
        + json_chunk
    )


class Fixture3DProvider:
    """A deterministic, local-only 3D provider used for acceptance and demos."""

    @classmethod
    def invoke(cls, request, *, scenario: str = "success") -> tuple[ModelResponse, bytes]:
        product_id = str(request.payload.get("product", {}).get("id") or "unknown")
        task_id = f"fixture3d-{request.trace_id}"
        if scenario == "timeout":
            raise Fixture3DTimeout("Fixture 3D provider timed out", retryable=True)
        if scenario == "failure":
            raise Fixture3DProviderFailure("Fixture 3D provider failed", retryable=False)
        if scenario == "oversize":
            raise Fixture3DOversize("Fixture 3D output exceeds the configured limit")
        wrong_product = scenario == "wrong_product"
        content = (
            b"not-a-valid-glb"
            if scenario == "corrupt"
            else fixture_glb(product_id=product_id, wrong_product=wrong_product)
        )
        parsed = {
            "provider_task_id": task_id,
            "fixture_scenario": scenario,
            "product_match": not wrong_product,
        }
        return (
            ModelResponse(
                raw={"fixture": True, **parsed},
                parsed=parsed,
                schema_valid=True,
                usage=Usage(image_count=len(request.payload.get("media", [])), three_d_job_count=1),
                latency_ms=25,
                provider="fixture_3d",
                model_id="fixture-3d-v1",
                region="local",
            ),
            content,
        )
