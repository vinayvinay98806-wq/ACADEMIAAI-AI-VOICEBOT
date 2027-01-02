"""
Privacy-Safe Per-Stage Latency Instrumentation (Week 4: D25-D27).

Uses ``time.perf_counter()`` (monotonic clock) to measure stage durations in
milliseconds without ever recording screen text, OCR payloads, queries, or prompts.
"""

from __future__ import annotations

import math
import statistics
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Generator, List, Optional


def _percentile(values: List[float], pct: float) -> float:
    """Computes a deterministic percentile using linear interpolation."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


@dataclass
class StageTiming:
    """Duration and outcome of one instrumented pipeline stage (no payload data)."""
    stage: str
    duration_ms: float
    status: str = "ok"  # ok, skipped, failed, timed_out

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PipelineLatencyReport:
    """Complete per-stage latency report for a single pipeline execution."""
    request_id: str
    stages: List[StageTiming] = field(default_factory=list)
    total_ms: float = 0.0
    mode: str = "mock"

    def get_stage(self, stage_name: str) -> Optional[StageTiming]:
        for timing in self.stages:
            if timing.stage == stage_name:
                return timing
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "mode": self.mode,
            "total_ms": round(self.total_ms, 4),
            "stages": [
                {
                    "stage": s.stage,
                    "duration_ms": round(s.duration_ms, 4),
                    "status": s.status,
                }
                for s in self.stages
            ],
        }


class LatencyRecorder:
    """
    Monotonic-clock recorder for per-stage pipeline durations.
    Never accepts or logs prompt text, OCR text, or request content.
    """

    def __init__(self, request_id: str, mode: str = "mock"):
        self.request_id = request_id
        self.mode = mode
        self._start_ns: int = time.perf_counter_ns()
        self._stages: List[StageTiming] = []

    def record_skipped(self, stage: str) -> None:
        self._stages.append(StageTiming(stage=stage, duration_ms=0.0, status="skipped"))

    @contextmanager
    def measure(self, stage: str) -> Generator[None, None, None]:
        t0 = time.perf_counter_ns()
        status = "ok"
        try:
            yield
        except BaseException as exc:
            # Classify timeout errors without importing llm_adapter (avoids circular imports)
            status = "timed_out" if "Timeout" in type(exc).__name__ else "failed"
            raise
        finally:
            elapsed_ms = max(0.0, (time.perf_counter_ns() - t0) / 1_000_000.0)
            self._stages.append(StageTiming(stage=stage, duration_ms=elapsed_ms, status=status))

    def finalize(self) -> PipelineLatencyReport:
        total_ms = max(0.0, (time.perf_counter_ns() - self._start_ns) / 1_000_000.0)
        return PipelineLatencyReport(
            request_id=self.request_id,
            stages=list(self._stages),
            total_ms=total_ms,
            mode=self.mode,
        )


def summarize_latencies(reports: List[PipelineLatencyReport]) -> Dict[str, Any]:
    """
    Aggregates mean, median, P95, min, and max latencies across multiple runs.
    """
    if not reports:
        raise ValueError("Cannot summarize an empty list of latency reports.")

    totals = [r.total_ms for r in reports]
    stage_buckets: Dict[str, List[float]] = {}
    for report in reports:
        for st in report.stages:
            stage_buckets.setdefault(st.stage, []).append(st.duration_ms)

    def _stats(vals: List[float]) -> Dict[str, float]:
        return {
            "count": len(vals),
            "mean_ms": round(statistics.mean(vals), 4),
            "median_ms": round(statistics.median(vals), 4),
            "p95_ms": round(_percentile(vals, 95.0), 4),
            "min_ms": round(min(vals), 4),
            "max_ms": round(max(vals), 4),
        }

    return {
        "mode": reports[0].mode,
        "runs": len(reports),
        "total": _stats(totals),
        "stages": {name: _stats(vals) for name, vals in stage_buckets.items()},
    }
