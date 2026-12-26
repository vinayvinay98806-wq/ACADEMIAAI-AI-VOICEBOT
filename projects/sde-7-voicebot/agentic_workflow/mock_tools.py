"""
Mock Tools for W4 Agentic Workflow.

Implements exactly two harmless, deterministic mock tools:
1. academic_lookup (non-consequential read-only query tool)
2. student_status_update (consequential action tool requiring explicit approval)

Includes an allow-listed ToolRegistry managing specifications, input schema
validation, and invocation tracking.
"""

from __future__ import annotations

import copy
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from .schemas import ToolSpec, WorkflowResult

_INITIAL_MOCK_STUDENTS: Dict[str, Dict[str, Any]] = {
    "S101": {
        "student_id": "S101",
        "name": "Alice Johnson",
        "major": "Computer Science",
        "status": "active",
        "gpa": 3.85,
        "enrolled_courses": ["CS101", "AI202"],
    },
    "S102": {
        "student_id": "S102",
        "name": "Bob Smith",
        "major": "Electrical Engineering",
        "status": "active",
        "gpa": 3.40,
        "enrolled_courses": ["ENG301"],
    },
    "S103": {
        "student_id": "S103",
        "name": "Carol Davis",
        "major": "Data Science",
        "status": "on_leave",
        "gpa": 3.92,
        "enrolled_courses": [],
    },
}

_INITIAL_MOCK_COURSES: Dict[str, Dict[str, Any]] = {
    "CS101": {
        "course_id": "CS101",
        "title": "Introduction to Computer Science",
        "department": "Computer Science",
        "credits": 4,
        "instructor": "Dr. Alan Turing",
    },
    "AI202": {
        "course_id": "AI202",
        "title": "Artificial Intelligence Foundations",
        "department": "Computer Science",
        "credits": 3,
        "instructor": "Dr. Marvin Minsky",
    },
    "ENG301": {
        "course_id": "ENG301",
        "title": "Signals and Systems",
        "department": "Electrical Engineering",
        "credits": 4,
        "instructor": "Dr. Claude Shannon",
    },
}

# In-memory deterministic mock database for student and course records
MOCK_STUDENTS: Dict[str, Dict[str, Any]] = copy.deepcopy(_INITIAL_MOCK_STUDENTS)
MOCK_COURSES: Dict[str, Dict[str, Any]] = copy.deepcopy(_INITIAL_MOCK_COURSES)


