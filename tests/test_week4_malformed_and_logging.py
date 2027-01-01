"""Week 4 tests for malformed requests, error envelopes, and log hygiene (D23, D25)."""

import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.core.logging import JSONLogFormatter, RequestContextFilter, setup_logging
from app.core.rate_limit import get_rate_limiter
from app.gateways.coordinator import GatewayCoordinator
from app.gateways.mock_adapters import (
    MockAudioGatewayAdapter,
    MockReasoningGatewayAdapter,
    MockTranscriptionGatewayAdapter,
    MockWorkflowGatewayAdapter,
)
from app.main import create_app
from app.repositories.in_memory_session import InMemorySessionRepository


@pytest.fixture(autouse=True)
def _reset_limiter():
    """Keep tests isolated from the global singleton rate limiter bucket."""
    get_rate_limiter().clear()
    yield
    get_rate_limiter().clear()


def _assert_error_envelope(response, expected_status: int, expected_code: str):
    assert response.status_code == expected_status
    body = response.json()
    assert body["success"] is False
    assert "error" in body
    assert body["error"]["code"] == expected_code
    assert body["error"]["request_id"]
    # Never expose tracebacks to clients
    serialized = json.dumps(body)
    assert "Traceback (most recent call last)" not in serialized
    assert 'File "' not in serialized
    return body


def test_malformed_json_across_write_endpoints(client: TestClient):
    """Malformed JSON payloads return 422 typed error envelopes on every write endpoint."""
    create_res = client.post("/api/v1/sessions")
    sess_id = create_res.json()["data"]["session"]["session_id"]

    endpoints = [
        "/api/v1/sessions",
        "/api/v1/sessions/mock",
        f"/api/v1/sessions/{sess_id}/pause",
        f"/api/v1/sessions/{sess_id}/resume",
        f"/api/v1/sessions/{sess_id}/stop",
        f"/api/v1/sessions/{sess_id}/expire",
        f"/api/v1/sessions/{sess_id}/transition",
        f"/api/v1/sessions/{sess_id}/interact",
    ]
    for path in endpoints:
        res = client.post(
            path,
            content="{not valid json",
            headers={"Content-Type": "application/json"},
        )
        _assert_error_envelope(res, 422, "VALIDATION_ERROR")


def test_incorrect_field_types_and_missing_required_fields(client: TestClient):
    """Incorrect field types and missing required fields return 422 typed error envelopes."""
    create_res = client.post("/api/v1/sessions")
    sess_id = create_res.json()["data"]["session"]["session_id"]

    cases = [
        ("/api/v1/sessions", {"user_id": 12345}),
        ("/api/v1/sessions", {"metadata": "not-a-dict"}),
        ("/api/v1/sessions", {"ttl_seconds": -5}),
        ("/api/v1/sessions", {"ttl_seconds": 99999999}),
        (f"/api/v1/sessions/{sess_id}/pause", {"reason": ["not", "a", "string"]}),
        (f"/api/v1/sessions/{sess_id}/transition", {}),  # missing required target_state
        (f"/api/v1/sessions/{sess_id}/transition", {"target_state": "invalid_state"}),
        (f"/api/v1/sessions/{sess_id}/interact", {"timeout_seconds": "very-slow"}),
        (f"/api/v1/sessions/{sess_id}/interact", {"timeout_seconds": 0}),
        (f"/api/v1/sessions/{sess_id}/interact", {"user_query": {"nested": "bad"}}),
    ]
    for path, payload in cases:
        res = client.post(path, json=payload)
        body = _assert_error_envelope(res, 422, "VALIDATION_ERROR")
        assert isinstance(body["error"]["details"], list)
        assert len(body["error"]["details"]) >= 1


def test_oversized_interact_body_returns_413(client: TestClient):
    """Oversized /interact payload (e.g., huge audio_base64) returns 413 typed error envelope."""
    create_res = client.post("/api/v1/sessions")
    sess_id = create_res.json()["data"]["session"]["session_id"]

    oversized = {"audio_base64": "A" * 1_100_000}
    res = client.post(f"/api/v1/sessions/{sess_id}/interact", json=oversized)
    _assert_error_envelope(res, 413, "PAYLOAD_TOO_LARGE")


def test_invalid_session_ids_and_invalid_state_transitions(client: TestClient):
    """Invalid session IDs return 404 and illegal transitions return 409 typed envelopes."""
    for bad_id in ("missing-123", "bad$id!@#", "00000000"):
        res = client.get(f"/api/v1/sessions/{bad_id}")
        _assert_error_envelope(res, 404, "NOT_FOUND")

    create_res = client.post("/api/v1/sessions")
    sess_id = create_res.json()["data"]["session"]["session_id"]
    assert client.post(f"/api/v1/sessions/{sess_id}/stop").status_code == 200

    for path, payload in (
        (f"/api/v1/sessions/{sess_id}/pause", {}),
        (f"/api/v1/sessions/{sess_id}/resume", {}),
        (f"/api/v1/sessions/{sess_id}/expire", {}),
        (f"/api/v1/sessions/{sess_id}/transition", {"target_state": "active"}),
        (f"/api/v1/sessions/{sess_id}/interact", {"user_query": "hi"}),
    ):
        res = client.post(path, json=payload)
        _assert_error_envelope(res, 409, "INVALID_STATE_TRANSITION")


