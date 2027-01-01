"""Normalized audio event contracts and deterministic emitter for Worker 1 (D15–D16).

Provides normalized events emitted from the W1 audio + VAD pipeline:
- SpeechStartEvent: Emitted once when a speech utterance begins.
- AudioDataEvent: Carries the authoritative W1 AudioChunk with session/correlation IDs.
- SpeechEndEvent: Emitted once when a speech utterance ends or flushes.

Every event includes:
- session_id: Session identifier shared across the capture session.
- correlation_id: Utterance-scoped identifier preserved from SpeechStart to SpeechEnd.
- event_id: Unique identifier for the event.
- sequence_number: Strictly monotonic event sequence number within the session (0, 1, 2, ...).
- timestamp: Non-negative finite timestamp in seconds.
- event_type: Enum value ('speech_start', 'audio_data', 'speech_end').
"""

from __future__ import annotations

import enum
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .schemas import AudioChunk, AudioError
from .vad import VADResult


# ============================================================================
# Event Exceptions
# ============================================================================

class AudioEventError(AudioError):
    """Raised when an audio event payload or transition is invalid."""
    pass


# ============================================================================
# Event Types & Schemas
# ============================================================================

class AudioEventType(str, enum.Enum):
    """Normalized W1 audio event types."""

    SPEECH_START = "speech_start"
    AUDIO_DATA = "audio_data"
    SPEECH_END = "speech_end"


def _validate_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AudioEventError(f"{field_name} must be a non-empty string, got {value!r}")
    return value


def _validate_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AudioEventError(
            f"{field_name} must be a non-negative integer, got {value!r}"
        )
    return value


def _validate_non_negative_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AudioEventError(
            f"{field_name} must be a non-negative finite number, got {value!r}"
        )
    as_float = float(value)
    if not math.isfinite(as_float) or as_float < 0.0:
        raise AudioEventError(
            f"{field_name} must be a non-negative finite number, got {value!r}"
        )
    return as_float


@dataclass(frozen=True)
class AudioEvent:
    """Base contract for all normalized W1 audio events."""

    session_id: str
    correlation_id: str
    event_id: str
    sequence_number: int
    timestamp: float
    event_type: AudioEventType = field(init=False)

    def _validate_common(self) -> None:
        _validate_non_empty_str(self.session_id, "session_id")
        _validate_non_empty_str(self.correlation_id, "correlation_id")
        _validate_non_empty_str(self.event_id, "event_id")
        _validate_non_negative_int(self.sequence_number, "sequence_number")
        _validate_non_negative_float(self.timestamp, "timestamp")

    def to_dict(self) -> Dict[str, Any]:
        """Serialize common event envelope fields for logging/transport."""
        return {
            "session_id": self.session_id,
            "correlation_id": self.correlation_id,
            "event_id": self.event_id,
            "sequence_number": self.sequence_number,
            "timestamp": self.timestamp,
            "event_type": self.event_type.value,
        }


@dataclass(frozen=True)
class SpeechStartEvent(AudioEvent):
    """Emitted once when continuous speech crosses the VAD threshold."""

    energy: float = 0.0
    threshold: float = 0.0
    event_type: AudioEventType = field(default=AudioEventType.SPEECH_START, init=False)

    def __post_init__(self) -> None:
        self._validate_common()
        _validate_non_negative_float(self.energy, "energy")
        _validate_non_negative_float(self.threshold, "threshold")

    def to_dict(self) -> Dict[str, Any]:
        payload = super().to_dict()
        payload.update({"energy": self.energy, "threshold": self.threshold})
        return payload


@dataclass(frozen=True)
class AudioDataEvent(AudioEvent):
    """Normalized audio event wrapping the authoritative W1 AudioChunk.

    Reuses `academiaai.audio.schemas.AudioChunk` directly without duplicating
    audio payload schemas.
    """

    chunk: AudioChunk
    is_speech: bool = False
    energy: float = 0.0
    event_type: AudioEventType = field(default=AudioEventType.AUDIO_DATA, init=False)

    def __post_init__(self) -> None:
        self._validate_common()
        if not isinstance(self.chunk, AudioChunk):
            raise AudioEventError(
                f"chunk must be an AudioChunk instance, got {type(self.chunk).__name__}"
            )
        if not isinstance(self.is_speech, bool):
            raise AudioEventError(
                f"is_speech must be a bool, got {type(self.is_speech).__name__}"
            )
        _validate_non_negative_float(self.energy, "energy")

    def to_w2_payload(self) -> Dict[str, Any]:
        """Return mapping compatible with W2 `normalize_audio_event(payload)`."""
        return {
            "session_id": self.session_id,
            "correlation_id": self.correlation_id,
            "chunk": self.chunk,
        }

    def to_dict(self) -> Dict[str, Any]:
        payload = super().to_dict()
        payload.update(
            {
                "chunk_sequence_id": self.chunk.sequence_id,
                "chunk_timestamp_ms": self.chunk.timestamp_ms,
                "chunk_duration_ms": self.chunk.duration_ms,
                "byte_length": len(self.chunk.data),
                "is_speech": self.is_speech,
                "energy": self.energy,
            }
        )
        return payload


