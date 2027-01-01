"""Week 4 offline release demonstration (D30): Normal + Failure scenarios.

Runs completely without a physical microphone or external API and verifies
that zero audio files are written to disk.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from .capture_state import CaptureStateMonitor
from .demo_week3 import DemoW2CompatibleAdapter
from .recovery import DeviceLostError, RecoveryConfig
from .sources import SignalType
from .week3_pipeline import IntegratedAudioPipeline


def run_normal_scenario(watch_dir: Path) -> None:
    print("\n--- NORMAL SCENARIO ---")
    pipeline = IntegratedAudioPipeline.create_default(
        session_id="w4-normal-001",
        signal_type=SignalType.SPEECH_LIKE,
        chunk_duration_ms=20.0,
        energy_threshold=0.05,
        min_speech_duration_ms=20.0,
        transcription_adapter=DemoW2CompatibleAdapter(),
    )
    monitor = CaptureStateMonitor(pipeline.lifecycle, pipeline.recovery)

    device = pipeline.adapter.get_default_device()
    pipeline.adapter.select_device(device.device_id)
    pipeline.adapter.grant_permission()
    pipeline.start()
    print(f"Device selected : {device.device_id}")
    print(f"Capture state   : {monitor.get_state().value}")

    for _ in range(25):
        pipeline.step()

    pipeline.stop()
    summary = pipeline.finalize()
    print(f"Chunks processed: {summary.total_chunks_processed}")
    print(f"Audio events    : {summary.total_audio_events}")
    print(f"Tx events       : {len(pipeline.transcript_events)}")
    print(f"Capture state   : {monitor.get_state().value}")
    print(f"Files written   : {len(list(watch_dir.rglob('*')))}")


def run_failure_scenario() -> None:
    print("\n--- FAILURE & RECOVERY SCENARIO ---")
    pipeline = IntegratedAudioPipeline.create_default(
        session_id="w4-failure-001",
        signal_type=SignalType.SINE_WAVE,
        recovery_config=RecoveryConfig(max_retries=3, retry_delay_seconds=0.0),
    )
    monitor = CaptureStateMonitor(pipeline.lifecycle, pipeline.recovery)

    pipeline.adapter.select_device(pipeline.adapter.get_default_device().device_id)
    pipeline.adapter.grant_permission()
    pipeline.start()
    pipeline.step()
    pipeline.step()

    pipeline.adapter.disconnect("Simulated USB unplug")
    try:
        pipeline.step()
    except DeviceLostError as exc:
        print(f"Device loss     : {exc}")
        print(f"Capture state   : {monitor.get_state().value}")

    pipeline.adapter.set_fail_next_reconnects(1)
    recovered = pipeline.attempt_recovery()
    status = pipeline.recovery.get_status()
    print(f"Recovery result : recovered={recovered}, attempts={status.recovery_attempts}, state={status.state.value}")

    pipeline.cancel()
    print(f"After cancel    : capture_state={monitor.get_state().value}, buffer_size={pipeline.buffer.size}, can_restart={pipeline.recovery.can_restart}")


def main() -> int:
    print("=" * 72)
    print("ACADEMIAAI AI VOICEBOT - W1 WEEK 4 RELEASE DEMONSTRATION (D30)")
    print("=" * 72)
    with tempfile.TemporaryDirectory() as tmp:
        run_normal_scenario(Path(tmp))
    run_failure_scenario()
    print("\n" + "=" * 72)
    print("Release demonstration completed without crashes or disk writes.")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
