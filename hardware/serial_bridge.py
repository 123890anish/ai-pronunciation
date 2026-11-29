"""
Bidirectional USB Serial Bridge for ESP32-S3 Hardware Controller.

Protocol (115200 baud):
  - ESP32-S3 -> Host: "TRIGGER_MIC\\n" when GPIO 4 pushbutton is pressed (INPUT_PULLUP).
  - Host -> ESP32-S3: "RECOGNIZED\\n"     -> GPIO 6 Green LED ON for 2.5s, GPIO 5 Red OFF.
                      "NOT_RECOGNIZED\\n" -> GPIO 5 Red LED ON for 2.5s, GPIO 6 Green OFF.
                      "RESET\\n"          -> Both LEDs OFF immediately.

Can run:
  1. In-process inside Django as a resilient background daemon thread (auto-started on server boot)
     so Django views can call send_recognized() / send_not_recognized() directly and SSE pushes
     TRIGGER_MIC events immediately to the frontend.
  2. Standalone CLI (`python hardware/serial_bridge.py`) talking to Django's HTTP endpoints.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import requests
import serial
from serial.tools import list_ports

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover

    def load_dotenv(*args, **kwargs):
        return False


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

_ENV_PATH = PROJECT_ROOT / ".env"
if _ENV_PATH.exists():
    load_dotenv(dotenv_path=_ENV_PATH)

from configure import get_config  # noqa: E402
from hardware.state import button_state, led_state  # noqa: E402

logger = logging.getLogger("pronunciation_assessment.hardware.serial_bridge")

DEFAULT_BAUD = 115200
DEFAULT_SERVER = "http://127.0.0.1:8000"
LED_POLL_INTERVAL_SECONDS = 0.25
RECONNECT_INTERVAL_SECONDS = 2.0
LIVENESS_REFRESH_SECONDS = 4.0
SILENT_PORT_WARN_SECONDS = 10.0

# Host -> ESP32 command vocabulary. The repo contains two firmware descriptions that do NOT
# understand each other, so the vocabulary is selected with ESP32_FIRMWARE in .env:
#   arduino      (default) RECOGNIZED / NOT_RECOGNIZED  -> hardware/README.md sketch, 2.5 s pulse
#   micropython            AUDIO_DETECTED / NO_AUDIO     -> hardware/esp32_pushbutton.py, level-based
_LED_COMMANDS = {
    "arduino": {True: "RECOGNIZED", False: "NOT_RECOGNIZED"},
    "micropython": {True: "AUDIO_DETECTED", False: "NO_AUDIO"},
}


def _led_command(detected: bool) -> str:
    firmware = os.getenv("ESP32_FIRMWARE", "arduino").strip().lower()
    return _LED_COMMANDS.get(firmware, _LED_COMMANDS["arduino"])[bool(detected)]


_ESP32_PORT_TOKENS = (
    "303A",  # Espressif native USB-Serial/JTAG (ESP32-S3)
    "10C4",  # Silicon Labs CP210x
    "1A86",  # WCH CH340 / CH343 / CH9102
    "0403",  # FTDI
    "ESP32",
    "CP210",
    "CH340",
    "CH343",
    "CH9102",
    "USB-SERIAL",
    "USB SINGLE SERIAL",
    "JTAG",
    "TINYUSB",
)


def get_configured_serial_port() -> str | None:
    """Read ESP32_SERIAL_PORT from environment / .env (None if unset or 'auto')."""
    if _ENV_PATH.exists():
        load_dotenv(dotenv_path=_ENV_PATH, override=False)
    port = os.getenv("ESP32_SERIAL_PORT", "").strip()
    if not port or port.lower() == "auto":
        return None
    return port


def detect_esp32_port() -> str | None:
    """Return the most likely COM / tty device for a connected ESP32-S3."""
    ports = list(list_ports.comports())
    for port in ports:
        haystack = (
            f"{port.device} {port.description} {port.hwid} {port.manufacturer or ''}"
        ).upper()
        if any(token in haystack for token in _ESP32_PORT_TOKENS):
            return port.device

    # Fallback to first non-Bluetooth serial port if any exist
    for port in ports:
        hwid = (port.hwid or "").upper()
        if "BTHENUM" not in hwid:
            return port.device
    return ports[0].device if ports else None


def resolve_serial_port(explicit_port: str | None = None) -> str | None:
    """Resolve explicit port -> ESP32_SERIAL_PORT from .env -> auto-detection."""
    if (
        explicit_port
        and explicit_port.strip()
        and explicit_port.strip().lower() != "auto"
    ):
        return explicit_port.strip()
    return get_configured_serial_port() or detect_esp32_port()


def parse_serial_line(raw_line: str) -> dict[str, Any] | None:
    """Parse a line from the ESP32-S3 into a normalized hardware event dict."""
    line = raw_line.strip()
    if not line:
        return None

    if line.startswith("{"):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return None
        if isinstance(payload, dict) and isinstance(payload.get("event"), str):
            return {
                "event": payload["event"],
                "pin": int(payload.get("pin", 4)),
                "seq": int(payload.get("seq", 0)),
            }
        return None

    upper = line.upper()
    if upper == "TRIGGER_MIC":
        return {"event": "trigger_mic", "pin": 4, "seq": 0}
    if upper in ("BUTTON_PRESS", "EVENT:BUTTON_PRESS", "PRESS"):
        return {"event": "button_press", "pin": 4, "seq": 0}
    if upper in ("HEARTBEAT", "READY"):
        return {"event": upper.lower(), "pin": 4, "seq": 0}
    return None


def format_led_command(led_payload: dict[str, Any]) -> str:
    """Format a Django LED state payload into a JSON serial command (legacy helper)."""
    green = 1 if led_payload.get("green_led") else 0
    red = 1 if led_payload.get("red_led") else 0
    audio_detected = bool(led_payload.get("audio_detected", bool(green)))
    return (
        json.dumps(
            {
                "cmd": "led",
                "green": green,
                "red": red,
                "audio_detected": audio_detected,
            }
        )
        + "\n"
    )


def format_recognition_command(led_payload: dict[str, Any]) -> str:
    """Format a Django LED state payload into RECOGNIZED\\n or NOT_RECOGNIZED\\n."""
    recognized = bool(led_payload.get("green_led") or led_payload.get("audio_detected"))
    return "RECOGNIZED\n" if recognized else "NOT_RECOGNIZED\n"


class ESP32SerialBridge:
    """
    Resilient in-process pyserial service for the ESP32-S3 controller.

    Automatically connects, reads TRIGGER_MIC events, handles cable disconnects/reconnects
    without crashing Django, and provides thread-safe serial command writes.
    """

    def __init__(
        self,
        port: str | None = None,
        baud: int = DEFAULT_BAUD,
        reconnect_interval: float = RECONNECT_INTERVAL_SECONDS,
    ) -> None:
        self._explicit_port = port
        self._baud = baud
        self._reconnect_interval = reconnect_interval

        self._state_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._serial: serial.Serial | None = None
        self._active_port: str = ""
        self._paused: bool = False

    @property
    def active_port(self) -> str:
        with self._state_lock:
            return self._active_port

    def is_connected(self) -> bool:
        with self._state_lock:
            return bool(
                self._serial is not None and getattr(self._serial, "is_open", True)
            )

    def start(self, port: str | None = None, baud: int | None = None) -> bool:
        """Start the background serial reader/reconnect thread if not already running."""
        with self._state_lock:
            if port is not None:
                self._explicit_port = port
            if baud is not None:
                self._baud = baud
            self._paused = False
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="esp32-serial-bridge",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the background thread and close any open serial port."""
        self._stop_event.set()
        self._close_serial()
        with self._state_lock:
            thread = self._thread
        if (
            thread is not None
            and thread.is_alive()
            and threading.current_thread() is not thread
        ):
            thread.join(timeout=timeout)

    def pause(self, wait_timeout: float = 1.0) -> None:
        """Temporarily release the COM port (e.g., for browser Web Serial)."""
        with self._state_lock:
            self._paused = True
        self._close_serial()
        # Give the Windows serial driver a moment to release the COM handle cleanly
        deadline = time.monotonic() + wait_timeout
        while self.is_connected() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        button_state.mark_disconnected()

    def resume(self) -> None:
        """Resume serial polling after pause()."""
        with self._state_lock:
            self._paused = False

    def _close_serial(self) -> None:
        with self._write_lock:
            with self._state_lock:
                ser = self._serial
                self._serial = None
                self._active_port = ""
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass

    def send_command(self, command: str) -> bool:
        """
        Thread-safely write a newline-terminated command to the ESP32-S3.
        Returns True if written, False if disconnected or write failed (never raises).
        """
        payload = f"{command.strip()}\n".encode("utf-8")
        with self._write_lock:
            with self._state_lock:
                ser = self._serial
            if ser is None or not getattr(ser, "is_open", True):
                return False
            try:
                ser.write(payload)
                ser.flush()
                return True
            except (serial.SerialException, OSError, ValueError) as exc:
                logger.warning(
                    "ESP32-S3 serial write failed (%s); reconnecting...", exc
                )

        self._close_serial()
        button_state.mark_disconnected()
        return False

    def _handle_incoming_line(self, raw_line: str, port_name: str) -> None:
        event = parse_serial_line(raw_line)
        if not event:
            return
        ev_name = event["event"].lower()
        if ev_name in ("trigger_mic", "button_press", "ready", "heartbeat"):
            if ev_name in ("trigger_mic", "button_press"):
                logger.info(
                    "ESP32-S3 %s received on GPIO %s (%s)",
                    ev_name.upper(),
                    event.get("pin", 4),
                    port_name,
                )
            button_state.record_event(
                event=ev_name,
                pin=int(event.get("pin", 4)),
                port=port_name,
            )

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._state_lock:
                paused = self._paused
                explicit_port = self._explicit_port
                baud = self._baud

            if paused:
                self._stop_event.wait(0.25)
                continue

            target_port = resolve_serial_port(explicit_port)
            if not target_port:
                button_state.mark_disconnected()
                self._stop_event.wait(self._reconnect_interval)
                continue

            ser: serial.Serial | None = None
            try:
                ser = serial.Serial(target_port, baudrate=baud, timeout=0.1)
                with self._state_lock:
                    if self._paused or self._stop_event.is_set():
                        ser.close()
                        ser = None
                        continue
                    self._serial = ser
                    self._active_port = target_port

                logger.info("Connected to ESP32-S3 on %s @ %d baud", target_port, baud)
                button_state.record_event("ready", pin=4, port=target_port)
                opened_at = last_liveness_refresh = time.monotonic()
                rx_buffer = ""
                received_any = False
                warned_silent = False

                while not self._stop_event.is_set():
                    with self._state_lock:
                        if self._paused or self._serial is not ser:
                            break
                    chunk = ser.readline().decode("utf-8", errors="ignore")
                    if chunk:
                        received_any = True
                        rx_buffer += chunk
                        while "\n" in rx_buffer or "\r" in rx_buffer:
                            line, sep, rest = (
                                rx_buffer.replace("\r\n", "\n")
                                .replace("\r", "\n")
                                .partition("\n")
                            )
                            if not sep:
                                break
                            rx_buffer = rest
                            if line.strip():
                                self._handle_incoming_line(line, target_port)
                        last_liveness_refresh = time.monotonic()
                    else:
                        now = time.monotonic()
                        if (
                            not received_any
                            and not warned_silent
                            and now - opened_at >= SILENT_PORT_WARN_SECONDS
                        ):
                            warned_silent = True
                            logger.warning(
                                "%s is open but the device has sent no data for %.0fs. "
                                "'ESP32 Ready' only means the COM port opened (the bridge "
                                "synthesises heartbeats). Fine if your firmware is silent until a "
                                "button press; otherwise check firmware, port and cable.",
                                target_port,
                                SILENT_PORT_WARN_SECONDS,
                            )
                        if now - last_liveness_refresh >= LIVENESS_REFRESH_SECONDS:
                            button_state.record_event(
                                "heartbeat", pin=4, port=target_port
                            )
                            last_liveness_refresh = now
            except (serial.SerialException, OSError, ValueError, TypeError) as exc:
                logger.debug(
                    "ESP32-S3 unavailable on %s (%s). Retrying in %.1fs...",
                    target_port,
                    exc,
                    self._reconnect_interval,
                )
            finally:
                self._close_serial()
                button_state.mark_disconnected()

            if not self._stop_event.is_set():
                self._stop_event.wait(self._reconnect_interval)


