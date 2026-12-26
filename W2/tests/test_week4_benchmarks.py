"""Week 4 D22-D24 unit and contract tests for the W2 latency benchmark harness."""

import json
import tempfile
import unittest
from pathlib import Path

from benchmarks.benchmark_transcription import (
    BenchmarkConfig,
    calculate_percentile,
    format_summary,
    run_benchmark,
    save_report,
    summarize_latencies,
)
from tests.fixtures.synthetic_audio import generate_synthetic_chunks
from w2_stt.exceptions import STTConfigurationError, STTInputError


class TestWeek4Benchmarks(unittest.TestCase):
    def test_benchmark_config_validation(self) -> None:
        with self.assertRaises(STTConfigurationError):
            BenchmarkConfig(iterations=0)
        with self.assertRaises(STTConfigurationError):
            BenchmarkConfig(warmup_iterations=-1)
        with self.assertRaises(STTConfigurationError):
            BenchmarkConfig(chunk_count=0)
        with self.assertRaises(STTConfigurationError):
            BenchmarkConfig(chunk_duration_ms=0.0)
        with self.assertRaises(STTConfigurationError):
            BenchmarkConfig(timeout_seconds=-1.0)
        with self.assertRaises(STTConfigurationError):
            BenchmarkConfig(signal_type="unsupported_signal")

    def test_percentile_and_summary_statistics(self) -> None:
        samples = [10.0, 20.0, 30.0, 40.0, 50.0]
        self.assertAlmostEqual(calculate_percentile(samples, 50.0), 30.0)
        self.assertAlmostEqual(calculate_percentile(samples, 95.0), 48.0)
        self.assertAlmostEqual(calculate_percentile([7.5], 95.0), 7.5)

        summary = summarize_latencies(samples)
        self.assertEqual(summary["sample_count"], 5)
        self.assertAlmostEqual(summary["avg_ms"], 30.0)
        self.assertAlmostEqual(summary["p50_ms"], 30.0)
        self.assertAlmostEqual(summary["p95_ms"], 48.0)
        self.assertAlmostEqual(summary["min_ms"], 10.0)
        self.assertAlmostEqual(summary["max_ms"], 50.0)

    def test_empty_input_rejected_safely(self) -> None:
        with self.assertRaises(STTInputError):
            calculate_percentile([], 50.0)
        with self.assertRaises(STTInputError):
            summarize_latencies([])
        with self.assertRaises(STTInputError):
            run_benchmark(BenchmarkConfig(iterations=1, warmup_iterations=0), chunks=[])

    def test_run_benchmark_and_save_report_offline(self) -> None:
        chunks = generate_synthetic_chunks(chunk_count=6, chunk_duration_ms=20.0, seed=7)
        self.assertEqual(len(chunks), 6)
        cfg = BenchmarkConfig(
            iterations=2,
            warmup_iterations=1,
            chunk_count=6,
            chunk_duration_ms=20.0,
            seed=7,
        )
        report = run_benchmark(cfg, chunks=chunks)

        # Structural and consistency checks only (no brittle machine-specific limits).
        self.assertEqual(report["timer"], "time.perf_counter_ns")
        self.assertEqual(report["provider"]["name"], "DeterministicFakeTranscriber")
        self.assertEqual(report["provider"]["mode"], "mock_offline")
        self.assertTrue(report["fixture"]["synthetic"])
        self.assertEqual(report["fixture"]["chunk_count"], 6)
        self.assertEqual(report["iterations"], 2)
        self.assertEqual(report["total_latency_ms"]["sample_count"], 2)
        self.assertEqual(report["per_chunk_latency_ms"]["sample_count"], 12)
        self.assertLessEqual(
            report["total_latency_ms"]["min_ms"],
            report["total_latency_ms"]["p50_ms"],
        )
        self.assertLessEqual(
            report["total_latency_ms"]["p50_ms"],
            report["total_latency_ms"]["p95_ms"],
        )
        self.assertLessEqual(
            report["total_latency_ms"]["p95_ms"],
            report["total_latency_ms"]["max_ms"],
        )
        self.assertIn("python_version", report["environment"])
        self.assertTrue(report["known_limitations"])

        # Ensure report contains no transcript text or raw audio payload keys.
        serialized = json.dumps(report)
        self.assertNotIn('"text"', serialized)
        self.assertNotIn('"raw_audio"', serialized)
        self.assertIn("W2 STT Latency Benchmark Report", format_summary(report))

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "results" / "bench.json"
            saved = save_report(report, out_path)
            self.assertTrue(saved.exists())
            reloaded = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(reloaded["iterations"], 2)


if __name__ == "__main__":
    unittest.main()
