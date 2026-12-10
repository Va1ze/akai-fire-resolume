"""Variant: select the dominant color, then lift dark colors for LED output."""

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
            margin_x, margin_y = round(width * 0.04), round(height * 0.04)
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

    # Coarse RGB buckets provide a stable dominant hue at thumbnail scale.
    buckets: Counter[tuple[int, int, int]] = Counter(
        (red // 32, green // 32, blue // 32)
        for red, green, blue in pixels
    )
    bucket = buckets.most_common(1)[0][0]
    cluster = [
        color
        for color in pixels
        if tuple(channel // 32 for channel in color) == bucket
    ]
    mean = tuple(
        sum(pixel[i] for pixel in cluster) / len(cluster) for i in range(3)
    )

    # Apply a channel-wise gamma lift: dark colors brighten strongly, while
    # already-bright colors and their relative channel balance are retained.
    lifted = tuple(round(255 * (channel / 255) ** 0.62) for channel in mean)
    return lifted
