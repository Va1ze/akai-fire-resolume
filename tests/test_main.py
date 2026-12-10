import json
import unittest
import threading
from io import BytesIO
from collections.abc import Callable
from unittest.mock import Mock, call, patch

from PIL import Image
from pythonosc.osc_server import BlockingOSCUDPServer
import websocket

from clip_colors import (
    ALGORITHMS,
    ClipColorExtractionError,
    active_algorithm_index,
    active_algorithm_name,
    cycle_algorithm,
    dominant_rgb_from_image,
)
from bridge import MidiBridge
from config import MAX_GRID_COLUMNS, MAX_GRID_LAYERS
from grid import MainClipGrid
from main import parse_args
from midi import (
    ModifierActionRouter,
    find_port_index,
    format_midi_message,
    make_action_pad_feedback,
    make_navigation_button_feedback,
    make_transport_button_feedback,
    require_separate_virtual_ports,
)
from osc import (
    CompositionState,
    OscMonitor,
    create_osc_server,
    is_grid_state_osc_address,
    is_relevant_osc_address,
)
from resolume_api import (
    ClipSnapshot,
    CompositionSnapshot,
    ResolumeApiError,
    ResolumeRestClient,
    parse_composition_snapshot,
)
from resolume_websocket import (
    ResolumeWebSocketClient,
    parse_composition_message,
)


class FindPortIndexTests(unittest.TestCase):
    def test_selects_case_insensitive_unique_substring(self) -> None:
        self.assertEqual(
            find_port_index(
                ["Other Device", "MIDIIN2 (Akai Fire)"], "akai fire", "Fire"
            ),
            1,
        )

    def test_rejects_missing_or_ambiguous_selector(self) -> None:
        with self.assertRaisesRegex(ValueError, "not found"):
            find_port_index(["Device A"], "Device B", "Fire")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            find_port_index(["Fire IN", "Fire OUT"], "Fire", "Fire")

    def test_virtual_feedback_ports_must_be_distinct(self) -> None:
        with self.assertRaisesRegex(ValueError, "two separate loopMIDI ports"):
            require_separate_virtual_ports(
                "AkaiFire_Virtual 0", "AkaiFire_Virtual 1"
            )
        require_separate_virtual_ports(
            "AkaiFire_to_Resolume 0", "Resolume_to_AkaiFire 1"
        )

    def test_button_led_diagnostic_has_a_dedicated_option(self) -> None:
        self.assertTrue(parse_args(["--test-button-leds"]).test_button_leds)

    def test_resolume_rest_api_options_have_defaults_and_overrides(self) -> None:
        defaults = parse_args([])
        self.assertEqual(defaults.resolume_rest_host, "127.0.0.1")
        self.assertEqual(defaults.resolume_rest_port, 8080)
        self.assertEqual(
            parse_args(
                ["--resolume-rest-host", "192.168.1.5",
                 "--resolume-rest-port", "8090"]
            ).resolume_rest_host,
            "192.168.1.5",
        )
        self.assertEqual(
            parse_args(["--resolume-rest-port", "8090"]).resolume_rest_port,
            8090,
        )


