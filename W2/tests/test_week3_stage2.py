"""Week 3 D17-D21 cancellation and integration tests."""

import asyncio
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
for workstream_path in (REPOSITORY_ROOT / "W3", REPOSITORY_ROOT / "W5"):
    sys.path.insert(0, str(workstream_path))

from academiaai.audio.schemas import AudioChunk, AudioFormat
from app.models.session import Session, SessionEvent
from app.repositories.in_memory_session import InMemorySessionRepository
from w3_context_reasoning.engine import DeterministicMockReasoningEngine
from w3_context_reasoning.schemas import ReasoningRequest
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.audio_events import AudioEventTranscriptionPipeline, AudioInputEvent
from w2_stt.event_sink import InMemoryTranscriptEventSink, W5SessionEventSink
from w2_stt.exceptions import STTCancelledError, STTInputError, STTTransientError
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.reliability import CancellationToken, RetryConfig, execute_with_retry
from w2_stt.schemas import TranscriptEvent, TranscriptEventType, TranscriptSegment
from w2_stt.session_transcription import (
    SessionAwareTranscriptionManager,
    SessionTranscriptEvent,
    TranscriptUpdateType,
)
from w2_stt.w3_adapter import W3ReasoningAdapter


def audio_chunk(sequence_id: int, data: bytes = b"\x00\x01" * 80) -> AudioChunk:
    return AudioChunk(
        data=data,
        format=AudioFormat(sample_rate=16000, channels=1, sample_width=2),
        sequence_id=sequence_id,
        timestamp_ms=float(sequence_id * 5),
    )


class RaisingAdapter(BaseTranscriptionAdapter):
    def __init__(self, message: str) -> None:
        self.message = message
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "RaisingAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.calls += 1
        if "quota" in self.message.lower():
            raise RuntimeError(self.message)
        if "network" in self.message.lower():
            raise ConnectionError(self.message)
        raise PermissionError(self.message)

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        pass


class BlockingAdapter(BaseTranscriptionAdapter):
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.reset_calls = 0

    @property
    def provider_name(self) -> str:
        return "BlockingAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.started.set()
        if not self.release.wait(timeout=3):
            raise TimeoutError("test adapter was not released")
        session_id = (context or {}).get("session_id")
        segment = TranscriptSegment(
            segment_id="late-segment",
            start_time=0.0,
            end_time=0.5,
            text="late result",
            confidence=0.9,
            is_final=False,
        )
        return [
            TranscriptEvent(
                session_id=session_id,
                event_type=TranscriptEventType.INTERIM,
                segment=segment,
            )
        ]

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        self.reset_calls += 1


class ProviderErrorEventAdapter(BaseTranscriptionAdapter):
    @property
    def provider_name(self) -> str:
        return "ProviderErrorEventAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        from w2_stt.schemas import TranscriptErrorInfo

        return [
            TranscriptEvent(
                session_id=(context or {}).get("session_id"),
                event_type=TranscriptEventType.ERROR,
                error=TranscriptErrorInfo(
                    code="PRIVATE_PROVIDER_CODE",
                    message="private provider exception detail",
                ),
            )
        ]

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        pass


class FailsAfterFirstChunkAdapter(BaseTranscriptionAdapter):
    def __init__(self) -> None:
        self.fake = DeterministicFakeTranscriber()
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "FailsAfterFirstChunkAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.calls += 1
        if self.calls == 1:
            return self.fake.process_audio_chunk(chunk, context)
        raise ConnectionError("synthetic outage after initial interim")

    def flush(self) -> List[TranscriptEvent]:
        return self.fake.flush()

    def reset(self) -> None:
        self.fake.reset()


