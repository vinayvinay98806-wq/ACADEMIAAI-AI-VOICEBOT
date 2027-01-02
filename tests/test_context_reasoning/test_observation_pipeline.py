"""
Tests for D15-D16 Trustworthy Observation Pipeline.

Covers:
- Valid observation creation and serialization roundtrip.
- Timestamp validation and boundary timestamps.
- SourceReference provenance validation and preservation.
- Stale observation rejection (exact boundary retained, 1s older dropped).
- Deterministic duplicate frame and content fingerprint rejection.
- Safe UTC timestamp ordering when draining observations.
- Consent withdrawal immediately stopping capture and clearing pending observations.
- Preventing previously queued observations from being processed after withdrawal.
- Malformed inputs and ObservationPipelineConfig validation.
"""

import threading
import unittest
from datetime import datetime, timedelta, timezone

from w3_context_reasoning.capture import (
    CaptureConfig,
    CapturedFrame,
    CaptureConsentError,
    SyntheticCaptureAdapter,
)
from w3_context_reasoning.observations import (
    ObservationPipelineConfig,
    TrustworthyObservationPipeline,
    compute_content_fingerprint,
)
from w3_context_reasoning.schemas import (
    ContextItem,
    Observation,
    ScreenContext,
    SourceReference,
)
from w3_context_reasoning.validation import (
    InvalidObservationError,
    validate_observation,
)


