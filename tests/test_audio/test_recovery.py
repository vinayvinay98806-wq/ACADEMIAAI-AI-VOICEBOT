"""Unit tests for device-loss detection, recovery, and cancellation (D17–D18)."""

import unittest

from academiaai.audio.buffer import BoundedAudioBuffer
from academiaai.audio.recovery import (
    DeviceLostError,
    DeviceRecoveryManager,
    MockRecoverableDeviceAdapter,
    RecoveryConfig,
    RecoveryState,
    SessionCancelledError,
)
from academiaai.audio.schemas import AudioChunk, AudioFormat
from academiaai.audio.sources import SignalType
from academiaai.audio.week3_pipeline import IntegratedAudioPipeline


class TestDeviceRecovery(unittest.TestCase):
    """Test device loss, bounded retry recovery, cancellation, and cleanup."""

    def _make_chunk(self, seq: int = 0) -> AudioChunk:
        fmt = AudioFormat(sample_rate=16000, channels=1, sample_width=2)
        return AudioChunk(data=b"\x10\x00" * 320, format=fmt, sequence_id=seq, timestamp_ms=seq * 20.0)

    def test_device_loss_and_successful_reconnect(self) -> None:
        adapter = MockRecoverableDeviceAdapter()
        adapter.select_device(adapter.get_default_device().device_id)
        adapter.grant_permission()
        adapter.open_stream()

        buffer = BoundedAudioBuffer(max_capacity=10)
        buffer.push(self._make_chunk(0))
        buffer.push(self._make_chunk(1))

        adapter.disconnect("USB unplug")
        with self.assertRaises(DeviceLostError):
            adapter.validate_capture_allowed()

        manager = DeviceRecoveryManager(
            config=RecoveryConfig(max_retries=3, retry_delay_seconds=0.0),
            sleep_func=lambda _: None,
        )
        manager.detect_device_loss(error=DeviceLostError("USB unplug"), buffer=buffer, on_release=adapter.release)
        self.assertEqual(manager.state, RecoveryState.DEVICE_LOST)
        self.assertEqual(buffer.size, 0)

        adapter.set_fail_next_reconnects(2)
        recovered = manager.recover(reconnect_fn=adapter.reconnect, buffer=buffer, on_release=adapter.release)
        status = manager.get_status()

        self.assertTrue(recovered)
        self.assertEqual(status.state, RecoveryState.RECOVERED)
        self.assertEqual(status.recovery_attempts, 3)
        self.assertEqual(status.successful_recoveries, 1)
        self.assertEqual(status.failed_recoveries, 0)
        self.assertTrue(adapter.is_connected)
        self.assertEqual(adapter.active_stream_count, 1)

    def test_failed_reconnect_and_retry_exhaustion(self) -> None:
        adapter = MockRecoverableDeviceAdapter(fail_next_reconnects=10)
        adapter.select_device(adapter.get_default_device().device_id)
        adapter.grant_permission()
        adapter.disconnect("Hardware error")

        sleeps = []
        manager = DeviceRecoveryManager(
            config=RecoveryConfig(max_retries=2, retry_delay_seconds=0.1),
            sleep_func=sleeps.append,
        )
        recovered = manager.recover(reconnect_fn=adapter.reconnect, on_release=adapter.release)
        status = manager.get_status()

        self.assertFalse(recovered)
        self.assertEqual(status.state, RecoveryState.FAILED)
        self.assertEqual(status.recovery_attempts, 2)
        self.assertEqual(status.failed_recoveries, 1)
        self.assertEqual(len(sleeps), 1)
        self.assertIsNotNone(status.last_error)

    def test_cancellation_during_recovery_never_restarts(self) -> None:
        buffer = BoundedAudioBuffer(max_capacity=10)
        buffer.push(self._make_chunk(0))
        released = {"count": 0}

        def on_release() -> None:
            released["count"] += 1

        manager = DeviceRecoveryManager(
            config=RecoveryConfig(max_retries=5, retry_delay_seconds=0.05),
            sleep_func=lambda _: None,
        )

        attempts = {"count": 0}

        def cancel_on_second_attempt() -> bool:
            attempts["count"] += 1
            if attempts["count"] == 2:
                manager.cancel(buffer=buffer, on_release=on_release)
            return False

        recovered = manager.recover(
            reconnect_fn=cancel_on_second_attempt,
            buffer=buffer,
            on_release=on_release,
        )
        self.assertFalse(recovered)
        self.assertEqual(manager.state, RecoveryState.CANCELLED)
        self.assertFalse(manager.can_restart)
        self.assertEqual(buffer.size, 0)
        self.assertGreaterEqual(released["count"], 1)

        # Calling recover() again must NOT restart or call reconnect_fn
        calls_after_cancel = {"n": 0}
        self.assertFalse(
            manager.recover(
                reconnect_fn=lambda: (calls_after_cancel.__setitem__("n", 1) or True)
            )
        )
        self.assertEqual(calls_after_cancel["n"], 0)

    def test_pipeline_cancellation_stops_capture_and_blocks_restart(self) -> None:
        pipeline = IntegratedAudioPipeline.create_default(signal_type=SignalType.SINE_WAVE)
        pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
        pipeline.adapter.grant_permission()
        pipeline.start()

        pipeline.step()
        pipeline.step()
        self.assertEqual(pipeline.buffer.size, 2)

        pipeline.cancel()
        self.assertEqual(pipeline.buffer.size, 0)
        self.assertEqual(pipeline.recovery.state, RecoveryState.CANCELLED)
        self.assertEqual(pipeline.adapter.active_stream_count, 0)

        with self.assertRaises(SessionCancelledError):
            pipeline.step()
        with self.assertRaises(SessionCancelledError):
            pipeline.start()


if __name__ == "__main__":
    unittest.main()
