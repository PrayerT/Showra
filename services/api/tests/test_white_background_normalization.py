from io import BytesIO

from PIL import Image, ImageDraw

from domains.products.image_normalization import normalize_white_background


def _png(
    *,
    size=(768, 1376),
    subject=(128, 448, 713, 949),
    background=(254, 254, 254),
    touches_edge=False,
    noise=False,
    soft_edge_shadow=False,
):
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    left, top, right, bottom = subject
    if touches_edge:
        left = 0
    draw.ellipse(
        (left + 30, bottom - 15, right - 20, bottom + 35),
        fill=(232, 232, 232),
    )
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=28,
        fill=(248, 248, 244),
        outline=(90, 90, 85),
        width=7,
    )
    draw.rectangle(
        (left + 90, top + 80, right - 90, top + 180),
        fill=(105, 120, 105),
    )
    for offset in range(0, 220, 45):
        draw.ellipse(
            (left + 100 + offset, top + 235, left + 130 + offset, top + 265),
            fill=(110, 110, 105),
        )
    if noise:
        draw.point((35, 35), fill=(20, 20, 20))
    if soft_edge_shadow:
        draw.rectangle((0, bottom - 8, left + 45, bottom + 28), fill=(247, 247, 247))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_normalization_crops_excess_whitespace_without_stretching_subject():
    result = normalize_white_background(_png())

    assert result.applied is True
    assert (result.width, result.height) == (1600, 1600)
    assert 0.75 <= result.framing["subject_long_side_ratio"] <= 0.85
    assert result.framing["subject_bbox"][0] >= 100
    assert result.framing["source_padding"] >= 32
    with Image.open(BytesIO(result.content)) as output:
        assert output.size == (1600, 1600)
        assert output.mode == "RGB"
        assert output.getpixel((0, 0)) == (255, 255, 255)


def test_normalization_ignores_a_distant_single_pixel_noise():
    result = normalize_white_background(_png(noise=True))

    assert result.applied is True
    assert result.framing["subject_bbox"][0] >= 100
    assert result.framing["subject_bbox"][1] >= 400


def test_normalization_ignores_a_low_contrast_shadow_reaching_the_edge():
    result = normalize_white_background(_png(soft_edge_shadow=True))

    assert result.applied is True
    assert result.framing["edge_artifact_ignored"] is True
    assert result.framing["subject_bbox"][0] > 0


def test_normalization_uses_safe_contain_fallback_for_uncertain_background():
    result = normalize_white_background(
        _png(background=(205, 210, 215), subject=(120, 420, 700, 970))
    )

    assert result.applied is False
    assert result.framing["fallback_reason"] == "background_not_confidently_near_white"
    with Image.open(BytesIO(result.content)) as output:
        assert output.size == (1600, 1600)


def test_normalization_does_not_crop_a_subject_touching_the_source_edge():
    result = normalize_white_background(_png(touches_edge=True))

    assert result.applied is False
    assert result.framing["fallback_reason"] == "subject_touches_source_edge"


def test_normalization_applies_exif_orientation_before_analysis():
    source = Image.new("RGB", (1280, 720), "white")
    draw = ImageDraw.Draw(source)
    draw.rectangle((300, 130, 980, 590), fill=(80, 90, 100))
    exif = Image.Exif()
    exif[274] = 6
    encoded = BytesIO()
    source.save(encoded, format="JPEG", quality=95, exif=exif)

    result = normalize_white_background(encoded.getvalue())

    assert result.framing["provider_size"] == [720, 1280]
    assert result.width == result.height == 1600
