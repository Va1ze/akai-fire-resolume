"""MIDI port utilities, button feedback, and modifier-based routing."""

import logging
import re
import time
from collections.abc import Sequence

import rtmidi

from config import (
    ACTION_OUTPUT_FIRST_NOTE,
    ACTION_PAD_COLORS,
    ACTION_PAD_MAX_BRIGHTNESS,
    ACTION_PAD_MIN_BRIGHTNESS,
    ACTION_PAD_NOTES,
    ALT_NOTE,
    BROWSER_BUTTON_NOTE,
    BUTTON_LED_IDLE_VALUE,
    BUTTON_LED_PRESSED_VALUE,
    BUTTON_LED_TEST_CONTROLLERS,
    LAYERED_ACTION_NOTES,
    MODIFIER_NOTES,
    NAVIGATION_BUTTON_LED_CCS,
    PATTERN_SONG_NOTE,
    ROTARY_ENCODER_INPUT_CCS,
    ROTARY_ENCODER_OUTPUT_FIRST_CC,
    SHIFT_NOTE,
    TRANSPORT_LED_LEVELS,
)


def make_action_pad_feedback(message: Sequence[int]) -> list[int] | None:
    if len(message) != 3:
        return None

    status, note, velocity = message
    command = status & 0xF0
    if note not in ACTION_PAD_NOTES or command not in (0x80, 0x90):
        return None

    if command == 0x80:
        velocity = 0
    velocity = min(max(velocity, 0), 127)
    brightness = ACTION_PAD_MIN_BRIGHTNESS + (
        ACTION_PAD_MAX_BRIGHTNESS - ACTION_PAD_MIN_BRIGHTNESS
    ) * velocity / 127
    red, green, blue = ACTION_PAD_COLORS[note]
    rgb = [
        round(channel * brightness * 127 / 255)
        for channel in (red, green, blue)
    ]
    pad_index = note - 54
    return [
        0xF0,
        0x47,
        0x7F,
        0x43,
        0x65,
        0x00,
        0x04,
        pad_index,
        *rgb,
        0xF7,
    ]


def make_navigation_button_feedback(
    message: Sequence[int],
) -> list[int] | None:
    if len(message) != 3:
        return None

    status, note, velocity = message
    command = status & 0xF0
    controller = NAVIGATION_BUTTON_LED_CCS.get(note)
    if controller is None or command not in (0x80, 0x90):
        return None
    if note == BROWSER_BUTTON_NOTE:
        return None

    pressed = command == 0x90 and velocity > 0
    value = BUTTON_LED_PRESSED_VALUE if pressed else BUTTON_LED_IDLE_VALUE
    return [0xB0, controller, value]


def make_transport_button_feedback(
    message: Sequence[int],
) -> tuple[bool, list[int] | None]:
    if len(message) != 3:
        return False, None

    status, note, velocity = message
    command = status & 0xF0
    if command not in (0x80, 0x90):
        return False, None
    if note == PATTERN_SONG_NOTE:
        return True, None

    led = TRANSPORT_LED_LEVELS.get(note)
    if led is None:
        return False, None

    controller, inactive_value, active_value = led
    active = command == 0x90 and velocity > 0
    value = active_value if active else inactive_value
    return True, [0xB0, controller, value]


class ModifierActionRouter:
    def __init__(self) -> None:
        self._pressed_modifiers: set[int] = set()
        self._held_action_notes: dict[int, int] = {}

    @property
    def active_bank(self) -> int | None:
        if len(self._pressed_modifiers) == 2:
            return None
        if SHIFT_NOTE in self._pressed_modifiers:
            return 1
        if ALT_NOTE in self._pressed_modifiers:
            return 2
        return 0

    def is_modifier_pressed(self, note: int) -> bool:
        return note in self._pressed_modifiers

    def translate(
        self, message: Sequence[int]
    ) -> tuple[bool, list[int] | None]:
        if len(message) != 3:
            return False, None

        status, note, velocity = message
        command = status & 0xF0
        if command not in (0x80, 0x90):
            return False, None

        pressed = command == 0x90 and velocity > 0
        if note in MODIFIER_NOTES:
            if pressed:
                self._pressed_modifiers.add(note)
            else:
                self._pressed_modifiers.discard(note)
            return True, None

        if note not in LAYERED_ACTION_NOTES:
            return False, None

        if pressed:
            if len(self._pressed_modifiers) == 2:
                return True, None

            bank = self.active_bank
            if bank is None:
                return True, None
            bank_offset = 4 * bank
            action_index = LAYERED_ACTION_NOTES.index(note)
            output_note = ACTION_OUTPUT_FIRST_NOTE + bank_offset + action_index
            self._held_action_notes[note] = output_note
            return True, [status, output_note, velocity]

        output_note = self._held_action_notes.pop(note, None)
        if output_note is None:
            return True, None
        return True, [status, output_note, velocity]

    def translate_encoder(
        self, message: Sequence[int]
    ) -> tuple[bool, list[int] | None]:
        if len(message) != 3:
            return False, None

        status, controller, value = message
        if status & 0xF0 != 0xB0 or controller not in ROTARY_ENCODER_INPUT_CCS:
            return False, None

        bank = self.active_bank
        if bank is None:
            return True, None

        encoder_index = ROTARY_ENCODER_INPUT_CCS.index(controller)
        output_controller = (
            ROTARY_ENCODER_OUTPUT_FIRST_CC
            + bank * len(ROTARY_ENCODER_INPUT_CCS)
            + encoder_index
        )
        return True, [status, output_controller, value]


