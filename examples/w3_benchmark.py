"""
Reproducible Mock-Mode Latency Benchmark for W3 Context & Reasoning (Week 4: D25-D27).

IMPORTANT:
All measurements are 100% OFFLINE MOCK MODE (synthetic capture, mock OCR, mock LLM).
These numbers measure local Python pipeline overhead ONLY and MUST NOT be presented
as real-provider LLM, OCR, or desktop capture performance.
"""

from __future__ import annotations

import argparse
import json

from w3_context_reasoning.capture import CaptureConfig, SyntheticCaptureAdapter
from w3_context_reasoning.latency import summarize_latencies
from w3_context_reasoning.llm_adapter import LLMConfig, MockLLMClient
from w3_context_reasoning.pipeline import ContextReasoningPipeline
from w3_context_reasoning.schemas import ContextItem, ReasoningRequest, SourceReference


def run_benchmark(runs: int = 50, with_capture: bool = True) -> dict:
    if runs <= 0:
        raise ValueError("runs must be a positive integer.")

    capture = SyntheticCaptureAdapter(
        config=CaptureConfig(consent_granted=with_capture, sampling_interval_seconds=0.0)
    )
    llm = MockLLMClient(config=LLMConfig(max_retries=1, retry_backoff_seconds=0.0, mock_mode=True))
    pipeline = ContextReasoningPipeline(capture_adapter=capture, llm_client=llm)

    ref = SourceReference(
        source_id="REF-BENCH-001",
        title="DSA Chapter 4: Binary Search Trees",
        snippet="A binary search tree provides O(log n) average lookup complexity.",
        relevance_score=0.95,
        source_type="textbook",
    )
    ctx = ContextItem(
        item_id="CTX-BENCH-001",
        content="Student is studying binary search tree lookup complexity.",
        category="conversation_history",
    )

    reports = []
    for i in range(runs):
        req = ReasoningRequest(
            request_id=f"REQ-BENCH-{i:04d}",
            session_id="SESS-BENCH",
            user_query="What is the average lookup complexity of a binary search tree?",
            context_items=[ctx],
            source_references=[ref],
            prompt_version="v1",
        )
        pipeline.process(
            req,
            capture_consent=with_capture,
            capture_scenario="binary_search_tree" if with_capture else None,
        )
        reports.append(pipeline.last_latency_report)

    return summarize_latencies(reports)


def main() -> None:
    parser = argparse.ArgumentParser(description="W3 Mock-Mode Latency Benchmark")
    parser.add_argument("--runs", type=int, default=50, help="Number of benchmark iterations (default: 50)")
    parser.add_argument("--no-capture", action="store_true", help="Skip synthetic capture and OCR stages")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    summary = run_benchmark(runs=args.runs, with_capture=not args.no_capture)

    if args.json:
        print(json.dumps(summary, indent=2))
        return

    print("=" * 72)
    print("  W3 CONTEXT & REASONING - MOCK-MODE LATENCY BENCHMARK")
    print("=" * 72)
    print(f"Mode           : {summary['mode']} (OFFLINE SYNTHETIC - NOT REAL-PROVIDER PERFORMANCE)")
    print(f"Runs           : {summary['runs']}")
    print(f"Capture/OCR    : {'enabled (synthetic)' if not args.no_capture else 'skipped'}")
    print("-" * 72)
    total = summary["total"]
    print(
        f"TOTAL PIPELINE : mean={total['mean_ms']:.4f} ms | median={total['median_ms']:.4f} ms | "
        f"p95={total['p95_ms']:.4f} ms | min={total['min_ms']:.4f} ms | max={total['max_ms']:.4f} ms"
    )
    print("-" * 72)
    print(f"{'Stage':<28} {'Mean (ms)':>10} {'Median (ms)':>12} {'P95 (ms)':>10}")
    for stage_name, st in summary["stages"].items():
        print(
            f"{stage_name:<28} {st['mean_ms']:>10.4f} {st['median_ms']:>12.4f} {st['p95_ms']:>10.4f}"
        )
    print("=" * 72)


if __name__ == "__main__":
    main()
