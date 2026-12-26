"""Provider-failure fallback to an offline or secondary transcription adapter."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.exceptions import (
    STTCancelledError,
    STTConfigurationError,
    STTError,
    STTInputError,
    STTPermanentError,
    STTProviderError,
    STTQuotaExceededError,
    STTTimeoutError,
    STTTransientError,
    normalize_provider_error,
)
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.logging_utils import get_stt_logger, log_stt_event
from w2_stt.reliability import CancellationToken, RetryConfig, execute_with_retry
from w2_stt.schemas import TranscriptErrorInfo, TranscriptEvent, TranscriptEventType, TranscriptSegment


# Explicit normalized error codes for provider-emitted ERROR TranscriptEvents.
_AUTH_OR_PERMANENT_CODES: Set[str] = {
    "AUTH_ERROR",
    "AUTHENTICATION_ERROR",
    "UNAUTHORIZED",
    "FORBIDDEN",
    "INVALID_API_KEY",
    "PERMISSION_DENIED",
    "BAD_REQUEST",
    "INVALID_AUDIO",
    "UNSUPPORTED_FORMAT",
    "AUDIO_INPUT_INVALID",
    "STT_PERMANENT_ERROR",
    "STT_PROVIDER_ERROR",
}

_TRANSIENT_CODES: Set[str] = {
    "STT_TIMEOUT",
    "STT_TRANSIENT_ERROR",
    "RATE_LIMIT",
    "RATE_LIMITED",
    "TOO_MANY_REQUESTS",
    "SERVICE_UNAVAILABLE",
    "PROVIDER_UNAVAILABLE",
    "GATEWAY_TIMEOUT",
    "BAD_GATEWAY",
    "NETWORK_ERROR",
    "CONNECTION_ERROR",
    "CONNECTION_RESET",
    "TRANSIENT_ERROR",
    "TIMEOUT",
}

_QUOTA_CODES: Set[str] = {
    "STT_QUOTA_EXCEEDED",
    "QUOTA_EXCEEDED",
    "INSUFFICIENT_QUOTA",
    "RESOURCE_EXHAUSTED",
    "BILLING_LIMIT_EXCEEDED",
    "USAGE_LIMIT_EXCEEDED",
}


class FallbackTranscriptionAdapter(BaseTranscriptionAdapter):
    """Switch to a fallback adapter after transient, unavailable, or quota errors.

    Key guarantees:
    - Lazy fallback: the fallback adapter is NOT invoked on successful primary
      chunks. Only bounded unfinalized chunk inputs are buffered so midstream
      interims can be replayed once upon failover to preserve segment continuity.
    - Strict classification: fallback decisions rely on normalized exception types
      and explicit error codes (never broad substring scans over messages/details).
      Authentication, permission, input, and configuration errors never fall back.
    - Retry preservation: when ``primary_retry_config`` is provided, transient
      primary failures are retried with bounded backoff before switching over.
    - Safe sanitization: raw provider exception messages are never leaked into
      transcript events or fallback metadata.
    - Accurate identity: custom fallback adapters report their own ``provider_name``.
    """

    def __init__(
        self,
        primary: BaseTranscriptionAdapter,
        fallback: BaseTranscriptionAdapter,
        primary_retry_config: Optional[RetryConfig] = None,
        sleep_func: Callable[[float], None] = time.sleep,
        max_replay_chunks: int = 16,
    ) -> None:
        if not isinstance(primary, BaseTranscriptionAdapter):
            raise TypeError("primary must be a BaseTranscriptionAdapter")
        if not isinstance(fallback, BaseTranscriptionAdapter):
            raise TypeError("fallback must be a BaseTranscriptionAdapter")
        if primary is fallback:
            raise ValueError("primary and fallback adapters must be separate instances")
        if isinstance(max_replay_chunks, bool) or not isinstance(max_replay_chunks, int) or max_replay_chunks < 0:
            raise STTConfigurationError("max_replay_chunks must be a non-negative integer")

        self._primary = primary
        self._fallback = fallback
        self._primary_retry_config = primary_retry_config
        self._sleep_func = sleep_func
        self._max_replay_chunks = max_replay_chunks

        self._fallback_reason: Optional[str] = None
        self._unfinalized_chunks: List[Tuple[bytes, Optional[Dict[str, Any]]]] = []
        self._primary_final_segment_ids: Set[str] = set()
        self._segment_id_remap: Dict[str, str] = {}
        self._active_token_local = threading.local()
        self._logger = get_stt_logger("w2_stt.fallback")

    @property
    def provider_name(self) -> str:
        if self._fallback_reason is not None:
            return self._fallback.provider_name
        return self._primary.provider_name

    @property
    def fallback_active(self) -> bool:
        return self._fallback_reason is not None

    @property
    def fallback_reason(self) -> Optional[str]:
        return self._fallback_reason

    @property
    def fallback_label(self) -> str:
        """Identifier recorded in event metadata when fallback is active."""
        if isinstance(self._fallback, DeterministicFakeTranscriber):
            return "deterministic_mock"
        return self._fallback.provider_name

    def set_active_cancellation_token(self, token: Optional[CancellationToken]) -> None:
        """Bind a cancellation token for the current thread's adapter call."""
        self._active_token_local.token = token

    def _get_active_cancellation_token(self) -> Optional[CancellationToken]:
        return getattr(self._active_token_local, "token", None)

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        if self._fallback_reason is not None:
            return self._run_fallback(
                self._fallback.process_audio_chunk,
                chunk,
                context,
            )

        token = self._get_active_cancellation_token()
        try:
            events = self._invoke_primary(
                lambda: self._primary.process_audio_chunk(chunk, context=context),
                token=token,
            )
        except STTCancelledError:
            raise
        except Exception as exc:
            normalized = normalize_provider_error(
                exc,
                provider_name=self._primary.provider_name,
            )
            reason = self._fallback_reason_for(normalized)
            if reason is None:
                raise self._safe_provider_error(exc, normalized) from None
            self._fallback_reason = reason
            return self._activate_fallback_and_process(chunk, context)

        fallback_reason = self._fallback_reason_from_events(events)
        if fallback_reason is not None:
            self._fallback_reason = fallback_reason
            return self._activate_fallback_and_process(chunk, context)

        sanitized = self._sanitize_provider_events(events)
        self._record_primary_progress(chunk, context, sanitized)
        return sanitized

    def flush(self) -> List[TranscriptEvent]:
        if self._fallback_reason is not None:
            return self._run_fallback(self._fallback.flush)

        token = self._get_active_cancellation_token()
        try:
            events = self._invoke_primary(self._primary.flush, token=token)
        except STTCancelledError:
            raise
        except Exception as exc:
            normalized = normalize_provider_error(
                exc,
                provider_name=self._primary.provider_name,
            )
            reason = self._fallback_reason_for(normalized)
            if reason is None:
                raise self._safe_provider_error(exc, normalized) from None
            self._fallback_reason = reason
            self._replay_pending_chunks()
            return self._run_fallback(self._fallback.flush)

        fallback_reason = self._fallback_reason_from_events(events)
        if fallback_reason is not None:
            self._fallback_reason = fallback_reason
            self._replay_pending_chunks()
            return self._run_fallback(self._fallback.flush)

        sanitized = self._sanitize_provider_events(events)
        if any(e.event_type == TranscriptEventType.FINAL for e in sanitized):
            for e in sanitized:
                if e.event_type == TranscriptEventType.FINAL and e.segment is not None:
                    self._primary_final_segment_ids.add(e.segment.segment_id)
            self._unfinalized_chunks.clear()
        return sanitized

    def reset(self) -> None:
        failures: List[Exception] = []
        for adapter in (self._primary, self._fallback):
            try:
                adapter.reset()
            except Exception as exc:
                failures.append(exc)
        self._fallback_reason = None
        self._unfinalized_chunks.clear()
        self._primary_final_segment_ids.clear()
        self._segment_id_remap.clear()
        if failures:
            raise STTPermanentError(
                "Transcription provider buffers could not all be reset",
                provider_name="W2Fallback",
                details={
                    "exception_types": [type(failure).__name__ for failure in failures]
                },
            ) from None

    def _invoke_primary(
        self,
        operation: Callable[[], List[TranscriptEvent]],
        token: Optional[CancellationToken],
    ) -> List[TranscriptEvent]:
        if self._primary_retry_config is None:
            if token is not None:
                token.raise_if_cancelled()
            return operation()
        return execute_with_retry(
            operation,
            config=self._primary_retry_config,
            provider_name=self._primary.provider_name,
            sleep_func=self._sleep_func,
            cancellation_token=token,
        )

    def _record_primary_progress(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]],
        events: List[TranscriptEvent],
    ) -> None:
        saw_final = False
        saw_interim = False
        for event in events:
            if event.event_type == TranscriptEventType.FINAL and event.segment is not None:
                self._primary_final_segment_ids.add(event.segment.segment_id)
                saw_final = True
            elif event.event_type == TranscriptEventType.INTERIM:
                saw_interim = True

        if saw_final and not saw_interim:
            self._unfinalized_chunks.clear()
            return

        if saw_interim and self._max_replay_chunks > 0:
            if saw_final:
                self._unfinalized_chunks.clear()
            context_copy = dict(context) if context is not None else None
            self._unfinalized_chunks.append((chunk, context_copy))
            if len(self._unfinalized_chunks) > self._max_replay_chunks:
                self._unfinalized_chunks = self._unfinalized_chunks[-self._max_replay_chunks:]

    def _replay_pending_chunks(self) -> None:
        if not self._unfinalized_chunks:
            return
        pending = list(self._unfinalized_chunks)
        self._unfinalized_chunks.clear()
        try:
            for prev_chunk, prev_context in pending:
                self._fallback.process_audio_chunk(prev_chunk, context=prev_context)
        except Exception as exc:
            raise STTPermanentError(
                "Transcription fallback could not replay pending session audio",
                provider_name="W2Fallback",
                details={
                    "fallback_reason": self._fallback_reason or "provider_failure",
                    "fallback_exception_type": type(exc).__name__,
                },
            ) from None

    def _activate_fallback_and_process(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]],
    ) -> List[TranscriptEvent]:
        log_stt_event(
            self._logger,
            logging.WARNING,
            "provider_fallback_activated",
            session_id=(context or {}).get("session_id"),
            provider_name=self._primary.provider_name,
            sequence_id=(context or {}).get("sequence_id") if isinstance((context or {}).get("sequence_id"), int) else None,
            error_category=self._fallback_reason or "provider_failure",
            status="fallback_active",
            extra={"fallback_provider": self.fallback_label},
        )
        self._replay_pending_chunks()
        return self._run_fallback(self._fallback.process_audio_chunk, chunk, context)

    def _run_fallback(
        self,
        operation: Callable[..., List[TranscriptEvent]],
        *args: Any,
    ) -> List[TranscriptEvent]:
        try:
            events = operation(*args)
        except STTCancelledError:
            raise
        except Exception as exc:
            raise STTPermanentError(
                "Transcription provider and fallback failed",
                provider_name="W2Fallback",
                details={
                    "fallback_reason": self._fallback_reason or "provider_failure",
                    "fallback_exception_type": type(exc).__name__,
                },
            ) from None
        return self._add_fallback_metadata(events)

    def _remap_segment(self, segment: Optional[TranscriptSegment]) -> Optional[TranscriptSegment]:
        if segment is None:
            return None
        seg_id = segment.segment_id
        if seg_id in self._segment_id_remap:
            mapped_id = self._segment_id_remap[seg_id]
        elif seg_id in self._primary_final_segment_ids:
            mapped_id = f"fallback-{seg_id}"
            self._segment_id_remap[seg_id] = mapped_id
        else:
            return segment
        return segment.model_copy(update={"segment_id": mapped_id})

    def _add_fallback_metadata(
        self,
        events: List[TranscriptEvent],
    ) -> List[TranscriptEvent]:
        metadata = {
            "provider_fallback": self.fallback_label,
            "fallback_reason": self._fallback_reason or "provider_failure",
        }
        return [
            TranscriptEvent(
                event_id=event.event_id,
                session_id=event.session_id,
                event_type=event.event_type,
                timestamp=event.timestamp,
                segment=self._remap_segment(event.segment),
                error=event.error,
                metadata={**event.metadata, **metadata},
            )
            for event in events
        ]

    def _fallback_reason_from_events(
        self,
        events: List[TranscriptEvent],
    ) -> Optional[str]:
        for event in events:
            if event.error is None:
                continue
            code = event.error.code.strip().upper()
            if code in _AUTH_OR_PERMANENT_CODES:
                continue
            if code in _TRANSIENT_CODES:
                return "transient_provider_failure"
            if code in _QUOTA_CODES:
                return "quota_exhausted"
        return None

    def _sanitize_provider_events(
        self,
        events: List[TranscriptEvent],
    ) -> List[TranscriptEvent]:
        sanitized: List[TranscriptEvent] = []
        for event in events:
            if event.error is None:
                sanitized.append(event)
                continue
            sanitized.append(
                TranscriptEvent(
                    event_id=event.event_id,
                    session_id=event.session_id,
                    event_type=event.event_type,
                    timestamp=event.timestamp,
                    error=TranscriptErrorInfo(
                        code="STT_PROVIDER_ERROR",
                        message="Transcription provider reported an error",
                        details={"exception_type": "ProviderErrorEvent"},
                    ),
                    metadata={"provider_name": self._primary.provider_name},
                )
            )
        return sanitized

    @staticmethod
    def _fallback_reason_for(error: STTProviderError) -> Optional[str]:
        """Determine fallback reason strictly from normalized exception types."""
        if isinstance(error, (STTTransientError, STTTimeoutError)):
            return "transient_provider_failure"
        if isinstance(error, STTQuotaExceededError):
            return "quota_exhausted"
        # STTPermanentError (including auth, permission, bad request, config) never falls back.
        return None

    @staticmethod
    def _safe_provider_error(
        original: Exception,
        normalized: STTProviderError,
    ) -> Exception:
        if isinstance(original, (STTInputError, STTConfigurationError)):
            return STTPermanentError(
                "Transcription provider returned an internal error",
                provider_name="W2Provider",
                details={"exception_type": type(original).__name__},
            )
        if isinstance(original, STTError) and not isinstance(original, STTProviderError):
            return STTPermanentError(
                "Transcription provider returned an internal error",
                provider_name="W2Provider",
                details={"exception_type": type(original).__name__},
            )
        if isinstance(normalized, STTTimeoutError):
            return STTTimeoutError(
                "Transcription provider timed out",
                provider_name="W2Provider",
                timeout_seconds=normalized.timeout_seconds,
                details={"exception_type": type(original).__name__},
            )
        return STTPermanentError(
            "Transcription provider failed",
            provider_name="W2Provider",
            details={"exception_type": type(original).__name__},
        )
