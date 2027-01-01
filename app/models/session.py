"""Session models, state definitions, and state transition rules."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Set
import uuid
from pydantic import BaseModel, ConfigDict, Field

from app.core.exceptions import InvalidStateTransitionError


class SessionState(str, Enum):
    """Enumeration of possible session states."""

    INITIALIZING = "initializing"
    ACTIVE = "active"
    IDLE = "idle"
    PAUSED = "paused"
    COMPLETED = "completed"
    EXPIRED = "expired"
    FAILED = "failed"


# Valid state transitions for complete session lifecycle
VALID_TRANSITIONS: Dict[SessionState, Set[SessionState]] = {
    SessionState.INITIALIZING: {
        SessionState.ACTIVE,
        SessionState.FAILED,
    },
    SessionState.ACTIVE: {
        SessionState.IDLE,
        SessionState.PAUSED,
        SessionState.COMPLETED,
        SessionState.EXPIRED,
        SessionState.FAILED,
    },
    SessionState.IDLE: {
        SessionState.ACTIVE,
        SessionState.PAUSED,
        SessionState.COMPLETED,
        SessionState.EXPIRED,
        SessionState.FAILED,
    },
    SessionState.PAUSED: {
        SessionState.ACTIVE,
        SessionState.COMPLETED,
        SessionState.EXPIRED,
        SessionState.FAILED,
    },
    SessionState.COMPLETED: set(),  # Terminal state
    SessionState.EXPIRED: set(),    # Terminal state
    SessionState.FAILED: set(),     # Terminal state
}

# Terminal states that cannot transition to any new state
TERMINAL_STATES: Set[SessionState] = {
    SessionState.COMPLETED,
    SessionState.EXPIRED,
    SessionState.FAILED,
}


class SessionEvent(BaseModel):
    """Event occurring within a voice session."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "event_id": "evt-a1b2c3d4",
                "session_id": "sess-a1b2c3d4e5",
                "event_type": "session.started",
                "payload": {
                    "message": "Voice session initialized successfully",
                    "user_id": "student-alice",
                    "ttl_seconds": 1800,
                    "expires_at": "2026-12-26T10:30:00+00:00",
                    "mock_mode": True,
                },
                "timestamp": "2026-12-26T10:00:00+00:00",
                "sequence_number": 1,
            }
        }
    )

    event_id: str = Field(
        default_factory=lambda: f"evt-{uuid.uuid4().hex[:8]}",
        description="Unique event ID",
    )
    session_id: str = Field(..., description="Associated session ID")
    event_type: str = Field(..., description="Type of event (e.g. session.started, session.paused)")
    payload: Dict[str, Any] = Field(
        default_factory=dict,
        description="Structured event payload",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Event UTC timestamp",
    )
    sequence_number: Optional[int] = Field(
        default=None,
        description="Strictly monotonic event sequence number within the session",
    )


class Session(BaseModel):
    """Representation of an AI Voicebot session."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "session_id": "sess-a1b2c3d4e5",
                "user_id": "student-alice",
                "state": "active",
                "metadata": {
                    "mode": "mock",
                    "team": "SDE 7",
                    "workstream": "W5: Backend, Sessions and Observability",
                    "subject": "Calculus",
                },
                "created_at": "2026-12-26T10:00:00+00:00",
                "updated_at": "2026-12-26T10:00:00+00:00",
                "expires_at": "2026-12-26T10:30:00+00:00",
                "ended_at": None,
            }
        }
    )

    session_id: str = Field(..., description="Unique session identifier")
    user_id: Optional[str] = Field(None, description="Optional user identifier")
    state: SessionState = Field(
        default=SessionState.ACTIVE,
        description="Current state of the session",
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Arbitrary session metadata",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Creation UTC timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Last update UTC timestamp",
    )
    expires_at: Optional[datetime] = Field(
        None,
        description="Expiration UTC timestamp",
    )
    ended_at: Optional[datetime] = Field(
        None,
        description="Terminal end UTC timestamp",
    )

    def transition_to(self, new_state: SessionState) -> bool:
        """Enforce transition rules and update state.

        Returns:
            True if state changed, False if already in the target state (idempotent no-op).
        """
        if self.state == new_state:
            return False

        allowed = VALID_TRANSITIONS.get(self.state, set())
        if new_state not in allowed:
            raise InvalidStateTransitionError(
                current_state=self.state.value,
                target_state=new_state.value,
                reason=f"Transition from '{self.state.value}' to '{new_state.value}' is not permitted.",
            )

        now = datetime.now(timezone.utc)
        self.state = new_state
        self.updated_at = now
        if new_state in TERMINAL_STATES:
            self.ended_at = now

        return True

    def is_expired(self, current_time: Optional[datetime] = None) -> bool:
        """Check whether the session has passed its expiration time."""
        if self.state in TERMINAL_STATES:
            return False
        if self.expires_at is None:
            return False
        now = current_time or datetime.now(timezone.utc)
        return now >= self.expires_at


class CreateSessionRequest(BaseModel):
    """Request payload to initiate a session."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "user_id": "student-alice",
                "metadata": {"subject": "Computer Science", "topic": "CS-101"},
                "ttl_seconds": 1800,
            }
        }
    )

    user_id: Optional[str] = Field(
        None,
        description="Optional ID of the user initiating the session",
        max_length=128,
    )
    metadata: Optional[Dict[str, Any]] = Field(
        default_factory=dict,
        description="Optional session metadata",
    )
    ttl_seconds: Optional[int] = Field(
        None,
        gt=0,
        le=604800,
        description="Optional custom session TTL in seconds",
    )


