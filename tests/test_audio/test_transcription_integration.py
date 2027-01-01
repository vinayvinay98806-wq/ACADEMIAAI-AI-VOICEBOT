"""Integration tests for W1-to-W2 transcription bridge (D19–D20)."""

import unittest
from typing import Any, Dict, List, Optional

from academiaai.audio.events import (
    AudioDataEvent,
    AudioEventEmitter,
    SpeechEndEvent,
    SpeechStartEvent,
)
from academiaai.audio.schemas import AudioChunk, AudioFormat
from academiaai.audio.sources import FakeMicrophoneSource, SignalType
from academiaai.audio.transcription_bridge import (
    TranscriptionBridgeError,
    W2TranscriptionAdapterProtocol,
    W2TranscriptionBridge,
)
from academiaai.audio.vad import ThresholdVAD


class RecordingW2Adapter:
    """Test double matching W2's `BaseTranscriptionAdapter` interface."""

    def __init__(self, fail_on_call: Optional[int] = None, fail_on_flush: bool = False) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.flush_count = 0
        self.reset_count = 0
        self.pending_text: Optional[str] = None
        self.fail_on_call = fail_on_call
        self.fail_on_flush = fail_on_flush

    @property
    def provider_name(self) -> str:
        return "RecordingW2Adapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        call_index = len(self.calls)
        ctx = dict(context or {})
        self.calls.append({"bytes": len(chunk), "context": ctx})
        if self.fail_on_call is not None and call_index == self.fail_on_call:
            raise RuntimeError("Simulated W2 adapter failure")

        text = f"chunk-{ctx.get('sequence_number')}"
        self.pending_text = text
        return [
            {
                "event_type": "interim",
                "session_id": ctx.get("session_id"),
                "correlation_id": ctx.get("correlation_id"),
                "sequence_number": ctx.get("sequence_number"),
                "text": text,
            }
        ]

    def flush(self) -> List[Dict[str, Any]]:
        self.flush_count += 1
        if self.fail_on_flush:
            raise RuntimeError("Simulated W2 flush failure")
        if self.pending_text is None:
            return []
        text = self.pending_text
        self.pending_text = None
        return [{"event_type": "final", "text": text}]

    def reset(self) -> None:
        self.reset_count += 1
        self.pending_text = None