# Singleton in-process bridge instance
bridge = ESP32SerialBridge()


def start_serial_bridge(
    port: str | None = None, baud: int = DEFAULT_BAUD
) -> ESP32SerialBridge:
    """Start the singleton in-process ESP32-S3 serial bridge."""
    bridge.start(port=port, baud=baud)
    return bridge


def stop_serial_bridge() -> None:
    """Stop the singleton in-process ESP32-S3 serial bridge."""
    bridge.stop()


def send_command(command: str) -> bool:
    """Write an arbitrary command line (e.g. RECOGNIZED, NOT_RECOGNIZED, RESET) to ESP32-S3."""
    return bridge.send_command(command)


def send_recognized() -> bool:
    """Turn ON Green LED (GPIO 6) for 2.5s by sending RECOGNIZED\\n to ESP32-S3."""
    led_state.set_audio_detected(True, source="recognized", force_pulse=True)
    return bridge.send_command(_led_command(True))


def send_not_recognized() -> bool:
    """Turn ON Red LED (GPIO 5) for 2.5s by sending NOT_RECOGNIZED\\n to ESP32-S3."""
    led_state.set_audio_detected(False, source="not_recognized", force_pulse=True)
    return bridge.send_command(_led_command(False))


def send_audio_state(detected: bool, source: str = "live_mic") -> bool:
    """Live level indication while recording: Green = audio detected, Red = no audio."""
    led_state.set_audio_detected(detected, source=source)
    return bridge.send_command(_led_command(detected))


