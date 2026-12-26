"""Week 4 D25-D27 cancellation consistency regression tests."""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from tests.fixtures.synthetic_audio import generate_synthetic_chunks
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.audio_events import AudioEventTranscriptionPipeline, AudioInputEvent
from w2_stt.event_sink import InMemoryTranscriptEventSink
from w2_stt.exceptions import STTCancelledError, STTInputError, STTTransientError
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.orchestrator import OrchestratorConfig
from w2_stt.reliability import CancellationToken, RetryConfig
from w2_stt.schemas import TranscriptEvent, TranscriptEventType, TranscriptSegment
from w2_stt.session_transcription import (
    SessionAwareTranscriptionManager,
    TranscriptUpdateType,
)


class BlockingOnceAdapter(BaseTranscriptionAdapter):
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.reset_calls = 0

    @property
    def provider_name(self) -> str:
        return "BlockingOnceAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.started.set()
        self.release.wait(timeout=2)
        return [
            TranscriptEvent(
                session_id=(context or {}).get("session_id"),
                event_type=TranscriptEventType.FINAL,
                timestamp=1.0,
                segment=TranscriptSegment(
                    segment_id="late-final",
                    start_time=0.0,
                    end_time=1.0,
                    text="must be discarded",
                    confidence=0.95,
                    is_final=True,
                ),
            )
        ]

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        self.reset_calls += 1


class RetryingThenFailAdapter(BaseTranscriptionAdapter):
    def __init__(self, started: threading.Event) -> None:
        self.started = started
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "RetryingThenFailAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.calls += 1
        self.started.set()
        raise STTTransientError("temporary failure")

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        pass


class TestWeek4CancellationConsistency(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_before_transcription_begins(self) -> None:
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("cancel-before", "corr-cb")

        cancelled = await pipeline.cancel_session(sid)
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0].event_type, TranscriptUpdateType.CANCELLED)

        chunk = generate_synthetic_chunks(chunk_count=1)[0]
        with self.assertRaises(STTInputError):
            await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-cb", chunk))
        self.assertEqual(await pipeline.finalize_session(sid), [])
        self.assertEqual(pipeline.get_transcript(sid, include_interim=True), "")

    async def test_cancel_during_in_flight_transcription_discards_result(self) -> None:
        adapter = BlockingOnceAdapter()
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(adapter_factory=lambda: adapter)
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("cancel-inflight", "corr-ci")

        chunk = generate_synthetic_chunks(chunk_count=1)[0]
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(manager.process_chunk, sid, chunk)
            self.assertTrue(adapter.started.wait(timeout=1.0))
            cancel_events = manager.cancel_session(sid)
            self.assertEqual(cancel_events[0].event_type, TranscriptUpdateType.CANCELLED)
            adapter.release.set()
            self.assertEqual(future.result(timeout=2.0), [])

        self.assertEqual(adapter.reset_calls, 1)
        self.assertEqual(manager.get_transcript(sid, include_interim=True), "")
        self.assertEqual(manager.finalize_session(sid), [])

    async def test_cancel_between_chunks_and_after_partial_transcript(self) -> None:
        chunks = generate_synthetic_chunks(chunk_count=10, seed=55)
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("cancel-partial", "corr-cp")

        # Chunk 0 -> interim, Chunk 1 -> final, Chunk 2 -> interim
        await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-cp", chunks[0]))
        await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-cp", chunks[1]))
        await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-cp", chunks[2]))
        final_before_cancel = pipeline.get_transcript(sid)
        self.assertTrue(len(final_before_cancel) > 0)

        cancelled = await pipeline.cancel_session(sid)
        self.assertEqual(cancelled[0].event_type, TranscriptUpdateType.CANCELLED)
        # Finalized text preserved; pending interim discarded.
        self.assertEqual(pipeline.get_transcript(sid), final_before_cancel)
        self.assertEqual(pipeline.get_transcript(sid, include_interim=True), final_before_cancel)

        # No duplicate cancel, no finalize, no post-cancel chunks.
        self.assertEqual(await pipeline.cancel_session(sid), [])
        self.assertEqual(await pipeline.finalize_session(sid), [])
        with self.assertRaises(STTInputError):
            await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-cp", chunks[3]))

    def test_cancel_during_long_session_stops_subsequent_segments(self) -> None:
        chunks = generate_synthetic_chunks(chunk_count=50, seed=77)
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        sid = manager.create_session("cancel-long")

        for idx, chunk in enumerate(chunks):
            if idx == 12:
                manager.cancel_session(sid)
                snapshot = manager.get_transcript(sid)
            updates = manager.process_chunk(sid, chunk)
            if idx >= 12:
                self.assertEqual(updates, [])

        self.assertEqual(manager.get_transcript(sid), snapshot)
        self.assertEqual(manager.finalize_session(sid), [])
        cancel_count = sum(
            1 for e in manager.get_events(sid) if e.event_type == TranscriptUpdateType.CANCELLED
        )
        self.assertEqual(cancel_count, 1)

    def test_cancel_during_retry_backoff_prevents_fallback_activation(self) -> None:
        started = threading.Event()
        primary = RetryingThenFailAdapter(started)
        fallback_calls = 0

        class CountingFallback(BaseTranscriptionAdapter):
            @property
            def provider_name(self) -> str:
                return "CountingFallback"

            def process_audio_chunk(self, chunk: bytes, context=None):
                nonlocal fallback_calls
                fallback_calls += 1
                return []

            def flush(self):
                return []

            def reset(self):
                pass

        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: primary,
            fallback_adapter_factory=CountingFallback,
            orchestrator_config=OrchestratorConfig(
                retry_config=RetryConfig(
                    max_retries=4,
                    initial_backoff_seconds=2.0,
                    max_backoff_seconds=2.0,
                    timeout_seconds=1.0,
                )
            ),
        )
        sid = manager.create_session("cancel-fallback")
        chunk = generate_synthetic_chunks(chunk_count=1)[0]

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(manager.process_chunk, sid, chunk)
            self.assertTrue(started.wait(timeout=1.0))
            manager.cancel_session(sid)
            self.assertEqual(future.result(timeout=1.5), [])

        self.assertEqual(primary.calls, 1)
        self.assertEqual(fallback_calls, 0)

    def test_cancellation_token_raises_normalized_cancelled_error(self) -> None:
        token = CancellationToken()
        token.cancel()
        with self.assertRaises(STTCancelledError):
            token.raise_if_cancelled()


if __name__ == "__main__":
    unittest.main()
