"""Stream Resolume composition snapshots over a reconnecting WebSocket."""

import json
import logging
import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit, urlunsplit

import websocket

from config import (
    RESOLUME_WEBSOCKET_RECONNECT_INITIAL_SECONDS,
    RESOLUME_WEBSOCKET_RECONNECT_MAX_SECONDS,
)
from resolume_api import (
    CompositionSnapshot,
    ResolumeApiError,
    parse_composition_snapshot,
)


_COMPOSITION_WRAPPER_KEYS = ("composition", "value", "data", "payload")
_RECEIVE_TIMEOUT_SECONDS = 0.5
_CLOSE_TIMEOUT_SECONDS = 0.5
_STABLE_CONNECTION_SECONDS = 10.0


def _find_composition(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    if "columns" in value and "layers" in value:
        return value

    for key in _COMPOSITION_WRAPPER_KEYS:
        composition = _find_composition(value.get(key))
        if composition is not None:
            return composition
    return None


def parse_composition_message(
    message: str | bytes,
) -> CompositionSnapshot | None:
    payload = json.loads(message)
    composition = _find_composition(payload)
    if composition is None:
        return None
    return parse_composition_snapshot(composition)


class ResolumeWebSocketClient:
    def __init__(self, api_base_url: str, timeout: float) -> None:
        parsed_url = urlsplit(api_base_url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            raise ValueError(f"Invalid Resolume API URL: {api_base_url}")
        if timeout <= 0:
            raise ValueError("Resolume WebSocket timeout must be greater than 0")

        websocket_scheme = "wss" if parsed_url.scheme == "https" else "ws"
        self.url = urlunsplit(
            (
                websocket_scheme,
                parsed_url.netloc,
                parsed_url.path,
                "",
                "",
            )
        )
        self.timeout = timeout
        self._connection_lock = threading.Lock()
        self._connection: websocket.WebSocket | None = None

    def close(self) -> None:
        with self._connection_lock:
            connection = self._connection
        if connection is not None:
            try:
                connection.shutdown()
            except (websocket.WebSocketException, OSError) as error:
                logging.debug(
                    "Failed to stop Resolume WebSocket: %s", error
                )

    def run(
        self,
        stop_event: threading.Event,
        snapshot_callback: Callable[[CompositionSnapshot], None],
    ) -> None:
        retry_delay = RESOLUME_WEBSOCKET_RECONNECT_INITIAL_SECONDS
        last_error: str | None = None
        connected_once = False

        while not stop_event.is_set():
            connection: websocket.WebSocket | None = None
            connected_at: float | None = None
            try:
                connection = websocket.create_connection(
                    self.url,
                    timeout=self.timeout,
                    enable_multithread=True,
                )
                with self._connection_lock:
                    self._connection = connection
                connection.settimeout(_RECEIVE_TIMEOUT_SECONDS)
                connected_at = time.monotonic()
                if not connected_once:
                    logging.info("Connected to Resolume WebSocket: %s", self.url)
                    connected_once = True

                while not stop_event.is_set():
                    try:
                        message = connection.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not message:
                        raise websocket.WebSocketConnectionClosedException(
                            "Resolume closed the WebSocket connection"
                        )

                    snapshot = parse_composition_message(message)
                    if last_error is not None:
                        logging.info("Resolume WebSocket connection restored")
                        last_error = None
                    if snapshot is not None:
                        snapshot_callback(snapshot)
            except (
                websocket.WebSocketException,
                OSError,
                TimeoutError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                ResolumeApiError,
            ) as error:
                if not stop_event.is_set():
                    message = str(error)
                    if message != last_error:
                        logging.warning(
                            "Resolume WebSocket: %s; retrying in %.1f s",
                            error,
                            retry_delay,
                        )
                    last_error = message
            finally:
                if connection is not None:
                    with self._connection_lock:
                        if self._connection is connection:
                            self._connection = None
                    try:
                        if stop_event.is_set():
                            connection.shutdown()
                        else:
                            connection.close(timeout=_CLOSE_TIMEOUT_SECONDS)
                    except (websocket.WebSocketException, OSError) as error:
                        logging.debug(
                            "Failed to close Resolume WebSocket: %s", error
                        )

            if stop_event.is_set():
                break
            if (
                connected_at is not None
                and time.monotonic() - connected_at
                >= _STABLE_CONNECTION_SECONDS
            ):
                retry_delay = RESOLUME_WEBSOCKET_RECONNECT_INITIAL_SECONDS
            stop_event.wait(retry_delay)
            retry_delay = min(
                retry_delay * 2,
                RESOLUME_WEBSOCKET_RECONNECT_MAX_SECONDS,
            )
