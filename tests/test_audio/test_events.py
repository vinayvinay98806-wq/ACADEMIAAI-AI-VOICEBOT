"""Unit tests for normalized W1 audio events and emitter (D15–D16)."""

import unittest

from academiaai.audio.events import (
    AudioDataEvent,
    AudioEventEmitter,
    AudioEventError,
    AudioEventType,
    SpeechEndEvent,
    SpeechStartEvent,
)
from academiaai.audio.schemas import AudioChunk, AudioFormat
from academiaai.audio.sources import FakeMicrophoneSource, SignalType
from academiaai.audio.vad import ThresholdVAD, VADResult


def _make_id_factory():
    counter = {"n": 0}

    def factory(prefix: str) -> str:
        counter["n"] += 1
        return f"{prefix}-{counter['n']:04d}"

    return factory


class TestAudioEventSchemas(unittest.TestCase):
    """Validate required fields and invariants on normalized event models."""

    def setUp(self) -> None:
        self.fmt = AudioFormat(sample_rate=16000, channels=1, sample_width=2)
        self.chunk = AudioChunk(data=b"\x01\x00" * 320, format=self.fmt, sequence_id=0, timestamp_ms=0.0)

    def test_required_fields_present(self) -> None:
        start = SpeechStartEvent(
            session_id="s-1",
            correlation_id="c-1",
            event_id="e-1",
            sequence_number=0,
            timestamp=0.0,
            energy=0.35,
            threshold=0.05,
        )
        data = AudioDataEvent(
            session_id="s-1",
            correlation_id="c-1",
            event_id="e-2",
            sequence_number=1,
            timestamp=0.02,
            chunk=self.chunk,
            is_speech=True,
            energy=0.35,
        )
        end = SpeechEndEvent(
            session_id="s-1",
            correlation_id="c-1",
            event_id="e-3",
            sequence_number=2,
            timestamp=0.04,
            duration_ms=20.0,
            chunk_count=1,
        )

        self.assertEqual(start.event_type, AudioEventType.SPEECH_START)
        self.assertEqual(data.event_type, AudioEventType.AUDIO_DATA)
        self.assertEqual(end.event_type, AudioEventType.SPEECH_END)

        w2_payload = data.to_w2_payload()
        self.assertEqual(w2_payload["session_id"], "s-1")
        self.assertEqual(w2_payload["correlation_id"], "c-1")
        self.assertIs(w2_payload["chunk"], self.chunk)

    def test_invalid_identifiers_rejected(self) -> None:
        with self.assertRaises(AudioEventError):
            SpeechStartEvent(
                session_id="",
                correlation_id="c-1",
                event_id="e-1",
                sequence_number=0,
                timestamp=0.0,
            )
        with self.assertRaises(AudioEventError):
            AudioDataEvent(
                session_id="s-1",
                correlation_id="   ",
                event_id="e-1",
                sequence_number=0,
                timestamp=0.0,
                chunk=self.chunk,
            )
        with self.assertRaises(AudioEventError):
            SpeechEndEvent(
                session_id="s-1",
                correlation_id="c-1",
                event_id="e-1",
                sequence_number=-1,
                timestamp=0.0,
            )
        with self.assertRaises(AudioEventError):
            AudioDataEvent(
                session_id="s-1",
                correlation_id="c-1",
                event_id="e-1",
                sequence_number=0,
                timestamp=0.0,
                chunk="not-a-chunk",  # type: ignore[arg-type]
            )


