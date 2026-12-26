"""Offline Week 4 final demonstration for Workstream W2 (Speech-to-Text, D22-D30).

Demonstrates the real integrated W2 pipeline (Weeks 1-4) with zero API keys,
zero microphones, and zero network requests:
1. Synthetic W1 audio chunk generation & processing
2. Session-aware mock transcription with interim revisions & finalization
3. Long-session consistency (no duplicate or lost final segments)
4. Provider outage fallback to DeterministicFakeTranscriber
5. Mid-session cancellation preserving finalized text and blocking new segments
6. Backend-style transcript event publishing (InMemoryTranscriptEventSink)
7. Redacted structured logging (verifies zero transcript/audio/secret leakage)
8. Real latency benchmark execution (time.perf_counter_ns)

Usage (from W2/):
    $env:PYTHONPATH = "src;."
    python demo_week4.py
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

W2_ROOT = Path(__file__).resolve().parent
for path in (W2_ROOT / "src", W2_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from benchmarks.benchmark_transcription import (
    BenchmarkConfig,
    format_summary,
    run_benchmark,
)
from tests.fixtures.synthetic_audio import generate_synthetic_chunks
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.audio_events import AudioEventTranscriptionPipeline, AudioInputEvent
from w2_stt.event_sink import InMemoryTranscriptEventSink
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.logging_utils import LOGGER_NAME, get_stt_logger
from w2_stt.session_transcription import (
    SessionAwareTranscriptionManager,
    TranscriptUpdateType,
)


class _OutageDemoAdapter(BaseTranscriptionAdapter):
    """Simulates a transient network outage without calling any external service."""

    @property
    def provider_name(self) -> str:
        return "OutageDemoAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Any]:
        raise ConnectionError("synthetic offline outage")

    def flush(self) -> List[Any]:
        return []

    def reset(self) -> None:
        pass


class _CaptureHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


async def main() -> None:
    logger = get_stt_logger(LOGGER_NAME)
    capture = _CaptureHandler()
    prev_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(capture)

    try:
        print("=" * 72)
        print("AcademiaAI AI Voice Co-Pilot — W2 STT Week 4 Final Demo (Offline)")
        print("=" * 72)

        # 1. Synthetic audio + session-aware revisions + finalization + event sink
        print("\n[1] Long-session synthetic streaming (24 chunks -> 12 final segments)")
        chunks = generate_synthetic_chunks(chunk_count=24, chunk_duration_ms=20.0, seed=42)
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(
            adapter_factory=DeterministicFakeTranscriber,
            confidence_threshold=0.85,
        )
        pipeline = AudioEventTranscriptionPipeline(manager, sink, reorder_window=8)
        session_id = pipeline.create_session("week4-demo-long", "week4-corr-long")

        sample_updates = []
        for chunk in chunks:
            updates = await pipeline.ingest_audio_event(
                AudioInputEvent(session_id, "week4-corr-long", chunk)
            )
            if chunk.sequence_id < 4:
                sample_updates.extend(updates)
        await pipeline.finalize_session(session_id)

        for upd in sample_updates:
            print(
                f"  {upd.event_type.value:12s} seq={upd.sequence_id} "
                f"seg={upd.segment_id} rev={upd.revision} text={upd.text!r}"
            )
        finals = [e for e in sink.events if e.event_type == TranscriptUpdateType.FINALIZATION]
        unique_finals = {e.segment_id for e in finals}
        print(f"  Session: {session_id}")
        print(f"  Final segments: {len(finals)} (unique={len(unique_finals)})")
        print(f"  Backend sink events received: {len(sink.events)}")
        transcript = pipeline.get_transcript(session_id)
        print(f"  Final transcript preview: {transcript[:72]!r}...")

        # 2. Provider outage -> deterministic mock fallback
        print("\n[2] Provider failure fallback")
        fb_sink = InMemoryTranscriptEventSink()
        fb_manager = SessionAwareTranscriptionManager(adapter_factory=_OutageDemoAdapter)
        fb_pipeline = AudioEventTranscriptionPipeline(fb_manager, fb_sink)
        fb_sid = fb_pipeline.create_session("week4-demo-fallback", "week4-corr-fb")
        fb_events = await fb_pipeline.ingest_audio_event(
            AudioInputEvent(fb_sid, "week4-corr-fb", chunks[0])
        )
        fb_events.extend(
            await fb_pipeline.ingest_audio_event(
                AudioInputEvent(fb_sid, "week4-corr-fb", chunks[1])
            )
        )
        await fb_pipeline.finalize_session(fb_sid)
        print(
            f"  Fallback active={fb_events[-1].metadata.get('provider_fallback')}, "
            f"reason={fb_events[-1].metadata.get('fallback_reason')}"
        )
        print(f"  Fallback transcript: {fb_pipeline.get_transcript(fb_sid)!r}")

        # 3. Mid-session cancellation after partial transcript
        print("\n[3] Mid-session cancellation consistency")
        cancel_sink = InMemoryTranscriptEventSink()
        cancel_manager = SessionAwareTranscriptionManager(DeterministicFakeTranscriber)
        cancel_pipeline = AudioEventTranscriptionPipeline(cancel_manager, cancel_sink)
        cancel_sid = cancel_pipeline.create_session("week4-demo-cancel", "week4-corr-cancel")
        await cancel_pipeline.ingest_audio_event(
            AudioInputEvent(cancel_sid, "week4-corr-cancel", chunks[0])
        )
        await cancel_pipeline.ingest_audio_event(
            AudioInputEvent(cancel_sid, "week4-corr-cancel", chunks[1])
        )
        await cancel_pipeline.ingest_audio_event(
            AudioInputEvent(cancel_sid, "week4-corr-cancel", chunks[2])
        )
        preserved = cancel_pipeline.get_transcript(cancel_sid)
        cancel_evts = await cancel_pipeline.cancel_session(cancel_sid)
        post_final = await cancel_pipeline.finalize_session(cancel_sid)
        print(f"  Cancel event emitted: {cancel_evts[0].event_type.value}")
        print(f"  Finalized text preserved: {preserved!r}")
        print(f"  Pending interim cleared: {cancel_pipeline.get_transcript(cancel_sid, True) == preserved}")
        print(f"  Post-cancel finalize output: {post_final}")

        # 4. Redacted logging verification (check unique markers + all non-provider log keys)
        print("\n[4] Redacted logging audit")
        import json as _json

        parsed_logs = [_json.loads(line) for line in capture.lines]
        disallowed_keys = {"text", "transcript", "audio", "audio_bytes", "data", "payload", "chunk"}
        has_disallowed_key = any(disallowed_keys.intersection(entry.keys()) for entry in parsed_logs)
        leaked_raw_session_id = any("week4-demo-long" in line for line in capture.lines)
        # Check that transcript words outside provider/fallback metadata never appear.
        non_meta_values = " ".join(
            str(v)
            for entry in parsed_logs
            for k, v in entry.items()
            if k not in {"provider_name", "fallback_provider"}
        )
        leaked_transcript = any(
            word in non_meta_values.split() for word in transcript.split()[:5]
        )
        print(f"  Captured log lines: {len(capture.lines)}")
        print(f"  Disallowed sensitive keys present: {has_disallowed_key}")
        print(f"  Raw session ID leaked: {leaked_raw_session_id}")
        print(f"  Sample transcript word leaked: {leaked_transcript}")
        if capture.lines:
            print(f"  Sample safe log line: {capture.lines[0]}")

        # 5. Live latency benchmark execution
        print("\n[5] Reproducible latency benchmark (live run)")
        bench_report = run_benchmark(
            BenchmarkConfig(iterations=5, warmup_iterations=1, chunk_count=20, seed=42)
        )
        print(format_summary(bench_report))

        print("\n" + "=" * 72)
        print("Week 4 demonstration completed offline with zero external API keys.")
        print("=" * 72)
    finally:
        logger.removeHandler(capture)
        logger.setLevel(prev_level)


if __name__ == "__main__":
    asyncio.run(main())
