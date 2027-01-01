"""Week 3 mock demonstration for Worker 1 (Audio Input, VAD, Events, Recovery & W2 Bridge).

Demonstrates all 10 required Week 3 integration steps without a physical microphone
or external API:
1. Mock device initialization & permission grant.
2. Session creation.
3. Speech start event emission.
4. Normalized audio chunk processing.
5. Speech end event emission.
6. W2 transcription handoff (conforming to `BaseTranscriptionAdapter`).
7. Transcript event output.
8. Simulated device loss.
9. Successful reconnection.
10. Cancellation and buffer cleanup.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional

from .events import AudioDataEvent, SpeechEndEvent, SpeechStartEvent
from .recovery import DeviceLostError, RecoveryConfig
from .sources import SignalType
from .week3_pipeline import IntegratedAudioPipeline


class DemoW2CompatibleAdapter:
    """Minimal offline adapter conforming to W2's `BaseTranscriptionAdapter` contract.

    Used strictly for demonstration when `w2_stt` (which requires pydantic v2)
    is not installed in the standalone W1 environment.
    """

    def __init__(self) -> None:
        self._pending: Optional[Dict[str, Any]] = None
        self._counter = 0

    @property
    def provider_name(self) -> str:
        return "DemoW2CompatibleAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        ctx = context or {}
        self._counter += 1
        digest = hashlib.sha256(chunk).hexdigest()[:8]
        event_type = "final" if self._counter % 2 == 0 else "interim"
        payload = {
            "event_type": event_type,
            "session_id": ctx.get("session_id"),
            "correlation_id": ctx.get("correlation_id"),
            "sequence_number": ctx.get("sequence_number"),
            "text": f"demo-token-{digest}",
        }
        self._pending = None if event_type == "final" else payload
        return [payload]

    def flush(self) -> List[Dict[str, Any]]:
        if self._pending is None:
            return []
        final_payload = dict(self._pending, event_type="final")
        self._pending = None
        return [final_payload]

    def reset(self) -> None:
        self._pending = None
        self._counter = 0


def run_week3_demo() -> int:
    """Execute the deterministic Week 3 end-to-end demonstration."""
    print("=" * 72)
    print("ACADEMIAAI AI VOICE CO-PILOT - W1 WEEK 3 INTEGRATION DEMO")
    print("=" * 72)

    seq_counter = {"n": 0}

    def deterministic_id(prefix: str) -> str:
        seq_counter["n"] += 1
        return f"{prefix}-{seq_counter['n']:03d}"

    adapter = DemoW2CompatibleAdapter()
    pipeline = IntegratedAudioPipeline.create_default(
        session_id="demo-session-001",
        signal_type=SignalType.SPEECH_LIKE,
        chunk_duration_ms=20.0,
        buffer_capacity=16,
        energy_threshold=0.05,
        min_speech_duration_ms=20.0,
        recovery_config=RecoveryConfig(max_retries=3, retry_delay_seconds=0.0),
        transcription_adapter=adapter,
        id_factory=deterministic_id,
    )

    # 1. Mock device initialization & permission
    device = pipeline.adapter.get_default_device()
    pipeline.adapter.select_device(device.device_id)
    pipeline.adapter.grant_permission()
    print(f"[1] Device ready       : {device.device_id} ({device.name})")

    # 2. Session creation & start
    pipeline.start()
    print(f"[2] Session started    : session_id={pipeline.session_id}, state={pipeline.lifecycle.state.value}")

    # 3-7. Process 25 chunks (500ms = 300ms voiced + 200ms silence cycle)
    print("[3-7] Streaming speech-like audio (25 chunks / 500ms)...")
    for _ in range(25):
        step_res = pipeline.step()
        if step_res is None:
            break
        for ev in step_res.audio_events:
            if isinstance(ev, SpeechStartEvent):
                print(
                    f"  -> {ev.event_type.value:12s} seq={ev.sequence_number:02d} "
                    f"session={ev.session_id} corr={ev.correlation_id} energy={ev.energy:.3f}"
                )
            elif isinstance(ev, AudioDataEvent) and ev.chunk.sequence_id in (0, 1, 14):
                print(
                    f"  -> {ev.event_type.value:12s} seq={ev.sequence_number:02d} "
                    f"session={ev.session_id} corr={ev.correlation_id} chunk_seq={ev.chunk.sequence_id}"
                )
            elif isinstance(ev, SpeechEndEvent):
                print(
                    f"  -> {ev.event_type.value:12s} seq={ev.sequence_number:02d} "
                    f"session={ev.session_id} corr={ev.correlation_id} "
                    f"chunks={ev.chunk_count} duration={ev.duration_ms:.1f}ms"
                )
        for tx in step_res.transcript_events:
            print(
                f"     [W2 {tx['event_type']:7s}] session={tx['session_id']} "
                f"corr={tx['correlation_id']} seq={tx['sequence_number']} text={tx['text']}"
            )

    # 8. Simulate device loss
    print("[8] Simulating microphone disconnection...")
    pipeline.adapter.disconnect("USB headset unplugged")
    try:
        pipeline.step()
    except DeviceLostError as exc:
        print(f"  -> Caught DeviceLostError: {exc}")
        print(f"  -> Recovery state     : {pipeline.recovery.state.value}, buffer_size={pipeline.buffer.size}")

    # 9. Successful reconnection
    print("[9] Attempting bounded device recovery...")
    pipeline.adapter.set_fail_next_reconnects(1)
    recovered = pipeline.attempt_recovery()
    status = pipeline.recovery.get_status()
    print(
        f"  -> Recovered={recovered}, state={status.state.value}, "
        f"attempts={status.recovery_attempts}, stream_active={pipeline.adapter.active_stream_count}"
    )

    # 10. Cancellation and buffer cleanup
    print("[10] Cancelling session and verifying resource/buffer cleanup...")
    pipeline.cancel()
    final_status = pipeline.recovery.get_status()
    restart_allowed = pipeline.recovery.can_restart
    print(
        f"  -> state={final_status.state.value}, cancelled={final_status.cancelled}, "
        f"can_restart={restart_allowed}, buffer_size={pipeline.buffer.size}, "
        f"releases={pipeline.adapter.release_count}"
    )

    summary = pipeline.finalize()
    print("-" * 72)
    print(
        f"SUMMARY: chunks={summary.total_chunks_processed}, "
        f"audio_events={summary.total_audio_events}, "
        f"tx_events={len(pipeline.transcript_events)}, "
        f"gaps={summary.bridge_stats.sequence_gaps if summary.bridge_stats else 0}, "
        f"errors={summary.bridge_stats.adapter_errors if summary.bridge_stats else 0}"
    )
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_week3_demo())
