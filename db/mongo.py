"""
MongoDB Atlas Service Layer (PyMongo).

Reads MONGO_URI and optional MONGO_DB_NAME from environment variables (.env via python-dotenv)
without hardcoding credentials. Persists user accounts (including updated password hashes)
and speech/grammar assessments to MongoDB Atlas alongside Django's relational auth/admin tables.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from configure import BASE_DIR, load_dotenv

logger = logging.getLogger("pronunciation_assessment.db.mongo")

_CLIENT_LOCK = threading.Lock()
_CACHED_CLIENT: Any = None
_CACHED_URI: str | None = None
_INDEXES_ENSURED = False

DEFAULT_DB_NAME = "pronunciation_assessment"


def _load_env() -> None:
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        load_dotenv(dotenv_path=env_file, override=False)


def get_mongo_uri() -> str:
    _load_env()
    return os.getenv("MONGO_URI", "").strip()


def get_mongo_db_name(mongo_uri: str | None = None) -> str:
    _load_env()
    explicit = os.getenv("MONGO_DB_NAME", "").strip()
    if explicit:
        return explicit
    uri = mongo_uri if mongo_uri is not None else get_mongo_uri()
    if uri:
        parsed_path = urlparse(uri).path.lstrip("/").strip()
        if parsed_path:
            return parsed_path.split("/", 1)[0]
    return DEFAULT_DB_NAME


def is_mongo_configured() -> bool:
    uri = get_mongo_uri()
    if not uri or "<username>" in uri or "<password>" in uri or "<cluster-url>" in uri:
        return False
    return uri.startswith(("mongodb://", "mongodb+srv://"))


def should_auto_sync() -> bool:
    """Disable automatic signal sync during unit tests to avoid live Atlas network calls."""
    if os.getenv("DISABLE_MONGO_SYNC") == "1":
        return False
    if "pytest" in sys.modules or (len(sys.argv) > 1 and sys.argv[1] == "test"):
        return False
    return is_mongo_configured()


def reset_mongo_client() -> None:
    """Close and clear the cached MongoClient (useful in tests)."""
    global _CACHED_CLIENT, _CACHED_URI, _INDEXES_ENSURED
    with _CLIENT_LOCK:
        if _CACHED_CLIENT is not None:
            try:
                _CACHED_CLIENT.close()
            except Exception:
                pass
        _CACHED_CLIENT = None
        _CACHED_URI = None
        _INDEXES_ENSURED = False


def get_mongo_client(timeout_ms: int = 5000):
    """Return a cached PyMongo MongoClient configured for Atlas TLS when applicable."""
    global _CACHED_CLIENT, _CACHED_URI, _INDEXES_ENSURED

    uri = get_mongo_uri()
    if not uri:
        raise RuntimeError(
            "MONGO_URI is not set in environment or .env. Configure MONGO_URI first."
        )

    try:
        from pymongo import MongoClient
    except ImportError as exc:
        raise RuntimeError(
            "pymongo is not installed. Run: pip install -r requirements.txt"
        ) from exc

    with _CLIENT_LOCK:
        if _CACHED_CLIENT is not None and _CACHED_URI == uri:
            return _CACHED_CLIENT

        client_kwargs: dict[str, Any] = {
            "serverSelectionTimeoutMS": timeout_ms,
            "connectTimeoutMS": timeout_ms,
        }
        lower_uri = uri.lower()
        if lower_uri.startswith("mongodb+srv://") or "tls=true" in lower_uri or "ssl=true" in lower_uri:
            try:
                import certifi

                client_kwargs["tlsCAFile"] = certifi.where()
            except ImportError:
                pass

        client = MongoClient(uri, **client_kwargs)
        _CACHED_CLIENT = client
        _CACHED_URI = uri
        _INDEXES_ENSURED = False
        return _CACHED_CLIENT


def _ensure_indexes(db: Any) -> None:
    global _INDEXES_ENSURED
    if _INDEXES_ENSURED:
        return
    with _CLIENT_LOCK:
        if _INDEXES_ENSURED:
            return
        try:
            db["users"].create_index("user_id", unique=True)
            db["users"].create_index("username", unique=True)
            db["users"].create_index("email")
            db["assessments"].create_index("assessment_id", unique=True)
            db["assessments"].create_index([("user_id", 1), ("created_at", -1)])
            _INDEXES_ENSURED = True
        except Exception as exc:
            logger.debug("Skipping MongoDB index creation: %s", exc)


def get_database(timeout_ms: int = 5000):
    """Return the configured MongoDB database handle and ensure collection indexes."""
    uri = get_mongo_uri()
    client = get_mongo_client(timeout_ms=timeout_ms)
    db_name = get_mongo_db_name(uri)
    db = client[db_name]
    _ensure_indexes(db)
    return db


def ping_mongodb(timeout_ms: int = 5000) -> dict[str, Any]:
    """Verify connectivity to MongoDB Atlas via admin ping."""
    client = get_mongo_client(timeout_ms=timeout_ms)
    db_name = get_mongo_db_name()
    ping_res = client.admin.command("ping")
    collections = client[db_name].list_collection_names()
    return {
        "ok": bool(ping_res.get("ok")),
        "database": db_name,
        "collections": collections,
    }


def run_crud_smoke_test(timeout_ms: int = 5000) -> dict[str, Any]:
    """
    Verify basic create, read, update, and delete operations against MongoDB Atlas
    using a temporary document in `_connection_checks`.
    """
    db = get_database(timeout_ms=timeout_ms)
    col = db["_connection_checks"]
    probe_id = f"probe-{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc)

    insert_res = col.insert_one(
        {"probe_id": probe_id, "status": "created", "created_at": now}
    )
    fetched = col.find_one({"probe_id": probe_id})
    col.update_one({"probe_id": probe_id}, {"$set": {"status": "updated"}})
    updated = col.find_one({"probe_id": probe_id})
    delete_res = col.delete_one({"probe_id": probe_id})

    return {
        "inserted_id": str(insert_res.inserted_id),
        "read_ok": fetched is not None and fetched.get("probe_id") == probe_id,
        "update_ok": updated is not None and updated.get("status") == "updated",
        "deleted_count": int(delete_res.deleted_count),
    }


def _iso_or_dt(value: Any) -> Any:
    return value


def _user_to_doc(user: Any) -> dict[str, Any]:
    return {
        "user_id": int(user.pk),
        "username": str(user.username),
        "email": str(getattr(user, "email", "") or "").lower(),
        "password_hash": str(getattr(user, "password", "") or ""),
        "is_active": bool(getattr(user, "is_active", True)),
        "is_staff": bool(getattr(user, "is_staff", False)),
        "is_superuser": bool(getattr(user, "is_superuser", False)),
        "date_joined": _iso_or_dt(getattr(user, "date_joined", None)),
        "last_login": _iso_or_dt(getattr(user, "last_login", None)),
        "updated_at": datetime.now(timezone.utc),
    }


def _assessment_to_doc(assessment: Any) -> dict[str, Any]:
    audio_name = ""
    audio_field = getattr(assessment, "audio_file", None)
    if audio_field:
        audio_name = str(getattr(audio_field, "name", "") or "")
    user_obj = getattr(assessment, "user", None)
    username = str(getattr(user_obj, "username", "") or "")

    return {
        "assessment_id": int(assessment.pk),
        "user_id": int(assessment.user_id),
        "username": username,
        "audio_file": audio_name,
        "original_transcript": str(assessment.original_transcript or ""),
        "corrected_sentence": str(assessment.corrected_sentence or ""),
        "feedback": str(assessment.feedback or ""),
        "grammar_score": assessment.grammar_score,
        "pronunciation_score": assessment.pronunciation_score,
        "fluency_score": assessment.fluency_score,
        "overall_score": assessment.overall_score,
        "status": str(assessment.status or "PENDING"),
        "error_message": str(assessment.error_message or ""),
        "processing_duration": assessment.processing_duration,
        "created_at": _iso_or_dt(assessment.created_at),
        "updated_at": _iso_or_dt(assessment.updated_at),
    }


def sync_user_to_mongo(user: Any) -> bool:
    """Upsert a Django User document into MongoDB Atlas `users` collection."""
    if not is_mongo_configured() or getattr(user, "pk", None) is None:
        return False
    try:
        db = get_database()
        doc = _user_to_doc(user)
        db["users"].update_one(
            {"user_id": doc["user_id"]},
            {"$set": doc},
            upsert=True,
        )
        return True
    except Exception as exc:
        logger.warning("Failed to sync user %s to MongoDB: %s", getattr(user, "pk", None), exc)
        return False


def delete_user_from_mongo(user_id: int) -> bool:
    """Remove a user document from MongoDB Atlas `users` collection."""
    if not is_mongo_configured():
        return False
    try:
        db = get_database()
        db["users"].delete_one({"user_id": int(user_id)})
        return True
    except Exception as exc:
        logger.warning("Failed to delete user %s from MongoDB: %s", user_id, exc)
        return False


def get_user_from_mongo(
    user_id: int | None = None,
    username: str | None = None,
    email: str | None = None,
) -> dict[str, Any] | None:
    """Fetch a user document from MongoDB Atlas by user_id, username, or email."""
    if not is_mongo_configured():
        return None
    query: dict[str, Any] = {}
    if user_id is not None:
        query["user_id"] = int(user_id)
    elif username is not None:
        query["username"] = username
    elif email is not None:
        query["email"] = email.strip().lower()
    else:
        return None

    db = get_database()
    return db["users"].find_one(query)


def sync_assessment_to_mongo(assessment: Any) -> bool:
    """Upsert an Assessment document into MongoDB Atlas `assessments` collection."""
    if not is_mongo_configured() or getattr(assessment, "pk", None) is None:
        return False
    try:
        db = get_database()
        doc = _assessment_to_doc(assessment)
        db["assessments"].update_one(
            {"assessment_id": doc["assessment_id"]},
            {"$set": doc},
            upsert=True,
        )
        return True
    except Exception as exc:
        logger.warning(
            "Failed to sync assessment %s to MongoDB: %s",
            getattr(assessment, "pk", None),
            exc,
        )
        return False


def delete_assessment_from_mongo(assessment_id: int) -> bool:
    """Delete an assessment document from MongoDB Atlas."""
    if not is_mongo_configured():
        return False
    try:
        db = get_database()
        db["assessments"].delete_one({"assessment_id": int(assessment_id)})
        return True
    except Exception as exc:
        logger.warning("Failed to delete assessment %s from MongoDB: %s", assessment_id, exc)
        return False


def get_user_assessments_from_mongo(user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    """Retrieve a user's assessments from MongoDB Atlas ordered newest first."""
    if not is_mongo_configured():
        return []
    db = get_database()
    cursor = (
        db["assessments"]
        .find({"user_id": int(user_id)})
        .sort("created_at", -1)
        .limit(int(limit))
    )
    return list(cursor)
