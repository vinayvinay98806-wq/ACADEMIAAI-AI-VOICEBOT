# AcademiaAI AI Voice Co-Pilot: Worker 3 (W3) – Context & Reasoning

**Module:** `w3_context_reasoning`  
**Milestones:** Week 1, Week 2, Week 3 (D15–D21) & Week 4 (D22–D30 Release Hardening)
**Assignment:** Golden Test Set, Privacy/Redaction, Consent Lifecycle, Latency Instrumentation & Release Gate
**Execution Mode:** 100% Offline / Deterministic Mock Mode (Zero external API keys or network calls required)

---

## 1. Project Overview

Worker 3 (W3) is the **Context & Reasoning** module of the **AcademiaAI AI Voice Co-Pilot** system. It operates between upstream orchestrators (W1 STT, W2 Orchestrator) and downstream synthesizers (W4 TTS).

### Core Responsibilities:
1. **Safe Opt-In Screen Capture:** Captures visual screen context exclusively with explicit user consent and strict dimension/sampling limits.
2. **OCR / Vision Processing:** Extracts structured text, line items, and confidence metrics from captured frames without third-party cloud dependencies.
3. **Bounded Context Building:** Selects, deduplicates, filters stale data, ranks by recency and relevance, and enforces strict token budgets.
4. **Prompt Trust Separation:** Structurally encapsulates system directives in `<trusted_system_instruction>` tags and separates untrusted user queries and retrieved snippets.
5. **LLM Client Adapter:** Dispatches structured requests to LLM providers with automatic timeout handling, exponential retry policies, and schema validation.
6. **Grounding Verification:** Enforces that every cited source in `grounded_sources` exists within the request or active frame.

---

## 2. Week 2 Architecture & Pipeline Flow

The integrated Week 2 reasoning pipeline connects seven modular stages:

```
+--------------------------------------------------------------------------+
|                        Opt-in Screen Capture                             |
|       (Default disabled; requires explicit consent; synthetic-only)      |
+--------------------------------------------------------------------------+
                                     |
                                     v
+--------------------------------------------------------------------------+
|                          Capture Validator                               |
|        (Consent check, sampling rate limits, dimensions, max bytes)      |
+--------------------------------------------------------------------------+
                                     |
                                     v
+--------------------------------------------------------------------------+
|                         OCR / Vision Adapter                             |
|          (Structured text extraction, line tokens, confidence score)      |
+--------------------------------------------------------------------------+
                                     |
                                     v
+--------------------------------------------------------------------------+
|                        Bounded Context Builder                           |
|       (Recency scoring, relevance ranking, deduplication, stale TTL,     |
|                         strict token budgeting)                          |
+--------------------------------------------------------------------------+
                                     |
                                     v
+--------------------------------------------------------------------------+
|                       Versioned Prompt Manager                           |
|            (Structural trust separation with tag sanitization)           |
+--------------------------------------------------------------------------+
                                     |
                                     v
+--------------------------------------------------------------------------+
|                         LLM Client Adapter                               |
|          (Timeout handling, configurable retries, JSON parsing)          |
+--------------------------------------------------------------------------+
                                     |
                                     v
+--------------------------------------------------------------------------+
|                     Structured Output Validation                         |
|         (validate_result: status enum, confidence, source grounding)      |
+--------------------------------------------------------------------------+
                                     |
                                     v
+--------------------------------------------------------------------------+
|                            Final Response                                |
|                        (ReasoningResult schema)                          |
+--------------------------------------------------------------------------+
```

---

## 3. Key Components & Interfaces

