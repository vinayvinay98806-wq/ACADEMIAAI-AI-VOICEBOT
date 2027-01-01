"""Structured logging configuration with context propagation and sensitive data masking."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Optional

request_id_ctx: ContextVar[Optional[str]] = ContextVar("request_id_ctx", default=None)
correlation_id_ctx: ContextVar[Optional[str]] = ContextVar("correlation_id_ctx", default=None)
session_id_ctx: ContextVar[Optional[str]] = ContextVar("session_id_ctx", default=None)

_SENSITIVE_FIELD_NAMES = (
    r"api[_-]?key|x[_-]?api[_-]?key|password|passwd|secret|token|"
    r"authorization|auth[_-]?token|cookie|set[_-]?cookie|database[_-]?url|dsn|"
    r"audio[_-]?base64|audio[_-]?data|audio|pcm|"
    r"transcript|user[_-]?query|query|response[_-]?text|text|"
    r"screen[_-]?payload|screen[_-]?data|screenshot|"
    r"image[_-]?base64|image[_-]?data|image|payload"
)

_SENSITIVE_FREE_TEXT_FIELDS = (
    r"transcript|user[_-]?query|response[_-]?text|screen[_-]?payload|screen[_-]?data"
)

SENSITIVE_PATTERNS = [
    # Full Authorization header values (e.g., "Authorization: Bearer <token>")
    re.compile(
        r"(?i)\b(authorization)\b(\s*[:=]\s*)(bearer|basic|token)\s+([^\s,;\"'\}]+)"
    ),
    # Standalone Bearer token values
    re.compile(r"(?i)\b(bearer)(\s+)([^\s,;\"'\}]+)"),
    # Common API key prefixes (e.g., sk-...)
    re.compile(r"(?i)\b(sk-[a-zA-Z0-9_\-]{20,})\b"),
    # Quoted (single or double, including spaces/newlines) sensitive field values
    re.compile(
        rf'(?is)(["\']?\b(?:{_SENSITIVE_FIELD_NAMES})\b["\']?\s*[:=]\s*)'
        r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
    ),
    # Unquoted multi-word free-text sensitive payloads (stopping at delimiters/newline)
    re.compile(
        rf'(?i)(["\']?\b(?:{_SENSITIVE_FREE_TEXT_FIELDS})\b["\']?\s*[:=]\s*)'
        r"([^,;\r\n\]\}\)]+)"
    ),
    # Unquoted sensitive field values (stopping at common delimiters)
    re.compile(
        rf'(?i)(["\']?\b(?:{_SENSITIVE_FIELD_NAMES})\b["\']?\s*[:=]\s*)'
        r"([^\s,;\]\}\)]+)"
    ),
]


class RequestContextFilter(logging.Filter):
    """Inject request context and sanitize sensitive log content."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get() or "-"
        record.correlation_id = correlation_id_ctx.get() or "-"
        record.session_id = session_id_ctx.get() or "-"

        try:
            message = record.getMessage()
        except Exception:
            message = "[Log message unavailable]"

        sanitized = self.sanitize_sensitive_data(message)

        # Prevent exception tracebacks or stack dumps from exposing sensitive data
        # in both text and JSON log formats.
        if record.exc_info:
            exc_type = (
                record.exc_info[0].__name__
                if isinstance(record.exc_info, tuple) and record.exc_info[0] is not None
                else "Exception"
            )
            record._exception_suppressed = True  # type: ignore[attr-defined]
            record.exc_info = None
            record.exc_text = None
            sanitized = f"{sanitized} [exception_type={exc_type}; details suppressed]"
        elif record.exc_text:
            record._exception_suppressed = True  # type: ignore[attr-defined]
            record.exc_text = None

        if record.stack_info:
            record.stack_info = None

        record.msg = sanitized
        record.args = ()

        return True

    @staticmethod
    def sanitize_sensitive_data(message: str) -> str:
        """Mask sensitive credentials, headers, and user/media payloads in log messages."""
        if not isinstance(message, str):
            message = str(message)

        sanitized = message

        for pattern in SENSITIVE_PATTERNS:
            if pattern.groups == 1:
                sanitized = pattern.sub("***REDACTED***", sanitized)
            elif pattern.groups == 4:
                sanitized = pattern.sub(r"\1\2\3 ***REDACTED***", sanitized)
            else:
                sanitized = pattern.sub(r"\1***REDACTED***", sanitized)

        return sanitized


class JSONLogFormatter(logging.Formatter):
    """Format log records as safe structured JSON."""

    def format(self, record: logging.LogRecord) -> str:
        try:
            raw_message = record.getMessage()
        except Exception:
            raw_message = "[Log message unavailable]"

        log_payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": RequestContextFilter.sanitize_sensitive_data(raw_message),
            "request_id": getattr(record, "request_id", "-"),
            "correlation_id": getattr(record, "correlation_id", "-"),
            "session_id": getattr(record, "session_id", "-"),
        }

        if record.exc_info or getattr(record, "_exception_suppressed", False):
            log_payload["exception"] = "[Exception details suppressed]"

        return json.dumps(log_payload)


def setup_logging(level: str = "INFO", format_type: str = "text"):
    """Configure application logging."""
    logger = logging.getLogger("academiaai")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)

    if format_type.lower() == "json":
        handler.setFormatter(JSONLogFormatter())
    else:
        text_format = (
            "%(asctime)s [%(levelname)s] [req_id=%(request_id)s] "
            "[corr_id=%(correlation_id)s] [sess_id=%(session_id)s] "
            "%(name)s: %(message)s"
        )
        handler.setFormatter(logging.Formatter(text_format))

    handler.addFilter(RequestContextFilter())
    logger.addHandler(handler)
    logger.propagate = False

    return logger


logger = setup_logging()