"""
Policy Matrix Enforcement Test Suite for W4 Agentic Workflow (Week 4).

Explicitly tests and enforces every policy rule (POL-01 through POL-18) documented in
docs/POLICY_MATRIX.md so documentation and runtime enforcement cannot drift.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

_project_root = Path(__file__).resolve().parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

import unittest
from agentic_workflow import (
    ApprovalUIService,
    BackendApprovalState,
    CheckpointNotFoundError,
    IdempotencyStore,
    IllegalStateTransitionError,
    InMemoryCheckpointStore,
    InvalidCheckpointError,
    MockBackendApprovalClient,
    PlanValidationError,
    ToolSpec,
    UIApprovalAction,
    WorkflowCheckpoint,
    WorkflowExecutor,
    WorkflowPlan,
    WorkflowProposalAdapter,
    WorkflowResult,
    WorkflowState,
    WorkflowStateMachine,
    WorkflowStep,
    create_default_registry,
    validate_checkpoint,
)


class TestPolicyMatrixEnforcement(unittest.TestCase):
    """Direct 1:1 verification of POL-01 through POL-18 from docs/POLICY_MATRIX.md."""

    def setUp(self) -> None:
        self.registry = create_default_registry(isolated=True)

    def test_pol_01_to_pol_05_static_plan_and_tool_allowlist_policies(self) -> None:
        """POL-01..POL-05: Missing dep, DAG cycle, execution order, allow-list, schema validation."""
        # POL-01: Missing dependency
        p1 = WorkflowPlan(
            workflow_id="pol-01",
            goal="Missing dep",
            steps=[WorkflowStep(step_id="s1", tool_name="academic_lookup", input_payload={"record_type": "student", "record_id": "S101"}, dependencies=["missing"])],
        )
        # POL-02: DAG cycle
        p2 = WorkflowPlan(
            workflow_id="pol-02",
            goal="Cycle",
            steps=[
                WorkflowStep(step_id="a", tool_name="academic_lookup", input_payload={"record_type": "student", "record_id": "S101"}, dependencies=["b"]),
                WorkflowStep(step_id="b", tool_name="academic_lookup", input_payload={"record_type": "student", "record_id": "S102"}, dependencies=["a"]),
            ],
        )
        # POL-03: Execution order violation
        p3 = WorkflowPlan(
            workflow_id="pol-03",
            goal="Order",
            steps=[
                WorkflowStep(step_id="s2", tool_name="academic_lookup", input_payload={"record_type": "student", "record_id": "S101"}, dependencies=["s1"]),
                WorkflowStep(step_id="s1", tool_name="academic_lookup", input_payload={"record_type": "student", "record_id": "S102"}),
            ],
        )
        # POL-04: Unregistered tool
        p4 = WorkflowPlan(
            workflow_id="pol-04",
            goal="Allow-list",
            steps=[WorkflowStep(step_id="s1", tool_name="shell_exec", input_payload={})],
        )
        # POL-05: Schema mismatch
        p5 = WorkflowPlan(
            workflow_id="pol-05",
            goal="Schema",
            steps=[WorkflowStep(step_id="s1", tool_name="academic_lookup", input_payload={"record_type": "invalid", "record_id": "S101"})],
        )

        for plan in (p1, p2, p3, p4, p5):
            ex = WorkflowExecutor(plan=plan, registry=self.registry)
            res = ex.run()
            self.assertFalse(res.success)
            self.assertEqual(ex.current_state, WorkflowState.FAILED)
        self.assertEqual(self.registry.get_invocation_count("academic_lookup"), 0)

    def test_pol_06_permission_scope_enforcement(self) -> None:
        """POL-06: Caller lacking required_permissions cannot execute tool."""
        plan = WorkflowPlan(
            workflow_id="pol-06",
            goal="Write with read scope",
            steps=[
                WorkflowStep(
                    step_id="s1",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "on_leave", "reason": "Scope test"},
                )
            ],
        )
        ex = WorkflowExecutor(plan=plan, registry=self.registry, authorized_permissions={"academic:read"})
        res = ex.run()
        self.assertFalse(res.success)
        self.assertEqual(ex.current_state, WorkflowState.FAILED)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

    def test_pol_07_to_pol_10_approval_gating_rejection_expiry_and_binding(self) -> None:
        """POL-07..POL-10: Approval gating, rejection, expiry, and target binding."""
        # POL-07 + POL-08: Gated pending -> 0 calls; rejected -> FAILED with 0 calls
        plan_rej = WorkflowPlan(
            workflow_id="pol-07-08",
            goal="Approval gating & rejection",
            steps=[
                WorkflowStep(
                    step_id="s_upd",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "probation", "reason": "Policy test"},
                )
            ],
        )
        ex_rej = WorkflowExecutor(plan=plan_rej, registry=self.registry)
        ex_rej.run()
        self.assertEqual(ex_rej.current_state, WorkflowState.AWAITING_APPROVAL)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)
        ex_rej.submit_approval("s_upd", approved=False, reason="Rejected per POL-08")
        res_rej = ex_rej.run()
        self.assertFalse(res_rej.success)
        self.assertEqual(ex_rej.current_state, WorkflowState.FAILED)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

        # POL-09: Expiry -> FAILED with 0 calls
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        plan_exp = WorkflowPlan(
            workflow_id="pol-09",
            goal="Expired approval",
            steps=[
                WorkflowStep(
                    step_id="s_exp",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "active", "reason": "Expired"},
                    metadata={"approval_expires_at": past},
                )
            ],
        )
        ex_exp = WorkflowExecutor(plan=plan_exp, registry=self.registry)
        res_exp = ex_exp.run()
        self.assertFalse(res_exp.success)
        self.assertEqual(ex_exp.current_state, WorkflowState.FAILED)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

        # POL-10: Target binding via UI request_id mismatch
        ui = ApprovalUIService(auto_resume_on_approve=True)
        plan_bind = WorkflowPlan(
            workflow_id="pol-10",
            goal="Binding enforcement",
            steps=[
                WorkflowStep(
                    step_id="s_bind",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S102", "new_status": "on_leave", "reason": "Bind"},
                )
            ],
        )
        ex_bind = WorkflowExecutor(plan=plan_bind, registry=self.registry)
        ui.register_executor(ex_bind)
        ex_bind.run()
        ui_resp = ui.submit_decision(
            UIApprovalAction(
                workflow_id="pol-10",
                step_id="s_bind",
                decision="APPROVE",
                request_id="apr-wrong-step",
            )
        )
        self.assertFalse(ui_resp.accepted)
        self.assertEqual(ui_resp.error_code, "BINDING_MISMATCH")
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

    def test_pol_11_and_pol_12_retry_idempotency_and_non_idempotent_safety(self) -> None:
        """POL-11 (idempotent bounded <=5) and POL-12 (non-idempotent never retried)."""
        idemp_calls = {"n": 0}
        non_idemp_calls = {"n": 0}

        def idemp_fail(_payload: Dict[str, Any]) -> WorkflowResult:
            idemp_calls["n"] += 1
            return WorkflowResult.fail("Transient read error")

        def non_idemp_fail(_payload: Dict[str, Any]) -> WorkflowResult:
            non_idemp_calls["n"] += 1
            return WorkflowResult.fail("Write failure")

        self.registry.register(ToolSpec(name="idemp_fail", description="Idempotent", is_idempotent=True), idemp_fail)
        self.registry.register(ToolSpec(name="non_idemp_fail", description="Non-idempotent", is_idempotent=False), non_idemp_fail)

        ex1 = WorkflowExecutor(
            plan=WorkflowPlan(workflow_id="pol-11", goal="Bounded retry", steps=[WorkflowStep(step_id="s1", tool_name="idemp_fail", max_retries=8)]),
            registry=self.registry,
        )
        ex1.run()
        self.assertEqual(idemp_calls["n"], 6)

        ex2 = WorkflowExecutor(
            plan=WorkflowPlan(workflow_id="pol-12", goal="No retry", steps=[WorkflowStep(step_id="s1", tool_name="non_idemp_fail", max_retries=5)]),
            registry=self.registry,
        )
        ex2.run()
        self.assertEqual(non_idemp_calls["n"], 1)

    def test_pol_13_to_pol_18_idempotency_fsm_backend_checkpoint_audit_proposal(self) -> None:
        """POL-13..POL-18: Idempotency deduplication, FSM lock, backend authority, checkpoint integrity, audit, proposal."""
        # POL-13: Idempotency deduplication
        idem = IdempotencyStore()
        for wf_id in ("pol-13-a", "pol-13-b"):
            p = WorkflowPlan(
                workflow_id=wf_id,
                goal="Dedup",
                steps=[
                    WorkflowStep(
                        step_id="s_upd",
                        tool_name="student_status_update",
                        input_payload={"student_id": "S101", "new_status": "on_leave", "reason": "Dedup"},
                        metadata={"idempotency_key": "idem-pol-13"},
                    )
                ],
            )
            ex = WorkflowExecutor(plan=p, registry=self.registry, idempotency_store=idem)
            ex.run()
            ex.submit_approval("s_upd", approved=True)
            res = ex.run()
            self.assertTrue(res.success)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 1)

        # POL-14: Terminal FSM lock
        fsm = WorkflowStateMachine(WorkflowState.SUCCEEDED)
        with self.assertRaises(IllegalStateTransitionError):
            fsm.transition_to(WorkflowState.RUNNING)

        # POL-15: Authoritative backend state beats stale local approval
        backend = MockBackendApprovalClient()
        ex_be = WorkflowExecutor(
            plan=WorkflowPlan(
                workflow_id="pol-15",
                goal="Backend authority",
                steps=[WorkflowStep(step_id="s_be", tool_name="student_status_update", input_payload={"student_id": "S102", "new_status": "active", "reason": "BE"})],
            ),
            registry=self.registry,
            backend_approval_client=backend,
        )
        ex_be.run()
        req = ex_be.get_approval_request("s_be")
        assert req is not None
        req.status = "APPROVED"
        backend.seed_state(BackendApprovalState(request_id=req.request_id, workflow_id="pol-15", step_id="s_be", status="REJECTED"))
        res_be = ex_be.run()
        self.assertFalse(res_be.success)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 1)

        # POL-16: Checkpoint checksum tamper rejection & missing checkpoint rejection
        chk_store = InMemoryCheckpointStore()
        with self.assertRaises(CheckpointNotFoundError):
            WorkflowExecutor.from_checkpoint("missing-chk", checkpoint_store=chk_store)
        chk = WorkflowCheckpoint(
            checkpoint_id="chk-pol-16",
            workflow_id="wf-pol-16",
            execution_id="exec-1",
            current_state="paused",
            completed_steps=[],
            pending_steps=["s1"],
            plan_snapshot={"workflow_id": "wf-pol-16", "goal": "g", "steps": [{"step_id": "s1", "tool_name": "academic_lookup", "status": "pending"}]},
        )
        tampered = chk.to_dict()
        tampered["checksum"] = "bad"
        with self.assertRaises(InvalidCheckpointError):
            WorkflowCheckpoint.from_dict(tampered)
        validate_checkpoint(chk)

        # POL-17: Audit & progress trail emitted cleanly
        ex_aud = WorkflowExecutor(
            plan=WorkflowPlan(
                workflow_id="pol-17",
                goal="Audit check",
                steps=[WorkflowStep(step_id="s1", tool_name="academic_lookup", input_payload={"record_type": "student", "record_id": "S101"})],
            ),
            registry=self.registry,
        )
        ex_aud.run()
        history = ex_aud.get_execution_history()
        self.assertGreaterEqual(len(history.audit_records), 2)
        self.assertGreaterEqual(len(history.progress_events), 4)

        # POL-18: Proposal adapter blocks consequential downgrade and unregistered tools
        adapter = WorkflowProposalAdapter(registry=self.registry)
        converted = adapter.validate_and_convert(
            {
                "proposal_id": "pol-18",
                "goal": "Downgrade check",
                "steps": [
                    {
                        "step_id": "s1",
                        "tool_name": "student_status_update",
                        "input_payload": {"student_id": "S101", "new_status": "active", "reason": "POL-18"},
                        "is_consequential": False,
                    }
                ],
            }
        )
        self.assertTrue(converted.get_step("s1").is_consequential)


if __name__ == "__main__":
    unittest.main()
