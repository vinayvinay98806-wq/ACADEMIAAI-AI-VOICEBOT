"""Week 4 tests validating generated OpenAPI schema, examples, and Swagger UI (D26-D27)."""

import pytest
from fastapi.testclient import TestClient

from app.models.errors import ErrorEnvelope
from app.models.health import HealthResponse, ReadinessResponse
from app.models.session import (
    CreateSessionRequest,
    ExpireSessionRequest,
    MockSessionResponse,
    PauseSessionRequest,
    ResumeSessionRequest,
    SessionEventsResponse,
    SessionInteractionRequest,
    SessionInteractionResponse,
    SessionLifecycleResponse,
    SingleSessionResponse,
    StopSessionRequest,
)
from app.routers.health import AggregatedHealthResponse
from app.routers.sessions import TransitionStateRequest


def test_openapi_json_and_docs_accessible(client: TestClient):
    """Verify /openapi.json, /docs, and /redoc render cleanly."""
    schema_res = client.get("/openapi.json")
    assert schema_res.status_code == 200
    schema = schema_res.json()
    assert schema["openapi"].startswith("3.")
    assert "paths" in schema

    docs_res = client.get("/docs")
    assert docs_res.status_code == 200
    assert "swagger-ui" in docs_res.text.lower()

    redoc_res = client.get("/redoc")
    assert redoc_res.status_code == 200
    assert "redoc" in redoc_res.text.lower()


def test_all_endpoints_have_response_examples(client: TestClient):
    """Every health and session endpoint defines OpenAPI response examples matching its media type."""
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]

    expected_ops = [
        ("get", "/health", "200", "application/json"),
        ("get", "/ready", "200", "application/json"),
        ("get", "/health/aggregated", "200", "application/json"),
        ("get", "/api/v1/health", "200", "application/json"),
        ("get", "/api/v1/ready", "200", "application/json"),
        ("get", "/api/v1/health/aggregated", "200", "application/json"),
        ("post", "/api/v1/sessions", "201", "application/json"),
        ("post", "/api/v1/sessions/mock", "201", "application/json"),
        ("get", "/api/v1/sessions", "200", "application/json"),
        ("get", "/api/v1/sessions/{session_id}", "200", "application/json"),
        ("post", "/api/v1/sessions/{session_id}/pause", "200", "application/json"),
        ("post", "/api/v1/sessions/{session_id}/resume", "200", "application/json"),
        ("post", "/api/v1/sessions/{session_id}/stop", "200", "application/json"),
        ("post", "/api/v1/sessions/{session_id}/expire", "200", "application/json"),
        ("post", "/api/v1/sessions/{session_id}/transition", "200", "application/json"),
        ("get", "/api/v1/sessions/{session_id}/events", "200", "application/json"),
        ("get", "/api/v1/sessions/{session_id}/events/stream", "200", "text/event-stream"),
        ("post", "/api/v1/sessions/{session_id}/interact", "200", "application/json"),
    ]

    for method, path, status_code, media_type in expected_ops:
        assert path in paths, f"Missing path {path}"
        assert method in paths[path], f"Missing method {method} on {path}"
        resp = paths[path][method]["responses"][status_code]
        media = resp["content"][media_type]
        assert "example" in media or "examples" in media, (
            f"Missing OpenAPI example for {method.upper()} {path} {status_code} {media_type}"
        )


def test_sse_response_documents_event_stream_format(client: TestClient):
    """SSE endpoint documents text/event-stream media type with id/event/data fields."""
    schema = client.get("/openapi.json").json()
    sse_content = schema["paths"]["/api/v1/sessions/{session_id}/events/stream"]["get"]["responses"]["200"]["content"]
    assert "text/event-stream" in sse_content
    example = sse_content["text/event-stream"]["example"]
    assert "event: session.started" in example
    assert "id: " in example
    assert "data: " in example


def test_openapi_examples_validate_against_pydantic_models(client: TestClient):
    """Every OpenAPI request, success response, and error example validates against its actual Pydantic model."""
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]

    response_model_map = [
        ("get", "/health", "200", HealthResponse),
        ("get", "/ready", "200", ReadinessResponse),
        ("get", "/health/aggregated", "200", AggregatedHealthResponse),
        ("post", "/api/v1/sessions", "201", MockSessionResponse),
        ("post", "/api/v1/sessions/mock", "201", MockSessionResponse),
        ("get", "/api/v1/sessions/{session_id}", "200", SingleSessionResponse),
        ("post", "/api/v1/sessions/{session_id}/pause", "200", SessionLifecycleResponse),
        ("post", "/api/v1/sessions/{session_id}/resume", "200", SessionLifecycleResponse),
        ("post", "/api/v1/sessions/{session_id}/stop", "200", SessionLifecycleResponse),
        ("post", "/api/v1/sessions/{session_id}/expire", "200", SessionLifecycleResponse),
        ("post", "/api/v1/sessions/{session_id}/transition", "200", SingleSessionResponse),
        ("get", "/api/v1/sessions/{session_id}/events", "200", SessionEventsResponse),
        ("post", "/api/v1/sessions/{session_id}/interact", "200", SessionInteractionResponse),
    ]

    for method, path, code, model_cls in response_model_map:
        media = paths[path][method]["responses"][code]["content"]["application/json"]
        if "example" in media:
            model_cls.model_validate(media["example"])
        if "examples" in media:
            for item in media["examples"].values():
                model_cls.model_validate(item["value"])

    # Validate typed error envelope examples on every session endpoint
    for path, methods in paths.items():
        if not path.startswith("/api/v1/sessions"):
            continue
        for method, spec in methods.items():
            for code, resp in spec["responses"].items():
                if code.startswith(("4", "5")):
                    example = resp["content"]["application/json"]["example"]
                    ErrorEnvelope.model_validate(example)

    request_model_map = [
        ("post", "/api/v1/sessions", CreateSessionRequest),
        ("post", "/api/v1/sessions/mock", CreateSessionRequest),
        ("post", "/api/v1/sessions/{session_id}/pause", PauseSessionRequest),
        ("post", "/api/v1/sessions/{session_id}/resume", ResumeSessionRequest),
        ("post", "/api/v1/sessions/{session_id}/stop", StopSessionRequest),
        ("post", "/api/v1/sessions/{session_id}/expire", ExpireSessionRequest),
        ("post", "/api/v1/sessions/{session_id}/transition", TransitionStateRequest),
        ("post", "/api/v1/sessions/{session_id}/interact", SessionInteractionRequest),
    ]

    for method, path, model_cls in request_model_map:
        req_media = paths[path][method]["requestBody"]["content"]["application/json"]
        assert "examples" in req_media, f"Missing requestBody examples for {method.upper()} {path}"
        for item in req_media["examples"].values():
            model_cls.model_validate(item["value"])
