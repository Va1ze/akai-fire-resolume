"""Coordinate MIDI, OSC, Ableton Link, and Resolume grid feedback."""

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Sequence
from typing import Any, Protocol

import rtmidi
from aalink import Link
from pythonosc import udp_client

from config import (
    ACTION_KEY_LED_CCS,
    ACTION_KEY_LED_LEVELS,
    ACTION_OUTPUT_FIRST_NOTE,
    ACTION_OUTPUT_NOTE_COUNT,
    ACTION_PAD_NOTES,
    ALT_LED_CC,
    ALT_NOTE,
    BUTTON_LED_IDLE_VALUE,
    GRID_RENDER_INTERVAL_SECONDS,
    GRID_THUMBNAIL_WORKERS,
    MAX_GRID_COLUMNS,
    MAX_GRID_LAYERS,
    MODIFIER_NOTES,
    NAVIGATION_BUTTON_LED_CCS,
    PATTERN_SONG_LED_CC,
    PATTERN_SONG_NOTE,
    RESOLUME_DISCONNECT_ALL_ADDRESS,
    RESOLUME_REST_HOST,
    RESOLUME_REST_PORT,
    SHIFT_LED_CC,
    SHIFT_NOTE,
    RESOLUME_COMPOSITION_BYPASSED_ADDRESS,
    RESOLUME_LAYER_BYPASSED_ADDRESS_TEMPLATE,
    TRACK_ACTIVITY_LED_CCS,
    TRACK_ACTIVITY_LED_OFF_VALUE,
    TRACK_BYPASSED_LED_VALUE,
    TRACK_CONTROL_BUTTON_LED_CCS,
    TRACK_CONTROL_BUTTON_NOTES,
    TRACK_CONTROL_LED_CCS,
    TRACK_ENABLED_LED_VALUE,
    TRACK_PLAYING_LED_VALUE,
    TRANSPORT_LED_LEVELS,
    TRANSPORT_SHORTCUT_NOTES,
    TRANSPORT_STATE_BY_NOTE,
    TransportState,
)
from grid import (
    MainClipGrid,
)
from midi import (
    ModifierActionRouter,
    find_port_index,
    make_action_pad_feedback,
    make_navigation_button_feedback,
    make_transport_button_feedback,
    require_separate_virtual_ports,
)
from resolume_api import (
    CompositionSnapshot,
    ResolumeApiError,
    ResolumeRestClient,
)
from resolume_websocket import ResolumeWebSocketClient


class _OscSender(Protocol):
    def send_message(self, address: str, value: Any) -> None: ...


