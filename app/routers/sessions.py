"""Session management, lifecycle operations, event streaming, and gateway interaction routes."""

import asyncio
import base64
import json
from typing import Any, AsyncGenerator, Dict, List, Optional, Set
from fastapi import APIRouter, Body, Depends, Header, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.exceptions import InvalidStateTransitionError
from app.core.logging import logger
from app.gateways.coordinator import GatewayCoordinator, get_gateway_coordinator
from app.gateways.protocols import AudioChunkData
from app.models.errors import ErrorEnvelope
from app.models.session import (
    CreateSessionRequest,
    ExpireSessionRequest,
    MockSessionData,
    MockSessionResponse,
    PauseSessionRequest,
    ResumeSessionRequest,
    SessionEventsResponse,
    SessionInteractionRequest,
    SessionInteractionResponse,
    SessionLifecycleResponse,
    SessionState,
    SingleSessionResponse,
    StopSessionRequest,
    TERMINAL_STATES,
)
from app.repositories.in_memory_session import (
    InMemorySessionRepository,
    get_session_repository,
)
from app.services.session_service import SessionService, get_session_service

router = APIRouter(prefix="/sessions", tags=["Sessions"])


class TransitionStateRequest(BaseModel):
    """Payload to request a session state transition."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "target_state": "paused",
                "reason": "Temporarily pausing session",
            }
        }
    )

    target_state: SessionState = Field(..., description="Desired target state")
    reason: Optional[str] = Field(None, description="Optional transition reason")


# Reusable OpenAPI typed error responses
_ERR_401 = {
    "model": ErrorEnvelope,
    "description": "Missing authentication credentials when auth is enabled.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "UNAUTHORIZED",
                    "message": "Authentication required. Provide 'Authorization: Bearer <token>' or 'X-API-Key'.",
                    "request_id": "req-112233445566",
                    "details": None,
                },
            }
        }
    },
}

_ERR_403 = {
    "model": ErrorEnvelope,
    "description": "Invalid authentication credentials when auth is enabled.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "FORBIDDEN",
                    "message": "Invalid authentication credentials.",
                    "request_id": "req-112233445566",
                    "details": None,
                },
            }
        }
    },
}

_ERR_404 = {
    "model": ErrorEnvelope,
    "description": "Session not found.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "NOT_FOUND",
                    "message": "Session not found with ID: sess-unknown",
                    "request_id": "req-112233445566",
                    "details": {"session_id": "sess-unknown"},
                },
            }
        }
    },
}

_ERR_409 = {
    "model": ErrorEnvelope,
    "description": "Invalid session state transition.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "INVALID_STATE_TRANSITION",
                    "message": "Cannot transition session from 'completed' to 'active'. Reason: Transition from 'completed' to 'active' is not permitted.",
                    "request_id": "req-112233445566",
                    "details": {
                        "current_state": "completed",
                        "target_state": "active",
                        "reason": "Transition from 'completed' to 'active' is not permitted.",
                    },
                },
            }
        }
    },
}

_ERR_413 = {
    "model": ErrorEnvelope,
    "description": "Request body exceeds configured maximum payload size.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "PAYLOAD_TOO_LARGE",
                    "message": "Request payload exceeds maximum allowed size of 1048576 bytes.",
                    "request_id": "req-112233445566",
                    "details": {"max_bytes": 1048576, "received_bytes": 1100000},
                },
            }
        }
    },
}

_ERR_422 = {
    "model": ErrorEnvelope,
    "description": "Request validation failed or malformed JSON body.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request payload validation failed.",
                    "request_id": "req-112233445566",
                    "details": [
                        {
                            "field": "body -> ttl_seconds",
                            "issue": "Input should be greater than 0",
                            "type": "greater_than",
                        }
                    ],
                },
            }
        }
    },
}

_ERR_429 = {
    "model": ErrorEnvelope,
    "description": "Rate limit exceeded.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "RATE_LIMIT_EXCEEDED",
                    "message": "Rate limit exceeded. Maximum 100 requests per 60s allowed.",
                    "request_id": "req-112233445566",
                    "details": {
                        "limit": 100,
                        "window_seconds": 60.0,
                        "retry_after_seconds": 60,
                    },
                },
            }
        }
    },
}

_ERR_502 = {
    "model": ErrorEnvelope,
    "description": "Downstream module gateway failure.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "GATEWAY_ERROR",
                    "message": "Gateway failure in module 'W3_Reasoning': Upstream error",
                    "request_id": "req-112233445566",
                    "details": {"module": "W3_Reasoning", "error": "Upstream error", "extra": None},
                },
            }
        }
    },
}

_ERR_504 = {
    "model": ErrorEnvelope,
    "description": "Downstream module gateway timed out.",
    "content": {
        "application/json": {
            "example": {
                "success": False,
                "error": {
                    "code": "GATEWAY_TIMEOUT",
                    "message": "Gateway call to module 'W3_Reasoning' timed out after 10.0s.",
                    "request_id": "req-112233445566",
                    "details": {"module": "W3_Reasoning", "timeout_seconds": 10.0},
                },
            }
        }
    },
}


def _lifecycle_response_example(state: str, event_type: str, reason: str, meta_key: str, ts_key: str) -> Dict[str, Any]:
    return {
        "description": f"Session transitioned to '{state}' (or returned idempotently if already '{state}').",
        "content": {
            "application/json": {
                "example": {
                    "success": True,
                    "data": {
                        "session_id": "sess-a1b2c3d4e5",
                        "user_id": "student-alice",
                        "state": state,
                        "metadata": {
                            "mode": "mock",
                            "team": "SDE 7",
                            "workstream": "W5: Backend, Sessions and Observability",
                            meta_key: reason,
                            ts_key: "2026-12-26T10:05:00+00:00",
                        },
                        "created_at": "2026-12-26T10:00:00+00:00",
                        "updated_at": "2026-12-26T10:05:00+00:00",
                        "expires_at": "2026-12-26T10:30:00+00:00",
                        "ended_at": "2026-12-26T10:05:00+00:00" if state in ("completed", "expired") else None,
                    },
                    "event": {
                        "event_id": "evt-lc-12345678",
                        "session_id": "sess-a1b2c3d4e5",
                        "event_type": event_type,
                        "payload": {"reason": reason},
                        "timestamp": "2026-12-26T10:05:00+00:00",
                        "sequence_number": 2,
                    },
                }
            }
        },
    }


# ============================================================================
# 1. SESSION CREATION ENDPOINTS
# ============================================================================

@router.post(
    "",
    response_model=MockSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a Session",
    description="Initiates a new voice session with configurable user ID, metadata, and TTL.",
    responses={
        201: {
            "description": "Session created successfully.",
            "content": {
                "application/json": {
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
                                    "subject": "Computer Science",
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
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def create_session(
    request: Optional[CreateSessionRequest] = Body(
        default=None,
        openapi_examples={
            "custom": {
                "summary": "Custom user, metadata, and TTL",
                "value": {
                    "user_id": "student-alice",
                    "metadata": {"subject": "Computer Science", "topic": "CS-101"},
                    "ttl_seconds": 1800,
                },
            },
            "minimal": {
                "summary": "Empty defaults (anonymous user, default TTL)",
                "value": {},
            },
        },
    ),
    service: SessionService = Depends(get_session_service),
) -> MockSessionResponse:
    """Create a standard session with initial event."""
    session, event = await service.create_session(request, is_mock=False)
    return MockSessionResponse(
        success=True,
        data=MockSessionData(
            session=session,
            event=event,
        ),
    )


@router.post(
    "/mock",
    response_model=MockSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a Mock Session",
    description="Initializes a deterministic mock voice session and produces an initial mock event without external AI services.",
    responses={
        201: {
            "description": "Mock session initialized successfully.",
            "content": {
                "application/json": {
                    "example": {
                        "success": True,
                        "data": {
                            "session": {
                                "session_id": "mock-sess-a1b2c3d4e5",
                                "user_id": "student-mock",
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
                                "event_id": "mock-evt-a1b2c3d4e5",
                                "session_id": "mock-sess-a1b2c3d4e5",
                                "event_type": "session.started",
                                "payload": {
                                    "message": "Voice session initialized successfully",
                                    "user_id": "student-mock",
                                    "ttl_seconds": 1800,
                                    "expires_at": "2026-12-26T10:30:00+00:00",
                                    "mock_mode": True,
                                    "bot_name": "Academiaai-Voicebot",
                                    "audio_channel": "mock-stream",
                                    "sample_rate_hz": 16000,
                                    "codec": "pcm_s16le",
                                    "initial_prompt": "Hello! Welcome to Academiaai. How can I assist you with your academic queries today?",
                                },
                                "timestamp": "2026-12-26T10:00:00+00:00",
                                "sequence_number": 1,
                            },
                        },
                    }
                }
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def start_mock_session(
    request: Optional[CreateSessionRequest] = Body(
        default=None,
        openapi_examples={
            "mock_user": {
                "summary": "Mock session for a specific student",
                "value": {"user_id": "student-mock", "metadata": {"course": "CS-101"}},
            }
        },
    ),
    service: SessionService = Depends(get_session_service),
) -> MockSessionResponse:
    """Start a mock session and generate initial mock event."""
    session, event = await service.create_session(request, is_mock=True)
    return MockSessionResponse(
        success=True,
        data=MockSessionData(
            session=session,
            event=event,
        ),
    )


# ============================================================================
# 2. LIFECYCLE OPERATION ENDPOINTS (DAY 8-9)
# ============================================================================

@router.post(
    "/{session_id}/pause",
    response_model=SessionLifecycleResponse,
    status_code=status.HTTP_200_OK,
    summary="Pause Session",
    description="Pauses an active or idle session. Idempotent if already paused.",
    responses={
        200: _lifecycle_response_example(
            "paused",
            "session.paused",
            "Student paused for a short break",
            "pause_reason",
            "paused_at",
        ),
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        409: _ERR_409,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def pause_session(
    session_id: str,
    payload: Optional[PauseSessionRequest] = Body(
        default=None,
        openapi_examples={
            "with_reason": {
                "summary": "Pause with reason",
                "value": {"reason": "Student paused for a short break"},
            }
        },
    ),
    service: SessionService = Depends(get_session_service),
) -> SessionLifecycleResponse:
    """Pause an active voice session."""
    reason = payload.reason if payload else None
    session, event = await service.pause_session(session_id, reason=reason)
    return SessionLifecycleResponse(success=True, data=session, event=event)


@router.post(
    "/{session_id}/resume",
    response_model=SessionLifecycleResponse,
    status_code=status.HTTP_200_OK,
    summary="Resume Session",
    description="Resumes a paused session back to active state. Idempotent if already active.",
    responses={
        200: _lifecycle_response_example(
            "active",
            "session.resumed",
            "Student returned to the session",
            "resume_reason",
            "resumed_at",
        ),
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        409: _ERR_409,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def resume_session(
    session_id: str,
    payload: Optional[ResumeSessionRequest] = Body(
        default=None,
        openapi_examples={
            "with_reason": {
                "summary": "Resume with reason",
                "value": {"reason": "Student returned to the session"},
            }
        },
    ),
    service: SessionService = Depends(get_session_service),
) -> SessionLifecycleResponse:
    """Resume a paused voice session."""
    reason = payload.reason if payload else None
    session, event = await service.resume_session(session_id, reason=reason)
    return SessionLifecycleResponse(success=True, data=session, event=event)


@router.post(
    "/{session_id}/stop",
    response_model=SessionLifecycleResponse,
    status_code=status.HTTP_200_OK,
    summary="Stop Session",
    description="Stops and completes a session. Idempotent if already completed.",
    responses={
        200: _lifecycle_response_example(
            "completed",
            "session.stopped",
            "Tutoring session completed",
            "stop_reason",
            "stopped_at",
        ),
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        409: _ERR_409,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def stop_session(
    session_id: str,
    payload: Optional[StopSessionRequest] = Body(
        default=None,
        openapi_examples={
            "with_reason": {
                "summary": "Stop with reason",
                "value": {"reason": "Tutoring session completed"},
            }
        },
    ),
    service: SessionService = Depends(get_session_service),
) -> SessionLifecycleResponse:
    """Stop/complete a voice session."""
    reason = payload.reason if payload else None
    session, event = await service.stop_session(session_id, reason=reason)
    return SessionLifecycleResponse(success=True, data=session, event=event)


@router.post(
    "/{session_id}/expire",
    response_model=SessionLifecycleResponse,
    status_code=status.HTTP_200_OK,
    summary="Expire Session",
    description="Explicitly expires a session. Idempotent if already expired.",
    responses={
        200: _lifecycle_response_example(
            "expired",
            "session.expired",
            "Session TTL expired",
            "expire_reason",
            "expired_at",
        ),
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        409: _ERR_409,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def expire_session(
    session_id: str,
    payload: Optional[ExpireSessionRequest] = Body(
        default=None,
        openapi_examples={
            "with_reason": {
                "summary": "Expire with reason",
                "value": {"reason": "Session TTL expired"},
            }
        },
    ),
    service: SessionService = Depends(get_session_service),
) -> SessionLifecycleResponse:
    """Explicitly expire a voice session."""
    reason = payload.reason if payload else None
    session, event = await service.expire_session(session_id, reason=reason)
    return SessionLifecycleResponse(success=True, data=session, event=event)


# ============================================================================
# 3. QUERY & TRANSITION ENDPOINTS
# ============================================================================

@router.get(
    "/{session_id}",
    response_model=SingleSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Session by ID",
    description="Retrieves session details by session ID, applying auto-expiry if TTL elapsed.",
    responses={
        200: {
            "description": "Session details retrieved successfully.",
            "content": {
                "application/json": {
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
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def get_session(
    session_id: str,
    service: SessionService = Depends(get_session_service),
) -> SingleSessionResponse:
    """Retrieve session details."""
    session = await service.get_session(session_id, check_expiry=True)
    return SingleSessionResponse(success=True, data=session)


@router.get(
    "/{session_id}/events",
    response_model=SessionEventsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Session Events",
    description="Retrieves all recorded events for a given session ID in chronological order.",
    responses={
        200: {
            "description": "Ordered list of session events.",
            "content": {
                "application/json": {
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
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def get_session_events(
    session_id: str,
    since_id: Optional[str] = Query(None, description="Optional event ID to filter events after"),
    service: SessionService = Depends(get_session_service),
    repository: InMemorySessionRepository = Depends(get_session_repository),
) -> SessionEventsResponse:
    """Retrieve recorded events for a session."""
    await service.get_session(session_id, check_expiry=True)
    events = await repository.get_events(session_id, since_event_id=since_id)
    return SessionEventsResponse(
        success=True,
        session_id=session_id,
        events=events,
        total=len(events),
    )


@router.get(
    "",
    response_model=Dict[str, Any],
    status_code=status.HTTP_200_OK,
    summary="List Sessions",
    description="Lists all active or stored sessions, applying auto-expiry checks.",
    responses={
        200: {
            "description": "List of all stored sessions.",
            "content": {
                "application/json": {
                    "example": {
                        "success": True,
                        "sessions": [
                            {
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
                            }
                        ],
                        "total": 1,
                    }
                }
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        429: _ERR_429,
    },
)
async def list_sessions(
    service: SessionService = Depends(get_session_service),
) -> Dict[str, Any]:
    """List all stored sessions."""
    sessions = await service.list_sessions(check_expiry=True)
    return {
        "success": True,
        "sessions": [s.model_dump(mode="json") for s in sessions],
        "total": len(sessions),
    }


@router.post(
    "/{session_id}/transition",
    response_model=SingleSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Transition Session State",
    description="Enforces session state rules and transitions session to target state.",
    responses={
        200: {
            "description": "Session transitioned to target state (or returned idempotently).",
            "content": {
                "application/json": {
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
                                "pause_reason": "Temporarily pausing session",
                                "paused_at": "2026-12-26T10:05:00+00:00",
                            },
                            "created_at": "2026-12-26T10:00:00+00:00",
                            "updated_at": "2026-12-26T10:05:00+00:00",
                            "expires_at": "2026-12-26T10:30:00+00:00",
                            "ended_at": None,
                        },
                    }
                }
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        409: _ERR_409,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def transition_session(
    session_id: str,
    payload: TransitionStateRequest = Body(
        ...,
        openapi_examples={
            "pause": {
                "summary": "Transition to paused",
                "value": {"target_state": "paused", "reason": "Temporarily pausing session"},
            },
            "complete": {
                "summary": "Transition to completed",
                "value": {"target_state": "completed", "reason": "Conversation finished"},
            },
        },
    ),
    service: SessionService = Depends(get_session_service),
) -> SingleSessionResponse:
    """Transition session state following defined transition rules."""
    updated_session, _ = await service.transition_state(
        session_id=session_id,
        target_state=payload.target_state,
        reason=payload.reason,
    )
    return SingleSessionResponse(success=True, data=updated_session)


# ============================================================================
# 4. EVENT STREAMING ENDPOINT WITH ATOMIC REPLAY (DAY 17-18)
# ============================================================================

@router.get(
    "/{session_id}/events/stream",
    summary="Stream Session Events (SSE)",
    description=(
        "Streams session events in chronological order via Server-Sent Events (SSE). "
        "Guarantees zero missed events via atomic replay and reconnect support using "
        "`Last-Event-ID` header or `since_id` query parameter."
    ),
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-Sent Events stream (`text/event-stream`).",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "example": (
                        ": connected to session sess-a1b2c3d4e5\n\n"
                        "id: evt-a1b2c3d4e5\n"
                        "event: session.started\n"
                        'data: {"event_id":"evt-a1b2c3d4e5","session_id":"sess-a1b2c3d4e5","event_type":"session.started","payload":{"message":"Voice session initialized successfully","user_id":"student-alice","ttl_seconds":1800,"expires_at":"2026-12-26T10:30:00+00:00","mock_mode":true},"timestamp":"2026-12-26T10:00:00+00:00","sequence_number":1}\n\n'
                    ),
                }
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        422: _ERR_422,
        429: _ERR_429,
    },
)
async def stream_session_events(
    session_id: str,
    request: Request,
    since_id: Optional[str] = Query(None, description="Event ID to replay after"),
    follow: bool = Query(False, description="Whether to keep the connection open for live events"),
    last_event_id_header: Optional[str] = Header(None, alias="Last-Event-ID"),
    service: SessionService = Depends(get_session_service),
    repository: InMemorySessionRepository = Depends(get_session_repository),
) -> StreamingResponse:
    """Server-Sent Events (SSE) endpoint with atomic replay boundary synchronization."""
    session = await service.get_session(session_id, check_expiry=True)
    header_cursor = last_event_id_header.strip() if last_event_id_header else None
    query_cursor = since_id.strip() if since_id else None
    effective_since_id = header_cursor or query_cursor or None

    # Atomically capture replay boundary and register live queue under single lock
    historical_events, queue = await repository.subscribe_and_replay(
        session_id=session_id,
        since_event_id=effective_since_id,
    )

    async def sse_generator() -> AsyncGenerator[str, None]:
        seen_event_ids: Set[str] = set()
        last_sent_id = effective_since_id
        overflow_notified = False

        try:
            # Initial SSE acknowledgement comment
            yield f": connected to session {session_id}\n\n"

            # 1. Replay historical events captured at registration
            for evt in historical_events:
                seen_event_ids.add(evt.event_id)
                last_sent_id = evt.event_id
                payload_json = json.dumps(evt.model_dump(mode="json"))
                yield f"id: {evt.event_id}\nevent: {evt.event_type}\ndata: {payload_json}\n\n"

            # 2. If follow is False or session is terminal, clean up and exit
            if not follow or session.state in TERMINAL_STATES:
                if session.state in TERMINAL_STATES:
                    yield ": session ended\n\n"
                return

            # 3. Stream live events from the registered queue
            while True:
                if await request.is_disconnected():
                    logger.info("SSE client disconnected from session %s", session_id)
                    break

                # Emit overflow warning once per overflow condition to avoid flooding
                if not overflow_notified and await repository.has_overflowed(session_id, queue):
                    overflow_notified = True
                    logger.warning("SSE queue overflow observed for session %s", session_id)
                    overflow_payload = json.dumps({
                        "warning": "Buffer overflow detected. Some live events were dropped.",
                        "last_delivered_event_id": last_sent_id,
                        "action": "Reconnect with Last-Event-ID to replay missing events.",
                    })
                    yield f"event: stream.overflow\ndata: {overflow_payload}\n\n"

                try:
                    event = await asyncio.wait_for(queue.get(), timeout=1.0)
                    # Deduplicate in case event was present in historical slice
                    if event.event_id not in seen_event_ids:
                        seen_event_ids.add(event.event_id)
                        last_sent_id = event.event_id
                        payload_json = json.dumps(event.model_dump(mode="json"))
                        yield f"id: {event.event_id}\nevent: {event.event_type}\ndata: {payload_json}\n\n"

                    # If session reaches a terminal state, complete stream
                    if event.event_type in ("session.stopped", "session.expired") or event.payload.get("new_state") in ("completed", "expired", "failed"):
                        yield ": session ended\n\n"
                        break
                except asyncio.TimeoutError:
                    # Keep-alive heartbeat comment
                    yield ": ping\n\n"

        finally:
            await repository.unsubscribe_events(session_id, queue)

    headers = {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(sse_generator(), media_type="text/event-stream", headers=headers)


# ============================================================================
# 5. CROSS-WORKSTREAM INTERACTION ENDPOINT (DAY 15-16, 21)
# ============================================================================

@router.post(
    "/{session_id}/interact",
    response_model=SessionInteractionResponse,
    status_code=status.HTTP_200_OK,
    summary="Cross-Workstream Voice Co-Pilot Interaction",
    description="Runs the integration pipeline: Audio -> Transcription -> Context/Reasoning -> Workflow -> Session Events.",
    responses={
        200: {
            "description": "Interaction pipeline completed successfully.",
            "content": {
                "application/json": {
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
            },
        },
        401: _ERR_401,
        403: _ERR_403,
        404: _ERR_404,
        409: _ERR_409,
        413: _ERR_413,
        422: _ERR_422,
        429: _ERR_429,
        502: _ERR_502,
        504: _ERR_504,
    },
)
async def process_session_interaction(
    session_id: str,
    payload: Optional[SessionInteractionRequest] = Body(
        default=None,
        openapi_examples={
            "text_query": {
                "summary": "Direct text query interaction",
                "value": {
                    "user_query": "What is the syllabus and prerequisite for CS-101?",
                    "workflow_goal": "academic_lookup",
                    "timeout_seconds": 10.0,
                },
            },
            "mock_audio": {
                "summary": "Synthetic mock audio interaction",
                "value": {"timeout_seconds": 10.0},
            },
        },
    ),
    service: SessionService = Depends(get_session_service),
    coordinator: GatewayCoordinator = Depends(get_gateway_coordinator),
) -> SessionInteractionResponse:
    """Execute end-to-end integration flow within an active session."""
    session = await service.get_session(session_id, check_expiry=True)
    if session.state in TERMINAL_STATES:
        raise InvalidStateTransitionError(
            current_state=session.state.value,
            target_state="active",
            reason=f"Cannot interact in terminal session state '{session.state.value}'.",
        )

    req = payload or SessionInteractionRequest()
    audio_chunk: Optional[AudioChunkData] = None

    if req.audio_base64:
        try:
            raw_bytes = base64.b64decode(req.audio_base64)
            audio_chunk = AudioChunkData(
                data=raw_bytes,
                sequence_number=1,
                is_speech=True,
                metadata={"source": "client_upload_base64"},
            )
        except Exception as exc:
            logger.warning("Failed to decode audio_base64 payload")

    result = await coordinator.process_interaction(
        session_id=session_id,
        user_query=req.user_query,
        audio_chunk=audio_chunk,
        workflow_goal=req.workflow_goal,
        timeout_seconds=req.timeout_seconds,
    )

    return SessionInteractionResponse(
        success=True,
        session_id=session_id,
        audio=result.audio_chunk.to_dict() if result.audio_chunk else None,
        transcript=result.transcript.to_dict() if result.transcript else None,
        reasoning=result.reasoning.to_dict() if result.reasoning else None,
        workflow=result.workflow.to_dict() if result.workflow else None,
        events_emitted=result.events_emitted,
    )