def wait_for_shutdown_request() -> None:
    while True:
        time.sleep(0.2)


def find_port_index(ports: Sequence[str], selector: str, label: str) -> int:
    needle = selector.strip().casefold()
    matches = [
        index for index, name in enumerate(ports) if needle in name.casefold()
    ]
    if not needle or len(matches) != 1:
        available = ", ".join(ports) if ports else "<no MIDI ports available>"
        reason = "empty selector" if not needle else (
            "not found" if not matches else "ambiguous"
        )
        raise ValueError(
            f"MIDI port selector for {label!r} is {reason}: {selector!r}. "
            f"Available ports: {available}"
        )
    return matches[0]


def normalized_midi_port_name(name: str) -> str:
    return re.sub(r"\s+\d+$", "", name).casefold()


def require_separate_virtual_ports(input_name: str, output_name: str) -> None:
    if normalized_midi_port_name(input_name) == normalized_midi_port_name(
        output_name
    ):
        raise ValueError(
            "Create two separate loopMIDI ports for MIDI feedback: "
            "one for Fire -> Resolume and one for Resolume -> Fire."
        )


def list_midi_ports() -> None:
    midi_in_type = getattr(rtmidi, "MidiIn")
    midi_out_type = getattr(rtmidi, "MidiOut")
    midi_in = midi_in_type()
    midi_out = midi_out_type()

    print("MIDI IN:")
    for index, name in enumerate(midi_in.get_ports()):
        print(f"  [{index}] {name}")
    print("MIDI OUT:")
    for index, name in enumerate(midi_out.get_ports()):
        print(f"  [{index}] {name}")


def test_button_leds(output_selector: str) -> None:
    midi_out_type = getattr(rtmidi, "MidiOut")
    midi_output = midi_out_type()
    port_index = find_port_index(
        midi_output.get_ports(), output_selector, "Akai Fire OUT"
    )
    midi_output.open_port(port_index)
    try:
        print(
            "LED test: values 1-5, 0.5 seconds each; "
            "tested indicators will be turned off at the end."
        )
        for label, controller in BUTTON_LED_TEST_CONTROLLERS:
            print(f"{label} (CC {controller}):", flush=True)
            for value in range(1, 6):
                print(f"  value {value}", flush=True)
                midi_output.send_message([0xB0, controller, value])
                time.sleep(0.5)
            midi_output.send_message([0xB0, controller, 0])
    finally:
        try:
            for _, controller in BUTTON_LED_TEST_CONTROLLERS:
                midi_output.send_message([0xB0, controller, 0])
        finally:
            midi_output.close_port()


def format_midi_message(message: Sequence[int]) -> str:
    return " ".join(f"{byte:02X}" for byte in message)


def monitor_midi(input_selector: str) -> None:
    midi_in_type = getattr(rtmidi, "MidiIn")
    midi_input = midi_in_type()
    port_index = find_port_index(
        midi_input.get_ports(), input_selector, "Akai Fire IN"
    )
    midi_input.ignore_types(sysex=False, timing=True, active_sense=True)
    midi_input.open_port(port_index)
    callback_started = False
    try:
        def log_message(event: tuple[list[int], float], _: object) -> None:
            logging.info("MIDI IN: %s", format_midi_message(event[0]))

        midi_input.set_callback(log_message)
        callback_started = True
        logging.info("Press Fire buttons; press Ctrl+C to exit.")
        wait_for_shutdown_request()
    except KeyboardInterrupt:
        logging.info("Stopping MIDI monitor...")
    finally:
        if callback_started:
            midi_input.cancel_callback()
        midi_input.close_port()
