"""Tests for ESP32-S3 GPIO 4 pushbutton hardware integration."""

from __future__ import annotations

import io
import json
import tempfile
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import serial
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from hardware.serial_bridge import (
    ESP32SerialBridge,
    bridge,
    detect_esp32_port,
    format_led_command,
    format_recognition_command,
    parse_serial_line,
    resolve_serial_port,
    send_not_recognized,
    send_recognized,
)
from hardware.state import (
    HardwareButtonState,
    HardwareLEDState,
    button_state,
    led_state,
)
from pipeline.assessment_pipeline import run_assessment
from pipeline.transcription_pipeline import TranscriptionResult


class HardwareStateUnitTests(TestCase):
    def test_state_increments_seq_only_on_button_press(self):
        state = HardwareButtonState()
        snap = state.record_event("ready", pin=4, port="COM3", now=100.0)
        self.assertEqual(snap.seq, 0)
        self.assertTrue(snap.connected)
        self.assertEqual(snap.port, "COM3")

        snap = state.record_event("button_press", pin=4, port="COM3", now=101.0)
        self.assertEqual(snap.seq, 1)
        self.assertEqual(snap.last_press_at, 101.0)

        snap = state.record_event("heartbeat", pin=4, port="COM3", now=105.0)
        self.assertEqual(snap.seq, 1)
        self.assertTrue(snap.connected)

        # Past HEARTBEAT_TIMEOUT_SECONDS (12s) -> disconnected
        expired = state.snapshot(now=120.0)
        self.assertFalse(expired.connected)


class SerialLineParserTests(TestCase):
    def test_parses_json_and_plain_lines(self):
        self.assertEqual(
            parse_serial_line('{"event":"button_press","pin":4,"seq":3}\n'),
            {"event": "button_press", "pin": 4, "seq": 3},
        )
        self.assertEqual(
            parse_serial_line("BUTTON_PRESS\r\n"),
            {"event": "button_press", "pin": 4, "seq": 0},
        )
        self.assertEqual(
            parse_serial_line("TRIGGER_MIC\n"),
            {"event": "trigger_mic", "pin": 4, "seq": 0},
        )
        self.assertIsNone(parse_serial_line("   "))
        self.assertIsNone(parse_serial_line("{bad json"))

    def test_format_recognition_command(self):
        self.assertEqual(
            format_recognition_command({"green_led": True, "audio_detected": True}),
            "RECOGNIZED\n",
        )
        self.assertEqual(
            format_recognition_command({"green_led": False, "audio_detected": False}),
            "NOT_RECOGNIZED\n",
        )


class HardwareButtonAPITests(TestCase):
    def setUp(self):
        button_state.reset()
        self.user = User.objects.create_user(
            username="hwuser", email="hw@example.com", password="PasswordHW123!"
        )
        self.client = Client()
        self.url = reverse("api_hardware_button")

    def test_get_requires_authentication(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 401)

    def test_post_requires_valid_esp32_api_key(self):
        with patch(
            "assessments.views.get_config",
            return_value=SimpleNamespace(esp32_api_key="secret-hw-key"),
        ):
            resp = self.client.post(
                self.url,
                data=json.dumps({"event": "button_press", "pin": 4}),
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 401)

    def test_post_button_press_updates_authenticated_poll(self):
        self.client.login(username="hwuser", password="PasswordHW123!")

        with patch(
            "assessments.views.get_config",
            return_value=SimpleNamespace(esp32_api_key="secret-hw-key"),
        ):
            post_resp = self.client.post(
                self.url,
                data=json.dumps({"event": "button_press", "pin": 4, "port": "COM3"}),
                content_type="application/json",
                HTTP_X_ESP32_API_KEY="secret-hw-key",
            )

        self.assertEqual(post_resp.status_code, 200)
        self.assertEqual(post_resp.json()["seq"], 1)
        self.assertTrue(post_resp.json()["connected"])

        get_resp = self.client.get(self.url)
        self.assertEqual(get_resp.status_code, 200)
        data = get_resp.json()
        self.assertEqual(data["seq"], 1)
        self.assertTrue(data["connected"])
        self.assertEqual(data["pin"], 4)
        self.assertEqual(data["port"], "COM3")
        self.assertIn("led", data)


