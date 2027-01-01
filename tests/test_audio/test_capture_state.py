"""Unit tests for UI CaptureState indicator (D22–D24)."""

import unittest

from academiaai.audio.capture_state import CaptureState, CaptureStateMonitor
from academiaai.audio.recovery import DeviceLostError, RecoveryConfig
from academiaai.audio.sources import SignalType
from academiaai.audio.week3_pipeline import IntegratedAudioPipeline


class TestCaptureStateMonitor(unittest.TestCase):
    """Verify deterministic UI capture states reflect lifecycle and recovery."""

    def test_full_lifecycle_transitions_and_listener(self) -> None:
        pipeline = IntegratedAudioPipeline.create_default(
            signal_type=SignalType.SINE_WAVE,
            recovery_config=RecoveryConfig(max_retries=2, retry_delay_seconds=0.0),
        )
        monitor = CaptureStateMonitor(pipeline.lifecycle, pipeline.recovery)
        transitions = []
        monitor.add_listener(lambda old, new: transitions.append((old, new)))

        self.assertEqual(monitor.get_state(), CaptureState.STOPPED)

        pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
        pipeline.adapter.grant_permission()
        pipeline.start()
        self.assertEqual(monitor.notify(), CaptureState.RECORDING)

        pipeline.pause()
        self.assertEqual(monitor.notify(), CaptureState.PAUSED)

        pipeline.resume()
        self.assertEqual(monitor.notify(), CaptureState.RECORDING)

        # Device loss must not falsely report RECORDING
        pipeline.adapter.disconnect("Simulated unplug")
        with self.assertRaises(DeviceLostError):
            pipeline.step()
        self.assertEqual(monitor.notify(), CaptureState.PAUSED)

        # Cancellation must immediately expose STOPPED
        pipeline.cancel()
        self.assertEqual(monitor.notify(), CaptureState.STOPPED)

        self.assertEqual(
            transitions,
            [
                (CaptureState.STOPPED, CaptureState.RECORDING),
                (CaptureState.RECORDING, CaptureState.PAUSED),
                (CaptureState.PAUSED, CaptureState.RECORDING),
                (CaptureState.RECORDING, CaptureState.PAUSED),
                (CaptureState.PAUSED, CaptureState.STOPPED),
            ],
        )

    def test_stop_transitions_to_stopped(self) -> None:
        pipeline = IntegratedAudioPipeline.create_default(signal_type=SignalType.SILENCE)
        monitor = CaptureStateMonitor(pipeline.lifecycle, pipeline.recovery)
        pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
        pipeline.adapter.grant_permission()
        pipeline.start()
        self.assertEqual(monitor.get_state(), CaptureState.RECORDING)
        pipeline.stop()
        self.assertEqual(monitor.get_state(), CaptureState.STOPPED)


if __name__ == "__main__":
    unittest.main()
