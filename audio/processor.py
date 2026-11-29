"""
Audio Preprocessing and Format Normalization.
Converts input audio formats to 16kHz mono WAV when normalization is enabled.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from configure import get_config

logger = logging.getLogger("pronunciation_assessment.audio.processor")


def check_ffmpeg_installed() -> bool:
    """Check if ffmpeg binary is accessible in system PATH."""
    try:
        res = subprocess.run(
            ["ffmpeg", "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        return res.returncode == 0
    except OSError:
        return False


def _convert_with_ffmpeg(
    in_p: Path, out_p: Path, target_sample_rate: int
) -> Path | None:
    if not check_ffmpeg_installed():
        return None
    try:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(in_p),
            "-ar",
            str(target_sample_rate),
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(out_p),
        ]
        res = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
        )
        if res.returncode == 0 and out_p.exists() and out_p.stat().st_size > 0:
            logger.info("Successfully converted audio to %s using ffmpeg", out_p)
            return out_p
        logger.warning("ffmpeg failed: %s", res.stderr.decode(errors="ignore")[:200])
    except OSError as exc:
        logger.warning("ffmpeg execution failed: %s", exc)
    return None


def _convert_with_pydub(
    in_p: Path, out_p: Path, target_sample_rate: int
) -> Path | None:
    try:
        from pydub import AudioSegment  # pylint: disable=import-outside-toplevel

        seg = AudioSegment.from_file(str(in_p))
        seg = seg.set_frame_rate(target_sample_rate).set_channels(1)
        seg.export(str(out_p), format="wav")
        if out_p.exists() and out_p.stat().st_size > 0:
            logger.info("Successfully converted audio using pydub to %s", out_p)
            return out_p
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.debug("pydub conversion not available: %s", exc)
    return None


def normalize_audio_to_wav(
    input_path: str | Path,
    output_path: str | Path | None = None,
    target_sample_rate: int = 16000,
) -> Path:
    """
    Normalizes an audio recording to mono 16kHz WAV when enabled in config.
    If normalize_to_wav is False (default for Gemini), returns the original file directly.
    """
    in_p = Path(input_path).resolve()
    if not in_p.exists():
        raise FileNotFoundError(f"Input audio file not found: {in_p}")

    if not get_config().audio.normalize_to_wav:
        logger.debug("Skipping WAV normalization (normalize_to_wav=False): %s", in_p)
        return in_p

    out_p = (
        Path(output_path).resolve() if output_path else in_p.with_suffix(".norm.wav")
    )
    if in_p.suffix.lower() == ".wav" and in_p == out_p:
        return in_p

    converted = _convert_with_ffmpeg(in_p, out_p, target_sample_rate)
    if converted:
        return converted

    converted = _convert_with_pydub(in_p, out_p, target_sample_rate)
    if converted:
        return converted

    logger.info("Using original audio file without normalization: %s", in_p)
    return in_p
