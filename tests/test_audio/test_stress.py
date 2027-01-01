"""Long-session and device-failure stress tests for Worker 1 (D25–D27)."""

import tracemalloc
import unittest

from academiaai.audio.buffer import BackpressurePolicy
from academiaai.audio.devices import DeviceNotSelectedError
from academiaai.audio.events import AudioDataEvent, SpeechEndEvent, SpeechStartEvent
from academiaai.audio.recovery import DeviceLostError, RecoveryConfig, RecoveryState
from academiaai.audio.sources import SignalType
from academiaai.audio.week3_pipeline import IntegratedAudioPipeline
from tests.test_audio.fixtures import gapped_speech_chunks, silence_chunks, transient_noise_chunks


class TestLongSessionStress(unittest.TestCase):
    """Verify bounded memory, monotonic sequences, and clean termination under load."""

    def test_extended_session_bounded_memory_drop_newest_and_oldest(self) -> None:
        for policy in (BackpressurePolicy.DROP_NEWEST, BackpressurePolicy.DROP_OLDEST):
            with self.subTest(policy=policy):
                tracemalloc.start()
                pipeline = IntegratedAudioPipeline.create_default(
                    session_id=f"stress-{policy.value}",
                    signal_type=SignalType.SPEECH_LIKE,
                    chunk_duration_ms=20.0,
                    buffer_capacity=16,
                    energy_threshold=0.05,
                    min_speech_duration_ms=20.0,
                    backpressure_policy=policy,
                )
                pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
                pipeline.adapter.grant_permission()
                pipeline.start()

                for _ in range(1000):
                    res = pipeline.step()
                    self.assertIsNotNone(res)
                    self.assertLessEqual(pipeline.buffer.size, 16)

                pipeline.stop()
                summary = pipeline.finalize()
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()

                self.assertEqual(summary.total_chunks_processed, 1000)
                self.assertEqual(summary.buffer_stats.capacity, 16)
                self.assertLessEqual(summary.buffer_stats.current_size, 16)
                self.assertGreater(summary.buffer_stats.overflow_count, 0)
                self.assertLess(peak / (1024 * 1024), 32.0)

                events = pipeline.audio_events
                self.assertEqual([e.sequence_number for e in events], list(range(len(events))))
                data_seqs = [e.chunk.sequence_id for e in events if isinstance(e, AudioDataEvent)]
                self.assertEqual(len(data_seqs), len(set(data_seqs)))
                self.assertTrue(any(isinstance(e, SpeechStartEvent) for e in events))
                self.assertTrue(any(isinstance(e, SpeechEndEvent) for e in events))


class TestDeviceFailureStress(unittest.TestCase):
    """Verify repeated disconnects, permanent failure, startup errors, and cleanup."""

    def test_no_device_at_startup_fails_cleanly(self) -> None:
        pipeline = IntegratedAudioPipeline.create_default()
        with self.assertRaises(DeviceNotSelectedError):
            pipeline.start()

    def test_repeated_disconnects_and_recoveries(self) -> None:
        pipeline = IntegratedAudioPipeline.create_default(
            session_id="stress-reconnect",
            signal_type=SignalType.SINE_WAVE,
            buffer_capacity=10,
            recovery_config=RecoveryConfig(max_retries=3, retry_delay_seconds=0.0),
        )
        pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
        pipeline.adapter.grant_permission()
        pipeline.start()

        for cycle in range(5):
            pipeline.step()
            pipeline.adapter.disconnect(f"disconnect-{cycle}")
            with self.assertRaises(DeviceLostError):
                pipeline.step()
            self.assertEqual(pipeline.buffer.size, 0)

            pipeline.adapter.set_fail_next_reconnects(cycle % 2)
            ok = pipeline.attempt_recovery()
            self.assertTrue(ok)
            self.assertEqual(pipeline.adapter.active_stream_count, 1)

        status = pipeline.recovery.get_status()
        self.assertEqual(status.loss_count, 5)
        self.assertEqual(status.successful_recoveries, 5)
        self.assertEqual(status.failed_recoveries, 0)
        pipeline.cancel()
        self.assertEqual(pipeline.recovery.state, RecoveryState.CANCELLED)
        self.assertEqual(pipeline.buffer.size, 0)

    def test_permanent_reconnect_failure_exhausts_cleanly(self) -> None:
        pipeline = IntegratedAudioPipeline.create_default(
            recovery_config=RecoveryConfig(max_retries=3, retry_delay_seconds=0.0),
        )
        pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
        pipeline.adapter.grant_permission()
        pipeline.start()
        pipeline.adapter.disconnect("permanent failure")
        pipeline.adapter.set_fail_next_reconnects(99)

        with self.assertRaises(DeviceLostError):
            pipeline.step()
        self.assertFalse(pipeline.attempt_recovery())
        status = pipeline.recovery.get_status()
        self.assertEqual(status.state, RecoveryState.FAILED)
        self.assertEqual(status.recovery_attempts, 3)
        self.assertEqual(status.failed_recoveries, 1)
        self.assertEqual(pipeline.buffer.size, 0)

    def test_regression_fixtures_usable(self) -> None:
        self.assertEqual(len(silence_chunks(4)), 4)
        self.assertEqual(len(transient_noise_chunks(5)), 5)
        self.assertEqual(len(gapped_speech_chunks((2, 3))), 8)


if __name__ == "__main__":
    unittest.main()