class MidiBridge:
    def __init__(
        self,
        fire_input_selector: str,
        fire_output_selector: str,
        virtual_input_selector: str,
        virtual_output_selector: str,
        resolume_osc_host: str = "127.0.0.1",
        resolume_osc_port: int = 7000,
        resolume_rest_host: str = RESOLUME_REST_HOST,
        resolume_rest_port: int = RESOLUME_REST_PORT,
    ) -> None:
        if GRID_RENDER_INTERVAL_SECONDS <= 0 or GRID_THUMBNAIL_WORKERS <= 0:
            raise ValueError(
                "The grid refresh interval and thumbnail worker count "
                "must be greater than 0"
            )

        midi_in_type = getattr(rtmidi, "MidiIn")
        midi_out_type = getattr(rtmidi, "MidiOut")
        self.fire_input = midi_in_type()
        self.virtual_input = midi_in_type()
        self.fire_output = midi_out_type()
        self.virtual_output = midi_out_type()
        self.action_router = ModifierActionRouter()
        self._action_output_states = {
            note: False
            for note in range(
                ACTION_OUTPUT_FIRST_NOTE,
                ACTION_OUTPUT_FIRST_NOTE + ACTION_OUTPUT_NOTE_COUNT,
            )
        }
        self._state_lock = threading.RLock()
        self._fire_output_lock = threading.Lock()
        self._last_track_control_led_values: dict[int, int] = {}
        self._link_stopping = threading.Event()
        self._link_state_lock = threading.Lock()
        self._link_loop: asyncio.AbstractEventLoop | None = None
        self._link_stop_event: asyncio.Event | None = None
        self._link: Any = None
        self._link_thread: threading.Thread | None = None
        self._transport_state_lock = threading.Lock()
        self._transport_state: TransportState | None = None
        self._osc_client: _OscSender = udp_client.SimpleUDPClient(
            resolume_osc_host, resolume_osc_port
        )
        self._rest_api = ResolumeRestClient(
            resolume_rest_host, resolume_rest_port
        )
        self._websocket_client = ResolumeWebSocketClient(
            self._rest_api.base_url, self._rest_api.timeout
        )
        self._thumbnail_executor = ThreadPoolExecutor(
            max_workers=GRID_THUMBNAIL_WORKERS,
            thread_name_prefix="resolume-thumbnail",
        )
        self._thumbnail_state_lock = threading.Lock()
        self.main_grid = MainClipGrid(1, 1, self._osc_client.send_message)
        self._grid_leds_enabled = False
        self._grid_stop = threading.Event()
        self._grid_websocket_thread: threading.Thread | None = None
        self._grid_render_thread: threading.Thread | None = None
        self._grid_snapshot_loaded = False
        self._thumbnail_errors: dict[tuple[int | str, str], str] = {}
        self._thumbnail_failures: dict[tuple[int | str, str], int] = {}
        self._thumbnail_retry_after: dict[tuple[int | str, str], float] = {}
        self._opened_ports: list[Any] = []
        self._callback_inputs: list[Any] = []

        fire_inputs = self.fire_input.get_ports()
        virtual_inputs = self.virtual_input.get_ports()
        fire_outputs = self.fire_output.get_ports()
        virtual_outputs = self.virtual_output.get_ports()
        self._fire_input_index = find_port_index(
            fire_inputs, fire_input_selector, "Akai Fire IN"
        )
        self._fire_output_index = find_port_index(
            fire_outputs, fire_output_selector, "Akai Fire OUT"
        )
        self._virtual_input_index = find_port_index(
            virtual_inputs, virtual_input_selector, "virtual input"
        )
        self._virtual_output_index = find_port_index(
            virtual_outputs, virtual_output_selector, "virtual output"
        )
        require_separate_virtual_ports(
            virtual_inputs[self._virtual_input_index],
            virtual_outputs[self._virtual_output_index],
        )

    @staticmethod
    def _forward_to(destination: Any) -> Any:
        def forward(event: tuple[list[int], float], _: object) -> None:
            destination.send_message(event[0])

        return forward

    def _open(self, port: Any, index: int) -> None:
        port.open_port(index)
        self._opened_ports.append(port)

    def _send_fire_output(self, message: Sequence[int]) -> None:
        with self._fire_output_lock:
            self.fire_output.send_message(list(message))

    def _refresh_modifier_leds(self) -> None:
        with self._state_lock:
            shift_value = (
                3 if self.action_router.is_modifier_pressed(SHIFT_NOTE) else 1
            )
            alt_value = (
                2 if self.action_router.is_modifier_pressed(ALT_NOTE) else 1
            )
            self._send_fire_output([0xB0, SHIFT_LED_CC, shift_value])
            self._send_fire_output([0xB0, ALT_LED_CC, alt_value])

    def _refresh_action_key_leds(self) -> None:
        with self._state_lock:
            bank = self.action_router.active_bank
            for index, controller in enumerate(ACTION_KEY_LED_CCS):
                if bank is None:
                    value = 0
                else:
                    output_note = ACTION_OUTPUT_FIRST_NOTE + bank * 4 + index
                    is_active = self._action_output_states[output_note]
                    inactive_value, active_value = ACTION_KEY_LED_LEVELS[bank]
                    value = active_value if is_active else inactive_value
                self._send_fire_output([0xB0, controller, value])

    def _refresh_transport_leds(self) -> None:
        with self._transport_state_lock:
            state = self._transport_state
        for note, (controller, inactive_value, active_value) in (
            TRANSPORT_LED_LEVELS.items()
        ):
            value = (
                active_value
                if state == TRANSPORT_STATE_BY_NOTE[note]
                else inactive_value
            )
            self._send_fire_output([0xB0, controller, value])

    def _refresh_main_grid_leds(self) -> None:
        grid = getattr(self, "main_grid", None)
        if grid is None or not getattr(self, "_grid_leds_enabled", False):
            return

        for message in grid.render_led_messages(time.monotonic()):
            self._send_fire_output(message)

    def _refresh_track_control_leds(self) -> None:
        grid = getattr(self, "main_grid", None)
        if grid is None or not getattr(self, "_grid_leds_enabled", False):
            return

        with self._state_lock:
            for row, (button_controller, activity_controller) in enumerate(
                zip(TRACK_CONTROL_BUTTON_LED_CCS, TRACK_ACTIVITY_LED_CCS)
            ):
                layer, bypassed, active = grid.layer_control_state(row)
                if row == 0:
                    button_value = (
                        0 if bypassed else TRACK_ENABLED_LED_VALUE
                    )
                    activity_value = (
                        TRACK_BYPASSED_LED_VALUE
                        if bypassed
                        else TRACK_ACTIVITY_LED_OFF_VALUE
                    )
                elif layer is None:
                    button_value = 0
                    activity_value = TRACK_ACTIVITY_LED_OFF_VALUE
                else:
                    button_value = (
                        0 if bypassed else TRACK_ENABLED_LED_VALUE
                    )
                    activity_value = (
                        TRACK_BYPASSED_LED_VALUE
                        if bypassed
                        else (
                            TRACK_PLAYING_LED_VALUE
                            if active
                            else TRACK_ACTIVITY_LED_OFF_VALUE
                        )
                    )

                for controller, value in (
                    (button_controller, button_value),
                    (activity_controller, activity_value),
                ):
                    if self._last_track_control_led_values.get(
                        controller
                    ) == value:
                        continue
                    self._send_fire_output([0xB0, controller, value])
                    self._last_track_control_led_values[controller] = value

    def _handle_track_control_button(
        self, message: Sequence[int]
    ) -> bool:
        if len(message) != 3:
            return False

        status, note, velocity = message
        command = status & 0xF0
        if (
            note not in TRACK_CONTROL_BUTTON_NOTES
            or command not in (0x80, 0x90)
        ):
            return False
        if command != 0x90 or velocity <= 0:
            return True

        row = TRACK_CONTROL_BUTTON_NOTES.index(note)
        layer, bypassed, _ = self.main_grid.layer_control_state(row)
        target_bypass = not bypassed
        if row == 0:
            address = RESOLUME_COMPOSITION_BYPASSED_ADDRESS
            self._osc_client.send_message(address, int(target_bypass))
            self.main_grid.set_composition_bypassed(target_bypass)
        elif layer is not None:
            address = RESOLUME_LAYER_BYPASSED_ADDRESS_TEMPLATE.format(
                layer=layer
            )
            self._osc_client.send_message(address, int(target_bypass))
            self.main_grid.set_layer_bypassed(layer, target_bypass)
        else:
            return True

        self._refresh_track_control_leds()
        return True

    def _update_visible_clip_colors(self) -> None:
        for layer, column, clip_id, last_update in (
            self.main_grid.visible_thumbnail_requests()
        ):
            key = (clip_id, last_update)
            now = time.monotonic()
            with self._thumbnail_state_lock:
                retry_after = self._thumbnail_retry_after.get(key, 0.0)
            if now < retry_after:
                self.main_grid.fail_thumbnail_request(clip_id, last_update)
                continue
            self._thumbnail_executor.submit(
                self._fetch_clip_color,
                layer,
                column,
                clip_id,
                last_update,
            )

    def _fetch_clip_color(
        self, layer: int, column: int, clip_id: int | str, last_update: str
    ) -> None:
        key = (clip_id, last_update)
        try:
            color = self._rest_api.get_clip_dominant_color(layer, column)
        except ResolumeApiError as error:
            self.main_grid.fail_thumbnail_request(clip_id, last_update)
            with self._thumbnail_state_lock:
                failures = self._thumbnail_failures.get(key, 0) + 1
                self._thumbnail_failures[key] = failures
                retry_delay = min(0.5 * 2 ** min(failures - 1, 6), 30.0)
                self._thumbnail_retry_after[key] = (
                    time.monotonic() + retry_delay
                )
            message = str(error)
            if self._thumbnail_errors.get(key) != message:
                logging.warning(
                    "Failed to get preview color for layer %s, "
                    "column %s: %s",
                    layer,
                    column,
                    error,
                )
            self._thumbnail_errors[key] = message
        else:
            self.main_grid.set_thumbnail_color(
                clip_id, last_update, color
            )
            with self._thumbnail_state_lock:
                self._thumbnail_failures.pop(key, None)
                self._thumbnail_retry_after.pop(key, None)
            if self._thumbnail_errors.pop(key, None) is not None:
                logging.info(
                    "Preview color retrieval recovered for layer %s, "
                    "column %s",
                    layer,
                    column,
                )

    def _handle_composition_snapshot(
        self, snapshot: CompositionSnapshot
    ) -> None:
        self.main_grid.update_snapshot(snapshot)
        if not self._grid_snapshot_loaded:
            logging.info(
                "Resolume WebSocket: %s columns, %s layers "
                "(limits: %s columns, %s layers)",
                snapshot.columns,
                snapshot.layers,
                MAX_GRID_COLUMNS,
                MAX_GRID_LAYERS,
            )
            self._grid_snapshot_loaded = True
        self._update_visible_clip_colors()

    def _run_grid_websocket(self) -> None:
        self._websocket_client.run(
            self._grid_stop, self._handle_composition_snapshot
        )

    def _run_grid_led_refresh(self) -> None:
        while not self._grid_stop.wait(GRID_RENDER_INTERVAL_SECONDS):
            self.main_grid.advance_column_scroll()
            self._update_visible_clip_colors()
            self._refresh_main_grid_leds()
            self._refresh_track_control_leds()

    def _start_grid_threads(self) -> None:
        self._grid_stop.clear()
        self._grid_websocket_thread = threading.Thread(
            target=self._run_grid_websocket,
            name="resolume-websocket-grid",
            daemon=True,
        )
        self._grid_render_thread = threading.Thread(
            target=self._run_grid_led_refresh,
            name="fire-grid-led-refresh",
            daemon=True,
        )
        self._grid_websocket_thread.start()
        self._grid_render_thread.start()

    def handle_osc_grid_state(
        self, address: str, arguments: tuple[object, ...]
    ) -> None:
        self.main_grid.update_osc_state(address, arguments)

    def set_transport_state(self, state: TransportState) -> None:
        if state not in ("playing", "paused", "stopped"):
            raise ValueError(f"Unknown transport state: {state!r}")

        with self._transport_state_lock:
            self._transport_state = state
        self._refresh_transport_leds()

        with self._link_state_lock:
            link = self._link
            if link is not None:
                link.playing = state == "playing"
                if state == "stopped":
                    link.force_beat(0)

    def _is_transport_playing(self) -> bool:
        with self._transport_state_lock:
            return self._transport_state == "playing"

    def _handle_local_feedback(self, message: Sequence[int]) -> bool:
        if len(message) == 3:
            status, note, velocity = message
            command = status & 0xF0
            if (
                note in TRANSPORT_SHORTCUT_NOTES
                and command in (0x80, 0x90)
            ):
                if command == 0x90 and velocity > 0:
                    self.set_transport_state(TRANSPORT_STATE_BY_NOTE[note])
                return True
            if note == PATTERN_SONG_NOTE and command in (0x80, 0x90):
                return True

        handled, _ = make_transport_button_feedback(message)
        if handled:
            return True

        if len(message) != 3:
            return False
        status, note, velocity = message
        command = status & 0xF0
        if command == 0xB0 and note in TRACK_CONTROL_LED_CCS:
            return True
        output_note_end = ACTION_OUTPUT_FIRST_NOTE + ACTION_OUTPUT_NOTE_COUNT
        if (
            command not in (0x80, 0x90)
            or not ACTION_OUTPUT_FIRST_NOTE <= note < output_note_end
        ):
            return False

        with self._state_lock:
            self._action_output_states[note] = (
                command == 0x90 and velocity > 0
            )
            bank = (note - ACTION_OUTPUT_FIRST_NOTE) // 4
            active_bank = self.action_router.active_bank
        if bank == active_bank:
            self._refresh_action_key_leds()
        return True

    async def _run_link_indicator_async(self) -> None:
        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()
        with self._link_state_lock:
            self._link_loop = loop
            self._link_stop_event = stop_event
            if self._link_stopping.is_set():
                stop_event.set()

        link: Any = None
        try:
            link = Link(120)
            link.enabled = True
            link.start_stop_sync_enabled = True
            with self._link_state_lock:
                self._link = link
            connected: bool | None = None
            led_on = False

            while not stop_event.is_set():
                peer_count = link.num_peers
                if peer_count == 0:
                    if connected is not False:
                        logging.info(
                            "Pattern/Song LED: waiting for an Ableton Link peer"
                        )
                    connected = False
                    try:
                        await asyncio.wait_for(
                            stop_event.wait(), timeout=0.25
                        )
                    except asyncio.TimeoutError:
                        pass
                    continue

                if connected is not True:
                    logging.info(
                        "Ableton Link connected: %s peers, %.2f BPM",
                        peer_count,
                        link.tempo,
                    )
                    connected = True

                if not self._is_transport_playing():
                    if led_on:
                        self._send_fire_output(
                            [0xB0, PATTERN_SONG_LED_CC, 0]
                        )
                        led_on = False
                    try:
                        await asyncio.wait_for(
                            stop_event.wait(), timeout=0.05
                        )
                    except asyncio.TimeoutError:
                        pass
                    continue

                beat_task = asyncio.ensure_future(link.sync(1))
                while (
                    not stop_event.is_set()
                    and self._is_transport_playing()
                    and not beat_task.done()
                ):
                    await asyncio.wait((beat_task,), timeout=0.05)

                if stop_event.is_set() or not self._is_transport_playing():
                    if not beat_task.done():
                        beat_task.cancel()
                    await asyncio.gather(
                        beat_task, return_exceptions=True
                    )
                    if led_on:
                        self._send_fire_output(
                            [0xB0, PATTERN_SONG_LED_CC, 0]
                        )
                        led_on = False
                    if stop_event.is_set():
                        break
                    continue

                beat = await beat_task
                if stop_event.is_set():
                    break

                pulse_duration = min(0.12, 15.0 / link.tempo)
                pulse_value = 3 if int(round(beat)) % 4 == 0 else 1
                self._send_fire_output(
                    [0xB0, PATTERN_SONG_LED_CC, pulse_value]
                )
                led_on = True
                try:
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=pulse_duration
                    )
                except asyncio.TimeoutError:
                    pass
                self._send_fire_output(
                    [0xB0, PATTERN_SONG_LED_CC, 0]
                )
                led_on = False
        finally:
            self._send_fire_output([0xB0, PATTERN_SONG_LED_CC, 0])
            with self._link_state_lock:
                if link is not None:
                    link.enabled = False
                self._link = None
                self._link_loop = None
                self._link_stop_event = None

    def _run_link_indicator(self) -> None:
        asyncio.run(self._run_link_indicator_async())

    def _handle_link_transport(self, note: int, pressed: bool) -> bool:
        if pressed:
            self.set_transport_state(TRANSPORT_STATE_BY_NOTE[note])
            if note == 0x35:
                self._osc_client.send_message(
                    RESOLUME_DISCONNECT_ALL_ADDRESS, 1
                )

        with self._link_state_lock:
            link = self._link
            connected = link is not None and link.num_peers > 0
        if connected and pressed:
            logging.info(
                "Ableton Link: %s",
                {
                    0x33: "Play",
                    0x34: "Pause",
                    0x35: "Stop and beat reset",
                }[note],
            )
        return connected

    def _set_callback(self, midi_input: Any, destination: Any) -> None:
        midi_input.set_callback(self._forward_to(destination))
        self._callback_inputs.append(midi_input)

    def _set_local_navigation_callback(self) -> None:
        def handle_navigation(event: tuple[list[int], float], _: object) -> None:
            message = event[0]
            note = message[1] if len(message) == 3 else None
            with self._state_lock:
                handled, translated = self.action_router.translate(message)
                if not handled:
                    handled, translated = self.action_router.translate_encoder(
                        message
                    )
            if handled:
                if translated is not None:
                    self.virtual_output.send_message(translated)
                if note in MODIFIER_NOTES:
                    self._refresh_modifier_leds()
                    self._refresh_action_key_leds()
                return

            if self._handle_track_control_button(message):
                return

            if (
                note == PATTERN_SONG_NOTE
                and len(message) == 3
                and message[0] & 0xF0 in (0x80, 0x90)
            ):
                return

            if (
                note in TRANSPORT_SHORTCUT_NOTES
                and len(message) == 3
                and message[0] & 0xF0 in (0x80, 0x90)
            ):
                pressed = (
                    message[0] & 0xF0 == 0x90 and message[2] > 0
                )
                handled = self._handle_link_transport(note, pressed)
                if not handled and note != 0x35:
                    self.virtual_output.send_message(message)
                return

            grid = getattr(self, "main_grid", None)
            if grid is not None and grid.handle_pad_message(message):
                return

            feedback = make_navigation_button_feedback(message)
            if feedback is not None:
                self._send_fire_output(feedback)
                if grid is not None and len(message) == 3:
                    command = message[0] & 0xF0
                    pressed = command == 0x90 and message[2] > 0
                    if (
                        grid.handle_navigation(message[1], pressed)
                        and pressed
                    ):
                        self._refresh_main_grid_leds()
                        self._refresh_track_control_leds()
                return
            self.virtual_output.send_message(message)

        self.fire_input.set_callback(handle_navigation)
        self._callback_inputs.append(self.fire_input)

    def _set_feedback_callback(self, midi_input: Any, destination: Any) -> None:
        def forward_feedback(event: tuple[list[int], float], _: object) -> None:
            message = event[0]
            translated = make_action_pad_feedback(message)
            if translated is not None:
                self._send_fire_output(translated)
                return
            grid = getattr(self, "main_grid", None)
            if grid is not None and grid.handles_pad_message(message):
                return
            if self._handle_local_feedback(message):
                return
            destination.send_message(message)

        midi_input.set_callback(forward_feedback)
        self._callback_inputs.append(midi_input)

    def start(self) -> None:
        try:
            self.fire_input.ignore_types(sysex=False, timing=True, active_sense=True)
            self.virtual_input.ignore_types(
                sysex=False, timing=True, active_sense=True
            )
            self._open(self.fire_input, self._fire_input_index)
            self._open(self.virtual_output, self._virtual_output_index)
            self._open(self.virtual_input, self._virtual_input_index)
            self._open(self.fire_output, self._fire_output_index)
            self._grid_leds_enabled = True
            self._set_local_navigation_callback()
            self._set_feedback_callback(self.virtual_input, self.fire_output)
            for controller in NAVIGATION_BUTTON_LED_CCS.values():
                self._send_fire_output([0xB0, controller, BUTTON_LED_IDLE_VALUE])
            self._refresh_modifier_leds()
            self._refresh_action_key_leds()
            self._send_fire_output([0xB0, PATTERN_SONG_LED_CC, 0])
            self._refresh_transport_leds()
            for note in sorted(ACTION_PAD_NOTES):
                initial_feedback = make_action_pad_feedback([0x90, note, 0])
                if initial_feedback is not None:
                    self._send_fire_output(initial_feedback)
            self._start_grid_threads()
            self._refresh_main_grid_leds()
            self._refresh_track_control_leds()
            self._link_thread = threading.Thread(
                target=self._run_link_indicator,
                name="pattern-song-link-led",
                daemon=True,
            )
            self._link_thread.start()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._grid_stop.set()
        self._websocket_client.close()
        for thread in (
            self._grid_websocket_thread,
            self._grid_render_thread,
        ):
            if thread is not None and thread.ident is not None:
                if thread is self._grid_websocket_thread:
                    thread.join(timeout=self._websocket_client.timeout + 1.0)
                    if thread.is_alive():
                        logging.warning(
                            "Resolume WebSocket thread did not stop "
                            "within the timeout"
                        )
                    continue
                thread.join()
        self._grid_websocket_thread = None
        self._grid_render_thread = None
        self._grid_leds_enabled = False
        self._thumbnail_executor.shutdown(wait=True, cancel_futures=True)

        self._link_stopping.set()
        with self._link_state_lock:
            if self._link_loop is not None and self._link_stop_event is not None:
                self._link_loop.call_soon_threadsafe(
                    self._link_stop_event.set
                )
        if self._link_thread is not None:
            self._link_thread.join()
            self._link_thread = None
        for midi_input in self._callback_inputs:
            midi_input.cancel_callback()
        for port in reversed(self._opened_ports):
            port.close_port()
        self._callback_inputs.clear()
        self._opened_ports.clear()