@dataclass(frozen=True)
class SpeechEndEvent(AudioEvent):
    """Emitted once when an active speech utterance finishes or is flushed."""

    duration_ms: float = 0.0
    chunk_count: int = 0
    reason: str = "silence"
    event_type: AudioEventType = field(default=AudioEventType.SPEECH_END, init=False)

    def __post_init__(self) -> None:
        self._validate_common()
        _validate_non_negative_float(self.duration_ms, "duration_ms")
        _validate_non_negative_int(self.chunk_count, "chunk_count")
        _validate_non_empty_str(self.reason, "reason")

    def to_dict(self) -> Dict[str, Any]:
        payload = super().to_dict()
        payload.update(
            {
                "duration_ms": self.duration_ms,
                "chunk_count": self.chunk_count,
                "reason": self.reason,
            }
        )
        return payload


# ============================================================================
# Deterministic Audio Event Emitter
# ============================================================================

class AudioEventEmitter:
    """Converts VAD classifications into strictly ordered, deduplicated W1 events.

    Ordering & ID guarantees:
    1. Every event carries `session_id`, `correlation_id`, `event_id`,
       `sequence_number`, `timestamp`, and `event_type`.
    2. A new `correlation_id` is generated for each new utterance.
    3. `SpeechStartEvent` is always emitted before the first `AudioDataEvent`
       of an utterance; `SpeechEndEvent` is always emitted after the last one.
    4. Duplicate `SpeechStartEvent`, duplicate `SpeechEndEvent`, and duplicate
       `AudioDataEvent` for an already-emitted chunk `sequence_id` are suppressed.
    5. Event `sequence_number` strictly increments (0, 1, 2, ...) within a session.
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        emit_non_speech: bool = False,
        id_factory: Optional[Callable[[str], str]] = None,
    ) -> None:
        """Initialize AudioEventEmitter.

        Args:
            session_id: Explicit session ID (auto-generated if omitted).
            emit_non_speech: If True, also emits AudioDataEvent during non-speech chunks.
            id_factory: Optional deterministic ID generator taking a prefix string.
        """
        self._id_factory = id_factory or (lambda prefix: f"{prefix}-{uuid.uuid4().hex[:12]}")
        self._session_id = _validate_non_empty_str(
            session_id if session_id is not None else self._id_factory("session"),
            "session_id",
        )
        self.emit_non_speech = bool(emit_non_speech)

        self._next_sequence_number: int = 0
        self._utterance_index: int = 0
        self._in_speech: bool = False
        self._active_correlation_id: Optional[str] = None
        self._session_idle_correlation_id: str = self._new_id("idle")
        self._utterance_start_ms: float = 0.0
        self._utterance_duration_ms: float = 0.0
        self._utterance_chunk_count: int = 0
        self._last_timestamp: float = 0.0
        self._seen_chunk_sequences: Set[int] = set()
        self._emitted_events: List[AudioEvent] = []
        self._duplicate_suppressed_count: int = 0

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    @property
    def active_correlation_id(self) -> Optional[str]:
        return self._active_correlation_id

    @property
    def next_sequence_number(self) -> int:
        return self._next_sequence_number

    @property
    def duplicate_suppressed_count(self) -> int:
        return self._duplicate_suppressed_count

    @property
    def emitted_events(self) -> List[AudioEvent]:
        return list(self._emitted_events)

    def _new_id(self, prefix: str) -> str:
        return self._id_factory(prefix)

    def _next_seq(self) -> int:
        seq = self._next_sequence_number
        self._next_sequence_number += 1
        return seq

    def _record(self, event: AudioEvent) -> AudioEvent:
        self._last_timestamp = max(self._last_timestamp, event.timestamp)
        self._emitted_events.append(event)
        return event

    def process_vad_result(self, vad_result: VADResult) -> List[AudioEvent]:
        """Process a single VADResult and return zero or more normalized events.

        Args:
            vad_result: Output from `ThresholdVAD.process_chunk`.

        Returns:
            Ordered list of emitted AudioEvent instances.

        Raises:
            AudioEventError: If `vad_result` is not a valid `VADResult`.
        """
        if not isinstance(vad_result, VADResult):
            raise AudioEventError(
                f"Expected VADResult instance, got {type(vad_result).__name__}"
            )

        chunk = vad_result.chunk
        if not isinstance(chunk, AudioChunk):
            raise AudioEventError(
                f"VADResult.chunk must be an AudioChunk instance, got {type(chunk).__name__}"
            )

        # Duplicate chunk suppression prevents duplicate AudioDataEvent and
        # duplicate speech boundary transitions for replayed chunks.
        if chunk.sequence_id in self._seen_chunk_sequences:
            self._duplicate_suppressed_count += 1
            return []
        self._seen_chunk_sequences.add(chunk.sequence_id)

        timestamp_sec = chunk.timestamp_ms / 1000.0
        chunk_duration_ms = float(chunk.duration_ms or 0.0)
        events: List[AudioEvent] = []

        if vad_result.is_speech:
            if not self._in_speech:
                self._utterance_index += 1
                self._active_correlation_id = self._new_id(f"utt-{self._utterance_index:04d}")
                self._in_speech = True
                self._utterance_start_ms = chunk.timestamp_ms
                self._utterance_duration_ms = 0.0
                self._utterance_chunk_count = 0

                events.append(
                    self._record(
                        SpeechStartEvent(
                            session_id=self._session_id,
                            correlation_id=self._active_correlation_id,
                            event_id=self._new_id("evt"),
                            sequence_number=self._next_seq(),
                            timestamp=timestamp_sec,
                            energy=float(vad_result.energy),
                            threshold=float(vad_result.threshold),
                        )
                    )
                )

            correlation_id = self._active_correlation_id or self._session_idle_correlation_id
            events.append(
                self._record(
                    AudioDataEvent(
                        session_id=self._session_id,
                        correlation_id=correlation_id,
                        event_id=self._new_id("evt"),
                        sequence_number=self._next_seq(),
                        timestamp=timestamp_sec,
                        chunk=chunk,
                        is_speech=True,
                        energy=float(vad_result.energy),
                    )
                )
            )
            self._utterance_duration_ms += chunk_duration_ms
            self._utterance_chunk_count += 1

        else:
            if self._in_speech and not vad_result.raw_is_speech:
                events.extend(self._emit_speech_end(timestamp_sec, reason="silence"))

            if self.emit_non_speech:
                correlation_id = (
                    self._active_correlation_id
                    if self._in_speech and self._active_correlation_id is not None
                    else self._session_idle_correlation_id
                )
                events.append(
                    self._record(
                        AudioDataEvent(
                            session_id=self._session_id,
                            correlation_id=correlation_id,
                            event_id=self._new_id("evt"),
                            sequence_number=self._next_seq(),
                            timestamp=timestamp_sec,
                            chunk=chunk,
                            is_speech=False,
                            energy=float(vad_result.energy),
                        )
                    )
                )

        return events

    def _emit_speech_end(self, timestamp_sec: float, reason: str) -> List[SpeechEndEvent]:
        if not self._in_speech or self._active_correlation_id is None:
            return []

        correlation_id = self._active_correlation_id
        duration_ms = self._utterance_duration_ms
        chunk_count = self._utterance_chunk_count

        # Reset utterance state BEFORE constructing event so duplicate end is impossible
        self._in_speech = False
        self._active_correlation_id = None
        self._utterance_start_ms = 0.0
        self._utterance_duration_ms = 0.0
        self._utterance_chunk_count = 0

        event = SpeechEndEvent(
            session_id=self._session_id,
            correlation_id=correlation_id,
            event_id=self._new_id("evt"),
            sequence_number=self._next_seq(),
            timestamp=max(timestamp_sec, self._last_timestamp),
            duration_ms=duration_ms,
            chunk_count=chunk_count,
            reason=reason,
        )
        self._record(event)
        return [event]

    def flush(
        self,
        timestamp: Optional[float] = None,
        reason: str = "flush",
    ) -> List[SpeechEndEvent]:
        """Close any active utterance once by emitting SpeechEndEvent."""
        ts = self._last_timestamp if timestamp is None else _validate_non_negative_float(timestamp, "timestamp")
        return self._emit_speech_end(ts, reason=reason)

    def reset(self, session_id: Optional[str] = None) -> None:
        """Reset emitter state for a fresh session."""
        if session_id is not None:
            self._session_id = _validate_non_empty_str(session_id, "session_id")
        else:
            self._session_id = self._id_factory("session")

        self._next_sequence_number = 0
        self._utterance_index = 0
        self._in_speech = False
        self._active_correlation_id = None
        self._session_idle_correlation_id = self._new_id("idle")
        self._utterance_start_ms = 0.0
        self._utterance_duration_ms = 0.0
        self._utterance_chunk_count = 0
        self._last_timestamp = 0.0
        self._seen_chunk_sequences.clear()
        self._emitted_events.clear()
        self._duplicate_suppressed_count = 0
