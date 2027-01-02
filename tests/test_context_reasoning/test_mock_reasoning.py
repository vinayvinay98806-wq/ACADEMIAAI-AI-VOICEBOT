"""
Tests for DeterministicMockReasoningEngine.
Verifies determinism, grounding, edge cases, and 100% offline execution.
"""

import unittest
from w3_context_reasoning.clock import frozen_time_context, parse_iso_timestamp
from w3_context_reasoning.engine import DeterministicMockReasoningEngine
from w3_context_reasoning.fixtures import (
    create_sample_reasoning_request,
    create_synthetic_screen_context,
    create_sample_source_references,
    create_sample_context_items,
)
from w3_context_reasoning.schemas import ReasoningRequest, ScreenContext, SourceReference
from w3_context_reasoning.validation import InvalidRequestError, InvalidResultError


class TestDeterministicMockReasoning(unittest.TestCase):

    def setUp(self):
        self.engine = DeterministicMockReasoningEngine()

    def test_deterministic_output_identity(self):
        """Calling reason() twice with identical input produces identical outputs."""
        req1 = create_sample_reasoning_request(
            query="What is the property of a binary search tree?",
            scenario="binary_search_tree",
        )
        # Duplicate with same request_id for determinism check
        req2 = ReasoningRequest.from_dict(req1.to_dict())

        res1 = self.engine.reason(req1)
        res2 = self.engine.reason(req2)

        self.assertEqual(res1.status, res2.status)
        self.assertEqual(res1.response_text, res2.response_text)
        self.assertEqual(res1.grounded_sources, res2.grounded_sources)
        self.assertEqual(res1.confidence_score, res2.confidence_score)
        self.assertEqual(res1.intent, res2.intent)
        self.assertEqual(res1.reasoning_steps, res2.reasoning_steps)

    def test_grounding_bst_concept_query(self):
        """BST query grounds in REF-BST-001 and classifies as explain_concept."""
        req = create_sample_reasoning_request(
            query="Explain the ordering property of a binary search tree",
            scenario="binary_search_tree",
        )
        res = self.engine.reason(req)

        self.assertEqual(res.status, "success")
        self.assertEqual(res.intent, "explain_concept")
        self.assertIn("REF-BST-001", res.grounded_sources)
        self.assertIn("left subtree", res.response_text.lower())
        self.assertGreaterEqual(res.confidence_score, 0.90)

    def test_grounding_code_debugging_query(self):
        """Code debugging query grounds in REF-REC-002 and classifies as debug_code."""
        req = create_sample_reasoning_request(
            query="Help me debug my factorial recursion error and crash",
            scenario="recursion_debug",
        )
        res = self.engine.reason(req)

        self.assertEqual(res.status, "success")
        self.assertEqual(res.intent, "debug_code")
        self.assertIn("REF-REC-002", res.grounded_sources)
        self.assertIn("base case", res.response_text.lower())

    def test_grounding_syllabus_query(self):
        """Syllabus query grounds in REF-SYL-003 and classifies as academic_advising."""
        req = create_sample_reasoning_request(
            query="When is the midterm exam scheduled and what does it cover?",
            scenario="course_syllabus",
        )
        res = self.engine.reason(req)

        self.assertEqual(res.status, "success")
        self.assertEqual(res.intent, "academic_advising")
        self.assertIn("REF-SYL-003", res.grounded_sources)
        self.assertIn("week 5", res.response_text.lower())

    def test_edge_case_unresolvable_query_returns_clarification(self):
        """Queries completely unrelated to provided sources gracefully return clarification_needed."""
        req = create_sample_reasoning_request(
            query="How do I bake sourdough bread?",
            scenario="binary_search_tree",
        )
        res = self.engine.reason(req)

        self.assertEqual(res.status, "clarification_needed")
        self.assertEqual(res.grounded_sources, [])
        self.assertLess(res.confidence_score, 0.50)
        self.assertIn("clarification", res.response_text.lower())

    def test_edge_case_empty_source_references(self):
        """Requests with empty references do not crash and handle gracefully."""
        req = ReasoningRequest(
            request_id="REQ-EMPTY-REFS-01",
            session_id="SESS-01",
            user_query="Explain avl tree rotations",
            source_references=[],
            context_items=[],
        )
        res = self.engine.reason(req)
        self.assertEqual(res.status, "clarification_needed")
        self.assertEqual(res.grounded_sources, [])

    def test_full_result_determinism_with_frozen_timestamp(self):
        """Full serialized ReasoningResult is identical across runs with frozen clock."""
        frozen_ts = "2026-11-01T09:15:30+00:00"
        with frozen_time_context(frozen_ts):
            req1 = create_sample_reasoning_request(
                query="What is the property of a binary search tree?",
                scenario="binary_search_tree",
                timestamp=frozen_ts,
            )
            req2 = ReasoningRequest.from_dict(req1.to_dict())
            res1 = self.engine.reason(req1)
            res2 = self.engine.reason(req2)

        self.assertEqual(res1.created_at, frozen_ts)
        self.assertEqual(res1.to_dict(), res2.to_dict())

    def test_malformed_request_and_unsupported_prompt_version_rejected(self):
        """Malformed requests and unsupported prompt versions fail explicitly."""
        bad_req = create_sample_reasoning_request(query="   ")
        with self.assertRaises(InvalidRequestError):
            self.engine.reason(bad_req)

        live_req = create_sample_reasoning_request(query="Explain BST")
        live_req.screen_context = ScreenContext(capture_enabled=True, synthetic=False)
        with self.assertRaises(InvalidRequestError):
            self.engine.reason(live_req)

        bad_ver_req = create_sample_reasoning_request(query="Explain BST", prompt_version="v99")
        with self.assertRaises(FileNotFoundError):
            self.engine.reason(bad_ver_req)

    def test_empty_context_and_no_unsupported_grounding(self):
        """Empty context returns clarification_needed; missing frame_id is never fabricated."""
        empty_req = ReasoningRequest(
            request_id="REQ-EMPTY-ALL",
            session_id="SESS-01",
            user_query="Explain graph shortest paths",
            screen_context=None,
            context_items=[],
            source_references=[],
        )
        res = self.engine.reason(empty_req)
        self.assertEqual(res.status, "clarification_needed")
        self.assertEqual(res.grounded_sources, [])

        # Screen context with matching OCR text but NO frame_id must not fabricate a grounding ID
        no_frame_id_req = ReasoningRequest(
            request_id="REQ-NO-FRAME-ID",
            session_id="SESS-01",
            user_query="Explain binary search tree",
            screen_context=ScreenContext(
                capture_enabled=False,
                synthetic=True,
                frame_id=None,
                ocr_extracted_text="Binary search tree lookup complexity",
            ),
            source_references=[],
        )
        res2 = self.engine.reason(no_frame_id_req)
        self.assertEqual(res2.status, "clarification_needed")
        self.assertEqual(res2.grounded_sources, [])

    def test_duplicate_frame_and_source_id_deduplicated(self):
        """When screen frame_id matches a source_reference source_id, grounded_sources has no duplicates."""
        req = ReasoningRequest(
            request_id="REQ-DEDUP-01",
            session_id="SESS-01",
            user_query="Explain binary search tree",
            screen_context=ScreenContext(
                capture_enabled=False,
                synthetic=True,
                frame_id="SAME-ID",
                ocr_extracted_text="Binary search tree properties",
            ),
            source_references=[
                SourceReference(
                    source_id="SAME-ID",
                    title="BST Slide",
                    snippet="Binary search tree ordering property.",
                )
            ],
        )
        res = self.engine.reason(req)
        self.assertEqual(res.status, "success")
        self.assertEqual(res.grounded_sources, ["SAME-ID"])

    def test_invalid_timestamp_override_fails_result_validation(self):
        """Invalid timestamp override fails strict output validation before returning."""
        req = create_sample_reasoning_request(query="Explain binary search tree")
        with self.assertRaises(InvalidResultError):
            self.engine.reason(req, timestamp="not-a-timestamp")
        with self.assertRaises(InvalidResultError):
            self.engine.reason(req, timestamp="")

    def test_parse_iso_timestamp_edge_cases(self):
        """parse_iso_timestamp rejects empty/non-string input and parses trailing Z/z."""
        with self.assertRaises(ValueError):
            parse_iso_timestamp("")
        with self.assertRaises(ValueError):
            parse_iso_timestamp(12345)  # type: ignore[arg-type]
        dt_z = parse_iso_timestamp("2026-10-28T12:00:00z")
        self.assertEqual(dt_z.isoformat(), "2026-10-28T12:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
