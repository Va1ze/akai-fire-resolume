"""Manage the visible Resolume clip grid and render Akai Fire LED feedback."""

import math
import threading
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import replace

from config import (
    CONNECTED_COLUMN_ADDRESS,
    CONNECTED_CLIP_ADDRESS,
    GRID_ACTIVE_FADE_PERIOD_SECONDS,
    GRID_ACTIVE_MIN_BRIGHTNESS,
    GRID_COLUMN_BRIGHTNESS,
    GRID_COLUMN_COLORS,
    GRID_CONTENT_BRIGHTNESS,
    GRID_EMPTY_BRIGHTNESS,
    GRID_EMPTY_COLOR,
    MAX_GRID_COLUMNS,
    MAX_GRID_LAYERS,
    RESOLUME_COMPOSITION_BYPASSED_ADDRESS,
    RESOLUME_LAYER_BYPASSED_ADDRESS,
    parse_osc_clip_connection_state,
)
from resolume_api import (
    ClipPosition,
    ClipSnapshot,
    CompositionSnapshot,
    RgbColor,
)


GRID_FIRST_NOTE = 0x36
GRID_ROW_COUNT = 4
GRID_ROW_NOTE_STRIDE = 16
GRID_VISIBLE_COLUMNS = 12
GRID_VISIBLE_LAYERS = 3
GRID_COLUMN_STEP = 4
GRID_LAYER_STEP = 1
PATTERN_NOTES = frozenset((0x1F, 0x20))

GRID_NAVIGATION_DIRECTIONS = {
    0x1F: ("layer", GRID_LAYER_STEP),
    0x20: ("layer", -GRID_LAYER_STEP),
    0x22: ("column", -GRID_COLUMN_STEP),
    0x23: ("column", GRID_COLUMN_STEP),
}

_RgbKey = tuple[int | str, str]
_ThumbnailRequest = tuple[int, int, int | str, str]


