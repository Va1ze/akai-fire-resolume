"""Command-line entry point for the Akai Fire and Resolume bridge."""

import argparse
import logging
import threading
from collections.abc import Sequence

from bridge import MidiBridge
from config import RESOLUME_REST_HOST, RESOLUME_REST_PORT
from midi import (
    list_midi_ports,
    monitor_midi,
    test_button_leds,
    wait_for_shutdown_request,
)
from osc import OscMonitor, create_osc_server


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Akai Fire MIDI bridge and Resolume OSC monitor."
    )
    parser.add_argument(
        "--list-ports",
        action="store_true",
        help="list MIDI ports and exit",
    )
    parser.add_argument(
        "--monitor-midi",
        action="store_true",
        help="monitor incoming controller MIDI without forwarding",
    )
    parser.add_argument(
        "--test-button-leds",
        action="store_true",
        help="test Fire button CC LED levels",
    )
    parser.add_argument(
        "--monitor-osc",
        action="store_true",
        help="listen for incoming OSC messages only",
    )
    parser.add_argument(
        "--osc-verbose",
        action="store_true",
        help="log all OSC messages, including frequent playhead updates",
    )
    parser.add_argument(
        "--fire-in",
        default="FL STUDIO FIRE",
        help="substring of the controller MIDI input port name",
    )
    parser.add_argument(
        "--fire-out",
        default="FL STUDIO FIRE",
        help="substring of the controller MIDI output port name",
    )
    parser.add_argument(
        "--virtual-in",
        default="Resolume_to_AkaiFire",
        help="MIDI output port from Resolume to the bridge",
    )
    parser.add_argument(
        "--virtual-out",
        default="AkaiFire_to_Resolume",
        help="MIDI input port from the bridge to Resolume",
    )
    parser.add_argument(
        "--osc-host", default="127.0.0.1", help="OSC listener host"
    )
    parser.add_argument(
        "--osc-port",
        type=int,
        default=7001,
        help="Resolume OSC output port (not the Resolume input port 7000)",
    )
    parser.add_argument(
        "--resolume-osc-host",
        default="127.0.0.1",
        help="Resolume OSC input host for bridge commands",
    )
    parser.add_argument(
        "--resolume-osc-port",
        type=int,
        default=7000,
        help="Resolume OSC input port for bridge commands",
    )
    parser.add_argument(
        "--resolume-rest-host",
        default=RESOLUME_REST_HOST,
        help="Resolume Webserver/REST API host",
    )
    parser.add_argument(
        "--resolume-rest-port",
        type=int,
        default=RESOLUME_REST_PORT,
        help="Resolume Webserver/REST API port",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    args = parse_args(argv)
    if args.list_ports:
        list_midi_ports()
        return
    if args.test_button_leds:
        test_button_leds(args.fire_out)
        return
    if args.monitor_midi:
        monitor_midi(args.fire_in)
        return

    bridge = None if args.monitor_osc else MidiBridge(
        args.fire_in,
        args.fire_out,
        args.virtual_in,
        args.virtual_out,
        args.resolume_osc_host,
        args.resolume_osc_port,
        resolume_rest_host=args.resolume_rest_host,
        resolume_rest_port=args.resolume_rest_port,
    )
    monitor = OscMonitor(
        verbose=args.osc_verbose,
        tempo_callback=(
            bridge.set_tempo if bridge is not None else None
        ),
        transport_callback=(
            bridge.set_transport_state if bridge is not None else None
        ),
        grid_state_callback=(
            bridge.handle_osc_grid_state if bridge is not None else None
        ),
    )
    server = create_osc_server(args.osc_host, args.osc_port, monitor)
    server_thread = threading.Thread(
        target=server.serve_forever, name="resolume-osc", daemon=True
    )
    server_thread.start()
    try:
        if bridge is not None:
            bridge.start()
            logging.info(
                "MIDI bridge started. Press Ctrl+C to exit."
            )
        else:
            logging.info(
                "OSC monitor listening on %s:%s. Press Ctrl+C to exit.",
                args.osc_host,
                args.osc_port,
            )
        wait_for_shutdown_request()
    except KeyboardInterrupt:
        logging.info("Stopping...")
    finally:
        server.shutdown()
        server.server_close()
        if bridge is not None:
            bridge.close()


if __name__ == "__main__":
    main()