### A. Opt-in Capture Adapter (`src/w3_context_reasoning/capture.py`)
- `CaptureConfig`: Validated configuration (`__post_init__` + strict `from_dict`) with `consent_granted: bool = False` (default), `sampling_interval_seconds: float = 2.0`, `max_width: int = 1920`, `max_height: int = 1080`, `max_size_bytes: int = 5_000_000`, `allowed_formats = ("png", "jpeg", "rgb_synthetic")`, `allow_synthetic_only: bool = True`.
- `CapturedFrame`: Encapsulates frame payload, format, dimensions, timezone-aware ISO-8601 timestamp, active window, and synthetic flag; `to_dict()` returns a defensive copy of `metadata`.
- `CaptureValidator`: Validates configuration invariants, consent, frame field types, dimensions, UTF-8/byte payload sizes, formats, and sampling rates.
- `SyntheticCaptureAdapter`: Generates and validates deterministic synthetic test frames for academic slide/code scenarios and rejects unknown scenarios explicitly with `ValueError`.
- **Consent & Revocation:** Capture starts disabled (`consent_granted=False`). Call `adapter.set_consent(True)` to opt in for synthetic capture and `adapter.set_consent(False)` to revoke consent immediately; subsequent capture attempts raise `CaptureConsentError`. Only strict booleans are accepted.
- Exceptions: `CaptureConsentError`, `CaptureValidationError`, `SamplingRateExceededError`.

### B. OCR / Vision Adapter (`src/w3_context_reasoning/vision.py`)
- `OCRVisionAdapter`: Abstract interface defining `extract_text(frame: CapturedFrame) -> OCRResult`.
- `MockOCRVisionAdapter`: Deterministic extractor parsing UTF-8/string frame payloads, validating `default_confidence` in `[0.0, 1.0]` (rejecting booleans and non-finite values), validating frame metadata types/timestamps, calculating confidence scores, and extracting lines.
- `OCRResult`: Strictly validated structured extraction result (`frame_id`, `extracted_text`, `confidence_score`, `lines`, `detected_language`, timezone-aware `timestamp`, `active_window`, `metadata`). Rejects unsafe `from_dict()` coercions and converts safely into Week 1 `ScreenContext` via `to_screen_context(capture_enabled=...)` (preserving `metadata["synthetic"]` when set).
- Exceptions: `VisionError`, `InvalidFrameError`, `ExtractionError`.

### C. Bounded Context Builder (`src/w3_context_reasoning/context_builder.py`)
- `ContextBuilderConfig`: Strictly validated (`__post_init__` + `validate()` + strict `from_dict`) with `max_token_budget: int = 1500` (`>= 0`), `max_context_entries: int = 10` (`>= 0`), `recency_threshold_seconds: float = 3600.0` (`> 0`), `relevance_threshold: float = 0.20` (`[0.0, 1.0]`), `stale_context_threshold_seconds: float = 7200.0` (`>= 0`), `approx_chars_per_token: float = 4.0` (`> 0`).
- `ContextBuilder`:
  - **Stale filtering:** Drops items strictly older than `stale_context_threshold_seconds`; items exactly at the threshold are retained.
  - **Timestamp handling:** Normalizes UTC-aware/naive timestamps safely, treats missing/invalid/date-only timestamps as non-stale with neutral recency `0.5` (logged in `audit_log`), and clamps future timestamps to `0.0` elapsed time (recency `1.0`, logged in `audit_log`).
  - **Deduplication & ranking:** Deduplicates by ID and normalized content/snippet, scores sources by relevance (`0.7 * overlap + 0.3 * base_score`) and context items by `0.6 * relevance + 0.4 * recency`, with deterministic tie-breaking `(-score, id)`.
  - **Token budgeting:** Uses `ceil(len(text) / approx_chars_per_token)`, allocates budget to enabled screen context → source references → context items (up to `max_context_entries`), and guarantees `total_approx_tokens <= max_token_budget`.
- `BuiltContext`: Bounded items, source references, screen context, token total, dropped count (including budget-exceeded screen context), and audit log.