class LifecycleActionRequest(BaseModel):
    """Payload for lifecycle action requests (pause, resume, stop, expire)."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {"reason": "Requested by user"}
        }
    )

    reason: Optional[str] = Field(
        None,
        max_length=256,
        description="Optional explanation for the action",
    )


class PauseSessionRequest(LifecycleActionRequest):
    """Payload to pause a session."""

    model_config = ConfigDict(
        json_schema_extra={"example": {"reason": "Student paused for a short break"}}
    )


class ResumeSessionRequest(LifecycleActionRequest):
    """Payload to resume a paused session."""

    model_config = ConfigDict(
        json_schema_extra={"example": {"reason": "Student returned to the session"}}
    )


class StopSessionRequest(LifecycleActionRequest):
    """Payload to stop/complete a session."""

    model_config = ConfigDict(
        json_schema_extra={"example": {"reason": "Tutoring session completed"}}
    )


class ExpireSessionRequest(LifecycleActionRequest):
    """Payload to explicitly expire a session."""

    model_config = ConfigDict(
        json_schema_extra={"example": {"reason": "Session TTL expired"}}
    )


class MockSessionData(BaseModel):
    """Data payload returned on mock session initialization."""

    session: Session
    event: SessionEvent


class MockSessionResponse(BaseModel):
    """Successful mock session creation response envelope."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": True,
                "data": {
                    "session": {
                        "session_id": "sess-a1b2c3d4e5",
                        "user_id": "student-alice",
                        "state": "active",
                        "metadata": {
                            "mode": "mock",
                            "team": "SDE 7",
                            "workstream": "W5: Backend, Sessions and Observability",
                        },
                        "created_at": "2026-12-26T10:00:00+00:00",
                        "updated_at": "2026-12-26T10:00:00+00:00",
                        "expires_at": "2026-12-26T10:30:00+00:00",
                        "ended_at": None,
                    },
                    "event": {
                        "event_id": "evt-a1b2c3d4e5",
                        "session_id": "sess-a1b2c3d4e5",
                        "event_type": "session.started",
                        "payload": {
                            "message": "Voice session initialized successfully",
                            "user_id": "student-alice",
                            "ttl_seconds": 1800,
                            "expires_at": "2026-12-26T10:30:00+00:00",
                            "mock_mode": True,
                        },
                        "timestamp": "2026-12-26T10:00:00+00:00",
                        "sequence_number": 1,
                    },
                },
            }
        }
    )

    success: bool = Field(True, description="Success status")
    data: MockSessionData


class SingleSessionResponse(BaseModel):
    """Single session lookup response envelope."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": True,
                "data": {
                    "session_id": "sess-a1b2c3d4e5",
                    "user_id": "student-alice",
                    "state": "active",
                    "metadata": {
                        "mode": "mock",
                        "team": "SDE 7",
                        "workstream": "W5: Backend, Sessions and Observability",
                    },
                    "created_at": "2026-12-26T10:00:00+00:00",
                    "updated_at": "2026-12-26T10:00:00+00:00",
                    "expires_at": "2026-12-26T10:30:00+00:00",
                    "ended_at": None,
                },
            }
        }
    )

    success: bool = Field(True, description="Success status")
    data: Session


class SessionLifecycleResponse(BaseModel):
    """Lifecycle operation response envelope."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": True,
                "data": {
                    "session_id": "sess-a1b2c3d4e5",
                    "user_id": "student-alice",
                    "state": "paused",
                    "metadata": {
                        "mode": "mock",
                        "team": "SDE 7",
                        "workstream": "W5: Backend, Sessions and Observability",
                        "pause_reason": "Student paused for a short break",
                        "paused_at": "2026-12-26T10:05:00+00:00",
                    },
                    "created_at": "2026-12-26T10:00:00+00:00",
                    "updated_at": "2026-12-26T10:05:00+00:00",
                    "expires_at": "2026-12-26T10:30:00+00:00",
                    "ended_at": None,
                },
                "event": {
                    "event_id": "evt-pause-12345678",
                    "session_id": "sess-a1b2c3d4e5",
                    "event_type": "session.paused",
                    "payload": {
                        "reason": "Student paused for a short break",
                        "paused_at": "2026-12-26T10:05:00+00:00",
                    },
                    "timestamp": "2026-12-26T10:05:00+00:00",
                    "sequence_number": 2,
                },
            }
        }
    )

    success: bool = Field(True, description="Success status")
    data: Session
    event: Optional[SessionEvent] = Field(None, description="Generated lifecycle event, if state changed")


