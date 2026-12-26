"""Session-aware transcript revisions, finalization, and confidence review."""

from __future__ import annotations

import logging
import math
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from academiaai.audio.schemas import AudioChunk
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.exceptions import (
    STTConfigurationError,
    STTInputError,
    STTPermanentError,
    STTProviderError,
    normalize_provider_error,
    to_sanitized_transcript_error_info,
    to_transcript_error_info,
)
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.fallback import FallbackTranscriptionAdapter
from w2_stt.logging_utils import get_stt_logger, log_stt_event
from w2_stt.orchestrator import OrchestratorConfig, STTOrchestrator
from w2_stt.reliability import CancellationToken, RetryConfig
from w2_stt.schemas import TranscriptErrorInfo, TranscriptEvent, TranscriptEventType


class TranscriptUpdateType(str, Enum):
    """Consumer-facing update types derived from W2 transcript events."""

    REVISION = "revision"
    FINALIZATION = "finalization"
    ERROR = "error"
    CANCELLED = "cancelled"


class ConfidencePolicy:
    """Confidence threshold policy; missing scores are always flagged for review."""

    def __init__(self, threshold: float = 0.8) -> None:
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not math.isfinite(float(threshold))
            or not 0.0 <= threshold <= 1.0
        ):
            raise STTConfigurationError("confidence_threshold must be a finite number in [0.0, 1.0]")
        self.threshold = float(threshold)

    def requires_review(self, confidence: Optional[float]) -> bool:
        """Flag missing or below-threshold scores without discarding transcript text."""
        if confidence is None:
            return True
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not math.isfinite(float(confidence))
            or not 0.0 <= confidence <= 1.0
        ):
            raise STTInputError("Transcript confidence must be a finite number in [0.0, 1.0]")
        return confidence < self.threshold