### D. LLM Client Adapter (`src/w3_context_reasoning/llm_adapter.py`)
- `LLMConfig`: Strictly validated (`__post_init__` + `validate()` + strict `from_dict`) with `model_name: str = "mock-academic-llm-v1"`, `timeout_seconds: float = 2.0` (`> 0`), `max_retries: int = 2` (`>= 0`), `retry_backoff_seconds: float = 0.02` (`>= 0`), `temperature: float = 0.0` (`[0.0, 2.0]`), `mock_mode: bool = True` (strict `bool`).
- `LLMClientAdapter`: Abstract client interface for LLM dispatch.
- `MockLLMClient`: Default 100% offline deterministic client returning structured JSON matching `ReasoningResult`:
  - **Real timeout enforcement:** Executes each attempt inside a cross-platform daemon worker thread guarded by `threading.Event.wait(timeout=effective_timeout)` (honoring `LLMRequest.timeout_seconds` override or `LLMConfig.timeout_seconds`) and raises `LLMTimeoutError` on deadline expiry without blocking.
  - **Transient-only retry & exponential backoff:** Retries only transient failures (`LLMTimeoutError`, `LLMMalformedResponseError`) up to `max_retries` times with exponential backoff (`retry_backoff_seconds * 2 ** (attempt - 1)`). Non-transient contract/grounding errors (`LLMValidationError`, including missing fields, invalid status, bad field types, and hallucinated sources) fail fast on attempt 1 without retrying.
  - **Strict validation:** Wraps `ReasoningResult.from_dict()` and `validate_result()` errors into `LLMValidationError`.
- Exceptions: `LLMClientError`, `LLMTimeoutError`, `LLMMalformedResponseError`, `LLMValidationError`, `MaxRetriesExceededError`.

### E. Integrated Pipeline (`src/w3_context_reasoning/pipeline.py`)
- `ContextReasoningPipeline`: Orchestrates end-to-end execution from opt-in capture to validated reasoning result with graceful fallback error recovery.

### F. Week 3 Architecture (D15–D21)

```text
Synthetic Frame
   -> Opt-in Capture & Consent
   -> TrustworthyObservationPipeline (timestamps, provenance, stale/dedup, withdrawal clearing)
   -> ContextBuilder (recency, relevance, strict token budget)
   -> PromptManager + Security Guard (trust boundaries, injection filtering, output safety)
   -> Grounded Reasoning (engine / MockLLMClient; explicit no-evidence when unsupported)
   -> WorkflowProposal (schema- and grounding-validated, requires_approval=True)
   -> WorkflowHandoffAdapter / Approval Gate (pending_approval -> approved/rejected; executed=False)
```

1. **Trustworthy Observation Pipeline (`src/w3_context_reasoning/observations.py`):**
   - Reuses canonical `Observation`, `ContextItem`, `SourceReference`, and `ScreenContext` schemas from `schemas.py` without duplicating contracts.
   - Enforces timezone-aware ISO-8601 timestamps, `SourceReference` provenance, `untrusted=True`, future-skew bounds (`allow_future_skew_seconds`), and stale rejection (`elapsed > max_age_seconds`; exact boundary retained).
   - Performs deterministic duplicate detection by `observation_id`, `frame_id`, and SHA-256 normalized content fingerprint (`compute_content_fingerprint()`).
   - Orders drained observations deterministically by `(utc_timestamp, observation_id)`.
   - **Consent withdrawal (`withdraw_consent()`):** immediately revokes consent on the attached `CaptureAdapter`, clears all pending observations and dedup sets, and guarantees `drain_observations()` / `export_context_bundle()` return empty results afterwards.

2. **Evidence-Grounded Answering & No-Evidence Behaviour (`engine.py`, `llm_adapter.py`, `pipeline.py`):**
   - Every factual `status="success"` response must cite supporting source IDs present in the supplied request (or newly captured synthetic frame inside `pipeline.py`).
   - Irrelevant references are never cited (removed fallback to `source_references[0]` in `MockLLMClient`).
   - When supporting evidence is absent, both `DeterministicMockReasoningEngine` and `MockLLMClient` return `status="clarification_needed"`, `grounded_sources=[]`, `confidence_score=0.40`, and an explicit no-evidence message.
   - `pipeline.py` validates output grounding against `bounded_request` (which includes any newly captured synthetic frame) and runs `validate_output_safety()`.