class SessionEventsResponse(BaseModel):
    """Response containing events for a specific session."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": True,
                "session_id": "sess-a1b2c3d4e5",
                "events": [
                    {
                        "event_id": "evt-a1b2c3d4e5",
                        "session_id": "sess-a1b2c3d4e5",
                        "event_type": "session.started",
                        "payload": {
                            "message": "Voice session initialized successfully",
                            "user_id": "student-alice",
                            "ttl_seconds": 1800,
                            "expires_at": "2026-12-26T10:30:00+00:00",
                            "mock_mode": True,
                        },
                        "timestamp": "2026-12-26T10:00:00+00:00",
                        "sequence_number": 1,
                    }
                ],
                "total": 1,
            }
        }
    )

    success: bool = Field(True, description="Success status")
    session_id: str
    events: List[SessionEvent]
    total: int


class SessionInteractionRequest(BaseModel):
    """Request payload to trigger an end-to-end gateway interaction in a session."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "user_query": "What is the syllabus and prerequisite for CS-101?",
                "audio_base64": None,
                "workflow_goal": "academic_lookup",
                "timeout_seconds": 10.0,
            }
        }
    )

    user_query: Optional[str] = Field(
        None,
        description="Optional text query override (skips audio input/transcription if provided)",
    )
    audio_base64: Optional[str] = Field(
        None,
        description="Optional base64 encoded audio bytes",
    )
    workflow_goal: Optional[str] = Field(
        None,
        description="Optional specific goal for the workflow engine",
    )
    timeout_seconds: Optional[float] = Field(
        10.0,
        gt=0,
        le=120.0,
        description="Timeout in seconds for complete interaction flow",
    )


class SessionInteractionResponse(BaseModel):
    """Response payload for end-to-end gateway interaction."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": True,
                "session_id": "sess-a1b2c3d4e5",
                "audio": None,
                "transcript": {
                    "text": "What is the syllabus and prerequisite for CS-101?",
                    "is_final": True,
                    "confidence": 1.0,
                    "language": "en-US",
                    "segments_count": 0,
                    "metadata": {"source": "direct_text_override"},
                },
                "reasoning": {
                    "result_id": "rsn-12345678",
                    "query": "What is the syllabus and prerequisite for CS-101?",
                    "intent": "explain_concept",
                    "response_text": "CS-101 (Introduction to Computer Science) covers foundational programming concepts in Python, algorithmic problem-solving, and elementary data structures. Prerequisite: MATH-100 or equivalent.",
                    "confidence_score": 0.95,
                    "grounded_sources": ["catalog:cs-101", "syllabus:2026-fall"],
                    "reasoning_steps": [
                        "Classified student query intent as 'explain_concept'.",
                        "Retrieved course catalog entry for CS-101.",
                        "Grounded response in syllabus:2026-fall and course prerequisites.",
                    ],
                    "suggested_action": "academic_lookup",
                    "suggested_action_params": {"course_code": "CS-101"},
                    "metadata": {"source": "MockReasoningGatewayAdapter"},
                },
                "workflow": {
                    "workflow_id": "wf-12345678",
                    "goal": "academic_lookup",
                    "success": True,
                    "status": "succeeded",
                    "output": {
                        "goal": "academic_lookup",
                        "session_id": "sess-a1b2c3d4e5",
                        "result_summary": "Successfully completed academic workflow for goal: 'academic_lookup'.",
                        "student_record": {
                            "academic_standing": "Good",
                            "eligible_courses": ["CS-101", "MATH-201"],
                        },
                    },
                    "error": None,
                    "executed_steps_count": 1,
                    "metadata": {"source": "MockWorkflowGatewayAdapter"},
                },
                "events_emitted": [
                    "evt-gw-11111111",
                    "evt-gw-22222222",
                    "evt-gw-33333333",
                    "evt-gw-44444444",
                ],
            }
        }
    )

    success: bool = Field(True, description="Success status")
    session_id: str
    audio: Optional[Dict[str, Any]] = Field(None, description="Audio processing stage result")
    transcript: Optional[Dict[str, Any]] = Field(None, description="Transcription stage result")
    reasoning: Optional[Dict[str, Any]] = Field(None, description="Reasoning stage result")
    workflow: Optional[Dict[str, Any]] = Field(None, description="Workflow execution result")
    events_emitted: List[str] = Field(default_factory=list, description="IDs of events recorded during interaction")
