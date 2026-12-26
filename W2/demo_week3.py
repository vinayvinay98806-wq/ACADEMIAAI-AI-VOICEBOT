"""Offline Week 3 demonstration: audio events, fallback, W3 reasoning, and sink."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
for workstream_path in (
    REPOSITORY_ROOT / "W1" / "src",
    REPOSITORY_ROOT / "W3",
):
    sys.path.insert(0, str(workstream_path))

from academiaai.audio.schemas import AudioChunk, AudioFormat
from w3_context_reasoning.engine import DeterministicMockReasoningEngine
from w3_context_reasoning.schemas import ReasoningRequest
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.audio_events import AudioEventTranscriptionPipeline, AudioInputEvent
from w2_stt.event_sink import InMemoryTranscriptEventSink
from w2_stt.session_transcription import SessionAwareTranscriptionManager
from w2_stt.w3_adapter import W3ReasoningAdapter


class UnavailableDemoProvider(BaseTranscriptionAdapter):
    """Simulate a provider outage without making a network request."""

    @property
    def provider_name(self) -> str:
        return "UnavailableDemoProvider"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Any]:
        raise ConnectionError("synthetic offline-demo provider outage")

    def flush(self) -> List[Any]:
        return []

    def reset(self) -> None:
        pass


async def main() -> None:
    sink = InMemoryTranscriptEventSink()
    manager = SessionAwareTranscriptionManager(
        adapter_factory=UnavailableDemoProvider,
        confidence_threshold=0.9,
    )
    reasoning = W3ReasoningAdapter(
        DeterministicMockReasoningEngine(),
        ReasoningRequest,
    )
    pipeline = AudioEventTranscriptionPipeline(
        manager,
        sink,
        reasoning_adapter=reasoning,
    )
    session_id = pipeline.create_session(
        "week3-demo-session",
        "week3-demo-correlation",
    )
    audio_format = AudioFormat(sample_rate=16000, channels=1, sample_width=2)

    print(f"Session: {session_id}")
    print("Audio source: deterministic W1 AudioChunk fixtures")
    print("Provider: synthetic outage -> DeterministicFakeTranscriber fallback")
    for sequence_id, data in enumerate((b"\x00\x01" * 80, b"\x01\x00" * 80)):
        chunk = AudioChunk(
            data=data,
            format=audio_format,
            sequence_id=sequence_id,
            timestamp_ms=sequence_id * 5.0,
        )
        updates = await pipeline.ingest_audio_event(
            AudioInputEvent(
                session_id=session_id,
                correlation_id="week3-demo-correlation",
                chunk=chunk,
            )
        )
        for update in updates:
            print(
                f"{update.event_type.value}: session={update.session_id}, "
                f"sequence={update.sequence_id}, text={update.text!r}, "
                f"fallback={update.metadata.get('provider_fallback', 'no')}"
            )

    await pipeline.finalize_session(session_id)
    print(f"Transcript: {pipeline.get_transcript(session_id)!r}")
    print(f"Mock event sink received: {len(sink.events)} transcript events")
    for result in pipeline.get_reasoning_results(session_id):
        print(f"W3 mock reasoning status: {result.status}")


if __name__ == "__main__":
    asyncio.run(main())