class ResolumeApiTests(unittest.TestCase):
    @staticmethod
    def _composition(
        columns: int = 2,
        layers: int = 2,
    ) -> dict[str, object]:
        return {
            "bypassed": {"value": False},
            "columns": [
                {"clipconnected": {"value": column == 2}}
                for column in range(1, columns + 1)
            ],
            "layers": [
                {
                    "bypassed": {"value": False},
                    "active_clip": (
                        {"id": layer * 10 + 2} if layer == 1 else None
                    ),
                    "clips": [
                        {
                            "id": layer * 10 + column,
                            "thumbnail": {
                                "is_default": column == 1,
                                "last_update": f"{layer}-{column}",
                            },
                        }
                        for column in range(1, columns + 1)
                    ],
                }
                for layer in range(1, layers + 1)
            ],
        }

    def test_parses_dimensions_active_slots_and_thumbnail_metadata(self) -> None:
        snapshot = parse_composition_snapshot(self._composition())

        self.assertEqual((snapshot.columns, snapshot.layers), (2, 2))
        self.assertEqual(snapshot.active_columns, frozenset({2}))
        self.assertFalse(snapshot.composition_bypassed)
        self.assertEqual(snapshot.bypassed_layers, frozenset())
        self.assertEqual(
            snapshot.clips[(1, 1)],
            ClipSnapshot(11, False, False, "1-1"),
        )
        self.assertEqual(
            snapshot.clips[(1, 2)],
            ClipSnapshot(12, True, True, "1-2"),
        )

    def test_extracts_tempo_value_and_parameter_id_from_composition(self) -> None:
        composition = self._composition()
        composition["tempocontroller"] = {
            "tempo": {"id": 123456, "value": 128.5},
            "play_state": {"value": "Play"},
        }

        snapshot = parse_composition_snapshot(composition)

        self.assertEqual(snapshot.tempo_bpm, 128.5)
        self.assertEqual(snapshot.tempo_parameter_id, 123456)
        self.assertEqual(snapshot.transport_state, "playing")

    def test_reads_tempo_from_parameter_endpoint(self) -> None:
        client = ResolumeRestClient()
        with patch.object(
            client,
            "_get_bytes",
            return_value=b'{"id":123456,"value":128.5}',
        ) as get_bytes:
            self.assertEqual(client.get_tempo_bpm(123456), 128.5)

        get_bytes.assert_called_once_with(
            "/parameter/by-id/123456", "application/json", 8 * 1024
        )

    def test_caps_api_dimensions_and_protects_zero_sizes(self) -> None:
        with self.assertLogs(level="WARNING"):
            oversized = parse_composition_snapshot(
                self._composition(MAX_GRID_COLUMNS + 1, MAX_GRID_LAYERS + 1)
            )
        self.assertEqual(
            (oversized.columns, oversized.layers),
            (MAX_GRID_COLUMNS, MAX_GRID_LAYERS),
        )

        with self.assertLogs(level="WARNING"):
            empty = parse_composition_snapshot(
                {
                    "bypassed": {"value": False},
                    "columns": [],
                    "layers": [],
                }
            )
        self.assertEqual((empty.columns, empty.layers), (1, 1))

    def test_rejects_malformed_required_rest_fields(self) -> None:
        with self.assertRaisesRegex(ResolumeApiError, "clipconnected"):
            parse_composition_snapshot(
                {
                    "bypassed": {"value": False},
                    "columns": [{}],
                    "layers": [
                        {
                            "bypassed": {"value": False},
                            "active_clip": None,
                            "clips": [],
                        }
                    ],
                }
            )

    def test_parses_composition_and_layer_bypass_states(self) -> None:
        composition = self._composition()
        composition["bypassed"] = {"value": True}
        layers = composition["layers"]
        if not isinstance(layers, list):
            self.fail("fixture layers must be a list")
        layer = layers[1]
        if not isinstance(layer, dict):
            self.fail("fixture layer must be an object")
        layer["bypassed"] = {"value": True}

        snapshot = parse_composition_snapshot(composition)

        self.assertTrue(snapshot.composition_bypassed)
        self.assertEqual(snapshot.bypassed_layers, frozenset({2}))

    def test_dominant_thumbnail_color_is_extracted(self) -> None:
        image = Image.new("RGB", (20, 20), (12, 180, 90))
        buffer = BytesIO()
        image.save(buffer, format="PNG")

        self.assertEqual(
            dominant_rgb_from_image(buffer.getvalue()),
            (12, 180, 90),
        )

    def test_color_algorithms_cycle_and_return_to_default(self) -> None:
        self.assertEqual(active_algorithm_name(), "Vibrant")
        self.assertEqual(active_algorithm_index(), 1)
        names = [cycle_algorithm() for _ in range(len(ALGORITHMS))]
        self.assertEqual(
            names,
            ["Bright region", "Lift dominant", "Oklab cluster", "Vibrant"],
        )
        self.assertEqual(active_algorithm_index(), 1)

    def test_rejects_invalid_thumbnail_image_data(self) -> None:
        with self.assertRaisesRegex(ClipColorExtractionError, "Could not process"):
            dominant_rgb_from_image(b"not an image")

    def test_prefers_saturated_subject_to_dark_preview_background(self) -> None:
        image = Image.new("RGB", (96, 96), (0, 0, 0))
        image.paste((20, 130, 220), (18, 18, 78, 78))
        buffer = BytesIO()
        image.save(buffer, format="PNG")

        self.assertEqual(
            dominant_rgb_from_image(buffer.getvalue()),
            (20, 130, 220),
        )

    def test_center_content_outweighs_thumbnail_frame_color(self) -> None:
        image = Image.new("RGB", (100, 100), (220, 30, 30))
        image.paste((20, 180, 60), (10, 10, 90, 90))
        buffer = BytesIO()
        image.save(buffer, format="PNG")

        color = dominant_rgb_from_image(buffer.getvalue())
        self.assertLessEqual(
            max(abs(actual - expected) for actual, expected in zip(
                color, (20, 180, 60)
            )),
            4,
        )

    def test_websocket_parser_accepts_initial_and_wrapped_composition(self) -> None:
        composition = self._composition()

        initial = parse_composition_message(json.dumps(composition))
        update = parse_composition_message(
            json.dumps(
                {"type": "composition_update", "payload": composition}
            )
        )

        assert initial is not None
        assert update is not None
        self.assertEqual(initial.columns, 2)
        self.assertEqual(update.layers, 2)

    def test_websocket_parser_ignores_non_composition_messages(self) -> None:
        self.assertIsNone(
            parse_composition_message(
                '{"type":"sources_update","value":[]}'
            )
        )

    def test_websocket_close_interrupts_a_blocked_receive(self) -> None:
        connection = Mock()
        receive_started = threading.Event()
        socket_shutdown = threading.Event()

        def receive() -> None:
            receive_started.set()
            socket_shutdown.wait()
            raise websocket.WebSocketConnectionClosedException("closed")

        connection.recv.side_effect = receive
        connection.shutdown.side_effect = socket_shutdown.set
        client = ResolumeWebSocketClient("http://127.0.0.1:8080/api/v1", 1.0)
        stop_event = threading.Event()
        thread = threading.Thread(
            target=client.run, args=(stop_event, Mock()), daemon=True
        )

        with patch(
            "resolume_websocket.websocket.create_connection",
            return_value=connection,
        ):
            thread.start()
            self.assertTrue(receive_started.wait(timeout=1))
            stop_event.set()
            client.close()
            thread.join(timeout=1)

        self.assertFalse(thread.is_alive())
        connection.shutdown.assert_called()


