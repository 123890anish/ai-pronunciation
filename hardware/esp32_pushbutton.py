"""
MicroPython firmware for ESP32-S3 pushbutton mic trigger + 2-Relay / 2-LED audio indicator.

Wiring:
    - Pushbutton: one side -> GPIO 4, other side -> GND (internal pull-up: idle=1, pressed=0)
    - Relay Module 1 (Green LED - Audio Detected): IN1 -> GPIO 5, VCC -> 5V/3V3, GND -> GND
    - Relay Module 2 (Red LED   - No Audio):       IN2 -> GPIO 6, VCC -> 5V/3V3, GND -> GND

Note on Relay Polarity:
    Most 2-channel relay modules are active-LOW (IN=0 turns relay ON).
    Set RELAY_ACTIVE_LOW = False if your relay module is active-HIGH.
"""

import json
import sys
import time
import uselect
from machine import Pin

BUTTON_PIN = 4
GREEN_RELAY_PIN = 5
RED_RELAY_PIN = 6
RELAY_ACTIVE_LOW = True

DEBOUNCE_MS = 50
POLL_MS = 10
HEARTBEAT_MS = 5000

_green_on = False
_red_on = True


def _write_relay_pin(pin: Pin, active: bool) -> None:
    if RELAY_ACTIVE_LOW:
        pin.value(0 if active else 1)
    else:
        pin.value(1 if active else 0)


def set_relays(green_pin: Pin, red_pin: Pin, green_on: bool, red_on: bool) -> None:
    global _green_on, _red_on
    _green_on = bool(green_on)
    _red_on = bool(red_on)
    _write_relay_pin(green_pin, _green_on)
    _write_relay_pin(red_pin, _red_on)


def emit(event: str, seq: int = 0) -> None:
    print(
        '{"event":"%s","pin":%d,"seq":%d,"green":%d,"red":%d,"audio_detected":%s}'
        % (
            event,
            BUTTON_PIN,
            seq,
            1 if _green_on else 0,
            1 if _red_on else 0,
            "true" if _green_on else "false",
        )
    )


def handle_serial_command(raw_line: str, green_pin: Pin, red_pin: Pin, seq: int) -> None:
    line = raw_line.strip()
    if not line:
        return

    if line.startswith("{"):
        try:
            payload = json.loads(line)
        except Exception:
            return
        if isinstance(payload, dict):
            if "audio_detected" in payload and "green" not in payload:
                detected = bool(payload.get("audio_detected"))
                set_relays(green_pin, red_pin, detected, not detected)
                emit("led_state", seq)
                return
            if payload.get("cmd") == "led" or "green" in payload or "red" in payload:
                green_val = bool(payload.get("green", False))
                red_val = bool(payload.get("red", not green_val))
                set_relays(green_pin, red_pin, green_val, red_val)
                emit("led_state", seq)
                return
        return

    upper = line.upper()
    if upper in ("AUDIO_DETECTED", "GREEN", "CMD:AUDIO_DETECTED"):
        set_relays(green_pin, red_pin, True, False)
        emit("led_state", seq)
    elif upper in ("NO_AUDIO", "RED", "CMD:NO_AUDIO"):
        set_relays(green_pin, red_pin, False, True)
        emit("led_state", seq)
    elif upper in ("OFF", "LEDS_OFF"):
        set_relays(green_pin, red_pin, False, False)
        emit("led_state", seq)


def main() -> None:
    button = Pin(BUTTON_PIN, Pin.IN, Pin.PULL_UP)
    green_pin = Pin(GREEN_RELAY_PIN, Pin.OUT)
    red_pin = Pin(RED_RELAY_PIN, Pin.OUT)

    # Default state on boot: no audio detected -> Red Relay / Red LED ON
    set_relays(green_pin, red_pin, False, True)

    poller = uselect.poll()
    poller.register(sys.stdin, uselect.POLLIN)
    rx_buffer = ""

    last_raw = button.value()
    stable_state = last_raw
    last_change_ms = time.ticks_ms()
    last_heartbeat_ms = last_change_ms
    press_seq = 0

    emit("ready", press_seq)

    while True:
        # Read non-blocking USB serial commands for the 2 relay modules
        while poller.poll(0):
            ch = sys.stdin.read(1)
            if not ch:
                break
            if ch in ("\n", "\r"):
                if rx_buffer:
                    handle_serial_command(rx_buffer, green_pin, red_pin, press_seq)
                    rx_buffer = ""
            else:
                if len(rx_buffer) < 256:
                    rx_buffer += ch

        now = time.ticks_ms()
        raw = button.value()

        if raw != last_raw:
            last_raw = raw
            last_change_ms = now

        if (
            raw != stable_state
            and time.ticks_diff(now, last_change_ms) >= DEBOUNCE_MS
        ):
            stable_state = raw
            if stable_state == 0:
                press_seq += 1
                emit("button_press", press_seq)
            else:
                emit("button_release", press_seq)

        if time.ticks_diff(now, last_heartbeat_ms) >= HEARTBEAT_MS:
            last_heartbeat_ms = now
            emit("heartbeat", press_seq)

        time.sleep_ms(POLL_MS)


if __name__ == "__main__":
    main()
