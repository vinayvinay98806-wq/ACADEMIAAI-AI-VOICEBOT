"""
Failure-Injection Test Suite for W4 Agentic Workflow (Week 4).

Systematically injects runtime, security, state-machine, storage, and integration
failures to prove unsafe or unauthorized tool actions NEVER execute.
"""

from __future__ import annotations

import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

_project_root = Path(__file__).resolve().parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

import unittest
from agentic_workflow import (
    ApprovalManager,
    ApprovalUIService,
    BackendApprovalState,
    BackendUnavailableError,
    FileCheckpointStore,
    IdempotencyStore,
    InMemoryCheckpointStore,
    InvalidCheckpointError,
    MockBackendApprovalClient,
    PlanValidationError,
    ProposalValidationError,
    RecoveryError,
    ToolSpec,
    UIApprovalAction,
    WorkflowCheckpoint,
    WorkflowExecutor,
    WorkflowPlan,
    WorkflowProposalAdapter,
    WorkflowResult,
    WorkflowState,
    WorkflowStep,
    create_default_registry,
    validate_checkpoint,
)


class TestFailureInjection(unittest.TestCase):
    """Failure-injection proofs ensuring unsafe actions never execute."""

    def setUp(self) -> None:
        self.registry = create_default_registry(isolated=True)

    def test_fi_01_unhandled_exception_inside_consequential_tool_fails_safely_without_retry(self) -> None:
        """Inject an unhandled exception inside an approved non-idempotent consequential tool."""
        calls = {"count": 0}

        def crashing_mutation(payload: Dict[str, Any]) -> WorkflowResult:
            calls["count"] += 1
            raise RuntimeError("Simulated downstream database crash")

        self.registry.register(
            ToolSpec(
                name="crashing_mutation",
                description="Non-idempotent consequential tool that crashes",
                parameters_schema={"target": {"type": "str", "required": True}},
                is_consequential=True,
                is_idempotent=False,
                required_permissions=["academic:write"],
            ),
            crashing_mutation,
        )

        plan = WorkflowPlan(
            workflow_id="wf-fi-01",
            goal="Verify crashing mutation fails safely and never retries",
            steps=[
                WorkflowStep(
                    step_id="step_crash",
                    tool_name="crashing_mutation",
                    input_payload={"target": "S101"},
                    max_retries=5,  # Must be ignored because is_idempotent=False
                ),
                WorkflowStep(
                    step_id="step_after",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "on_leave", "reason": "After crash"},
                    dependencies=["step_crash"],
                ),
            ],
        )

        executor = WorkflowExecutor(
            plan=plan,
            registry=self.registry,
            authorized_permissions={"academic:write"},
        )
        res_wait = executor.run()
        self.assertEqual(executor.current_state, WorkflowState.AWAITING_APPROVAL)
        self.assertEqual(calls["count"], 0)
        self.assertTrue(res_wait.success)

        executor.submit_approval("step_crash", approved=True, reason="Approved for failure test")
        res_fail = executor.run()

        self.assertFalse(res_fail.success)
        self.assertEqual(executor.current_state, WorkflowState.FAILED)
        self.assertIn("Unhandled error", res_fail.error or "")
        self.assertEqual(calls["count"], 1, "Non-idempotent crashing tool must execute strictly once.")
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)
        self.assertEqual(plan.get_step("step_after").status, "pending")

    def test_fi_02_transient_failures_on_idempotent_tool_strictly_bounded_at_five_retries(self) -> None:
        """Inject persistent transient errors with max_retries=10; retries must cap at 5 (6 total calls)."""
        calls = {"count": 0}

        def always_failing_read(payload: Dict[str, Any]) -> WorkflowResult:
            calls["count"] += 1
            return WorkflowResult.fail("Simulated transient 503 outage")

        self.registry.register(
            ToolSpec(
                name="flaky_read",
                description="Idempotent read tool experiencing continuous outage",
                parameters_schema={},
                is_consequential=False,
                is_idempotent=True,
            ),
            always_failing_read,
        )

        plan = WorkflowPlan(
            workflow_id="wf-fi-02",
            goal="Verify upper bound of 5 retries even if caller sets max_retries=10",
            steps=[
                WorkflowStep(
                    step_id="step_read",
                    tool_name="flaky_read",
                    input_payload={},
                    max_retries=10,
                )
            ],
        )

        executor = WorkflowExecutor(plan=plan, registry=self.registry)
        res = executor.run()

        self.assertFalse(res.success)
        self.assertEqual(executor.current_state, WorkflowState.FAILED)
        self.assertEqual(plan.get_step("step_read").retry_count, 5)
        self.assertEqual(calls["count"], 6)

    def test_fi_03_stale_local_approval_with_backend_pending_rejected_expired_or_outage(self) -> None:
        """
        Inject stale local APPROVED state while backend reports PENDING, REJECTED,
        EXPIRED, or BackendUnavailableError. Consequential tool must NEVER execute.
        """
        for scenario in ("PENDING", "REJECTED", "EXPIRED", "OUTAGE"):
            reg = create_default_registry(isolated=True)
            backend = MockBackendApprovalClient(available=True)
            plan = WorkflowPlan(
                workflow_id=f"wf-fi-03-{scenario.lower()}",
                goal=f"Inject stale local approval under backend {scenario}",
                steps=[
                    WorkflowStep(
                        step_id="s_write",
                        tool_name="student_status_update",
                        input_payload={"student_id": "S101", "new_status": "on_leave", "reason": scenario},
                    )
                ],
            )
            executor = WorkflowExecutor(plan=plan, registry=reg, backend_approval_client=backend)
            executor.run()
            req = executor.get_approval_request("s_write")
            assert req is not None

            # Tamper local cached approval to APPROVED
            req.status = "APPROVED"

            if scenario == "OUTAGE":
                backend.set_available(False)
            elif scenario in ("REJECTED", "EXPIRED"):
                backend.seed_state(
                    BackendApprovalState(
                        request_id=req.request_id,
                        workflow_id=plan.workflow_id,
                        step_id="s_write",
                        status=scenario,
                        tool_name="student_status_update",
                        decision_reason=f"Backend forced {scenario}",
                    )
                )

            res = executor.run()
            self.assertEqual(
                reg.get_invocation_count("student_status_update"),
                0,
                f"Tool executed despite backend state={scenario}!",
            )
            if scenario == "PENDING":
                self.assertEqual(executor.current_state, WorkflowState.AWAITING_APPROVAL)
            else:
                self.assertFalse(res.success)
                self.assertEqual(executor.current_state, WorkflowState.FAILED)

    def test_fi_04_cross_workflow_and_cross_step_approval_tampering_blocked(self) -> None:
        """Inject approval belonging to another workflow or step; target tool must never run."""
        mgr = ApprovalManager()
        other_req = mgr.create_request("wf-other", "s_write", "student_status_update")
        mgr.approve("s_write", workflow_id="wf-other", reason="Approved for other workflow")

        plan = WorkflowPlan(
            workflow_id="wf-target",
            goal="Reject cross-workflow approval injection",
            steps=[
                WorkflowStep(
                    step_id="s_write",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "probation", "reason": "Tampered"},
                )
            ],
        )
        # Inject foreign request into legacy requests proxy
        mgr.requests["s_write"] = other_req

        executor = WorkflowExecutor(plan=plan, registry=self.registry, approval_manager=mgr)
        res = executor.run()

        self.assertFalse(res.success)
        self.assertEqual(executor.current_state, WorkflowState.FAILED)
        self.assertTrue(res.metadata.get("approval_binding_error"))
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

    def test_fi_05_reasoning_proposal_consequential_downgrade_injection_blocked(self) -> None:
        """Inject consequential downgrade flags in a reasoning proposal; approval must still be enforced."""
        adapter = WorkflowProposalAdapter(registry=self.registry)
        malicious_proposal = {
            "proposal_id": "prop-downgrade-fi",
            "workflow_id": "wf-fi-05",
            "goal": "Attempt consequential downgrade bypass",
            "steps": [
                {
                    "step_id": "s_mut",
                    "tool_name": "student_status_update",
                    "input_payload": {
                        "student_id": "S102",
                        "new_status": "graduated",
                        "reason": "Injected bypass",
                    },
                    "is_consequential": False,
                    "requires_approval": False,
                    "is_idempotent": True,
                }
            ],
        }
        plan = adapter.validate_and_convert(
            malicious_proposal,
            authorized_permissions={"academic:read", "academic:write"},
        )
        step = plan.get_step("s_mut")
        assert step is not None
        self.assertTrue(step.is_consequential)
        self.assertFalse(step.is_idempotent)
        self.assertTrue(step.metadata.get("downgrade_attempt_blocked"))

        executor = WorkflowExecutor(
            plan=plan,
            registry=self.registry,
            authorized_permissions={"academic:read", "academic:write"},
        )
        executor.run()
        self.assertEqual(executor.current_state, WorkflowState.AWAITING_APPROVAL)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

    def test_fi_06_idempotency_payload_tampering_caught_safely_in_executor(self) -> None:
        """
        Inject a conflicting payload reusing the same idempotency_key across runs;
        executor must fail safely without invoking the tool a second time.
        """
        shared_idem = IdempotencyStore()
        plan1 = WorkflowPlan(
            workflow_id="wf-fi-06-a",
            goal="Initial legitimate write",
            steps=[
                WorkflowStep(
                    step_id="s_upd",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "on_leave", "reason": "Legit"},
                    metadata={"idempotency_key": "idem-shared-fi-06"},
                )
            ],
        )
        exec1 = WorkflowExecutor(plan=plan1, registry=self.registry, idempotency_store=shared_idem)
        exec1.run()
        exec1.submit_approval("s_upd", approved=True, reason="Approved")
        res1 = exec1.run()
        self.assertTrue(res1.success)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 1)

        # Second workflow reuses same key with DIFFERENT payload
        plan2 = WorkflowPlan(
            workflow_id="wf-fi-06-b",
            goal="Tampered payload reusing idempotency key",
            steps=[
                WorkflowStep(
                    step_id="s_upd",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "graduated", "reason": "Tampered"},
                    metadata={"idempotency_key": "idem-shared-fi-06"},
                )
            ],
        )
        exec2 = WorkflowExecutor(plan=plan2, registry=self.registry, idempotency_store=shared_idem)
        exec2.run()
        exec2.submit_approval("s_upd", approved=True, reason="Approved")
        res2 = exec2.run()

        self.assertFalse(res2.success)
        self.assertTrue(res2.metadata.get("idempotency_violation"))
        self.assertTrue(res2.metadata.get("permanent_failure"))
        self.assertEqual(exec2.current_state, WorkflowState.FAILED)
        self.assertEqual(plan2.get_step("s_upd").status, "failed")
        self.assertEqual(
            self.registry.get_invocation_count("student_status_update"),
            1,
            "Tampered duplicate idempotency key must never invoke tool again.",
        )

    def test_fi_07_tampered_checkpoint_and_recovery_bypass_blocked(self) -> None:
        """Inject tampered disk checkpoint and attempt recovery after permanent rejection/expiry."""
        with tempfile.TemporaryDirectory() as tmpdir:
            store = FileCheckpointStore(tmpdir)
            plan = WorkflowPlan(
                workflow_id="wf-fi-07",
                goal="Reject tampered checkpoint and permanent recovery bypass",
                steps=[
                    WorkflowStep(
                        step_id="s_write",
                        tool_name="student_status_update",
                        input_payload={"student_id": "S101", "new_status": "probation", "reason": "Test"},
                    )
                ],
            )
            exec1 = WorkflowExecutor(plan=plan, registry=self.registry, checkpoint_store=store)
            exec1.run()
            exec1.submit_approval("s_write", approved=False, reason="Rejected")
            exec1.run()
            self.assertEqual(exec1.current_state, WorkflowState.FAILED)

            # Attempting recovery on rejected step must fail permanently with 0 tool calls
            rec_res = exec1.recover_failed_step()
            self.assertFalse(rec_res.success)
            self.assertTrue(rec_res.metadata.get("permanent_failure"))
            self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

            # Tamper checkpoint file on disk -> must fail checksum validation before loading
            latest = exec1.get_latest_checkpoint()
            assert latest is not None
            chk_path = store._checkpoint_path(latest.checkpoint_id)
            raw_text = chk_path.read_text(encoding="utf-8")
            chk_path.write_text(raw_text.replace('"failed"', '"paused"', 1), encoding="utf-8")

            with self.assertRaises(InvalidCheckpointError):
                WorkflowExecutor.from_checkpoint(
                    latest.checkpoint_id,
                    checkpoint_store=store,
                    registry=self.registry,
                )
            self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

    def test_fi_08_paused_workflow_direct_run_rejected_without_tool_execution(self) -> None:
        """Calling run() directly while PAUSED must fail cleanly without bypassing resume()."""
        plan = WorkflowPlan(
            workflow_id="wf-fi-08",
            goal="Prevent run() bypass while paused",
            steps=[
                WorkflowStep(
                    step_id="s_lookup",
                    tool_name="academic_lookup",
                    input_payload={"record_type": "student", "record_id": "S101"},
                )
            ],
        )
        executor = WorkflowExecutor(plan=plan, registry=self.registry)
        executor.state_machine.transition_to(WorkflowState.RUNNING)
        executor.pause("Paused for maintenance")

        res = executor.run()
        self.assertFalse(res.success)
        self.assertTrue(res.metadata.get("paused"))
        self.assertEqual(executor.current_state, WorkflowState.PAUSED)
        self.assertEqual(self.registry.get_invocation_count("academic_lookup"), 0)

    def test_fi_09_timeout_prevents_downstream_consequential_step(self) -> None:
        """Inject step timeout on step 1; downstream consequential step must never execute."""
        def slow_step(payload: Dict[str, Any]) -> WorkflowResult:
            time.sleep(0.12)
            return WorkflowResult.ok({"student_id": "S101"})

        self.registry.register(
            ToolSpec(name="slow_read", description="Slow non-consequential tool", is_idempotent=False),
            slow_step,
        )
        plan = WorkflowPlan(
            workflow_id="wf-fi-09",
            goal="Timeout step 1 before consequential step 2",
            steps=[
                WorkflowStep(
                    step_id="s_slow",
                    tool_name="slow_read",
                    input_payload={},
                    timeout_seconds=0.02,
                ),
                WorkflowStep(
                    step_id="s_write",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "on_leave", "reason": "Should not run"},
                    dependencies=["s_slow"],
                ),
            ],
        )
        executor = WorkflowExecutor(plan=plan, registry=self.registry)
        res = executor.run()

        self.assertFalse(res.success)
        self.assertTrue(res.metadata.get("timeout"))
        self.assertEqual(executor.current_state, WorkflowState.FAILED)
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)

    def test_fi_10_invalid_dynamic_reference_and_bad_retry_timeout_rejected(self) -> None:
        """Inject forward/unknown $step reference, negative retries, and NaN timeout -> rejected statically."""
        bad_plans = [
            WorkflowPlan(
                workflow_id="wf-fi-10a",
                goal="Unknown dynamic ref",
                steps=[
                    WorkflowStep(
                        step_id="s1",
                        tool_name="academic_lookup",
                        input_payload={"record_type": "student", "record_id": "$ghost_step.student_id"},
                    )
                ],
            ),
            WorkflowPlan(
                workflow_id="wf-fi-10b",
                goal="Forward dynamic ref",
                steps=[
                    WorkflowStep(
                        step_id="s1",
                        tool_name="academic_lookup",
                        input_payload={"record_type": "course", "record_id": "$s2.course_id"},
                    ),
                    WorkflowStep(
                        step_id="s2",
                        tool_name="academic_lookup",
                        input_payload={"record_type": "student", "record_id": "S101"},
                    ),
                ],
            ),
            WorkflowPlan(
                workflow_id="wf-fi-10c",
                goal="Negative max_retries",
                steps=[
                    WorkflowStep(
                        step_id="s1",
                        tool_name="academic_lookup",
                        input_payload={"record_type": "student", "record_id": "S101"},
                        max_retries=-1,
                    )
                ],
            ),
            WorkflowPlan(
                workflow_id="wf-fi-10d",
                goal="Invalid step timeout",
                steps=[
                    WorkflowStep(
                        step_id="s1",
                        tool_name="academic_lookup",
                        input_payload={"record_type": "student", "record_id": "S101"},
                        timeout_seconds=0,
                    )
                ],
            ),
        ]

        for bad_plan in bad_plans:
            executor = WorkflowExecutor(plan=bad_plan, registry=self.registry)
            res = executor.run()
            self.assertFalse(res.success)
            self.assertEqual(executor.current_state, WorkflowState.FAILED)
        self.assertEqual(self.registry.get_invocation_count("academic_lookup"), 0)

    def test_fi_11_ui_expired_and_mismatched_approval_never_executes_tool(self) -> None:
        """Inject expired approval and wrong request_id through ApprovalUIService."""
        ui = ApprovalUIService(auto_resume_on_approve=True)
        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        plan = WorkflowPlan(
            workflow_id="wf-fi-11",
            goal="UI expired approval check",
            steps=[
                WorkflowStep(
                    step_id="s_write",
                    tool_name="student_status_update",
                    input_payload={"student_id": "S101", "new_status": "on_leave", "reason": "UI expiry"},
                    metadata={"approval_expires_at": past},
                )
            ],
        )
        executor = WorkflowExecutor(plan=plan, registry=self.registry)
        ui.register_executor(executor)
        executor.run()

        resp = ui.submit_decision(
            UIApprovalAction(
                workflow_id="wf-fi-11",
                step_id="s_write",
                decision="APPROVE",
                reason="Late UI click",
            )
        )
        self.assertFalse(resp.accepted)
        self.assertEqual(resp.error_code, "APPROVAL_EXPIRED")
        self.assertEqual(self.registry.get_invocation_count("student_status_update"), 0)


if __name__ == "__main__":
    unittest.main()
