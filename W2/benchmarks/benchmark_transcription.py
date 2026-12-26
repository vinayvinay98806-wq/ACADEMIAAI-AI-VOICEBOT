"""Reproducible latency benchmarking harness for Workstream W2 (D22-D24).

Measures total and per-chunk STT pipeline latency using ``time.perf_counter_ns()``,
synthetic W1 ``AudioChunk`` fixtures, and the default offline mock provider
(``DeterministicFakeTranscriber``).

No real recordings, API keys, transcript text, or raw audio payloads are stored
in the generated report.

Usage (from W2/):
    $env:PYTHONPATH = "src;."
    python benchmarks/benchmark_transcription.py
    python benchmarks/benchmark_transcription.py --iterations 10 --chunks 40
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

W2_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = W2_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(W2_ROOT) not in sys.path:
    sys.path.insert(0, str(W2_ROOT))

from academiaai.audio.schemas import AudioChunk, AudioFormat
from academiaai.audio.sources import FakeMicrophoneSource, SignalType
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.exceptions import STTConfigurationError, STTInputError
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.orchestrator import OrchestratorConfig
from w2_stt.reliability import RetryConfig
from w2_stt.session_transcription import SessionAwareTranscriptionManager


DEFAULT_OUTPUT_PATH = W2_ROOT / "benchmarks" / "results" / "latest_benchmark.json"


@dataclass(frozen=True)
class BenchmarkConfig:
    """Configuration for a reproducible W2 latency benchmark run."""

    iterations: int = 10
    warmup_iterations: int = 2
    chunk_count: int = 40
    chunk_duration_ms: float = 20.0
    sample_rate: int = 16000
    channels: int = 1
    sample_width: int = 2
    signal_type: str = SignalType.SPEECH_LIKE.value
    seed: int = 42
    confidence_threshold: float = 0.8
    timeout_seconds: Optional[float] = None

    def __post_init__(self) -> None:
        if isinstance(self.iterations, bool) or not isinstance(self.iterations, int) or self.iterations < 1:
            raise STTConfigurationError("iterations must be a positive integer")
        if (
            isinstance(self.warmup_iterations, bool)
            or not isinstance(self.warmup_iterations, int)
            or self.warmup_iterations < 0
        ):
            raise STTConfigurationError("warmup_iterations must be a non-negative integer")
        if isinstance(self.chunk_count, bool) or not isinstance(self.chunk_count, int) or self.chunk_count < 1:
            raise STTConfigurationError("chunk_count must be a positive integer")
        if isinstance(self.chunk_duration_ms, bool) or self.chunk_duration_ms <= 0:
            raise STTConfigurationError("chunk_duration_ms must be positive")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise STTConfigurationError("timeout_seconds must be positive or None")
        valid_signals = {s.value for s in SignalType}
        if self.signal_type not in valid_signals:
            raise STTConfigurationError(
                f"Unsupported signal_type: {self.signal_type!r}. Valid: {sorted(valid_signals)}"
            )


def calculate_percentile(values: Sequence[float], percentile: float) -> float:
    """Compute a linearly interpolated percentile in [0.0, 100.0]."""
    if not values:
        raise STTInputError("Cannot compute percentile of an empty sample sequence")
    if not 0.0 <= percentile <= 100.0:
        raise STTConfigurationError("percentile must be in [0.0, 100.0]")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (percentile / 100.0) * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * weight


def summarize_latencies(samples_ms: Sequence[float]) -> Dict[str, Any]:
    """Compute avg, p50, p95, min, max, and sample_count in milliseconds."""
    if not samples_ms:
        raise STTInputError("Latency sample list cannot be empty")
    values = [float(v) for v in samples_ms]
    return {
        "sample_count": len(values),
        "avg_ms": round(sum(values) / len(values), 4),
        "p50_ms": round(calculate_percentile(values, 50.0), 4),
        "p95_ms": round(calculate_percentile(values, 95.0), 4),
        "min_ms": round(min(values), 4),
        "max_ms": round(max(values), 4),
    }


def build_synthetic_fixture(config: BenchmarkConfig) -> List[AudioChunk]:
    """Build deterministic synthetic W1 ``AudioChunk`` fixtures for benchmarking."""
    audio_format = AudioFormat(
        sample_rate=config.sample_rate,
        channels=config.channels,
        sample_width=config.sample_width,
    )
    source = FakeMicrophoneSource(
        audio_format=audio_format,
        chunk_duration_ms=config.chunk_duration_ms,
        signal_type=SignalType(config.signal_type),
        total_chunks=config.chunk_count,
        seed=config.seed,
    )
    chunks = source.generate_chunks(config.chunk_count)
    if not chunks:
        raise STTInputError("Synthetic audio fixture produced zero chunks")
    return chunks


def collect_environment_info() -> Dict[str, Any]:
    """Collect non-sensitive runtime environment metadata."""
    return {
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine() or "unknown",
        "processor": platform.processor() or "unknown",
        "cpu_count": os.cpu_count(),
    }


def run_benchmark(
    config: Optional[BenchmarkConfig] = None,
    *,
    chunks: Optional[Sequence[AudioChunk]] = None,
    adapter_factory: Callable[[], BaseTranscriptionAdapter] = DeterministicFakeTranscriber,
) -> Dict[str, Any]:
    """Execute the reproducible W2 transcription latency benchmark."""
    cfg = config or BenchmarkConfig()
    fixture_chunks = list(chunks) if chunks is not None else build_synthetic_fixture(cfg)
    if not fixture_chunks:
        raise STTInputError("Benchmark input chunks cannot be empty")

    # Resolve provider name once without affecting measured iterations.
    probe_adapter = adapter_factory()
    provider_name = probe_adapter.provider_name
    del probe_adapter

    retry_cfg = RetryConfig(max_retries=0, timeout_seconds=cfg.timeout_seconds)
    orch_cfg = OrchestratorConfig(retry_config=retry_cfg)

    def _run_one_iteration(iteration_idx: int) -> tuple[float, List[float]]:
        manager = SessionAwareTranscriptionManager(
            adapter_factory=adapter_factory,
            confidence_threshold=cfg.confidence_threshold,
            orchestrator_config=orch_cfg,
        )
        session_id = manager.create_session(
            session_id=f"bench-sess-{iteration_idx}",
            correlation_id=f"bench-corr-{iteration_idx}",
        )
        chunk_latencies_ms: List[float] = []
        total_start_ns = time.perf_counter_ns()
        for chunk in fixture_chunks:
            chunk_start_ns = time.perf_counter_ns()
            manager.process_chunk(session_id, chunk)
            chunk_elapsed_ms = (time.perf_counter_ns() - chunk_start_ns) / 1_000_000.0
            chunk_latencies_ms.append(chunk_elapsed_ms)
        manager.finalize_session(session_id)
        total_elapsed_ms = (time.perf_counter_ns() - total_start_ns) / 1_000_000.0
        return total_elapsed_ms, chunk_latencies_ms

    # Warm-up iterations (excluded from reported metrics).
    for w in range(cfg.warmup_iterations):
        _run_one_iteration(-1 - w)

    total_latencies_ms: List[float] = []
    per_chunk_latencies_ms: List[float] = []
    for i in range(cfg.iterations):
        total_ms, chunk_ms_list = _run_one_iteration(i)
        total_latencies_ms.append(total_ms)
        per_chunk_latencies_ms.extend(chunk_ms_list)

    first_fmt = fixture_chunks[0].format
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "timer": "time.perf_counter_ns",
        "provider": {
            "name": provider_name,
            "mode": "mock_offline" if provider_name == "DeterministicFakeTranscriber" else "custom",
            "timeout_seconds": cfg.timeout_seconds,
            "max_retries": 0,
            "confidence_threshold": cfg.confidence_threshold,
        },
        "fixture": {
            "synthetic": True,
            "signal_type": cfg.signal_type,
            "seed": cfg.seed,
            "sample_rate": first_fmt.sample_rate,
            "channels": first_fmt.channels,
            "sample_width": first_fmt.sample_width,
            "chunk_duration_ms": cfg.chunk_duration_ms,
            "chunk_count": len(fixture_chunks),
        },
        "iterations": cfg.iterations,
        "warmup_iterations": cfg.warmup_iterations,
        "total_latency_ms": summarize_latencies(total_latencies_ms),
        "per_chunk_latency_ms": summarize_latencies(per_chunk_latencies_ms),
        "environment": collect_environment_info(),
        "known_limitations": [
            "Default benchmark uses DeterministicFakeTranscriber (no network RTT or acoustic model inference).",
            "Results vary across host CPUs, Python versions, background load, and OS thread scheduling.",
            "When timeout_seconds is set, each attempt spawns a daemon thread; None measures single-thread overhead.",
            "No transcript text, raw audio payloads, or credentials are stored in benchmark reports.",
        ],
    }


def save_report(report: Dict[str, Any], output_path: Path = DEFAULT_OUTPUT_PATH) -> Path:
    """Persist benchmark report as formatted JSON inside W2/benchmarks/results/."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return output_path


