"""Public clip-color API with runtime-selectable extraction algorithms."""

from collections.abc import Callable
from typing import TypeAlias

from color_variants import bright_region, lift_dominant, oklab_cluster, vibrant_cluster

RgbColor: TypeAlias = tuple[int, int, int]
ColorExtractor: TypeAlias = Callable[[bytes], RgbColor]

ALGORITHMS: tuple[tuple[str, ColorExtractor], ...] = (
    ("Oklab cluster", oklab_cluster.dominant_rgb_from_image),
    ("Vibrant", vibrant_cluster.dominant_rgb_from_image),
    ("Bright region", bright_region.dominant_rgb_from_image),
    ("Lift dominant", lift_dominant.dominant_rgb_from_image),
)
_active_algorithm = next(
    index for index, (name, _) in enumerate(ALGORITHMS) if name == "Vibrant"
)


class ClipColorExtractionError(ValueError):
    pass


def active_algorithm_name() -> str:
    return ALGORITHMS[_active_algorithm][0]


def active_algorithm_index() -> int:
    return _active_algorithm


def cycle_algorithm() -> str:
    global _active_algorithm
    _active_algorithm = (_active_algorithm + 1) % len(ALGORITHMS)
    return active_algorithm_name()


def dominant_rgb_from_image(body: bytes) -> RgbColor:
    _, extractor = ALGORITHMS[_active_algorithm]
    try:
        return extractor(body)
    except ClipColorExtractionError:
        raise
    except ValueError as error:
        raise ClipColorExtractionError(str(error)) from error
