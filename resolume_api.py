"""Parse Resolume composition data and request clip preview images."""

import json
import logging
from dataclasses import dataclass
from typing import TypeAlias
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from clip_colors import (
    ClipColorExtractionError,
    RgbColor,
    dominant_rgb_from_image,
)
from config import (
    MAX_GRID_COLUMNS,
    MAX_GRID_LAYERS,
    RESOLUME_REST_HOST,
    RESOLUME_REST_PORT,
    RESOLUME_REST_TIMEOUT_SECONDS,
)


ClipPosition: TypeAlias = tuple[int, int]


class ResolumeApiError(RuntimeError):
    pass


@dataclass(frozen=True)
class ClipSnapshot:
    clip_id: int | str
    occupied: bool
    active: bool
    thumbnail_updated: str


@dataclass(frozen=True)
class CompositionSnapshot:
    columns: int
    layers: int
    active_columns: frozenset[int]
    clips: dict[ClipPosition, ClipSnapshot]
    composition_bypassed: bool = False
    bypassed_layers: frozenset[int] = frozenset()


def _require_object(value: object, location: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ResolumeApiError(
            f"Resolume REST API returned an invalid {location} format"
        )
    return value


def _require_array(value: object, location: str) -> list[object]:
    if not isinstance(value, list):
        raise ResolumeApiError(
            f"Resolume REST API returned an invalid {location} format"
        )
    return value


def _parameter_bool(value: object, location: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        parameter_value = value.get("value")
        if isinstance(parameter_value, bool):
            return parameter_value
    raise ResolumeApiError(
        f"Resolume REST API did not return a boolean parameter for {location}"
    )


def parse_composition_snapshot(payload: object) -> CompositionSnapshot:
    composition = _require_object(payload, "composition")
    composition_bypassed = _parameter_bool(
        composition.get("bypassed"), "composition.bypassed"
    )
    raw_columns = _require_array(
        composition.get("columns"), "composition.columns"
    )
    raw_layers = _require_array(
        composition.get("layers"), "composition.layers"
    )

    if len(raw_columns) > MAX_GRID_COLUMNS:
        logging.warning(
            "Resolume reported %s columns; limiting the grid to %s",
            len(raw_columns),
            MAX_GRID_COLUMNS,
        )
    if len(raw_layers) > MAX_GRID_LAYERS:
        logging.warning(
            "Resolume reported %s layers; limiting the grid to %s",
            len(raw_layers),
            MAX_GRID_LAYERS,
        )
    if not raw_columns:
        logging.warning(
            "Resolume reported 0 columns; applying a safe minimum of 1"
        )
    if not raw_layers:
        logging.warning("Resolume reported 0 layers; applying a safe minimum of 1")

    columns = max(1, min(len(raw_columns), MAX_GRID_COLUMNS))
    layers = max(1, min(len(raw_layers), MAX_GRID_LAYERS))

    active_columns: set[int] = set()
    for column_index, raw_column in enumerate(raw_columns[:columns], start=1):
        column = _require_object(
            raw_column, f"composition.columns[{column_index - 1}]"
        )
        if _parameter_bool(
            column.get("clipconnected"),
            f"composition.columns[{column_index - 1}].clipconnected",
        ):
            active_columns.add(column_index)

    clips: dict[ClipPosition, ClipSnapshot] = {}
    bypassed_layers: set[int] = set()
    for layer_index, raw_layer in enumerate(raw_layers[:layers], start=1):
        layer = _require_object(
            raw_layer, f"composition.layers[{layer_index - 1}]"
        )
        if _parameter_bool(
            layer.get("bypassed"),
            f"composition.layers[{layer_index - 1}].bypassed",
        ):
            bypassed_layers.add(layer_index)
        raw_active_clip = layer.get("active_clip")
        active_clip_id: int | str | None = None
        if raw_active_clip is not None:
            active_clip = _require_object(
                raw_active_clip,
                f"composition.layers[{layer_index - 1}].active_clip",
            )
            clip_id = active_clip.get("id")
            if (
                isinstance(clip_id, bool)
                or not isinstance(clip_id, (int, str))
            ):
                raise ResolumeApiError(
                    "Resolume REST API returned active_clip without a valid id"
                )
            active_clip_id = clip_id

        raw_clips = _require_array(
            layer.get("clips"),
            f"composition.layers[{layer_index - 1}].clips",
        )
        for column_index, raw_clip in enumerate(raw_clips[:columns], start=1):
            clip = _require_object(
                raw_clip,
                f"composition.layers[{layer_index - 1}].clips"
                f"[{column_index - 1}]",
            )
            clip_id = clip.get("id")
            if isinstance(clip_id, bool) or not isinstance(
                clip_id, (int, str)
            ):
                raise ResolumeApiError(
                    "Resolume REST API returned a clip without a valid id"
                )

            thumbnail = _require_object(
                clip.get("thumbnail"),
                f"composition.layers[{layer_index - 1}].clips"
                f"[{column_index - 1}].thumbnail",
            )
            is_default = thumbnail.get("is_default")
            if not isinstance(is_default, bool):
                raise ResolumeApiError(
                    "Resolume REST API did not return thumbnail.is_default"
                )
            last_update = thumbnail.get("last_update")
            if isinstance(last_update, bool) or not isinstance(
                last_update, (int, str)
            ):
                raise ResolumeApiError(
                    "Resolume REST API did not return thumbnail.last_update"
                )

            clips[(layer_index, column_index)] = ClipSnapshot(
                clip_id=clip_id,
                occupied=not is_default,
                active=clip_id == active_clip_id,
                thumbnail_updated=str(last_update),
            )

    return CompositionSnapshot(
        columns=columns,
        layers=layers,
        active_columns=frozenset(active_columns),
        clips=clips,
        composition_bypassed=composition_bypassed,
        bypassed_layers=frozenset(bypassed_layers),
    )


class ResolumeRestClient:
    def __init__(
        self,
        host: str = RESOLUME_REST_HOST,
        port: int = RESOLUME_REST_PORT,
        timeout: float = RESOLUME_REST_TIMEOUT_SECONDS,
    ) -> None:
        if not host.strip():
            raise ValueError("Resolume REST host cannot be empty")
        if not 1 <= port <= 65535:
            raise ValueError(f"Invalid Resolume REST API port: {port}")
        if timeout <= 0:
            raise ValueError("Resolume REST API timeout must be greater than 0")

        self.base_url = f"http://{host.strip()}:{port}/api/v1"
        self.timeout = timeout

    def _get_bytes(self, path: str, accept: str, limit: int) -> bytes:
        request = Request(
            f"{self.base_url}{path}",
            headers={"Accept": accept},
            method="GET",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = response.read(limit + 1)
        except HTTPError as error:
            raise ResolumeApiError(
                f"Resolume REST API returned HTTP {error.code} for {path}"
            ) from error
        except (URLError, TimeoutError, OSError) as error:
            raise ResolumeApiError(
                f"Could not connect to Resolume REST API "
                f"{self.base_url}: {error}"
            ) from error

        if len(body) > limit:
            raise ResolumeApiError(
                f"Resolume REST API response for {path} exceeds "
                f"{limit} bytes"
            )
        return body

    def get_composition(self) -> CompositionSnapshot:
        body = self._get_bytes(
            "/composition", "application/json", 64 * 1024 * 1024
        )
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ResolumeApiError(
                "Resolume REST API returned invalid composition JSON"
            ) from error
        return parse_composition_snapshot(payload)

    def get_clip_dominant_color(
        self, layer: int, column: int
    ) -> RgbColor:
        body = self._get_bytes(
            f"/composition/layers/{layer}/clips/{column}/thumbnail",
            "image/png",
            8 * 1024 * 1024,
        )
        try:
            return dominant_rgb_from_image(body)
        except ClipColorExtractionError as error:
            raise ResolumeApiError(
                f"Could not get preview color for layer {layer}, "
                f"column {column}: {error}"
            ) from error
