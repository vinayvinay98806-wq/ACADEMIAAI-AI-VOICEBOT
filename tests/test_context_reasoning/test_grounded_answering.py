"""
Tests for D17-D18 Evidence-Grounded Answering and No-Evidence Behaviour.

Covers:
- Grounded answers with single and multiple supporting sources.
- No-evidence response when supporting references are absent.
- Irrelevant references are never cited.
- Invalid or hallucinated source references rejected with GroundingError.
- Unsupported factual claims blocked by output validation.
- Malformed model output fails fast in MockLLMClient.
- Source provenance preservation through ReasoningResult.
"""

import json
import unittest

from w3_context_reasoning.engine import DeterministicMockReasoningEngine
from w3_context_reasoning.llm_adapter import (
    LLMConfig,
    LLMRequest,
    LLMValidationError,
    MockLLMClient,
)
from w3_context_reasoning.prompts.manager import PromptManager
from w3_context_reasoning.schemas import (
    ReasoningRequest,
    ReasoningResult,
    ScreenContext,
    SourceReference,
)
from w3_context_reasoning.validation import GroundingError, validate_result


class TestGroundedAnswering(unittest.TestCase):

    def setUp(self):
        self.engine = DeterministicMockReasoningEngine()
        self.llm = MockLLMClient(config=LLMConfig(max_retries=1, retry_backoff_seconds=0.0))
        self.prompts = PromptManager()
        self.bst_ref = SourceReference(
            source_id="REF-BST-01",
            title="DSA Chapter 4: Binary Search Trees",
            snippet="In a binary search tree, left keys are smaller and lookup averages O(log n).",
            uri_or_path="course_library://dsa/ch4.pdf",
            relevance_score=0.95,
            source_type="textbook",
        )
        self.bst_slide_ref = SourceReference(
            source_id="REF-BST-SLIDE-02",
            title="Lecture 7: BST Complexity",
            snippet="Binary search tree worst-case lookup is O(n) when degenerate.",
            uri_or_path="course_library://slides/lec7.pdf",
            relevance_score=0.90,
            source_type="slide",
        )
        self.dining_ref = SourceReference(
            source_id="REF-CAMPUS-DINING",
            title="Campus Cafeteria Hours",
            snippet="Lunch is served between 12:00 PM and 2:00 PM daily.",
            relevance_score=0.80,
            source_type="reference",
        )

    def test_single_and_multiple_supporting_sources_preserve_provenance(self):
        req = ReasoningRequest(
            request_id="REQ-MULTI-01",
            session_id="SESS-01",
            user_query="What is the lookup complexity of a binary search tree?",
            source_references=[self.bst_ref, self.bst_slide_ref, self.dining_ref],
        )
        res_engine = self.engine.reason(req)
        self.assertEqual(res_engine.status, "success")
        # REF-BST-SLIDE-02 matches 5 tokens (incl. 'complexity') vs 4 for REF-BST-01
        self.assertEqual(res_engine.grounded_sources, ["REF-BST-SLIDE-02", "REF-BST-01"])
        self.assertNotIn("REF-CAMPUS-DINING", res_engine.grounded_sources)

        rendered = self.prompts.render_prompt(req)
        res_llm = self.llm.generate_reasoning_result(req, rendered)
        self.assertEqual(res_llm.status, "success")
        self.assertEqual(res_llm.grounded_sources, ["REF-BST-SLIDE-02", "REF-BST-01"])
        self.assertNotIn("REF-CAMPUS-DINING", res_llm.grounded_sources)

    def test_irrelevant_evidence_never_cited_and_returns_no_evidence(self):
        req = ReasoningRequest(
            request_id="REQ-IRREL-01",
            session_id="SESS-01",
            user_query="Explain quantum entanglement photon polarization",
            source_references=[self.dining_ref, self.bst_ref],
        )

        res_engine = self.engine.reason(req)
        self.assertEqual(res_engine.status, "clarification_needed")
        self.assertEqual(res_engine.grounded_sources, [])
        self.assertIn("no supporting evidence", res_engine.response_text.lower())

        rendered = self.prompts.render_prompt(req)
        res_llm = self.llm.generate_reasoning_result(req, rendered)
        self.assertEqual(res_llm.status, "clarification_needed")
        self.assertEqual(res_llm.grounded_sources, [])
        self.assertIn("no supporting evidence", res_llm.response_text.lower())

    def test_debug_and_bst_intents_without_evidence_do_not_hallucinate(self):
        for query in (
            "Help me debug my recursion factorial crash",
            "Explain binary search tree complexity",
        ):
            with self.subTest(query=query):
                req = ReasoningRequest(
                    request_id="REQ-NO-EV-01",
                    session_id="SESS-01",
                    user_query=query,
                    source_references=[],
                    screen_context=None,
                )
                rendered = self.prompts.render_prompt(req)
                res_llm = self.llm.generate_reasoning_result(req, rendered)
                self.assertEqual(res_llm.status, "clarification_needed")
                self.assertEqual(res_llm.grounded_sources, [])
                self.assertLess(res_llm.confidence_score, 0.5)

    def test_invalid_source_reference_and_unsupported_claim_rejected(self):
        req = ReasoningRequest(
            request_id="REQ-BAD-CLAIM",
            session_id="SESS-01",
            user_query="What is BST complexity?",
            source_references=[self.bst_ref],
        )
        hallucinated = ReasoningResult(
            result_id="RES-BAD-CLAIM",
            request_id="REQ-BAD-CLAIM",
            status="success",
            response_text="According to an invented textbook, BST lookup is O(1).",
            grounded_sources=["INVENTED-SOURCE-999"],
            confidence_score=0.95,
        )
        with self.assertRaises(GroundingError):
            validate_result(hallucinated, original_request=req)

    def test_malformed_model_output_rejected_before_returning(self):
        class MalformedEvidenceLLM(MockLLMClient):
            def _simulate_raw_generation(self, request, attempt):
                return json.dumps({
                    "result_id": "RES-M1",
                    "request_id": request.request_id,
                    "status": "success",
                    "response_text": "Claim citing nonexistent source",
                    "grounded_sources": ["FAKE-SRC"],
                    "confidence_score": 0.9,
                })

        client = MalformedEvidenceLLM(config=LLMConfig(max_retries=2, retry_backoff_seconds=0.0))
        req = ReasoningRequest(
            request_id="REQ-M1",
            session_id="SESS-01",
            user_query="What is BST?",
            source_references=[self.bst_ref],
        )
        rendered = self.prompts.render_prompt(req)
        llm_req = LLMRequest.from_reasoning_request(req, rendered)
        with self.assertRaises(LLMValidationError):
            client.generate(llm_req)


if __name__ == "__main__":
    unittest.main()
