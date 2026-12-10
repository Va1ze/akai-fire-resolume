"""Receive Resolume OSC state and update transport and grid callbacks."""

import logging
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pythonosc import dispatcher, osc_server

from config import (
    CONNECTED_COLUMN_ADDRESS,
    CONNECTED_CLIP_ADDRESS,
    OSC_STATUS_ADDRESSES,
    OSC_STATUS_PATTERNS,
    RESOLUME_COMPOSITION_BYPASSED_ADDRESS,
    RESOLUME_LAYER_BYPASSED_ADDRESS,
    TEMPO_ADDRESS,
    TEMPO_PAUSE_ADDRESS,
    TEMPO_TRANSPORT_ADDRESS,
    TRANSPORT_STATE_BY_VALUE,
    TransportState,
    parse_osc_clip_connection_state,
)

def is_relevant_osc_address(address: str) -> bool:
    return address in OSC_STATUS_ADDRESSES or any(
        pattern.fullmatch(address) for pattern in OSC_STATUS_PATTERNS
    )


def is_grid_state_osc_address(address: str) -> bool:
    return (
        address == RESOLUME_COMPOSITION_BYPASSED_ADDRESS
        or CONNECTED_COLUMN_ADDRESS.fullmatch(address) is not None
        or CONNECTED_CLIP_ADDRESS.fullmatch(address) is not None
        or RESOLUME_LAYER_BYPASSED_ADDRESS.fullmatch(address) is not None
    )


@dataclass
class CompositionState:
    connected_clips: set[tuple[int, int]] = field(default_factory=set)
    tempo_bpm: float | None = None
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False
    )

    def update(self, address: str, arguments: tuple[object, ...]) -> bool | None:
        match = CONNECTED_CLIP_ADDRESS.fullmatch(address)
        if match is None or len(arguments) != 1:
            return None

        connected = parse_osc_clip_connection_state(arguments[0])
        if connected is None:
            return None

        layer_id = int(match.group(1))
        clip = (layer_id, int(match.group(2)))
        with self._lock:
            if connected:
                self.connected_clips = {
                    connected_clip
                    for connected_clip in self.connected_clips
                    if connected_clip[0] != layer_id
                }
                self.connected_clips.add(clip)
            else:
                self.connected_clips.discard(clip)
        return connected

    @property
    def has_connected_clips(self) -> bool:
        with self._lock:
            return bool(self.connected_clips)

    def update_tempo(
        self, address: str, arguments: tuple[object, ...]
    ) -> float | None:
        if address != TEMPO_ADDRESS or len(arguments) != 1:
            return None

        value = arguments[0]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        bpm = float(value)
        if not math.isfinite(bpm) or not 1 <= bpm <= 1000:
            return None

        with self._lock:
            self.tempo_bpm = bpm
        return bpm


class OscMonitor:
    def __init__(
        self,
        verbose: bool = False,
        tempo_callback: Callable[[float], None] | None = None,
        transport_callback: Callable[[TransportState], None] | None = None,
        grid_state_callback: (
            Callable[[str, tuple[object, ...]], None] | None
        ) = None,
    ) -> None:
        self.state = CompositionState()
        self.verbose = verbose
        self.tempo_callback = tempo_callback
        self.transport_callback = transport_callback
        self.grid_state_callback = grid_state_callback

    def handle_message(
        self,
        client_address: tuple[str, int],
        address: str,
        *arguments: object,
    ) -> None:
        if (
            self.grid_state_callback is not None
            and is_grid_state_osc_address(address)
        ):
            self.grid_state_callback(address, arguments)

        connected = self.state.update(address, arguments)
        bpm = self.state.update_tempo(address, arguments)
        if bpm is not None and self.tempo_callback is not None:
            self.tempo_callback(bpm)
        transport_state: TransportState | None = None
        if (
            address == TEMPO_TRANSPORT_ADDRESS
            and len(arguments) == 1
            and isinstance(arguments[0], int)
            and not isinstance(arguments[0], bool)
        ):
            transport_state = TRANSPORT_STATE_BY_VALUE.get(arguments[0])
        elif connected is True:
            transport_state = "playing"
        elif connected is False and not self.state.has_connected_clips:
            transport_state = "stopped"
        elif (
            address == TEMPO_PAUSE_ADDRESS
            and len(arguments) == 1
            and isinstance(arguments[0], (bool, int, float))
            and arguments[0] in (0, 1)
        ):
            transport_state = "paused" if bool(arguments[0]) else "playing"
        if transport_state is not None and self.transport_callback is not None:
            self.transport_callback(transport_state)
        if not self.verbose and not is_relevant_osc_address(address):
            return
        if connected is not None:
            logging.info(
                "OSC %s %s %s (connected=%s)",
                client_address,
                address,
                arguments,
                connected,
            )
        elif bpm is not None:
            logging.info(
                "OSC %s %s %.2f BPM",
                client_address,
                address,
                bpm,
            )
        else:
            logging.info("OSC %s %s %s", client_address, address, arguments)


def create_osc_server(host: str, port: int, monitor: OscMonitor) -> Any:
    osc_dispatcher = dispatcher.Dispatcher()
    osc_dispatcher.set_default_handler(
        monitor.handle_message, needs_reply_address=True
    )
    return osc_server.BlockingOSCUDPServer((host, port), osc_dispatcher)
