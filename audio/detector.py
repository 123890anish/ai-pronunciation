"""
Local Audio Presence Detector (API-Key Independent).

Analyzes an audio recording locally using soundfile / wave / numpy (with ffmpeg
decoding for compressed formats such as WebM, MP3, M4A, and OGG) so the app and
hardware LEDs/relays can determine whether audible sound is present even when the
Gemini API key is missing, invalid, rate-limited, or offline.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from audio.processor import check_ffmpeg_installed

logger = logging.getLogger("pronunciation_assessment.audio.detector")

DEFAULT_RMS_THRESHOLD = 0.008
DEFAULT_PEAK_THRESHOLD = 0.03
DEFAULT_FRAME_RMS_THRESHOLD = 0.012
DEFAULT_MIN_ACTIVE_RATIO = 0.02


@dataclass(frozen=True)
class AudioDetectionResult:
    audio_detected: bool
    rms: float = 0.0
    peak: float = 0.0
    active_ratio: float = 0.0
    duration_seconds: float = 0.0
    method: str = "local_energy"
    reason: str = ""


def _read_wav_with_stdlib(wav_path: Path) -> tuple[np.ndarray, int]:
    """Read PCM WAV samples normalized to float32 [-1.0, 1.0]."""
    with wave.open(str(wav_path), "rb") as wf:
        sample_rate = wf.getframerate()
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    if n_frames == 0 or not raw:
        return np.zeros(0, dtype=np.float32), sample_rate

    if sampwidth == 1:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 2:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        samples = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if n_channels > 1:
        samples = samples.reshape(-1, n_channels).mean(axis=1)

    return samples, sample_rate


def _load_mono_samples(audio_path: Path) -> tuple[np.ndarray, int, str]:
    """
    Decode audio_path into mono float32 samples in [-1.0, 1.0].
    Tries soundfile, then stdlib wave, then ffmpeg conversion to temporary WAV.
    """
    try:
        import soundfile as sf

        data, sr = sf.read(str(audio_path), dtype="float32", always_2d=True)
        mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
        return mono, int(sr), "soundfile"
    except Exception:
        pass

    if audio_path.suffix.lower() == ".wav":
        try:
            mono, sr = _read_wav_with_stdlib(audio_path)
            return mono, sr, "wave"
        except Exception:
            pass

    if check_ffmpeg_installed():
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(audio_path),
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(tmp_path),
            ]
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=15,
            )
            if res.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
                mono, sr = _read_wav_with_stdlib(tmp_path)
                return mono, sr, "ffmpeg+wave"
        except Exception as exc:
            logger.debug("ffmpeg audio decode failed for %s: %s", audio_path, exc)
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    raise RuntimeError(f"Unable to decode audio file for local detection: {audio_path}")


def detect_audio_presence(
    audio_path: str | Path,
    rms_threshold: float = DEFAULT_RMS_THRESHOLD,
    peak_threshold: float = DEFAULT_PEAK_THRESHOLD,
    frame_rms_threshold: float = DEFAULT_FRAME_RMS_THRESHOLD,
    min_active_ratio: float = DEFAULT_MIN_ACTIVE_RATIO,
) -> AudioDetectionResult:
    """
    Locally detect whether an audio file contains audible signal vs silence.
    Never requires network access or an external API key.
    """
    path = Path(audio_path)
    if not path.exists() or path.stat().st_size == 0:
        return AudioDetectionResult(
            audio_detected=False,
            method="file_check",
            reason="Audio file is missing or empty.",
        )

    try:
        samples, sample_rate, method = _load_mono_samples(path)
    except Exception as exc:
        logger.warning("Local audio detection could not decode %s: %s", path, exc)
        return AudioDetectionResult(
            audio_detected=False,
            method="decode_failed",
            reason=str(exc),
        )

    if samples.size == 0 or sample_rate <= 0:
        return AudioDetectionResult(
            audio_detected=False,
            method=method,
            reason="Audio stream contains zero samples.",
        )

    duration = float(samples.size) / float(sample_rate)
    # Remove any DC offset before computing amplitude metrics
    centered = samples.astype(np.float32) - float(np.mean(samples))
    rms = float(np.sqrt(np.mean(centered * centered)))
    peak = float(np.max(np.abs(centered)))

    # 20ms frame-level activity check catches short spoken utterances in longer silence
    frame_len = max(1, int(sample_rate * 0.02))
    usable = (centered.size // frame_len) * frame_len
    if usable >= frame_len:
        frames = centered[:usable].reshape(-1, frame_len)
        frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
        active_ratio = float(np.mean(frame_rms >= frame_rms_threshold))
    else:
        active_ratio = 1.0 if rms >= frame_rms_threshold else 0.0

    detected = bool(
        rms >= rms_threshold
        or (peak >= peak_threshold and active_ratio >= min_active_ratio)
    )

    reason = (
        f"Audible signal detected (rms={rms:.4f}, peak={peak:.4f}, active={active_ratio:.1%})."
        if detected
        else f"No audible signal detected (rms={rms:.4f}, peak={peak:.4f}, active={active_ratio:.1%})."
    )
    return AudioDetectionResult(
        audio_detected=detected,
        rms=round(rms, 5),
        peak=round(peak, 5),
        active_ratio=round(active_ratio, 4),
        duration_seconds=round(duration, 2),
        method=method,
        reason=reason,
    )