class HardwareLEDStateUnitTests(TestCase):
    def test_led_state_defaults_to_red_and_toggles(self):
        state = HardwareLEDState()
        initial = state.snapshot()
        self.assertFalse(initial.audio_detected)
        self.assertFalse(initial.green_led)
        self.assertTrue(initial.red_led)

        on_snap = state.set_audio_detected(True, source="live_mic", now=10.0)
        self.assertTrue(on_snap.audio_detected)
        self.assertTrue(on_snap.green_led)
        self.assertFalse(on_snap.red_led)
        self.assertEqual(on_snap.seq, 1)

        off_snap = state.set_audio_detected(False, source="no_audio", now=11.0)
        self.assertFalse(off_snap.audio_detected)
        self.assertFalse(off_snap.green_led)
        self.assertTrue(off_snap.red_led)
        self.assertEqual(off_snap.seq, 2)

    def test_format_led_command(self):
        cmd = format_led_command(
            {"green_led": True, "red_led": False, "audio_detected": True}
        )
        self.assertTrue(cmd.endswith("\n"))
        parsed = json.loads(cmd.strip())
        self.assertEqual(
            parsed,
            {"cmd": "led", "green": 1, "red": 0, "audio_detected": True},
        )


class HardwareLEDAPITests(TestCase):
    def setUp(self):
        led_state.reset()
        self.user = User.objects.create_user(
            username="leduser", email="led@example.com", password="PasswordLED123!"
        )
        self.client = Client()
        self.url = reverse("api_hardware_led")

    def test_get_requires_auth_or_esp32_key(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 401)

    def test_esp32_key_can_read_led_state(self):
        led_state.set_audio_detected(True, source="local_audio")
        with patch(
            "assessments.views.get_config",
            return_value=SimpleNamespace(esp32_api_key="secret-hw-key"),
        ):
            resp = self.client.get(self.url, HTTP_X_ESP32_API_KEY="secret-hw-key")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["audio_detected"])
        self.assertTrue(data["green_led"])
        self.assertFalse(data["red_led"])

    def test_authenticated_browser_can_update_led_state(self):
        self.client.login(username="leduser", password="PasswordLED123!")
        post_on = self.client.post(
            self.url,
            data=json.dumps({"audio_detected": True, "source": "live_mic"}),
            content_type="application/json",
        )
        self.assertEqual(post_on.status_code, 200)
        self.assertTrue(post_on.json()["green_led"])
        self.assertFalse(post_on.json()["red_led"])

        post_off = self.client.post(
            self.url,
            data=json.dumps({"audio_detected": False, "source": "live_mic"}),
            content_type="application/json",
        )
        self.assertEqual(post_off.status_code, 200)
        self.assertFalse(post_off.json()["green_led"])
        self.assertTrue(post_off.json()["red_led"])


class PipelineFallbackLEDTests(TestCase):
    def setUp(self):
        led_state.reset()
        self.user = User.objects.create_user(
            username="fallbackuser",
            email="fallback@example.com",
            password="PasswordFB123!",
        )

    @staticmethod
    def _make_wav_bytes(amplitude: float) -> bytes:
        sr = 16000
        t = np.linspace(0, 0.4, int(sr * 0.4), endpoint=False, dtype=np.float32)
        samples = amplitude * np.sin(2.0 * np.pi * 440.0 * t)
        pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        return buf.getvalue()

    def test_assessment_pipeline_sets_leds_even_when_api_key_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mock_cfg = SimpleNamespace(
                app=SimpleNamespace(language="en"),
                audio=SimpleNamespace(
                    max_upload_mb=20,
                    max_duration_seconds=180,
                    normalize_to_wav=False,
                    allowed_extensions=["wav"],
                    allowed_mime_types=["audio/wav"],
                    media_root=tmpdir,
                ),
            )
            failed_stt = TranscriptionResult(
                success=False,
                transcript="",
                error_message="Gemini transcription error: API key not valid.",
            )

            with (
                override_settings(MEDIA_ROOT=tmpdir),
                patch("pipeline.assessment_pipeline.get_config", return_value=mock_cfg),
                patch("audio.validators.get_config", return_value=mock_cfg),
                patch("audio.recorder.get_config", return_value=mock_cfg),
                patch("audio.processor.get_config", return_value=mock_cfg),
                patch(
                    "pipeline.assessment_pipeline.run_transcription_pipeline",
                    return_value=failed_stt,
                ),
            ):
                loud_file = SimpleUploadedFile(
                    "speech.wav", self._make_wav_bytes(0.3), content_type="audio/wav"
                )
                out_loud = run_assessment(
                    self.user, loud_file, "speech.wav", "audio/wav"
                )
                self.assertFalse(out_loud.success)
                self.assertTrue(out_loud.audio_detected)
                self.assertIn("Green LED", out_loud.error_message)
                self.assertTrue(led_state.snapshot().green_led)
                self.assertFalse(led_state.snapshot().red_led)

                silent_file = SimpleUploadedFile(
                    "silent.wav", self._make_wav_bytes(0.0), content_type="audio/wav"
                )
                out_silent = run_assessment(
                    self.user, silent_file, "silent.wav", "audio/wav"
                )
                self.assertFalse(out_silent.success)
                self.assertFalse(out_silent.audio_detected)
                self.assertIn("Red LED", out_silent.error_message)
                self.assertFalse(led_state.snapshot().green_led)
                self.assertTrue(led_state.snapshot().red_led)


