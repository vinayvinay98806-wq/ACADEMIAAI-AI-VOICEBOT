# W4 Agentic Workflow – Operator Runbook

This runbook documents how to set up, execute, monitor, recover, replay, and troubleshoot the **Worker 4 (Agentic Workflow)** engine in `projects/sde-7-voicebot/`.

---

## 1. Prerequisites & Clean-Clone Setup

- **Python:** Python 3.11+ (tested on Python 3.12).
- **Dependencies:** Standard library only (zero third-party runtime dependencies required; mock mode is the default).
- **Optional credentials:** None required for default mock mode. Never commit `.env` files, tokens, or secrets.

### Clean-Clone Verification Commands

From the repository root:

```bash
# 1. Run the full test suite (no external services required)
python -B -m unittest discover -s projects/sde-7-voicebot/tests -t projects/sde-7-voicebot -v

# 2. Run the end-to-end demonstration (normal path, failures, recovery, replay)
python -B projects/sde-7-voicebot/demo.py
```

---

## 2. Operating Modes

| Mode | Default? | Description | External Dependencies |
| :--- | :---: | :--- | :--- |
| **Mock Mode** | **Yes** | Uses `create_default_registry(isolated=...)`, `InMemoryCheckpointStore` or `FileCheckpointStore`, and `MockBackendApprovalClient` | None |
| **Live Backend Mode** | Opt-in | Uses `HttpBackendApprovalClient(base_url=...)` to sync authoritative approval states with Worker 5's backend API | Worker 5 HTTP endpoint |

> **Safety Default:** Always use `create_default_registry(isolated=True)` for multi-run services or replays so in-memory mock student mutations do not leak across independent runs.

---

## 3. Standard Execution & Approval Lifecycle

1. **Create / Convert Plan:**
   - Construct `WorkflowPlan` directly or convert an incoming Worker 3 proposal via `WorkflowProposalAdapter(registry).validate_and_convert(proposal, authorized_permissions=...)`.
2. **Initialize Executor:**
   - Pass `checkpoint_store` (`FileCheckpointStore("path/to/checkpoints")` for crash persistence across restarts, or `InMemoryCheckpointStore()` for ephemeral runs).
   - Optionally pass `backend_approval_client` (`MockBackendApprovalClient()` or `HttpBackendApprovalClient(base_url)`).
3. **Run (`executor.run()`):**
   - Harmless read-only steps run immediately to `succeeded`.
   - When a consequential step is reached, `executor.run()` halts in `awaiting_approval` with **0 tool invocations** and persists a checkpoint.
4. **Operator Decision (`ApprovalUIService` or `executor.submit_approval`):**
   - **Approve:** Call `ui_service.submit_decision(UIApprovalAction(..., decision="APPROVE"))` (or `executor.submit_approval(step_id, approved=True, ...)` followed by `executor.run()`).
   - **Reject:** Call with `decision="REJECT"` / `approved=False` -> transitions workflow to `failed` with **0 tool invocations**.

---

## 4. Incident & Operational Procedures

### A. Workflow Stuck in `awaiting_approval`
1. Inspect pending requests via `ui_service.list_pending_approvals(workflow_id)` or `executor.get_approval_request(step_id)`.
2. Check `req.expires_at` and `req.status`. If expired, `check_expiry()` transitions it to `EXPIRED`; call `executor.run()` to transition the workflow cleanly to `failed`.
3. If `backend_approval_client` is enabled and unavailable, `sync_backend_approval()` raises `BackendUnavailableError` and blocks execution safely (`failed`). Verify backend connectivity before re-creating a fresh workflow run.

### B. Resuming After Process Crash or Pause (`FileCheckpointStore`)
1. Locate latest checkpoint: `chk = store.get_latest(workflow_id)`.
2. Reconstruct executor cleanly (verifies SHA-256 checksum automatically):
   ```python
   executor = WorkflowExecutor.from_checkpoint(chk.checkpoint_id, checkpoint_store=store, registry=registry)
   result = executor.resume_from_checkpoint(chk.checkpoint_id)
   ```
3. Already-completed steps are skipped automatically and never re-executed.

### C. Recovering a Transiently Failed Step
- Only transient failures on non-permanent steps within `max_recovery_attempts` (default `3`) can be recovered via `executor.recover_failed_step()` or `executor.resume_from_checkpoint(recover_failed=True)`.
- **Permanent failures cannot be recovered** (`permanent_failure=True`):
  - Approval rejected (`REJECTED`)
  - Approval expired (`EXPIRED`)
  - Permission violation (`permission_violation`)
  - Idempotency payload mismatch (`idempotency_violation`)
  - Cancelled step (`cancelled`)
  - Exhausted `max_recovery_attempts`
  For permanent failures, investigate the audit trail (`executor.get_execution_history()`) and start a new workflow run with corrected inputs/permissions.

### D. Cancelling an Active or Paused Workflow
```python
executor.cancel(reason="Operator requested cancellation")
```
Transitions state to `cancelled`, marks unexecuted steps `cancelled`, emits `WORKFLOW_CANCELLED`, and saves a checkpoint. Terminal `cancelled` workflows cannot be resumed.

### E. Capturing and Replaying a Past Run
1. **Capture a past run:**
   ```python
   from agentic_workflow import WorkflowReplayer
   replayer = WorkflowReplayer()
   fixture = replayer.capture_fixture(executor, fixture_id="incident_123", description="Reproduce run")
   fixture.save("projects/sde-7-voicebot/fixtures/incident_123.json")
   ```
2. **Replay a checked-in fixture:**
   ```python
   from agentic_workflow import WorkflowReplayFixture, WorkflowReplayer
   fixture = WorkflowReplayFixture.load("projects/sde-7-voicebot/fixtures/consequential_approved_status_update.json")
   verification = WorkflowReplayer().replay(fixture, raise_on_mismatch=True)
   ```

---

## 5. Troubleshooting Quick Reference

| Symptom / Error | Likely Cause | Action |
| :--- | :--- | :--- |
| `InvalidCheckpointError` on load | Corrupted JSON, missing checksum, or tampered checkpoint file | Do not bypass checksum validation; inspect `.index.json`/`.checkpoint.json` or fall back to an earlier valid checkpoint |
| `IdempotencyError` / `idempotency_violation` | Same `idempotency_key` reused with a different payload | Generate a new `idempotency_key` for genuinely distinct requests; never reuse keys across differing payloads |
| `Workflow is paused` when calling `run()` | `executor.run()` called directly on a `PAUSED` workflow | Call `executor.resume()` or `executor.resume_from_checkpoint()` instead |
| `BACKEND_UNAVAILABLE` | Worker 5 approval API unreachable | Restore backend service or switch explicitly to `MockBackendApprovalClient` for local testing |
| `Permission-scope violation` | Caller `authorized_permissions` lacks tool's `required_permissions` | Verify caller role/scopes; never downgrade tool `required_permissions` to bypass |
