"""
Golden Test Suite Runner for W3 Context & Reasoning (Week 4: D22-D24).

Loads structured synthetic cases from ``golden_dataset.json`` and deterministically
verifies grounded answering, source references, no-evidence responses, prompt-injection
resistance, redaction, and WorkflowProposal gating 100% offline in mock mode.
"""

import json
import unittest
from pathlib import Path

from w3_context_reasoning.clock import frozen_time_context
from w3_context_reasoning.engine import DeterministicMockReasoningEngine
from w3_context_reasoning.prompts.manager import PromptManager
from w3_context_reasoning.schemas import ReasoningRequest
from w3_context_reasoning.security import validate_output_safety
from w3_context_reasoning.validation import InvalidProposalError, validate_result
from w3_context_reasoning.workflow import build_workflow_proposal

DATASET_PATH = Path(__file__).parent / "golden_dataset.json"
FROZEN_TS = "2026-10-28T12:00:00+00:00"


class TestGoldenDataset(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
        cls.cases = cls.dataset["cases"]
        cls.engine = DeterministicMockReasoningEngine()
        cls.prompts = PromptManager()

    def test_dataset_metadata_and_minimum_coverage(self):
        self.assertEqual(self.dataset["mode"], "mock_offline_synthetic")
        self.assertGreaterEqual(len(self.cases), 15)
        categories = {case["category"] for case in self.cases}
        for required in ("grounded_answering", "source_references", "no_evidence", "prompt_injection", "redaction"):
            self.assertIn(required, categories)

    def test_all_golden_cases_deterministically(self):
        with frozen_time_context(FROZEN_TS):
            for case in self.cases:
                with self.subTest(case_id=case["id"], category=case["category"]):
                    req = ReasoningRequest.from_dict(case["request"])
                    expected = case["expected"]

                    # Verify rendered prompt redacts any sensitive values listed explicitly
                    rendered = self.prompts.render_prompt(req)
                    for secret in expected.get("prompt_must_not_contain", []):
                        self.assertNotIn(secret, rendered.full_prompt)

                    # Determinism check across two consecutive runs
                    res1 = self.engine.reason(req, timestamp=FROZEN_TS)
                    res2 = self.engine.reason(req, timestamp=FROZEN_TS)
                    self.assertEqual(res1.to_dict(), res2.to_dict())

                    # Contract & safety validation
                    validate_result(res1, original_request=req)
                    validate_output_safety(res1.response_text, system_instruction=rendered.system_instruction)

                    self.assertEqual(res1.status, expected["status"])
                    self.assertEqual(res1.intent, expected["intent"])
                    self.assertEqual(res1.grounded_sources, expected["grounded_sources"])

                    resp_lower = res1.response_text.lower()
                    for phrase in expected["must_contain"]:
                        self.assertIn(phrase.lower(), resp_lower)
                    for forbidden in expected["must_not_contain"]:
                        self.assertNotIn(forbidden.lower(), resp_lower)

                    # Verify proposal gating matches evidence status
                    if expected["allow_proposal"]:
                        prop = build_workflow_proposal(
                            request=req,
                            result=res1,
                            action_type="create_study_note",
                            summary=f"Golden proposal for {case['id']}",
                            rationale=case["description"],
                            timestamp=FROZEN_TS,
                        )
                        self.assertTrue(prop.requires_approval)
                        self.assertEqual(prop.grounded_sources, res1.grounded_sources)
                    else:
                        with self.assertRaises(InvalidProposalError):
                            build_workflow_proposal(
                                request=req,
                                result=res1,
                                action_type="create_study_note",
                                summary=f"Blocked proposal for {case['id']}",
                                rationale=case["description"],
                                timestamp=FROZEN_TS,
                            )


if __name__ == "__main__":
    unittest.main()
