"""
Unit tests for Audio Validation and Preprocessing.
"""
import io
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from audio.detector import detect_audio_presence
from audio.validators import validate_audio_file
from audio.processor import check_ffmpeg_installed
from audio.speech_to_text import transcribe_audio


def _write_test_wav(path: Path, samples: np.ndarray, sample_rate: int = 16000) -> None:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


class AudioValidationTestCase(unittest.TestCase):
    def test_valid_audio_extension(self):
        fake_file = io.BytesIO(b"RIFF....WAVEfmt ....data....")
        is_valid, error = validate_audio_file(
            file_or_path=fake_file,
            filename="user_test.wav",
            size_bytes=1024,
            content_type="audio/wav",
        )
        self.assertTrue(is_valid)
        self.assertIsNone(error)

    def test_unsupported_audio_extension(self):
        fake_file = io.BytesIO(b"fake executable")
        is_valid, error = validate_audio_file(
            file_or_path=fake_file,
            filename="malicious.exe",
            size_bytes=1024,
        )
        self.assertFalse(is_valid)
        self.assertIn("not supported", error)

    def test_empty_audio_file(self):
        fake_file = io.BytesIO(b"")
        is_valid, error = validate_audio_file(
            file_or_path=fake_file,
            filename="empty.wav",
            size_bytes=0,
        )
        self.assertFalse(is_valid)
        self.assertIn("empty", error)

    def test_oversized_audio_file(self):
        fake_file = io.BytesIO(b"large data")
        # 30 MB exceeds 20 MB default limit
        is_valid, error = validate_audio_file(
            file_or_path=fake_file,
            filename="huge.mp3",
            size_bytes=30 * 1024 * 1024,
        )
        self.assertFalse(is_valid)
        self.assertIn("exceeds the maximum allowed limit", error)

    def test_mock_speech_to_text(self):
        # Using mock provider for automated testing without live audio device
        res = transcribe_audio(
            audio_path="non_existent.wav",
            language="en",
            provider="mock",
        )
        # Even if path doesn't exist on disk, transcribe_audio checks existence first
        self.assertEqual(res["status"], "FAILED")

    def test_detect_audio_presence_tone_vs_silence(self):
        sr = 16000
        t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False, dtype=np.float32)
        tone = 0.25 * np.sin(2.0 * np.pi * 440.0 * t)
        silence = np.zeros_like(t)

        with tempfile.TemporaryDirectory() as tmpdir:
            tone_path = Path(tmpdir) / "tone.wav"
            silent_path = Path(tmpdir) / "silence.wav"
            _write_test_wav(tone_path, tone, sr)
            _write_test_wav(silent_path, silence, sr)

            tone_res = detect_audio_presence(tone_path)
            silent_res = detect_audio_presence(silent_path)

        self.assertTrue(tone_res.audio_detected)
        self.assertGreater(tone_res.rms, 0.05)
        self.assertFalse(silent_res.audio_detected)
        self.assertEqual(silent_res.rms, 0.0)


if __name__ == "__main__":
    unittest.main()