class MainClipGridTests(unittest.TestCase):
    def setUp(self) -> None:
        self.osc_messages: list[tuple[str, int]] = []
        self.grid = MainClipGrid(
            20,
            8,
            lambda address, value: self.osc_messages.append((address, value)),
        )

    def test_pad_rows_trigger_columns_and_expected_layers(self) -> None:
        self.assertTrue(self.grid.handle_pad_message([0x90, 0x36, 127]))
        self.assertTrue(self.grid.handle_pad_message([0x90, 0x46, 127]))
        self.assertTrue(self.grid.handle_pad_message([0x90, 0x66, 127]))
        self.assertTrue(self.grid.handle_pad_message([0x80, 0x36, 0]))

        self.assertEqual(
            self.osc_messages,
            [
                ("/composition/columns/1/connect", 1),
                ("/composition/layers/3/clips/1/connect", 1),
                ("/composition/layers/1/clips/1/connect", 1),
            ],
        )

    def test_scrolls_by_four_columns_and_one_layer_with_bounds(self) -> None:
        for _ in range(2):
            self.assertTrue(self.grid.handle_navigation(0x23, True))
        self.assertEqual(self.grid.column_offset, 2)
        self.assertFalse(self.grid.handle_navigation(0x23, True))
        while self.grid.advance_column_scroll():
            pass
        self.assertEqual(self.grid.column_offset, 8)

        for _ in range(5):
            self.assertTrue(self.grid.handle_navigation(0x1F, True))
        self.assertEqual(self.grid.layer_offset, 5)
        self.assertFalse(self.grid.handle_navigation(0x1F, True))
        self.assertEqual(self.grid.layer_offset, 5)
        self.grid.handle_navigation(0x1F, False)

        self.grid.handle_navigation(0x22, True)
        self.grid.handle_navigation(0x20, True)
        while self.grid.advance_column_scroll():
            pass
        self.assertEqual((self.grid.column_offset, self.grid.layer_offset), (4, 4))

    def test_column_scroll_animates_one_step_and_delays_preview_requests(self) -> None:
        self.grid.update_snapshot(
            CompositionSnapshot(
                columns=20,
                layers=8,
                active_columns=frozenset(),
                clips={(3, 5): ClipSnapshot(35, True, False, "5")},
            )
        )

        self.assertTrue(self.grid.handle_navigation(0x23, True))
        self.assertEqual(self.grid.column_offset, 1)
        self.assertEqual(self.grid.visible_thumbnail_requests(), [])

        offsets = [self.grid.column_offset]
        while self.grid.advance_column_scroll():
            offsets.append(self.grid.column_offset)

        self.assertEqual(offsets, [1, 2, 3, 4])
        self.assertEqual(
            self.grid.visible_thumbnail_requests(),
            [(3, 5, 35, "5")],
        )

    def test_ignores_out_of_range_cells_and_maps_visible_feedback(self) -> None:
        grid = MainClipGrid(
            2,
            2,
            lambda address, value: self.osc_messages.append((address, value)),
        )
        self.assertTrue(grid.handle_pad_message([0x90, 0x38, 127]))
        self.assertTrue(grid.handle_pad_message([0x90, 0x46, 127]))
        self.assertTrue(grid.handle_pad_message([0x90, 0x66, 127]))
        self.assertEqual(
            self.osc_messages,
            [("/composition/layers/1/clips/1/connect", 1)],
        )

        grid.update_snapshot(
            CompositionSnapshot(
                columns=2,
                layers=2,
                active_columns=frozenset({2}),
                clips={(1, 1): ClipSnapshot(1, True, True, "1")},
            )
        )
        self.assertEqual(grid.active_pad_notes(), {0x37, 0x66})

    def test_pattern_button_chord_resets_only_the_layer_window(self) -> None:
        for _ in range(4):
            self.grid.handle_navigation(0x1F, True)
            self.grid.handle_navigation(0x1F, False)
        self.grid.handle_navigation(0x23, True)
        while self.grid.advance_column_scroll():
            pass
        self.assertEqual((self.grid.column_offset, self.grid.layer_offset), (4, 4))

        self.grid.handle_navigation(0x1F, True)
        self.assertTrue(self.grid.handle_navigation(0x20, True))
        self.assertEqual((self.grid.column_offset, self.grid.layer_offset), (4, 0))

    def test_layer_control_rows_follow_the_visible_layer_window(self) -> None:
        grid = MainClipGrid(
            4,
            5,
            lambda address, value: self.osc_messages.append((address, value)),
        )
        grid.update_snapshot(
            CompositionSnapshot(
                columns=4,
                layers=5,
                active_columns=frozenset(),
                clips={
                    (1, 1): ClipSnapshot(11, True, True, "1"),
                    (3, 1): ClipSnapshot(31, True, True, "3"),
                    (4, 1): ClipSnapshot(41, True, False, "4"),
                },
                composition_bypassed=True,
                bypassed_layers=frozenset({2}),
            )
        )

        self.assertEqual(grid.layer_control_state(0), (None, True, False))
        self.assertEqual(grid.layer_control_state(1), (3, False, True))
        self.assertEqual(grid.layer_control_state(2), (2, True, False))
        self.assertEqual(grid.layer_control_state(3), (1, False, True))

        grid.handle_navigation(0x1F, True)

        self.assertEqual(grid.layer_control_state(1), (4, False, False))
        self.assertEqual(grid.layer_control_state(2), (3, False, True))
        self.assertEqual(grid.layer_control_state(3), (2, True, False))

    def test_column_colors_alternate_in_groups_of_four(self) -> None:
        grid = MainClipGrid(12, 3, Mock())
        grid.update_snapshot(
            CompositionSnapshot(
                columns=12,
                layers=3,
                active_columns=frozenset(),
                clips={},
            )
        )

        rendered = {
            message[7]: tuple(message[8:11])
            for message in grid.render_led_messages(0.0)
            if message[7] < 12
        }

        self.assertEqual(rendered[0], (0, 66, 50))
        self.assertEqual(rendered[3], (0, 66, 50))
        self.assertEqual(rendered[4], (0, 44, 65))
        self.assertEqual(rendered[7], (0, 44, 65))
        self.assertEqual(rendered[8], (0, 66, 50))

    def test_osc_updates_clip_activity_columns_and_bypass(self) -> None:
        grid = MainClipGrid(4, 3, Mock())
        grid.update_snapshot(
            CompositionSnapshot(
                columns=4,
                layers=3,
                active_columns=frozenset({1}),
                clips={
                    (2, 1): ClipSnapshot(21, True, True, "a"),
                    (2, 2): ClipSnapshot(22, True, False, "b"),
                },
            )
        )

        self.assertTrue(
            grid.update_osc_state(
                "/composition/layers/2/clips/2/connected", (3,)
            )
        )
        self.assertEqual(grid.active_columns, {2})
        self.assertEqual(grid.layer_control_state(2), (2, False, True))

        self.assertTrue(
            grid.update_osc_state(
                "/composition/layers/2/clips/2/connected", (1,)
            )
        )
        self.assertEqual(grid.active_columns, set())
        self.assertEqual(grid.layer_control_state(2), (2, False, False))
        self.assertTrue(
            grid.update_osc_state("/composition/layers/2/bypassed", (1,))
        )
        self.assertEqual(grid.layer_control_state(2), (2, True, False))
        self.assertTrue(
            grid.update_osc_state("/composition/bypassed", (1,))
        )
        self.assertEqual(grid.layer_control_state(0), (None, True, False))

    def test_column_connected_osc_state_clears_previous_column(self) -> None:
        grid = MainClipGrid(4, 3, Mock())
        grid.update_snapshot(
            CompositionSnapshot(
                columns=4,
                layers=3,
                active_columns=frozenset({1}),
                clips={},
            )
        )

        self.assertTrue(
            grid.update_osc_state("/composition/columns/2/connected", (3,))
        )
        self.assertEqual(grid.active_columns, {2})
        self.assertFalse(
            grid.update_osc_state("/composition/columns/1/connected", (1,))
        )
        self.assertEqual(grid.active_columns, {2})

        # A stale snapshot must not re-light the old column either.
        grid.update_snapshot(
            CompositionSnapshot(
                columns=4,
                layers=3,
                active_columns=frozenset({1}),
                clips={},
            )
        )
        self.assertEqual(grid.active_columns, {2})

    def test_column_connected_osc_address_is_forwarded_to_grid(self) -> None:
        callback = Mock()
        monitor = OscMonitor(grid_state_callback=callback)
        address = "/composition/columns/2/connected"

        self.assertTrue(is_grid_state_osc_address(address))
        self.assertTrue(is_relevant_osc_address(address))
        monitor.handle_message(("127.0.0.1", 5000), address, 3)

        callback.assert_called_once_with(address, (3,))

    def test_stale_snapshot_does_not_restore_osc_cleared_clip_activity(self) -> None:
        grid = MainClipGrid(4, 3, Mock())
        stale_snapshot = CompositionSnapshot(
            columns=4,
            layers=3,
            active_columns=frozenset({1}),
            clips={
                (1, 1): ClipSnapshot(11, True, True, "old"),
                (1, 2): ClipSnapshot(12, True, False, "new"),
            },
        )
        grid.update_snapshot(stale_snapshot)

        grid.update_osc_state(
            "/composition/layers/1/clips/2/connected", (3,)
        )
        grid.update_osc_state(
            "/composition/layers/1/clips/2/connected", (1,)
        )
        grid.update_snapshot(stale_snapshot)

        self.assertEqual(grid.active_columns, set())
        self.assertFalse(grid.clips[(1, 1)].active)
        self.assertFalse(grid.clips[(1, 2)].active)

    def test_only_visible_occupied_clips_request_thumbnails(self) -> None:
        self.grid.update_snapshot(
            CompositionSnapshot(
                columns=20,
                layers=8,
                active_columns=frozenset(),
                clips={
                    (3, 1): ClipSnapshot(31, True, False, "a"),
                    (2, 1): ClipSnapshot(21, False, False, "b"),
                    (3, 13): ClipSnapshot(313, True, False, "c"),
                },
            )
        )

        self.assertEqual(
            self.grid.visible_thumbnail_requests(),
            [(3, 1, 31, "a")],
        )

    def test_thumbnail_requests_prioritize_active_and_newer_previews(self) -> None:
        grid = MainClipGrid(2, 3, Mock())
        grid.update_snapshot(
            CompositionSnapshot(
                columns=2,
                layers=3,
                active_columns=frozenset(),
                clips={
                    (3, 1): ClipSnapshot(31, True, False, "20"),
                    (3, 2): ClipSnapshot(32, True, True, "1"),
                    (2, 1): ClipSnapshot(21, True, False, "30"),
                },
            )
        )

        self.assertEqual(
            grid.visible_thumbnail_requests(),
            [
                (3, 2, 32, "1"),
                (2, 1, 21, "30"),
                (3, 1, 31, "20"),
            ],
        )

    def test_active_column_pulse_reaches_full_brightness(self) -> None:
        self.grid.update_snapshot(
            CompositionSnapshot(
                columns=20,
                layers=8,
                active_columns=frozenset({1}),
                clips={},
            )
        )

        initial = self.grid.render_led_messages(0.0)
        midpoint = self.grid.render_led_messages(0.3)

        self.assertEqual(len(initial), 48)
        self.assertEqual(len(midpoint), 1)
        self.assertGreater(midpoint[0][9], initial[0][9])
        self.assertGreater(midpoint[0][10], initial[0][10])


