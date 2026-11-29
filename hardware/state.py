"""
Thread-safe in-memory state for ESP32-S3 hardware pushbutton and 2-relay LED control.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

HEARTBEAT_TIMEOUT_SECONDS = 12.0


@dataclass(frozen=True)
class HardwareButtonSnapshot:
    seq: int
    connected: bool
    pin: int
    port: str
    last_press_at: float | None
    last_seen_at: float | None


@dataclass(frozen=True)
class HardwareLEDSnapshot:
    audio_detected: bool
    green_led: bool
    red_led: bool
    seq: int
    source: str
    updated_at: float | None


class HardwareButtonState:
    """Tracks pushbutton press sequence, SSE change notifications, and bridge liveness."""

    def __init__(self, default_pin: int = 4) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self._pin = default_pin
        self._port = ""
        self._last_press_at: float | None = None
        self._last_seen_at: float | None = None

    def record_event(
        self,
        event: str,
        pin: int = 4,
        port: str = "",
        now: float | None = None,
    ) -> HardwareButtonSnapshot:
        timestamp = time.time() if now is None else now
        normalized = str(event).strip().lower()
        with self._cond:
            self._pin = pin
            if port:
                self._port = port
            self._last_seen_at = timestamp
            if normalized in ("button_press", "trigger_mic"):
                self._seq += 1
                self._last_press_at = timestamp
            snap = self._snapshot_locked(timestamp)
            self._cond.notify_all()
            return snap

    def mark_disconnected(self) -> HardwareButtonSnapshot:
        with self._cond:
            self._last_seen_at = None
            snap = self._snapshot_locked(time.time())
            self._cond.notify_all()
            return snap

    def wait_for_change(
        self, last_seq: int, timeout: float = 15.0
    ) -> HardwareButtonSnapshot:
        """Block until seq advances beyond last_seq, state changes, or timeout elapses."""
        with self._cond:
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            return self._snapshot_locked(time.time())

    def snapshot(self, now: float | None = None) -> HardwareButtonSnapshot:
        timestamp = time.time() if now is None else now
        with self._lock:
            return self._snapshot_locked(timestamp)

    def reset(self) -> None:
        with self._cond:
            self._seq = 0
            self._port = ""
            self._last_press_at = None
            self._last_seen_at = None
            self._cond.notify_all()

    def _snapshot_locked(self, now: float) -> HardwareButtonSnapshot:
        connected = (
            self._last_seen_at is not None
            and (now - self._last_seen_at) <= HEARTBEAT_TIMEOUT_SECONDS
        )
        return HardwareButtonSnapshot(
            seq=self._seq,
            connected=connected,
            pin=self._pin,
            port=self._port,
            last_press_at=self._last_press_at,
            last_seen_at=self._last_seen_at,
        )


class HardwareLEDState:
    """
    Tracks desired state of the 2 relay modules and 2 LEDs:
    - audio_detected=True  -> Green LED / Relay 1 ON,  Red LED / Relay 2 OFF
    - audio_detected=False -> Green LED / Relay 1 OFF, Red LED / Relay 2 ON
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._audio_detected = False
        self._seq = 0
        self._source = "startup"
        self._updated_at: float | None = None

    def set_audio_detected(
        self,
        detected: bool,
        source: str = "local",
        now: float | None = None,
        force_pulse: bool = False,
    ) -> HardwareLEDSnapshot:
        timestamp = time.time() if now is None else now
        flag = bool(detected)
        with self._lock:
            if force_pulse or flag != self._audio_detected or self._updated_at is None:
                self._seq += 1
            self._audio_detected = flag
            self._source = source
            self._updated_at = timestamp
            return self._snapshot_locked()

    def snapshot(self) -> HardwareLEDSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def to_dict(self) -> dict[str, object]:
        snap = self.snapshot()
        return {
            "audio_detected": snap.audio_detected,
            "green_led": snap.green_led,
            "red_led": snap.red_led,
            "seq": snap.seq,
            "source": snap.source,
            "updated_at": snap.updated_at,
        }

    def reset(self) -> None:
        with self._lock:
            self._audio_detected = False
            self._seq = 0
            self._source = "startup"
            self._updated_at = None

    def _snapshot_locked(self) -> HardwareLEDSnapshot:
        return HardwareLEDSnapshot(
            audio_detected=self._audio_detected,
            green_led=self._audio_detected,
            red_led=not self._audio_detected,
            seq=self._seq,
            source=self._source,
            updated_at=self._updated_at,
        )


button_state = HardwareButtonState()
led_state = HardwareLEDState()