def test_unhandled_exception_hides_details_from_client_and_logs():
    """Unhandled exceptions never expose raw exception text or stack trace to client or logs."""
    secret_value = "TOP_SECRET_CREDENTIAL_XYZ_98765"
    app = create_app()

    @app.get("/__test_boom")
    async def boom():
        raise RuntimeError(f"Database failed while using {secret_value}")

    stream = io.StringIO()
    test_logger = logging.getLogger("academiaai")
    with TestClient(app, raise_server_exceptions=False) as tc:
        orig_handlers = list(test_logger.handlers)
        handler = logging.StreamHandler(stream)
        handler.addFilter(RequestContextFilter())
        handler.setFormatter(JSONLogFormatter())
        test_logger.handlers = [handler]
        try:
            res = tc.get("/__test_boom")
        finally:
            test_logger.handlers = orig_handlers

    body = _assert_error_envelope(res, 500, "INTERNAL_SERVER_ERROR")
    assert secret_value not in json.dumps(body)

    log_output = stream.getvalue()
    assert secret_value not in log_output
    assert "RuntimeError" in log_output


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize(
    "msg,args,forbidden",
    [
        ("Payload audio_base64=%s", ("YWJjZGVmMTIzNDU2Nzg5MA==",), "YWJjZGVmMTIzNDU2Nzg5MA=="),
        ('{"transcript": "student private confession here"}', (), "student private confession here"),
        ("transcript='multiline\nprivate\ntext'", (), "private"),
        ("transcript=hello unquoted secret world", (), "secret"),
        ('{"user_query": "my secret medical question"}', (), "my secret medical question"),
        ('{"screen_payload": "sensitive screenshot bytes"}', (), "sensitive screenshot bytes"),
        ('{"image_data": "iVBORw0KGgoAAAANSUhEUg=="}', (), "iVBORw0KGgoAAAANSUhEUg=="),
        ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.supersecret", (), "supersecret"),
        ("Headers api_key=my-real-api-key-99999", (), "my-real-api-key-99999"),
        ("Config password=hunter2-super-secret", (), "hunter2-super-secret"),
        ("Detected sk-abcdefghijklmnopqrstuvwxyz123456", (), "abcdefghijklmnopqrstuvwxyz123456"),
        ("db database_url=postgresql://admin:pw@db.host/prod", (), "db.host"),
    ],
)
def test_log_formats_redact_all_sensitive_payloads(fmt, msg, args, forbidden):
    """Both text and JSON log formats sanitize credentials, headers, audio, transcripts, and screen data."""
    stream = io.StringIO()
    log = logging.getLogger(f"academiaai.hygiene.{fmt}")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    log.propagate = False

    handler = logging.StreamHandler(stream)
    handler.addFilter(RequestContextFilter())
    if fmt == "json":
        handler.setFormatter(JSONLogFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                "[req_id=%(request_id)s] [corr_id=%(correlation_id)s] [sess_id=%(session_id)s] %(message)s"
            )
        )
    log.addHandler(handler)

    log.info(msg, *args)
    output = stream.getvalue()
    assert forbidden not in output
    assert "REDACTED" in output

    if fmt == "json":
        parsed = json.loads(output.strip())
        assert "request_id" in parsed
        assert "correlation_id" in parsed
        assert "session_id" in parsed


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_exception_tracebacks_suppressed_in_text_and_json_logs(fmt):
    """Exception tracebacks containing sensitive values never appear in text or JSON logs."""
    secret = "VERY_SENSITIVE_EXCEPTION_SECRET_42"
    stream = io.StringIO()
    log = logging.getLogger(f"academiaai.exc.{fmt}")
    log.setLevel(logging.ERROR)
    log.handlers.clear()
    log.propagate = False

    handler = logging.StreamHandler(stream)
    handler.addFilter(RequestContextFilter())
    if fmt == "json":
        handler.setFormatter(JSONLogFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    log.addHandler(handler)

    try:
        raise ValueError(f"boom with {secret}")
    except ValueError:
        log.exception("Operation failed")

    output = stream.getvalue()
    assert secret not in output
    assert "Traceback (most recent call last)" not in output
    assert "ValueError" in output
    if fmt == "json":
        parsed = json.loads(output.strip())
        assert parsed["exception"] == "[Exception details suppressed]"


@pytest.mark.asyncio
async def test_gateway_failure_does_not_log_raw_exception_payload():
    """GatewayCoordinator logs only error type when a downstream adapter raises sensitive error text."""
    secret = "SENSITIVE_UPSTREAM_TRANSCRIPT_777"

    class FailingReasoning(MockReasoningGatewayAdapter):
        async def reason(self, query, session_id, context=None):
            raise RuntimeError(f"upstream failed on: {secret}")

    repo = InMemorySessionRepository()
    coord = GatewayCoordinator(
        audio_gateway=MockAudioGatewayAdapter(),
        transcription_gateway=MockTranscriptionGatewayAdapter(),
        reasoning_gateway=FailingReasoning(),
        workflow_gateway=MockWorkflowGatewayAdapter(),
        repository=repo,
    )

    stream = io.StringIO()
    app_logger = logging.getLogger("academiaai")
    orig_handlers = list(app_logger.handlers)
    handler = logging.StreamHandler(stream)
    handler.addFilter(RequestContextFilter())
    app_logger.handlers = [handler]
    try:
        with pytest.raises(Exception):
            await coord.process_interaction(session_id="sess-fail-log", user_query="hello")
    finally:
        app_logger.handlers = orig_handlers

    output = stream.getvalue()
    assert secret not in output
    assert "GatewayError" in output


def test_setup_logging_preserves_tracking_ids():
    """setup_logging configures text/json modes without breaking context ID propagation."""
    configured = setup_logging(level="INFO", format_type="json")
    assert configured.name == "academiaai"
    assert len(configured.handlers) == 1
    assert isinstance(configured.handlers[0].formatter, JSONLogFormatter)
    # Restore default text logger for subsequent tests
    setup_logging(level="INFO", format_type="text")