def send_reset() -> bool:
    """Turn OFF both LEDs immediately by sending RESET\\n to ESP32-S3."""
    return bridge.send_command("RESET")


def should_autostart_serial_bridge() -> bool:
    """
    Determine whether Django should automatically start the in-process serial bridge.
    Skips tests, migrations, management commands, and Django's autoreloader parent process.
    """
    if "pytest" in sys.modules:
        return False

    auto_flag = os.getenv("ESP32_AUTO_BRIDGE", "true").strip().lower()
    if auto_flag not in ("1", "true", "yes"):
        return False

    argv = [arg.lower() for arg in sys.argv]
    is_manage_py = any(arg.endswith("manage.py") for arg in argv[:1])

    if "test" in argv:
        return False

    if "runserver" in argv:
        # Only start in the serving child process (or directly when --noreload is passed)
        return os.environ.get("RUN_MAIN") == "true" or "--noreload" in argv

    if is_manage_py:
        # Do not grab the COM port during migrate, makemigrations, shell, check, etc.
        return False

    # WSGI / ASGI server (gunicorn, waitress, daphne, uvicorn)
    return True


# ---------------------------------------------------------------------------
# Standalone CLI HTTP-to-Serial Bridge Mode
# ---------------------------------------------------------------------------


def post_hardware_event(
    server_url: str,
    api_key: str,
    event_payload: dict[str, Any],
    port_name: str,
    timeout: float = 3.0,
    session: requests.Session | None = None,
) -> bool:
    """Forward a hardware event to Django over HTTP. Returns True on HTTP 2xx."""
    endpoint = f"{server_url.rstrip('/')}/assessments/api/hardware/button/"
    body = {
        "event": event_payload["event"],
        "pin": event_payload.get("pin", 4),
        "port": port_name,
    }
    client = session or requests
    try:
        resp = client.post(
            endpoint,
            json=body,
            headers={"X-ESP32-API-Key": api_key},
            timeout=timeout,
        )
        if resp.ok:
            return True
        if resp.status_code == 401:
            print(
                "[bridge] Server returned 401 (ESP32_API_KEY mismatch). "
                "Check .env ESP32_API_KEY.",
                file=sys.stderr,
            )
        else:
            print(
                f"[bridge] Server returned {resp.status_code}: {resp.text}",
                file=sys.stderr,
            )
        return False
    except requests.RequestException as exc:
        print(f"[bridge] Failed to reach {endpoint}: {exc}", file=sys.stderr)
        return False


