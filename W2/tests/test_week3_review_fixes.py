"""Regression tests for strict Week 3 code-review fixes."""

import asyncio
import gc
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
for workstream_path in (REPOSITORY_ROOT / "W3", REPOSITORY_ROOT / "W5"):
    sys.path.insert(0, str(workstream_path))

from academiaai.audio.schemas import AudioChunk, AudioFormat
from app.models.session import SessionEvent
from w3_context_reasoning.engine import DeterministicMockReasoningEngine
from w3_context_reasoning.schemas import ReasoningRequest
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.audio_events import AudioEventTranscriptionPipeline, AudioInputEvent
from w2_stt.event_sink import InMemoryTranscriptEventSink, W5SessionEventSink
from w2_stt.exceptions import (
    STTCancelledError,
    STTInputError,
    STTPermanentError,
    STTQuotaExceededError,
    STTTimeoutError,
    STTTransientError,
    normalize_provider_error,
)
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.fallback import FallbackTranscriptionAdapter
from w2_stt.orchestrator import OrchestratorConfig, STTOrchestrator
from w2_stt.reliability import CancellationToken, RetryConfig, execute_with_retry
from w2_stt.schemas import (
    TranscriptErrorInfo,
    TranscriptEvent,
    TranscriptEventType,
    TranscriptSegment,
)
from w2_stt.session_transcription import (
    SessionAwareTranscriptionManager,
    SessionTranscriptEvent,
    TranscriptUpdateType,
)
from w2_stt.w3_adapter import W3ReasoningAdapter


def make_chunk(sequence_id: int, data: bytes = b"\x00\x01" * 80) -> AudioChunk:
    return AudioChunk(
        data=data,
        format=AudioFormat(sample_rate=16000, channels=1, sample_width=2),
        sequence_id=sequence_id,
        timestamp_ms=float(sequence_id * 5),
    )


class CountingCustomFallback(BaseTranscriptionAdapter):
    """Custom fallback adapter used to verify lazy execution and identity."""

    def __init__(self) -> None:
        self.calls = 0
        self.flush_calls = 0

    @property
    def provider_name(self) -> str:
        return "CustomOfflineFallback"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.calls += 1
        return [
            TranscriptEvent(
                session_id=(context or {}).get("session_id"),
                event_type=TranscriptEventType.FINAL,
                timestamp=float(self.calls),
                segment=TranscriptSegment(
                    segment_id=f"seg-{self.calls:04d}",
                    start_time=float(self.calls - 1),
                    end_time=float(self.calls),
                    text=f"custom fallback {self.calls}",
                    confidence=0.92,
                    is_final=True,
                ),
            )
        ]

    def flush(self) -> List[TranscriptEvent]:
        self.flush_calls += 1
        return []

    def reset(self) -> None:
        self.calls = 0
        self.flush_calls = 0


class FlakyTransientAdapter(BaseTranscriptionAdapter):
    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "FlakyTransientAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionResetError(f"transient failure #{self.calls}")
        return [
            TranscriptEvent(
                session_id=(context or {}).get("session_id"),
                event_type=TranscriptEventType.FINAL,
                timestamp=1.0,
                segment=TranscriptSegment(
                    segment_id="primary-seg-1",
                    start_time=0.0,
                    end_time=1.0,
                    text="primary recovered",
                    confidence=0.96,
                    is_final=True,
                ),
            )
        ]

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        self.calls = 0


class ErrorEventOrRaiseAdapter(BaseTranscriptionAdapter):
    def __init__(
        self,
        *,
        exc: Optional[Exception] = None,
        error_event: Optional[TranscriptErrorInfo] = None,
    ) -> None:
        self._exc = exc
        self._error_event = error_event
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "ErrorEventOrRaiseAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        assert self._error_event is not None
        return [
            TranscriptEvent(
                session_id=(context or {}).get("session_id"),
                event_type=TranscriptEventType.ERROR,
                error=self._error_event,
            )
        ]

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        pass