class TestObservationPipeline(unittest.TestCase):

    def setUp(self):
        self.now = datetime(2026, 10, 28, 12, 0, 0, tzinfo=timezone.utc)
        self.ref = SourceReference(
            source_id="REF-SLIDE-07",
            title="Lecture 7: Binary Search Trees",
            snippet="BST average lookup complexity is O(log N).",
            uri_or_path="course_library://slides/lecture7.pdf",
            relevance_score=0.95,
            source_type="slide",
        )
        self.config = ObservationPipelineConfig(
            max_age_seconds=300.0,
            allow_future_skew_seconds=10.0,
            max_pending_observations=5,
            deduplicate_by_frame_id=True,
            deduplicate_by_content=True,
        )
        self.capture = SyntheticCaptureAdapter(
            config=CaptureConfig(consent_granted=False, sampling_interval_seconds=0.0)
        )
        self.pipeline = TrustworthyObservationPipeline(
            config=self.config,
            capture_adapter=self.capture,
        )

    def _make_obs(
        self,
        obs_id: str = "OBS-001",
        content: str = "BST average lookup complexity is O(log N).",
        ts: str | None = None,
        frame_id: str | None = "SYNTH-F-001",
        source_ref: SourceReference | None = None,
        untrusted: bool = True,
    ) -> Observation:
        ts_val = ts if ts is not None else self.now.isoformat()
        ref = source_ref if source_ref is not None else self.ref
        return Observation(
            observation_id=obs_id,
            session_id="SESS-W3-001",
            timestamp=ts_val,
            context_item=ContextItem(
                item_id=f"CTX-{obs_id}",
                content=content,
                category="screen_observation",
                timestamp=ts_val,
                untrusted=True,
            ),
            source_reference=ref,
            screen_context=ScreenContext(
                capture_enabled=True,
                frame_id=frame_id,
                timestamp=ts_val,
                ocr_extracted_text=content,
                synthetic=True,
            ) if frame_id is not None else None,
            frame_id=frame_id,
            untrusted=untrusted,
        )

    def test_valid_observation_creation_roundtrip_and_provenance(self):
        obs = self._make_obs()
        validate_observation(obs)

        roundtrip = Observation.from_dict(obs.to_dict())
        self.assertEqual(roundtrip.observation_id, obs.observation_id)
        self.assertEqual(roundtrip.source_reference.source_id, "REF-SLIDE-07")
        self.assertEqual(roundtrip.source_reference.uri_or_path, self.ref.uri_or_path)
        self.assertTrue(roundtrip.untrusted)

        self.pipeline.grant_consent()
        res = self.pipeline.ingest_observation(obs, current_time=self.now)
        self.assertTrue(res.accepted)
        self.assertEqual(res.status, "accepted")

        items, refs, screen = self.pipeline.export_context_bundle(drain=True)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0].source_id, "REF-SLIDE-07")
        self.assertIsNotNone(screen)
        self.assertEqual(screen.frame_id, "SYNTH-F-001")

    def test_timestamp_validation_and_malformed_inputs(self):
        self.pipeline.grant_consent()

        for bad_ts in ("", "   ", "2026-10-28", "2026-10-28T12:00:00", "not-a-date"):
            with self.subTest(bad_ts=bad_ts):
                bad_obs = self._make_obs(obs_id=f"OBS-BAD-{len(bad_ts)}", ts=bad_ts)
                res = self.pipeline.ingest_observation(bad_obs, current_time=self.now)
                self.assertFalse(res.accepted)
                self.assertEqual(res.status, "rejected_malformed")

        # Non-Observation object rejected
        res_obj = self.pipeline.ingest_observation({"bad": True}, current_time=self.now)  # type: ignore[arg-type]
        self.assertFalse(res_obj.accepted)
        self.assertEqual(res_obj.status, "rejected_malformed")

        # untrusted=False is forbidden on Observation
        trusted_obs = self._make_obs(obs_id="OBS-TRUSTED", untrusted=False)
        res_trusted = self.pipeline.ingest_observation(trusted_obs, current_time=self.now)
        self.assertFalse(res_trusted.accepted)
        self.assertEqual(res_trusted.status, "rejected_malformed")

        # Missing / invalid SourceReference fields rejected
        bad_ref = SourceReference(source_id="  ", title="T", snippet="S")
        bad_src_obs = self._make_obs(obs_id="OBS-BAD-SRC", source_ref=bad_ref)
        res_src = self.pipeline.ingest_observation(bad_src_obs, current_time=self.now)
        self.assertFalse(res_src.accepted)
        self.assertEqual(res_src.status, "rejected_malformed")

        # Mismatched observation.frame_id and screen_context.frame_id rejected
        mismatch_obs = self._make_obs(obs_id="OBS-MISMATCH", frame_id="FRAME-A")
        mismatch_obs.screen_context.frame_id = "FRAME-B"
        with self.assertRaises(InvalidObservationError):
            validate_observation(mismatch_obs)

    def test_stale_and_future_boundary_timestamps(self):
        self.pipeline.grant_consent()

        exact_stale_limit = (self.now - timedelta(seconds=300)).isoformat()
        one_sec_stale = (self.now - timedelta(seconds=301)).isoformat()
        exact_future_limit = (self.now + timedelta(seconds=10)).isoformat()
        one_sec_future = (self.now + timedelta(seconds=11)).isoformat()

        r1 = self.pipeline.ingest_observation(
            self._make_obs("OBS-EXACT-AGE", content="unique alpha", ts=exact_stale_limit, frame_id="F1"),
            current_time=self.now,
        )
        self.assertTrue(r1.accepted)

        r2 = self.pipeline.ingest_observation(
            self._make_obs("OBS-STALE", content="unique beta", ts=one_sec_stale, frame_id="F2"),
            current_time=self.now,
        )
        self.assertFalse(r2.accepted)
        self.assertEqual(r2.status, "dropped_stale")

        r3 = self.pipeline.ingest_observation(
            self._make_obs("OBS-EXACT-FUTURE", content="unique gamma", ts=exact_future_limit, frame_id="F3"),
            current_time=self.now,
        )
        self.assertTrue(r3.accepted)

        r4 = self.pipeline.ingest_observation(
            self._make_obs("OBS-TOO-FUTURE", content="unique delta", ts=one_sec_future, frame_id="F4"),
            current_time=self.now,
        )
        self.assertFalse(r4.accepted)
        self.assertEqual(r4.status, "rejected_malformed")

    def test_deterministic_duplicate_frame_and_content_detection(self):
        self.pipeline.grant_consent()

        fp1 = compute_content_fingerprint("  Hello   BST World  ", source_id="REF-SLIDE-07")
        fp2 = compute_content_fingerprint("hello bst world", source_id="ref-slide-07")
        self.assertEqual(fp1, fp2)

        r1 = self.pipeline.ingest_observation(
            self._make_obs("OBS-1", content="Hello BST World", frame_id="FRAME-DUP"),
            current_time=self.now,
        )
        self.assertTrue(r1.accepted)

        # Same frame_id with different content -> dropped_duplicate_frame
        r2 = self.pipeline.ingest_observation(
            self._make_obs("OBS-2", content="Completely different content", frame_id="FRAME-DUP"),
            current_time=self.now,
        )
        self.assertFalse(r2.accepted)
        self.assertEqual(r2.status, "dropped_duplicate_frame")

        # Different frame_id with normalized duplicate content -> dropped_duplicate_content
        r3 = self.pipeline.ingest_observation(
            self._make_obs("OBS-3", content="  hello   bst  world ", frame_id="FRAME-OTHER"),
            current_time=self.now,
        )
        self.assertFalse(r3.accepted)
        self.assertEqual(r3.status, "dropped_duplicate_content")

        # Same observation_id -> dropped_duplicate_id
        r4 = self.pipeline.ingest_observation(
            self._make_obs("OBS-1", content="Another text", frame_id="FRAME-THIRD"),
            current_time=self.now,
        )
        self.assertFalse(r4.accepted)
        self.assertEqual(r4.status, "dropped_duplicate_id")

    def test_deterministic_timestamp_ordering_across_offsets(self):
        self.pipeline.grant_consent()
        ts_late = "2026-10-28T12:00:05+00:00"
        ts_early_offset = "2026-10-28T17:29:50+05:30"  # 11:59:50Z
        ts_mid = "2026-10-28T12:00:00Z"

        self.pipeline.ingest_observation(
            self._make_obs("OBS-LATE", content="late item", ts=ts_late, frame_id="FL"),
            current_time=self.now + timedelta(seconds=10),
        )
        self.pipeline.ingest_observation(
            self._make_obs("OBS-MID", content="mid item", ts=ts_mid, frame_id="FM"),
            current_time=self.now + timedelta(seconds=10),
        )
        self.pipeline.ingest_observation(
            self._make_obs("OBS-EARLY", content="early item", ts=ts_early_offset, frame_id="FE"),
            current_time=self.now + timedelta(seconds=10),
        )

        ordered = self.pipeline.drain_observations()
        self.assertEqual([o.observation_id for o in ordered], ["OBS-EARLY", "OBS-MID", "OBS-LATE"])

    def test_consent_withdrawal_stops_capture_and_clears_pending_queue(self):
        # Default consent is False
        self.assertFalse(self.pipeline.consent_granted)
        blocked = self.pipeline.ingest_observation(self._make_obs(), current_time=self.now)
        self.assertFalse(blocked.accepted)
        self.assertEqual(blocked.status, "blocked_consent_withdrawn")

        with self.assertRaises(CaptureConsentError):
            self.pipeline.capture_and_observe(
                source_reference=self.ref,
                session_id="SESS-W3-001",
                scenario="binary_search_tree",
                timestamp_override=self.now.isoformat(),
                current_time=self.now,
            )

        # Grant consent, queue two valid observations
        self.pipeline.grant_consent()
        self.assertTrue(self.capture.config.consent_granted)
        cap_res = self.pipeline.capture_and_observe(
            source_reference=self.ref,
            session_id="SESS-W3-001",
            scenario="binary_search_tree",
            timestamp_override=self.now.isoformat(),
            current_time=self.now,
        )
        self.assertTrue(cap_res.accepted)
        self.pipeline.ingest_observation(
            self._make_obs("OBS-QUEUED-2", content="queued note two", frame_id="F-Q2"),
            current_time=self.now,
        )
        self.assertEqual(self.pipeline.pending_count, 2)

        # Withdraw consent -> capture stopped, pending cleared, drain blocked
        cleared = self.pipeline.withdraw_consent()
        self.assertEqual(cleared, 2)
        self.assertFalse(self.pipeline.consent_granted)
        self.assertFalse(self.capture.config.consent_granted)
        self.assertEqual(self.pipeline.pending_count, 0)
        self.assertEqual(self.pipeline.cleared_on_withdrawal_count, 2)
        self.assertEqual(self.pipeline.drain_observations(), [])
        self.assertEqual(self.pipeline.export_context_bundle(drain=True), ([], [], None))

        # Capture after withdrawal fails with CaptureConsentError
        with self.assertRaises(CaptureConsentError):
            self.pipeline.capture_and_observe(
                source_reference=self.ref,
                session_id="SESS-W3-001",
                scenario="binary_search_tree",
                timestamp_override=self.now.isoformat(),
                current_time=self.now,
            )

    def test_empty_frame_ocr_and_config_validation(self):
        self.pipeline.grant_consent()
        empty_frame = CapturedFrame(
            frame_id="EMPTY-001",
            timestamp=self.now.isoformat(),
            width=640,
            height=480,
            format="rgb_synthetic",
            data="   \n  ",
            synthetic=True,
        )
        res = self.pipeline.ingest_frame(
            frame=empty_frame,
            source_reference=self.ref,
            session_id="SESS-01",
            current_time=self.now,
        )
        self.assertFalse(res.accepted)
        self.assertEqual(res.status, "rejected_malformed")

        for bad_kw in (
            {"max_age_seconds": -1.0},
            {"max_age_seconds": True},
            {"allow_future_skew_seconds": float("nan")},
            {"max_pending_observations": 0},
            {"deduplicate_by_frame_id": "true"},
        ):
            with self.subTest(bad_kw=bad_kw):
                with self.assertRaises(ValueError):
                    ObservationPipelineConfig(**bad_kw)

    def test_observation_from_dict_rejects_malformed_types(self):
        with self.assertRaises(TypeError):
            Observation.from_dict("bad")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            Observation.from_dict({"observation_id": "O1", "session_id": "S1", "timestamp": self.now.isoformat()})

    def test_caller_supplied_fingerprint_mismatch_rejected(self):
        self.pipeline.grant_consent()
        valid_fp = compute_content_fingerprint(
            "BST average lookup complexity is O(log N).",
            source_id=self.ref.source_id,
        )

        # Wrong digest rejected
        bad_obs = self._make_obs(obs_id="OBS-BAD-FP", frame_id="F-FP-1")
        bad_obs.content_fingerprint = "0" * 64
        res_bad = self.pipeline.ingest_observation(bad_obs, current_time=self.now)
        self.assertFalse(res_bad.accepted)
        self.assertEqual(res_bad.status, "rejected_malformed")
        self.assertIn("fingerprint mismatch", res_bad.reason.lower())

        # Uppercase digest rejected (strict recomputed lowercase hex match)
        upper_obs = self._make_obs(obs_id="OBS-UPPER-FP", frame_id="F-FP-2")
        upper_obs.content_fingerprint = valid_fp.upper()
        res_upper = self.pipeline.ingest_observation(upper_obs, current_time=self.now)
        self.assertFalse(res_upper.accepted)
        self.assertEqual(res_upper.status, "rejected_malformed")

        # Matching digest accepted and verified
        ok_obs = self._make_obs(obs_id="OBS-OK-FP", frame_id="F-FP-3")
        ok_obs.content_fingerprint = valid_fp
        res_ok = self.pipeline.ingest_observation(ok_obs, current_time=self.now)
        self.assertTrue(res_ok.accepted)
        self.assertEqual(res_ok.observation.content_fingerprint, valid_fp)

    def test_mutation_safety_on_ingest_and_export(self):
        self.pipeline.grant_consent()
        obs = self._make_obs(obs_id="OBS-MUT-1", content="Immutable content", frame_id="F-MUT-1")
        obs.metadata["nested"] = {"k": "original"}

        res = self.pipeline.ingest_observation(obs, current_time=self.now)
        self.assertTrue(res.accepted)

        # Mutate caller's input object and returned result copy
        obs.context_item.content = "TAMPERED"
        obs.metadata["nested"]["k"] = "tampered"
        res.observation.context_item.content = "RESULT_TAMPERED"

        ordered = self.pipeline.get_ordered_observations()
        self.assertEqual(ordered[0].context_item.content, "Immutable content")
        self.assertEqual(ordered[0].metadata["nested"]["k"], "original")

        # Mutate ordered copy & exported bundle
        ordered[0].context_item.content = "ORDERED_TAMPERED"
        items, refs, screen = self.pipeline.export_context_bundle(drain=False)
        items[0].content = "EXPORT_ITEM_TAMPERED"
        refs[0].title = "EXPORT_REF_TAMPERED"
        screen.ocr_extracted_text = "EXPORT_SCREEN_TAMPERED"

        # Internal state remains completely untouched
        final = self.pipeline.drain_observations()
        self.assertEqual(final[0].context_item.content, "Immutable content")
        self.assertEqual(final[0].source_reference.title, self.ref.title)
        self.assertEqual(final[0].screen_context.ocr_extracted_text, "Immutable content")

    def test_capacity_rejection_does_not_pollute_dedup_state(self):
        small_pipeline = TrustworthyObservationPipeline(
            config=ObservationPipelineConfig(max_age_seconds=300.0, max_pending_observations=1)
        )
        small_pipeline.grant_consent()

        r1 = small_pipeline.ingest_observation(
            self._make_obs("OBS-CAP-1", content="first note", frame_id="F-CAP-1"),
            current_time=self.now,
        )
        self.assertTrue(r1.accepted)

        # Queue full -> rejected, must NOT poison dedup sets
        r2 = small_pipeline.ingest_observation(
            self._make_obs("OBS-CAP-2", content="second note", frame_id="F-CAP-2"),
            current_time=self.now,
        )
        self.assertFalse(r2.accepted)
        self.assertEqual(r2.status, "dropped_capacity")

        # After draining queue, OBS-CAP-2 must be accepted cleanly
        self.assertEqual(len(small_pipeline.drain_observations()), 1)
        r3 = small_pipeline.ingest_observation(
            self._make_obs("OBS-CAP-2", content="second note", frame_id="F-CAP-2"),
            current_time=self.now,
        )
        self.assertTrue(r3.accepted)

    def test_consent_withdrawal_and_regrant_resets_dedup_cleanly(self):
        self.pipeline.grant_consent()
        obs = self._make_obs("OBS-REGRANT", content="regrant content", frame_id="F-REGRANT")
        self.assertTrue(self.pipeline.ingest_observation(obs, current_time=self.now).accepted)
        self.assertEqual(self.pipeline.withdraw_consent(), 1)

        # Re-grant starts a fresh epoch with cleared dedup state
        self.pipeline.grant_consent()
        self.assertEqual(self.pipeline.drain_observations(), [])
        self.assertTrue(self.pipeline.ingest_observation(obs, current_time=self.now).accepted)

    def test_concurrent_withdrawal_racing_with_capture_discards_stale_frame(self):
        entered_capture = threading.Event()
        allow_capture_return = threading.Event()

        class BlockingCaptureAdapter(SyntheticCaptureAdapter):
            def capture(self, **kwargs):
                entered_capture.set()
                allow_capture_return.wait(timeout=2.0)
                return CapturedFrame(
                    frame_id="SYNTH-RACE-001",
                    timestamp=kwargs["timestamp_override"],
                    width=1280,
                    height=720,
                    format="rgb_synthetic",
                    data="Pre-withdrawal BST slide content.",
                    synthetic=True,
                )

        race_capture = BlockingCaptureAdapter(
            config=CaptureConfig(consent_granted=False, sampling_interval_seconds=0.0)
        )
        race_pipeline = TrustworthyObservationPipeline(
            config=self.config,
            capture_adapter=race_capture,
        )
        race_pipeline.grant_consent()

        outcome = []

        def worker():
            res = race_pipeline.capture_and_observe(
                source_reference=self.ref,
                session_id="SESS-RACE",
                timestamp_override=self.now.isoformat(),
                current_time=self.now,
            )
            outcome.append(res)

        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(entered_capture.wait(timeout=2.0))

        # Withdraw consent AND even re-grant before the slow pre-withdrawal capture returns
        race_pipeline.withdraw_consent()
        race_pipeline.grant_consent()
        allow_capture_return.set()
        t.join(timeout=2.0)

        self.assertEqual(len(outcome), 1)
        self.assertFalse(outcome[0].accepted)
        self.assertEqual(outcome[0].status, "blocked_consent_withdrawn")
        self.assertEqual(race_pipeline.pending_count, 0)

    def test_concurrent_withdrawal_racing_with_ingestion_ocr_discards_frame(self):
        from w3_context_reasoning.vision import MockOCRVisionAdapter

        entered_ocr = threading.Event()
        allow_ocr_return = threading.Event()

        class BlockingOCR(MockOCRVisionAdapter):
            def extract_text(self, frame):
                entered_ocr.set()
                allow_ocr_return.wait(timeout=2.0)
                return super().extract_text(frame)

        ocr_pipeline = TrustworthyObservationPipeline(
            config=self.config,
            vision_adapter=BlockingOCR(),
        )
        ocr_pipeline.grant_consent()
        frame = CapturedFrame(
            frame_id="SYNTH-OCR-RACE",
            timestamp=self.now.isoformat(),
            width=1280,
            height=720,
            format="rgb_synthetic",
            data="In-flight OCR BST note.",
            synthetic=True,
        )

        outcome = []

        def worker():
            outcome.append(
                ocr_pipeline.ingest_frame(
                    frame=frame,
                    source_reference=self.ref,
                    session_id="SESS-OCR-RACE",
                    current_time=self.now,
                )
            )

        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(entered_ocr.wait(timeout=2.0))

        ocr_pipeline.withdraw_consent()
        allow_ocr_return.set()
        t.join(timeout=2.0)

        self.assertEqual(len(outcome), 1)
        self.assertFalse(outcome[0].accepted)
        self.assertEqual(outcome[0].status, "blocked_consent_withdrawn")
        self.assertEqual(ocr_pipeline.drain_observations(), [])


if __name__ == "__main__":
    unittest.main()
