"""
Custom exceptions for the LLM and Assessment pipelines.
"""


class LLMError(Exception):
    """Base exception for all LLM-related failures."""


class GeminiAPIError(LLMError):
    """Raised when a Google Gemini API request fails."""


class GeminiRateLimitError(GeminiAPIError):
    """Raised when the Google Gemini free-tier or project quota limit is exceeded."""


class OllamaConnectionError(LLMError):
    """Raised when unable to connect to the Ollama server."""


class OllamaTimeoutError(LLMError):
    """Raised when an Ollama request times out."""


class ModelResponseError(LLMError):
    """Raised when the LLM returns an empty, corrupted, or invalid payload."""


class GrammarCorrectionError(Exception):
    """Raised when grammar correction fails across all configured providers."""


class SpeechToTextError(Exception):
    """Raised when speech recognition fails."""


class AudioValidationError(Exception):
    """Raised when uploaded or recorded audio violates validation rules."""
