"""
Synthetic frames and fixtures for safe demonstration and offline testing.

SAFETY GUARANTEE:
Screen capture is disabled by default (capture_enabled=False). No real screen capture,
webcam, audio recording, or student PII is collected or processed.
"""

from __future__ import annotations

from typing import Dict, List, Optional
from .schemas import (
    ScreenContext,
    ContextItem,
    SourceReference,
    ReasoningRequest,
)
from .clock import get_current_timestamp, DEFAULT_FIXTURE_TIMESTAMP, is_time_frozen

# Predefined synthetic slide and screen scenarios
SYNTHETIC_SCREENS: Dict[str, Dict[str, str]] = {
    "binary_search_tree": {
        "frame_id": "SYNTH-FRAME-BST-001",
        "active_window": "PDF Viewer - Lecture 7: Tree Structures.pdf",
        "ocr_text": (
            "SLIDE 14: Binary Search Trees (BST)\n"
            "Property: For any node X, all keys in the left subtree are < key(X), "
            "and all keys in the right subtree are > key(X).\n"
            "Search Time Complexity: Average O(log N), Worst Case O(N) when degenerate."
        ),
    },
    "recursion_debug": {
        "frame_id": "SYNTH-FRAME-CODE-002",
        "active_window": "VS Code - recursion_exercise.py",
        "ocr_text": (
            "def factorial(n):\n"
            "    # Missing base case! Causes RecursionError\n"
            "    return n * factorial(n - 1)\n"
            "print(factorial(5))"
        ),
    },
    "course_syllabus": {
        "frame_id": "SYNTH-FRAME-SYL-003",
        "active_window": "Browser - Course Outline: CS201 Data Structures",
        "ocr_text": (
            "Unit 3: Balanced Trees and Heaps.\n"
            "Midterm Assessment: Week 5, covers Units 1 through 3.\n"
            "Weightage: 25% of final grade."
        ),
    },
}


def create_synthetic_screen_context(
    scenario: str = "binary_search_tree",
    capture_enabled: bool = False,
    timestamp: Optional[str] = None,
) -> ScreenContext:
    """
    Creates a synthetic ScreenContext for safe offline testing and demonstration.

    SAFETY NOTE:
    capture_enabled defaults to False. Real screenshots are NEVER taken.

    Raises:
        TypeError: If capture_enabled is not a bool or scenario/timestamp has an invalid type.
        ValueError: If scenario is unknown or timestamp is empty.
    """
    if not isinstance(scenario, str):
        raise TypeError(f"Scenario must be a str, got {type(scenario).__name__}.")
    if scenario not in SYNTHETIC_SCREENS:
        available = sorted(SYNTHETIC_SCREENS.keys())
        raise ValueError(
            f"Unknown synthetic scenario '{scenario}'. Available scenarios: {available}."
        )
    if not isinstance(capture_enabled, bool):
        raise TypeError(f"capture_enabled must be a bool, got {type(capture_enabled).__name__}.")
    if timestamp is not None and (not isinstance(timestamp, str) or not timestamp.strip()):
        raise ValueError("timestamp must be a non-empty ISO-8601 string when provided.")

    scene = SYNTHETIC_SCREENS[scenario]
    ts = timestamp if timestamp is not None else (
        get_current_timestamp() if is_time_frozen() else DEFAULT_FIXTURE_TIMESTAMP
    )
    return ScreenContext(
        capture_enabled=capture_enabled,
        frame_id=scene["frame_id"],
        timestamp=ts,
        ocr_extracted_text=scene["ocr_text"],
        active_window_title=scene["active_window"],
        synthetic=True,
        metadata={"scenario_name": scenario, "mock_source": "synthetic_fixtures_v1"},
    )


def create_sample_context_items(timestamp: Optional[str] = None) -> List[ContextItem]:
    """Generates synthetic contextual items representing past dialogue and student state."""
    ts = timestamp or (get_current_timestamp() if is_time_frozen() else DEFAULT_FIXTURE_TIMESTAMP)
    return [
        ContextItem(
            item_id="CTX-001",
            category="student_profile",
            content="Student enrolled in 3rd Semester CS, taking Data Structures and Algorithms.",
            timestamp=ts,
            metadata={"semester": 3, "major": "Computer Science"},
            untrusted=True,
        ),
        ContextItem(
            item_id="CTX-002",
            category="conversation_history",
            content="User previously asked about binary tree traversals (inorder, preorder).",
            timestamp=ts,
            metadata={"turn": 1},
            untrusted=True,
        ),
    ]


def create_sample_source_references() -> List[SourceReference]:
    """Generates synthetic grounded academic source references."""
    return [
        SourceReference(
            source_id="REF-BST-001",
            title="Data Structures & Algorithms - Chapter 4: BST Properties",
            snippet=(
                "A Binary Search Tree requires every node in the left subtree to have a key strictly less "
                "than the root node's key, and every node in the right subtree to have a key strictly greater. "
                "Average lookup time is O(log n)."
            ),
            uri_or_path="course_library://textbooks/dsa/chapter4.pdf",
            relevance_score=0.95,
            source_type="textbook",
        ),
        SourceReference(
            source_id="REF-REC-002",
            title="Programming Primer - Section 2.4: Recursion Termination",
            snippet=(
                "Every recursive function must possess at least one non-recursive base case that halts "
                "further recursion. Omission of a base case results in infinite recursion and stack overflow."
            ),
            uri_or_path="course_library://guides/recursion.py",
            relevance_score=0.92,
            source_type="code",
        ),
        SourceReference(
            source_id="REF-SYL-003",
            title="CS201 Official Syllabus - Midterm Exam Schedule",
            snippet="Midterm Examination will be held during Week 5, evaluating Units 1 through 3.",
            uri_or_path="course_library://syllabus/cs201.pdf",
            relevance_score=0.88,
            source_type="syllabus",
        ),
    ]


def create_sample_reasoning_request(
    query: str = "What is the key property of a binary search tree?",
    scenario: str = "binary_search_tree",
    prompt_version: str = "v1",
    request_id: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> ReasoningRequest:
    """Helper to construct a fully populated ReasoningRequest for tests and demos."""
    req_id = request_id or "REQ-DEMO-001"
    return ReasoningRequest(
        request_id=req_id,
        session_id="SESS-DEMO-001",
        user_query=query,
        screen_context=create_synthetic_screen_context(scenario=scenario, timestamp=timestamp),
        context_items=create_sample_context_items(timestamp=timestamp),
        source_references=create_sample_source_references(),
        prompt_version=prompt_version,
        parameters={"temperature": 0.0, "mock_mode": True},
    )