class FailingResetBlockingAdapter(BaseTranscriptionAdapter):
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    @property
    def provider_name(self) -> str:
        return "FailingResetBlockingAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.started.set()
        self.release.wait(timeout=2)
        return []

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        raise RuntimeError("secret-cleanup-failure-detail")


class TestReviewFixesSync(unittest.TestCase):
    # ------------------------------------------------------------------
    # Fallback classification, lazy execution, retries, and identity
    # ------------------------------------------------------------------

    def test_auth_error_mentioning_quota_or_network_does_not_fallback(self) -> None:
        fallback = CountingCustomFallback()
        primary = ErrorEventOrRaiseAdapter(
            exc=RuntimeError("401 invalid api key for quota service over network")
        )
        adapter = FallbackTranscriptionAdapter(primary, fallback)

        with self.assertRaises(STTPermanentError) as ctx:
            adapter.process_audio_chunk(b"\x00\x01" * 10)

        self.assertFalse(adapter.fallback_active)
        self.assertEqual(fallback.calls, 0)
        self.assertNotIn("invalid api key", str(ctx.exception))

    def test_error_event_explicit_codes_control_fallback(self) -> None:
        quota_fb = CountingCustomFallback()
        quota_primary = ErrorEventOrRaiseAdapter(
            error_event=TranscriptErrorInfo(code="QUOTA_EXCEEDED", message="limit reached")
        )
        quota_adapter = FallbackTranscriptionAdapter(quota_primary, quota_fb)
        quota_events = quota_adapter.process_audio_chunk(b"\x00\x01" * 10)
        self.assertEqual(quota_adapter.fallback_reason, "quota_exhausted")
        self.assertEqual(quota_events[0].metadata["provider_fallback"], "CustomOfflineFallback")
        self.assertEqual(quota_adapter.provider_name, "CustomOfflineFallback")

        auth_fb = CountingCustomFallback()
        auth_primary = ErrorEventOrRaiseAdapter(
            error_event=TranscriptErrorInfo(
                code="INVALID_API_KEY",
                message="network token invalid",
            )
        )
        auth_adapter = FallbackTranscriptionAdapter(auth_primary, auth_fb)
        auth_events = auth_adapter.process_audio_chunk(b"\x00\x01" * 10)
        self.assertFalse(auth_adapter.fallback_active)
        self.assertEqual(auth_fb.calls, 0)
        self.assertEqual(auth_events[0].error.code, "STT_PROVIDER_ERROR")
        self.assertNotIn("network token invalid", auth_events[0].error.message)

        svc_fb = CountingCustomFallback()
        svc_primary = ErrorEventOrRaiseAdapter(
            error_event=TranscriptErrorInfo(
                code="SERVICE_UNAVAILABLE",
                message="try later",
            )
        )
        svc_adapter = FallbackTranscriptionAdapter(svc_primary, svc_fb)
        svc_adapter.process_audio_chunk(b"\x00\x01" * 10)
        self.assertEqual(svc_adapter.fallback_reason, "transient_provider_failure")

    def test_normalize_does_not_misclassify_digits_inside_identifier(self) -> None:
        err = normalize_provider_error(RuntimeError("bad request req_id=abc503def"))
        self.assertIsInstance(err, STTPermanentError)
        self.assertNotIsInstance(err, STTTransientError)
        self.assertIsInstance(
            normalize_provider_error(RuntimeError("monthly quota exceeded")),
            STTQuotaExceededError,
        )

    def test_lazy_fallback_not_invoked_when_primary_succeeds(self) -> None:
        primary = DeterministicFakeTranscriber()
        fallback = CountingCustomFallback()
        adapter = FallbackTranscriptionAdapter(primary, fallback)

        adapter.process_audio_chunk(b"\x00\x01" * 10, context={"session_id": "s1"})
        adapter.process_audio_chunk(b"\x01\x00" * 10, context={"session_id": "s1"})
        adapter.flush()

        self.assertEqual(fallback.calls, 0)
        self.assertEqual(fallback.flush_calls, 0)
        self.assertFalse(adapter.fallback_active)

    def test_explicit_retry_config_recovers_on_primary_before_fallback(self) -> None:
        primary = FlakyTransientAdapter(fail_times=2)
        fallback = CountingCustomFallback()
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: primary,
            fallback_adapter_factory=lambda: fallback,
            orchestrator_config=OrchestratorConfig(
                retry_config=RetryConfig(
                    max_retries=2,
                    initial_backoff_seconds=0.001,
                    timeout_seconds=1.0,
                )
            ),
            sleep_func=lambda _: None,
        )
        session_id = manager.create_session("retry-recover")
        updates = manager.process_chunk(session_id, make_chunk(0))

        self.assertEqual(primary.calls, 3)
        self.assertEqual(fallback.calls, 0)
        self.assertEqual(updates[0].text, "primary recovered")
        self.assertNotIn("provider_fallback", updates[0].metadata)

    def test_explicit_retry_exhaustion_switches_to_custom_fallback(self) -> None:
        primary = FlakyTransientAdapter(fail_times=5)
        fallback = CountingCustomFallback()
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: primary,
            fallback_adapter_factory=lambda: fallback,
            orchestrator_config=OrchestratorConfig(
                retry_config=RetryConfig(
                    max_retries=2,
                    initial_backoff_seconds=0.001,
                    timeout_seconds=1.0,
                )
            ),
            sleep_func=lambda _: None,
        )
        session_id = manager.create_session("retry-exhaust")
        updates = manager.process_chunk(session_id, make_chunk(0))

        self.assertEqual(primary.calls, 3)
        self.assertEqual(fallback.calls, 1)
        self.assertEqual(updates[0].metadata["provider_fallback"], "CustomOfflineFallback")
        self.assertEqual(updates[0].metadata["fallback_reason"], "transient_provider_failure")

    def test_midstream_fallback_after_final_remaps_colliding_segment_id(self) -> None:
        class FailOnSecondChunkAfterFinal(BaseTranscriptionAdapter):
            def __init__(self) -> None:
                self.calls = 0

            @property
            def provider_name(self) -> str:
                return "FailOnSecondChunkAfterFinal"

            def process_audio_chunk(self, chunk: bytes, context=None):
                self.calls += 1
                if self.calls == 1:
                    return [
                        TranscriptEvent(
                            session_id=(context or {}).get("session_id"),
                            event_type=TranscriptEventType.FINAL,
                            timestamp=0.5,
                            segment=TranscriptSegment(
                                segment_id="seg-0001",
                                start_time=0.0,
                                end_time=0.5,
                                text="primary final",
                                confidence=0.95,
                                is_final=True,
                            ),
                        )
                    ]
                raise ConnectionError("network drop")

            def flush(self):
                return []

            def reset(self):
                pass

        manager = SessionAwareTranscriptionManager(
            adapter_factory=FailOnSecondChunkAfterFinal,
            fallback_adapter_factory=CountingCustomFallback,
        )
        session_id = manager.create_session("remap-session")
        first = manager.process_chunk(session_id, make_chunk(0))
        second = manager.process_chunk(session_id, make_chunk(1))

        self.assertEqual(first[0].segment_id, "seg-0001")
        self.assertEqual(second[0].segment_id, "fallback-seg-0001")
        self.assertEqual(manager.get_transcript(session_id), "primary final custom fallback 1")

    def test_error_sanitized_even_when_fallback_disabled(self) -> None:
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: ErrorEventOrRaiseAdapter(
                exc=PermissionError("401 Bearer top-secret-value unauthorized")
            ),
            fallback_adapter_factory=None,
        )
        sid1 = manager.create_session("no-fallback-raise")
        err1 = manager.process_chunk(sid1, make_chunk(0))[0]
        self.assertEqual(err1.event_type, TranscriptUpdateType.ERROR)
        self.assertNotIn("top-secret-value", err1.error.message)
        self.assertNotIn("top-secret-value", str(err1.error.details))

        manager2 = SessionAwareTranscriptionManager(
            adapter_factory=lambda: ErrorEventOrRaiseAdapter(
                error_event=TranscriptErrorInfo(
                    code="VENDOR_ERR",
                    message="sk-fake-secret-in-error-event",
                    details={"raw": "sk-fake-secret-in-error-event"},
                )
            ),
            fallback_adapter_factory=None,
        )
        sid2 = manager2.create_session("no-fallback-event")
        err2 = manager2.process_chunk(sid2, make_chunk(0))[0]
        self.assertEqual(err2.error.code, "STT_PROVIDER_ERROR")
        self.assertNotIn("sk-fake-secret-in-error-event", err2.error.message)
        self.assertNotIn("sk-fake-secret-in-error-event", str(err2.error.details))

    # ------------------------------------------------------------------
    # Prompt timeout & thread avoidance
    # ------------------------------------------------------------------

    def test_timeout_returns_promptly_without_waiting_for_hung_thread(self) -> None:
        def hung_operation() -> str:
            time.sleep(1.5)
            return "too late"

        start = time.monotonic()
        with self.assertRaises(STTTimeoutError):
            execute_with_retry(
                hung_operation,
                config=RetryConfig(max_retries=0, timeout_seconds=0.05),
            )
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.5)

    def test_no_timeout_executes_on_calling_thread(self) -> None:
        caller_thread = threading.get_ident()
        observed_threads: List[int] = []

        def op() -> str:
            observed_threads.append(threading.get_ident())
            return "ok"

        result = execute_with_retry(
            op,
            config=RetryConfig(max_retries=0, timeout_seconds=None),
            cancellation_token=CancellationToken(),
        )
        self.assertEqual(result, "ok")
        self.assertEqual(observed_threads, [caller_thread])

    # ------------------------------------------------------------------
    # Concurrency, validation, W3 adapter, and orchestrator fixes
    # ------------------------------------------------------------------

    def test_concurrent_create_session_and_cancel_read_safety(self) -> None:
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)

        def create_one(idx: int) -> str:
            return manager.create_session(f"concurrent-{idx}")

        with ThreadPoolExecutor(max_workers=8) as executor:
            ids = list(executor.map(create_one, range(20)))
        self.assertEqual(len(set(ids)), 20)

        sid = ids[0]
        manager.process_chunk(sid, make_chunk(0))
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [
                executor.submit(manager.get_transcript, sid, True)
                for _ in range(10)
            ]
            cancel_future = executor.submit(manager.cancel_session, sid)
            for f in futures:
                f.result(timeout=2)
            cancel_future.result(timeout=2)

    def test_session_transcript_event_strict_validation(self) -> None:
        with self.assertRaises(ValidationError):
            SessionTranscriptEvent(
                session_id="s1",
                correlation_id="c1",
                sequence_id=0,
                event_type=TranscriptUpdateType.CANCELLED,
                timestamp=1.0,
                text="should not exist",
            )
        with self.assertRaises(ValidationError):
            SessionTranscriptEvent(
                session_id="s1",
                correlation_id="c1",
                sequence_id=0,
                event_type=TranscriptUpdateType.FINALIZATION,
                timestamp=1.0,
                segment_id="seg-1",
                text="   ",
            )
        with self.assertRaises(ValidationError):
            SessionTranscriptEvent(
                session_id="s1",
                correlation_id="c1",
                sequence_id=0,
                event_type=TranscriptUpdateType.ERROR,
                timestamp=1.0,
                segment_id="seg-1",
                error=TranscriptErrorInfo(code="E", message="err"),
            )

    def test_w3_adapter_rejects_invalid_and_non_final_events(self) -> None:
        adapter = W3ReasoningAdapter(DeterministicMockReasoningEngine(), ReasoningRequest)
        with self.assertRaises(STTInputError):
            adapter.reason_on_finalization("not-an-event")  # type: ignore[arg-type]

        interim = SessionTranscriptEvent(
            session_id="s1",
            correlation_id="c1",
            segment_id="seg-1",
            sequence_id=0,
            event_type=TranscriptUpdateType.REVISION,
            timestamp=1.0,
            text="draft",
        )
        with self.assertRaises(STTInputError):
            adapter.reason_on_finalization(interim)

        cancelled = SessionTranscriptEvent(
            session_id="s1",
            correlation_id="c1",
            sequence_id=0,
            event_type=TranscriptUpdateType.CANCELLED,
            timestamp=1.0,
        )
        with self.assertRaises(STTInputError):
            adapter.reason_on_finalization(cancelled)

    def test_orchestrator_flush_preserves_max_sequence_and_correlation(self) -> None:
        orch = STTOrchestrator(
            adapter=DeterministicFakeTranscriber(),
            config=OrchestratorConfig(session_id="seq-orch"),
        )
        orch.process_chunk(make_chunk(5), context={"correlation_id": "corr-xyz"})
        orch.process_chunk(make_chunk(2), context={"correlation_id": "corr-xyz"})
        flushed = orch.flush()
        self.assertEqual(len(flushed), 0)
        # Process one more interim at seq 1 so flush emits an event
        orch.process_chunk(make_chunk(1), context={"correlation_id": "corr-xyz"})
        flushed = orch.flush()
        self.assertEqual(len(flushed), 1)
        self.assertEqual(flushed[0].metadata["sequence_id"], 5)
        self.assertEqual(flushed[0].metadata["correlation_id"], "corr-xyz")

    def test_weakset_releases_closed_adapter_references(self) -> None:
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        manager.create_session("gc-session")
        # Both primary and fallback adapters are tracked while the session is alive.
        gc.collect()
        self.assertEqual(len(manager._issued_adapters), 2)
        # Reusing a live adapter instance across sessions must still be rejected.
        shared = DeterministicFakeTranscriber()
        strict_mgr = SessionAwareTranscriptionManager(
            adapter_factory=lambda: shared,
            fallback_adapter_factory=None,
        )
        strict_mgr.create_session("s1")
        with self.assertRaises(Exception):
            strict_mgr.create_session("s2")
        # Dropping the session reference lets WeakSet release the adapters.
        del manager._sessions["gc-session"]
        gc.collect()
        self.assertEqual(len(manager._issued_adapters), 0)


