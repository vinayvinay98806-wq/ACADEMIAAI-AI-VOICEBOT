# W5 Week 4 Operational Runbook

**Team:** SDE 7  
**Workstream:** W5 — Backend, Sessions and Observability  
**Scope:** Week 4 (Concurrency Hardening, Malformed-Request Handling, Reconnection, Log Hygiene, OpenAPI Examples & Release Readiness)

---

## 1. Project Prerequisites

- Git
- Python `>=3.9` (recommended: **Python 3.12**, verified on Python `3.12.14`)
- `pip` (bundled with Python) or `uv` (recommended; `uv.lock` is tracked in the repository)
- No external API keys, databases, microphones, or cloud accounts are required in default mock mode.

---

## 2. Python Version and Dependencies

Runtime dependencies declared in `pyproject.toml` and `requirements.txt`:

| Package | Constraint | Purpose |
| :--- | :--- | :--- |
| `fastapi` | `>=0.115.0` | HTTP API framework, OpenAPI generation, SSE streaming |
| `uvicorn[standard]` | `>=0.32.0` | ASGI server |
| `pydantic` | `>=2.9.0` | Request/response schema validation |
| `pydantic-settings` | `>=2.5.0` | Typed environment configuration |
| `httpx` | `>=0.27.0` | Async/sync HTTP client used by `TestClient` |

Development/test dependencies:

| Package | Constraint | Purpose |
| :--- | :--- | :--- |
| `pytest` | `>=8.3.0` | Test runner |
| `pytest-asyncio` | `>=0.24.0` | Async test support (`asyncio_mode = "auto"`) |

`pyproject.toml` packages `src/` (`academiaai` and `w3_context_reasoning`), while the FastAPI backend lives at repository root under `app/`.

---

## 3. Environment Setup

Run all commands from the **repository root** (`AI-VOICE-BOT/`, containing `app/`, `pyproject.toml`, `requirements.txt`, and `tests/`).

```powershell
git branch --show-current
python --version
```

---

## 4. Virtual Environment Creation

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### Using `uv` (Optional)

```powershell
uv venv --python 3.12
```

---

## 5. Dependency Installation

### Standard `pip`

```powershell
pip install -r requirements.txt
pip install -e .
```

### Using `uv`

```powershell
uv pip install -r requirements.txt
uv pip install -e .
```

> **Clean-clone note:** `pyproject.toml` configures both `[tool.setuptools.packages.find] where = ["src"]` and `[tool.pytest.ini_options] pythonpath = [".", "src"]`. Installing with `-e .` makes `academiaai` and `w3_context_reasoning` importable from plain Python as well as `pytest` without manually setting `PYTHONPATH=src`.

---

## 6. Environment Variable Configuration

All settings are defined in `app/config.py` (`Settings`, Pydantic Settings). It automatically reads an optional `.env` file if present (`.env` is gitignored).

| Variable | Type | Default | Notes |
| :--- | :--- | :--- | :--- |
| `APP_NAME` | `str` | `Academiaai AI Voicebot Backend` | Displayed in OpenAPI and health payloads |
| `ENVIRONMENT` | `str` | `development` | Runtime environment label |
| `MOCK_MODE` | `bool` | `True` | Safe standalone mode; requires zero secrets |
| `HOST` | `str` | `127.0.0.1` | Server bind address |
| `PORT` | `int` | `8000` | Server port (`1..65535`) |
| `LOG_LEVEL` | `str` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `LOG_FORMAT` | `str` | `text` | `text` or `json` |
| `API_V1_PREFIX` | `str` | `/api/v1` | Versioned route prefix |
| `SESSION_TTL_SECONDS` | `int` | `1800` | Default session TTL in seconds (`>0`) |
| `MAX_PAYLOAD_SIZE_BYTES` | `int` | `1048576` | Max request body size in bytes (1 MB) |
| `AUDIO_ADAPTER_TYPE` | `str` | `mock` | `mock`, `w1`, or `auto` |
| `TRANSCRIPTION_ADAPTER_TYPE` | `str` | `mock` | `mock`, `w2`, or `auto` |
| `REASONING_ADAPTER_TYPE` | `str` | `mock` | `mock`, `w3`, or `auto` |
| `WORKFLOW_ADAPTER_TYPE` | `str` | `mock` | `mock`, `w4`, or `auto` |
| `GATEWAY_TIMEOUT_SECONDS` | `float` | `10.0` | Timeout per gateway call (`>0`) |
| `AUTH_ENABLED` | `bool` | `False` | Enforce `Authorization: Bearer <token>` or `X-API-Key` |
| `AUTH_TOKEN` | `str` | `None` | Required when `AUTH_ENABLED=True` |
| `RATE_LIMIT_ENABLED` | `bool` | `True` | Sliding-window rate limiting enabled by default |
| `RATE_LIMIT_REQUESTS` | `int` | `100` | Max requests per window per client |
| `RATE_LIMIT_WINDOW_SECONDS` | `int` | `60` | Sliding window duration in seconds |
| `AI_SERVICE_API_KEY` | `str` | `None` | Required only when `MOCK_MODE=False` |
| `DATABASE_URL` | `str` | `None` | Required only when `MOCK_MODE=False` |

