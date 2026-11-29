"""
Centralized Configuration Loader for Pronunciation Assessment.
Merges configure.yaml with environment variables from .env or os.environ.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:
    yaml = None

try:
    from dotenv import load_dotenv
except ImportError:

    def load_dotenv(*args, **kwargs):
        # No-op fallback when python-dotenv is not installed.
        return False


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_GEMINI_PROVIDER = "google_gemini"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

env_path = BASE_DIR / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)


class ConfigurationError(Exception):
    """Raised when configuration values are missing, invalid, or contradictory."""


def _parse_int(value: Any, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(
            f"{name} must be a valid integer (got {value!r})."
        ) from exc


@dataclass
class AppConfig:
    name: str = "Pronunciation & Grammar Assessment"
    language: str = "en"
    timezone: str = "Asia/Kolkata"
    debug: bool = True
    secret_key: str = "django-insecure-default-change-in-production"
    allowed_hosts: list[str] = field(
        default_factory=lambda: ["localhost", "127.0.0.1", "0.0.0.0"]
    )


@dataclass
class AssessmentConfig:
    grammar_correction_enabled: bool = True
    feedback_enabled: bool = True
    pronunciation_scoring_enabled: bool = True
    fluency_scoring_enabled: bool = True
    grammar_provider: str = DEFAULT_GEMINI_PROVIDER
    stt_provider: str = DEFAULT_GEMINI_PROVIDER
    whisper_model: str = "base"
    google_api_key: str | None = None
    google_stt_model: str = DEFAULT_GEMINI_MODEL


@dataclass
class AudioConfig:
    max_upload_mb: int = 20
    max_duration_seconds: int = 180
    normalize_to_wav: bool = False
    allowed_extensions: list[str] = field(
        default_factory=lambda: ["wav", "mp3", "m4a", "webm", "ogg"]
    )
    allowed_mime_types: list[str] = field(
        default_factory=lambda: [
            "audio/wav",
            "audio/x-wav",
            "audio/mpeg",
            "audio/mp3",
            "audio/mp4",
            "audio/m4a",
            "audio/x-m4a",
            "audio/webm",
            "audio/ogg",
        ]
    )
    media_root: str = "media"


@dataclass
class LLMConfig:
    provider: str = DEFAULT_GEMINI_PROVIDER
    model: str = DEFAULT_GEMINI_MODEL
    url: str = "http://localhost:11434/api/generate"
    timeout_seconds: int = 60
    temperature: float = 0.2
    api_key: str | None = None


@dataclass
class ScoringConfig:
    grammar_weight: float = 40.0
    pronunciation_weight: float = 30.0
    fluency_weight: float = 30.0


@dataclass
class EmailConfig:
    backend: str = "django.core.mail.backends.console.EmailBackend"
    host: str = "smtp.gmail.com"
    port: int = 587
    use_tls: bool = True
    use_ssl: bool = False
    host_user: str = ""
    host_password: str = ""
    default_from_email: str = "noreply@pronunciation-assessment.local"


@dataclass
class MasterConfig:
    app: AppConfig = field(default_factory=AppConfig)
    assessment: AssessmentConfig = field(default_factory=AssessmentConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    email: EmailConfig = field(default_factory=EmailConfig)
    database_url: str = "sqlite:///db.sqlite3"
    mongo_uri: str = ""
    mongo_db_name: str = "pronunciation_assessment"
    log_level: str = "INFO"
    esp32_api_key: str = ""

    def validate(self) -> None:
        """Validate config consistency."""
        if not self.app.debug and self.app.secret_key.startswith("django-insecure"):
            raise ConfigurationError(
                "Set DJANGO_SECRET_KEY when DJANGO_DEBUG is false."
            )
        if self.audio.max_upload_mb <= 0:
            raise ConfigurationError("audio.max_upload_mb must be a positive integer.")
        if self.audio.max_duration_seconds <= 0:
            raise ConfigurationError("audio.max_duration_seconds must be positive.")
        if self.llm.timeout_seconds <= 0:
            raise ConfigurationError("llm.timeout_seconds must be positive.")

        uses_gemini = (
            self.assessment.stt_provider == DEFAULT_GEMINI_PROVIDER
            or self.assessment.grammar_provider == DEFAULT_GEMINI_PROVIDER
            or self.llm.provider == DEFAULT_GEMINI_PROVIDER
        )
        if uses_gemini and not self.assessment.google_api_key:
            raise ConfigurationError(
                "GOOGLE_API_KEY is required when using the 'google_gemini' provider."
            )

        if any(
            w < 0
            for w in (
                self.scoring.grammar_weight,
                self.scoring.pronunciation_weight,
                self.scoring.fluency_weight,
            )
        ):
            raise ConfigurationError("Scoring weights cannot be negative.")

        active_weights = 0.0
        if self.assessment.grammar_correction_enabled:
            active_weights += self.scoring.grammar_weight
        if self.assessment.pronunciation_scoring_enabled:
            active_weights += self.scoring.pronunciation_weight
        if self.assessment.fluency_scoring_enabled:
            active_weights += self.scoring.fluency_weight

        if active_weights <= 0:
            raise ConfigurationError(
                "At least one enabled scoring metric must have a weight > 0."
            )


_CACHED_CONFIG: MasterConfig | None = None


def load_yaml_config(yaml_file_path: Path) -> dict[str, Any]:
    """Safely loads YAML configuration file without throwing if missing."""
    if not yaml_file_path.exists() or yaml is None:
        return {}
    try:
        with open(yaml_file_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
            return data if isinstance(data, dict) else {}
    except Exception as exc:
        raise ConfigurationError(
            f"Failed to parse configuration YAML at {yaml_file_path}: {exc}"
        ) from exc


def get_config(reload: bool = False) -> MasterConfig:
    """
    Centralized getter for application configuration.
    Priority: Environment Variables > configure.yaml > Dataclass Defaults.
    """
    global _CACHED_CONFIG
    if _CACHED_CONFIG is not None and not reload:
        return _CACHED_CONFIG

    yaml_data = load_yaml_config(BASE_DIR / "configure.yaml")

    app_data = yaml_data.get("app", {})
    assessment_data = yaml_data.get("assessment", {})
    audio_data = yaml_data.get("audio", {})
    llm_data = yaml_data.get("llm", {})
    scoring_data = yaml_data.get("scoring", {})

    # 1. App
    debug_val = os.getenv("DJANGO_DEBUG")
    debug_bool = (
        debug_val.lower() in ("1", "true", "yes") if debug_val is not None else True
    )
    allowed_hosts_env = os.getenv("DJANGO_ALLOWED_HOSTS")
    allowed_hosts = (
        [h.strip() for h in allowed_hosts_env.split(",") if h.strip()]
        if allowed_hosts_env
        else ["localhost", "127.0.0.1", "0.0.0.0"]
    )

    app_cfg = AppConfig(
        name=app_data.get("name", "Pronunciation & Grammar Assessment"),
        language=app_data.get("language", "en"),
        timezone=app_data.get("timezone", "Asia/Kolkata"),
        debug=debug_bool,
        secret_key=os.getenv(
            "DJANGO_SECRET_KEY", "django-insecure-default-change-in-production"
        ),
        allowed_hosts=allowed_hosts,
    )

    # 2. Assessment
    google_api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    grammar_provider = os.getenv(
        "GRAMMAR_CORRECTION_PROVIDER",
        assessment_data.get("grammar_provider", DEFAULT_GEMINI_PROVIDER),
    )
    stt_provider = os.getenv(
        "SPEECH_RECOGNITION_PROVIDER",
        assessment_data.get("stt_provider", DEFAULT_GEMINI_PROVIDER),
    )
    whisper_model = os.getenv(
        "WHISPER_MODEL", assessment_data.get("whisper_model", "base")
    )
    google_stt_model = os.getenv(
        "GOOGLE_STT_MODEL",
        assessment_data.get("google_stt_model", DEFAULT_GEMINI_MODEL),
    )

    assessment_cfg = AssessmentConfig(
        grammar_correction_enabled=assessment_data.get(
            "grammar_correction_enabled", True
        ),
        feedback_enabled=assessment_data.get("feedback_enabled", True),
        pronunciation_scoring_enabled=assessment_data.get(
            "pronunciation_scoring_enabled", True
        ),
        fluency_scoring_enabled=assessment_data.get("fluency_scoring_enabled", True),
        grammar_provider=grammar_provider,
        stt_provider=stt_provider,
        whisper_model=whisper_model,
        google_api_key=google_api_key,
        google_stt_model=google_stt_model,
    )

    # 3. Audio
    max_mb_env = os.getenv("MAX_AUDIO_UPLOAD_MB")
    max_upload_mb = (
        _parse_int(max_mb_env, "MAX_AUDIO_UPLOAD_MB")
        if max_mb_env
        else _parse_int(audio_data.get("max_upload_mb", 20), "audio.max_upload_mb")
    )
    max_dur_env = os.getenv("MAX_RECORDING_DURATION_SECONDS")
    max_dur = (
        _parse_int(max_dur_env, "MAX_RECORDING_DURATION_SECONDS")
        if max_dur_env
        else _parse_int(
            audio_data.get("max_duration_seconds", 180), "audio.max_duration_seconds"
        )
    )
    media_root = os.getenv("MEDIA_ROOT", "media")

    audio_cfg = AudioConfig(
        max_upload_mb=max_upload_mb,
        max_duration_seconds=max_dur,
        normalize_to_wav=bool(audio_data.get("normalize_to_wav", False)),
        allowed_extensions=audio_data.get(
            "allowed_extensions", ["wav", "mp3", "m4a", "webm", "ogg"]
        ),
        allowed_mime_types=audio_data.get(
            "allowed_mime_types",
            [
                "audio/wav",
                "audio/x-wav",
                "audio/mpeg",
                "audio/mp3",
                "audio/mp4",
                "audio/m4a",
                "audio/x-m4a",
                "audio/webm",
                "audio/ogg",
            ],
        ),
        media_root=media_root,
    )

    # 4. LLM
    llm_provider = grammar_provider
    llm_url = os.getenv(
        "OLLAMA_URL", llm_data.get("url", "http://localhost:11434/api/generate")
    )
    if llm_provider == "ollama":
        llm_model = os.getenv("OLLAMA_MODEL") or llm_data.get("model", "qwen2.5:7b")
    else:
        llm_model = os.getenv("GOOGLE_LLM_MODEL") or llm_data.get(
            "model", DEFAULT_GEMINI_MODEL
        )

    timeout_env = os.getenv("OLLAMA_TIMEOUT")
    llm_timeout = (
        _parse_int(timeout_env, "OLLAMA_TIMEOUT")
        if timeout_env
        else _parse_int(llm_data.get("timeout_seconds", 60), "llm.timeout_seconds")
    )

    llm_cfg = LLMConfig(
        provider=llm_provider,
        model=llm_model,
        url=llm_url,
        timeout_seconds=llm_timeout,
        temperature=float(llm_data.get("temperature", 0.2)),
        api_key=google_api_key,
    )

    # 5. Scoring
    scoring_cfg = ScoringConfig(
        grammar_weight=float(scoring_data.get("grammar_weight", 40.0)),
        pronunciation_weight=float(scoring_data.get("pronunciation_weight", 30.0)),
        fluency_weight=float(scoring_data.get("fluency_weight", 30.0)),
    )

    # 6. Email (SMTP when credentials are set; console backend in DEBUG fallback)
    email_host_user = os.getenv("EMAIL_HOST_USER", "").strip()
    email_host_password = os.getenv("EMAIL_HOST_PASSWORD", "")
    email_backend_env = os.getenv("EMAIL_BACKEND", "").strip()
    if email_backend_env:
        email_backend = email_backend_env
    elif email_host_user and email_host_password:
        email_backend = "django.core.mail.backends.smtp.EmailBackend"
    else:
        email_backend = "django.core.mail.backends.console.EmailBackend"

    email_port_env = os.getenv("EMAIL_PORT")
    email_port = _parse_int(email_port_env, "EMAIL_PORT") if email_port_env else 587
    email_use_tls = os.getenv("EMAIL_USE_TLS", "True").lower() in ("1", "true", "yes")
    email_use_ssl = os.getenv("EMAIL_USE_SSL", "False").lower() in ("1", "true", "yes")
    default_from = (
        os.getenv("DEFAULT_FROM_EMAIL", "").strip()
        or email_host_user
        or "noreply@pronunciation-assessment.local"
    )

    email_cfg = EmailConfig(
        backend=email_backend,
        host=os.getenv("EMAIL_HOST", "smtp.gmail.com").strip(),
        port=email_port,
        use_tls=email_use_tls,
        use_ssl=email_use_ssl,
        host_user=email_host_user,
        host_password=email_host_password,
        default_from_email=default_from,
    )

    config = MasterConfig(
        app=app_cfg,
        assessment=assessment_cfg,
        audio=audio_cfg,
        llm=llm_cfg,
        scoring=scoring_cfg,
        email=email_cfg,
        database_url=os.getenv("DATABASE_URL", "sqlite:///db.sqlite3"),
        mongo_uri=os.getenv("MONGO_URI", "").strip(),
        mongo_db_name=os.getenv("MONGO_DB_NAME", "pronunciation_assessment").strip()
        or "pronunciation_assessment",
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        esp32_api_key=os.getenv("ESP32_API_KEY", ""),
    )

    config.validate()
    _CACHED_CONFIG = config
    return _CACHED_CONFIG
