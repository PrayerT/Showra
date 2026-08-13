from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class QualityMode(StrEnum):
    FAST = "fast"
    QUALITY = "quality"


class LogicalTask(StrEnum):
    REALTIME_ASR = "realtime_asr"
    FINAL_ASR = "final_asr"
    VISUAL_UNDERSTANDING = "visual_understanding"
    OCR = "ocr"
    STRUCTURED_EXTRACTION = "structured_extraction"
    BATCH_OBJECT_LOCALIZATION = "batch_object_localization"
    BATCH_EXACT_GROUPING = "batch_exact_grouping"
    ATTRIBUTE_RESOLUTION = "attribute_resolution"
    ATTRIBUTE_BACKFILL = "attribute_backfill"
    CATEGORY_CLASSIFICATION = "category_classification"
    PROMOTION_PROFILE_DRAFT = "promotion_profile_draft"
    SCENE_PLANNING = "scene_planning"
    COPY_GENERATION = "copy_generation"
    WHITE_BACKGROUND_EDIT = "white_background_edit"
    SCENE_GENERATION = "scene_generation"
    ASSET_QA = "asset_qa"
    THREE_D_PREVIEW = "three_d_preview"
    THREE_D_HIGH_QUALITY = "three_d_high_quality"
    MULTIMODAL_EMBEDDING = "multimodal_embedding"
    MULTIMODAL_RERANK = "multimodal_rerank"
    OPTIONAL_TTS = "optional_tts"


class ModelRequest(BaseModel):
    logical_task: LogicalTask
    quality_mode: QualityMode = QualityMode.FAST
    payload: dict[str, Any]
    prompt_version: str
    organization_id: str
    trace_id: str
    response_schema: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    image_count: int = 0
    audio_duration_seconds: float = 0
    generated_image_count: int = 0
    three_d_job_count: int = 0


class ModelResponse(BaseModel):
    raw: dict[str, Any]
    parsed: dict[str, Any] | list[Any] | None
    schema_valid: bool
    usage: Usage
    latency_ms: int
    provider: str
    model_id: str
    region: str


class ResolvedModelRoute(BaseModel):
    provider: str
    model: str
    region: str
    workspace: str | None = None
    timeout_seconds: int = 60
    max_retries: int = 2
    settings: dict[str, Any] = Field(default_factory=dict)
