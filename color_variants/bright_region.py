"""Variant: average the brighter image region to reduce dark-background bias."""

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

    # Keep the brightest third by perceived luminance, which excludes most
    # dark background pixels without requiring the clip to be highly saturated.
    pixels.sort(
        key=lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    )
    bright = pixels[max(0, len(pixels) * 2 // 3):]
    mean = tuple(
        sum(pixel[i] for pixel in bright) / len(bright) for i in range(3)
    )
    # Raise low-light clips while preserving their overall hue.
    peak = max(mean)
    gain = min(2.2, 190 / peak) if peak else 1.0
    return tuple(min(255, round(channel * gain)) for channel in mean)
