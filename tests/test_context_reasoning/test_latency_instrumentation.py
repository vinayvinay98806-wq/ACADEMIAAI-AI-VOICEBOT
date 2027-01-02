"""
Per-Stage Monotonic Latency Instrumentation Tests (Week 4: D25-D27).

Verifies:
- All pipeline stages are recorded with non-negative monotonic durations in milliseconds.
- Skipped capture/OCR stages are labeled 'skipped'.
- Failed and timed-out stages are recorded accurately without swallowing errors.
- Reports never contain raw screen text, OCR payloads, queries, or prompt content.
- summarize_latencies() computes exact runs, mean, median, P95, min, max.
"""

import json
import unittest

from w3_context_reasoning.latency import (
    LatencyRecorder,
    PipelineLatencyReport,
    StageTiming,
    summarize_latencies,
)
from w3_context_reasoning.llm_adapter import LLMConfig, MockLLMClient
from w3_context_reasoning.pipeline import ContextReasoningPipeline
from w3_context_reasoning.schemas import ReasoningRequest, ScreenContext, SourceReference


class TestLatencyInstrumentation(unittest.TestCase):

    def setUp(self):
        self.ref = SourceReference(
            source_id="REF-BST-01",
            title="DSA Chapter 4",
            snippet="Binary search tree lookup complexity is O(log n).",
            relevance_score=0.95,
        )
        self.req = ReasoningRequest(
            request_id="REQ-LAT-01",
            session_id="SESS-LAT",
            user_query="What is binary search tree lookup complexity? SECRET_QUERY_MARKER",
            source_references=[self.ref],
            screen_context=ScreenContext(
                capture_enabled=False,
                frame_id="SYNTH-LAT-01",
                ocr_extracted_text="SECRET_OCR_MARKER binary search tree",
                synthetic=True,
            ),
        )

    def test_pipeline_records_all_stages_without_leaking_payload(self):
        pipeline = ContextReasoningPipeline()
        res = pipeline.process(
            self.req,
            capture_consent=True,
            capture_scenario="binary_search_tree",
        )
        self.assertEqual(res.status, "success")

        report = pipeline.last_latency_report
        self.assertIsNotNone(report)
        self.assertEqual(report.mode, "mock")
        self.assertGreaterEqual(report.total_ms, 0.0)

        stage_names = [s.stage for s in report.stages]
        for expected in (
            "observation_validation",
            "capture",
            "ocr_vision",
            "context_building",
            "prompt_construction",
            "llm_adapter",
            "grounding_and_validation",
        ):
            self.assertIn(expected, stage_names)
            timing = report.get_stage(expected)
            self.assertEqual(timing.status, "ok")
            self.assertGreaterEqual(timing.duration_ms, 0.0)

        serialized = json.dumps(report.to_dict())
        self.assertNotIn("SECRET_QUERY_MARKER", serialized)
        self.assertNotIn("SECRET_OCR_MARKER", serialized)
        self.assertNotIn("trusted_system_instruction", serialized)

    def test_skipped_capture_and_failed_timeout_stages_recorded(self):
        pipeline = ContextReasoningPipeline()
        self.req.screen_context = None
        pipeline.process(self.req, capture_consent=False)
        report = pipeline.last_latency_report
        self.assertEqual(report.get_stage("capture").status, "skipped")
        self.assertEqual(report.get_stage("ocr_vision").status, "skipped")

        timeout_pipeline = ContextReasoningPipeline(
            llm_client=MockLLMClient(
                config=LLMConfig(timeout_seconds=0.1, max_retries=0, retry_backoff_seconds=0.0),
                force_timeout=True,
            ),
            safe_fallback_on_error=True,
        )
        res = timeout_pipeline.process(self.req, capture_consent=False)
        self.assertEqual(res.status, "error")
        self.assertEqual(timeout_pipeline.last_latency_report.get_stage("llm_adapter").status, "timed_out")

        # Non-timeout failure stage recording
        rec = LatencyRecorder("REQ-FAIL")
        with self.assertRaises(RuntimeError):
            with rec.measure("failing_stage"):
                raise RuntimeError("boom")
        fail_report = rec.finalize()
        self.assertEqual(fail_report.get_stage("failing_stage").status, "failed")

    def test_summarize_latencies_statistics(self):
        reports = [
            PipelineLatencyReport(
                request_id=f"R{i}",
                total_ms=float(v),
                stages=[StageTiming("llm_adapter", float(v) / 2.0, "ok")],
                mode="mock",
            )
            for i, v in enumerate([10, 20, 30, 40, 50], start=1)
        ]
        summary = summarize_latencies(reports)
        self.assertEqual(summary["mode"], "mock")
        self.assertEqual(summary["runs"], 5)
        self.assertEqual(summary["total"]["mean_ms"], 30.0)
        self.assertEqual(summary["total"]["median_ms"], 30.0)
        self.assertEqual(summary["total"]["min_ms"], 10.0)
        self.assertEqual(summary["total"]["max_ms"], 50.0)
        self.assertEqual(summary["total"]["p95_ms"], 48.0)
        self.assertEqual(summary["stages"]["llm_adapter"]["mean_ms"], 15.0)

        with self.assertRaises(ValueError):
            summarize_latencies([])


if __name__ == "__main__":
    unittest.main()
