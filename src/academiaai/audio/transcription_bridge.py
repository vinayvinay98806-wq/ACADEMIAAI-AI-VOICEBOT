"""W1-to-W2 transcription integration bridge (D19–D20).

Connects normalized W1 audio events (`SpeechStartEvent`, `AudioDataEvent`,
`SpeechEndEvent`) to Worker 2's actual `BaseTranscriptionAdapter` contract
discovered on `origin/feature/w2:W2/src/w2_stt/adapter.py`:

- `provider_name: str`
- `process_audio_chunk(chunk: bytes, context: Optional[Dict[str, Any]] = None) -> List[Any]`
- `flush() -> List[Any]`
- `reset() -> None`

No W2 schemas (`TranscriptSegment`, `TranscriptEvent`, `TranscriptErrorInfo`,
`SessionTranscriptEvent`) are duplicated here. Transcript events emitted by the
W2 adapter are returned directly as-is.

For W2's async `AudioEventTranscriptionPipeline`, `AudioDataEvent.to_w2_payload()`
produces the exact mapping expected by `w2_stt.audio_events.normalize_audio_event()`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Set, Tuple, Union, runtime_checkable

from .events import AudioDataEvent, AudioEvent, SpeechEndEvent, SpeechStartEvent
from .schemas import AudioError

logger = logging.getLogger("academiaai.audio.transcription_bridge")


# ============================================================================
# Bridge Exceptions & Protocols
# ============================================================================

class TranscriptionBridgeError(AudioError):
    """Raised on session isolation violations or invalid bridge operations."""
    pass


@runtime_checkable
class W2TranscriptionAdapterProtocol(Protocol):
    """Structural protocol matching W2's `w2_stt.adapter.BaseTranscriptionAdapter`."""

    @property
    def provider_name(self) -> str:
        """Human-readable identifier for the transcription provider."""
        ...

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Any]:
        """Process raw PCM bytes and return W2 TranscriptEvent instances."""
        ...

    def flush(self) -> List[Any]:
        """Flush buffered interim hypotheses and return final W2 TranscriptEvent(s)."""
        ...

    def reset(self) -> None:
        """Clear adapter state for a fresh transcription session."""
        ...


# ============================================================================
# Telemetry Models
# ============================================================================

@dataclass(frozen=True)
class SequenceGapRecord:
    """Explicit record of missing chunk sequence IDs detected during handoff."""

    expected_sequence_id: int
    received_sequence_id: int
    missing_count: int


@dataclass(frozen=True)
class BridgeErrorRecord:
    """Structured diagnostic record of a caught transcription adapter failure."""

    operation: str
    error_type: str
    message: str
    session_id: Optional[str] = None
    correlation_id: Optional[str] = None
    sequence_id: Optional[int] = None


@dataclass(frozen=True)
class BridgeStats:
    """Observable handoff metrics for a session."""

    session_id: Optional[str]
    chunks_forwarded: int
    duplicate_chunks_skipped: int
    late_chunks_skipped: int
    silence_chunks_skipped: int
    sequence_gaps: int
    flushes_performed: int
    adapter_errors: int
    gap_records: Tuple[SequenceGapRecord, ...] = field(default_factory=tuple)
    error_records: Tuple[BridgeErrorRecord, ...] = field(default_factory=tuple)


# ============================================================================
# W1 -> W2 Transcription Bridge
# ============================================================================

