"""Narrow adapter from finalized W2 transcript events to the W3 request contract."""

from __future__ import annotations

from typing import Any, Callable, Protocol

from w2_stt.exceptions import STTInputError
from w2_stt.session_transcription import (
    SessionTranscriptEvent,
    TranscriptUpdateType,
)


class ReasoningEngine(Protocol):
    """Structural subset of the W3 reasoning engine used by this adapter."""

    def reason(self, request: Any) -> Any:
        """Return a result for a validated W3 reasoning request."""


class W3ReasoningAdapter:
    """Convert finalized speech into W3's existing ``ReasoningRequest`` shape.

    The request factory is injected by the integrating application. In W3's
    contract the final transcript is ``user_query``; W2 does not invent context,
    source references, or reasoning results.
    """

    def __init__(
        self,
        engine: ReasoningEngine,
        request_factory: Callable[..., Any],
    ) -> None:
        self._engine = engine
        self._request_factory = request_factory

    def reason_on_finalization(self, event: SessionTranscriptEvent) -> Any:
        """Run W3 only for a complete, session-scoped final transcript event."""
        if not isinstance(event, SessionTranscriptEvent):
            raise STTInputError(
                f"W3 reasoning expects a SessionTranscriptEvent, got {type(event).__name__}"
            )
        if event.event_type != TranscriptUpdateType.FINALIZATION:
            raise STTInputError(
                "W3 reasoning requires a finalized transcript event"
            )
        if not isinstance(event.text, str) or not event.text.strip():
            raise STTInputError(
                "W3 reasoning requires a non-empty finalized transcript event"
            )
        if not event.session_id.strip() or not event.event_id.strip():
            raise STTInputError(
                "W3 reasoning requires non-empty session_id and event_id"
            )
        request = self._request_factory(
            request_id=f"REQ-{event.session_id}-{event.event_id}",
            session_id=event.session_id,
            user_query=event.text,
            parameters={
                "correlation_id": event.correlation_id,
                "transcript_event_id": event.event_id,
                "transcript_confidence": event.confidence,
                "review_required": event.review_required,
            },
        )
        return self._engine.reason(request)
