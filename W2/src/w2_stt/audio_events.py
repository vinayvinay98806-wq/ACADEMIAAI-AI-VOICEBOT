"""W1 audio-event normalization and ordered session ingestion."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple, Union

from academiaai.audio.schemas import AudioChunk, AudioError, AudioFormat
from w2_stt.event_sink import TranscriptEventSink
from w2_stt.exceptions import STTConfigurationError, STTInputError
from w2_stt.logging_utils import get_stt_logger, log_stt_event
from w2_stt.session_transcription import (
    SessionAwareTranscriptionManager,
    SessionTranscriptEvent,
    TranscriptUpdateType,
)
from w2_stt.w3_adapter import W3ReasoningAdapter


@dataclass(frozen=True)
class AudioInputEvent:
    """W2 envelope around the authoritative W1 ``AudioChunk`` contract."""

    session_id: str
    correlation_id: str
    chunk: AudioChunk


def normalize_audio_event(
    payload: Union[AudioInputEvent, Mapping[str, Any]],
) -> AudioInputEvent:
    """Normalize an event envelope without duplicating W1's audio schema."""
    try:
        if isinstance(payload, AudioInputEvent):
            event = payload
        elif isinstance(payload, Mapping):
            raw_chunk = payload.get("chunk", payload.get("audio_chunk"))
            if raw_chunk is None and "data" in payload:
                raw_chunk = payload
            event = AudioInputEvent(
                session_id=payload.get("session_id"),
                correlation_id=payload.get("correlation_id"),
                chunk=_normalize_chunk(raw_chunk),
            )
        else:
            raise TypeError("Audio event must be an AudioInputEvent or mapping")
        if not isinstance(event.session_id, str) or not event.session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        if not isinstance(event.correlation_id, str) or not event.correlation_id.strip():
            raise ValueError("correlation_id must be a non-empty string")
        if not isinstance(event.chunk, AudioChunk):
            raise TypeError("chunk must be a W1 AudioChunk")
        if not math.isfinite(event.chunk.timestamp_ms):
            raise ValueError("timestamp_ms must be finite")
        if event.chunk.duration_ms is None or not math.isfinite(event.chunk.duration_ms):
            raise ValueError("duration_ms must be finite")
        return event
    except (AudioError, TypeError, ValueError, AttributeError) as exc:
        raise STTInputError(
            "Malformed W1 audio event",
            details={"exception_type": type(exc).__name__},
        ) from None


def _normalize_chunk(raw_chunk: Any) -> AudioChunk:
    if isinstance(raw_chunk, AudioChunk):
        return raw_chunk
    if not isinstance(raw_chunk, Mapping):
        raise TypeError("chunk must be an AudioChunk or chunk mapping")
    raw_format = raw_chunk.get("format")
    if isinstance(raw_format, Mapping):
        raw_format = AudioFormat(**raw_format)
    if not isinstance(raw_format, AudioFormat):
        raise TypeError("chunk format must be a W1 AudioFormat")
    return AudioChunk(
        data=raw_chunk.get("data"),
        format=raw_format,
        sequence_id=raw_chunk.get("sequence_id"),
        timestamp_ms=raw_chunk.get("timestamp_ms"),
        duration_ms=raw_chunk.get("duration_ms"),
    )


@dataclass
class _SessionAudioBuffer:
    """Thread-safe bounded out-of-order buffer; unrecoverable gaps are explicitly reported."""

    correlation_id: str
    reorder_window: int
    expected_sequence: int = 0
    pending: Dict[int, AudioInputEvent] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def accept(
        self,
        event: AudioInputEvent,
    ) -> Tuple[List[Tuple[int, int]], List[AudioInputEvent]]:
        with self._lock:
            sequence = event.chunk.sequence_id
            if sequence < self.expected_sequence or sequence in self.pending:
                return [], []

            self.pending[sequence] = event
            ready: List[AudioInputEvent] = []
            gaps: List[Tuple[int, int]] = []
            self._drain_contiguous(ready)

            while self.pending and (
                len(self.pending) > self.reorder_window
                or min(self.pending) - self.expected_sequence > self.reorder_window
            ):
                next_sequence = min(self.pending)
                if next_sequence > self.expected_sequence:
                    gaps.append((self.expected_sequence, next_sequence - 1))
                    self.expected_sequence = next_sequence
                self._drain_contiguous(ready)
            return gaps, ready

    def flush(self) -> Tuple[List[Tuple[int, int]], List[AudioInputEvent]]:
        with self._lock:
            gaps: List[Tuple[int, int]] = []
            ready: List[AudioInputEvent] = []
            while self.pending:
                next_sequence = min(self.pending)
                if next_sequence > self.expected_sequence:
                    gaps.append((self.expected_sequence, next_sequence - 1))
                    self.expected_sequence = next_sequence
                self._drain_contiguous(ready)
            return gaps, ready

    def clear(self) -> None:
        with self._lock:
            self.pending.clear()

    def _drain_contiguous(self, ready: List[AudioInputEvent]) -> None:
        while self.expected_sequence in self.pending:
            ready.append(self.pending.pop(self.expected_sequence))
            self.expected_sequence += 1


