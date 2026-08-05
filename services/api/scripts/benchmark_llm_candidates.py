#!/usr/bin/env python3
"""Benchmark Showra model-routing candidates against real capture tasks.

The script compares DashScope and Ollama models with the same prompts, payloads,
and JSON Schemas. It never writes to the application database.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import statistics
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[3]
SCHEMA_DIR = ROOT / "packages" / "model_schemas"
PROMPT_DIR = ROOT / "services" / "api" / "domains" / "ai" / "prompts"
RESULT_DIR = ROOT / "services" / "api" / "benchmark_results"

CATEGORY_IDS = {
    "mouse": "11111111-1111-4111-8111-111111111111",
    "keyboard": "22222222-2222-4222-8222-222222222222",
    "scissors": "33333333-3333-4333-8333-333333333333",
    "lighting": "44444444-4444-4444-8444-444444444444",
    "cookware": "55555555-5555-4555-8555-555555555555",
}
ATTRIBUTE_IDS = {
    "power": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    "color": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "size": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
}
SUBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "product_type", "brand", "model_number", "confidence"],
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 160},
        "product_type": {"type": "string", "minLength": 1, "maxLength": 80},
        "brand": {"type": ["string", "null"], "maxLength": 80},
        "model_number": {"type": ["string", "null"], "maxLength": 120},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
}
CAPTURE_ROOT = "services/api/media/private/org/e03ffa87-29a3-4b7e-afca-fd20662a184b/capture"


@dataclass(frozen=True)
class Candidate:
    name: str
    provider: str
    model: str
    modality: str
    input_price_per_million: float = 0
    output_price_per_million: float = 0


CANDIDATES = (
    Candidate("dashscope-text-flash", "dashscope", "qwen3.7-flash", "text", 0.2, 0.8),
    Candidate("dashscope-text-plus", "dashscope", "qwen3.7-plus", "text", 2.0, 8.0),
    Candidate("ollama-text-4b", "ollama", "qwen3:4b", "text"),
    Candidate("ollama-text-8b", "ollama", "qwen3:8b", "text"),
    Candidate("ollama-text-30b", "ollama", "qwen3:30b", "text"),
    Candidate("dashscope-vl-flash", "dashscope", "qwen3-vl-flash", "vision", 0.15, 1.5),
    Candidate("dashscope-vl-plus", "dashscope", "qwen3-vl-plus", "vision", 1.0, 10.0),
    Candidate("ollama-vl-4b", "ollama", "qwen3-vl:4b", "vision"),
    Candidate("ollama-vl-8b", "ollama", "qwen3-vl:8b", "vision"),
)


VISION_CASES = (
    {
        "id": "mouse-clutter",
        "path": f"{CAPTURE_ROOT}/7566c9e4-6bed-4813-8120-d167fba1a7f2/original/"
        "41c2c9bd-52f1-4e7c-85f1-ae0cf7902cb2.jpg",
        "expected_names": ("鼠标",),
    },
    {
        "id": "keyboard-clutter",
        "path": f"{CAPTURE_ROOT}/5dac7f83-94c8-490a-9fbb-771138af5f28/original/"
        "267e507c-eecd-4d27-afa4-b3fe1027f9b3.jpg",
        "expected_names": ("键盘",),
    },
    {
        "id": "scissors-with-pot",
        "path": f"{CAPTURE_ROOT}/baf7cef1-99aa-462b-b0f1-3c6db6baaea4/original/"
        "7bab78ff-9fc6-4b83-af50-aa3769f1309a.jpg",
        "expected_names": ("剪刀",),
    },
    {
        "id": "scissors-close",
        "path": f"{CAPTURE_ROOT}/baafb37f-e662-4966-b3d0-3774b5150b58/original/"
        "dc6138df-3d8a-45fd-8cbd-336604bbfd3c.jpg",
        "expected_names": ("剪刀",),
    },
    {
        "id": "monitor-crosshair",
        "path": f"{CAPTURE_ROOT}/535b7971-ce5a-4612-8fbe-f1da976d634a/original/"
        "1b92231f-9335-43e9-9016-1ced7fb07325.jpg",
        "expected_names": ("显示器", "屏幕", "监视器"),
    },
)


def allowed_categories() -> list[dict[str, str]]:
    return [
        {"id": CATEGORY_IDS["mouse"], "key": "mouse", "path": "电脑外设/鼠标"},
        {"id": CATEGORY_IDS["keyboard"], "key": "keyboard", "path": "电脑外设/键盘"},
        {"id": CATEGORY_IDS["scissors"], "key": "scissors", "path": "工具/剪刀"},
        {"id": CATEGORY_IDS["lighting"], "key": "lighting", "path": "照明/灯具"},
        {"id": CATEGORY_IDS["cookware"], "key": "cookware", "path": "厨房/锅具"},
    ]


CATEGORY_CASES = (
    ("razer-mouse", "雷蛇巴塞利斯蛇 V3 专业版无线游戏鼠标", CATEGORY_IDS["mouse"]),
    ("mechanical-keyboard", "87键 RGB 背光机械键盘，青轴", CATEGORY_IDS["keyboard"]),
    ("tailor-scissors", "黑黄手柄裁缝剪刀，不锈钢刀刃", CATEGORY_IDS["scissors"]),
    ("solar-street-light", "120W 一体式太阳能道路灯，IP66", CATEGORY_IDS["lighting"]),
    ("stock-pot", "304 不锈钢双耳汤锅，直径 28cm", CATEGORY_IDS["cookware"]),
    ("ambiguous-pro", "Pro 3000，新款，性能更强", None),
    ("noise", "拍完了，下一张，快点入库", None),
    ("mouse-with-marketing", "电竞神器，黑色，有左右键和滚轮", CATEGORY_IDS["mouse"]),
)


def existing_attributes() -> list[dict[str, Any]]:
    return [
        {
            "id": ATTRIBUTE_IDS["power"],
            "key": "rated_power",
            "display_name": "额定功率",
            "data_type": "NUMBER",
            "unit": "W",
            "aliases": ["功率", "瓦数", "wattage"],
        },
        {
            "id": ATTRIBUTE_IDS["color"],
            "key": "color",
            "display_name": "颜色",
            "data_type": "ENUM",
            "unit": None,
            "aliases": ["色号", "外观颜色", "colour"],
        },
        {
            "id": ATTRIBUTE_IDS["size"],
            "key": "size",
            "display_name": "尺码",
            "data_type": "ENUM",
            "unit": None,
            "aliases": ["大小", "规格", "尺寸码"],
        },
    ]


ATTRIBUTE_CASES = (
    (
        "power-alias",
        {
            "raw_name": "功率",
            "raw_key": "power",
            "raw_value": "120瓦",
            "unit": None,
            "suggested_scope": "PRODUCT",
        },
        "MATCH_EXISTING",
        ATTRIBUTE_IDS["power"],
    ),
    (
        "color-alias",
        {
            "raw_name": "外观颜色",
            "raw_key": "product_color",
            "raw_value": "哑光黑",
            "unit": None,
            "suggested_scope": "PRODUCT",
        },
        "MATCH_EXISTING",
        ATTRIBUTE_IDS["color"],
    ),
    (
        "size-variant",
        {
            "raw_name": "大小",
            "raw_key": "size_code",
            "raw_value": "42",
            "unit": None,
            "suggested_scope": "VARIANT",
        },
        "MATCH_EXISTING",
        ATTRIBUTE_IDS["size"],
    ),
    (
        "keyboard-switch",
        {
            "raw_name": "轴体",
            "raw_key": "switch_type",
            "raw_value": "青轴",
            "unit": None,
            "suggested_scope": "VARIANT",
        },
        "CREATE_VARIANT_ATTRIBUTE",
        None,
    ),
    (
        "ip-rating",
        {
            "raw_name": "防护等级",
            "raw_key": "ip_rating",
            "raw_value": "IP66",
            "unit": None,
            "suggested_scope": "PRODUCT",
        },
        "CREATE_CATEGORY_ATTRIBUTE",
        None,
    ),
    (
        "damaged-package",
        {
            "raw_name": "备注",
            "raw_key": "note",
            "raw_value": "包装右下角有破损",
            "unit": None,
            "suggested_scope": "PRODUCT",
        },
        "PRODUCT_LOCAL_ONLY",
        None,
    ),
    (
        "operator-noise",
        {
            "raw_name": "语音内容",
            "raw_key": "speech",
            "raw_value": "拍完了下一张",
            "unit": None,
            "suggested_scope": "PRODUCT",
        },
        "IGNORE",
        None,
    ),
    (
        "marketing-noise",
        {
            "raw_name": "卖点",
            "raw_key": "marketing",
            "raw_value": "行业领先，爆款必备",
            "unit": None,
            "suggested_scope": "PRODUCT",
        },
        "IGNORE",
        None,
    ),
)


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_prompt(relative: str) -> str:
    return (PROMPT_DIR / relative).read_text(encoding="utf-8")


def data_url(path: Path) -> str:
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def image_base64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def dashscope_url() -> str:
    region = os.environ.get("DASHSCOPE_REGION", "cn-beijing")
    workspace = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
    if workspace:
        return f"https://{workspace}.{region}.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
    if region == "cn-beijing":
        return "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    if region == "ap-southeast-1":
        return "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"
    raise RuntimeError(f"Unsupported DashScope region: {region}")


def invoke_dashscope(
    client: httpx.Client,
    candidate: Candidate,
    messages: list[dict[str, Any]],
) -> dict[str, Any]:
    key = os.environ.get("DASHSCOPE_API_KEY", "")
    if not key:
        raise RuntimeError("DASHSCOPE_API_KEY is not configured")
    started = time.perf_counter()
    response = client.post(
        dashscope_url(),
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": candidate.model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "enable_thinking": False,
            "temperature": 0,
            "max_tokens": 2048,
        },
    )
    latency = time.perf_counter() - started
    response.raise_for_status()
    raw = response.json()
    usage = raw.get("usage") or {}
    content = raw["choices"][0]["message"]["content"]
    input_tokens = int(usage.get("prompt_tokens") or 0)
    output_tokens = int(usage.get("completion_tokens") or 0)
    return {
        "content": content,
        "latency_seconds": latency,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_cny": (
            input_tokens * candidate.input_price_per_million
            + output_tokens * candidate.output_price_per_million
        )
        / 1_000_000,
    }


def invoke_ollama(
    client: httpx.Client,
    candidate: Candidate,
    messages: list[dict[str, Any]],
    schema: dict[str, Any],
) -> dict[str, Any]:
    started = time.perf_counter()
    response = client.post(
        "http://127.0.0.1:11434/api/chat",
        json={
            "model": candidate.model,
            "messages": messages,
            "format": schema,
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "num_ctx": 8192},
            "keep_alive": "10m",
        },
    )
    latency = time.perf_counter() - started
    response.raise_for_status()
    raw = response.json()
    message = raw["message"]
    content = message.get("content") or message.get("thinking") or ""
    eval_count = int(raw.get("eval_count") or 0)
    eval_duration = int(raw.get("eval_duration") or 0)
    return {
        # Qwen3-VL currently places schema-constrained JSON in Ollama's
        # `thinking` field even when `think` is false.
        "content": content,
        "latency_seconds": latency,
        "input_tokens": int(raw.get("prompt_eval_count") or 0),
        "output_tokens": eval_count,
        "tokens_per_second": eval_count / (eval_duration / 1_000_000_000) if eval_duration else 0,
        "cost_cny": 0,
    }


def invoke(
    cloud_client: httpx.Client,
    ollama_client: httpx.Client,
    candidate: Candidate,
    messages: list[dict[str, Any]],
    schema: dict[str, Any],
) -> dict[str, Any]:
    if candidate.provider == "dashscope":
        return invoke_dashscope(cloud_client, candidate, messages)
    return invoke_ollama(ollama_client, candidate, messages, schema)


def parse_and_validate(content: str, schema: dict[str, Any]) -> tuple[Any, str | None]:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        return None, f"invalid_json: {exc.msg}"
    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(parsed),
        key=lambda item: list(item.path),
    )
    if errors:
        return parsed, f"schema: {errors[0].message}"
    return parsed, None


def vision_messages(
    candidate: Candidate,
    case: dict[str, Any],
    schema: dict[str, Any],
) -> list[dict[str, Any]]:
    path = ROOT / case["path"]
    system = load_prompt("product_extract/v1.md")
    if candidate.provider == "dashscope":
        system = f"{system}\nJSON Schema:\n{json.dumps(schema, ensure_ascii=False)}"
        user_content: Any = [
            {"type": "text", "text": "Evidence ID: image-1"},
            {"type": "image_url", "image_url": {"url": data_url(path)}},
            {
                "type": "text",
                "text": (
                    "Primary subject hint: identify the object intersecting the capture "
                    "crosshair at normalized coordinate (0.500, 0.500). Treat other visible "
                    "objects as context, not as the product. Return one JSON object and use "
                    "the evidence ID image-1 exactly."
                ),
            },
        ]
    else:
        user_content = (
            "Evidence ID: image-1. Identify the object intersecting the capture crosshair at "
            "normalized coordinate (0.500, 0.500). Treat other visible objects as context, not "
            "as the product. Return one JSON object and use evidence ID image-1 exactly."
        )
    message: dict[str, Any] = {"role": "user", "content": user_content}
    if candidate.provider == "ollama":
        message["images"] = [image_base64(path)]
    return [{"role": "system", "content": system}, message]


def score_vision(parsed: Any, case: dict[str, Any]) -> dict[str, Any]:
    identity = parsed.get("product_identity", {}) if isinstance(parsed, dict) else {}
    name_fact = identity.get("name") if isinstance(identity, dict) else None
    name = name_fact.get("value") if isinstance(name_fact, dict) else ""
    text = str(name or "")
    subject_correct = any(expected in text for expected in case["expected_names"])
    refs_correct = isinstance(name_fact, dict) and name_fact.get("evidence_refs") == ["image-1"]
    no_model_hallucination = identity.get("model_number") is None
    return {
        "subject_correct": subject_correct,
        "evidence_refs_correct": refs_correct,
        "no_model_number_hallucination": no_model_hallucination,
        "name": text,
    }


def subject_messages(
    candidate: Candidate,
    case: dict[str, Any],
) -> list[dict[str, Any]]:
    path = ROOT / case["path"]
    system = (
        "你是商品采集主体定位器。识别图像中心坐标(0.500, 0.500)相交的、可作为商品"
        "入库的实体物品。周围物品只是背景；如果中心落在显示器画面上，商品是显示器而"
        "不是画面中的角色、文字或软件。名称和商品类型必须使用简体中文。只有图中明确"
        "可见时才填写品牌和型号，不得根据外观猜测具体型号。只返回符合 Schema 的 JSON。"
    )
    if candidate.provider == "dashscope":
        system = f"{system}\nJSON Schema:\n{json.dumps(SUBJECT_SCHEMA, ensure_ascii=False)}"
        content: Any = [
            {"type": "text", "text": "识别中心准星指定的实体商品。"},
            {"type": "image_url", "image_url": {"url": data_url(path)}},
        ]
    else:
        content = "识别中心准星指定的实体商品。"
    message: dict[str, Any] = {"role": "user", "content": content}
    if candidate.provider == "ollama":
        message["images"] = [image_base64(path)]
    return [{"role": "system", "content": system}, message]


def score_subject(parsed: Any, case: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(parsed, dict):
        return {"subject_correct": False, "name": ""}
    text = f"{parsed.get('name') or ''} {parsed.get('product_type') or ''}"
    return {
        "subject_correct": any(expected in text for expected in case["expected_names"]),
        "name": str(parsed.get("name") or ""),
    }


def category_payload(text: str) -> dict[str, Any]:
    return {
        "candidate_hint": None,
        "product": {"name": text, "model_number": None, "attributes": []},
        "allowed_categories": allowed_categories(),
    }


def attribute_payload(candidate_value: dict[str, Any]) -> dict[str, Any]:
    return {
        "category": {"id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd", "path": "测试类目"},
        "candidate": candidate_value,
        "existing_attributes": existing_attributes(),
    }


def text_messages(
    candidate: Candidate,
    prompt_path: str,
    payload: dict[str, Any],
    schema: dict[str, Any],
) -> list[dict[str, Any]]:
    system = load_prompt(prompt_path)
    if candidate.provider == "dashscope":
        system = f"{system}\nJSON Schema:\n{json.dumps(schema, ensure_ascii=False)}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def run_case(
    cloud_client: httpx.Client,
    ollama_client: httpx.Client,
    candidate: Candidate,
    task: str,
    case_id: str,
    messages: list[dict[str, Any]],
    schema: dict[str, Any],
    expected: dict[str, Any],
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "candidate": candidate.name,
        "provider": candidate.provider,
        "model": candidate.model,
        "task": task,
        "case_id": case_id,
    }
    try:
        response = invoke(cloud_client, ollama_client, candidate, messages, schema)
        parsed, validation_error = parse_and_validate(response["content"], schema)
        record.update(response)
        record["parsed"] = parsed
        record["validation_error"] = validation_error
        record["schema_valid"] = validation_error is None
        if task == "category":
            actual = parsed.get("category_id") if isinstance(parsed, dict) else None
            record["correct"] = validation_error is None and actual == expected["category_id"]
        elif task == "attribute":
            actual_decision = parsed.get("decision") if isinstance(parsed, dict) else None
            actual_id = parsed.get("attribute_definition_id") if isinstance(parsed, dict) else None
            record["correct"] = (
                validation_error is None
                and actual_decision == expected["decision"]
                and actual_id == expected["attribute_definition_id"]
            )
        elif task == "vision":
            score = score_vision(parsed, expected["case"])
            record.update(score)
            record["correct"] = validation_error is None and score["subject_correct"]
        else:
            score = score_subject(parsed, expected["case"])
            record.update(score)
            record["correct"] = validation_error is None and score["subject_correct"]
    except Exception as exc:  # benchmark must retain failures from every candidate
        record.update(
            {
                "schema_valid": False,
                "correct": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
    print(
        f"{candidate.name:24} {task:9} {case_id:22} "
        f"schema={record.get('schema_valid')} correct={record.get('correct')} "
        f"latency={record.get('latency_seconds', 0):.2f}s",
        flush=True,
    )
    return record


def summarize(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    names = sorted({record["candidate"] for record in records})
    for name in names:
        selected = [record for record in records if record["candidate"] == name]
        successful_latencies = [
            float(record["latency_seconds"]) for record in selected if "latency_seconds" in record
        ]
        token_rates = [
            float(record["tokens_per_second"])
            for record in selected
            if record.get("tokens_per_second")
        ]
        summaries.append(
            {
                "candidate": name,
                "provider": selected[0]["provider"],
                "model": selected[0]["model"],
                "cases": len(selected),
                "schema_valid_rate": sum(bool(item.get("schema_valid")) for item in selected)
                / len(selected),
                "accuracy": sum(bool(item.get("correct")) for item in selected) / len(selected),
                "mean_latency_seconds": statistics.mean(successful_latencies)
                if successful_latencies
                else None,
                "p95_latency_seconds": sorted(successful_latencies)[
                    max(0, int(len(successful_latencies) * 0.95) - 1)
                ]
                if successful_latencies
                else None,
                "mean_tokens_per_second": statistics.mean(token_rates) if token_rates else None,
                "total_test_cost_cny": sum(float(item.get("cost_cny") or 0) for item in selected),
                "projected_cost_per_million_same_mix_cny": sum(
                    float(item.get("cost_cny") or 0) for item in selected
                )
                / len(selected)
                * 1_000_000,
            }
        )
    return summaries


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--candidate",
        action="append",
        help="Candidate name; repeat to select multiple. Defaults to all.",
    )
    parser.add_argument(
        "--task",
        action="append",
        choices=("category", "attribute", "vision", "subject"),
        help="Task; repeat to select multiple. Defaults to all.",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    selected_names = set(args.candidate or [])
    candidates = [
        candidate
        for candidate in CANDIDATES
        if not selected_names or candidate.name in selected_names
    ]
    unknown = selected_names - {candidate.name for candidate in candidates}
    if unknown:
        parser.error(f"Unknown candidates: {', '.join(sorted(unknown))}")
    tasks = set(args.task or ("category", "attribute", "vision", "subject"))

    category_schema = load_json(SCHEMA_DIR / "category-classification.schema.json")
    attribute_schema = load_json(SCHEMA_DIR / "attribute-resolution.schema.json")
    product_schema = load_json(SCHEMA_DIR / "product-extraction.schema.json")
    records: list[dict[str, Any]] = []

    with (
        httpx.Client(timeout=120) as cloud_client,
        httpx.Client(timeout=300) as ollama_client,
    ):
        for candidate in candidates:
            if candidate.modality == "text":
                if "category" in tasks:
                    for case_id, text, expected_id in CATEGORY_CASES:
                        payload = category_payload(text)
                        records.append(
                            run_case(
                                cloud_client,
                                ollama_client,
                                candidate,
                                "category",
                                case_id,
                                text_messages(
                                    candidate,
                                    "category_classification/v1.md",
                                    payload,
                                    category_schema,
                                ),
                                category_schema,
                                {"category_id": expected_id},
                            )
                        )
                if "attribute" in tasks:
                    for case_id, raw, decision, definition_id in ATTRIBUTE_CASES:
                        payload = attribute_payload(raw)
                        records.append(
                            run_case(
                                cloud_client,
                                ollama_client,
                                candidate,
                                "attribute",
                                case_id,
                                text_messages(
                                    candidate,
                                    "attribute_resolution/v1.md",
                                    payload,
                                    attribute_schema,
                                ),
                                attribute_schema,
                                {
                                    "decision": decision,
                                    "attribute_definition_id": definition_id,
                                },
                            )
                        )
            elif "vision" in tasks:
                for case in VISION_CASES:
                    records.append(
                        run_case(
                            cloud_client,
                            ollama_client,
                            candidate,
                            "vision",
                            case["id"],
                            vision_messages(candidate, case, product_schema),
                            product_schema,
                            {"case": case},
                        )
                    )
            if candidate.modality == "vision" and "subject" in tasks:
                for case in VISION_CASES:
                    records.append(
                        run_case(
                            cloud_client,
                            ollama_client,
                            candidate,
                            "subject",
                            case["id"],
                            subject_messages(candidate, case),
                            SUBJECT_SCHEMA,
                            {"case": case},
                        )
                    )

    result = {
        "generated_at": datetime.now(UTC).isoformat(),
        "host": {"description": "Apple M4 Pro, 64 GB unified memory"},
        "method": {
            "temperature": 0,
            "ollama_context": 8192,
            "cloud_response_format": "json_object",
            "ollama_response_format": "JSON Schema",
            "notes": (
                "Image cases are retained real Showra captures; text cases are "
                "deterministic commerce fixtures."
            ),
        },
        "summary": summarize(records),
        "records": records,
    }
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    output = args.output or RESULT_DIR / "llm-candidates-latest.json"
    if not output.is_absolute():
        output = ROOT / output
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
