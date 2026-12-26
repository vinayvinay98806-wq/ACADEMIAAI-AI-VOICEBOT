"""Transcript event sinks for offline demos and W5 session-event storage."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Protocol

from w2_stt.exceptions import (
    STTConfigurationError,
    STTPermanentError,
    STTTimeoutError,
    STTTransientError,
    normalize_provider_error,
)
from w2_stt.session_transcription import (
    SessionTranscriptEvent,
    TranscriptUpdateType,
)


class TranscriptEventSink(Protocol):
    """Asynchronous destination for session-scoped transcript events."""

    async def publish(self, event: SessionTranscriptEvent) -> None:
        """Publish one event; repeated event IDs must be idempotent."""


class _BoundedEventIdCache:
    """Bounded LRU-style seen event-ID cache to prevent unbounded memory growth."""

    def __init__(self, max_size: Optional[int] = 10_000) -> None:
        if max_size is not None and (
            isinstance(max_size, bool) or not isinstance(max_size, int) or max_size < 1
        ):
            raise STTConfigurationError("max_seen_event_ids must be a positive integer or None")
        self._max_size = max_size
        self._ids: OrderedDict[str, None] = OrderedDict()

    def __contains__(self, event_id: str) -> bool:
        return event_id in self._ids

    def add(self, event_id: str) -> None:
        if event_id in self._ids:
            self._ids.move_to_end(event_id)
            return
        self._ids[event_id] = None
        if self._max_size is not None and len(self._ids) > self._max_size:
            self._ids.popitem(last=False)


class InMemoryTranscriptEventSink:
    """Deterministic, deduplicating sink for local tests and mock-mode demos."""

    def __init__(self, max_seen_event_ids: Optional[int] = 10_000) -> None:
        self._events: List[SessionTranscriptEvent] = []
        self._seen_event_ids = _BoundedEventIdCache(max_seen_event_ids)
        self._lock = asyncio.Lock()

    @property
    def events(self) -> List[SessionTranscriptEvent]:
        return list(self._events)

    async def publish(self, event: SessionTranscriptEvent) -> None:
        async with self._lock:
            if event.event_id in self._seen_event_ids:
                return
            self._seen_event_ids.add(event.event_id)
            self._events.append(event)


class W5SessionEventSink:
    """Adapt W2 transcript updates to W5's generic ``SessionEvent`` repository.

    ``event_factory`` should be W5's ``SessionEvent`` model, injected by the W5
    application so W2 does not import or alter another workstream's package.
    """

    def __init__(
        self,
        repository: Any,
        event_factory: Callable[..., Any],
        max_seen_event_ids: Optional[int] = 10_000,
    ) -> None:
        self._repository = repository
        self._event_factory = event_factory
        self._seen_event_ids = _BoundedEventIdCache(max_seen_event_ids)
        self._lock = asyncio.Lock()

    async def publish(self, event: SessionTranscriptEvent) -> None:
        async with self._lock:
            if event.event_id in self._seen_event_ids:
                return
            try:
                backend_event = self._event_factory(
                    event_id=event.event_id,
                    session_id=event.session_id,
                    event_type=_backend_event_type(event.event_type),
                    payload=_event_payload(event),
                    timestamp=datetime.fromtimestamp(event.timestamp, timezone.utc),
                )
                await self._repository.add_event(event.session_id, backend_event)
            except Exception as exc:
                normalized = normalize_provider_error(
                    exc,
                    provider_name="W5SessionRepository",
                )
                details = {"exception_type": type(exc).__name__}
                if isinstance(normalized, STTTimeoutError):
                    raise STTTimeoutError(
                        "Backend transcript event publication timed out",
                        provider_name="W5SessionRepository",
                        timeout_seconds=normalized.timeout_seconds,
                        details=details,
                    ) from None
                if isinstance(normalized, STTTransientError):
                    raise STTTransientError(
                        "Backend transcript event publication temporarily failed",
                        provider_name="W5SessionRepository",
                        details=details,
                    ) from None
                raise STTPermanentError(
                    "Backend transcript event publication failed",
                    provider_name="W5SessionRepository",
                    details=details,
                ) from None
            self._seen_event_ids.add(event.event_id)


def _backend_event_type(event_type: TranscriptUpdateType) -> str:
    return {
        TranscriptUpdateType.REVISION: "transcript.revision",
        TranscriptUpdateType.FINALIZATION: "transcript.finalized",
        TranscriptUpdateType.ERROR: "transcript.error",
        TranscriptUpdateType.CANCELLED: "transcript.cancelled",
    }[event_type]


def _event_payload(event: SessionTranscriptEvent) -> Dict[str, Any]:
    return {
        "correlation_id": event.correlation_id,
        "segment_id": event.segment_id,
        "sequence_id": event.sequence_id,
        "revision": event.revision,
        "text": event.text,
        "confidence": event.confidence,
        "review_required": event.review_required,
        "source_event_id": event.source_event_id,
        "metadata": dict(event.metadata),
        "error": event.error.model_dump(mode="json") if event.error is not None else None,
    }
