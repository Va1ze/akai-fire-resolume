"""Extract representative colors from Resolume clip preview images."""

from io import BytesIO
from typing import TypeAlias

from PIL import Image


RgbColor: TypeAlias = tuple[int, int, int]
_OklabColor: TypeAlias = tuple[float, float, float]
_ColorSample: TypeAlias = tuple[_OklabColor, RgbColor]

_IMAGE_SAMPLE_SIZE = (48, 48)
_PALETTE_SIZE = 8
_BORDER_CROP_FRACTION = 0.04
_MIN_SATURATION = 0.12


class ClipColorExtractionError(ValueError):
    pass


def _srgb_to_linear(channel: int) -> float:
    value = channel / 255
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def _to_oklab(color: RgbColor) -> _OklabColor:
    red, green, blue = (_srgb_to_linear(channel) for channel in color)
    light_response = (
        0.4122214708 * red + 0.5363325363 * green + 0.0514459929 * blue
    ) ** (1 / 3)
    medium_response = (
        0.2119034982 * red + 0.6806995451 * green + 0.1073969566 * blue
    ) ** (1 / 3)
    short_response = (
        0.0883024619 * red + 0.2817188376 * green + 0.6299787005 * blue
    ) ** (1 / 3)
    return (
        0.2104542553 * light_response
        + 0.7936177850 * medium_response
        - 0.0040720468 * short_response,
        1.9779984951 * light_response
        - 2.4285922050 * medium_response
        + 0.4505937099 * short_response,
        0.0259040371 * light_response
        + 0.7827717662 * medium_response
        - 0.8086757660 * short_response,
    )


def _is_informative_color(color: RgbColor) -> bool:
    brightest = max(color)
    darkest = min(color)
    saturation = (brightest - darkest) / brightest if brightest else 0
    return brightest >= 20 and saturation >= _MIN_SATURATION


def _split_into_clusters(
    samples: list[_ColorSample],
) -> list[list[_ColorSample]]:
    clusters = [samples]
    while len(clusters) < _PALETTE_SIZE:
        split_candidates = [
            (index, cluster)
            for index, cluster in enumerate(clusters)
            if len(cluster) > 1
        ]
        if not split_candidates:
            break

        cluster_index, cluster = max(
            split_candidates,
            key=lambda item: max(
                max(sample[0][1] for sample in item[1])
                - min(sample[0][1] for sample in item[1]),
                max(sample[0][2] for sample in item[1])
                - min(sample[0][2] for sample in item[1]),
            )
            * len(item[1]),
        )
        a_spread = max(sample[0][1] for sample in cluster) - min(
            sample[0][1] for sample in cluster
        )
        b_spread = max(sample[0][2] for sample in cluster) - min(
            sample[0][2] for sample in cluster
        )
        if max(a_spread, b_spread) < 0.0001:
            break

        axis = 1 if a_spread >= b_spread else 2
        ordered = sorted(cluster, key=lambda sample: sample[0][axis])
        midpoint = len(ordered) // 2
        clusters[cluster_index : cluster_index + 1] = [
            ordered[:midpoint],
            ordered[midpoint:],
        ]
    return clusters


def dominant_rgb_from_image(body: bytes) -> RgbColor:
    try:
        with Image.open(BytesIO(body)) as source:
            image = source.convert("RGBA")
            width, height = image.size
            margin_x = round(width * _BORDER_CROP_FRACTION)
            margin_y = round(height * _BORDER_CROP_FRACTION)
            if width - margin_x > margin_x and height - margin_y > margin_y:
                image = image.crop(
                    (
                        margin_x,
                        margin_y,
                        width - margin_x,
                        height - margin_y,
                    )
                )
            image.thumbnail(_IMAGE_SAMPLE_SIZE, Image.Resampling.LANCZOS)
            pixels: list[RgbColor] = []
            image_bytes = image.tobytes()
            for offset in range(0, len(image_bytes), 4):
                if image_bytes[offset + 3] >= 16:
                    pixels.append(
                        (
                            image_bytes[offset],
                            image_bytes[offset + 1],
                            image_bytes[offset + 2],
                        )
                    )
    except (OSError, ValueError) as error:
        raise ClipColorExtractionError(
            f"Could not process clip thumbnail: {error}"
        ) from error

    if not pixels:
        raise ClipColorExtractionError("Clip thumbnail is empty")

    informative_pixels = [
        color for color in pixels if _is_informative_color(color)
    ]
    minimum_informative_count = max(8, len(pixels) // 100)
    if len(informative_pixels) >= minimum_informative_count:
        pixels = informative_pixels

    samples = [(_to_oklab(color), color) for color in pixels]
    dominant_cluster = max(_split_into_clusters(samples), key=len)
    sample_count = len(dominant_cluster)
    return (
        round(sum(sample[1][0] for sample in dominant_cluster) / sample_count),
        round(sum(sample[1][1] for sample in dominant_cluster) / sample_count),
        round(sum(sample[1][2] for sample in dominant_cluster) / sample_count),
    )