class SerialBridgeHelperTests(TestCase):
    def setUp(self):
        button_state.reset()
        led_state.reset()

    def test_resolve_serial_port_prefers_env_and_falls_back_to_esp32(self):
        with patch.dict("os.environ", {"ESP32_SERIAL_PORT": "COM9"}):
            self.assertEqual(resolve_serial_port(), "COM9")

        fake_ports = [
            SimpleNamespace(
                device="COM4",
                description="Standard Serial over Bluetooth link",
                hwid="BTHENUM\\{00001101}",
                manufacturer="Microsoft",
            ),
            SimpleNamespace(
                device="COM7",
                description="USB JTAG/serial debug unit",
                hwid="USB VID:PID=303A:1001",
                manufacturer="Espressif",
            ),
        ]
        with (
            patch.dict("os.environ", {"ESP32_SERIAL_PORT": ""}),
            patch(
                "hardware.serial_bridge.list_ports.comports", return_value=fake_ports
            ),
        ):
            self.assertEqual(detect_esp32_port(), "COM7")
            self.assertEqual(resolve_serial_port(), "COM7")

    def test_send_recognized_and_not_recognized_write_serial_and_handle_disconnect(
        self,
    ):
        fake_ser = MagicMock()
        fake_ser.is_open = True

        with patch.object(bridge, "_serial", fake_ser):
            self.assertTrue(send_recognized())
            fake_ser.write.assert_called_with(b"RECOGNIZED\n")
            self.assertTrue(led_state.snapshot().green_led)

            self.assertTrue(send_not_recognized())
            fake_ser.write.assert_called_with(b"NOT_RECOGNIZED\n")
            self.assertTrue(led_state.snapshot().red_led)

        # Disconnected / SerialException must not raise
        broken_ser = MagicMock()
        broken_ser.is_open = True
        broken_ser.write.side_effect = serial.SerialException("Device disconnected")
        local_bridge = ESP32SerialBridge()
        local_bridge._serial = broken_ser
        self.assertFalse(local_bridge.send_command("RECOGNIZED"))
        self.assertFalse(local_bridge.is_connected())

        with patch.object(bridge, "_serial", None):
            self.assertFalse(send_recognized())
            self.assertFalse(send_not_recognized())