class TestAudioEventEmitter(unittest.TestCase):
    """Validate deterministic ordering, correlation IDs, and deduplication."""

    def test_speech_start_before_audio_before_speech_end(self) -> None:
        source = FakeMicrophoneSource(signal_type=SignalType.SPEECH_LIKE, chunk_duration_ms=20.0, total_chunks=25)
        vad = ThresholdVAD(energy_threshold=0.05, min_speech_duration_ms=20.0)
        emitter = AudioEventEmitter(session_id="sess-01", id_factory=_make_id_factory())

        events = []
        for chunk in source:
            events.extend(emitter.process_vad_result(vad.process_chunk(chunk)))
        events.extend(emitter.flush())

        self.assertIsInstance(events[0], SpeechStartEvent)
        self.assertIsInstance(events[-1], SpeechEndEvent)
        middle = events[1:-1]
        self.assertTrue(middle)
        self.assertTrue(all(isinstance(ev, AudioDataEvent) for ev in middle))

        # Strictly monotonic sequence numbers & preserved IDs
        self.assertEqual([ev.sequence_number for ev in events], list(range(len(events))))
        self.assertTrue(all(ev.session_id == "sess-01" for ev in events))
        corr_ids = {ev.correlation_id for ev in events}
        self.assertEqual(len(corr_ids), 1)

    def test_multiple_utterances_get_new_correlation_ids(self) -> None:
        # Two 500ms speech-like cycles = 50 chunks of 20ms
        source = FakeMicrophoneSource(signal_type=SignalType.SPEECH_LIKE, chunk_duration_ms=20.0, total_chunks=50)
        vad = ThresholdVAD(energy_threshold=0.05, min_speech_duration_ms=20.0)
        emitter = AudioEventEmitter(session_id="sess-multi", id_factory=_make_id_factory())

        events = []
        for chunk in source:
            events.extend(emitter.process_vad_result(vad.process_chunk(chunk)))
        events.extend(emitter.flush())

        starts = [ev for ev in events if isinstance(ev, SpeechStartEvent)]
        ends = [ev for ev in events if isinstance(ev, SpeechEndEvent)]
        self.assertEqual(len(starts), 2)
        self.assertEqual(len(ends), 2)
        self.assertNotEqual(starts[0].correlation_id, starts[1].correlation_id)
        self.assertEqual(starts[0].correlation_id, ends[0].correlation_id)
        self.assertEqual(starts[1].correlation_id, ends[1].correlation_id)

    def test_duplicate_chunk_and_duplicate_end_prevented(self) -> None:
        fmt = AudioFormat(sample_rate=16000, channels=1, sample_width=2)
        chunk = AudioChunk(data=b"\x00\x40" * 320, format=fmt, sequence_id=0, timestamp_ms=0.0)
        vad = ThresholdVAD(energy_threshold=0.05, min_speech_duration_ms=0.0)
        emitter = AudioEventEmitter(session_id="sess-dedup", id_factory=_make_id_factory())

        res = vad.process_chunk(chunk)
        first = emitter.process_vad_result(res)
        second = emitter.process_vad_result(res)

        self.assertEqual(len(first), 2)  # SpeechStartEvent + AudioDataEvent
        self.assertEqual(second, [])
        self.assertEqual(emitter.duplicate_suppressed_count, 1)

        flush_1 = emitter.flush()
        flush_2 = emitter.flush()
        self.assertEqual(len(flush_1), 1)
        self.assertEqual(flush_2, [])

    def test_silence_emits_no_speech_boundaries(self) -> None:
        source = FakeMicrophoneSource(signal_type=SignalType.SILENCE, chunk_duration_ms=20.0, total_chunks=10)
        vad = ThresholdVAD(energy_threshold=0.05, min_speech_duration_ms=20.0)
        emitter = AudioEventEmitter(session_id="sess-silence", id_factory=_make_id_factory())

        events = []
        for chunk in source:
            events.extend(emitter.process_vad_result(vad.process_chunk(chunk)))
        events.extend(emitter.flush())

        self.assertEqual(events, [])

    def test_invalid_vad_result_rejected(self) -> None:
        emitter = AudioEventEmitter(session_id="sess-err")
        with self.assertRaises(AudioEventError):
            emitter.process_vad_result("invalid")  # type: ignore[arg-type]

    def test_emit_non_speech_mode(self) -> None:
        fmt = AudioFormat(sample_rate=16000, channels=1, sample_width=2)
        chunk = AudioChunk(data=b"\x00\x00" * 320, format=fmt, sequence_id=0, timestamp_ms=0.0)
        res = VADResult(
            is_speech=False,
            raw_is_speech=False,
            energy=0.0,
            threshold=0.05,
            timestamp_ms=0.0,
            duration_ms=20.0,
            chunk=chunk,
        )
        emitter = AudioEventEmitter(session_id="sess-raw", emit_non_speech=True, id_factory=_make_id_factory())
        events = emitter.process_vad_result(res)
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], AudioDataEvent)
        self.assertFalse(events[0].is_speech)


if __name__ == "__main__":
    unittest.main()
