"""
End-to-End Consent Revocation Lifecycle Tests (Week 4: D25-D27).

Verifies all 8 required consent lifecycle invariants:
1. Capture is disabled by default.
2. Consent allows permitted synthetic capture.
3. Observations are processed only while consent is active.
4. Withdrawal immediately stops new capture.
5. Pending observations are cleared.
6. Exported/stored context is cleared according to the lifecycle contract.
7. In-flight capture/OCR results cannot re-enter context after withdrawal.
8. Regranting consent does not restore previously withdrawn data.
"""

import threading
import unittest
from datetime import datetime, timezone

from w3_context_reasoning.capture import (
    CaptureConfig,
    CapturedFrame,
    CaptureConsentError,
    SyntheticCaptureAdapter,
)
from w3_context_reasoning.observations import (
    ObservationPipelineConfig,
    TrustworthyObservationPipeline,
)
from w3_context_reasoning.schemas import SourceReference
from w3_context_reasoning.vision import MockOCRVisionAdapter


class TestConsentRevocationLifecycle(unittest.TestCase):

    def setUp(self):
        self.now = datetime(2026, 10, 28, 12, 0, 0, tzinfo=timezone.utc)
        self.ref = SourceReference(
            source_id="REF-CONSENT-01",
            title="Lecture 7: BST",
            snippet="Binary search tree lookup averages O(log n).",
            source_type="slide",
        )
        self.capture = SyntheticCaptureAdapter(
            config=CaptureConfig(consent_granted=False, sampling_interval_seconds=0.0)
        )
        self.obs_pipeline = TrustworthyObservationPipeline(
            config=ObservationPipelineConfig(max_age_seconds=300.0),
            capture_adapter=self.capture,
        )

    def test_complete_eight_point_consent_lifecycle(self):
        # 1. Capture disabled by default
        self.assertFalse(CaptureConfig().consent_granted)
        self.assertFalse(self.capture.config.consent_granted)
        self.assertFalse(self.obs_pipeline.consent_granted)

        # 3 (pre-grant). Observations blocked while consent inactive
        with self.assertRaises(CaptureConsentError):
            self.obs_pipeline.capture_and_observe(
                source_reference=self.ref,
                session_id="SESS-LIFE",
                timestamp_override=self.now.isoformat(),
                current_time=self.now,
            )

        # 2 & 3. Explicit consent enables synthetic capture & observation ingestion
        self.obs_pipeline.grant_consent()
        self.assertTrue(self.capture.config.consent_granted)
        res = self.obs_pipeline.capture_and_observe(
            source_reference=self.ref,
            session_id="SESS-LIFE",
            timestamp_override=self.now.isoformat(),
            current_time=self.now,
        )
        self.assertTrue(res.accepted)
        self.assertEqual(self.obs_pipeline.pending_count, 1)

        # 4, 5, 6. Withdrawal stops capture, clears pending queue, empties exported context
        cleared = self.obs_pipeline.withdraw_consent()
        self.assertEqual(cleared, 1)
        self.assertFalse(self.capture.config.consent_granted)
        self.assertEqual(self.obs_pipeline.pending_count, 0)
        self.assertEqual(self.obs_pipeline.drain_observations(), [])
        self.assertEqual(self.obs_pipeline.export_context_bundle(drain=False), ([], [], None))

        with self.assertRaises(CaptureConsentError):
            self.obs_pipeline.capture_and_observe(
                source_reference=self.ref,
                session_id="SESS-LIFE",
                timestamp_override=self.now.isoformat(),
                current_time=self.now,
            )

        # 8. Regranting consent never restores previously withdrawn observations
        self.obs_pipeline.grant_consent()
        self.assertEqual(self.obs_pipeline.pending_count, 0)
        self.assertEqual(self.obs_pipeline.export_context_bundle(drain=False), ([], [], None))

    def test_inflight_capture_and_ocr_cannot_reenter_after_withdrawal_and_regrant(self):
        # 7. Deterministic barrier race: withdrawal happens while external OCR is in flight
        entered = threading.Event()
        release = threading.Event()

        class SlowOCR(MockOCRVisionAdapter):
            def extract_text(self, frame):
                entered.set()
                release.wait(timeout=2.0)
                return super().extract_text(frame)

        pipeline = TrustworthyObservationPipeline(
            config=ObservationPipelineConfig(max_age_seconds=300.0),
            capture_adapter=self.capture,
            vision_adapter=SlowOCR(),
        )
        pipeline.grant_consent()
        frame = CapturedFrame(
            frame_id="SYNTH-LIFE-INFLIGHT",
            timestamp=self.now.isoformat(),
            width=1280,
            height=720,
            format="rgb_synthetic",
            data="In-flight synthetic slide data.",
            synthetic=True,
        )
        results = []

        t = threading.Thread(
            target=lambda: results.append(
                pipeline.ingest_frame(
                    frame=frame,
                    source_reference=self.ref,
                    session_id="SESS-LIFE",
                    current_time=self.now,
                )
            )
        )
        t.start()
        self.assertTrue(entered.wait(timeout=2.0))

        # Withdraw AND re-grant consent while OCR is still running
        pipeline.withdraw_consent()
        pipeline.grant_consent()
        release.set()
        t.join(timeout=2.0)

        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].accepted)
        self.assertEqual(results[0].status, "blocked_consent_withdrawn")
        self.assertEqual(pipeline.pending_count, 0)

    def test_pipeline_capture_consent_is_scoped_and_restored(self):
        from w3_context_reasoning.pipeline import ContextReasoningPipeline
        from w3_context_reasoning.schemas import ReasoningRequest

        capture = SyntheticCaptureAdapter(
            config=CaptureConfig(consent_granted=False, sampling_interval_seconds=0.0)
        )
        pipeline = ContextReasoningPipeline(capture_adapter=capture, safe_fallback_on_error=False)
        req = ReasoningRequest(
            request_id="REQ-SCOPED-CONSENT",
            session_id="SESS-SCOPED",
            user_query="What is binary search tree complexity?",
            source_references=[self.ref],
        )

        # Success path restores consent_granted back to False
        res = pipeline.process(req, capture_consent=True, capture_scenario="binary_search_tree")
        self.assertEqual(res.status, "success")
        self.assertFalse(capture.config.consent_granted)

        # Error path (unknown scenario) also restores consent_granted back to False
        with self.assertRaises(ValueError):
            pipeline.process(req, capture_consent=True, capture_scenario="nonexistent_scenario")
        self.assertFalse(capture.config.consent_granted)


if __name__ == "__main__":
    unittest.main()
