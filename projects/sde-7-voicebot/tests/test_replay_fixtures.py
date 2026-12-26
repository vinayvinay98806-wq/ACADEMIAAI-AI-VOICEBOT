"""
Replay Fixture Tests for W4 Agentic Workflow (Week 4).

Verifies:
- All checked-in JSON replay fixtures under fixtures/ replay deterministically and match expectations.
- Live runs can be captured as WorkflowReplayFixture JSON files and replayed repeatedly
  without shared mock-store contamination.
- Regression mismatches (wrong expected state or invocation count) are caught cleanly.
- Checkpoint-based replay resumes without repeating completed steps.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

_project_root = Path(__file__).resolve().parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

import unittest
from agentic_workflow import (
    InMemoryCheckpointStore,
    ReplayError,
    WorkflowExecutor,
    WorkflowPlan,
    WorkflowReplayer,
    WorkflowReplayFixture,
    WorkflowState,
    WorkflowStep,
    create_default_registry,
)


FIXTURES_DIR = _project_root / "fixtures"


class TestReplayFixtures(unittest.TestCase):
    """Tests deterministic capture and replay of past workflow runs."""

    def setUp(self) -> None:
        self.replayer = WorkflowReplayer()

    def test_all_checked_in_json_fixtures_replay_and_match(self) -> None:
        """Every JSON fixture in fixtures/ must load, replay in isolated mock mode, and pass all assertions."""
        fixture_files = sorted(FIXTURES_DIR.glob("*.json"))
        self.assertGreaterEqual(len(fixture_files), 5, "Expected at least 5 checked-in replay fixtures.")

        for path in fixture_files:
            with self.subTest(fixture=path.name):
                fixture = WorkflowReplayFixture.load(path)
                result = self.replayer.replay(fixture, raise_on_mismatch=True)
                self.assertTrue(result.matched, f"{path.name} mismatches: {result.mismatches}")
                self.assertEqual(result.actual_final_state, fixture.expected_final_state)
                self.assertEqual(result.actual_step_statuses, fixture.expected_step_statuses)
                self.assertGreater(result.audit_record_count, 0)

    def test_capture_save_and_repeated_isolated_replay_is_deterministic(self) -> None:
        """
        Capture a run that propagates $step outputs and mutates student status,
        save to JSON, and replay twice without shared state pollution.
        """
        reg = create_default_registry(isolated=True)
        plan = WorkflowPlan(
            workflow_id="wf-capture-01",
            goal="Lookup S101 and update status after approval",
            steps=[
                WorkflowStep(
                    step_id="s_lookup",
                    tool_name="academic_lookup",
                    input_payload={"record_type": "student", "record_id": "S101"},
                ),
                WorkflowStep(
                    step_id="s_update",
                    tool_name="student_status_update",
                    input_payload={
                        "student_id": "$s_lookup.student_id",
                        "new_status": "on_leave",
                        "reason": "Captured replay test",
                    },
                    dependencies=["s_lookup"],
                ),
            ],
        )

        executor = WorkflowExecutor(
            plan=plan,
            registry=reg,
            authorized_permissions={"academic:read", "academic:write"},
        )
        executor.run()
        executor.submit_approval("s_update", approved=True, reason="Registrar approved", approver="reg_admin")
        res = executor.run()
        self.assertTrue(res.success)

        fixture = self.replayer.capture_fixture(
            executor,
            fixture_id="captured_s101_leave",
            description="Captured normal approval flow",
        )
        # Verify original template '$s_lookup.student_id' was preserved in fixture plan_snapshot
        step2_snap = fixture.plan_snapshot["steps"][1]
        self.assertEqual(step2_snap["input_payload"]["student_id"], "$s_lookup.student_id")

        with tempfile.TemporaryDirectory() as tmpdir:
            saved_path = fixture.save(Path(tmpdir) / "captured.json")
            loaded = WorkflowReplayFixture.load(saved_path)

            replay_1 = self.replayer.replay(loaded, raise_on_mismatch=True)
            replay_2 = self.replayer.replay(loaded, raise_on_mismatch=True)

            self.assertTrue(replay_1.matched)
            self.assertTrue(replay_2.matched)
            self.assertEqual(replay_1.actual_tool_invocations, {"academic_lookup": 1, "student_status_update": 1})
            self.assertEqual(replay_2.actual_tool_invocations, {"academic_lookup": 1, "student_status_update": 1})

    def test_replay_detects_expectation_mismatch_in_strict_mode(self) -> None:
        """Altered fixture expectations must fail verification and raise ReplayError when strict."""
        fixture = WorkflowReplayFixture.load(FIXTURES_DIR / "consequential_rejected_safety_proof.json")
        tampered = WorkflowReplayFixture.from_dict(
            {
                **fixture.to_dict(),
                "expected_final_state": "succeeded",
                "expected_tool_invocations": {"student_status_update": 1},
            }
        )
        res = self.replayer.replay(tampered, raise_on_mismatch=False)
        self.assertFalse(res.matched)
        self.assertEqual(len(res.mismatches), 2)

        with self.assertRaises(ReplayError):
            self.replayer.replay(tampered, raise_on_mismatch=True)

    def test_malformed_replay_fixture_rejected(self) -> None:
        """Missing fields or nonexistent fixture files raise ReplayError."""
        with self.assertRaises(ReplayError):
            WorkflowReplayFixture.from_dict({"fixture_id": "broken"})

        with self.assertRaises(ReplayError):
            WorkflowReplayFixture.load(FIXTURES_DIR / "does_not_exist.json")

    def test_replay_from_checkpoint_skips_completed_steps(self) -> None:
        """Replaying from an awaiting_approval checkpoint executes only the pending step."""
        reg = create_default_registry(isolated=True)
        store = InMemoryCheckpointStore()
        plan = WorkflowPlan(
            workflow_id="wf-chk-replay",
            goal="Checkpoint replay test",
            steps=[
                WorkflowStep(
                    step_id="s1",
                    tool_name="academic_lookup",
                    input_payload={"record_type": "student", "record_id": "S102"},
                ),
                WorkflowStep(
                    step_id="s2",
                    tool_name="student_status_update",
                    input_payload={"student_id": "$s1.student_id", "new_status": "on_leave", "reason": "Checkpoint replay"},
                    dependencies=["s1"],
                ),
            ],
        )
        exec1 = WorkflowExecutor(plan=plan, registry=reg, checkpoint_store=store)
        exec1.run()
        self.assertEqual(exec1.current_state, WorkflowState.AWAITING_APPROVAL)
        chk = exec1.get_latest_checkpoint()
        assert chk is not None

        res = self.replayer.replay_from_checkpoint(
            chk,
            expected_final_state="succeeded",
            approval_decisions=[{"step_id": "s2", "approved": True, "reason": "Approved on replay"}],
        )
        self.assertTrue(res.matched)
        self.assertEqual(res.actual_final_state, "succeeded")
        self.assertEqual(res.actual_tool_invocations["academic_lookup"], 0, "Completed step s1 must not re-run.")
        self.assertEqual(res.actual_tool_invocations["student_status_update"], 1)


if __name__ == "__main__":
    unittest.main()