def fetch_led_state(
    server_url: str,
    api_key: str,
    timeout: float = 2.0,
    session: requests.Session | None = None,
) -> dict[str, Any] | None:
    """Fetch current desired LED state from Django over HTTP."""
    endpoint = f"{server_url.rstrip('/')}/assessments/api/hardware/led/"
    client = session or requests
    try:
        resp = client.get(
            endpoint,
            headers={"X-ESP32-API-Key": api_key},
            timeout=timeout,
        )
        if resp.ok:
            data = resp.json()
            return data if isinstance(data, dict) else None
    except (requests.RequestException, ValueError):
        pass
    return None


def _write_led_if_changed(
    ser: serial.Serial,
    led_data: dict[str, Any] | None,
    last_state: tuple[bool, bool, int] | None,
) -> tuple[bool, bool, int] | None:
    if not led_data:
        return last_state
    state_key = (
        bool(led_data.get("green_led")),
        bool(led_data.get("red_led")),
        int(led_data.get("seq", 0)),
    )
    if state_key == last_state:
        return last_state
    # Only emit on an actual state change after initial baseline
    if last_state is None and led_data.get("source") == "startup":
        return state_key
    cmd = format_recognition_command(led_data)
    ser.write(cmd.encode("utf-8"))
    ser.flush()
    print(f"[bridge] Sent {cmd.strip()}")
    return state_key