3. **Prompt-Injection Defence & Trust Boundaries (`src/w3_context_reasoning/security.py`, `prompts/manager.py`):**
   - All screen content, OCR text, retrieved docs, and user queries are treated strictly as **untrusted data**.
   - Defence-in-depth combines four layers:
     1. Structural delimiter separation in `PromptManager` (`<trusted_system_instruction>` vs `<untrusted_*>`).
     2. Escaping of control/role tags, XML comments, and CDATA markers.
     3. `detect_prompt_injection()` auditing and `extract_safe_evidence_text()` filtering of instruction-like lines so legitimate surrounding facts can still be extracted.
     4. `validate_output_safety()` blocking internal prompt disclosure, policy leaks, and secret-like echoes (failing fast without retries in `MockLLMClient`).
   - **Security note:** Regex sanitization and pattern detection are defense-in-depth layers only and are never claimed to guarantee prompt-injection prevention on their own.

4. **WorkflowProposal Handoff & Approval Gate (`src/w3_context_reasoning/workflow.py`):**
   - No pre-existing workflow module exists in this repository, so `WorkflowProposal` is defined once in `schemas.py` and validated via `validate_workflow_proposal()` in `validation.py`.
   - `build_workflow_proposal()` rejects ungrounded or non-`"success"` results, enforces `requires_approval=True` and `status="pending_approval"`.
   - `WorkflowHandoffAdapter` / `MockWorkflowHandoffAdapter` separates reasoning from execution: **never auto-executes** (`executed=False` even after approval), validates every proposal before handoff, supports simulated failure testing (`force_failure=True`), and enforces `pending_approval -> approved | rejected` transitions.

5. **Integration Boundaries (D21):**
   - **Worker 1 (`academiaai.audio`)**: Verified compatible via `test_d21_audio_session_lifecycle_contract_compatibility` (`AudioPipeline` / `LifecycleState` / VAD summary passed as session metadata).
   - **STT / Transcription, Backend, UI & External Workflow Executor**: Not present in this repository; W3 defines clean adapter boundaries (`WorkflowHandoffAdapter`, `OCRVisionAdapter`, `LLMClientAdapter`) without inventing fake external services.

### G. Week 4 Release Hardening (D22–D30)

1. **Golden Test Dataset (`tests/test_context_reasoning/golden_dataset.json`, `test_golden_dataset.py`):** 15 deterministic synthetic cases covering grounded answering, multi-source ranking/deduplication, no-evidence refusals, prompt-injection resistance (whole-line, multi-line role block, Unicode/zero-width, secret exposure), and sensitive-data redaction.
2. **Privacy & Redaction (`security.py`, `prompts/manager.py`, `pipeline.py`):** `redact_sensitive_text()` masks emails, API keys, bearer/access tokens, password assignments, private keys, and SSN-like strings *before* prompt construction and response output. Pipeline logs emit metadata only (never raw screen text, OCR payloads, or user queries). See [DATA_HANDLING.md](DATA_HANDLING.md).
3. **Consent Revocation Lifecycle:** Thread-safe `RLock` + monotonic `_consent_epoch` ensures withdrawal stops capture immediately, clears pending observations, blocks in-flight capture/OCR results from re-entering even after re-grant, and never restores withdrawn data.
4. **Per-Stage Monotonic Latency Instrumentation (`latency.py`, `examples/w3_benchmark.py`):** `LatencyRecorder` records `observation_validation`, `capture`, `ocr_vision`, `context_building`, `prompt_construction`, `llm_adapter`, `grounding_and_validation`, and `total_ms` via `time.perf_counter_ns()` with zero payload data.
5. **Prompt Version Registry:** Single canonical versioned prompt under `src/w3_context_reasoning/prompts/v1/` documented in [PROMPT_VERSIONS.md](PROMPT_VERSIONS.md).
6. **CI Workflow:** Offline mock-mode workflow added at `.github/workflows/ci.yml`.