---

## 7. Mock Mode Configuration

Mock mode is active by default (`MOCK_MODE=True`). No `.env` file or external provider key is required.

To force mock mode explicitly in PowerShell:

```powershell
$env:MOCK_MODE="True"
$env:LOG_FORMAT="text"
```

When `MOCK_MODE=False`, startup validation (`Settings.validate_startup_configuration()`) rejects missing or placeholder `AI_SERVICE_API_KEY` and `DATABASE_URL` values with `ConfigurationError`.

---

## 8. Starting the Backend Server

### Option A: One-command mock launcher

```powershell
python run_mock.py
```

### Option B: Direct `uvicorn`

```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Using the repo virtual environment without activating:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

---

## 9. Running Individual Tests

### Windows PowerShell

```powershell
# Concurrency & reconnection (Week 4)
pytest tests/test_week4_concurrency_reconnection.py -v

# Malformed requests & log hygiene (Week 4)
pytest tests/test_week4_malformed_and_logging.py -v

# OpenAPI schema & example validation (Week 4)
pytest tests/test_week4_openapi.py -v

# Single test by name
pytest tests/test_week4_concurrency_reconnection.py -k "concurrent_pause" -v
```

### Existing W5 suites

```powershell
pytest tests/test_repository.py tests/test_replay_reconnect.py tests/test_streaming.py -v
pytest tests/test_config_logging.py tests/test_validation_limits.py tests/test_errors.py -v
pytest tests/test_auth_ratelimit.py tests/test_health_aggregation.py tests/test_gateways.py tests/test_e2e_integration.py -v
```

---

## 10. Running the Complete Test Suite

### Windows PowerShell

```powershell
pytest -q
```

### Linux / macOS

```bash
pytest -q
```

The repository `pyproject.toml` sets `asyncio_mode = "auto"`, `testpaths = ["tests"]`, and `pythonpath = [".", "src"]`, collecting W1 (`tests/test_audio/`), W3 (`tests/test_context_reasoning/`), and W5 (`tests/test_*.py`) suites with no manual `PYTHONPATH` required.

---

## 11. Accessing Swagger UI and OpenAPI JSON

With the server running on `http://127.0.0.1:8000`:

- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **ReDoc:** `http://127.0.0.1:8000/redoc`
- **OpenAPI 3.1 JSON:** `http://127.0.0.1:8000/openapi.json`

All three endpoints are public (exempt from auth and rate limiting when enabled). All health and session endpoints include validated request/response examples and typed error envelopes (`ErrorEnvelope`). The SSE stream endpoint (`GET /api/v1/sessions/{session_id}/events/stream`) is documented as `text/event-stream`.

---

## 12. Health and Readiness Checks

Health endpoints are available at both root and `/api/v1`:

| Endpoint | Purpose | Expected Status |
| :--- | :--- | :--- |
| `GET /health` | Lightweight liveness probe (`healthy`, `mode`, `version`) | `200 OK` |
| `GET /ready` | Aggregated readiness across repository, mock provider, event stream, and all 4 gateways (`ready`, `degraded`, `not_ready`) | `200 OK` |
| `GET /health/aggregated` | Detailed per-component status, latency (`ms`), adapter type, and summary counters | `200 OK` |