class AudioEventTranscriptionPipeline:
    """Connect W1 audio events to session transcription and an event sink.

    Missing chunks are buffered up to ``reorder_window`` sequence positions. A
    gap is then emitted explicitly and skipped; no transcript text is inferred.
    """

    def __init__(
        self,
        manager: SessionAwareTranscriptionManager,
        event_sink: TranscriptEventSink,
        reorder_window: int = 8,
        reasoning_adapter: Optional[W3ReasoningAdapter] = None,
    ) -> None:
        if (
            isinstance(reorder_window, bool)
            or not isinstance(reorder_window, int)
            or reorder_window < 1
        ):
            raise STTConfigurationError("reorder_window must be a positive integer")
        self._manager = manager
        self._event_sink = event_sink
        self._reasoning_adapter = reasoning_adapter
        self._reorder_window = reorder_window
        self._registry_lock = threading.RLock()
        self._buffers: Dict[str, _SessionAudioBuffer] = {}
        self._locks: Dict[str, asyncio.Lock] = {}
        self._publish_locks: Dict[str, asyncio.Lock] = {}
        self._publish_owners: Dict[str, Optional[asyncio.Task[Any]]] = {}
        self._reasoning_results: Dict[str, List[Any]] = {}
        self._closed_sessions: Set[str] = set()
        self._cancelled_sessions: Set[str] = set()
        self._cancelled_published: Set[str] = set()
        self._logger = get_stt_logger("w2_stt.audio_events")

    def create_session(
        self,
        session_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> str:
        """Create an isolated W2 session and its audio reorder buffer."""
        created_id = self._manager.create_session(session_id, correlation_id)
        with self._registry_lock:
            self._buffers[created_id] = _SessionAudioBuffer(
                correlation_id=self._manager.get_correlation_id(created_id),
                reorder_window=self._reorder_window,
            )
            self._locks[created_id] = asyncio.Lock()
            self._publish_locks[created_id] = asyncio.Lock()
            self._publish_owners[created_id] = None
            self._reasoning_results[created_id] = []
        return created_id

    async def ingest_audio_event(
        self,
        payload: Union[AudioInputEvent, Mapping[str, Any]],
    ) -> List[SessionTranscriptEvent]:
        """Normalize, reorder, transcribe, and publish one audio event."""
        event = normalize_audio_event(payload)
        buffer, lock = self._get_session_handles(event.session_id)
        if event.correlation_id != buffer.correlation_id:
            raise STTInputError("Audio event correlation_id does not match its session")
        async with lock:
            if event.session_id in self._closed_sessions:
                raise STTInputError(f"Audio session is closed: {event.session_id}")
            gaps, ready = buffer.accept(event)
            return await self._process_ready(event.session_id, buffer, gaps, ready)

    async def finalize_session(self, session_id: str) -> List[SessionTranscriptEvent]:
        """Drain buffered chunks, report final gaps, flush W2, and publish updates."""
        buffer, lock = self._get_session_handles(session_id)
        async with lock:
            if session_id in self._closed_sessions:
                return []
            gaps, ready = buffer.flush()
            updates = await self._process_ready(session_id, buffer, gaps, ready)
            if session_id in self._cancelled_sessions:
                await self._drain_and_publish_deferred(session_id)
                return updates
            try:
                final_updates = await asyncio.to_thread(
                    self._manager.finalize_session,
                    session_id,
                )
            except asyncio.CancelledError:
                await self._handle_task_cancellation(session_id, buffer)
                raise
            finally:
                await self._drain_and_publish_deferred(session_id)
            if session_id not in self._cancelled_sessions:
                self._closed_sessions.add(session_id)
                await self._publish_and_reason(session_id, final_updates)
                updates.extend(final_updates)
            return updates

    async def cancel_session(self, session_id: str) -> List[SessionTranscriptEvent]:
        """Request immediate cooperative cancellation and publish its event once."""
        buffer, _ = self._get_session_handles(session_id)
        self._cancelled_sessions.add(session_id)
        self._closed_sessions.add(session_id)
        updates = self._manager.cancel_session(session_id)
        buffer.clear()
        to_publish = self._filter_cancel_events(session_id, updates)
        await self._publish(session_id, to_publish)
        deferred = self._manager.drain_deferred_events(session_id)
        if deferred:
            await self._publish(session_id, deferred)
            to_publish.extend(deferred)
        return to_publish

    def get_transcript(self, session_id: str, include_interim: bool = False) -> str:
        self._get_buffer(session_id)
        return self._manager.get_transcript(session_id, include_interim)

    def get_reasoning_results(self, session_id: str) -> List[Any]:
        with self._registry_lock:
            self._get_buffer(session_id)
            return list(self._reasoning_results[session_id])

    async def _process_ready(
        self,
        session_id: str,
        buffer: _SessionAudioBuffer,
        gaps: List[Tuple[int, int]],
        ready: List[AudioInputEvent],
    ) -> List[SessionTranscriptEvent]:
        updates: List[SessionTranscriptEvent] = []
        for first_missing, last_missing in gaps:
            if session_id in self._closed_sessions or session_id in self._cancelled_sessions:
                break
            gap_event = self._manager.report_audio_gap(
                session_id,
                first_missing,
                last_missing,
                time.time(),
            )
            log_stt_event(
                self._logger,
                logging.WARNING,
                "audio_sequence_gap",
                session_id=session_id,
                sequence_id=first_missing,
                error_category="AUDIO_SEQUENCE_GAP",
                status="gap_reported",
                extra={"missing_count": last_missing - first_missing + 1},
            )
            await self._publish(session_id, [gap_event])
            updates.append(gap_event)

        for event in ready:
            if session_id in self._closed_sessions or session_id in self._cancelled_sessions:
                break
            try:
                chunk_updates = await asyncio.to_thread(
                    self._manager.process_chunk,
                    session_id,
                    event.chunk,
                )
            except asyncio.CancelledError:
                await self._handle_task_cancellation(session_id, buffer)
                raise
            finally:
                await self._drain_and_publish_deferred(session_id)
            if session_id in self._cancelled_sessions:
                break
            await self._publish_and_reason(session_id, chunk_updates)
            updates.extend(chunk_updates)
        return updates

    async def _handle_task_cancellation(
        self,
        session_id: str,
        buffer: _SessionAudioBuffer,
    ) -> None:
        """Keep manager/pipeline state consistent and emit CANCELLED on task abort."""
        self._cancelled_sessions.add(session_id)
        self._closed_sessions.add(session_id)
        cancel_events = self._manager.cancel_session(session_id)
        buffer.clear()
        to_publish = self._filter_cancel_events(session_id, cancel_events)
        deferred = self._manager.drain_deferred_events(session_id)
        all_events = to_publish + deferred
        if all_events:
            await asyncio.shield(self._publish(session_id, all_events))

    def _filter_cancel_events(
        self,
        session_id: str,
        events: List[SessionTranscriptEvent],
    ) -> List[SessionTranscriptEvent]:
        if not events:
            return []
        filtered: List[SessionTranscriptEvent] = []
        for event in events:
            if event.event_type == TranscriptUpdateType.CANCELLED:
                if session_id in self._cancelled_published:
                    continue
                self._cancelled_published.add(session_id)
            filtered.append(event)
        return filtered

    async def _drain_and_publish_deferred(self, session_id: str) -> None:
        deferred = self._manager.drain_deferred_events(session_id)
        if deferred:
            await asyncio.shield(self._publish(session_id, deferred))

    async def _publish_and_reason(
        self,
        session_id: str,
        updates: List[SessionTranscriptEvent],
    ) -> None:
        if session_id in self._cancelled_sessions:
            return
        await self._publish(session_id, updates)
        if self._reasoning_adapter is None or session_id in self._cancelled_sessions:
            return
        for update in updates:
            if session_id in self._cancelled_sessions:
                return
            if update.event_type != TranscriptUpdateType.FINALIZATION:
                continue
            result = await asyncio.to_thread(
                self._reasoning_adapter.reason_on_finalization,
                update,
            )
            if session_id in self._cancelled_sessions:
                return
            with self._registry_lock:
                self._reasoning_results[session_id].append(result)

    async def _publish(
        self,
        session_id: str,
        updates: List[SessionTranscriptEvent],
    ) -> None:
        if not updates:
            return
        with self._registry_lock:
            publish_lock = self._publish_locks[session_id]
            owner = self._publish_owners.get(session_id)
        current_task = asyncio.current_task()
        if owner is not None and owner is current_task:
            # Re-entrant call from within this task's own sink callback (e.g. cancel_session).
            for update in updates:
                await self._event_sink.publish(update)
            return
        async with publish_lock:
            with self._registry_lock:
                self._publish_owners[session_id] = current_task
            try:
                for update in updates:
                    await self._event_sink.publish(update)
            finally:
                with self._registry_lock:
                    self._publish_owners[session_id] = None

    def _get_buffer(self, session_id: str) -> _SessionAudioBuffer:
        with self._registry_lock:
            try:
                return self._buffers[session_id]
            except KeyError:
                raise STTInputError(f"Unknown audio transcription session: {session_id}") from None

    def _get_session_handles(
        self,
        session_id: str,
    ) -> Tuple[_SessionAudioBuffer, asyncio.Lock]:
        with self._registry_lock:
            try:
                return self._buffers[session_id], self._locks[session_id]
            except KeyError:
                raise STTInputError(f"Unknown audio transcription session: {session_id}") from None