class TestWeek3CancellationAndFallback(unittest.TestCase):
    def test_cancel_discards_late_provider_result_and_cleans_adapter(self) -> None:
        adapter = BlockingAdapter()
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: adapter,
        )
        session_id = manager.create_session("cancel-session", "cancel-correlation")
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(manager.process_chunk, session_id, audio_chunk(0))
            self.assertTrue(adapter.started.wait(timeout=1))
            cancellation = manager.cancel_session(session_id)
            self.assertEqual(len(cancellation), 1)
            self.assertEqual(cancellation[0].event_type, TranscriptUpdateType.CANCELLED)
            adapter.release.set()
            self.assertEqual(result.result(timeout=2), [])

        self.assertEqual(adapter.reset_calls, 1)
        self.assertEqual(
            [event.event_type for event in manager.get_events(session_id)],
            [TranscriptUpdateType.CANCELLED],
        )
        self.assertEqual(manager.get_transcript(session_id, include_interim=True), "")
        self.assertEqual(manager.cancel_session(session_id), [])

    def test_cancelling_one_session_does_not_block_another(self) -> None:
        blocked = BlockingAdapter()
        created = 0

        def adapter_factory() -> BaseTranscriptionAdapter:
            nonlocal created
            created += 1
            return blocked if created == 1 else DeterministicFakeTranscriber()

        manager = SessionAwareTranscriptionManager(adapter_factory)
        cancelled_session = manager.create_session("blocked-session")
        active_session = manager.create_session("active-session")
        with ThreadPoolExecutor(max_workers=1) as executor:
            late_result = executor.submit(
                manager.process_chunk,
                cancelled_session,
                audio_chunk(0),
            )
            self.assertTrue(blocked.started.wait(timeout=1))
            manager.cancel_session(cancelled_session)
            active_updates = manager.process_chunk(active_session, audio_chunk(0))
            blocked.release.set()
            self.assertEqual(late_result.result(timeout=2), [])

        self.assertEqual(active_updates[0].session_id, active_session)
        self.assertEqual(active_updates[0].event_type, TranscriptUpdateType.REVISION)

    def test_fallback_preserves_progress_from_before_provider_outage(self) -> None:
        primary = FailsAfterFirstChunkAdapter()
        manager = SessionAwareTranscriptionManager(adapter_factory=lambda: primary)
        session_id = manager.create_session("midstream-fallback")

        interim = manager.process_chunk(session_id, audio_chunk(0))
        final = manager.process_chunk(session_id, audio_chunk(1))

        self.assertEqual(interim[0].event_type, TranscriptUpdateType.REVISION)
        self.assertEqual(final[0].event_type, TranscriptUpdateType.FINALIZATION)
        self.assertEqual(final[0].segment_id, interim[0].segment_id)
        self.assertIn("provider_fallback", final[0].metadata)

    def test_cancel_during_retry_backoff_prevents_next_attempt(self) -> None:
        token = CancellationToken()
        attempts = 0
        started = threading.Event()

        def transient_failure() -> None:
            nonlocal attempts
            attempts += 1
            started.set()
            raise STTTransientError("temporary failure")

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                execute_with_retry,
                transient_failure,
                RetryConfig(
                    max_retries=5,
                    initial_backoff_seconds=3.0,
                    max_backoff_seconds=3.0,
                    timeout_seconds=1.0,
                ),
                "test-provider",
                lambda _: None,
                token,
            )
            self.assertTrue(started.wait(timeout=1))
            token.cancel()
            with self.assertRaises(STTCancelledError):
                future.result(timeout=1)
        self.assertEqual(attempts, 1)

    def test_network_failure_switches_once_to_deterministic_fallback(self) -> None:
        primary = RaisingAdapter("network is unavailable")
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: primary,
        )
        session_id = manager.create_session("fallback-session")

        first = manager.process_chunk(session_id, audio_chunk(0))
        second = manager.process_chunk(session_id, audio_chunk(1))

        self.assertEqual(primary.calls, 1)
        self.assertTrue(first[0].metadata["provider_fallback"] == "deterministic_mock")
        self.assertEqual(first[0].metadata["fallback_reason"], "transient_provider_failure")
        self.assertEqual(second[0].event_type, TranscriptUpdateType.FINALIZATION)

    def test_quota_failure_uses_mock_but_auth_failure_does_not(self) -> None:
        quota = RaisingAdapter("monthly quota exceeded")
        quota_manager = SessionAwareTranscriptionManager(adapter_factory=lambda: quota)
        quota_session = quota_manager.create_session("quota-session")
        quota_update = quota_manager.process_chunk(quota_session, audio_chunk(0))[0]
        self.assertEqual(quota_update.metadata["fallback_reason"], "quota_exhausted")
        self.assertEqual(quota.calls, 1)

        auth = RaisingAdapter("401 secret-token unauthorized")
        auth_manager = SessionAwareTranscriptionManager(adapter_factory=lambda: auth)
        auth_session = auth_manager.create_session("auth-session")
        auth_update = auth_manager.process_chunk(auth_session, audio_chunk(0))[0]
        self.assertEqual(auth_update.event_type, TranscriptUpdateType.ERROR)
        self.assertNotIn("secret-token", auth_update.error.message)
        self.assertNotIn("secret-token", str(auth_update.error.details))
        self.assertEqual(auth.calls, 1)

    def test_fallback_failure_is_normalized_without_raw_exception_text(self) -> None:
        primary = RaisingAdapter("network unavailable")
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: primary,
            fallback_adapter_factory=lambda: RaisingAdapter("fallback private detail"),
        )
        session_id = manager.create_session("fallback-failure")
        update = manager.process_chunk(session_id, audio_chunk(0))[0]

        self.assertEqual(update.event_type, TranscriptUpdateType.ERROR)
        self.assertNotIn("fallback private detail", update.error.message)
        self.assertNotIn("fallback private detail", str(update.error.details))

    def test_provider_error_event_is_sanitized_without_fallback(self) -> None:
        manager = SessionAwareTranscriptionManager(
            adapter_factory=ProviderErrorEventAdapter,
        )
        session_id = manager.create_session("provider-error-event")
        update = manager.process_chunk(session_id, audio_chunk(0))[0]

        self.assertEqual(update.event_type, TranscriptUpdateType.ERROR)
        self.assertEqual(update.error.code, "STT_PROVIDER_ERROR")
        self.assertNotIn("private provider exception detail", update.error.message)