class W2TranscriptionBridge:
    """Adapts normalized W1 audio events to Worker 2's transcription adapter.

    Responsibilities:
    - Preserves `session_id` and `correlation_id` in W2's `context` dict.
    - Maintains strict chunk sequence ordering per session.
    - Explicitly records missing chunk sequence gaps without fabricating audio.
    - Safely suppresses duplicate and late-arriving chunks.
    - Skips non-speech/silence chunks unless `transcribe_silence=True`.
    - Flushes W2 on `SpeechEndEvent` (configurable) and on session boundary.
    - Isolates sessions strictly (rejects cross-session event injection).
    - Resets both bridge and W2 adapter state cleanly between sessions.
    - Contains adapter exceptions so audio capture cannot crash.
    """

    def __init__(
        self,
        adapter: W2TranscriptionAdapterProtocol,
        default_language: str = "en-US",
        transcribe_silence: bool = False,
        flush_on_speech_end: bool = True,
        raise_on_adapter_error: bool = False,
    ) -> None:
        self._adapter = adapter
        self.default_language = default_language
        self.transcribe_silence = bool(transcribe_silence)
        self.flush_on_speech_end = bool(flush_on_speech_end)
        self.raise_on_adapter_error = bool(raise_on_adapter_error)

        self._session_id: Optional[str] = None
        self._active_correlation_id: Optional[str] = None
        self._expected_sequence_id: Optional[int] = None
        self._seen_sequence_ids: Set[int] = set()
        self._emitted_transcript_events: List[Any] = []

        self._chunks_forwarded: int = 0
        self._duplicate_chunks_skipped: int = 0
        self._late_chunks_skipped: int = 0
        self._silence_chunks_skipped: int = 0
        self._flushes_performed: int = 0
        self._gap_records: List[SequenceGapRecord] = []
        self._error_records: List[BridgeErrorRecord] = []

    @property
    def session_id(self) -> Optional[str]:
        return self._session_id

    @property
    def provider_name(self) -> str:
        return self._adapter.provider_name

    @property
    def transcript_events(self) -> List[Any]:
        """All W2 transcript events received during the current session."""
        return list(self._emitted_transcript_events)

    def get_stats(self) -> BridgeStats:
        """Return an immutable snapshot of handoff metrics."""
        return BridgeStats(
            session_id=self._session_id,
            chunks_forwarded=self._chunks_forwarded,
            duplicate_chunks_skipped=self._duplicate_chunks_skipped,
            late_chunks_skipped=self._late_chunks_skipped,
            silence_chunks_skipped=self._silence_chunks_skipped,
            sequence_gaps=len(self._gap_records),
            flushes_performed=self._flushes_performed,
            adapter_errors=len(self._error_records),
            gap_records=tuple(self._gap_records),
            error_records=tuple(self._error_records),
        )

    def _check_session(self, event: AudioEvent) -> None:
        if self._session_id is None:
            self._session_id = event.session_id
            return
        if event.session_id != self._session_id:
            raise TranscriptionBridgeError(
                f"Session isolation violation: bridge is bound to session {self._session_id!r}, "
                f"received event for session {event.session_id!r}."
            )

    def _record_error(
        self,
        operation: str,
        exc: Exception,
        correlation_id: Optional[str] = None,
        sequence_id: Optional[int] = None,
    ) -> None:
        record = BridgeErrorRecord(
            operation=operation,
            error_type=type(exc).__name__,
            message=str(exc) or f"Adapter {operation} failed",
            session_id=self._session_id,
            correlation_id=correlation_id,
            sequence_id=sequence_id,
        )
        self._error_records.append(record)
        logger.warning(
            "W2 adapter failure during %s (session=%s, seq=%s): %s",
            operation,
            self._session_id,
            sequence_id,
            record.message,
        )

    def build_context(self, event: AudioDataEvent) -> Dict[str, Any]:
        """Construct the W2 context dictionary preserving IDs and audio metadata."""
        chunk = event.chunk
        return {
            "session_id": event.session_id,
            "correlation_id": event.correlation_id,
            "event_id": event.event_id,
            "sequence_number": chunk.sequence_id,
            "event_sequence_number": event.sequence_number,
            "timestamp_ms": chunk.timestamp_ms,
            "timestamp_offset": chunk.timestamp_ms / 1000.0,
            "duration_ms": chunk.duration_ms,
            "sample_rate": chunk.format.sample_rate,
            "channels": chunk.format.channels,
            "sample_width": chunk.format.sample_width,
            "encoding": chunk.format.encoding,
            "is_speech": event.is_speech,
            "energy": event.energy,
            "language": self.default_language,
        }

    def handle_event(self, event: AudioEvent) -> List[Any]:
        """Route one normalized W1 audio event into the W2 adapter.

        Returns the list of W2 transcript events emitted (empty if none or skipped).
        """
        if not isinstance(event, (SpeechStartEvent, AudioDataEvent, SpeechEndEvent)):
            raise TranscriptionBridgeError(
                f"Expected W1 SpeechStartEvent, AudioDataEvent, or SpeechEndEvent, got {type(event).__name__}"
            )

        self._check_session(event)

        if isinstance(event, SpeechStartEvent):
            self._active_correlation_id = event.correlation_id
            return []

        if isinstance(event, SpeechEndEvent):
            self._active_correlation_id = None
            # Intentional VAD-gated silence between utterances is not a missing-chunk gap.
            self._expected_sequence_id = None
            if self.flush_on_speech_end:
                return self.flush_session(correlation_id=event.correlation_id)
            return []

        # AudioDataEvent
        return self._handle_audio_data(event)

    def _handle_audio_data(self, event: AudioDataEvent) -> List[Any]:
        seq = event.chunk.sequence_id

        # 1. Duplicate chunk check
        if seq in self._seen_sequence_ids:
            self._duplicate_chunks_skipped += 1
            return []

        # 2. Late (out-of-order behind watermark) chunk check
        if self._expected_sequence_id is not None and seq < self._expected_sequence_id:
            self._late_chunks_skipped += 1
            return []

        # 3. Sequence gap detection (do not fabricate missing audio)
        if self._expected_sequence_id is not None and seq > self._expected_sequence_id:
            gap = SequenceGapRecord(
                expected_sequence_id=self._expected_sequence_id,
                received_sequence_id=seq,
                missing_count=seq - self._expected_sequence_id,
            )
            self._gap_records.append(gap)
            logger.warning(
                "Sequence gap detected on handoff (expected=%d, received=%d, missing=%d)",
                gap.expected_sequence_id,
                gap.received_sequence_id,
                gap.missing_count,
            )

        self._seen_sequence_ids.add(seq)
        self._expected_sequence_id = seq + 1

        # 4. Silence / non-speech gating
        if not event.is_speech and not self.transcribe_silence:
            self._silence_chunks_skipped += 1
            return []

        # 5. Forward raw PCM bytes + W2 context dict
        context = self.build_context(event)
        try:
            transcript_events = self._adapter.process_audio_chunk(
                event.chunk.data,
                context=context,
            )
        except Exception as exc:
            self._record_error(
                "process_audio_chunk",
                exc,
                correlation_id=event.correlation_id,
                sequence_id=seq,
            )
            if self.raise_on_adapter_error:
                raise
            return []

        if transcript_events is None:
            return []
        result = list(transcript_events)
        self._chunks_forwarded += 1
        self._emitted_transcript_events.extend(result)
        return result

    def handle_events(self, events: List[AudioEvent]) -> List[Any]:
        """Process a batch of normalized W1 events in order."""
        collected: List[Any] = []
        for event in events:
            collected.extend(self.handle_event(event))
        return collected

    def flush_session(self, correlation_id: Optional[str] = None) -> List[Any]:
        """Flush W2 adapter buffers at speech or session boundary."""
        try:
            transcript_events = self._adapter.flush()
        except Exception as exc:
            self._record_error(
                "flush",
                exc,
                correlation_id=correlation_id or self._active_correlation_id,
            )
            if self.raise_on_adapter_error:
                raise
            return []

        self._flushes_performed += 1
        if transcript_events is None:
            return []
        result = list(transcript_events)
        self._emitted_transcript_events.extend(result)
        return result

    def reset_session(self, new_session_id: Optional[str] = None) -> None:
        """Reset bridge and W2 adapter state cleanly between sessions."""
        try:
            self._adapter.reset()
        except Exception as exc:
            self._record_error("reset", exc)
            if self.raise_on_adapter_error:
                raise

        self._session_id = new_session_id
        self._active_correlation_id = None
        self._expected_sequence_id = None
        self._seen_sequence_ids.clear()
        self._emitted_transcript_events.clear()
        self._chunks_forwarded = 0
        self._duplicate_chunks_skipped = 0
        self._late_chunks_skipped = 0
        self._silence_chunks_skipped = 0
        self._flushes_performed = 0
        self._gap_records.clear()
        self._error_records.clear()