class CompositionStateTests(unittest.TestCase):
    def test_osc_server_dispatches_messages_serially(self) -> None:
        server = create_osc_server("127.0.0.1", 0, OscMonitor())
        try:
            self.assertIsInstance(server, BlockingOSCUDPServer)
        finally:
            server.server_close()

    def test_tracks_clip_connected_state(self) -> None:
        state = CompositionState()

        self.assertIs(
            state.update("/composition/layers/2/clips/5/connected", (1,)),
            False,
        )
        self.assertEqual(state.connected_clips, set())

        self.assertIs(
            state.update("/composition/layers/2/clips/5/connected", (3,)),
            True,
        )
        self.assertEqual(state.connected_clips, {(2, 5)})

        state.update("/composition/layers/2/clips/6/connected", (4,))
        self.assertEqual(state.connected_clips, {(2, 6)})

        self.assertIs(
            state.update("/composition/layers/2/clips/6/connected", (2,)),
            False,
        )
        self.assertEqual(state.connected_clips, set())

    def test_ignores_unrecognized_or_invalid_osc_messages(self) -> None:
        state = CompositionState()

        self.assertIsNone(
            state.update("/composition/layers/count", (8,))
        )
        self.assertIsNone(
            state.update(
                "/composition/layers/1/clips/1/connected", ("playing",)
            )
        )

    def test_tracks_valid_resolume_tempo_only(self) -> None:
        state = CompositionState()
        address = "/composition/tempocontroller/tempo"

        self.assertEqual(state.update_tempo(address, (120.5,)), 120.5)
        self.assertEqual(state.tempo_bpm, 120.5)
        self.assertIsNone(state.update_tempo(address, (0,)))
        self.assertIsNone(state.update_tempo(address, (float("nan"),)))
        self.assertIsNone(state.update_tempo(address, (True,)))
        self.assertIsNone(state.update_tempo(address, ("120",)))

    def test_osc_monitor_forwards_tempo_to_callback(self) -> None:
        callback = Mock()
        monitor = OscMonitor(tempo_callback=callback)

        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/tempocontroller/tempo",
            128.0,
        )

        callback.assert_called_once_with(128.0)

    def test_osc_monitor_forwards_grid_state_updates_only(self) -> None:
        callback = Mock()
        monitor = OscMonitor(grid_state_callback=callback)

        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/layers/2/clips/4/connected",
            1,
        )
        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/layers/2/bypassed",
            1,
        )
        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/tempocontroller/tempo",
            120.0,
        )

        self.assertEqual(
            callback.call_args_list,
            [
                call(
                    "/composition/layers/2/clips/4/connected", (1,)
                ),
                call(
                    "/composition/layers/2/bypassed", (1,)
                ),
            ],
        )

    def test_osc_monitor_tracks_transport_from_clips_and_pause(self) -> None:
        callback = Mock()
        monitor = OscMonitor(transport_callback=callback)

        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/layers/1/clips/2/connected",
            3,
        )
        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/tempocontroller/pause",
            1,
        )
        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/tempocontroller/pause",
            0,
        )
        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/layers/1/clips/2/connected",
            1,
        )

        self.assertEqual(
            [call.args[0] for call in callback.call_args_list],
            ["playing", "paused", "playing", "stopped"],
        )

    def test_osc_monitor_tracks_transport_enum(self) -> None:
        callback = Mock()
        monitor = OscMonitor(transport_callback=callback)

        for value in (0, 1, 2):
            monitor.handle_message(
                ("127.0.0.1", 5000),
                "/composition/tempocontroller/play",
                value,
            )

        self.assertEqual(
            [call.args[0] for call in callback.call_args_list],
            ["playing", "paused", "stopped"],
        )

    def test_osc_monitor_filters_playhead_and_effect_parameter_noise(self) -> None:
        self.assertFalse(
            is_relevant_osc_address(
                "/composition/layers/1/clips/2/transport/position"
            )
        )
        self.assertFalse(
            is_relevant_osc_address(
                "/composition/selectedclip/video/effects/transform/rotationz"
            )
        )
        self.assertTrue(
            is_relevant_osc_address("/composition/layers/1/clips/2/connected")
        )
        self.assertTrue(
            is_relevant_osc_address("/composition/tempocontroller/play")
        )
        self.assertTrue(
            is_relevant_osc_address("/composition/tempocontroller/tempo")
        )

    def test_monitor_suppresses_playhead_updates_unless_verbose(self) -> None:
        message = (
            ("127.0.0.1", 57125),
            "/composition/layers/1/clips/2/transport/position",
            0.84,
        )
        monitor = OscMonitor()
        with patch("main.logging.info") as log_info:
            monitor.handle_message(*message[:2], message[2])
            log_info.assert_not_called()

        verbose_monitor = OscMonitor(verbose=True)
        with patch("main.logging.info") as log_info:
            verbose_monitor.handle_message(*message[:2], message[2])
            log_info.assert_called_once()


