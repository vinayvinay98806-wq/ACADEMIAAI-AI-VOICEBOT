"""Structured exception hierarchy and error normalization for Workstream W2: Speech-to-Text.

This module defines domain-specific exceptions for STT orchestration:
- STTError: Base class for all STT errors.
- STTConfigurationError: Configuration validation errors.
- STTInputError: Invalid or corrupted audio chunk inputs.
- STTCancelledError: Internal cooperative cancellation signal.
- STTProviderError: Provider-neutral wrapper for speech engine errors.
  - STTTransientError: Temporary/retryable errors (rate limits, timeouts, connection drops).
  - STTTimeoutError: Specific transient timeout error.
  - STTPermanentError: Non-retryable errors (auth failures, invalid formats, quota exhaustion).
    - STTQuotaExceededError: Explicit non-retryable quota/billing limit error.
- STTPreprocessingError: Audio preprocessing failures (resampling, normalization).

It also provides utility functions to normalize arbitrary provider exceptions into
standardized STTProviderError instances and TranscriptErrorInfo payloads.
"""

from __future__ import annotations

import re
import socket
from typing import Any, Dict, Optional

from w2_stt.schemas import TranscriptErrorInfo


_AUTH_STATUS_RE = re.compile(r"\b(401|403)\b")
_TRANSIENT_STATUS_RE = re.compile(r"\b(429|502|503|504)\b")


class STTError(Exception):
    """Base exception for all Speech-to-Text pipeline errors."""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def __str__(self) -> str:
        if self.details:
            return f"{self.message} (details: {self.details})"
        return self.message


class STTConfigurationError(STTError):
    """Raised when an STT component is configured with invalid parameters."""
    pass


class STTInputError(STTError):
    """Raised when input audio data or metadata is corrupted, empty, or invalid."""
    pass


class STTCancelledError(STTError):
    """Raised internally when a session cancellation prevents further processing."""
    pass


class STTPreprocessingError(STTError):
    """Raised when audio preprocessing (resampling, normalization, format conversion) fails."""
    pass


class STTProviderError(STTError):
    """Base exception for transcription provider and adapter failures.

    Attributes:
        message: Human-readable error description.
        provider_name: Identifier of the provider that produced the error.
        cause: The underlying exception if this wraps an external error.
        details: Additional diagnostic metadata.
        is_transient: Flag indicating whether this error is considered retryable.
    """

    def __init__(
        self,
        message: str,
        provider_name: Optional[str] = None,
        cause: Optional[Exception] = None,
        details: Optional[Dict[str, Any]] = None,
        is_transient: bool = False,
    ) -> None:
        super().__init__(message, details)
        self.provider_name = provider_name or "UnknownProvider"
        self.cause = cause
        self.is_transient = is_transient
        if cause is not None and self.__cause__ is None:
            self.__cause__ = cause

    def __str__(self) -> str:
        base = f"[{self.provider_name}] {self.message}"
        if self.details:
            base += f" (details: {self.details})"
        if self.cause:
            base += f" [caused by {type(self.cause).__name__}: {self.cause}]"
        return base


class STTTransientError(STTProviderError):
    """Raised for transient, potentially recoverable provider failures.

    Examples:
    - Network glitches and connection resets.
    - HTTP 429 Too Many Requests / Rate limiting.
    - HTTP 502 / 503 / 504 Gateway & Service Unavailable.
    - Transient provider timeouts.
    """

    def __init__(
        self,
        message: str,
        provider_name: Optional[str] = None,
        cause: Optional[Exception] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            message=message,
            provider_name=provider_name,
            cause=cause,
            details=details,
            is_transient=True,
        )


