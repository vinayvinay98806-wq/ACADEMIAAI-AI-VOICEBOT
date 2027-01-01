"""No-disk-write privacy verification tests for Worker 1 (D22–D24)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from academiaai.audio.profiling import run_profile
from academiaai.audio.recovery import DeviceLostError, RecoveryConfig
from academiaai.audio.sources import SignalType
from academiaai.audio.week3_pipeline import IntegratedAudioPipeline


class TestNoDiskWritePrivacy(unittest.TestCase):
    """Actively verify default audio operations persist nothing to disk."""

    def test_capture_recovery_cancel_and_profile_do_not_write_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                pipeline = IntegratedAudioPipeline.create_default(
                    signal_type=SignalType.SPEECH_LIKE,
                    recovery_config=RecoveryConfig(max_retries=2, retry_delay_seconds=0.0),
                )
                pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
                pipeline.adapter.grant_permission()
                pipeline.start()
                for _ in range(30):
                    pipeline.step()

                # Simulate disconnect & recovery
                pipeline.adapter.disconnect("privacy-test disconnect")
                with self.assertRaises(DeviceLostError):
                    pipeline.step()
                pipeline.attempt_recovery()
                pipeline.cancel()
                pipeline.finalize()

                # Run profiler
                run_profile(chunks=50, buffer_capacity=16)

                created_files = list(Path(tmp).rglob("*"))
                self.assertEqual(created_files, [], f"Unexpected files written: {created_files}")
            finally:
                os.chdir(cwd)

    def test_builtin_open_not_called_during_capture(self) -> None:
        pipeline = IntegratedAudioPipeline.create_default(signal_type=SignalType.SINE_WAVE)
        pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
        pipeline.adapter.grant_permission()
        pipeline.start()

        with mock.patch("builtins.open", side_effect=AssertionError("Disk write attempted!")) as mocked_open:
            for _ in range(20):
                pipeline.step()
            pipeline.stop()
            pipeline.finalize()
            mocked_open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