class MidiForwardingTests(unittest.TestCase):
    def test_composition_snapshot_seeds_bpm_and_parameter_id(self) -> None:
        bridge = object.__new__(MidiBridge)
        bridge._tempo_lock = threading.Lock()
        bridge._tempo_bpm = None
        bridge._tempo_parameter_id = None
        bridge._tempo_parameter_warning_logged = False
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = None
        bridge._refresh_transport_leds = Mock()
        bridge.main_grid = Mock()
        bridge._grid_snapshot_loaded = True
        bridge._update_visible_clip_colors = Mock()

        bridge._handle_composition_snapshot(
            CompositionSnapshot(
                columns=1,
                layers=1,
                active_columns=frozenset(),
                clips={},
                tempo_bpm=128.0,
                tempo_parameter_id=123456,
                transport_state="playing",
            )
        )

        self.assertEqual(bridge._tempo_bpm, 128.0)
        self.assertEqual(bridge._tempo_parameter_id, 123456)
        self.assertEqual(bridge._transport_state, "playing")

    def test_forwards_midi_message_without_modifying_bytes(self) -> None:
        class Destination:
            message: list[int] | None = None

            def send_message(self, message: list[int]) -> None:
                self.message = message

        destination = Destination()
        sysex_message = [0xF0, 0x47, 0x7F, 0xF7]

        MidiBridge._forward_to(destination)((sysex_message, 0.01), None)

        self.assertEqual(destination.message, sysex_message)

    def test_formats_raw_midi_bytes_as_hex(self) -> None:
        self.assertEqual(
            format_midi_message([0x90, 0x36, 0x7F]),
            "90 36 7F",
        )

    def test_action_pad_feedback_uses_color_and_resolume_brightness(self) -> None:
        self.assertEqual(
            make_action_pad_feedback([0x90, 66, 0]),
            [0xF0, 0x47, 0x7F, 0x43, 0x65, 0, 4, 12, 19, 4, 15, 0xF7],
        )
        self.assertEqual(
            make_action_pad_feedback([0x90, 66, 127]),
            [0xF0, 0x47, 0x7F, 0x43, 0x65, 0, 4, 12, 77, 15, 60, 0xF7],
        )
        self.assertEqual(
            make_action_pad_feedback([0x80, 114, 0]),
            [0xF0, 0x47, 0x7F, 0x43, 0x65, 0, 4, 60, 13, 18, 5, 0xF7],
        )
        self.assertEqual(
            make_action_pad_feedback([0x90, 117, 127]),
            [0xF0, 0x47, 0x7F, 0x43, 0x65, 0, 4, 63, 51, 70, 21, 0xF7],
        )

    def test_feedback_translation_leaves_non_action_pads_alone(self) -> None:
        self.assertIsNone(make_action_pad_feedback([0x90, 65, 127]))
        self.assertIsNone(make_action_pad_feedback([0xB0, 66, 127]))

    def test_navigation_button_feedback_dims_on_press_and_brightens_on_release(
        self,
    ) -> None:
        self.assertEqual(
            make_navigation_button_feedback([0x90, 0x1F, 127]),
            [0xB0, 31, 1],
        )
        self.assertIsNone(make_navigation_button_feedback([0x80, 0x21, 0]))
        self.assertEqual(
            make_navigation_button_feedback([0x90, 0x23, 0]),
            [0xB0, 35, 2],
        )
        self.assertIsNone(make_navigation_button_feedback([0x90, 0x21, 127]))

    def test_local_navigation_is_consumed_and_transport_notes_use_osc(
        self,
    ) -> None:
        class FakeInput:
            callback: Callable[[tuple[list[int], float], object], None] | None = None

            def set_callback(self, callback) -> None:
                self.callback = callback

            def emit(self, message: list[int]) -> None:
                if self.callback is None:
                    raise AssertionError("MIDI callback was not set")
                self.callback((message, 0.01), None)

        class FakeOutput:
            messages: list[list[int]]

            def __init__(self) -> None:
                self.messages = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        class FakeOscClient:
            def __init__(self) -> None:
                self.messages: list[tuple[str, int]] = []

            def send_message(self, address: str, value: int) -> None:
                self.messages.append((address, value))

        bridge = object.__new__(MidiBridge)
        bridge.fire_input = FakeInput()
        bridge.fire_output = FakeOutput()
        bridge.virtual_output = FakeOutput()
        osc_client = FakeOscClient()
        bridge._osc_client = osc_client
        bridge.action_router = ModifierActionRouter()
        bridge._state_lock = threading.RLock()
        bridge._fire_output_lock = threading.Lock()
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = None
        bridge._callback_inputs = []
        bridge._set_local_navigation_callback()

        bridge.fire_input.emit([0x90, 0x1F, 127])
        bridge.fire_input.emit([0x90, 0x19, 127])
        for note in (0x33, 0x34, 0x35):
            bridge.fire_input.emit([0x90, note, 127])

        self.assertEqual(
            bridge.fire_output.messages,
            [
                [0xB0, 31, 1],
                [0xB0, 51, 3],
                [0xB0, 52, 1],
                [0xB0, 53, 1],
                [0xB0, 51, 1],
                [0xB0, 52, 3],
                [0xB0, 53, 1],
                [0xB0, 51, 1],
                [0xB0, 52, 1],
                [0xB0, 53, 3],
            ],
        )
        self.assertEqual(
            bridge.virtual_output.messages,
            [[0x90, 0x19, 127]],
        )
        self.assertEqual(
            osc_client.messages,
            [
                ("/composition/tempocontroller/play", 0),
                ("/composition/tempocontroller/play", 1),
                ("/composition/tempocontroller/play", 2),
            ],
        )

    def test_browser_cycles_color_algorithm_without_midi_forwarding(self) -> None:
        class FakeInput:
            callback: Callable[[tuple[list[int], float], object], None] | None = None

            def set_callback(self, callback) -> None:
                self.callback = callback

            def emit(self, message: list[int]) -> None:
                if self.callback is None:
                    raise AssertionError("MIDI callback was not set")
                self.callback((message, 0.01), None)

        bridge = object.__new__(MidiBridge)
        bridge.fire_input = FakeInput()
        bridge.virtual_output = Mock()
        bridge.action_router = ModifierActionRouter()
        bridge._state_lock = threading.RLock()
        bridge._callback_inputs = []
        bridge._cycle_color_algorithm = Mock()
        bridge._set_local_navigation_callback()

        bridge.fire_input.emit([0x90, 0x21, 127])
        bridge.fire_input.emit([0x80, 0x21, 0])

        bridge._cycle_color_algorithm.assert_called_once_with()
        bridge.virtual_output.send_message.assert_not_called()

    def test_non_navigation_messages_are_not_consumed(self) -> None:
        self.assertIsNone(
            make_navigation_button_feedback([0x90, 0x19, 127])
        )
        self.assertIsNone(
            make_navigation_button_feedback([0xB0, 0x76, 127])
        )

    def test_bridge_routes_main_grid_pads_to_resolume_over_osc(self) -> None:
        class FakeInput:
            callback: Callable[[tuple[list[int], float], object], None] | None = None

            def set_callback(self, callback) -> None:
                self.callback = callback

            def emit(self, message: list[int]) -> None:
                if self.callback is None:
                    raise AssertionError("MIDI callback was not set")
                self.callback((message, 0.01), None)

        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        class FakeOscClient:
            def __init__(self) -> None:
                self.messages: list[tuple[str, int]] = []

            def send_message(self, address: str, value: int) -> None:
                self.messages.append((address, value))

        bridge = object.__new__(MidiBridge)
        osc_client = FakeOscClient()
        bridge.fire_input = FakeInput()
        bridge.fire_output = FakeOutput()
        bridge.virtual_output = FakeOutput()
        bridge._osc_client = osc_client
        bridge.main_grid = MainClipGrid(16, 3, osc_client.send_message)
        bridge._grid_leds_enabled = False
        bridge.action_router = ModifierActionRouter()
        bridge._state_lock = threading.RLock()
        bridge._fire_output_lock = threading.Lock()
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = None
        bridge._callback_inputs = []
        bridge._set_local_navigation_callback()

        bridge.fire_input.emit([0x90, 0x36, 127])
        bridge.fire_input.emit([0x90, 0x23, 127])
        for _ in range(3):
            bridge.main_grid.advance_column_scroll()
        bridge.fire_input.emit([0x90, 0x36, 127])

        self.assertEqual(
            osc_client.messages,
            [
                ("/composition/columns/1/connect", 1),
                ("/composition/columns/5/connect", 1),
            ],
        )
        self.assertEqual(bridge.virtual_output.messages, [])

    def test_track_controls_toggle_composition_and_visible_layer_bypass(self) -> None:
        class FakeInput:
            callback: Callable[[tuple[list[int], float], object], None] | None = None

            def set_callback(self, callback) -> None:
                self.callback = callback

            def emit(self, message: list[int]) -> None:
                if self.callback is None:
                    raise AssertionError("MIDI callback was not set")
                self.callback((message, 0.01), None)

        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        class FakeOscClient:
            def __init__(self) -> None:
                self.messages: list[tuple[str, int]] = []

            def send_message(self, address: str, value: int) -> None:
                self.messages.append((address, value))

        bridge = object.__new__(MidiBridge)
        osc_client = FakeOscClient()
        bridge.fire_input = FakeInput()
        bridge.fire_output = FakeOutput()
        bridge.virtual_output = FakeOutput()
        bridge._osc_client = osc_client
        bridge.main_grid = MainClipGrid(4, 4, osc_client.send_message)
        bridge.main_grid.update_snapshot(
            CompositionSnapshot(
                columns=4,
                layers=4,
                active_columns=frozenset(),
                clips={(3, 1): ClipSnapshot(31, True, True, "3")},
            )
        )
        bridge._grid_leds_enabled = True
        bridge._last_track_control_led_values = {}
        bridge.action_router = ModifierActionRouter()
        bridge._state_lock = threading.RLock()
        bridge._fire_output_lock = threading.Lock()
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = None
        bridge._callback_inputs = []
        bridge._set_local_navigation_callback()

        bridge.fire_input.emit([0x90, 0x24, 127])
        bridge.fire_input.emit([0x80, 0x24, 0])
        bridge.fire_input.emit([0x90, 0x25, 127])
        bridge.fire_input.emit([0x90, 0x25, 127])

        self.assertEqual(
            osc_client.messages,
            [
                ("/composition/bypassed", 1),
                ("/composition/layers/3/bypassed", 1),
                ("/composition/layers/3/bypassed", 0),
            ],
        )
        self.assertTrue(bridge.main_grid.composition_bypassed)
        self.assertFalse(bridge.main_grid.layer_control_state(1)[1])
        self.assertEqual(bridge.virtual_output.messages, [])
        self.assertIn([0xB0, 0x24, 0], bridge.fire_output.messages)
        self.assertIn([0xB0, 0x25, 0], bridge.fire_output.messages)
        self.assertIn([0xB0, 0x29, 3], bridge.fire_output.messages)
        self.assertIn([0xB0, 0x29, 4], bridge.fire_output.messages)
        self.assertIn([0xB0, 0x28, 3], bridge.fire_output.messages)
        self.assertNotIn([0xB0, 0x28, 4], bridge.fire_output.messages)

    def test_modifier_buttons_select_three_four_button_action_banks(self) -> None:
        router = ModifierActionRouter()

        self.assertEqual(
            router.translate([0x90, 0x2C, 127]),
            (True, [0x90, 0x20, 127]),
        )
        self.assertEqual(
            router.translate([0x80, 0x2C, 0]),
            (True, [0x80, 0x20, 0]),
        )

        self.assertEqual(router.translate([0x90, 0x30, 127]), (True, None))
        self.assertEqual(
            router.translate([0x90, 0x2D, 127]),
            (True, [0x90, 0x25, 127]),
        )
        self.assertEqual(router.translate([0x80, 0x30, 0]), (True, None))
        self.assertEqual(
            router.translate([0x80, 0x2D, 0]),
            (True, [0x80, 0x25, 0]),
        )

        self.assertEqual(router.translate([0x90, 0x31, 127]), (True, None))
        self.assertEqual(
            router.translate([0x90, 0x2F, 127]),
            (True, [0x90, 0x2B, 127]),
        )
        self.assertEqual(
            router.translate([0x80, 0x2F, 0]),
            (True, [0x80, 0x2B, 0]),
        )
        self.assertEqual(router.translate([0x80, 0x31, 0]), (True, None))

    def test_encoder_ccs_follow_shift_and_alt_banks(self) -> None:
        router = ModifierActionRouter()

        for index, input_cc in enumerate((0x10, 0x11, 0x12, 0x13)):
            self.assertEqual(
                router.translate_encoder([0xB0, input_cc, 0x7F]),
                (True, [0xB0, index + 1, 0x7F]),
            )

        router.translate([0x90, 0x30, 127])
        for index, input_cc in enumerate((0x10, 0x11, 0x12, 0x13)):
            self.assertEqual(
                router.translate_encoder([0xB0, input_cc, 1]),
                (True, [0xB0, index + 5, 1]),
            )

        router.translate([0x80, 0x30, 0])
        router.translate([0x90, 0x31, 127])
        for index, input_cc in enumerate((0x10, 0x11, 0x12, 0x13)):
            self.assertEqual(
                router.translate_encoder([0xB0, input_cc, 0x7F]),
                (True, [0xB0, index + 9, 0x7F]),
            )

    def test_encoder_ccs_are_suppressed_when_both_modifiers_are_held(self) -> None:
        router = ModifierActionRouter()
        router.translate([0x90, 0x30, 127])
        router.translate([0x90, 0x31, 127])

        self.assertEqual(
            router.translate_encoder([0xB0, 0x10, 1]),
            (True, None),
        )

    def test_encoder_touch_notes_remain_unchanged(self) -> None:
        router = ModifierActionRouter()

        self.assertEqual(
            router.translate_encoder([0x90, 0x10, 127]),
            (False, None),
        )

    def test_bridge_routes_encoder_ccs_using_held_modifiers(self) -> None:
        class FakeInput:
            callback: Callable[[tuple[list[int], float], object], None] | None = None

            def set_callback(self, callback) -> None:
                self.callback = callback

            def emit(self, message: list[int]) -> None:
                if self.callback is None:
                    raise AssertionError("MIDI callback was not set")
                self.callback((message, 0.01), None)

        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        bridge = object.__new__(MidiBridge)
        bridge.fire_input = FakeInput()
        bridge.virtual_output = FakeOutput()
        bridge.action_router = ModifierActionRouter()
        bridge._state_lock = threading.RLock()
        bridge._callback_inputs = []
        bridge._refresh_modifier_leds = Mock()
        bridge._refresh_action_key_leds = Mock()
        bridge._set_local_navigation_callback()

        bridge.fire_input.emit([0xB0, 0x13, 0x7F])
        bridge.fire_input.emit([0x90, 0x30, 127])
        bridge.fire_input.emit([0xB0, 0x10, 1])
        bridge.fire_input.emit([0x80, 0x30, 0])
        bridge.fire_input.emit([0x90, 0x31, 127])
        bridge.fire_input.emit([0xB0, 0x12, 0x7F])
        bridge.fire_input.emit([0x80, 0x31, 0])
        bridge.fire_input.emit([0x90, 0x10, 127])

        self.assertEqual(
            bridge.virtual_output.messages,
            [
                [0xB0, 4, 0x7F],
                [0xB0, 5, 1],
                [0xB0, 11, 0x7F],
                [0x90, 0x10, 127],
            ],
        )

    def test_both_modifiers_consume_actions_without_triggering_a_layer(self) -> None:
        router = ModifierActionRouter()

        router.translate([0x90, 0x30, 127])
        router.translate([0x90, 0x31, 127])

        self.assertEqual(router.translate([0x90, 0x2E, 127]), (True, None))
        self.assertEqual(router.translate([0x80, 0x2E, 0]), (True, None))

    def test_fixed_transport_buttons_are_not_remapped(self) -> None:
        router = ModifierActionRouter()

        for note in (0x32, 0x33, 0x34, 0x35):
            self.assertEqual(router.translate([0x90, note, 127]), (False, None))

    def test_transport_feedback_uses_observed_led_colors(self) -> None:
        self.assertEqual(
            make_transport_button_feedback([0x90, 0x33, 127]),
            (True, [0xB0, 51, 3]),
        )
        self.assertEqual(
            make_transport_button_feedback([0x80, 0x33, 0]),
            (True, [0xB0, 51, 1]),
        )
        self.assertEqual(
            make_transport_button_feedback([0x90, 0x34, 127]),
            (True, [0xB0, 52, 3]),
        )
        self.assertEqual(
            make_transport_button_feedback([0x90, 0x35, 127]),
            (True, [0xB0, 53, 3]),
        )
        self.assertEqual(
            make_transport_button_feedback([0x90, 0x32, 127]),
            (True, None),
        )
        self.assertEqual(
            make_transport_button_feedback([0x90, 0x2C, 127]),
            (False, None),
        )

    def test_transport_buttons_send_resolume_osc_enum(self) -> None:
        class FakeInput:
            callback: Callable[[tuple[list[int], float], object], None] | None = None

            def set_callback(self, callback) -> None:
                self.callback = callback

            def emit(self, message: list[int]) -> None:
                if self.callback is None:
                    raise AssertionError("MIDI callback was not set")
                self.callback((message, 0.01), None)

        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        class FakeOscClient:
            def __init__(self) -> None:
                self.messages: list[tuple[str, int]] = []

            def send_message(self, address: str, value: int) -> None:
                self.messages.append((address, value))

        bridge = object.__new__(MidiBridge)
        osc_client = FakeOscClient()
        bridge.fire_input = FakeInput()
        bridge.fire_output = FakeOutput()
        bridge.virtual_output = FakeOutput()
        bridge._fire_output_lock = threading.Lock()
        bridge._osc_client = osc_client
        bridge.action_router = ModifierActionRouter()
        bridge._state_lock = threading.RLock()
        bridge._callback_inputs = []
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = None
        bridge._set_local_navigation_callback()

        bridge.fire_input.emit([0x90, 0x33, 127])
        bridge.fire_input.emit([0x80, 0x33, 0])
        bridge.fire_input.emit([0x90, 0x34, 127])
        bridge.fire_input.emit([0x90, 0x35, 127])
        bridge.fire_input.emit([0x80, 0x35, 0])

        self.assertEqual(bridge._transport_state, "stopped")
        self.assertEqual(
            bridge.virtual_output.messages,
            [],
        )
        self.assertEqual(
            osc_client.messages,
            [
                ("/composition/tempocontroller/play", 0),
                ("/composition/tempocontroller/play", 1),
                ("/composition/tempocontroller/play", 2),
            ],
        )

    def test_osc_transport_states_drive_transport_leds(self) -> None:
        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        bridge = object.__new__(MidiBridge)
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = None
        bridge._fire_output_lock = threading.Lock()
        bridge.fire_output = FakeOutput()
        monitor = OscMonitor(transport_callback=bridge.set_transport_state)

        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/tempocontroller/play",
            0,
        )
        self.assertEqual(
            bridge.fire_output.messages[-3:],
            [[0xB0, 51, 3], [0xB0, 52, 1], [0xB0, 53, 1]],
        )

        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/tempocontroller/play",
            1,
        )
        self.assertEqual(
            bridge.fire_output.messages[-3:],
            [[0xB0, 51, 1], [0xB0, 52, 3], [0xB0, 53, 1]],
        )

        monitor.handle_message(
            ("127.0.0.1", 5000),
            "/composition/tempocontroller/play",
            2,
        )
        self.assertEqual(
            bridge.fire_output.messages[-3:],
            [[0xB0, 51, 1], [0xB0, 52, 1], [0xB0, 53, 3]],
        )

    def test_action_key_led_feedback_matches_modifier_mode(self) -> None:
        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        bridge = object.__new__(MidiBridge)
        bridge.action_router = ModifierActionRouter()
        bridge._action_output_states = {
            note: False for note in range(0x20, 0x2C)
        }
        bridge._state_lock = threading.RLock()
        bridge._fire_output_lock = threading.Lock()
        bridge.fire_output = FakeOutput()

        self.assertTrue(bridge._handle_local_feedback([0x90, 0x20, 127]))
        self.assertEqual(
            bridge.fire_output.messages,
            [
                [0xB0, 44, 4],
                [0xB0, 45, 2],
                [0xB0, 46, 2],
                [0xB0, 47, 2],
            ],
        )

        bridge.fire_output.messages.clear()
        bridge.action_router.translate([0x90, 0x30, 127])
        self.assertTrue(bridge._handle_local_feedback([0x90, 0x24, 0]))
        self.assertEqual(bridge.fire_output.messages[0], [0xB0, 44, 1])

        bridge.fire_output.messages.clear()
        bridge.action_router.translate([0x80, 0x30, 0])
        bridge.action_router.translate([0x90, 0x31, 127])
        self.assertTrue(bridge._handle_local_feedback([0x90, 0x28, 0]))
        self.assertEqual(bridge.fire_output.messages[0], [0xB0, 44, 2])

    def test_transport_state_updates_the_active_button_led(self) -> None:
        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        bridge = object.__new__(MidiBridge)
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = None
        bridge._fire_output_lock = threading.Lock()
        bridge.fire_output = FakeOutput()

        bridge.set_transport_state("playing")
        self.assertEqual(
            bridge.fire_output.messages,
            [[0xB0, 51, 3], [0xB0, 52, 1], [0xB0, 53, 1]],
        )

        bridge.fire_output.messages.clear()
        bridge.set_transport_state("paused")
        self.assertEqual(
            bridge.fire_output.messages,
            [[0xB0, 51, 1], [0xB0, 52, 3], [0xB0, 53, 1]],
        )

        bridge.fire_output.messages.clear()
        bridge.set_transport_state("stopped")
        self.assertEqual(
            bridge.fire_output.messages,
            [[0xB0, 51, 1], [0xB0, 52, 1], [0xB0, 53, 3]],
        )

        bridge.fire_output.messages.clear()
        self.assertTrue(
            bridge._handle_local_feedback([0x80, 0x35, 0])
        )
        self.assertEqual(bridge._transport_state, "stopped")
        self.assertEqual(bridge.fire_output.messages, [])

    def test_tempo_indicator_uses_strong_pulse_every_four_beats(self) -> None:
        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []
                self.condition = threading.Condition()

            def send_message(self, message: list[int]) -> None:
                with self.condition:
                    self.messages.append(message)
                    self.condition.notify_all()

            def wait_for_count(self, count: int) -> bool:
                with self.condition:
                    return self.condition.wait_for(
                        lambda: len(self.messages) >= count,
                        timeout=1,
                    )

        bridge = object.__new__(MidiBridge)
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = "playing"
        bridge._tempo_lock = threading.Lock()
        bridge._tempo_bpm = None
        bridge._tempo_indicator_stop = threading.Event()
        bridge._fire_output_lock = threading.Lock()
        bridge.fire_output = FakeOutput()
        thread = threading.Thread(target=bridge._run_tempo_indicator)
        thread.start()
        try:
            threading.Event().wait(0.08)
            self.assertEqual(bridge.fire_output.messages, [])
            bridge.set_tempo(600.0)
            self.assertTrue(bridge.fire_output.wait_for_count(10))
        finally:
            bridge._tempo_indicator_stop.set()
            thread.join(timeout=1)

        self.assertFalse(thread.is_alive())
        self.assertEqual(
            bridge.fire_output.messages[:10],
            [
                [0xB0, 50, 3],
                [0xB0, 50, 0],
                [0xB0, 50, 1],
                [0xB0, 50, 0],
                [0xB0, 50, 1],
                [0xB0, 50, 0],
                [0xB0, 50, 1],
                [0xB0, 50, 0],
                [0xB0, 50, 3],
                [0xB0, 50, 0],
            ],
        )

    def test_tempo_indicator_stays_off_while_transport_is_paused(self) -> None:
        class FakeOutput:
            def __init__(self) -> None:
                self.messages: list[list[int]] = []

            def send_message(self, message: list[int]) -> None:
                self.messages.append(message)

        bridge = object.__new__(MidiBridge)
        bridge._transport_state_lock = threading.Lock()
        bridge._transport_state = "paused"
        bridge._tempo_lock = threading.Lock()
        bridge._tempo_bpm = 120.0
        bridge._tempo_indicator_stop = threading.Event()
        bridge._fire_output_lock = threading.Lock()
        bridge.fire_output = FakeOutput()
        thread = threading.Thread(target=bridge._run_tempo_indicator)
        thread.start()
        threading.Event().wait(0.1)
        bridge._tempo_indicator_stop.set()
        thread.join(timeout=1)

        self.assertFalse(thread.is_alive())
        self.assertEqual(bridge.fire_output.messages, [])
