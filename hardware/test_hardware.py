"""
Standalone diagnostic script for ESP32-S3 USB Serial hardware verification.

Tests:
  1. Sending RECOGNIZED\\n (GPIO 6 Green LED ON for 2.5s)
  2. Sending NOT_RECOGNIZED\\n (GPIO 5 Red LED ON for 2.5s)
  3. Listening for and printing incoming TRIGGER_MIC events from GPIO 4

Usage:
  python hardware/test_hardware.py
  python hardware/test_hardware.py --port COM3
  python hardware/test_hardware.py --listen-only
  python hardware/test_hardware.py --send recognized
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import serial

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hardware.serial_bridge import (  # noqa: E402
    DEFAULT_BAUD,
    parse_serial_line,
    resolve_serial_port,
)


def _drain_serial(ser: serial.Serial, duration_s: float) -> None:
    """Read and print incoming ESP32-S3 serial lines for duration_s seconds."""
    deadline = time.monotonic() + duration_s
    while time.monotonic() < deadline:
        raw = ser.readline().decode("utf-8", errors="ignore").strip()
        if raw:
            _print_incoming(raw)


def _print_incoming(raw: str) -> None:
    parsed = parse_serial_line(raw)
    if parsed and parsed.get("event") in ("trigger_mic", "button_press"):
        print(f"[ESP32-S3 -> HOST] TRIGGER_MIC received! (raw={raw!r})")
    else:
        print(f"[ESP32-S3 -> HOST] {raw}")


def _send_and_wait(ser: serial.Serial, command: str, wait_s: float) -> None:
    line = f"{command.strip()}\n"
    ser.write(line.encode("utf-8"))
    ser.flush()
    print(f"[HOST -> ESP32-S3] Sent {command.strip()}")
    if wait_s > 0:
        _drain_serial(ser, wait_s)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Test ESP32-S3 RECOGNIZED / NOT_RECOGNIZED LEDs and TRIGGER_MIC button."
    )
    parser.add_argument(
        "--port",
        default="",
        help="Serial port (defaults to ESP32_SERIAL_PORT in .env or auto-detect)",
    )
    parser.add_argument(
        "--baud",
        type=int,
        default=DEFAULT_BAUD,
        help="Baud rate (default: 115200)",
    )
    parser.add_argument(
        "--send",
        choices=["recognized", "not_recognized", "reset"],
        default="",
        help="Send a single command and then listen for TRIGGER_MIC events",
    )
    parser.add_argument(
        "--listen-only",
        action="store_true",
        help="Skip LED test sequence and only print incoming TRIGGER_MIC events",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=3.0,
        help="Seconds to wait after each LED command (default: 3.0s)",
    )
    args = parser.parse_args()

    port = resolve_serial_port(args.port or None)
    if not port:
        print(
            "Error: No ESP32-S3 serial port detected. Plug in the device or set "
            "ESP32_SERIAL_PORT in .env / pass --port.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    print(f"Connecting to ESP32-S3 on {port} @ {args.baud} baud...")
    try:
        with serial.Serial(port, baudrate=args.baud, timeout=0.2) as ser:
            # Allow USB CDC / UART boot banner to settle briefly
            _drain_serial(ser, 0.8)

            if args.send:
                _send_and_wait(ser, args.send.upper(), args.wait)
            elif not args.listen_only:
                print("Testing Green LED (GPIO 6) via RECOGNIZED (holds 2.5s)...")
                _send_and_wait(ser, "RECOGNIZED", args.wait)

                print("Testing Red LED (GPIO 5) via NOT_RECOGNIZED (holds 2.5s)...")
                _send_and_wait(ser, "NOT_RECOGNIZED", args.wait)

                _send_and_wait(ser, "RESET", 0.3)

            print("Listening for TRIGGER_MIC button presses on GPIO 4 (Ctrl+C to exit)...")
            while True:
                raw = ser.readline().decode("utf-8", errors="ignore").strip()
                if raw:
                    _print_incoming(raw)
    except KeyboardInterrupt:
        print("\nStopped hardware test.")
    except serial.SerialException as exc:
        print(f"Serial error on {port}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
