"""
Deterministic Workflow Replay & Fixture Verification for W4 Agentic Workflow (Week 4).

Makes past workflow runs reproducible and verifiable without duplicating core schemas:
- Captures completed, failed, or approval-gated runs into JSON-serializable WorkflowReplayFixture bundles
  reusing WorkflowPlan, WorkflowCheckpoint, and ExecutionHistory snapshots.
- Replays fixtures deterministically against isolated mock registries (default mock mode),
  driving recorded approval decisions, backend approval states, and UI approval actions.
- Verifies replayed state, step outcomes, and tool invocation counts against recorded expectations.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .checkpoint import InMemoryCheckpointStore, WorkflowCheckpoint
from .executor import WorkflowExecutor
from .integrations import (
    ApprovalUIService,
    BackendApprovalState,
    MockBackendApprovalClient,
    UIApprovalAction,
)
from .mock_tools import ToolRegistry, create_default_registry
from .schemas import WorkflowPlan, WorkflowResult, _get_utc_now_iso
from .state_machine import WorkflowState


class ReplayError(ValueError):
    """Raised when a replay fixture is malformed or cannot be replayed."""


@dataclass
class WorkflowReplayFixture:
    """
    Serializable replay bundle capturing a workflow's initial plan snapshot,
    execution configuration, approval decisions, and expected verification targets.
    Reuses existing WorkflowPlan, WorkflowCheckpoint, and ExecutionHistory dicts.
    """

    fixture_id: str
    description: str
    plan_snapshot: Dict[str, Any]
    expected_final_state: str
    expected_step_statuses: Dict[str, str] = field(default_factory=dict)
    expected_tool_invocations: Dict[str, int] = field(default_factory=dict)
    approval_decisions: List[Dict[str, Any]] = field(default_factory=list)
    backend_states: List[Dict[str, Any]] = field(default_factory=list)
    use_ui_service: bool = False
    authorized_permissions: Optional[List[str]] = None
    workflow_timeout_seconds: Optional[float] = None
    default_step_timeout_seconds: Optional[float] = None
    recorded_execution_history: Optional[Dict[str, Any]] = None
    checkpoint_snapshot: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    fixture_version: str = "1.0"
    created_at: str = field(default_factory=_get_utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize replay fixture to a JSON-safe dictionary."""
        return {
            "fixture_version": self.fixture_version,
            "fixture_id": self.fixture_id,
            "description": self.description,
            "created_at": self.created_at,
            "plan_snapshot": copy.deepcopy(self.plan_snapshot),
            "authorized_permissions": (
                list(self.authorized_permissions) if self.authorized_permissions is not None else None
            ),
            "workflow_timeout_seconds": self.workflow_timeout_seconds,
            "default_step_timeout_seconds": self.default_step_timeout_seconds,
            "approval_decisions": copy.deepcopy(self.approval_decisions),
            "backend_states": copy.deepcopy(self.backend_states),
            "use_ui_service": self.use_ui_service,
            "expected_final_state": self.expected_final_state,
            "expected_step_statuses": dict(self.expected_step_statuses),
            "expected_tool_invocations": dict(self.expected_tool_invocations),
            "recorded_execution_history": copy.deepcopy(self.recorded_execution_history),
            "checkpoint_snapshot": copy.deepcopy(self.checkpoint_snapshot),
            "metadata": copy.deepcopy(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkflowReplayFixture":
        """Reconstruct and validate a WorkflowReplayFixture from a dictionary."""
        if not isinstance(data, dict):
            raise ReplayError("Replay fixture payload must be a dictionary.")
        for key in ("fixture_id", "plan_snapshot", "expected_final_state"):
            if not data.get(key):
                raise ReplayError(f"Malformed replay fixture: missing required field '{key}'.")
        if not isinstance(data["plan_snapshot"], dict):
            raise ReplayError("Malformed replay fixture: 'plan_snapshot' must be a dict.")

        # Validate that plan_snapshot parses cleanly with existing WorkflowPlan schema
        WorkflowPlan.from_dict(data["plan_snapshot"])

        raw_perms = data.get("authorized_permissions")
        if raw_perms is not None and not isinstance(raw_perms, list):
            raise ReplayError("Malformed replay fixture: 'authorized_permissions' must be a list or null.")

        return cls(
            fixture_version=str(data.get("fixture_version", "1.0")),
            fixture_id=str(data["fixture_id"]),
            description=str(data.get("description", "")),
            created_at=str(data.get("created_at", _get_utc_now_iso())),
            plan_snapshot=copy.deepcopy(data["plan_snapshot"]),
            authorized_permissions=list(raw_perms) if raw_perms is not None else None,
            workflow_timeout_seconds=data.get("workflow_timeout_seconds"),
            default_step_timeout_seconds=data.get("default_step_timeout_seconds"),
            approval_decisions=list(data.get("approval_decisions") or []),
            backend_states=list(data.get("backend_states") or []),
            use_ui_service=bool(data.get("use_ui_service", False)),
            expected_final_state=str(data["expected_final_state"]),
            expected_step_statuses=dict(data.get("expected_step_statuses") or {}),
            expected_tool_invocations=dict(data.get("expected_tool_invocations") or {}),
            recorded_execution_history=copy.deepcopy(data.get("recorded_execution_history")),
            checkpoint_snapshot=copy.deepcopy(data.get("checkpoint_snapshot")),
            metadata=dict(data.get("metadata") or {}),
        )

    def save(self, path: str | Path) -> Path:
        """Persist fixture to a JSON file."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: str | Path) -> "WorkflowReplayFixture":
        """Load and validate a fixture from a JSON file."""
        src = Path(path)
        if not src.exists():
            raise ReplayError(f"Replay fixture file not found: '{src}'.")
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            raise ReplayError(f"Failed to read replay fixture '{src}': {exc}") from exc
        return cls.from_dict(data)


@dataclass(frozen=True)
class ReplayVerificationResult:
    """Outcome comparing a replayed run against the fixture's expected state and invariants."""

    fixture_id: str
    matched: bool
    actual_final_state: str
    expected_final_state: str
    actual_step_statuses: Dict[str, str]
    expected_step_statuses: Dict[str, str]
    actual_tool_invocations: Dict[str, int]
    expected_tool_invocations: Dict[str, int]
    mismatches: List[str]
    audit_record_count: int
    progress_event_count: int
    execution_history: Dict[str, Any]
    final_result: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        """Serialize replay verification result to dictionary."""
        return {
            "fixture_id": self.fixture_id,
            "matched": self.matched,
            "actual_final_state": self.actual_final_state,
            "expected_final_state": self.expected_final_state,
            "actual_step_statuses": dict(self.actual_step_statuses),
            "expected_step_statuses": dict(self.expected_step_statuses),
            "actual_tool_invocations": dict(self.actual_tool_invocations),
            "expected_tool_invocations": dict(self.expected_tool_invocations),
            "mismatches": list(self.mismatches),
            "audit_record_count": self.audit_record_count,
            "progress_event_count": self.progress_event_count,
            "final_result": dict(self.final_result),
        }


class WorkflowReplayer:
    """
    Captures past WorkflowExecutor runs as replay fixtures and replays them
    deterministically in isolated mock mode to verify safety and regression invariants.
    """

    @staticmethod
    def capture_fixture(
        executor: WorkflowExecutor,
        fixture_id: str,
        description: str = "",
        approval_decisions: Optional[List[Dict[str, Any]]] = None,
        backend_states: Optional[List[Dict[str, Any]]] = None,
        use_ui_service: bool = False,
        include_history: bool = True,
        include_checkpoint: bool = True,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> WorkflowReplayFixture:
        """
        Capture an executed WorkflowExecutor run into a deterministic WorkflowReplayFixture.
        """
        decisions = list(approval_decisions or [])
        if not decisions and executor.approval_manager.audit_log:
            for entry in executor.approval_manager.audit_log:
                if entry.decision in ("APPROVED", "REJECTED"):
                    decisions.append(
                        {
                            "step_id": entry.step_id,
                            "approved": entry.decision == "APPROVED",
                            "reason": entry.reason,
                            "approver": entry.decided_by,
                        }
                    )

        step_statuses = {step.step_id: step.status for step in executor.plan.steps}
        tool_invocations = {
            spec.name: executor.registry.get_invocation_count(spec.name)
            for spec in executor.registry.list_specs()
        }

        latest_chk = executor.get_latest_checkpoint() if include_checkpoint else None
        history_dict = executor.get_execution_history().to_dict() if include_history else None

        return WorkflowReplayFixture(
            fixture_id=fixture_id,
            description=description or executor.plan.goal,
            plan_snapshot=executor.get_initial_plan_snapshot(),
            authorized_permissions=(
                sorted(executor.authorized_permissions)
                if executor.authorized_permissions is not None
                else None
            ),
            workflow_timeout_seconds=executor.workflow_timeout_seconds,
            default_step_timeout_seconds=executor.default_step_timeout_seconds,
            approval_decisions=decisions,
            backend_states=list(backend_states or []),
            use_ui_service=use_ui_service,
            expected_final_state=executor.current_state.value,
            expected_step_statuses=step_statuses,
            expected_tool_invocations=tool_invocations,
            recorded_execution_history=history_dict,
            checkpoint_snapshot=latest_chk.to_dict() if latest_chk else None,
            metadata=dict(metadata or {}),
        )

    @staticmethod
    def _compare_expectations(
        fixture: WorkflowReplayFixture,
        executor: WorkflowExecutor,
        registry: ToolRegistry,
        final_result: WorkflowResult,
    ) -> ReplayVerificationResult:
        actual_final_state = executor.current_state.value
        actual_step_statuses = {s.step_id: s.status for s in executor.plan.steps}
        actual_tool_invocations = {
            spec.name: registry.get_invocation_count(spec.name)
            for spec in registry.list_specs()
        }

        mismatches: List[str] = []
        if actual_final_state != fixture.expected_final_state:
            mismatches.append(
                f"Final state mismatch: expected '{fixture.expected_final_state}', got '{actual_final_state}'."
            )

        for step_id, exp_status in fixture.expected_step_statuses.items():
            act_status = actual_step_statuses.get(step_id)
            if act_status != exp_status:
                mismatches.append(
                    f"Step '{step_id}' status mismatch: expected '{exp_status}', got '{act_status}'."
                )

        for tool_name, exp_count in fixture.expected_tool_invocations.items():
            act_count = actual_tool_invocations.get(tool_name, 0)
            if act_count != exp_count:
                mismatches.append(
                    f"Tool '{tool_name}' invocation count mismatch: expected {exp_count}, got {act_count}."
                )

        history = executor.get_execution_history()
        return ReplayVerificationResult(
            fixture_id=fixture.fixture_id,
            matched=len(mismatches) == 0,
            actual_final_state=actual_final_state,
            expected_final_state=fixture.expected_final_state,
            actual_step_statuses=actual_step_statuses,
            expected_step_statuses=dict(fixture.expected_step_statuses),
            actual_tool_invocations=actual_tool_invocations,
            expected_tool_invocations=dict(fixture.expected_tool_invocations),
            mismatches=mismatches,
            audit_record_count=len(history.audit_records),
            progress_event_count=len(history.progress_events),
            execution_history=history.to_dict(),
            final_result=final_result.to_dict(),
        )

    def replay(
        self,
        fixture: WorkflowReplayFixture,
        registry: Optional[ToolRegistry] = None,
        raise_on_mismatch: bool = False,
    ) -> ReplayVerificationResult:
        """
        Deterministically replay a WorkflowReplayFixture in an isolated mock environment.
        """
        plan = WorkflowPlan.from_dict(copy.deepcopy(fixture.plan_snapshot))
        # Reset plan state & step states cleanly for deterministic replay
        plan.state = WorkflowState.DRAFT.value
        for step in plan.steps:
            step.status = "pending"
            step.result = None
            step.retry_count = 0

        exec_registry = registry if registry is not None else create_default_registry(isolated=True)
        backend_client: Optional[MockBackendApprovalClient] = None
        if fixture.backend_states or fixture.use_ui_service:
            backend_client = MockBackendApprovalClient(available=True)
            for bs_dict in fixture.backend_states:
                backend_client.seed_state(BackendApprovalState.from_dict(bs_dict))

        ui_service: Optional[ApprovalUIService] = (
            ApprovalUIService(auto_resume_on_approve=False) if fixture.use_ui_service else None
        )

        executor = WorkflowExecutor(
            plan=plan,
            registry=exec_registry,
            checkpoint_store=InMemoryCheckpointStore(),
            backend_approval_client=backend_client,
            authorized_permissions=(
                set(fixture.authorized_permissions)
                if fixture.authorized_permissions is not None
                else None
            ),
            workflow_timeout_seconds=fixture.workflow_timeout_seconds,
            default_step_timeout_seconds=fixture.default_step_timeout_seconds,
        )
        if ui_service is not None:
            ui_service.register_executor(executor)

        decisions_by_step: Dict[str, List[Dict[str, Any]]] = {}
        for dec in fixture.approval_decisions:
            sid = str(dec["step_id"])
            decisions_by_step.setdefault(sid, []).append(dec)

        final_result = executor.run()
        max_cycles = len(plan.steps) * 3 + 5
        cycles = 0

        while executor.current_state == WorkflowState.AWAITING_APPROVAL and cycles < max_cycles:
            cycles += 1
            pending_reqs = [
                req
                for req in executor.get_workflow_approval_requests().values()
                if req.is_pending()
            ]
            if not pending_reqs:
                break

            acted = False
            for req in pending_reqs:
                queue = decisions_by_step.get(req.step_id)
                if queue:
                    dec = queue.pop(0)
                    approved = bool(dec.get("approved", False))
                    reason = dec.get("reason")
                    approver = str(dec.get("approver") or "replay_operator")
                    if ui_service is not None:
                        ui_service.submit_decision(
                            UIApprovalAction(
                                workflow_id=plan.workflow_id,
                                step_id=req.step_id,
                                decision="APPROVE" if approved else "REJECT",
                                request_id=req.request_id,
                                reason=reason,
                                operator_id=approver,
                            )
                        )
                    else:
                        executor.submit_approval(
                            req.step_id,
                            approved=approved,
                            reason=reason,
                            approver=approver,
                        )
                    acted = True

            if not acted:
                break
            final_result = executor.run()

        verification = self._compare_expectations(fixture, executor, exec_registry, final_result)
        if raise_on_mismatch and not verification.matched:
            raise ReplayError(
                f"Replay verification failed for fixture '{fixture.fixture_id}': "
                + "; ".join(verification.mismatches)
            )
        return verification

    def replay_from_checkpoint(
        self,
        checkpoint: WorkflowCheckpoint,
        expected_final_state: str,
        approval_decisions: Optional[List[Dict[str, Any]]] = None,
        registry: Optional[ToolRegistry] = None,
    ) -> ReplayVerificationResult:
        """
        Restore a WorkflowExecutor from a saved WorkflowCheckpoint and replay to completion
        in an isolated mock registry without re-running completed steps.
        """
        exec_registry = registry if registry is not None else create_default_registry(isolated=True)
        store = InMemoryCheckpointStore()
        store.save(checkpoint)

        executor = WorkflowExecutor.from_checkpoint(
            checkpoint.checkpoint_id,
            checkpoint_store=store,
            registry=exec_registry,
        )
        final_result = executor.resume_from_checkpoint(checkpoint.checkpoint_id)

        decisions_by_step: Dict[str, List[Dict[str, Any]]] = {}
        for dec in approval_decisions or []:
            decisions_by_step.setdefault(str(dec["step_id"]), []).append(dec)

        cycles = 0
        max_cycles = len(executor.plan.steps) * 3 + 5
        while executor.current_state == WorkflowState.AWAITING_APPROVAL and cycles < max_cycles:
            cycles += 1
            pending_reqs = [
                req
                for req in executor.get_workflow_approval_requests().values()
                if req.is_pending()
            ]
            acted = False
            for req in pending_reqs:
                queue = decisions_by_step.get(req.step_id)
                if queue:
                    dec = queue.pop(0)
                    executor.submit_approval(
                        req.step_id,
                        approved=bool(dec.get("approved", False)),
                        reason=dec.get("reason"),
                        approver=str(dec.get("approver") or "replay_operator"),
                    )
                    acted = True
            if not acted:
                break
            final_result = executor.run()

        synthetic_fixture = WorkflowReplayFixture(
            fixture_id=f"chk-replay-{checkpoint.checkpoint_id}",
            description=f"Checkpoint replay for {checkpoint.workflow_id}",
            plan_snapshot=checkpoint.plan_snapshot,
            expected_final_state=expected_final_state,
        )
        return self._compare_expectations(synthetic_fixture, executor, exec_registry, final_result)