def create_mock_data_store() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Return fresh deep-copied mock student and course data stores for isolated execution/replay."""
    return copy.deepcopy(_INITIAL_MOCK_STUDENTS), copy.deepcopy(_INITIAL_MOCK_COURSES)


def reset_mock_store() -> None:
    """Reset the shared module-level mock stores back to their deterministic initial state."""
    MOCK_STUDENTS.clear()
    MOCK_STUDENTS.update(copy.deepcopy(_INITIAL_MOCK_STUDENTS))
    MOCK_COURSES.clear()
    MOCK_COURSES.update(copy.deepcopy(_INITIAL_MOCK_COURSES))

# Allowed values for student_status_update
ALLOWED_STATUSES = {"active", "on_leave", "probation", "graduated"}


# ---------------------------------------------------------------------------
# Tool 1: academic_lookup (Harmless, Read-Only, Non-Consequential)
# ---------------------------------------------------------------------------

ACADEMIC_LOOKUP_SPEC = ToolSpec(
    name="academic_lookup",
    description="Deterministically look up student profile or course catalog information",
    is_consequential=False,
    required_permissions=["academic:read"],
    is_idempotent=True,
    parameters_schema={
        "record_type": {
            "type": "str",
            "required": True,
            "allowed_values": ["student", "course"],
            "description": "Type of record to look up ('student' or 'course')",
        },
        "record_id": {
            "type": "str",
            "required": True,
            "description": "Identifier for the student (e.g. 'S101') or course (e.g. 'CS101')",
        },
    },
)


def _lookup_academic_record(
    payload: Dict[str, Any],
    students: Dict[str, Dict[str, Any]],
    courses: Dict[str, Dict[str, Any]],
) -> WorkflowResult:
    """Shared deterministic lookup logic against the provided student and course stores."""
    record_type = payload.get("record_type")
    record_id = payload.get("record_id")

    if record_type == "student":
        student = students.get(str(record_id))
        if student is None:
            return WorkflowResult.fail(
                error=f"Student record '{record_id}' not found.",
                metadata={"record_type": "student", "record_id": record_id},
            )
        return WorkflowResult.ok(
            output=copy.deepcopy(student),
            metadata={"record_type": "student", "record_id": record_id},
        )

    elif record_type == "course":
        course = courses.get(str(record_id))
        if course is None:
            return WorkflowResult.fail(
                error=f"Course record '{record_id}' not found.",
                metadata={"record_type": "course", "record_id": record_id},
            )
        return WorkflowResult.ok(
            output=copy.deepcopy(course),
            metadata={"record_type": "course", "record_id": record_id},
        )

    else:
        return WorkflowResult.fail(
            error=f"Invalid record_type '{record_type}'. Allowed values: ['student', 'course'].",
            metadata={"record_type": record_type},
        )


def academic_lookup_handler(payload: Dict[str, Any]) -> WorkflowResult:
    """
    Deterministic mock handler for looking up academic records.
    Read-only, completely isolated, returns deterministic in-memory data.
    """
    return _lookup_academic_record(payload, MOCK_STUDENTS, MOCK_COURSES)


# ---------------------------------------------------------------------------
# Tool 2: student_status_update (Harmless In-Memory Mock, Consequential)
# ---------------------------------------------------------------------------

STUDENT_STATUS_UPDATE_SPEC = ToolSpec(
    name="student_status_update",
    description="Update student enrollment or academic status (consequential action requiring explicit approval)",
    is_consequential=True,
    required_permissions=["academic:write"],
    is_idempotent=False,
    parameters_schema={
        "student_id": {
            "type": "str",
            "required": True,
            "description": "Unique identifier of the student (e.g. 'S101')",
        },
        "new_status": {
            "type": "str",
            "required": True,
            "allowed_values": ["active", "on_leave", "probation", "graduated"],
            "description": "Target status for the student",
        },
        "reason": {
            "type": "str",
            "required": True,
            "description": "Reason for the status modification",
        },
    },
)


def _update_student_status(
    payload: Dict[str, Any],
    students: Dict[str, Dict[str, Any]],
) -> WorkflowResult:
    """Shared deterministic mutation logic against the provided student store."""
    student_id = str(payload.get("student_id", ""))
    new_status = str(payload.get("new_status", ""))
    reason = str(payload.get("reason", ""))

    if not student_id:
        return WorkflowResult.fail("Parameter 'student_id' is required.")

    if new_status not in ALLOWED_STATUSES:
        return WorkflowResult.fail(
            f"Invalid status '{new_status}'. Allowed values: {sorted(ALLOWED_STATUSES)}."
        )

    student = students.get(student_id)
    if student is None:
        return WorkflowResult.fail(f"Student '{student_id}' does not exist.")

    previous_status = student.get("status", "unknown")
    student["status"] = new_status

    return WorkflowResult.ok(
        output={
            "student_id": student_id,
            "name": student.get("name"),
            "previous_status": previous_status,
            "new_status": new_status,
            "reason": reason,
        },
        metadata={"consequential": True, "action": "status_update"},
    )


def student_status_update_handler(payload: Dict[str, Any]) -> WorkflowResult:
    """
    Deterministic mock handler for updating student status.
    Harmless local mock (modifies local in-memory dict, no external writes).
    Classified as consequential, requiring prior explicit approval.
    """
    return _update_student_status(payload, MOCK_STUDENTS)


# ---------------------------------------------------------------------------
# Tool Registry
# ---------------------------------------------------------------------------

class ToolRegistry:
    """
    Allow-list tool registry managing tool specifications and execution handlers.
    Guarantees that only registered, allow-listed tools can be executed.
    Tracks invocation counts for validation and audit testing.
    """

    def __init__(self) -> None:
        self._tools: Dict[str, Tuple[ToolSpec, Callable[[Dict[str, Any]], WorkflowResult]]] = {}
        self._invocation_counts: Dict[str, int] = {}

    def register(
        self,
        spec: ToolSpec,
        handler: Callable[[Dict[str, Any]], WorkflowResult],
    ) -> None:
        """Register a tool specification and handler."""
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = (spec, handler)
        self._invocation_counts[spec.name] = 0

    def has_tool(self, name: str) -> bool:
        """Check if a tool is registered."""
        return name in self._tools

    def get_spec(self, name: str) -> ToolSpec:
        """Get the specification for a registered tool."""
        if name not in self._tools:
            raise KeyError(f"Tool '{name}' is not registered.")
        return self._tools[name][0]

    def get_invocation_count(self, name: str) -> int:
        """Return the number of times a tool handler has been invoked."""
        return self._invocation_counts.get(name, 0)

    def reset_counts(self) -> None:
        """Reset invocation counts to 0."""
        for k in self._invocation_counts:
            self._invocation_counts[k] = 0

    def list_specs(self) -> List[ToolSpec]:
        """Return list of all registered tool specifications."""
        return [spec for spec, _ in self._tools.values()]

    def check_permissions(
        self,
        name: str,
        granted_permissions: Optional[Set[str] | List[str]],
    ) -> Tuple[bool, Optional[str]]:
        """
        Check if granted_permissions satisfies tool's required_permissions.
        Returns (True, None) if permitted, or (False, error_message) if unauthorized.
        """
        if name not in self._tools:
            return False, f"Tool '{name}' is not registered in the allow-list."

        if granted_permissions is None:
            return True, None

        spec = self.get_spec(name)
        granted_set = set(granted_permissions)
        missing = [p for p in spec.required_permissions if p not in granted_set]
        if missing:
            return (
                False,
                f"Permission scope violation: Tool '{name}' requires permission(s) {missing}, "
                f"but caller was only granted {sorted(list(granted_set))}.",
            )
        return True, None

    def validate_payload(self, name: str, payload: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """
        Validate input payload against the tool's defined parameters_schema.
        Returns (True, None) if valid, or (False, error_message) if invalid.
        """
        if name not in self._tools:
            return False, f"Tool '{name}' is not registered in the allow-list."

        spec = self.get_spec(name)
        schema = spec.parameters_schema
        payload = payload or {}

        for param_name, param_rule in schema.items():
            is_required = param_rule.get("required", False)
            if is_required and param_name not in payload:
                return False, f"Tool '{name}' missing required parameter '{param_name}'."

            if param_name in payload:
                val = payload[param_name]
                expected_type = param_rule.get("type")
                if expected_type == "str" and not isinstance(val, str):
                    return False, f"Tool '{name}' parameter '{param_name}' must be a str, got {type(val).__name__}."
                elif expected_type == "int" and (not isinstance(val, int) or isinstance(val, bool)):
                    return False, f"Tool '{name}' parameter '{param_name}' must be an int, got {type(val).__name__}."
                elif expected_type == "float" and (not isinstance(val, (int, float)) or isinstance(val, bool)):
                    return False, f"Tool '{name}' parameter '{param_name}' must be a float, got {type(val).__name__}."
                elif expected_type == "bool" and not isinstance(val, bool):
                    return False, f"Tool '{name}' parameter '{param_name}' must be a bool, got {type(val).__name__}."
                elif expected_type == "list" and not isinstance(val, list):
                    return False, f"Tool '{name}' parameter '{param_name}' must be a list, got {type(val).__name__}."
                elif expected_type == "dict" and not isinstance(val, dict):
                    return False, f"Tool '{name}' parameter '{param_name}' must be a dict, got {type(val).__name__}."

                allowed_values = param_rule.get("allowed_values")
                if allowed_values and val not in allowed_values:
                    return (
                        False,
                        f"Tool '{name}' parameter '{param_name}' value '{val}' not in allowed values: {allowed_values}.",
                    )

        return True, None

    def execute(
        self,
        name: str,
        payload: Dict[str, Any],
        caller_permissions: Optional[Set[str] | List[str]] = None,
    ) -> WorkflowResult:
        """
        Execute a registered tool handler with the given payload.
        Enforces allow-list registration, permission scope verification, and payload validation.
        Increments the tool invocation counter strictly upon actual invocation.
        """
        if name not in self._tools:
            return WorkflowResult.fail(f"Tool '{name}' is not registered in the allow-list.")

        # 1. Enforce permission scopes
        if caller_permissions is not None:
            perm_ok, perm_err = self.check_permissions(name, caller_permissions)
            if not perm_ok:
                return WorkflowResult.fail(
                    error=perm_err,
                    metadata={"permission_violation": True, "tool_name": name},
                )

        # 2. Enforce argument schema validation
        val_ok, val_err = self.validate_payload(name, payload)
        if not val_ok:
            return WorkflowResult.fail(
                error=val_err,
                metadata={"payload_invalid": True, "tool_name": name},
            )

        spec, handler = self._tools[name]
        self._invocation_counts[name] = self._invocation_counts.get(name, 0) + 1

        try:
            return handler(payload)
        except Exception as ex:
            return WorkflowResult.fail(
                error=f"Unhandled error executing tool '{name}': {str(ex)}",
                metadata={"exception_type": type(ex).__name__},
            )


def create_default_registry(isolated: bool = False) -> ToolRegistry:
    """
    Factory creating a ToolRegistry pre-populated with exactly the two
    harmless deterministic mock tools:
    1. academic_lookup
    2. student_status_update

    When isolated=True, each registry receives its own fresh deep-copied mock data
    store so consecutive runs or deterministic replays do not share mutations.
    """
    registry = ToolRegistry()
    if isolated:
        students, courses = create_mock_data_store()
        registry.register(
            ACADEMIC_LOOKUP_SPEC,
            lambda payload: _lookup_academic_record(payload, students, courses),
        )
        registry.register(
            STUDENT_STATUS_UPDATE_SPEC,
            lambda payload: _update_student_status(payload, students),
        )
    else:
        registry.register(ACADEMIC_LOOKUP_SPEC, academic_lookup_handler)
        registry.register(STUDENT_STATUS_UPDATE_SPEC, student_status_update_handler)
    return registry