class TestWeek3AudioAndEventIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        self.sink = InMemoryTranscriptEventSink()
        self.pipeline = AudioEventTranscriptionPipeline(
            self.manager,
            self.sink,
            reorder_window=3,
        )
        self.session_id = self.pipeline.create_session(
            "audio-session",
            "audio-correlation",
        )

    async def test_w1_audio_event_is_reordered_and_session_metadata_is_preserved(self) -> None:
        later = AudioInputEvent(
            session_id=self.session_id,
            correlation_id="audio-correlation",
            chunk=audio_chunk(1),
        )
        self.assertEqual(await self.pipeline.ingest_audio_event(later), [])
        updates = await self.pipeline.ingest_audio_event(
            AudioInputEvent(
                session_id=self.session_id,
                correlation_id="audio-correlation",
                chunk=audio_chunk(0),
            )
        )

        self.assertEqual([update.sequence_id for update in updates], [0, 1])
        self.assertTrue(all(update.session_id == self.session_id for update in updates))
        self.assertEqual(
            [event.sequence_id for event in self.sink.events],
            [0, 1],
        )

    async def test_missing_chunk_is_reported_then_buffered_audio_is_processed(self) -> None:
        await self.pipeline.ingest_audio_event(
            AudioInputEvent(self.session_id, "audio-correlation", audio_chunk(0))
        )
        self.assertEqual(
            await self.pipeline.ingest_audio_event(
                AudioInputEvent(self.session_id, "audio-correlation", audio_chunk(2))
            ),
            [],
        )

        updates = await self.pipeline.finalize_session(self.session_id)
        gap = next(
            update
            for update in updates
            if update.error is not None and update.error.code == "AUDIO_SEQUENCE_GAP"
        )
        self.assertEqual(gap.sequence_id, 1)
        self.assertIn("no transcript was inferred", gap.error.message)
        self.assertTrue(
            any(update.sequence_id == 2 for update in updates if update.text is not None)
        )

    async def test_duplicate_audio_chunk_is_suppressed(self) -> None:
        event = AudioInputEvent(
            self.session_id,
            "audio-correlation",
            audio_chunk(0),
        )
        first = await self.pipeline.ingest_audio_event(event)
        duplicate = await self.pipeline.ingest_audio_event(event)
        self.assertEqual(len(first), 1)
        self.assertEqual(duplicate, [])
        self.assertEqual(len(self.sink.events), 1)

    async def test_audio_sessions_publish_independently(self) -> None:
        second_session = self.pipeline.create_session(
            "second-audio-session",
            "second-correlation",
        )
        first_updates = await self.pipeline.ingest_audio_event(
            AudioInputEvent(
                self.session_id,
                "audio-correlation",
                audio_chunk(0, b"\x00\x01" * 80),
            )
        )
        second_updates = await self.pipeline.ingest_audio_event(
            AudioInputEvent(
                second_session,
                "second-correlation",
                audio_chunk(0, b"\x01\x00" * 80),
            )
        )
        self.assertEqual(first_updates[0].session_id, self.session_id)
        self.assertEqual(second_updates[0].session_id, second_session)
        self.assertNotEqual(first_updates[0].event_id, second_updates[0].event_id)

    async def test_reorder_window_overflow_emits_a_gap_and_continues(self) -> None:
        updates = await self.pipeline.ingest_audio_event(
            AudioInputEvent(
                self.session_id,
                "audio-correlation",
                audio_chunk(4),
            )
        )
        self.assertEqual(updates[0].error.code, "AUDIO_SEQUENCE_GAP")
        self.assertEqual(updates[0].sequence_id, 0)
        self.assertTrue(any(update.sequence_id == 4 for update in updates if update.text))

    async def test_malformed_audio_event_and_wrong_correlation_are_rejected(self) -> None:
        with self.assertRaises(STTInputError):
            await self.pipeline.ingest_audio_event(
                {"session_id": self.session_id, "correlation_id": "x", "chunk": {"data": b""}}
            )
        with self.assertRaises(STTInputError):
            await self.pipeline.ingest_audio_event(
                AudioInputEvent(self.session_id, "wrong-correlation", audio_chunk(0))
            )

    async def test_cancelled_pipeline_publishes_cancelled_event_and_rejects_late_audio(self) -> None:
        await self.pipeline.ingest_audio_event(
            AudioInputEvent(self.session_id, "audio-correlation", audio_chunk(0))
        )
        cancelled = await self.pipeline.cancel_session(self.session_id)
        self.assertEqual(cancelled[0].event_type, TranscriptUpdateType.CANCELLED)
        with self.assertRaises(STTInputError):
            await self.pipeline.ingest_audio_event(
                AudioInputEvent(self.session_id, "audio-correlation", audio_chunk(1))
            )

    async def test_w5_session_repository_adapter_publishes_idempotently(self) -> None:
        repository = InMemorySessionRepository()
        await repository.create(Session(session_id=self.session_id))
        event = SessionTranscriptEvent(
            session_id=self.session_id,
            correlation_id="audio-correlation",
            segment_id="seg-w5",
            sequence_id=4,
            event_type=TranscriptUpdateType.FINALIZATION,
            timestamp=10.0,
            text="final result",
            confidence=0.95,
            revision=2,
        )
        sink = W5SessionEventSink(repository, SessionEvent)

        await sink.publish(event)
        await sink.publish(event)
        stored = await repository.get_events(self.session_id)

        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].event_type, "transcript.finalized")
        self.assertEqual(stored[0].payload["correlation_id"], "audio-correlation")
        self.assertEqual(stored[0].payload["text"], "final result")
        self.assertEqual(stored[0].event_id, event.event_id)

    async def test_w3_adapter_uses_existing_reasoning_request_contract(self) -> None:
        final_event = SessionTranscriptEvent(
            session_id=self.session_id,
            correlation_id="audio-correlation",
            segment_id="seg-reason",
            sequence_id=1,
            event_type=TranscriptUpdateType.FINALIZATION,
            timestamp=10.0,
            text="Explain photosynthesis",
            confidence=0.97,
            revision=1,
        )
        engine = CapturingReasoningEngine()
        adapter = W3ReasoningAdapter(engine, ReasoningRequest)

        result = adapter.reason_on_finalization(final_event)

        self.assertEqual(engine.request.session_id, self.session_id)
        self.assertEqual(engine.request.user_query, "Explain photosynthesis")
        self.assertEqual(result.request_id, engine.request.request_id)

    async def test_full_audio_pipeline_invokes_w3_only_after_finalization(self) -> None:
        engine = CapturingReasoningEngine()
        pipeline = AudioEventTranscriptionPipeline(
            SessionAwareTranscriptionManager(DeterministicFakeTranscriber),
            InMemoryTranscriptEventSink(),
            reasoning_adapter=W3ReasoningAdapter(engine, ReasoningRequest),
        )
        session_id = pipeline.create_session("reasoning-session", "reasoning-correlation")
        first = await pipeline.ingest_audio_event(
            AudioInputEvent(
                session_id,
                "reasoning-correlation",
                audio_chunk(0),
            )
        )
        self.assertEqual(first[0].event_type, TranscriptUpdateType.REVISION)
        self.assertEqual(pipeline.get_reasoning_results(session_id), [])

        second = await pipeline.ingest_audio_event(
            AudioInputEvent(
                session_id,
                "reasoning-correlation",
                audio_chunk(1),
            )
        )
        self.assertEqual(second[0].event_type, TranscriptUpdateType.FINALIZATION)
        self.assertEqual(len(pipeline.get_reasoning_results(session_id)), 1)
        self.assertEqual(engine.request.user_query, second[0].text)


class CapturingReasoningEngine:
    def __init__(self) -> None:
        self.request: Optional[ReasoningRequest] = None
        self.engine = DeterministicMockReasoningEngine()

    def reason(self, request: ReasoningRequest) -> Any:
        self.request = request
        return self.engine.reason(request)


if __name__ == "__main__":
    unittest.main()
