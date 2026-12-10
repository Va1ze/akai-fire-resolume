"""Variant: favor saturated pixels while selecting a representative color."""

from collections import Counter
from io import BytesIO
from typing import TypeAlias

from PIL import Image

RgbColor: TypeAlias = tuple[int, int, int]


class ClipColorExtractionError(ValueError):
    pass


def dominant_rgb_from_image(body: bytes) -> RgbColor:
    try:
        with Image.open(BytesIO(body)) as source:
            image = source.convert("RGBA")
            width, height = image.size
            margin_x = round(width * 0.04)
            margin_y = round(height * 0.04)
            image = image.crop(
                (margin_x, margin_y, width - margin_x, height - margin_y)
            )
            image.thumbnail((48, 48), Image.Resampling.LANCZOS)
            pixels = [
                tuple(image.getpixel((x, y))[:3])
                for y in range(image.height)
                for x in range(image.width)
                if image.getpixel((x, y))[3] >= 16
            ]
    except (OSError, ValueError) as error:
        raise ClipColorExtractionError(
            f"Could not process clip thumbnail: {error}"
        ) from error
    if not pixels:
        raise ClipColorExtractionError("Clip thumbnail is empty")

    # Discard near-black pixels, then weight saturated samples more heavily.
    candidates = [color for color in pixels if max(color) >= 28]
    if not candidates:
        candidates = pixels
    buckets: Counter[tuple[int, int, int]] = Counter()
    for red, green, blue in candidates:
        high, low = max(red, green, blue), min(red, green, blue)
        saturation = (high - low) / max(high, 1)
        weight = 1 + round(saturation * 3)
        bucket = (red // 32, green // 32, blue // 32)
        buckets[bucket] += weight
    dominant = buckets.most_common(1)[0][0]
    cluster = [
        color
        for color in candidates
        if tuple(channel // 32 for channel in color) == dominant
    ]
    count = len(cluster)
    return tuple(
        round(sum(pixel[i] for pixel in cluster) / count) for i in range(3)
    )
