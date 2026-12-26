# Guide: Adding a New Tool Safely to W4 Agentic Workflow

Follow this checklist whenever adding a new tool to `agentic_workflow/` so every static, approval, permission, idempotency, and audit invariant remains intact.

---

## 1. Design the `ToolSpec` Contract

Define a `ToolSpec` using the existing schema in `agentic_workflow/schemas.py` (**never duplicate `ToolSpec`**):

```python
from agentic_workflow.schemas import ToolSpec

COURSE_ENROLL_SPEC = ToolSpec(
    name="course_enroll",
    description="Enroll a student into an eligible course",
    is_consequential=True,                # True for ANY state mutation / side effect
    required_permissions=["academic:write"],  # Least-privilege permission scopes
    is_idempotent=False,                  # False unless repeated identical calls are strictly safe
    parameters_schema={
        "student_id": {"type": "str", "required": True},
        "course_id": {"type": "str", "required": True},
        "term": {"type": "str", "required": True, "allowed_values": ["Fall", "Spring", "Summer"]},
    },
)
```

### Mandatory Classification Rules
1. **`is_consequential`:**
   - Set `True` for any write, state mutation, notification, external API mutation, or irreversible action.
   - Set `False` **only** for strictly read-only, side-effect-free queries.
   - Note: `WorkflowProposalAdapter` rejects attempts by reasoning proposals to downgrade `is_consequential` on a consequential `ToolSpec`.
2. **`is_idempotent`:**
   - Set `False` for mutations unless the operation is genuinely safe to retry automatically on transient errors.
   - Only tools with `is_idempotent=True` are eligible for bounded executor retries (capped at 5).
3. **`required_permissions`:**
   - Declare explicit least-privilege scopes (e.g., `["academic:read"]` or `["academic:write"]`). Never leave empty for sensitive tools.
4. **`parameters_schema`:**
   - Declare every parameter's `type` (`"str"`, `"int"`, `"float"`, `"bool"`, `"list"`, `"dict"`), `required` flag, and `allowed_values` where applicable.

---

## 2. Implement a Deterministic, Safe Handler

Every tool handler must accept `payload: Dict[str, Any]` and return `WorkflowResult`:

```python
from typing import Any, Dict
from agentic_workflow.schemas import WorkflowResult

def course_enroll_handler(payload: Dict[str, Any]) -> WorkflowResult:
    student_id = str(payload.get("student_id", "")).strip()
    course_id = str(payload.get("course_id", "")).strip()
    if not student_id or not course_id:
        return WorkflowResult.fail("Missing required student_id or course_id.")

    # Never mutate global state across isolated runs; use injected store or mock factory.
    # Return sanitized error messages; never include secrets or credentials in output/error.
    return WorkflowResult.ok(
        output={"student_id": student_id, "course_id": course_id, "enrolled": True},
        metadata={"consequential": True, "action": "course_enroll"},
    )
```

### Handler Safety Rules
- **Default mock mode:** Provide an isolated in-memory mock implementation first so tests and CI run offline without external credentials.
- **No shared global mutation:** If the tool modifies mock state, accept a store instance (like `create_mock_data_store()` in `mock_tools.py`) rather than mutating module-level globals across runs/replays.
- **Return `WorkflowResult.fail(...)` for expected domain errors** (not-found, invalid state) and keep exceptions clean (`ToolRegistry.execute()` catches unhandled exceptions safely, but handlers must still clean up resources).
- **Respect timeouts:** Avoid blocking indefinitely without respecting timeouts.

---

## 3. Register in `ToolRegistry`

- Only tools registered via `registry.register(spec, handler)` are allow-listed.
- Keep `create_default_registry()` deterministic (note existing tests in `tests/test_mock_tools.py` assert `create_default_registry()` contains the two core academic tools unless you register additional tools in an extended factory or per-workflow registry).
- Never bypass `ToolRegistry.execute()`—the executor relies on it for permission checks, payload validation, and invocation counting.

---

## 4. Mandatory Test & Documentation Checklist Before Merge

Before merging a new tool into `projects/sde-7-voicebot/`:

1. **Unit tests (`tests/test_mock_tools.py` or new `tests/test_<tool>.py`):**
   - Valid inputs succeed deterministically.
   - Invalid types, missing required fields, and disallowed enum values fail without invoking handler.
2. **Security & Policy tests:**
   - Insufficient `authorized_permissions` fails with `invocation_count == 0`.
   - If `is_consequential=True`: verify `awaiting_approval`, rejection, and expiry all keep `invocation_count == 0`.
   - If `is_idempotent=False`: verify transient failure triggers `0` retries (`invocation_count == 1`).
3. **Failure-Injection & Replay coverage:**
   - Add a failure-injection test (handler exception / timeout / backend outage) proving unsafe side effects never occur.
   - Capture or add a JSON replay fixture in `fixtures/` if the tool participates in standard workflows.
4. **Update documentation:**
   - Document the tool's `ToolSpec`, permissions, and mock behavior in `README.md` and `docs/POLICY_MATRIX.md` if new scopes or policies are added.