---

## 4. Directory Structure

```
W3-CONTEXT-REASONING/
├── docs/w3/README.md                      # W3 Week 1-4 documentation
├── docs/w3/DATA_HANDLING.md               # Privacy, retention, redaction & consent spec
├── docs/w3/PROMPT_VERSIONS.md             # Canonical prompt version registry
├── .github/workflows/ci.yml               # Offline mock-mode CI workflow
├── examples/w3_demo.py                    # Standalone Week 2 & Week 3 demonstration script
├── examples/w3_benchmark.py               # Mock-mode monotonic latency benchmark script
├── src/w3_context_reasoning/              # W3 core package
│   ├── __init__.py                        # Public exports (Week 1 + Week 2)
│   ├── clock.py                           # Deterministic clock & ISO timestamp parser
│   ├── schemas.py                         # Canonical data contracts
│   ├── validation.py                      # Strict schema validators & custom exceptions
│   ├── engine.py                          # Week 1 deterministic mock reasoning engine
│   ├── capture.py                         # Week 2 opt-in screen capture adapter & validator
│   ├── vision.py                          # Week 2 OCR/Vision adapter & OCRResult
│   ├── context_builder.py                 # Week 2 bounded context builder & budgeting
│   ├── llm_adapter.py                     # Week 2 LLM client adapter (timeouts & retries)
│   ├── pipeline.py                        # Week 2 end-to-end integrated reasoning pipeline
│   ├── observations.py                    # Week 3 trustworthy observation pipeline (D15-D16)
│   ├── security.py                        # Week 3 prompt-injection defence & output guard (D19-D20)
│   ├── workflow.py                        # Week 3 WorkflowProposal handoff & approval gate (D19-D20)
│   ├── latency.py                         # Week 4 monotonic per-stage latency instrumentation (D25-D27)
│   ├── fixtures.py                        # Safe synthetic frames & demonstration fixtures
│   └── prompts/                           # Versioned prompt management
│       ├── __init__.py
│       ├── manager.py                     # PromptManager with structural trust separation
│       └── v1/
│           ├── system_prompt.txt          # v1 trusted system instructions
│           └── template.json              # v1 metadata & safety delimiters
└── tests/test_context_reasoning/          # W3 unit, edge-case, and integration tests
    ├── test_schemas.py
    ├── test_validation.py
    ├── test_mock_reasoning.py
    ├── test_prompt_versioning.py
    ├── test_safe_capture_defaults.py
    ├── test_determinism.py
    ├── test_capture_adapter.py
    ├── test_ocr_vision_adapter.py
    ├── test_context_builder.py
    ├── test_llm_adapter.py
    ├── test_integration_pipeline.py
    ├── test_observation_pipeline.py
    ├── test_grounded_answering.py
    ├── test_prompt_injection_security.py
    ├── test_workflow_handoff.py
    ├── test_week3_integration_gate.py
    ├── golden_dataset.json
    ├── test_golden_dataset.py
    ├── test_privacy_redaction.py
    ├── test_consent_revocation.py
    └── test_latency_instrumentation.py
```

---

## 5. Capture Consent & Safety Invariants

1. **Safe Capture Defaults:**
   - `CaptureConfig.consent_granted` defaults strictly to `False`.
   - `ScreenContext.capture_enabled` defaults strictly to `False`.
   - Attempting screen capture without explicit consent raises `CaptureConsentError`.
2. **Synthetic-Only Enforcement:**
   - Real desktop screen grabbing, webcam recording, or audio interception is strictly prohibited in mock mode.
   - Any live screen capture attempt without synthetic flags (`synthetic=True`) raises `CaptureValidationError` or `InvalidRequestError`.