class STTTimeoutError(STTTransientError):
    """Raised when an STT provider operation exceeds the configured timeout limit."""

    def __init__(
        self,
        message: str = "Transcription provider operation timed out",
        provider_name: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        cause: Optional[Exception] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        merged_details = dict(details or {})
        if timeout_seconds is not None:
            merged_details["timeout_seconds"] = timeout_seconds
        super().__init__(
            message=message,
            provider_name=provider_name,
            cause=cause,
            details=merged_details,
        )
        self.timeout_seconds = timeout_seconds


class STTPermanentError(STTProviderError):
    """Raised for non-recoverable provider failures that should not be retried.

    Examples:
    - Authentication / Invalid API key (HTTP 401).
    - Forbidden / Permission denied (HTTP 403).
    - Bad Request / Unacceptable format (HTTP 400).
    - Quota exceeded / Account suspended.
    - Irrecoverable provider internal logic error.
    """

    def __init__(
        self,
        message: str,
        provider_name: Optional[str] = None,
        cause: Optional[Exception] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            message=message,
            provider_name=provider_name,
            cause=cause,
            details=details,
            is_transient=False,
        )


class STTQuotaExceededError(STTPermanentError):
    """Raised when a provider rejects requests due to exhausted quota or billing limits.

    Non-retryable (``is_transient=False``), but explicitly distinguishable from
    authentication, permission, or malformed-input errors so fallback policies can
    handle quota exhaustion deterministically without broad substring matching.
    """

    def __init__(
        self,
        message: str = "Transcription provider quota exceeded",
        provider_name: Optional[str] = None,
        cause: Optional[Exception] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            message=message,
            provider_name=provider_name,
            cause=cause,
            details=details,
        )


def normalize_provider_error(
    error: Exception,
    provider_name: str = "UnknownProvider",
) -> STTProviderError:
    """Normalize any arbitrary provider or runtime exception into a structured STTProviderError.

    Distinguishes auth/permission, timeout, transient network, quota exhaustion,
    and other permanent failures by inspecting exception types first and narrowly
    scoped indicators second.

    Args:
        error: The caught exception.
        provider_name: Name of the active transcription provider.

    Returns:
        An instance of STTProviderError (or its subclass STTTransientError /
        STTTimeoutError / STTQuotaExceededError / STTPermanentError).
    """
    if isinstance(error, STTProviderError):
        return error

    err_msg = str(error)
    err_msg_lower = err_msg.lower()
    err_cls_name = type(error).__name__.lower()

    # 1. Explicit authentication/permission errors MUST be classified first so
    #    words like "quota" or "network" in an auth error never trigger fallback.
    auth_indicators = (
        "unauthorized",
        "forbidden",
        "invalid api key",
        "invalid api token",
        "permission denied",
        "authentication failed",
        "bad credentials",
    )
    if (
        isinstance(error, PermissionError)
        or _AUTH_STATUS_RE.search(err_msg_lower) is not None
        or any(ind in err_msg_lower for ind in auth_indicators)
    ):
        return STTPermanentError(
            message=f"Permanent provider failure: {err_msg}",
            provider_name=provider_name,
            cause=error,
        )

    # 2. Timeout classifications
    if isinstance(error, (TimeoutError, socket.timeout)) or "timeout" in err_cls_name or "timed out" in err_msg_lower:
        return STTTimeoutError(
            message=f"Transcription operation timed out: {err_msg}",
            provider_name=provider_name,
            cause=error,
        )

    # 3. Transient network and rate-limit classifications
    transient_indicators = (
        "rate limit",
        "too many requests",
        "bad gateway",
        "service unavailable",
        "gateway timeout",
        "connection reset",
        "connection refused",
        "broken pipe",
        "temporarily unavailable",
        "try again later",
        "network is unavailable",
        "network unavailable",
        "network unreachable",
        "name resolution",
        "resolve host",
    )
    if (
        isinstance(error, (ConnectionResetError, ConnectionRefusedError, BrokenPipeError, ConnectionError))
        or _TRANSIENT_STATUS_RE.search(err_msg_lower) is not None
        or any(ind in err_msg_lower for ind in transient_indicators)
    ):
        return STTTransientError(
            message=f"Transient provider failure: {err_msg}",
            provider_name=provider_name,
            cause=error,
        )

    # 4. Input / bad-request errors are always permanent
    permanent_indicators = (
        "bad request",
        "unsupported format",
        "unsupported audio",
    )
    if isinstance(error, (ValueError, KeyError, TypeError)) or any(
        ind in err_msg_lower for ind in permanent_indicators
    ):
        return STTPermanentError(
            message=f"Permanent provider failure: {err_msg}",
            provider_name=provider_name,
            cause=error,
        )

    # 5. Explicit quota/billing exhaustion (non-retryable, distinct subclass)
    quota_indicators = (
        "quota exceeded",
        "insufficient_quota",
        "resource_exhausted",
        "monthly quota",
        "billing limit",
        "usage limit exceeded",
    )
    if any(ind in err_msg_lower for ind in quota_indicators):
        return STTQuotaExceededError(
            message=f"Provider quota exceeded: {err_msg}",
            provider_name=provider_name,
            cause=error,
        )

    # Default fallback: treat unknown runtime errors as permanent to prevent infinite retries
    return STTPermanentError(
        message=f"Unclassified provider failure: {err_msg}",
        provider_name=provider_name,
        cause=error,
    )


def _error_code_for(error: Exception, code_override: Optional[str] = None) -> str:
    if code_override:
        return code_override
    if isinstance(error, STTTimeoutError):
        return "STT_TIMEOUT"
    if isinstance(error, STTTransientError):
        return "STT_TRANSIENT_ERROR"
    if isinstance(error, STTQuotaExceededError):
        return "STT_QUOTA_EXCEEDED"
    if isinstance(error, STTPermanentError):
        return "STT_PERMANENT_ERROR"
    if isinstance(error, STTInputError):
        return "AUDIO_INPUT_INVALID"
    if isinstance(error, STTCancelledError):
        return "STT_CANCELLED"
    if isinstance(error, STTPreprocessingError):
        return "AUDIO_PREPROCESSING_FAILED"
    return "STT_UNEXPECTED_ERROR"


def to_transcript_error_info(
    error: Exception,
    code_override: Optional[str] = None,
) -> TranscriptErrorInfo:
    """Convert an exception into a validated TranscriptErrorInfo payload.

    Args:
        error: The exception to convert.
        code_override: Optional explicit error code.

    Returns:
        TranscriptErrorInfo model instance suitable for TranscriptEvent.
    """
    code = _error_code_for(error, code_override=code_override)
    message = str(error).strip() or "An unexpected transcription error occurred."
    details: Dict[str, Any] = {
        "exception_type": type(error).__name__,
    }
    if hasattr(error, "details") and isinstance(error.details, dict):
        details.update(error.details)
    if hasattr(error, "provider_name"):
        details["provider_name"] = getattr(error, "provider_name")

    return TranscriptErrorInfo(
        code=code,
        message=message,
        details=details if details else None,
    )


def to_sanitized_transcript_error_info(
    error: Exception,
    code_override: Optional[str] = None,
    provider_label: str = "W2Provider",
) -> TranscriptErrorInfo:
    """Convert an exception into a sanitized TranscriptErrorInfo payload.

    Preserves normalized error codes and exception type metadata without echoing
    raw provider exception strings that may contain credentials or internal details.
    """
    code = _error_code_for(error, code_override=code_override)
    safe_messages = {
        "STT_TIMEOUT": "Transcription provider timed out",
        "STT_TRANSIENT_ERROR": "Transcription provider experienced a transient failure",
        "STT_QUOTA_EXCEEDED": "Transcription provider quota exceeded",
        "STT_PERMANENT_ERROR": "Transcription provider failed",
        "AUDIO_INPUT_INVALID": "Audio input was invalid",
        "STT_CANCELLED": "Transcription session was cancelled",
        "AUDIO_PREPROCESSING_FAILED": "Audio preprocessing failed",
        "AUDIO_SEQUENCE_GAP": "Audio sequence gap detected; no transcript was inferred",
    }
    message = safe_messages.get(code, "Transcription failed")
    details: Dict[str, Any] = {
        "exception_type": type(error).__name__,
        "provider_name": provider_label,
    }
    if isinstance(error, STTTimeoutError) and error.timeout_seconds is not None:
        details["timeout_seconds"] = error.timeout_seconds

    return TranscriptErrorInfo(
        code=code,
        message=message,
        details=details,
    )
