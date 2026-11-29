"""
Audio file validation utilities.
Enforces file format, size, mime type, and integrity constraints.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

from configure import get_config


def _resolve_filename(
    file_or_path: str | Path | BinaryIO,
    filename: str | None,
) -> str | None:
    if filename:
        return filename
    if isinstance(file_or_path, (str, Path)):
        return os.path.basename(str(file_or_path))
    return None


def _resolve_size_bytes(
    file_or_path: str | Path | BinaryIO,
    size_bytes: int | None,
) -> int | None:
    if size_bytes is not None:
        return size_bytes
    if isinstance(file_or_path, (str, Path)):
        path = Path(file_or_path)
        return path.stat().st_size if path.exists() else None
    return getattr(file_or_path, "size", None)


def _validate_size(actual_size: int | None, max_upload_mb: int) -> str | None:
    if actual_size is None:
        return None
    if actual_size <= 0:
        return "Audio file is empty (0 bytes)."
    if actual_size > max_upload_mb * 1024 * 1024:
        mb_actual = round(actual_size / (1024 * 1024), 2)
        return f"File size ({mb_actual}MB) exceeds the maximum allowed limit of {max_upload_mb}MB."
    return None


def _validate_mime_type(
    content_type: str | None, allowed_mimes: list[str]
) -> str | None:
    if not content_type:
        return None
    clean_mime = content_type.split(";")[0].strip().lower()
    if not clean_mime.startswith("audio/") and clean_mime not in allowed_mimes:
        return f"Invalid MIME type '{clean_mime}'. Expected an audio file."
    return None


def validate_audio_file(
    file_or_path: str | Path | BinaryIO,
    filename: str | None = None,
    size_bytes: int | None = None,
    content_type: str | None = None,
) -> tuple[bool, str | None]:
    """
    Validates an audio file against configured constraints:
    non-empty, extension, size limit, and MIME type.

    Returns:
        (is_valid, error_message_or_none)
    """
    config = get_config()
    allowed_exts = [ext.lower().lstrip(".") for ext in config.audio.allowed_extensions]

    actual_name = _resolve_filename(file_or_path, filename)
    if not actual_name:
        return False, "Audio filename could not be determined."

    ext = actual_name.rsplit(".", 1)[-1].lower() if "." in actual_name else ""
    if ext not in allowed_exts:
        return (
            False,
            f"File format '.{ext}' is not supported. Allowed formats: {', '.join(allowed_exts)}",
        )

    size_error = _validate_size(
        _resolve_size_bytes(file_or_path, size_bytes), config.audio.max_upload_mb
    )
    if size_error:
        return False, size_error

    mime_error = _validate_mime_type(content_type, config.audio.allowed_mime_types)
    if mime_error:
        return False, mime_error

    return True, None
