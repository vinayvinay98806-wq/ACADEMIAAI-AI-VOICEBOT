"""
Tests for D19-D20 WorkflowProposal Handoff and Approval Gate.

Covers:
- Valid WorkflowProposal creation and serialization roundtrip.
- Schema, grounding, and requires_approval=True validation.
- Rejection of malformed or ungrounded proposals.
- Handoff success with status='pending_approval' and executed=False.
- Handoff failure handling.
- Explicit approval and rejection workflows with zero automatic execution.
- End-to-end mock reasoning -> WorkflowProposal -> approval gate flow.
"""

import threading
import unittest

from w3_context_reasoning.engine import DeterministicMockReasoningEngine
from w3_context_reasoning.fixtures import create_sample_reasoning_request
from w3_context_reasoning.schemas import ReasoningResult, WorkflowProposal
from w3_context_reasoning.validation import (
    GroundingError,
    InvalidProposalError,
    validate_workflow_proposal,
)
from w3_context_reasoning.workflow import (
    MockWorkflowHandoffAdapter,
    WorkflowHandoffError,
    build_workflow_proposal,
)


class TestWorkflowHandoff(unittest.TestCase):

    def setUp(self):
        self.engine = DeterministicMockReasoningEngine()
        self.request = create_sample_reasoning_request(
            query="What is the key property of a binary search tree?",
            scenario="binary_search_tree",
        )
        self.result = self.engine.reason(self.request)
        self.gate = MockWorkflowHandoffAdapter()

    def test_valid_proposal_creation_and_roundtrip(self):
        proposal = build_workflow_proposal(
            request=self.request,
            result=self.result,
            action_type="create_study_note",
            summary="Save BST ordering property note",
            rationale="Grounded in REF-BST-001 from Chapter 4.",
            parameters={"topic": "Binary Search Trees"},
        )
        self.assertTrue(proposal.requires_approval)
        self.assertEqual(proposal.status, "pending_approval")
        self.assertEqual(proposal.grounded_sources, self.result.grounded_sources)

        roundtrip = WorkflowProposal.from_dict(proposal.to_dict())
        validate_workflow_proposal(roundtrip, original_request=self.request, original_result=self.result)
        self.assertEqual(roundtrip.proposal_id, proposal.proposal_id)

    def test_invalid_proposal_and_no_auto_execute_rejected(self):
        proposal = build_workflow_proposal(
            request=self.request,
            result=self.result,
            action_type="bookmark_reference",
            summary="Bookmark BST reference",
            rationale="Supports exam prep.",
        )

        # Disabling approval gate is forbidden
        proposal.requires_approval = False
        with self.assertRaises(InvalidProposalError):
            self.gate.submit_proposal(proposal, original_request=self.request, original_result=self.result)

        # Unsupported action type rejected
        proposal.requires_approval = True
        proposal.action_type = "delete_database"
        with self.assertRaises(InvalidProposalError):
            validate_workflow_proposal(proposal)

        # Empty grounded_sources rejected
        proposal.action_type = "bookmark_reference"
        proposal.grounded_sources = []
        with self.assertRaises(InvalidProposalError):
            validate_workflow_proposal(proposal)

        # Fabricated source rejected with GroundingError
        proposal.grounded_sources = ["FAKE-SOURCE-001"]
        with self.assertRaises(GroundingError):
            validate_workflow_proposal(proposal, original_request=self.request)

        # Non-success / no-evidence ReasoningResult cannot create a proposal
        no_ev_result = ReasoningResult(
            result_id="RES-NOEV",
            request_id=self.request.request_id,
            status="clarification_needed",
            response_text="No supporting evidence found.",
            grounded_sources=[],
            confidence_score=0.4,
        )
        with self.assertRaises(InvalidProposalError):
            build_workflow_proposal(
                request=self.request,
                result=no_ev_result,
                action_type="create_study_note",
                summary="Should fail",
                rationale="Should fail",
            )

        # Unsafe boolean coercion rejected by from_dict
        with self.assertRaises(TypeError):
            WorkflowProposal.from_dict({
                **proposal.to_dict(),
                "requires_approval": "false",
            })

    def test_handoff_requires_approval_and_never_auto_executes(self):
        proposal = build_workflow_proposal(
            request=self.request,
            result=self.result,
            action_type="schedule_review",
            summary="Schedule BST review session",
            rationale="Grounded in syllabus and textbook.",
        )
        handoff = self.gate.submit_proposal(
            proposal,
            original_request=self.request,
            original_result=self.result,
        )
        self.assertTrue(handoff.accepted)
        self.assertEqual(handoff.status, "pending_approval")
        self.assertTrue(handoff.requires_approval)
        self.assertFalse(handoff.executed)

        # Duplicate submission rejected
        with self.assertRaises(WorkflowHandoffError):
            self.gate.submit_proposal(proposal)

        # Explicit approval transitions status but still never executes in W3
        approved = self.gate.approve_proposal(
            proposal.proposal_id,
            approver_id="instructor_01",
            notes="Verified accurate.",
        )
        self.assertTrue(approved.accepted)
        self.assertEqual(approved.status, "approved")
        self.assertFalse(approved.executed)
        self.assertEqual(approved.reviewed_by, "instructor_01")

        # Cannot reject an already-approved proposal
        with self.assertRaises(WorkflowHandoffError):
            self.gate.reject_proposal(proposal.proposal_id, approver_id="instructor_01", reason="too late")

    def test_handoff_rejection_and_simulated_failure_paths(self):
        proposal = build_workflow_proposal(
            request=self.request,
            result=self.result,
            action_type="flag_for_instructor",
            summary="Flag BST question for instructor",
            rationale="Student asked follow-up on degenerate trees.",
        )
        self.gate.submit_proposal(proposal)
        rejected = self.gate.reject_proposal(
            proposal.proposal_id,
            approver_id="instructor_02",
            reason="Already covered in lecture notes.",
        )
        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.status, "rejected")
        self.assertFalse(rejected.executed)

        failing_gate = MockWorkflowHandoffAdapter(force_failure=True)
        failed = failing_gate.submit_proposal(proposal)
        self.assertFalse(failed.accepted)
        self.assertEqual(failed.status, "failed")
        self.assertFalse(failed.executed)

    def test_strict_identifier_length_and_text_validation(self):
        proposal = build_workflow_proposal(
            request=self.request,
            result=self.result,
            action_type="create_study_note",
            summary="Save BST note",
            rationale="Grounded in REF-BST-001.",
        )
        # Bad proposal_id in builder
        for bad_id in ("", "bad id with spaces", "../escape", "A" * 129):
            with self.subTest(bad_proposal_id=bad_id):
                with self.assertRaises(InvalidProposalError):
                    build_workflow_proposal(
                        request=self.request,
                        result=self.result,
                        action_type="create_study_note",
                        summary="Save BST note",
                        rationale="Grounded in REF-BST-001.",
                        proposal_id=bad_id,
                    )

        self.gate.submit_proposal(proposal)

        # Bad approver_id / notes / reason
        for bad_approver in ("", "user name", "a;drop", "u" * 129):
            with self.subTest(bad_approver=bad_approver):
                with self.assertRaises(WorkflowHandoffError):
                    self.gate.approve_proposal(proposal.proposal_id, approver_id=bad_approver)

        with self.assertRaises(WorkflowHandoffError):
            self.gate.approve_proposal(proposal.proposal_id, approver_id="mod_1", notes="x" * 1001)
        with self.assertRaises(WorkflowHandoffError):
            self.gate.approve_proposal(proposal.proposal_id, approver_id="mod_1", notes="ok\x00bad")
        with self.assertRaises(WorkflowHandoffError):
            self.gate.reject_proposal(proposal.proposal_id, approver_id="mod_1", reason="r" * 1001)
        with self.assertRaises(WorkflowHandoffError):
            self.gate.reject_proposal(proposal.proposal_id, approver_id="mod_1", reason="bad\x00reason")

    def test_malformed_metadata_and_defensive_history_copy(self):
        proposal = build_workflow_proposal(
            request=self.request,
            result=self.result,
            action_type="bookmark_reference",
            summary="Bookmark BST slide",
            rationale="Grounded in REF-BST-001.",
            metadata={"nested": {"k": "v"}},
        )
        # Malformed metadata / parameters rejected
        bad_meta = WorkflowProposal.from_dict(proposal.to_dict())
        bad_meta.metadata = "not-a-dict"  # type: ignore[assignment]
        with self.assertRaises(InvalidProposalError):
            self.gate.submit_proposal(bad_meta)

        bad_params = WorkflowProposal.from_dict(proposal.to_dict())
        bad_params.parameters = ["not", "dict"]  # type: ignore[assignment]
        with self.assertRaises(InvalidProposalError):
            self.gate.submit_proposal(bad_params)

        res = self.gate.submit_proposal(proposal)
        # Mutate returned result & proposal dicts -> internal storage unchanged
        res.audit_trail.append("TAMPERED")
        proposal.metadata["nested"]["k"] = "tampered"
        stored = self.gate.proposals[proposal.proposal_id]
        self.assertEqual(stored.metadata["nested"]["k"], "v")
        hist = self.gate.history
        self.assertNotIn("TAMPERED", hist[0].audit_trail)
        hist[0].audit_trail.append("HIST_TAMPERED")
        self.assertNotIn("HIST_TAMPERED", self.gate.history[0].audit_trail)

    def test_concurrent_approve_and_reject_mutually_exclusive(self):
        proposal = build_workflow_proposal(
            request=self.request,
            result=self.result,
            action_type="schedule_review",
            summary="Schedule review",
            rationale="Grounded in REF-BST-001.",
        )
        self.gate.submit_proposal(proposal)

        barrier = threading.Barrier(2)
        successes = []
        errors = []
        result_lock = threading.Lock()

        def try_approve():
            barrier.wait(timeout=2.0)
            try:
                out = self.gate.approve_proposal(proposal.proposal_id, approver_id="approver_A")
                with result_lock:
                    successes.append(out)
            except WorkflowHandoffError as exc:
                with result_lock:
                    errors.append(exc)

        def try_reject():
            barrier.wait(timeout=2.0)
            try:
                out = self.gate.reject_proposal(
                    proposal.proposal_id,
                    approver_id="approver_B",
                    reason="Not needed now.",
                )
                with result_lock:
                    successes.append(out)
            except WorkflowHandoffError as exc:
                with result_lock:
                    errors.append(exc)

        t1 = threading.Thread(target=try_approve)
        t2 = threading.Thread(target=try_reject)
        t1.start()
        t2.start()
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertFalse(successes[0].executed)
        self.assertIn(successes[0].status, {"approved", "rejected"})
        for entry in self.gate.history:
            self.assertFalse(entry.executed)


if __name__ == "__main__":
    unittest.main()