class TestW2TranscriptionBridge(unittest.TestCase):
    """Verify W1-to-W2 handoff, IDs, ordering, gaps, silence, isolation, and errors."""

    def setUp(self) -> None:
        self.fmt = AudioFormat(sample_rate=16000, channels=1, sample_width=2)
        self.adapter = RecordingW2Adapter()
        self.bridge = W2TranscriptionBridge(adapter=self.adapter)

    def _make_data_event(
        self,
        session_id: str,
        correlation_id: str,
        chunk_seq: int,
        event_seq: int,
        is_speech: bool = True,
        amplitude_byte: bytes = b"\x20\x00",
    ) -> AudioDataEvent:
        chunk = AudioChunk(
            data=amplitude_byte * 320,
            format=self.fmt,
            sequence_id=chunk_seq,
            timestamp_ms=chunk_seq * 20.0,
        )
        return AudioDataEvent(
            session_id=session_id,
            correlation_id=correlation_id,
            event_id=f"evt-{event_seq}",
            sequence_number=event_seq,
            timestamp=chunk_seq * 0.02,
            chunk=chunk,
            is_speech=is_speech,
            energy=0.2 if is_speech else 0.0,
        )

    def test_protocol_conformance(self) -> None:
        self.assertIsInstance(self.adapter, W2TranscriptionAdapterProtocol)

    def test_end_to_end_handoff_preserves_ids_and_flushes_on_speech_end(self) -> None:
        source = FakeMicrophoneSource(signal_type=SignalType.SPEECH_LIKE, chunk_duration_ms=20.0, total_chunks=25)
        vad = ThresholdVAD(energy_threshold=0.05, min_speech_duration_ms=20.0)
        emitter = AudioEventEmitter(session_id="sess-e2e")

        w1_events = []
        for chunk in source:
            w1_events.extend(emitter.process_vad_result(vad.process_chunk(chunk)))
        w1_events.extend(emitter.flush())

        tx_events = self.bridge.handle_events(w1_events)
        stats = self.bridge.get_stats()

        self.assertGreater(stats.chunks_forwarded, 0)
        self.assertEqual(stats.flushes_performed, 1)
        self.assertEqual(stats.adapter_errors, 0)
        self.assertTrue(any(ev["event_type"] == "final" for ev in tx_events))

        for call in self.adapter.calls:
            self.assertEqual(call["context"]["session_id"], "sess-e2e")
            self.assertTrue(call["context"]["correlation_id"])

    def test_sequence_gaps_duplicates_and_late_chunks(self) -> None:
        e0 = self._make_data_event("s1", "u1", chunk_seq=0, event_seq=0)
        e0_dup = self._make_data_event("s1", "u1", chunk_seq=0, event_seq=1)
        e3_gap = self._make_data_event("s1", "u1", chunk_seq=3, event_seq=2)
        e2_late = self._make_data_event("s1", "u1", chunk_seq=2, event_seq=3)

        self.bridge.handle_events([e0, e0_dup, e3_gap, e2_late])
        stats = self.bridge.get_stats()

        self.assertEqual(stats.chunks_forwarded, 2)
        self.assertEqual(stats.duplicate_chunks_skipped, 1)
        self.assertEqual(stats.late_chunks_skipped, 1)
        self.assertEqual(stats.sequence_gaps, 1)
        self.assertEqual(stats.gap_records[0].expected_sequence_id, 1)
        self.assertEqual(stats.gap_records[0].received_sequence_id, 3)
        self.assertEqual(stats.gap_records[0].missing_count, 2)

    def test_silence_and_false_triggers_skipped(self) -> None:
        silence = self._make_data_event("s1", "u1", chunk_seq=0, event_seq=0, is_speech=False, amplitude_byte=b"\x00\x00")
        tx = self.bridge.handle_event(silence)
        self.assertEqual(tx, [])
        self.assertEqual(self.bridge.get_stats().silence_chunks_skipped, 1)
        self.assertEqual(len(self.adapter.calls), 0)

    def test_session_isolation_and_reset(self) -> None:
        self.bridge.handle_event(self._make_data_event("session-A", "u1", chunk_seq=0, event_seq=0))
        with self.assertRaises(TranscriptionBridgeError):
            self.bridge.handle_event(self._make_data_event("session-B", "u1", chunk_seq=1, event_seq=1))

        self.bridge.reset_session()
        self.assertEqual(self.adapter.reset_count, 1)
        tx = self.bridge.handle_event(self._make_data_event("session-B", "u2", chunk_seq=0, event_seq=0))
        self.assertEqual(len(tx), 1)
        self.assertEqual(self.bridge.session_id, "session-B")

    def test_adapter_failure_contained_safely(self) -> None:
        failing = RecordingW2Adapter(fail_on_call=0, fail_on_flush=True)
        bridge = W2TranscriptionBridge(adapter=failing, raise_on_adapter_error=False)

        tx = bridge.handle_event(self._make_data_event("s1", "u1", chunk_seq=0, event_seq=0))
        end = SpeechEndEvent(
            session_id="s1",
            correlation_id="u1",
            event_id="evt-end",
            sequence_number=1,
            timestamp=0.02,
            duration_ms=20.0,
            chunk_count=1,
        )
        flush_tx = bridge.handle_event(end)
        stats = bridge.get_stats()

        self.assertEqual(tx, [])
        self.assertEqual(flush_tx, [])
        self.assertEqual(stats.adapter_errors, 2)
        self.assertEqual(stats.error_records[0].operation, "process_audio_chunk")
        self.assertEqual(stats.error_records[1].operation, "flush")

    def test_inter_utterance_silence_does_not_report_false_gap(self) -> None:
        source = FakeMicrophoneSource(signal_type=SignalType.SPEECH_LIKE, chunk_duration_ms=20.0, total_chunks=50)
        vad = ThresholdVAD(energy_threshold=0.05, min_speech_duration_ms=20.0)
        emitter = AudioEventEmitter(session_id="sess-two-utt")

        w1_events = []
        for chunk in source:
            w1_events.extend(emitter.process_vad_result(vad.process_chunk(chunk)))
        w1_events.extend(emitter.flush())

        self.bridge.handle_events(w1_events)
        stats = self.bridge.get_stats()
        self.assertEqual(stats.sequence_gaps, 0)
        self.assertEqual(stats.flushes_performed, 2)


if __name__ == "__main__":
    unittest.main()