class HardwareSSEAndRecordViewTests(TestCase):
    def setUp(self):
        button_state.reset()
        led_state.reset()
        self.user = User.objects.create_user(
            username="sseuser", email="sse@example.com", password="PasswordSSE123!"
        )
        self.client = Client()

    def test_sse_events_endpoint_requires_auth_and_streams_status(self):
        url = reverse("api_hardware_events")
        unauth = self.client.get(url + "?once=1")
        self.assertEqual(unauth.status_code, 401)

        self.client.login(username="sseuser", password="PasswordSSE123!")
        button_state.record_event("trigger_mic", pin=4, port="COM7", now=100.0)
        resp = self.client.get(url + "?once=1")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/event-stream", resp["Content-Type"])
        body = b"".join(resp.streaming_content).decode("utf-8")
        self.assertIn("event: status", body)
        self.assertIn('"seq": 1', body)

    def test_record_view_triggers_recognized_and_not_recognized_leds(self):
        self.client.login(username="sseuser", password="PasswordSSE123!")
        url = reverse("assessment_record")

        # 1. Recognized audio -> send_recognized()
        ok_result = SimpleNamespace(
            success=True,
            assessment_id=1,
            original_transcript="Hello world",
            error_message="",
        )
        audio_ok = SimpleUploadedFile(
            "ok.wav", b"RIFF0000WAVEfmt ", content_type="audio/wav"
        )
        with (
            patch(
                "assessments.views.process_user_audio_assessment",
                return_value=ok_result,
            ),
            patch("assessments.views.send_recognized") as mock_rec,
            patch("assessments.views.send_not_recognized") as mock_not_rec,
        ):
            resp = self.client.post(
                url,
                {"audio_file": audio_ok},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(resp.status_code, 200)
            mock_rec.assert_called_once()
            mock_not_rec.assert_not_called()

        # 2. Failed / unrecognized audio -> send_not_recognized()
        fail_result = SimpleNamespace(
            success=False,
            assessment_id=None,
            original_transcript="",
            error_message="No speech detected.",
        )
        audio_fail = SimpleUploadedFile(
            "empty.wav", b"RIFF0000WAVEfmt ", content_type="audio/wav"
        )
        with (
            patch(
                "assessments.views.process_user_audio_assessment",
                return_value=fail_result,
            ),
            patch("assessments.views.send_recognized") as mock_rec,
            patch("assessments.views.send_not_recognized") as mock_not_rec,
        ):
            resp = self.client.post(
                url,
                {"audio_file": audio_fail},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(resp.status_code, 400)
            mock_not_rec.assert_called_once()
            mock_rec.assert_not_called()


class LiveLedAndButtonNavigationTests(TestCase):
    """Fixes for: live Green/Red LED while recording, firmware vocabulary, button on every page."""

    def setUp(self):
        button_state.reset()
        led_state.reset()
        self.user = User.objects.create_user(
            username="navuser", email="nav@example.com", password="PasswordNAV123!"
        )
        self.client = Client()
        self.client.login(username="navuser", password="PasswordNAV123!")

    def test_led_command_vocabulary_follows_esp32_firmware_setting(self):
        from hardware.serial_bridge import _led_command

        with patch.dict("os.environ", {"ESP32_FIRMWARE": ""}):
            self.assertEqual(_led_command(True), "RECOGNIZED")
            self.assertEqual(_led_command(False), "NOT_RECOGNIZED")
        with patch.dict("os.environ", {"ESP32_FIRMWARE": "micropython"}):
            self.assertEqual(_led_command(True), "AUDIO_DETECTED")
            self.assertEqual(_led_command(False), "NO_AUDIO")
        with patch.dict("os.environ", {"ESP32_FIRMWARE": "typo"}):
            self.assertEqual(_led_command(True), "RECOGNIZED")  # safe default

    def test_send_audio_state_writes_level_command_and_updates_state(self):
        from hardware.serial_bridge import send_audio_state

        fake_ser = MagicMock()
        fake_ser.is_open = True
        with (
            patch.object(bridge, "_serial", fake_ser),
            patch.dict("os.environ", {"ESP32_FIRMWARE": "micropython"}),
        ):
            self.assertTrue(send_audio_state(True))
            fake_ser.write.assert_called_with(b"AUDIO_DETECTED\n")
            self.assertTrue(led_state.snapshot().green_led)
            self.assertTrue(send_audio_state(False))
            fake_ser.write.assert_called_with(b"NO_AUDIO\n")
            self.assertTrue(led_state.snapshot().red_led)

    def test_live_mic_post_drives_hardware_but_plain_browser_post_does_not(self):
        url = reverse("api_hardware_led")
        with patch("assessments.views.send_audio_state") as live:
            resp = self.client.post(
                url,
                data=json.dumps({"audio_detected": True, "source": "live_mic"}),
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)
            live.assert_called_once_with(True, source="live_mic")
        with patch("assessments.views.send_audio_state") as live:
            self.client.post(
                url,
                data=json.dumps({"audio_detected": True, "source": "browser"}),
                content_type="application/json",
            )
            live.assert_not_called()

    @patch(
        "assessments.services.check_ollama_health", return_value={"available": False}
    )
    @patch("assessments.views.check_ollama_health", return_value={"available": False})
    def test_button_listener_on_dashboard_but_not_on_recorder_page(self, *_mocks):
        dash = self.client.get(reverse("dashboard"))
        self.assertContains(dash, "hardware_nav.js")
        rec = self.client.get(reverse("assessment_record"))
        self.assertNotContains(rec, "hardware_nav.js")
        self.assertContains(rec, "recorder.js?v=6")