def run_bridge(port: str | None, baud: int, server_url: str, api_key: str) -> None:
    """Standalone loop syncing ESP32-S3 serial events with Django HTTP endpoints."""
    if not api_key:
        raise SystemExit(
            "ESP32_API_KEY is not configured. Set ESP32_API_KEY in .env or pass --api-key."
        )

    print(f"[bridge] Syncing ESP32-S3 with {server_url}")
    session = requests.Session()
    while True:
        target_port = resolve_serial_port(port)
        if not target_port:
            print(
                "[bridge] No ESP32-S3 serial port found. Retrying in 2s...",
                file=sys.stderr,
            )
            time.sleep(RECONNECT_INTERVAL_SECONDS)
            continue

        try:
            with serial.Serial(target_port, baudrate=baud, timeout=0.1) as ser:
                print(f"[bridge] Connected to {target_port} @ {baud} baud")
                post_hardware_event(
                    server_url,
                    api_key,
                    {"event": "ready", "pin": 4},
                    target_port,
                    session=session,
                )
                last_led_state = _write_led_if_changed(
                    ser,
                    fetch_led_state(server_url, api_key, session=session),
                    None,
                )
                last_led_poll = time.monotonic()

                while True:
                    raw = ser.readline().decode("utf-8", errors="ignore")
                    if raw:
                        event = parse_serial_line(raw)
                        if event and event["event"] in (
                            "trigger_mic",
                            "button_press",
                            "ready",
                            "heartbeat",
                        ):
                            if event["event"] in ("trigger_mic", "button_press"):
                                print(
                                    f"[bridge] {event['event'].upper()} on GPIO {event['pin']} -> triggering mic"
                                )
                            post_hardware_event(
                                server_url, api_key, event, target_port, session=session
                            )

                    now = time.monotonic()
                    if now - last_led_poll >= LED_POLL_INTERVAL_SECONDS:
                        last_led_poll = now
                        led_data = fetch_led_state(server_url, api_key, session=session)
                        last_led_state = _write_led_if_changed(
                            ser, led_data, last_led_state
                        )
        except serial.SerialException as exc:
            print(
                f"[bridge] Serial error on {target_port}: {exc}. Reconnecting in 2s...",
                file=sys.stderr,
            )
            time.sleep(RECONNECT_INTERVAL_SECONDS)


def main() -> None:
    cfg = get_config()
    parser = argparse.ArgumentParser(
        description="ESP32-S3 GPIO 4 pushbutton & GPIO 5/6 LED serial bridge"
    )
    parser.add_argument(
        "--port",
        default=get_configured_serial_port() or "",
        help="Serial port (e.g. COM3 or /dev/ttyACM0; defaults to ESP32_SERIAL_PORT or auto-detect)",
    )
    parser.add_argument(
        "--baud",
        type=int,
        default=DEFAULT_BAUD,
        help="Serial baud rate (default: 115200)",
    )
    parser.add_argument(
        "--server",
        default=os.getenv("DJANGO_SERVER_URL", DEFAULT_SERVER),
        help="Django base URL",
    )
    parser.add_argument(
        "--api-key", default=cfg.esp32_api_key, help="ESP32_API_KEY value"
    )
    args = parser.parse_args()

    try:
        run_bridge(args.port or None, args.baud, args.server, args.api_key)
    except KeyboardInterrupt:
        print("\n[bridge] Stopped.")


if __name__ == "__main__":
    main()