3. **Data Retention & Privacy:**
   - Sensitive screen buffers are not persisted in memory longer than the immediate extraction step.
   - Stale context older than `stale_context_threshold_seconds` (2 hours) is purged automatically.

---

## 6. Installation & Prerequisites

- **Python Version:** Python 3.10+ (Tested with Python 3.13.5).
- **Dependencies:** Standard library only (`dataclasses`, `typing`, `json`, `time`, `datetime`, `re`, `math`, `uuid`, `hashlib`, `statistics`, `threading`, `unicodedata`, `unittest`).
- **Setup (clean clone):**

```bash
git clone https://github.com/vinayvinay98806-wq/ACADEMIAAI-AI-VOICEBOT.git
cd ACADEMIAAI-AI-VOICEBOT
python -m pip install --upgrade pip setuptools wheel
python -m pip install --no-build-isolation -e .
python -m pip install pytest
```

- **External Network Access:** None required for runtime or tests (100% offline).

---

## 7. Running the Tests

To run the complete repository test suite (Week 1–4 + Worker 1 audio):

```bash
py -m pytest -q
```

To run Week 4 release-gate suites specifically:

```bash
py -m pytest tests/test_context_reasoning/test_golden_dataset.py tests/test_context_reasoning/test_privacy_redaction.py tests/test_context_reasoning/test_consent_revocation.py tests/test_context_reasoning/test_latency_instrumentation.py -q
```

To run the reproducible **mock-mode** latency benchmark (not real-provider performance):

```bash
py examples/w3_benchmark.py --runs 50
```

To run Week 3 test suites specifically:

```bash
py -m pytest tests/test_context_reasoning/test_observation_pipeline.py tests/test_context_reasoning/test_grounded_answering.py tests/test_context_reasoning/test_prompt_injection_security.py tests/test_context_reasoning/test_workflow_handoff.py tests/test_context_reasoning/test_week3_integration_gate.py -q
```

To run individual W3 test suites:

```bash
# Capture Adapter Tests
py -m pytest tests/test_context_reasoning/test_capture_adapter.py -q

# OCR / Vision Tests
py -m pytest tests/test_context_reasoning/test_ocr_vision_adapter.py -q

# Context Builder Tests
py -m pytest tests/test_context_reasoning/test_context_builder.py -q

# LLM Adapter Tests
py -m pytest tests/test_context_reasoning/test_llm_adapter.py -q

# Integration Pipeline Tests
py -m pytest tests/test_context_reasoning/test_integration_pipeline.py -q

# Week 1 & Determinism Tests
py -m pytest tests/test_context_reasoning/test_schemas.py tests/test_context_reasoning/test_validation.py tests/test_context_reasoning/test_mock_reasoning.py tests/test_context_reasoning/test_prompt_versioning.py tests/test_context_reasoning/test_safe_capture_defaults.py tests/test_context_reasoning/test_determinism.py -q
```

---

## 8. Running the Demonstration

To execute the runnable demonstration showcasing all 8 scenarios (synthetic frames and mock LLM only):

```bash
py examples/w3_demo.py
```

### Demonstration Scenarios Covered:
1. **Scenario 1:** Screen capture disabled by default (raises `CaptureConsentError`).
2. **Scenario 2:** Explicitly enabled synthetic capture followed by consent revocation (re-enforcing `CaptureConsentError`).
3. **Scenario 3:** OCR/Vision mock processing with structured line extraction, confidence scores, and `ScreenContext` conversion.
4. **Scenario 4:** Context selection based on relevance and recency scoring (with stale eviction).
5. **Scenario 5:** Token-budget enforcement with strict bounds checking.
6. **Scenario 6:** End-to-end Week 2 pipeline (`capture -> OCR -> context -> prompt -> mock LLM -> validation`).
7. **Scenario 7:** Timeout deadline enforcement and exponential retry recovery.
8. **Scenario 8:** Malformed output handling with safe error fallback without crashing.
9. **Week 3 (W3-1 to W3-8):** Synthetic observation with source reference, duplicate/stale rejection, consent withdrawal & clearing, grounded answer, no-evidence response, prompt-injection defence preserving legitimate facts, `WorkflowProposal` validation, and workflow handoff requiring approval (`executed=False`).