class MainClipGrid:
    def __init__(
        self,
        columns: int,
        layers: int,
        osc_sender: Callable[[str, int], None],
    ) -> None:
        if columns < 1 or layers < 1:
            raise ValueError("Composition dimensions must be positive")
        if GRID_ACTIVE_FADE_PERIOD_SECONDS <= 0:
            raise ValueError(
                "The active-grid fade period must be greater than 0"
            )

        self.columns = min(columns, MAX_GRID_COLUMNS)
        self.layers = min(layers, MAX_GRID_LAYERS)
        self.column_offset = 0
        self._column_scroll_target: int | None = None
        self.layer_offset = 0
        self.active_columns: set[int] = set()
        self.clips: dict[ClipPosition, ClipSnapshot] = {}
        self._connected_clips: set[ClipPosition] = set()
        self._osc_authoritative_layers: set[int] = set()
        self._osc_authoritative_columns: set[int] = set()
        self._osc_connected_columns: set[int] = set()
        self._osc_column_state_authoritative: set[int] = set()
        self.composition_bypassed = False
        self.bypassed_layers: set[int] = set()
        self._osc_sender = osc_sender
        self._pattern_notes_pressed: set[int] = set()
        self._color_cache: OrderedDict[_RgbKey, RgbColor] = OrderedDict()
        self._pending_thumbnails: set[_RgbKey] = set()
        self._last_rendered_rgb: dict[int, tuple[int, int, int]] = {}
        self._lock = threading.RLock()

    def _pad_position(self, note: int) -> tuple[int, int] | None:
        for row in range(GRID_ROW_COUNT):
            first_note = GRID_FIRST_NOTE + row * GRID_ROW_NOTE_STRIDE
            if first_note <= note < first_note + GRID_VISIBLE_COLUMNS:
                return row, note - first_note
        return None

    def handles_pad_message(self, message: Sequence[int]) -> bool:
        return (
            len(message) == 3
            and message[0] & 0xF0 in (0x80, 0x90)
            and self._pad_position(message[1]) is not None
        )

    def handle_pad_message(self, message: Sequence[int]) -> bool:
        if not self.handles_pad_message(message):
            return False

        status, note, velocity = message
        if status & 0xF0 != 0x90 or velocity <= 0:
            return True

        position = self._pad_position(note)
        if position is None:
            return True
        row, visible_column = position
        with self._lock:
            column = self.column_offset + visible_column + 1
            if column > self.columns:
                return True
            if row == 0:
                address = f"/composition/columns/{column}/connect"
            else:
                layer = self.layer_offset + GRID_ROW_COUNT - row
                if layer > self.layers:
                    return True
                address = (
                    f"/composition/layers/{layer}/clips/{column}/connect"
                )

        self._osc_sender(address, 1)
        return True

    def handle_navigation(self, note: int, pressed: bool) -> bool:
        direction = GRID_NAVIGATION_DIRECTIONS.get(note)
        if direction is None:
            return False

        with self._lock:
            if note in PATTERN_NOTES:
                if not pressed:
                    self._pattern_notes_pressed.discard(note)
                    return False
                self._pattern_notes_pressed.add(note)
                if self._pattern_notes_pressed == PATTERN_NOTES:
                    return self._reset_layers_locked()

            if not pressed:
                return False

            axis, amount = direction
            if axis == "column":
                max_offset = max(
                    0,
                    ((self.columns - GRID_VISIBLE_COLUMNS + 3) // 4) * 4,
                )
                base_offset = (
                    self._column_scroll_target
                    if self._column_scroll_target is not None
                    else self.column_offset
                )
                target_offset = base_offset + amount
                if not 0 <= target_offset <= max_offset:
                    return False
                if target_offset == self.column_offset:
                    self._column_scroll_target = None
                    return True
                self._column_scroll_target = target_offset
                self._advance_column_scroll_locked()
            else:
                next_offset = self.layer_offset + amount
                max_offset = max(0, self.layers - GRID_VISIBLE_LAYERS)
                if not 0 <= next_offset <= max_offset:
                    return False
                self.layer_offset = next_offset
            return True

    def _advance_column_scroll_locked(self) -> bool:
        target = self._column_scroll_target
        if target is None:
            return False

        if self.column_offset < target:
            self.column_offset += 1
        elif self.column_offset > target:
            self.column_offset -= 1
        if self.column_offset == target:
            self._column_scroll_target = None
        return True

    def advance_column_scroll(self) -> bool:
        with self._lock:
            return self._advance_column_scroll_locked()

    def reset_layers(self) -> bool:
        with self._lock:
            return self._reset_layers_locked()

    def _reset_layers_locked(self) -> bool:
        if self.layer_offset == 0:
            return False
        self.layer_offset = 0
        return True

    def update_snapshot(self, snapshot: CompositionSnapshot) -> None:
        with self._lock:
            self.columns = max(1, min(snapshot.columns, MAX_GRID_COLUMNS))
            self.layers = max(1, min(snapshot.layers, MAX_GRID_LAYERS))
            self._osc_authoritative_layers.intersection_update(
                range(1, self.layers + 1)
            )
            self._osc_authoritative_columns.intersection_update(
                range(1, self.columns + 1)
            )

            snapshot_connected_clips = {
                position
                for position, clip in snapshot.clips.items()
                if clip.active
            }
            if self._osc_authoritative_layers:
                osc_connected_clips = {
                    position
                    for position in self._connected_clips
                    if position[0] in self._osc_authoritative_layers
                    and position in snapshot.clips
                }
                self._connected_clips = {
                    position
                    for position in snapshot_connected_clips
                    if position[0] not in self._osc_authoritative_layers
                } | osc_connected_clips
            else:
                self._connected_clips = snapshot_connected_clips

            self.clips = {
                position: (
                    replace(clip, active=position in self._connected_clips)
                    if position[0] in self._osc_authoritative_layers
                    else clip
                )
                for position, clip in snapshot.clips.items()
            }

            self.active_columns = set(snapshot.active_columns)
            for column in self._osc_authoritative_columns:
                if column in self._osc_column_state_authoritative:
                    column_active = column in self._osc_connected_columns
                else:
                    column_active = any(
                        active_column == column
                        for _, active_column in self._connected_clips
                    )
                if column_active:
                    self.active_columns.add(column)
                else:
                    self.active_columns.discard(column)

            self.composition_bypassed = snapshot.composition_bypassed
            self.bypassed_layers = set(snapshot.bypassed_layers)

            maximum_column_offset = max(
                0,
                ((self.columns - GRID_VISIBLE_COLUMNS + 3) // 4) * 4,
            )
            self.column_offset = min(
                self.column_offset, maximum_column_offset
            )
            if self._column_scroll_target is not None:
                self._column_scroll_target = min(
                    self._column_scroll_target, maximum_column_offset
                )
                if self._column_scroll_target == self.column_offset:
                    self._column_scroll_target = None
            self.layer_offset = min(
                self.layer_offset,
                max(0, self.layers - GRID_VISIBLE_LAYERS),
            )

    def update_osc_state(
        self, address: str, arguments: Sequence[object]
    ) -> bool:
        if len(arguments) != 1:
            return False

        value = arguments[0]
        column_match = CONNECTED_COLUMN_ADDRESS.fullmatch(address)
        if column_match is not None:
            connected = parse_osc_clip_connection_state(value)
            if connected is None:
                return False
            column = int(column_match.group(1))
            with self._lock:
                if not 1 <= column <= self.columns:
                    return False
                if connected:
                    self._osc_authoritative_columns.update(
                        self.active_columns
                    )
                self._osc_authoritative_columns.add(column)
                self._osc_column_state_authoritative.update(
                    self._osc_authoritative_columns
                )
                previous_active_columns = set(self.active_columns)
                if connected:
                    self._osc_connected_columns = {column}
                    self.active_columns = {column}
                else:
                    self._osc_connected_columns.discard(column)
                    self.active_columns.discard(column)
                return previous_active_columns != self.active_columns

        clip_match = CONNECTED_CLIP_ADDRESS.fullmatch(address)
        if clip_match is not None:
            connected = parse_osc_clip_connection_state(value)
            if connected is None:
                return False

            position = (
                int(clip_match.group(1)),
                int(clip_match.group(2)),
            )
            layer, column = position
            with self._lock:
                if (
                    not 1 <= layer <= self.layers
                    or not 1 <= column <= self.columns
                ):
                    return False

                previous_connections = set(self._connected_clips)
                affected_columns = {
                    active_column
                    for active_layer, active_column in self._connected_clips
                    if active_layer == layer
                }
                affected_columns.add(column)
                self._osc_authoritative_layers.add(layer)
                if connected:
                    self._connected_clips = {
                        active
                        for active in self._connected_clips
                        if active[0] != layer
                    }
                    self._connected_clips.add(position)
                else:
                    self._connected_clips.discard(position)

                changed = previous_connections != self._connected_clips
                for clip_position, clip in tuple(self.clips.items()):
                    if clip_position[0] != layer:
                        continue
                    active = clip_position in self._connected_clips
                    if clip.active != active:
                        self.clips[clip_position] = replace(
                            clip, active=active
                        )
                        changed = True

                for affected_column in affected_columns:
                    if affected_column in self._osc_column_state_authoritative:
                        self._osc_authoritative_columns.add(affected_column)
                        continue
                    column_active = any(
                        active_column == affected_column
                        for _, active_column in self._connected_clips
                    )
                    if (
                        column_active
                        and affected_column not in self.active_columns
                    ):
                        self.active_columns.add(affected_column)
                        self._osc_authoritative_columns.add(affected_column)
                        changed = True
                    elif (
                        not column_active
                        and affected_column in self.active_columns
                    ):
                        self.active_columns.discard(affected_column)
                        self._osc_authoritative_columns.add(affected_column)
                        changed = True
                return changed

        if isinstance(value, bool):
            state = value
        elif isinstance(value, (int, float)) and value in (0, 1):
            state = bool(value)
        else:
            return False

        if address == RESOLUME_COMPOSITION_BYPASSED_ADDRESS:
            with self._lock:
                if self.composition_bypassed == state:
                    return False
                self.composition_bypassed = state
                return True

        layer_match = RESOLUME_LAYER_BYPASSED_ADDRESS.fullmatch(address)
        if layer_match is not None:
            layer = int(layer_match.group(1))
            with self._lock:
                if not 1 <= layer <= self.layers:
                    return False
                was_bypassed = layer in self.bypassed_layers
                if was_bypassed == state:
                    return False
                if state:
                    self.bypassed_layers.add(layer)
                else:
                    self.bypassed_layers.discard(layer)
                return True
        return False

    def layer_control_state(self, row: int) -> tuple[int | None, bool, bool]:
        if not 0 <= row < GRID_ROW_COUNT:
            raise ValueError(f"Invalid controller row: {row}")

        with self._lock:
            if row == 0:
                return None, self.composition_bypassed, False

            layer = self.layer_offset + GRID_ROW_COUNT - row
            if layer > self.layers:
                return None, False, False

            bypassed = layer in self.bypassed_layers
            active = any(
                position[0] == layer and clip.active
                for position, clip in self.clips.items()
            )
            return layer, bypassed, active

    def set_composition_bypassed(self, bypassed: bool) -> None:
        with self._lock:
            self.composition_bypassed = bypassed

    def set_layer_bypassed(self, layer: int, bypassed: bool) -> None:
        with self._lock:
            if not 1 <= layer <= self.layers:
                raise ValueError(f"Invalid layer number: {layer}")
            if bypassed:
                self.bypassed_layers.add(layer)
            else:
                self.bypassed_layers.discard(layer)

    def visible_thumbnail_requests(self) -> list[_ThumbnailRequest]:
        with self._lock:
            if self._column_scroll_target is not None:
                return []
            prioritized: list[
                tuple[tuple[bool, int], _ThumbnailRequest]
            ] = []
            for row in range(1, GRID_ROW_COUNT):
                layer = self.layer_offset + GRID_ROW_COUNT - row
                if layer > self.layers:
                    continue
                for visible_column in range(GRID_VISIBLE_COLUMNS):
                    column = self.column_offset + visible_column + 1
                    if column > self.columns:
                        continue
                    clip = self.clips.get((layer, column))
                    if clip is None or not clip.occupied:
                        continue
                    key = (clip.clip_id, clip.thumbnail_updated)
                    if (
                        key in self._color_cache
                        or key in self._pending_thumbnails
                    ):
                        continue
                    self._pending_thumbnails.add(key)
                    update_priority = (
                        int(clip.thumbnail_updated)
                        if clip.thumbnail_updated.isdecimal()
                        else 0
                    )
                    request = (
                        layer,
                        column,
                        clip.clip_id,
                        clip.thumbnail_updated,
                    )
                    prioritized.append(
                        ((clip.active, update_priority), request)
                    )
            prioritized.sort(key=lambda item: item[0], reverse=True)
            return [request for _, request in prioritized]

    def set_thumbnail_color(
        self,
        clip_id: int | str,
        thumbnail_updated: str,
        color: RgbColor,
    ) -> None:
        key = (clip_id, thumbnail_updated)
        with self._lock:
            self._pending_thumbnails.discard(key)
            self._color_cache[key] = color
            self._color_cache.move_to_end(key)
            while len(self._color_cache) > 1024:
                self._color_cache.popitem(last=False)

    def clear_thumbnail_colors(self) -> None:
        with self._lock:
            self._color_cache.clear()
            self._pending_thumbnails.clear()
            self._last_rendered_rgb.clear()

    def fail_thumbnail_request(
        self, clip_id: int | str, thumbnail_updated: str
    ) -> None:
        with self._lock:
            self._pending_thumbnails.discard((clip_id, thumbnail_updated))

    def active_pad_notes(self) -> set[int]:
        with self._lock:
            active: set[int] = set()
            for visible_column in range(GRID_VISIBLE_COLUMNS):
                column = self.column_offset + visible_column + 1
                if column in self.active_columns and column <= self.columns:
                    active.add(GRID_FIRST_NOTE + visible_column)

                for row in range(1, GRID_ROW_COUNT):
                    layer = self.layer_offset + GRID_ROW_COUNT - row
                    clip = self.clips.get((layer, column))
                    if (
                        column <= self.columns
                        and layer <= self.layers
                        and clip is not None
                        and clip.active
                    ):
                        active.add(
                            GRID_FIRST_NOTE
                            + row * GRID_ROW_NOTE_STRIDE
                            + visible_column
                        )
            return active

    def _active_brightness(self, timestamp: float) -> float:
        phase = (
            timestamp % GRID_ACTIVE_FADE_PERIOD_SECONDS
        ) / GRID_ACTIVE_FADE_PERIOD_SECONDS
        wave = (1 - math.cos(2 * math.pi * phase)) / 2
        return GRID_ACTIVE_MIN_BRIGHTNESS + (
            1 - GRID_ACTIVE_MIN_BRIGHTNESS
        ) * wave

    @staticmethod
    def _scaled_rgb(color: RgbColor, brightness: float) -> tuple[int, int, int]:
        scale = brightness * 127 / 255
        return (
            round(color[0] * scale),
            round(color[1] * scale),
            round(color[2] * scale),
        )

    @staticmethod
    def _sysex(note: int, rgb: tuple[int, int, int]) -> list[int]:
        return [
            0xF0,
            0x47,
            0x7F,
            0x43,
            0x65,
            0x00,
            0x04,
            note - GRID_FIRST_NOTE,
            *rgb,
            0xF7,
        ]

    def render_led_messages(self, timestamp: float) -> list[list[int]]:
        with self._lock:
            active_notes = self.active_pad_notes()
            active_brightness = self._active_brightness(timestamp)
            messages: list[list[int]] = []

            for row in range(GRID_ROW_COUNT):
                for visible_column in range(GRID_VISIBLE_COLUMNS):
                    note = (
                        GRID_FIRST_NOTE
                        + row * GRID_ROW_NOTE_STRIDE
                        + visible_column
                    )
                    column = self.column_offset + visible_column + 1
                    if column > self.columns:
                        color = (0, 0, 0)
                        brightness = 1.0
                    elif row == 0:
                        color = GRID_COLUMN_COLORS[
                            ((column - 1) // 4) % len(GRID_COLUMN_COLORS)
                        ]
                        brightness = (
                            active_brightness
                            if note in active_notes
                            else GRID_COLUMN_BRIGHTNESS
                        )
                    else:
                        layer = self.layer_offset + GRID_ROW_COUNT - row
                        clip = self.clips.get((layer, column))
                        if clip is None or not clip.occupied:
                            color = GRID_EMPTY_COLOR
                            brightness = GRID_EMPTY_BRIGHTNESS
                        else:
                            key = (clip.clip_id, clip.thumbnail_updated)
                            color = self._color_cache.get(
                                key, GRID_EMPTY_COLOR
                            )
                            brightness = (
                                active_brightness
                                if clip.active
                                else (
                                    GRID_CONTENT_BRIGHTNESS
                                    if key in self._color_cache
                                    else GRID_EMPTY_BRIGHTNESS
                                )
                            )

                    rgb = self._scaled_rgb(color, brightness)
                    if self._last_rendered_rgb.get(note) != rgb:
                        self._last_rendered_rgb[note] = rgb
                        messages.append(self._sysex(note, rgb))

            return messages
