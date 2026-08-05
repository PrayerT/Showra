from dataclasses import dataclass
from io import BytesIO
from math import hypot
from statistics import median

from PIL import Image, ImageChops, ImageFilter, ImageOps, UnidentifiedImageError

WHITE_BACKGROUND_NORMALIZATION_VERSION = "white-square-v2"
WHITE_BACKGROUND_CANVAS_SIZE = 1600
ANALYSIS_MAX_SIZE = 512


class WhiteBackgroundNormalizationError(ValueError):
    pass


@dataclass(frozen=True)
class WhiteBackgroundNormalizationResult:
    content: bytes
    width: int
    height: int
    applied: bool
    framing: dict


@dataclass(frozen=True)
class SubjectDetection:
    bbox: tuple[int, int, int, int]
    strong_bbox: tuple[int, int, int, int]
    edge_artifact_ignored: bool = False


def _rgb_image(source: Image.Image) -> Image.Image:
    normalized = ImageOps.exif_transpose(source)
    if "A" in normalized.getbands():
        rgba = normalized.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    return normalized.convert("RGB")


def _encode_png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG", optimize=False)
    return output.getvalue()


def _fit_full_image(image: Image.Image, canvas_size: int) -> bytes:
    contained = image.copy()
    contained.thumbnail((canvas_size, canvas_size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (canvas_size, canvas_size), "white")
    canvas.paste(
        contained,
        ((canvas_size - contained.width) // 2, (canvas_size - contained.height) // 2),
    )
    return _encode_png(canvas)


def _border_statistics(image: Image.Image) -> tuple[tuple[int, int, int], float]:
    width, height = image.size
    border = max(2, round(min(width, height) * 0.04))
    pixels = image.load()
    samples: list[tuple[int, int, int]] = []
    for y in range(height):
        for x in range(width):
            if x < border or x >= width - border or y < border or y >= height - border:
                samples.append(pixels[x, y])
    background = tuple(round(median(pixel[channel] for pixel in samples)) for channel in range(3))
    close = sum(
        1
        for pixel in samples
        if min(pixel) >= 225
        and max(abs(pixel[channel] - background[channel]) for channel in range(3)) <= 14
    )
    return background, close / max(1, len(samples))


def _maximum_channel_difference(image: Image.Image, background: tuple[int, int, int]):
    difference = ImageChops.difference(image, Image.new("RGB", image.size, background))
    red, green, blue = difference.split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def _components(mask: Image.Image) -> list[dict]:
    width, height = mask.size
    data = mask.tobytes()
    visited = bytearray(width * height)
    components = []
    for start, value in enumerate(data):
        if value == 0 or visited[start]:
            continue
        visited[start] = 1
        stack = [start]
        area = 0
        left = right = start % width
        top = bottom = start // width
        while stack:
            index = stack.pop()
            x = index % width
            y = index // width
            area += 1
            left = min(left, x)
            right = max(right, x)
            top = min(top, y)
            bottom = max(bottom, y)
            if x and data[index - 1] and not visited[index - 1]:
                visited[index - 1] = 1
                stack.append(index - 1)
            if x + 1 < width and data[index + 1] and not visited[index + 1]:
                visited[index + 1] = 1
                stack.append(index + 1)
            if y and data[index - width] and not visited[index - width]:
                visited[index - width] = 1
                stack.append(index - width)
            if y + 1 < height and data[index + width] and not visited[index + width]:
                visited[index + width] = 1
                stack.append(index + width)
        components.append(
            {
                "area": area,
                "bbox": (left, top, right + 1, bottom + 1),
                "center": ((left + right + 1) / 2, (top + bottom + 1) / 2),
            }
        )
    return sorted(components, key=lambda item: item["area"], reverse=True)


def _bbox_touches_edge(
    bbox: tuple[int, int, int, int], width: int, height: int, edge_guard: int
) -> bool:
    return (
        bbox[0] <= edge_guard
        or bbox[1] <= edge_guard
        or bbox[2] >= width - edge_guard
        or bbox[3] >= height - edge_guard
    )


def _subject_bbox(difference: Image.Image) -> SubjectDetection | None:
    strong = difference.point(lambda value: 255 if value >= 18 else 0)
    strong = strong.filter(ImageFilter.MedianFilter(3))
    strong = strong.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    components = _components(strong)
    if not components:
        return None
    main = components[0]
    width, height = difference.size
    if main["area"] < max(12, round(width * height * 0.0004)):
        return None
    main_x, main_y = main["center"]
    max_distance = max(width, height) * 0.42
    min_area = max(5, round(main["area"] * 0.015))
    relevant = [
        component
        for component in components
        if component["area"] >= min_area
        and hypot(component["center"][0] - main_x, component["center"][1] - main_y) <= max_distance
    ]
    left = min(item["bbox"][0] for item in relevant)
    top = min(item["bbox"][1] for item in relevant)
    right = max(item["bbox"][2] for item in relevant)
    bottom = max(item["bbox"][3] for item in relevant)
    strong_bbox = (left, top, right, bottom)
    strong_long_side = max(right - left, bottom - top)
    if strong_long_side < max(width, height) * 0.08:
        return None

    search_padding = round(strong_long_side * 0.30)
    search = (
        max(0, left - search_padding),
        max(0, top - search_padding),
        min(width, right + search_padding),
        min(height, bottom + search_padding),
    )
    weak = difference.point(lambda value: 255 if value >= 5 else 0)
    weak = weak.filter(ImageFilter.MedianFilter(3)).filter(ImageFilter.MaxFilter(3))
    local_bbox = weak.crop(search).getbbox()
    if local_bbox is None:
        return SubjectDetection(bbox=strong_bbox, strong_bbox=strong_bbox)
    weak_bbox = (
        search[0] + local_bbox[0],
        search[1] + local_bbox[1],
        search[0] + local_bbox[2],
        search[1] + local_bbox[3],
    )
    edge_guard = max(2, round(min(width, height) * 0.005))
    if _bbox_touches_edge(weak_bbox, width, height, edge_guard) and not _bbox_touches_edge(
        strong_bbox, width, height, edge_guard
    ):
        # Near-white gradients and soft shadows can form a weak component that
        # reaches the canvas edge. The high-contrast subject remains safely
        # inside the frame, so use a conservative padded strong box instead of
        # treating the background artifact as cropped product geometry.
        padding = max(2, round(strong_long_side * 0.08))
        robust_bbox = (
            max(edge_guard + 1, left - padding),
            max(edge_guard + 1, top - padding),
            min(width - edge_guard - 1, right + padding),
            min(height - edge_guard - 1, bottom + padding),
        )
        return SubjectDetection(
            bbox=robust_bbox,
            strong_bbox=strong_bbox,
            edge_artifact_ignored=True,
        )
    return SubjectDetection(bbox=weak_bbox, strong_bbox=strong_bbox)


def _fallback(
    image: Image.Image,
    *,
    canvas_size: int,
    reason: str,
    background: tuple[int, int, int] | None = None,
    edge_confidence: float | None = None,
    subject_bbox: list[int] | None = None,
) -> WhiteBackgroundNormalizationResult:
    framing = {
        "normalization_version": WHITE_BACKGROUND_NORMALIZATION_VERSION,
        "applied": False,
        "fallback_reason": reason,
        "provider_size": [image.width, image.height],
        "output_size": [canvas_size, canvas_size],
        "background_rgb": list(background) if background else None,
        "edge_confidence": round(edge_confidence, 4) if edge_confidence is not None else None,
        "subject_bbox": subject_bbox,
        "subject_long_side_ratio": None,
    }
    return WhiteBackgroundNormalizationResult(
        content=_fit_full_image(image, canvas_size),
        width=canvas_size,
        height=canvas_size,
        applied=False,
        framing=framing,
    )


def normalize_white_background(
    content: bytes,
    *,
    canvas_size: int = WHITE_BACKGROUND_CANVAS_SIZE,
) -> WhiteBackgroundNormalizationResult:
    if canvas_size < 512:
        raise ValueError("White-background canvas must be at least 512 pixels")
    try:
        with Image.open(BytesIO(content)) as source:
            image = _rgb_image(source)
    except (OSError, UnidentifiedImageError) as error:
        raise WhiteBackgroundNormalizationError(
            "Generated white-background file cannot be decoded"
        ) from error

    analysis = image.copy()
    analysis.thumbnail((ANALYSIS_MAX_SIZE, ANALYSIS_MAX_SIZE), Image.Resampling.LANCZOS)
    background, edge_confidence = _border_statistics(analysis)
    if min(background) < 235 or edge_confidence < 0.85:
        return _fallback(
            image,
            canvas_size=canvas_size,
            reason="background_not_confidently_near_white",
            background=background,
            edge_confidence=edge_confidence,
        )

    difference = _maximum_channel_difference(analysis, background)
    detection = _subject_bbox(difference)
    if detection is None:
        return _fallback(
            image,
            canvas_size=canvas_size,
            reason="subject_not_confidently_detected",
            background=background,
            edge_confidence=edge_confidence,
        )
    analysis_bbox = detection.bbox
    edge_guard = max(2, round(min(analysis.size) * 0.005))
    if _bbox_touches_edge(analysis_bbox, analysis.width, analysis.height, edge_guard):
        mapped = [
            round(analysis_bbox[0] * image.width / analysis.width),
            round(analysis_bbox[1] * image.height / analysis.height),
            round(analysis_bbox[2] * image.width / analysis.width),
            round(analysis_bbox[3] * image.height / analysis.height),
        ]
        return _fallback(
            image,
            canvas_size=canvas_size,
            reason="subject_touches_source_edge",
            background=background,
            edge_confidence=edge_confidence,
            subject_bbox=mapped,
        )

    scale_x = image.width / analysis.width
    scale_y = image.height / analysis.height
    subject_bbox = (
        max(0, int(analysis_bbox[0] * scale_x)),
        max(0, int(analysis_bbox[1] * scale_y)),
        min(image.width, int(analysis_bbox[2] * scale_x + 0.999)),
        min(image.height, int(analysis_bbox[3] * scale_y + 0.999)),
    )
    subject_width = subject_bbox[2] - subject_bbox[0]
    subject_height = subject_bbox[3] - subject_bbox[1]
    subject_long_side = max(subject_width, subject_height)
    source_padding = max(32, round(subject_long_side * 0.10))
    crop_box = (
        max(0, subject_bbox[0] - source_padding),
        max(0, subject_bbox[1] - source_padding),
        min(image.width, subject_bbox[2] + source_padding),
        min(image.height, subject_bbox[3] + source_padding),
    )
    crop = image.crop(crop_box)
    target_subject_long_side = canvas_size * 0.82
    resize_scale = min(
        target_subject_long_side / subject_long_side,
        canvas_size / crop.width,
        canvas_size / crop.height,
    )
    resized = crop.resize(
        (
            max(1, round(crop.width * resize_scale)),
            max(1, round(crop.height * resize_scale)),
        ),
        Image.Resampling.LANCZOS,
    )
    subject_center_x = ((subject_bbox[0] + subject_bbox[2]) / 2 - crop_box[0]) * resize_scale
    subject_center_y = ((subject_bbox[1] + subject_bbox[3]) / 2 - crop_box[1]) * resize_scale
    paste_x = round(canvas_size / 2 - subject_center_x)
    paste_y = round(canvas_size / 2 - subject_center_y)
    paste_x = max(0, min(canvas_size - resized.width, paste_x))
    paste_y = max(0, min(canvas_size - resized.height, paste_y))
    canvas = Image.new("RGB", (canvas_size, canvas_size), "white")
    canvas.paste(resized, (paste_x, paste_y))
    final_ratio = subject_long_side * resize_scale / canvas_size
    framing = {
        "normalization_version": WHITE_BACKGROUND_NORMALIZATION_VERSION,
        "applied": True,
        "fallback_reason": "",
        "provider_size": [image.width, image.height],
        "output_size": [canvas_size, canvas_size],
        "background_rgb": list(background),
        "edge_confidence": round(edge_confidence, 4),
        "edge_artifact_ignored": detection.edge_artifact_ignored,
        "strong_subject_bbox": [
            round(detection.strong_bbox[0] * image.width / analysis.width),
            round(detection.strong_bbox[1] * image.height / analysis.height),
            round(detection.strong_bbox[2] * image.width / analysis.width),
            round(detection.strong_bbox[3] * image.height / analysis.height),
        ],
        "subject_bbox": list(subject_bbox),
        "crop_box": list(crop_box),
        "source_padding": source_padding,
        "subject_long_side_ratio": round(final_ratio, 4),
    }
    return WhiteBackgroundNormalizationResult(
        content=_encode_png(canvas),
        width=canvas_size,
        height=canvas_size,
        applied=True,
        framing=framing,
    )