---

## 9. Configuration Options

| Class | Parameter | Default | Description |
| :--- | :--- | :--- | :--- |
| `CaptureConfig` | `consent_granted` | `False` | Explicit user opt-in required for screen capture |
| `CaptureConfig` | `sampling_interval_seconds` | `2.0` | Minimum elapsed seconds between captures |
| `CaptureConfig` | `max_width` | `1920` | Maximum allowed frame width in pixels |
| `CaptureConfig` | `max_height` | `1080` | Maximum allowed frame height in pixels |
| `CaptureConfig` | `max_size_bytes` | `5,000,000` | Maximum allowed frame payload size (5 MB) |
| `CaptureConfig` | `allow_synthetic_only` | `True` | Prohibits live desktop capture |
| `ContextBuilderConfig` | `max_token_budget` | `1500` | Strict token budget ceiling for reasoning prompt |
| `ContextBuilderConfig` | `max_context_entries` | `10` | Maximum number of context items retained |
| `ContextBuilderConfig` | `recency_threshold_seconds` | `3600.0` | Time window (1 hour) for recency scoring |
| `ContextBuilderConfig` | `relevance_threshold` | `0.20` | Minimum relevance score to avoid pruning |
| `ContextBuilderConfig` | `stale_context_threshold_seconds` | `7200.0` | Items older than 2 hours are discarded as stale |
| `LLMConfig` | `timeout_seconds` | `2.0` | Per-request inference timeout limit |
| `LLMConfig` | `max_retries` | `2` | Number of retry attempts on transient failure |
| `LLMConfig` | `retry_backoff_seconds` | `0.02` | Sleep interval between retry attempts |
| `LLMConfig` | `mock_mode` | `True` | Offline deterministic execution without cloud APIs |

---

## 10. Known Limitations

1. **Deterministic Mock Inference:** LLM responses are generated using deterministic mock logic based on token overlaps and curated academic fixtures. The pluggable `LLMClientAdapter` interface is ready for live models when API keys and network permissions are explicitly configured.
2. **Synthetic Frames Only:** Desktop capturing is mocked using synthetic frame payloads to ensure 100% privacy compliance and prevent unintended capture of student PII.
3. **Token Approximation:** Uses a character-based heuristic (`ceil(chars / approx_chars_per_token)`). When integrating real models, a provider-specific tokenizer (e.g., BPE) may be substituted.
4. **Cooperative Daemon-Thread Timeout:** `_run_with_timeout()` enforces real wall-clock deadlines cross-platform without blocking the caller, but pure Python cannot forcibly terminate a hung daemon thread; a real HTTP provider adapter should also pass network-level socket/read timeouts.
5. **Scoped Capture Consent in Pipeline:** `ContextReasoningPipeline.process(..., capture_consent=True)` restores its attached `capture_adapter.config.consent_granted` state in a `finally` block so single-call consent cannot persist beyond the call. For session-level withdrawal with immediate pending-queue clearing, use `TrustworthyObservationPipeline.withdraw_consent()`.
6. **Heuristic Prompt-Injection Defence:** `detect_prompt_injection()` and `extract_safe_evidence_text()` use deterministic regex heuristics as defense-in-depth alongside structural trust separation and output validation; they cannot guarantee immunity against novel adversarial phrasing in live LLMs.
7. **Absent External Modules:** STT/transcription, backend/UI, and a real downstream workflow executor are outside this repository's current scope; W3 provides schema-validated mock adapter boundaries only (`WorkflowHandoffAdapter`).
