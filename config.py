"""Shared MIDI mappings, OSC addresses, and grid configuration."""

import re
from typing import Literal


CONNECTED_CLIP_ADDRESS = re.compile(
    r"^/composition/layers/(\d+)/clips/(\d+)/connected$"
)
CONNECTED_COLUMN_ADDRESS = re.compile(
    r"^/composition/columns/(\d+)/connected$"
)


def parse_osc_clip_connection_state(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if not isinstance(value, (int, float)):
        return None
    if value in (0, 1, 2):
        return False
    if value in (3, 4):
        return True
    return None


ACTION_PAD_NOTES = frozenset(
    54 + row * 16 + column
    for row in range(4)
    for column in range(12, 16)
)


BOTTOM_ACTION_PAD_NOTES = frozenset(
    54 + 3 * 16 + column for column in range(12, 16)
)


ACTION_PAD_COLORS = {
    note: (194, 37, 150) for note in ACTION_PAD_NOTES
}

ACTION_PAD_COLORS.update(
    {note: (129, 176, 53) for note in BOTTOM_ACTION_PAD_NOTES}
)

ACTION_PAD_MIN_BRIGHTNESS = 0.2


ACTION_PAD_MAX_BRIGHTNESS = 0.8


MAX_GRID_LAYERS = 20


MAX_GRID_COLUMNS = 128


GRID_ACTIVE_FADE_PERIOD_SECONDS = 0.6


GRID_RENDER_INTERVAL_SECONDS = 0.05


GRID_THUMBNAIL_WORKERS = 6


GRID_EMPTY_COLOR = (78, 78, 77)


GRID_COLUMN_COLORS = (
    (0, 178, 133),
    (0, 119, 175),
)


GRID_EMPTY_BRIGHTNESS = 0.2


GRID_CONTENT_BRIGHTNESS = 0.75


GRID_COLUMN_BRIGHTNESS = 0.75


GRID_ACTIVE_MIN_BRIGHTNESS = 0.2


RESOLUME_REST_HOST = "127.0.0.1"


RESOLUME_REST_PORT = 8080


RESOLUME_REST_TIMEOUT_SECONDS = 3.0


RESOLUME_TEMPO_POLL_INTERVAL_SECONDS = 2.0


RESOLUME_WEBSOCKET_RECONNECT_INITIAL_SECONDS = 0.5


RESOLUME_WEBSOCKET_RECONNECT_MAX_SECONDS = 15.0


NAVIGATION_BUTTON_LED_CCS = {
    0x1F: 31,
    0x20: 32,
    0x21: 33,
    0x22: 34,
    0x23: 35,
}


BROWSER_BUTTON_NOTE = 0x21


BROWSER_BUTTON_LED_CC = NAVIGATION_BUTTON_LED_CCS[BROWSER_BUTTON_NOTE]


BROWSER_COLOR_MODE_LED_VALUES = (1, 2, 3, 4)


TRACK_CONTROL_BUTTON_NOTES = tuple(range(0x24, 0x28))


TRACK_CONTROL_BUTTON_LED_CCS = tuple(range(0x24, 0x28))


TRACK_ACTIVITY_LED_CCS = tuple(range(0x28, 0x2C))


TRACK_CONTROL_LED_CCS = frozenset(
    (*TRACK_CONTROL_BUTTON_LED_CCS, *TRACK_ACTIVITY_LED_CCS)
)


TRACK_ENABLED_LED_VALUE = 2


TRACK_ACTIVITY_LED_OFF_VALUE = 0


TRACK_BYPASSED_LED_VALUE = 3


TRACK_PLAYING_LED_VALUE = 4


LAYERED_ACTION_NOTES = (0x2C, 0x2D, 0x2E, 0x2F)


SHIFT_NOTE = 0x30


ALT_NOTE = 0x31


PATTERN_SONG_NOTE = 0x32


MODIFIER_NOTES = frozenset((SHIFT_NOTE, ALT_NOTE))


ROTARY_ENCODER_INPUT_CCS = (0x10, 0x11, 0x12, 0x13)


ROTARY_ENCODER_OUTPUT_FIRST_CC = 1


ACTION_OUTPUT_FIRST_NOTE = 0x20


ACTION_OUTPUT_NOTE_COUNT = len(LAYERED_ACTION_NOTES) * 3


ACTION_KEY_LED_CCS = tuple(range(44, 48))


SHIFT_LED_CC = 48


ALT_LED_CC = 49


PATTERN_SONG_LED_CC = 50


RESOLUME_COMPOSITION_BYPASSED_ADDRESS = "/composition/bypassed"


RESOLUME_LAYER_BYPASSED_ADDRESS = re.compile(
    r"^/composition/layers/(\d+)/bypassed$"
)


RESOLUME_LAYER_BYPASSED_ADDRESS_TEMPLATE = (
    "/composition/layers/{layer}/bypassed"
)


TransportState = Literal["playing", "paused", "stopped"]


TRANSPORT_LED_LEVELS = {
    0x33: (51, 1, 3),
    0x34: (52, 1, 3),
    0x35: (53, 1, 3),
}


TRANSPORT_STATE_BY_NOTE: dict[int, TransportState] = {
    0x33: "playing",
    0x34: "paused",
    0x35: "stopped",
}

TRANSPORT_VALUE_BY_NOTE = {
    0x33: 0,
    0x34: 1,
    0x35: 2,
}

TRANSPORT_STATE_BY_VALUE: dict[int, TransportState] = {
    0: "playing",
    1: "paused",
    2: "stopped",
}


TRANSPORT_SHORTCUT_NOTES = frozenset(TRANSPORT_LED_LEVELS)


TEMPO_TRANSPORT_ADDRESS = "/composition/tempocontroller/play"


TEMPO_PAUSE_ADDRESS = "/composition/tempocontroller/pause"


ACTION_KEY_LED_LEVELS = {
    0: (2, 4),
    1: (1, 3),
    2: (2, 4),
}


BUTTON_LED_IDLE_VALUE = 2


BUTTON_LED_PRESSED_VALUE = 1


BUTTON_LED_TEST_CONTROLLERS = (
    ("Step", 44),
    ("Note", 45),
    ("Drum", 46),
    ("Perform", 47),
    ("Shift", 48),
    ("Alt", 49),
    ("Pattern/Song", 50),
    ("Browser / Color Mode", 33),
    ("Play", 51),
    ("Stop", 52),
    ("Rec", 53),
)


OSC_STATUS_PATTERNS = (
    CONNECTED_CLIP_ADDRESS,
    CONNECTED_COLUMN_ADDRESS,
    re.compile(r"^/composition/columns/\d+/selected$"),
    re.compile(r"^/composition/layers/\d+/selected$"),
    RESOLUME_LAYER_BYPASSED_ADDRESS,
    re.compile(r"^/composition/tempocontroller/(?:play|pause|tempo)$"),
)


OSC_STATUS_ADDRESSES = {
    RESOLUME_COMPOSITION_BYPASSED_ADDRESS,
    "/composition/connectnextcolumn",
    "/composition/connectprevcolumn",
    "/composition/connectspecificcolumn",
}


TEMPO_ADDRESS = "/composition/tempocontroller/tempo"