Quick PowerShell verification:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health/aggregated
```

---

## 13. Common Errors and Troubleshooting

| Symptom | Cause | Resolution |
| :--- | :--- | :--- |
| `ModuleNotFoundError: No module named 'academiaai'` or `'w3_context_reasoning'` | `src/` packages not editable-installed in current venv | Run `uv pip install --no-deps -e .` (or `pip install -e .`) from repo root; `pytest` also resolves `src/` automatically via `pyproject.toml` `pythonpath = [".", "src"]` |
| `422 Unprocessable Content` (`VALIDATION_ERROR`) | Malformed JSON, wrong field type, out-of-range value, or missing required field (e.g., `target_state` on `/transition`) | Inspect `error.details` list in the typed `ErrorEnvelope` |
| `413 Payload Too Large` (`PAYLOAD_TOO_LARGE`) | Request body exceeds `MAX_PAYLOAD_SIZE_BYTES` (default 1 MB) | Reduce payload size or raise `MAX_PAYLOAD_SIZE_BYTES` |
| `404 Not Found` (`NOT_FOUND`) | Unknown or invalid `session_id` | Create a session via `POST /api/v1/sessions` first |
| `409 Conflict` (`INVALID_STATE_TRANSITION`) | Illegal transition or `/interact` on a terminal session (`completed`, `expired`, `failed`) | Create a new session; terminal states cannot transition |
| `401 Unauthorized` / `403 Forbidden` | `AUTH_ENABLED=True` with missing/wrong token | Supply `Authorization: Bearer <token>` or `X-API-Key: <token>` |
| `429 Too Many Requests` (`RATE_LIMIT_EXCEEDED`) | Client exceeded `RATE_LIMIT_REQUESTS` within `RATE_LIMIT_WINDOW_SECONDS` | Wait for `Retry-After` seconds or adjust rate limit settings in dev/test |
| `ConfigurationError` on startup | `MOCK_MODE=False` without valid credentials, or `AUTH_ENABLED=True` without `AUTH_TOKEN` | Keep `MOCK_MODE=True` locally or supply required environment variables |
| `502` / `504` on `/interact` | Downstream gateway error or timeout | Check `GET /health/aggregated` and adjust `GATEWAY_TIMEOUT_SECONDS` |

---

## 14. Safe Logging and Privacy Guidance

Logging is configured in `app/core/logging.py` (`setup_logging()`, `RequestContextFilter`, `JSONLogFormatter`):

- **Never log raw payloads or secrets:** Do not pass `audio_base64`, raw audio bytes, transcripts, user queries, screen captures, image data, API keys, passwords, tokens, authorization headers, database URLs, or raw exception strings (`str(exc)`) into log statements.
- **Parameterized logging:** Prefer `logger.info("Event %s", value)` over f-strings, and log only safe identifiers (`request_id`, `correlation_id`, `session_id`, `event_id`, `sequence_number`, `error_type=exc.__class__.__name__`).
- **Automatic sanitization:** `RequestContextFilter` resolves formatted log arguments and redacts credentials, `Authorization: Bearer ...` headers, `sk-...` keys, and quoted/multiline/unquoted sensitive key-value fields (`audio_base64`, `transcript`, `user_query`, `screen_payload`, `image_data`, etc.) with `***REDACTED***`.
- **Exception traceback suppression:** Both `text` and `json` log formats suppress raw exception tracebacks and `exc_text`/`stack_info`, recording only the exception class name (`exception_type`).
- **Preserve observability:** `request_id`, `correlation_id`, and `session_id` remain attached to every log record via `contextvars`.
- **JSON mode:** Set `LOG_FORMAT=json` for structured JSON log aggregators; `JSONLogFormatter` also runs `RequestContextFilter.sanitize_sensitive_data()` as defense in depth.

---

## 15. Known Limitations

1. **In-memory persistence:** `InMemorySessionRepository` stores sessions, events, and rate-limit buckets in process memory. Data is lost on restart and not shared across multiple worker processes.
2. **Legacy stale `.venv` metadata:** The local `.venv` still contains an unused older editable metadata entry (`academiaai_voicebot_backend-0.1.0.dist-info` / `_editable_impl_academiaai_voicebot_backend.pth` pointing to a missing path). The current package `academiaai-voicebot==0.1.0` is editable-installed and working alongside `pyproject.toml` `pythonpath = [".", "src"]`.
3. **No `.env.example` template:** `.gitignore` permits `!.env.example`, though no `.env.example` file is currently committed. Mock mode runs without any `.env` file.
4. **Rate-limiter singleton across sequential tests:** `get_rate_limiter()` is a process-wide singleton enabled by default (`100` reqs / `60`s); test suites that issue many HTTP requests clear it between tests.
5. **External provider integrations:** W2 STT and W4 workflow packages remain optional dynamic imports; mock adapters are active by default.
6. **Non-blocking `audio_base64` decode fallback:** Invalid base64 submitted to `POST /api/v1/sessions/{session_id}/interact` logs a safe warning without the payload and falls back to mock audio processing to preserve Week 3 behavior.
7. **Duplicate `pyproject.toml` / `requirements.txt`:** Both files declare dependencies without strict upper bounds; `uv.lock` captures the resolved dependency graph.
8. **`StarletteDeprecationWarning` on `TestClient`:** Test output shows a warning recommending `httpx2` with Starlette `TestClient`; all tests pass with `httpx 0.29.0`.