class TestReviewFixesAsync(unittest.IsolatedAsyncioTestCase):
    async def test_task_cancellation_publishes_cancelled_and_closes_pipeline(self) -> None:
        adapter = FailingResetBlockingAdapter()
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(adapter_factory=lambda: adapter)
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("task-cancel", "corr-tc")

        task = asyncio.create_task(
            pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-tc", make_chunk(0)))
        )
        await asyncio.to_thread(adapter.started.wait, 1.0)
        task.cancel()
        adapter.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

        event_types = [e.event_type for e in sink.events]
        self.assertEqual(event_types.count(TranscriptUpdateType.CANCELLED), 1)
        # Second explicit cancel must not emit duplicate CANCELLED event.
        self.assertEqual(await pipeline.cancel_session(sid), [])
        with self.assertRaises(STTInputError):
            await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-tc", make_chunk(1)))

    async def test_deferred_cleanup_error_is_propagated_to_sink(self) -> None:
        adapter = FailingResetBlockingAdapter()
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(adapter_factory=lambda: adapter)
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("cleanup-err", "corr-ce")

        ingest_task = asyncio.create_task(
            pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-ce", make_chunk(0)))
        )
        await asyncio.to_thread(adapter.started.wait, 1.0)
        await pipeline.cancel_session(sid)
        adapter.release.set()
        await ingest_task

        types = [e.event_type for e in sink.events]
        self.assertIn(TranscriptUpdateType.CANCELLED, types)
        self.assertIn(TranscriptUpdateType.ERROR, types)
        err_event = next(e for e in sink.events if e.event_type == TranscriptUpdateType.ERROR)
        self.assertNotIn("secret-cleanup-failure-detail", err_event.error.message)

    async def test_cancellation_during_gap_publish_stops_remaining_gaps(self) -> None:
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("gap-cancel", "corr-gc")

        original_publish = sink.publish

        async def cancel_after_first_gap(event: SessionTranscriptEvent) -> None:
            await original_publish(event)
            if event.error is not None and event.error.code == "AUDIO_SEQUENCE_GAP":
                await pipeline.cancel_session(sid)

        sink.publish = cancel_after_first_gap  # type: ignore[method-assign]
        await pipeline._process_ready(
            sid,
            pipeline._get_buffer(sid),
            [(0, 0), (2, 2)],
            [AudioInputEvent(sid, "corr-gc", make_chunk(3))],
        )
        gap_events = [
            e for e in sink.events if e.error is not None and e.error.code == "AUDIO_SEQUENCE_GAP"
        ]
        self.assertEqual(len(gap_events), 1)
        self.assertEqual(
            sum(1 for e in sink.events if e.event_type == TranscriptUpdateType.CANCELLED),
            1,
        )

    async def test_cancellation_during_publish_skips_w3_reasoning(self) -> None:
        calls: List[Any] = []

        class RecordingEngine:
            def reason(self, request: Any) -> Any:
                calls.append(request)
                return DeterministicMockReasoningEngine().reason(request)

        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        pipeline = AudioEventTranscriptionPipeline(
            manager,
            sink,
            reasoning_adapter=W3ReasoningAdapter(RecordingEngine(), ReasoningRequest),
        )
        sid = pipeline.create_session("no-reason-after-cancel", "corr-nr")

        original_publish = sink.publish

        async def cancel_on_final(event: SessionTranscriptEvent) -> None:
            await original_publish(event)
            if event.event_type == TranscriptUpdateType.FINALIZATION:
                await pipeline.cancel_session(sid)

        sink.publish = cancel_on_final  # type: ignore[method-assign]
        await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-nr", make_chunk(0)))
        await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-nr", make_chunk(1)))

        self.assertEqual(calls, [])
        self.assertEqual(pipeline.get_reasoning_results(sid), [])

    async def test_w5_sink_normalizes_transient_timeout_and_permanent_errors(self) -> None:
        event = SessionTranscriptEvent(
            session_id="sink-err",
            correlation_id="corr-se",
            segment_id="seg-1",
            sequence_id=0,
            event_type=TranscriptUpdateType.FINALIZATION,
            timestamp=1.0,
            text="hello",
            confidence=0.9,
            revision=1,
        )

        class FailingRepo:
            def __init__(self, exc: Exception) -> None:
                self.exc = exc

            async def add_event(self, session_id: str, backend_event: Any) -> None:
                raise self.exc

        with self.assertRaises(STTTransientError):
            await W5SessionEventSink(FailingRepo(ConnectionResetError("drop")), SessionEvent).publish(event)
        with self.assertRaises(STTTimeoutError):
            await W5SessionEventSink(FailingRepo(TimeoutError("slow db")), SessionEvent).publish(event)
        with self.assertRaises(STTPermanentError) as ctx:
            await W5SessionEventSink(FailingRepo(ValueError("bad secret payload")), SessionEvent).publish(event)
        self.assertNotIn("bad secret payload", str(ctx.exception))

    async def test_in_memory_sink_bounded_event_id_cache(self) -> None:
        sink = InMemoryTranscriptEventSink(max_seen_event_ids=2)
        for idx in range(3):
            await sink.publish(
                SessionTranscriptEvent(
                    event_id=f"evt-{idx}",
                    session_id="bounded",
                    correlation_id="c",
                    segment_id=f"seg-{idx}",
                    sequence_id=idx,
                    event_type=TranscriptUpdateType.REVISION,
                    timestamp=float(idx),
                    text="hi",
                )
            )
        # evt-2 is still cached -> deduplicated
        await sink.publish(
            SessionTranscriptEvent(
                event_id="evt-2",
                session_id="bounded",
                correlation_id="c",
                segment_id="seg-2",
                sequence_id=2,
                event_type=TranscriptUpdateType.REVISION,
                timestamp=2.0,
                text="hi",
            )
        )
        self.assertEqual(len(sink.events), 3)


if __name__ == "__main__":
    unittest.main()
