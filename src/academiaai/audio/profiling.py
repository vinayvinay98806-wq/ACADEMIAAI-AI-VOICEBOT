"""Deterministic latency and memory profiling tool for Worker 1 (D22–D24).

Measures per-stage latency (avg, P50, P95, P99, max) and `tracemalloc` memory
usage using synthetic audio without requiring a physical microphone.

Usage:
    $env:PYTHONPATH="src"
    python -m academiaai.audio.profiling --chunks 500
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import platform
import statistics
import sys
import time
import tracemalloc
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

from .buffer import BackpressurePolicy, BoundedAudioBuffer
from .events import AudioEventEmitter
from .recovery import DeviceRecoveryManager, MockRecoverableDeviceAdapter
from .lifecycle import AudioLifecycleController
from .schemas import AudioFormat
from .sources import FakeMicrophoneSource, SignalType
from .transcription_bridge import W2TranscriptionBridge
from .vad import ThresholdVAD


class _NullW2Adapter:
    """Zero-allocation W2-compatible adapter for deterministic handoff profiling."""

    @property
    def provider_name(self) -> str:
        return "NullW2ProfilingAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Any]:
        return []

    def flush(self) -> List[Any]:
        return []

    def reset(self) -> None:
        pass


@dataclass(frozen=True)
class LatencyStats:
    """Summary statistics (in milliseconds) for one measured stage."""

    stage: str
    count: int
    avg_ms: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float


@dataclass(frozen=True)
class MemoryStats:
    """Tracemalloc memory snapshot (in KiB)."""

    initial_kib: float
    peak_kib: float
    after_processing_kib: float
    after_cleanup_kib: float
    net_retained_kib: float


@dataclass(frozen=True)
class ProfileReport:
    """Complete reproducible latency and memory profiling report."""

    chunks_processed: int
    sample_rate: int
    chunk_duration_ms: float
    buffer_capacity: int
    python_version: str
    platform_info: str
    latency: Dict[str, LatencyStats]
    memory: MemoryStats

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chunks_processed": self.chunks_processed,
            "sample_rate": self.sample_rate,
            "chunk_duration_ms": self.chunk_duration_ms,
            "buffer_capacity": self.buffer_capacity,
            "python_version": self.python_version,
            "platform_info": self.platform_info,
            "latency": {k: asdict(v) for k, v in self.latency.items()},
            "memory": asdict(self.memory),
        }


def _percentile(sorted_values: List[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def summarize_latencies(stage: str, samples_ms: List[float]) -> LatencyStats:
    """Compute avg, P50, P95, P99, and max latency in milliseconds."""
    if not samples_ms:
        return LatencyStats(stage, 0, 0.0, 0.0, 0.0, 0.0, 0.0)
    ordered = sorted(samples_ms)
    return LatencyStats(
        stage=stage,
        count=len(ordered),
        avg_ms=round(statistics.fmean(ordered), 6),
        p50_ms=round(_percentile(ordered, 50.0), 6),
        p95_ms=round(_percentile(ordered, 95.0), 6),
        p99_ms=round(_percentile(ordered, 99.0), 6),
        max_ms=round(ordered[-1], 6),
    )


def run_profile(
    chunks: int = 500,
    sample_rate: int = 16000,
    chunk_duration_ms: float = 20.0,
    buffer_capacity: int = 64,
    signal_type: SignalType = SignalType.SPEECH_LIKE,
) -> ProfileReport:
    """Execute deterministic latency and tracemalloc memory profiling."""
    gc.collect()
    tracemalloc.start()
    initial_bytes, _ = tracemalloc.get_traced_memory()

    audio_format = AudioFormat(sample_rate=sample_rate, channels=1, sample_width=2)
    adapter = MockRecoverableDeviceAdapter()
    adapter.select_device(adapter.get_default_device().device_id)
    adapter.grant_permission()
    lifecycle = AudioLifecycleController(device_adapter=adapter)
    source = FakeMicrophoneSource(
        audio_format=audio_format,
        chunk_duration_ms=chunk_duration_ms,
        signal_type=signal_type,
        amplitude=0.5,
    )
    vad = ThresholdVAD(energy_threshold=0.05, min_speech_duration_ms=20.0)
    buffer = BoundedAudioBuffer(max_capacity=buffer_capacity, policy=BackpressurePolicy.DROP_OLDEST)
    emitter = AudioEventEmitter(session_id="profile-session")
    recovery = DeviceRecoveryManager()
    bridge = W2TranscriptionBridge(adapter=_NullW2Adapter())

    lifecycle.start()
    adapter.open_stream()
    recovery.mark_healthy()

    timings: Dict[str, List[float]] = {
        "chunk_creation": [],
        "lifecycle_accept": [],
        "vad": [],
        "buffer_push_pop": [],
        "event_emission": [],
        "transcription_handoff": [],
        "end_to_end": [],
    }

    for _ in range(chunks):
        e2e_start = time.perf_counter_ns()

        t0 = time.perf_counter_ns()
        chunk = source.read_chunk()
        t1 = time.perf_counter_ns()
        if chunk is None:
            break
        timings["chunk_creation"].append((t1 - t0) / 1_000_000.0)

        t0 = time.perf_counter_ns()
        accepted = lifecycle.accept_chunk(chunk)
        t1 = time.perf_counter_ns()
        timings["lifecycle_accept"].append((t1 - t0) / 1_000_000.0)

        t0 = time.perf_counter_ns()
        vad_res = vad.process_chunk(accepted)
        t1 = time.perf_counter_ns()
        timings["vad"].append((t1 - t0) / 1_000_000.0)

        t0 = time.perf_counter_ns()
        buffer.push(accepted)
        buffer.pop()
        t1 = time.perf_counter_ns()
        timings["buffer_push_pop"].append((t1 - t0) / 1_000_000.0)

        t0 = time.perf_counter_ns()
        events = emitter.process_vad_result(vad_res)
        t1 = time.perf_counter_ns()
        timings["event_emission"].append((t1 - t0) / 1_000_000.0)

        t0 = time.perf_counter_ns()
        if events:
            bridge.handle_events(events)
        t1 = time.perf_counter_ns()
        timings["transcription_handoff"].append((t1 - t0) / 1_000_000.0)

        e2e_end = time.perf_counter_ns()
        timings["end_to_end"].append((e2e_end - e2e_start) / 1_000_000.0)

    emitter.flush(reason="profile_end")
    bridge.flush_session()
    after_proc_bytes, peak_bytes = tracemalloc.get_traced_memory()

    # Cleanup phase
    buffer.clear()
    emitter.reset()
    bridge.reset_session()
    vad.reset()
    lifecycle.stop()
    adapter.release()
    gc.collect()
    after_cleanup_bytes, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    latency_stats = {
        stage: summarize_latencies(stage, samples) for stage, samples in timings.items()
    }
    memory_stats = MemoryStats(
        initial_kib=round(initial_bytes / 1024.0, 2),
        peak_kib=round(peak_bytes / 1024.0, 2),
        after_processing_kib=round(after_proc_bytes / 1024.0, 2),
        after_cleanup_kib=round(after_cleanup_bytes / 1024.0, 2),
        net_retained_kib=round((after_cleanup_bytes - initial_bytes) / 1024.0, 2),
    )

    return ProfileReport(
        chunks_processed=len(timings["end_to_end"]),
        sample_rate=sample_rate,
        chunk_duration_ms=chunk_duration_ms,
        buffer_capacity=buffer_capacity,
        python_version=sys.version.split()[0],
        platform_info=platform.platform(),
        latency=latency_stats,
        memory=memory_stats,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="W1 Week 4 latency & memory profiler")
    parser.add_argument("--chunks", type=int, default=500)
    parser.add_argument("--sample-rate", type=int, default=16000)
    parser.add_argument("--chunk-duration-ms", type=float, default=20.0)
    parser.add_argument("--buffer-capacity", type=int, default=64)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()

    report = run_profile(
        chunks=args.chunks,
        sample_rate=args.sample_rate,
        chunk_duration_ms=args.chunk_duration_ms,
        buffer_capacity=args.buffer_capacity,
    )
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0

    print("=" * 76)
    print("W1 WEEK 4 PERFORMANCE & MEMORY PROFILE")
    print("=" * 76)
    print(f"Python   : {report.python_version} | Platform: {report.platform_info}")
    print(
        f"Config   : {report.chunks_processed} chunks, {report.sample_rate} Hz, "
        f"{report.chunk_duration_ms:.1f} ms/chunk, buffer_cap={report.buffer_capacity}"
    )
    print("-" * 76)
    print(f"{'Stage':<24} {'Avg(ms)':>10} {'P50(ms)':>10} {'P95(ms)':>10} {'P99(ms)':>10} {'Max(ms)':>10}")
    print("-" * 76)
    for st in report.latency.values():
        print(
            f"{st.stage:<24} {st.avg_ms:10.4f} {st.p50_ms:10.4f} "
            f"{st.p95_ms:10.4f} {st.p99_ms:10.4f} {st.max_ms:10.4f}"
        )
    print("-" * 76)
    m = report.memory
    print(
        f"Memory (KiB): initial={m.initial_kib:.2f}, peak={m.peak_kib:.2f}, "
        f"after_processing={m.after_processing_kib:.2f}, "
        f"after_cleanup={m.after_cleanup_kib:.2f}, net_retained={m.net_retained_kib:.2f}"
    )
    print("=" * 76)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