def format_summary(report: Dict[str, Any]) -> str:
    """Render a concise human-readable benchmark summary."""
    total = report["total_latency_ms"]
    per_chunk = report["per_chunk_latency_ms"]
    fixture = report["fixture"]
    provider = report["provider"]
    return (
        "W2 STT Latency Benchmark Report\n"
        f"  Timestamp (UTC): {report['timestamp_utc']}\n"
        f"  Provider:        {provider['name']} ({provider['mode']})\n"
        f"  Fixture:         {fixture['signal_type']}, {fixture['chunk_count']} chunks "
        f"@ {fixture['chunk_duration_ms']}ms ({fixture['sample_rate']}Hz, {fixture['channels']}ch, seed={fixture['seed']})\n"
        f"  Iterations:      {report['iterations']} (+{report['warmup_iterations']} warmup)\n"
        f"  Total (ms):      avg={total['avg_ms']}, p50={total['p50_ms']}, p95={total['p95_ms']}, "
        f"min={total['min_ms']}, max={total['max_ms']}\n"
        f"  Per-chunk (ms):  avg={per_chunk['avg_ms']}, p50={per_chunk['p50_ms']}, p95={per_chunk['p95_ms']}, "
        f"min={per_chunk['min_ms']}, max={per_chunk['max_ms']}"
    )


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run W2 STT offline latency benchmark.")
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--chunks", type=int, default=40)
    parser.add_argument("--chunk-duration-ms", type=float, default=20.0)
    parser.add_argument("--signal", type=str, default=SignalType.SPEECH_LIKE.value)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--timeout-seconds", type=float, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    config = BenchmarkConfig(
        iterations=args.iterations,
        warmup_iterations=args.warmup,
        chunk_count=args.chunks,
        chunk_duration_ms=args.chunk_duration_ms,
        signal_type=args.signal,
        seed=args.seed,
        timeout_seconds=args.timeout_seconds,
    )
    report = run_benchmark(config)
    saved = save_report(report, args.output)
    print(format_summary(report))
    print(f"  Saved report:    {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