class SessionTranscriptEvent(BaseModel):
    """Session-scoped revision/finalization event for downstream consumers.

    Segment events carry the transcript segment fields directly. Error events omit
    segment-specific fields; cancellation events retain session, sequence, type,
    and timestamp without carrying transcript text.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()), min_length=1)
    session_id: str = Field(min_length=1)
    correlation_id: str = Field(min_length=1)
    segment_id: Optional[str] = None
    sequence_id: int = Field(ge=0)
    event_type: TranscriptUpdateType
    timestamp: float = Field(ge=0.0)
    text: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    revision: int = Field(default=0, ge=0)
    review_required: bool = False
    source_event_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[TranscriptErrorInfo] = None

    @model_validator(mode="after")
    def validate_event_payload(self) -> SessionTranscriptEvent:
        if self.event_type == TranscriptUpdateType.ERROR:
            if self.error is None:
                raise ValueError("Error updates must include normalized error details")
            if self.segment_id is not None or self.text is not None:
                raise ValueError("Error updates must not include segment_id or text")
        elif self.event_type == TranscriptUpdateType.CANCELLED:
            if self.segment_id is not None or self.text is not None or self.error is not None:
                raise ValueError("Cancellation updates must not include segment_id, text, or error")
        elif self.event_type == TranscriptUpdateType.REVISION:
            if self.segment_id is None or self.text is None:
                raise ValueError("Transcript revisions require segment_id and text")
        elif self.event_type == TranscriptUpdateType.FINALIZATION:
            if self.segment_id is None or self.text is None or not self.text.strip():
                raise ValueError("Transcript finalizations require segment_id and non-empty text")
        return self


@dataclass
class _SessionStream:
    session_id: str
    correlation_id: str
    orchestrator: STTOrchestrator
    cancellation_token: CancellationToken = field(default_factory=CancellationToken)
    lock: threading.RLock = field(default_factory=threading.RLock)
    operation_lock: threading.Lock = field(default_factory=threading.Lock)
    seen_event_ids: Set[str] = field(default_factory=set)
    last_interim_sequence: Dict[str, int] = field(default_factory=dict)
    revisions: Dict[str, int] = field(default_factory=dict)
    finalized_segment_ids: Set[str] = field(default_factory=set)
    events: List[SessionTranscriptEvent] = field(default_factory=list)
    last_sequence_id: int = 0
    closed: bool = False
    active_operations: int = 0
    cleanup_complete: bool = False
    cancellation_emitted: bool = False
    deferred_events: List[SessionTranscriptEvent] = field(default_factory=list)


class SessionAwareTranscriptionManager:
    """Owns isolated W2 orchestrators and emits revision/finalization events.

    A fresh adapter is created per session to prevent provider buffers, interim
    hypotheses, or sequence counters from leaking across concurrent sessions.
    """

    def __init__(
        self,
        adapter_factory: Callable[[], BaseTranscriptionAdapter],
        confidence_threshold: float = 0.8,
        orchestrator_config: Optional[OrchestratorConfig] = None,
        fallback_adapter_factory: Optional[Callable[[], BaseTranscriptionAdapter]] = (
            DeterministicFakeTranscriber
        ),
        sleep_func: Callable[[float], None] = time.sleep,
    ) -> None:
        self._adapter_factory = adapter_factory
        self._fallback_adapter_factory = fallback_adapter_factory
        self._sleep_func = sleep_func
        self.confidence_policy = ConfidencePolicy(confidence_threshold)
        self._orchestrator_config = orchestrator_config or OrchestratorConfig()
        self._registry_lock = threading.RLock()
        self._sessions: Dict[str, _SessionStream] = {}
        self._issued_adapters: weakref.WeakSet[BaseTranscriptionAdapter] = weakref.WeakSet()
        self._logger = get_stt_logger("w2_stt.session")

    @property
    def confidence_threshold(self) -> float:
        return self.confidence_policy.threshold

    def create_session(
        self,
        session_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> str:
        """Create a session with an isolated adapter, accumulator, and identifiers."""
        identifier = session_id if session_id is not None else str(uuid.uuid4())
        correlation = correlation_id if correlation_id is not None else str(uuid.uuid4())
        if (
            not isinstance(identifier, str)
            or not isinstance(correlation, str)
            or not identifier.strip()
            or not correlation.strip()
        ):
            raise STTConfigurationError("session_id and correlation_id must not be blank")
        with self._registry_lock:
            if identifier in self._sessions:
                raise STTConfigurationError(f"Session already exists: {identifier}")

            try:
                adapter = self._adapter_factory()
            except Exception as exc:
                raise normalize_provider_error(exc, provider_name="adapter_factory") from exc
            if not isinstance(adapter, BaseTranscriptionAdapter):
                raise STTConfigurationError("adapter_factory must return a BaseTranscriptionAdapter")
            if adapter in self._issued_adapters:
                raise STTConfigurationError("adapter_factory must return a fresh adapter for each session")
            self._issued_adapters.add(adapter)

            primary_retry_config = self._orchestrator_config.retry_config
            if self._fallback_adapter_factory is not None:
                try:
                    fallback_adapter = self._fallback_adapter_factory()
                except Exception as exc:
                    raise normalize_provider_error(
                        exc,
                        provider_name="fallback_adapter_factory",
                    ) from None
                if not isinstance(fallback_adapter, BaseTranscriptionAdapter):
                    raise STTConfigurationError(
                        "fallback_adapter_factory must return a BaseTranscriptionAdapter"
                    )
                if fallback_adapter is adapter or fallback_adapter in self._issued_adapters:
                    raise STTConfigurationError(
                        "fallback_adapter_factory must return a fresh adapter for each session"
                    )
                self._issued_adapters.add(fallback_adapter)
                session_adapter: BaseTranscriptionAdapter = FallbackTranscriptionAdapter(
                    adapter,
                    fallback_adapter,
                    primary_retry_config=primary_retry_config,
                    sleep_func=self._sleep_func,
                )
                # When primary retries are configured, FallbackTranscriptionAdapter owns
                # primary retry/timeout execution; keep outer orchestrator single-shot
                # so retries do not multiply or cut off the primary retry loop.
                outer_retry_config = (
                    RetryConfig(max_retries=0, timeout_seconds=None)
                    if primary_retry_config is not None
                    else RetryConfig(max_retries=0, timeout_seconds=5.0)
                )
            else:
                session_adapter = adapter
                outer_retry_config = primary_retry_config

            config = replace(
                self._orchestrator_config,
                session_id=identifier,
                raise_on_error=False,
                retry_config=outer_retry_config,
            )
            self._sessions[identifier] = _SessionStream(
                session_id=identifier,
                correlation_id=correlation,
                orchestrator=STTOrchestrator(
                    adapter=session_adapter,
                    config=config,
                    sleep_func=self._sleep_func,
                ),
            )
        log_stt_event(
            self._logger,
            logging.INFO,
            "session_created",
            session_id=identifier,
            provider_name=session_adapter.provider_name,
            status="active",
        )
        return identifier

    def process_chunk(
        self,
        session_id: str,
        chunk: Union[AudioChunk, bytes],
    ) -> List[SessionTranscriptEvent]:
        """Transcribe one chunk and emit deduplicated revisions or finalizations."""
        state = self._get_session(session_id)
        with state.operation_lock:
            with state.lock:
                if state.cancellation_token.is_cancelled:
                    return []
                if state.closed:
                    raise STTInputError(f"Session is closed: {session_id}")
                state.active_operations += 1
            try:
                events = state.orchestrator.process_chunk(
                    chunk,
                    context={"correlation_id": state.correlation_id},
                    cancellation_token=state.cancellation_token,
                )
                with state.lock:
                    if state.cancellation_token.is_cancelled:
                        return []
                    return self._convert_events(state, events)
            finally:
                self._finish_operation(state)

    def finalize_session(self, session_id: str) -> List[SessionTranscriptEvent]:
        """Flush pending provider output and mark the session closed."""
        state = self._get_session(session_id)
        with state.operation_lock:
            with state.lock:
                if state.cancellation_token.is_cancelled or state.closed:
                    return []
                state.active_operations += 1
            try:
                events = state.orchestrator.flush(
                    cancellation_token=state.cancellation_token,
                )
                with state.lock:
                    if state.cancellation_token.is_cancelled:
                        return []
                    updates = self._convert_events(state, events)
                    state.closed = True
                    return updates
            finally:
                self._finish_operation(state)

    def cancel_session(self, session_id: str) -> List[SessionTranscriptEvent]:
        """Cancel future work and suppress any result from an in-flight provider call.

        Synchronous provider calls cannot be forcibly interrupted. The cancellation
        signal is immediate; late results are discarded and cleanup runs when the
        active call returns.
        """
        state = self._get_session(session_id)
        with state.lock:
            if state.cancellation_emitted:
                return []
            if state.closed:
                return []
            state.cancellation_token.cancel()
            state.closed = True
            event = SessionTranscriptEvent(
                session_id=state.session_id,
                correlation_id=state.correlation_id,
                sequence_id=state.last_sequence_id,
                event_type=TranscriptUpdateType.CANCELLED,
                timestamp=time.time(),
            )
            self._record(state, event)
            state.cancellation_emitted = True
            should_cleanup = state.active_operations == 0
        cleanup_errors = self._cleanup_cancelled_session(state) if should_cleanup else []
        log_stt_event(
            self._logger,
            logging.INFO,
            "session_cancelled",
            session_id=state.session_id,
            sequence_id=state.last_sequence_id,
            status="cancelled",
            extra={"cleanup_errors": len(cleanup_errors)},
        )
        return cleanup_errors + [event]

    def get_transcript(self, session_id: str, include_interim: bool = False) -> str:
        state = self._get_session(session_id)
        with state.operation_lock:
            with state.lock:
                return state.orchestrator.get_transcript(include_interim)

    def get_events(self, session_id: str) -> List[SessionTranscriptEvent]:
        state = self._get_session(session_id)
        with state.lock:
            return list(state.events)

    def drain_deferred_events(self, session_id: str) -> List[SessionTranscriptEvent]:
        """Pop any events produced asynchronously during deferred cancellation cleanup."""
        state = self._get_session(session_id)
        with state.lock:
            if not state.deferred_events:
                return []
            events = list(state.deferred_events)
            state.deferred_events.clear()
            return events

    def get_correlation_id(self, session_id: str) -> str:
        """Return the correlation identifier associated with a session."""
        return self._get_session(session_id).correlation_id

    def report_audio_gap(
        self,
        session_id: str,
        first_missing_sequence: int,
        last_missing_sequence: int,
        timestamp: float,
    ) -> SessionTranscriptEvent:
        """Record an explicit, non-transcribed audio sequence gap."""
        if (
            isinstance(first_missing_sequence, bool)
            or isinstance(last_missing_sequence, bool)
            or not isinstance(first_missing_sequence, int)
            or not isinstance(last_missing_sequence, int)
            or first_missing_sequence < 0
            or last_missing_sequence < first_missing_sequence
        ):
            raise STTInputError("Audio gap sequence range is invalid")
        state = self._get_session(session_id)
        with state.lock:
            if state.closed:
                raise STTInputError(f"Session is closed: {session_id}")
            error = to_transcript_error_info(
                STTInputError(
                    f"Audio chunks {first_missing_sequence} through "
                    f"{last_missing_sequence} were missing; no transcript was inferred"
                ),
                code_override="AUDIO_SEQUENCE_GAP",
            )
            event = SessionTranscriptEvent(
                session_id=state.session_id,
                correlation_id=state.correlation_id,
                sequence_id=first_missing_sequence,
                event_type=TranscriptUpdateType.ERROR,
                timestamp=timestamp,
                error=error,
            )
            return self._record(state, event)

    def _get_session(self, session_id: str) -> _SessionStream:
        with self._registry_lock:
            try:
                return self._sessions[session_id]
            except KeyError:
                raise STTInputError(f"Unknown transcription session: {session_id}") from None

    def _finish_operation(self, state: _SessionStream) -> None:
        with state.lock:
            state.active_operations -= 1
            should_cleanup = (
                state.cancellation_token.is_cancelled
                and state.active_operations == 0
                and not state.cleanup_complete
            )
        if should_cleanup:
            cleanup_errors = self._cleanup_cancelled_session(state)
            if cleanup_errors:
                with state.lock:
                    state.deferred_events.extend(cleanup_errors)

    def _cleanup_cancelled_session(
        self,
        state: _SessionStream,
    ) -> List[SessionTranscriptEvent]:
        with state.lock:
            if state.cleanup_complete:
                return []
            state.orchestrator.accumulator.clear_interim()
        try:
            state.orchestrator.adapter.reset()
        except Exception as exc:
            cleanup_error = STTPermanentError(
                "Transcription provider cleanup failed",
                provider_name="W2",
                details={"exception_type": type(exc).__name__},
            )
            with state.lock:
                return [
                    self._error_update(
                        state,
                        cleanup_error,
                        state.last_sequence_id,
                    )
                ]
        with state.lock:
            state.cleanup_complete = True
        return []

    def _convert_events(
        self,
        state: _SessionStream,
        events: List[TranscriptEvent],
    ) -> List[SessionTranscriptEvent]:
        updates: List[SessionTranscriptEvent] = []
        for event in events:
            if not isinstance(event, TranscriptEvent):
                updates.append(
                    self._error_update(
                        state,
                        STTPermanentError(
                            "STT orchestrator returned a malformed transcript event",
                            details={"event_type": type(event).__name__},
                        ),
                        state.last_sequence_id,
                    )
                )
                continue
            if event.event_id in state.seen_event_ids:
                continue
            state.seen_event_ids.add(event.event_id)

            sequence_id = event.metadata.get(
                "sequence_id",
                event.metadata.get("chunk_sequence_id", state.last_sequence_id),
            )
            if not isinstance(sequence_id, int) or isinstance(sequence_id, bool) or sequence_id < 0:
                updates.append(
                    self._error_update(
                        state,
                        STTPermanentError(
                            "Transcript event has invalid sequence metadata",
                            details={"source_event_id": event.event_id},
                        ),
                        state.last_sequence_id,
                    )
                )
                continue
            state.last_sequence_id = max(state.last_sequence_id, sequence_id)

            if event.session_id != state.session_id:
                updates.append(
                    self._error_update(
                        state,
                        STTPermanentError(
                            "Transcript event session does not match its transcription stream",
                            details={"source_event_id": event.event_id},
                        ),
                        sequence_id,
                    )
                )
                continue

            if event.event_type == TranscriptEventType.ERROR:
                if event.error is not None:
                    safe_error = self._sanitize_error_info(event.error)
                    update = SessionTranscriptEvent(
                        event_id=event.event_id,
                        session_id=state.session_id,
                        correlation_id=state.correlation_id,
                        sequence_id=sequence_id,
                        event_type=TranscriptUpdateType.ERROR,
                        timestamp=event.timestamp,
                        source_event_id=event.event_id,
                        metadata=dict(event.metadata),
                        error=safe_error,
                    )
                    updates.append(self._record(state, update))
                continue

            segment = event.segment
            if segment is None:
                updates.append(
                    self._error_update(
                        state,
                        STTPermanentError(
                            "Transcript event is missing its segment",
                            details={"source_event_id": event.event_id},
                        ),
                        sequence_id,
                    )
                )
                continue

            if event.event_type == TranscriptEventType.INTERIM:
                if segment.segment_id in state.finalized_segment_ids:
                    continue
                previous_sequence = state.last_interim_sequence.get(segment.segment_id)
                if previous_sequence is not None and sequence_id <= previous_sequence:
                    continue
                state.last_interim_sequence[segment.segment_id] = sequence_id
                revision = state.revisions.get(segment.segment_id, 0) + 1
                state.revisions[segment.segment_id] = revision
                update = SessionTranscriptEvent(
                    event_id=event.event_id,
                    session_id=state.session_id,
                    correlation_id=state.correlation_id,
                    segment_id=segment.segment_id,
                    sequence_id=sequence_id,
                    event_type=TranscriptUpdateType.REVISION,
                    timestamp=event.timestamp,
                    text=segment.text,
                    confidence=segment.confidence,
                    revision=revision,
                    review_required=self.confidence_policy.requires_review(segment.confidence),
                    source_event_id=event.event_id,
                    metadata=dict(event.metadata),
                )
                updates.append(self._record(state, update))
                continue

            if event.event_type == TranscriptEventType.FINAL:
                if segment.segment_id in state.finalized_segment_ids:
                    continue
                state.finalized_segment_ids.add(segment.segment_id)
                revision = state.revisions.get(segment.segment_id, 0) + 1
                state.revisions[segment.segment_id] = revision
                update = SessionTranscriptEvent(
                    event_id=event.event_id,
                    session_id=state.session_id,
                    correlation_id=state.correlation_id,
                    segment_id=segment.segment_id,
                    sequence_id=sequence_id,
                    event_type=TranscriptUpdateType.FINALIZATION,
                    timestamp=event.timestamp,
                    text=segment.text,
                    confidence=segment.confidence,
                    revision=revision,
                    review_required=self.confidence_policy.requires_review(segment.confidence),
                    source_event_id=event.event_id,
                    metadata=dict(event.metadata),
                )
                updates.append(self._record(state, update))
        return updates

    @staticmethod
    def _sanitize_error_info(error: TranscriptErrorInfo) -> TranscriptErrorInfo:
        """Sanitize provider error event payloads even when fallback is disabled."""
        code = error.code.strip().upper()
        safe_codes = {
            "STT_TIMEOUT": "Transcription provider timed out",
            "STT_TRANSIENT_ERROR": "Transcription provider experienced a transient failure",
            "STT_QUOTA_EXCEEDED": "Transcription provider quota exceeded",
            "STT_PERMANENT_ERROR": "Transcription provider failed",
            "STT_PROVIDER_ERROR": "Transcription provider reported an error",
            "AUDIO_INPUT_INVALID": "Audio input was invalid",
            "AUDIO_PREPROCESSING_FAILED": "Audio preprocessing failed",
            "STT_CANCELLED": "Transcription session was cancelled",
            "AUDIO_SEQUENCE_GAP": error.message,
        }
        safe_details: Dict[str, Any] = {}
        if error.details:
            for key in ("exception_type", "provider_name", "timeout_seconds", "fallback_reason", "fallback_exception_type"):
                if key in error.details:
                    safe_details[key] = error.details[key]
        if code in safe_codes:
            return TranscriptErrorInfo(
                code=code,
                message=safe_codes[code],
                details=safe_details or None,
            )
        return TranscriptErrorInfo(
            code="STT_PROVIDER_ERROR",
            message="Transcription provider reported an error",
            details=safe_details or {"exception_type": "ProviderErrorEvent"},
        )

    def _error_update(
        self,
        state: _SessionStream,
        error: Exception,
        sequence_id: int,
        code_override: Optional[str] = None,
    ) -> SessionTranscriptEvent:
        normalized = error if isinstance(error, STTProviderError) else normalize_provider_error(error)
        update = SessionTranscriptEvent(
            session_id=state.session_id,
            correlation_id=state.correlation_id,
            sequence_id=sequence_id,
            event_type=TranscriptUpdateType.ERROR,
            timestamp=time.time(),
            error=to_sanitized_transcript_error_info(
                normalized,
                code_override=code_override,
                provider_label="W2Provider",
            ),
        )
        return self._record(state, update)

    @staticmethod
    def _record(
        state: _SessionStream,
        event: SessionTranscriptEvent,
    ) -> SessionTranscriptEvent:
        state.events.append(event)
        return event
