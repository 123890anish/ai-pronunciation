"""
Interchangeable Speech-To-Text (STT) Service.
Supports Google Gemini (default), OpenAI Whisper (local), and Mock STT for unit tests.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from configure import get_config
from llm.exceptions import SpeechToTextError

logger = logging.getLogger("pronunciation_assessment.audio.stt")

# Cached Whisper model
_WHISPER_MODEL_INSTANCE = None

MIME_BY_EXT = {
    ".wav": "audio/wav",
    ".mp3": "audio/mp3",
    ".m4a": "audio/m4a",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
}


def _load_whisper_model(model_name: str = "base"):
    """Lazily load local Whisper model."""
    global _WHISPER_MODEL_INSTANCE
    if _WHISPER_MODEL_INSTANCE is not None:
        return _WHISPER_MODEL_INSTANCE
    try:
        import whisper

        logger.info("Loading local Whisper model '%s'...", model_name)
        _WHISPER_MODEL_INSTANCE = whisper.load_model(model_name)
        return _WHISPER_MODEL_INSTANCE
    except ImportError as err:
        logger.exception("openai-whisper package is not installed")
        raise SpeechToTextError(
            "Whisper speech recognition library is not installed. "
            "Please run: pip install openai-whisper (and install ffmpeg)."
        ) from err
    except Exception as exc:
        logger.exception("Failed to load Whisper model")
        raise SpeechToTextError(f"Error loading Whisper speech model: {exc}") from exc


def _transcribe_with_gemini(
    audio_path: Path,
    language: str = "en",
    model_name: str | None = None,
) -> dict[str, Any]:
    """Transcribe audio verbatim using Google Gemini (gemini-3.5-flash-lite)."""
    try:
        from google import genai
        from google.genai import types as genai_types
    except ImportError as err:
        raise SpeechToTextError(
            "Python 'google-genai' package is not installed. Run: pip install google-genai"
        ) from err

    config = get_config()
    api_key = config.assessment.google_api_key or config.llm.api_key
    if not api_key:
        raise SpeechToTextError(
            "GOOGLE_API_KEY is missing from environment configuration."
        )

    target_model = (
        model_name or config.assessment.google_stt_model or "gemini-3.5-flash-lite"
    )
    mime_type = MIME_BY_EXT.get(audio_path.suffix.lower(), "audio/wav")

    prompt = (
        f"Transcribe the spoken audio verbatim in language '{language}'. "
        "Keep all spoken words exactly as said—do NOT fix grammar, verb tenses, or phrasing. "
        "Output ONLY the plain transcript text with no explanations or markdown. "
        "If there is no audible speech, output exactly: NO_SPEECH"
    )

    try:
        audio_bytes = audio_path.read_bytes()
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=target_model,
            contents=[
                prompt,
                genai_types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
            ],
            config=genai_types.GenerateContentConfig(temperature=0.0),
        )
    except Exception as exc:
        err_text = str(exc)
        if "429" in err_text or "RESOURCE_EXHAUSTED" in err_text:
            raise SpeechToTextError(
                "Gemini API rate limit reached. Please wait a moment and try again."
            ) from exc
        logger.exception("Gemini transcription failed on %s", audio_path)
        raise SpeechToTextError(f"Gemini transcription error: {exc}") from exc

    text = (response.text or "").strip()
    if not text or text.upper() == "NO_SPEECH":
        return {
            "text": "",
            "language": language,
            "status": "EMPTY",
            "error": "Audio contained no audible speech or was too quiet.",
        }

    return {
        "text": text,
        "language": language,
        "status": "SUCCESS",
        "error": None,
    }


def _transcribe_with_whisper(
    audio_path: Path,
    language: str = "en",
    model_name: str = "base",
) -> dict[str, Any]:
    """Transcribe audio using local Whisper model."""
    model = _load_whisper_model(model_name)
    try:
        result = model.transcribe(
            str(audio_path),
            language=language if language != "auto" else None,
            fp16=False,
            temperature=0.0,
        )
        text = result.get("text", "").strip()
        detected_lang = result.get("language", language)
        return {
            "text": text,
            "language": detected_lang,
            "status": "SUCCESS" if text else "EMPTY",
            "error": (
                None if text else "Audio contained no audible speech or was too quiet."
            ),
        }
    except Exception as exc:
        logger.exception("Whisper transcription failed on %s", audio_path)
        raise SpeechToTextError(f"Whisper inference error: {exc}") from exc


def _transcribe_with_mock(language: str = "en") -> dict[str, Any]:
    """Mock STT implementation for automated tests and offline development."""
    return {
        "text": "Yesterday I go to market and bought three apple.",
        "language": language,
        "status": "SUCCESS",
        "error": None,
    }


def transcribe_audio(
    audio_path: str | Path,
    language: str = "en",
    provider: str | None = None,
) -> dict[str, Any]:
    """Primary interface for transcribing audio recordings into text."""
    path = Path(audio_path).resolve()
    if not path.exists():
        return {
            "text": "",
            "language": language,
            "status": "FAILED",
            "error": f"Audio file not found at {path}",
            "provider": provider or "unknown",
        }

    config = get_config()
    chosen_provider = (
        provider or config.assessment.stt_provider or "google_gemini"
    ).lower()

    if chosen_provider == "mock":
        res = _transcribe_with_mock(language)
        res["provider"] = "mock"
        return res

    if chosen_provider == "google_gemini":
        try:
            res = _transcribe_with_gemini(
                audio_path=path,
                language=language,
                model_name=config.assessment.google_stt_model,
            )
            res["provider"] = "google_gemini"
            return res
        except SpeechToTextError as stt_err:
            logger.warning("Gemini STT failed: %s", stt_err)
            return {
                "text": "",
                "language": language,
                "status": "FAILED",
                "error": str(stt_err),
                "provider": "google_gemini",
            }
        except Exception as exc:
            logger.exception("Unexpected error during Gemini speech transcription")
            return {
                "text": "",
                "language": language,
                "status": "FAILED",
                "error": f"Speech-to-text failed: {exc}",
                "provider": "google_gemini",
            }

    try:
        res = _transcribe_with_whisper(
            audio_path=path,
            language=language,
            model_name=config.assessment.whisper_model,
        )
        res["provider"] = "whisper"
        return res
    except SpeechToTextError as stt_err:
        logger.warning("Whisper STT failed: %s", stt_err)
        return {
            "text": "",
            "language": language,
            "status": "FAILED",
            "error": str(stt_err),
            "provider": "whisper",
        }
    except Exception as exc:
        logger.exception("Unexpected error during speech transcription")
        return {
            "text": "",
            "language": language,
            "status": "FAILED",
            "error": f"Speech-to-text failed: {exc}",
            "provider": "whisper",
        }
