"""Redacted, structured logging utilities for Workstream W2: Speech-to-Text.

Logging policy:
- NEVER log transcript text, raw audio bytes/payloads, audio recordings, API keys,
  authentication tokens, provider credentials, or raw provider exception strings.
- DO log safe operational diagnostics: event type, provider name, chunk sequence,
  processing duration (ms), error category, operation status, and a pseudonymized
  deterministic ``session_ref``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Dict, Mapping, Optional


LOGGER_NAME = "w2_stt"

# Keys whose values must always be redacted regardless of content.
REDACTED_KEYS = frozenset(
    {
        "text",
        "transcript",
        "transcript_text",
        "user_query",
        "audio",
        "audio_bytes",
        "audio_data",
        "raw_audio",
        "chunk",
        "data",
        "payload",
        "recording",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "auth_token",
        "authorization",
        "secret",
        "client_secret",
        "password",
        "credential",
        "credentials",
    }
)

_SECRET_VALUE_PATTERNS = (
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(
        r"(?i)\b(api[_-]?key|token|secret|password|authorization)\s*[:=]\s*['\"]?[^\s,'\";]+"
    ),
)

_REDACTED_MARKER = "[REDACTED]"


def safe_session_ref(session_id: Optional[str]) -> str:
    """Return a deterministic, non-reversible reference token for a session ID."""
    if not session_id:
        return "sess-none"
    digest = hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()[:12]
    return f"sess-{digest}"


def redact_text(value: str) -> str:
    """Scrub recognizable credential and token patterns from a diagnostic string."""
    redacted = value
    for pattern in _SECRET_VALUE_PATTERNS:
        redacted = pattern.sub(_REDACTED_MARKER, redacted)
    return redacted


def sanitize_log_fields(fields: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a copy of ``fields`` safe to emit to structured logs."""
    sanitized: Dict[str, Any] = {}
    for raw_key, value in fields.items():
        key = str(raw_key)
        if key.lower() in REDACTED_KEYS:
            sanitized[key] = _REDACTED_MARKER
            continue
        if isinstance(value, (bytes, bytearray, memoryview)):
            sanitized[key] = f"<redacted_bytes len={len(value)}>"
            continue
        if isinstance(value, Mapping):
            sanitized[key] = sanitize_log_fields(value)
            continue
        if isinstance(value, (list, tuple)):
            sanitized[key] = [
                f"<redacted_bytes len={len(item)}>"
                if isinstance(item, (bytes, bytearray, memoryview))
                else (redact_text(item) if isinstance(item, str) else item)
                for item in value
            ]
            continue
        if isinstance(value, str):
            sanitized[key] = redact_text(value)
            continue
        if isinstance(value, (int, float, bool)) or value is None:
            sanitized[key] = value
        else:
            sanitized[key] = type(value).__name__
    return sanitized


class RedactingFilter(logging.Filter):
    """Logging filter that scrubs credentials and redacts raw byte payloads."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            record.msg = _REDACTED_MARKER
            record.args = ()
            return True

        safe_msg = redact_text(message)
        if record.args:
            safe_msg = _redact_raw_bytes_repr(safe_msg)
        record.msg = safe_msg
        record.args = ()

        if hasattr(record, "w2_fields") and isinstance(record.w2_fields, Mapping):
            record.w2_fields = sanitize_log_fields(record.w2_fields)
        return True


def _redact_raw_bytes_repr(text: str) -> str:
    return re.sub(r"b'[^']*'|b\"[^\"]*\"", "<redacted_bytes>", text)


def get_stt_logger(name: str = LOGGER_NAME) -> logging.Logger:
    """Return a W2 logger with ``RedactingFilter`` attached once."""
    logger = logging.getLogger(name)
    if not any(isinstance(f, RedactingFilter) for f in logger.filters):
        logger.addFilter(RedactingFilter())
    return logger


def log_stt_event(
    logger: logging.Logger,
    level: int,
    event_type: str,
    *,
    session_id: Optional[str] = None,
    provider_name: Optional[str] = None,
    sequence_id: Optional[int] = None,
    duration_ms: Optional[float] = None,
    error_category: Optional[str] = None,
    status: Optional[str] = None,
    extra: Optional[Mapping[str, Any]] = None,
) -> None:
    """Emit one safe, JSON-encoded diagnostic log line without sensitive data."""
    payload: Dict[str, Any] = {"event_type": event_type}
    if session_id is not None:
        payload["session_ref"] = safe_session_ref(session_id)
    if provider_name is not None:
        payload["provider_name"] = redact_text(provider_name)
    if sequence_id is not None:
        payload["sequence_id"] = sequence_id
    if duration_ms is not None:
        payload["duration_ms"] = round(float(duration_ms), 4)
    if error_category is not None:
        payload["error_category"] = redact_text(error_category)
    if status is not None:
        payload["status"] = redact_text(status)
    if extra:
        payload.update(sanitize_log_fields(extra))

    safe_payload = sanitize_log_fields(payload)
    logger.log(
        level,
        json.dumps(safe_payload, sort_keys=True, separators=(",", ":")),
        extra={"w2_fields": safe_payload},
    )
