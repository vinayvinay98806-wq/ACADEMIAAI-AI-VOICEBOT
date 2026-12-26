"""Week 4 D25-D27 long-session consistency regression tests."""

import unittest
from typing import Any, Dict, List, Optional

from tests.fixtures.synthetic_audio import generate_synthetic_chunks
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.audio_events import AudioEventTranscriptionPipeline, AudioInputEvent
from w2_stt.event_sink import InMemoryTranscriptEventSink
from w2_stt.exceptions import STTInputError
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.schemas import TranscriptEvent
from w2_stt.session_transcription import (
    SessionAwareTranscriptionManager,
    TranscriptUpdateType,
)


class OutageMidLongSessionAdapter(BaseTranscriptionAdapter):
    """Uses fake transcriber then raises ConnectionError at ``fail_at_call``."""

    def __init__(self, fail_at_call: int) -> None:
        self._fake = DeterministicFakeTranscriber()
        self._fail_at_call = fail_at_call
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "OutageMidLongSessionAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        self.calls += 1
        if self.calls >= self._fail_at_call:
            raise ConnectionError("synthetic mid-session outage")
        return self._fake.process_audio_chunk(chunk, context=context)

    def flush(self) -> List[TranscriptEvent]:
        return self._fake.flush()

    def reset(self) -> None:
        self._fake.reset()
        self.calls = 0


class TestWeek4LongSessions(unittest.IsolatedAsyncioTestCase):
    async def test_long_session_120_chunks_no_duplicates_or_losses(self) -> None:
        chunk_count = 120
        chunks = generate_synthetic_chunks(chunk_count=chunk_count, seed=101)
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        pipeline = AudioEventTranscriptionPipeline(manager, sink, reorder_window=8)
        sid = pipeline.create_session("long-sess-120", "corr-long-120")

        for chunk in chunks:
            await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-long-120", chunk))
        await pipeline.finalize_session(sid)
        # Repeated finalization must be idempotent.
        self.assertEqual(await pipeline.finalize_session(sid), [])

        finals = [e for e in sink.events if e.event_type == TranscriptUpdateType.FINALIZATION]
        expected_finals = chunk_count // 2
        self.assertEqual(len(finals), expected_finals)
        segment_ids = [e.segment_id for e in finals]
        self.assertEqual(len(segment_ids), len(set(segment_ids)))
        self.assertEqual(segment_ids, sorted(segment_ids))
        self.assertTrue(all(e.session_id == sid for e in sink.events))
        self.assertEqual(
            pipeline.get_transcript(sid),
            " ".join(e.text for e in finals if e.text),
        )

    async def test_long_session_with_missing_duplicate_and_out_of_order_chunks(self) -> None:
        chunks = generate_synthetic_chunks(chunk_count=24, seed=202)
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        pipeline = AudioEventTranscriptionPipeline(manager, sink, reorder_window=4)
        sid = pipeline.create_session("long-noisy", "corr-noisy")

        # Drop seq 5 and seq 13; reorder several pairs; duplicate seq 0 and seq 8.
        missing = {5, 13}
        stream = [c for c in chunks if c.sequence_id not in missing]
        # Swap a couple of neighboring chunks.
        stream[2], stream[3] = stream[3], stream[2]
        stream[10], stream[11] = stream[11], stream[10]
        # Insert duplicates.
        stream.insert(1, chunks[0])
        stream.insert(9, chunks[8])

        for chunk in stream:
            await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-noisy", chunk))
        await pipeline.finalize_session(sid)

        gaps = [e for e in sink.events if e.error is not None and e.error.code == "AUDIO_SEQUENCE_GAP"]
        gap_seqs = {g.sequence_id for g in gaps}
        self.assertEqual(gap_seqs, {5, 13})

        finals = [e for e in sink.events if e.event_type == TranscriptUpdateType.FINALIZATION]
        segment_ids = [e.segment_id for e in finals]
        self.assertEqual(len(segment_ids), len(set(segment_ids)))
        self.assertTrue(len(finals) > 0)

    async def test_empty_and_invalid_sequence_chunks_rejected(self) -> None:
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("bad-audio", "corr-bad")

        with self.assertRaises(STTInputError):
            await pipeline.ingest_audio_event(
                {
                    "session_id": sid,
                    "correlation_id": "corr-bad",
                    "chunk": {
                        "data": b"",
                        "format": {"sample_rate": 16000, "channels": 1, "sample_width": 2},
                        "sequence_id": 0,
                        "timestamp_ms": 0.0,
                    },
                }
            )
        with self.assertRaises(STTInputError):
            await pipeline.ingest_audio_event(
                {
                    "session_id": sid,
                    "correlation_id": "corr-bad",
                    "chunk": {
                        "data": b"\x00\x01" * 10,
                        "format": {"sample_rate": 16000, "channels": 1, "sample_width": 2},
                        "sequence_id": -3,
                        "timestamp_ms": 0.0,
                    },
                }
            )

        # Session remains usable after rejecting malformed inputs.
        valid_chunk = generate_synthetic_chunks(chunk_count=1)[0]
        updates = await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-bad", valid_chunk))
        self.assertEqual(len(updates), 1)

    async def test_long_session_midstream_outage_falls_back_without_losing_finals(self) -> None:
        chunks = generate_synthetic_chunks(chunk_count=30, seed=303)
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: OutageMidLongSessionAdapter(fail_at_call=11)
        )
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session("long-fallback", "corr-lfb")

        for chunk in chunks:
            await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-lfb", chunk))
        await pipeline.finalize_session(sid)

        finals = [e for e in sink.events if e.event_type == TranscriptUpdateType.FINALIZATION]
        segment_ids = [e.segment_id for e in finals]
        self.assertEqual(len(segment_ids), len(set(segment_ids)))
        self.assertEqual(len(finals), 15)
        self.assertTrue(any(e.metadata.get("provider_fallback") == "deterministic_mock" for e in finals))
        self.assertTrue(len(pipeline.get_transcript(sid)) > 0)

    def test_interrupted_long_session_via_direct_manager_empty_bytes(self) -> None:
        chunks = generate_synthetic_chunks(chunk_count=10, seed=404)
        manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        sid = manager.create_session("mgr-long")

        for chunk in chunks[:4]:
            manager.process_chunk(sid, chunk)
        err_updates = manager.process_chunk(sid, b"")
        self.assertEqual(err_updates[0].event_type, TranscriptUpdateType.ERROR)
        for chunk in chunks[4:]:
            manager.process_chunk(sid, chunk)
        manager.finalize_session(sid)
        self.assertEqual(manager.finalize_session(sid), [])
        self.assertTrue(len(manager.get_transcript(sid)) > 0)


if __name__ == "__main__":
    unittest.main()
