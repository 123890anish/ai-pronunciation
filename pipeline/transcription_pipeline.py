"""
Stage 2: Transcription Pipeline.
Runs Speech-to-Text inference and preserves verbatim original transcription.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from audio.speech_to_text import transcribe_audio
from common import normalize_text
from configure import get_config

logger = logging.getLogger("pronunciation_assessment.pipeline.transcription")


@dataclass
class TranscriptionResult:
    success: bool
    transcript: str
    detected_language: str = "en"
    provider: str = "google_gemini"
    error_message: str | None = None


def run_transcription_pipeline(
    audio_path: Path,
    language: str = "en",
    provider: str | None = None,
) -> TranscriptionResult:
    """
    Stage 2 Execution:
    Passes normalized audio through the configured STT model, returning a verbatim transcript.
    """
    resolved_path = Path(audio_path)
    active_provider = provider or get_config().assessment.stt_provider

    if not resolved_path.exists():
        return TranscriptionResult(
            success=False,
            transcript="",
            detected_language=language,
            provider=active_provider,
            error_message=f"Audio file does not exist: {resolved_path}",
        )

    stt_output = transcribe_audio(
        audio_path=resolved_path,
        language=language,
        provider=active_provider,
    )

    status = stt_output.get("status")
    raw_text = stt_output.get("text", "")
    normalized_transcript = normalize_text(raw_text)
    used_provider = stt_output.get("provider", active_provider)
    detected_lang = stt_output.get("language", language)

    if status == "SUCCESS" and normalized_transcript:
        return TranscriptionResult(
            success=True,
            transcript=normalized_transcript,
            detected_language=detected_lang,
            provider=used_provider,
        )

    error = (
        stt_output.get("error")
        or "No audible speech was recognized from the audio recording."
    )
    logger.info("Speech transcription did not produce valid text: %s", error)

    return TranscriptionResult(
        success=False,
        transcript="",
        detected_language=detected_lang,
        provider=used_provider,
        error_message=error,
    )
