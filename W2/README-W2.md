# AcademiaAI AI Voice Co-Pilot: Workstream W2 (Speech-to-Text) - Week 3

> **Status:** Week 3 Implementation Complete (Session-Aware Revisions, Cancellation, Fallback & Integration Adapters)
> **Workstream:** W2 — Speech-to-Text (STT)  
> **Environment:** Python 3.10+ (Tested on Python 3.12.10)  
> **Validation:** Pydantic v2  
> **Test Suite:** Built-in `unittest` & `pytest` compatible (163 Tests, 100% Passing)

---

## 1. Overview & Architecture

Week 2 extends the isolated Speech-to-Text (STT) engine from Week 1 into an end-to-end, resilient orchestration layer. It seamlessly integrates the upstream **Worker 1 (W1) Audio Input & VAD** contracts (`AudioChunk`, `AudioFormat`) with provider-neutral transcription adapters, audio preprocessing, bounded retry policies, timeout guards, and chronological reconciliation accumulators.

The entire pipeline runs **100% offline**, requiring zero cloud credentials, external APIs, or physical microphone hardware.

### End-to-End Workflow

```text
AudioChunk (W1 Contract: 48kHz / Stereo / PCM)
    │
    ▼
[AudioPreprocessor]
    ├── Input format validation
    ├── Multi-channel downmixing (Stereo -> Mono)
    ├── Resampling (e.g. 48kHz -> 16kHz standard)
    ├── Peak amplitude normalization (e.g. 0.95 ceiling)
    └── Metadata preservation (sequence_id, timestamp_ms, updated duration_ms)
    │
    ▼
[STTOrchestrator]
    ├── Session-level state management
    ├── Metadata enrichment (attaches chunk telemetry to events)
    ├── Stream lifecycle (process_chunk, process_chunks, flush, reset)
    └── [Reliability Layer: execute_with_retry]
            ├── Configurable per-call timeout
            ├── Bounded exponential backoff retries
            ├── Transient failure recovery (connection drops, HTTP 429/503)
            └── Permanent failure short-circuit (auth errors, bad requests)
            │
            ▼
    [BaseTranscriptionAdapter] (e.g. DeterministicFakeTranscriber)
            │
            ▼
      TranscriptEvents (Interim, Final, Error)
            │
            ▼
[OrderedTranscriptAccumulator]
    ├── Duplicate event suppression (via unique event_id)
    ├── Chronological reordering (start_time, end_time, segment_id)
    ├── Interim hypothesis progression
    ├── Final segment replacement & interim purging
    ├── Error isolation (preserves existing valid transcripts)
    └── Session metrics (final_count, total_duration, duplicate_events_count)
    │
    ▼
Continuous Consolidated Transcript & Structured Timeline
```

### Module Structure

```text
.
├── pyproject.toml              # Build configuration and scripts
├── requirements.txt            # Dependency specification (pydantic>=2.0.0, numpy>=1.24.0)
├── README-W2.md                # Complete Week 1–3 documentation
├── demo.py                     # Standalone Week 2 end-to-end demonstration script
├── demo_week3.py               # Offline Week 3 demonstration (audio events, fallback, W3 reasoning, sink)
├── src/
│   ├── academiaai/             # Shared W1 audio contract definitions
│   │   └── audio/
│   │       ├── schemas.py      # AudioChunk, AudioFormat, AudioError hierarchy
│   │       └── sources.py      # Synthetic audio test fixtures
│   └── w2_stt/
│       ├── __init__.py         # Public exports
│       ├── schemas.py          # TranscriptSegment, TranscriptEvent, TranscriptErrorInfo
│       ├── adapter.py          # BaseTranscriptionAdapter (provider-neutral contract)
│       ├── fake_transcriber.py # DeterministicFakeTranscriber (reproducible mock engine)
│       ├── accumulator.py      # OrderedTranscriptAccumulator (ordering, deduplication)
│       ├── preprocessing.py    # AudioPreprocessor & AudioPreprocessingConfig
│       ├── reliability.py      # RetryConfig, CancellationToken & execute_with_retry
│       ├── exceptions.py       # STTError hierarchy, error normalization & sanitization
│       ├── orchestrator.py     # STTOrchestrator & OrchestratorConfig
│       ├── session_transcription.py # Week 3: SessionAwareTranscriptionManager & ConfidencePolicy
│       ├── fallback.py         # Week 3: FallbackTranscriptionAdapter (lazy failover)
│       ├── audio_events.py     # Week 3: AudioInputEvent & AudioEventTranscriptionPipeline
│       ├── event_sink.py       # Week 3: InMemoryTranscriptEventSink & W5SessionEventSink
│       └── w3_adapter.py       # Week 3: W3ReasoningAdapter
└── tests/
    ├── __init__.py
    ├── fixtures/
    │   └── sample_events.py    # Controlled test event & segment fixtures
    ├── test_schemas.py         # Week 1: Schema constraint tests
    ├── test_adapter.py         # Week 1: Abstract interface compliance tests
    ├── test_fake_transcriber.py# Week 1: Deterministic mock provider tests
    ├── test_accumulator.py     # Week 1: Accumulator ordering and interim replacement tests
    ├── test_audio/             # Week 1: W1 audio schema regression tests
    ├── test_preprocessing.py   # Week 2: Resampling, normalization, channel downmixing tests
    ├── test_reliability.py     # Week 2: Timeouts, exponential retries, error normalization tests
    ├── test_orchestrator.py    # Week 2: Orchestration, chunk flow, metadata preservation tests
    ├── test_integration.py     # Week 2: Complete end-to-end integration tests
    ├── test_session_transcription.py # Week 3 Stage 1: Session revisions & confidence tests
    ├── test_week3_stage2.py    # Week 3 Stage 2: Cancellation, fallback & integration tests
    └── test_week3_review_fixes.py # Week 3: Regression tests for code-review fixes
```

---

## 2. Week 2 Features & Components

### 2.1 STT Orchestrator (`w2_stt.orchestrator`)

* **`STTOrchestrator`**: The primary coordinator connecting audio sources, preprocessing, transcription adapters, and accumulation.
  * `process_chunk(chunk: Union[AudioChunk, bytes], context: Optional[dict]) -> List[TranscriptEvent]`: Ingests an individual chunk, automatically validates, preprocesses, invokes adapter under retry policy, enriches events with chunk telemetry, and stores results in the accumulator.
  * `process_chunks(chunks: Iterable[AudioChunk], context: Optional[dict]) -> List[TranscriptEvent]`: Sequentially processes a stream of chunks.
  * `flush() -> List[TranscriptEvent]`: Forces provider to finalize and emit any trailing interim hypotheses before stream closure.
  * `reset() -> None`: Clears all internal provider buffers, accumulator state, sequence counters, and resets session metrics.
  * `get_transcript(include_interim: bool = False, separator: str = " ") -> str`: Retrieves continuous assembled text.
  * `get_segments(include_interim: bool = False) -> List[TranscriptSegment]`: Retrieves chronologically sorted segments.
  * `errors -> List[TranscriptErrorInfo]`: Returns diagnostic errors encountered without state corruption.
* **`OrchestratorConfig`**:
  * `session_id: Optional[str]`: Session tracking ID (auto-generated if omitted).
  * `default_language: str`: Default language code (`"en-US"`).
  * `raise_on_error: bool`: If `True`, exceptions are raised; if `False`, error events are recorded safely in the stream.
  * `preserve_chunk_metadata: bool`: Enriches emitted events with `chunk_sequence_id`, `chunk_timestamp_ms`, `chunk_duration_ms`, and `provider_name`.
  * `preprocessing_config: Optional[AudioPreprocessingConfig]`: Preprocessing directives.
  * `retry_config: Optional[RetryConfig]`: Retry and timeout policy.

### 2.2 Audio Preprocessor (`w2_stt.preprocessing`)

* **`AudioPreprocessor`**:
  * **Input Validation**: Rejects empty payloads, misaligned frames, or unsupported formats.
  * **Fast-Path Bypass**: If an incoming `AudioChunk` already matches the target configuration and normalization is disabled, returns the input chunk directly without memory copying.
  * **Downmixing / Upmixing**: Averages multi-channel audio (e.g. Stereo 2ch -> Mono 1ch) or duplicates mono across stereo channels.
  * **Resampling**: High-performance linear interpolation resampling from any standard rate (8kHz, 44.1kHz, 48kHz) to the target STT sample rate (default 16kHz).
  * **Peak Normalization**: Scales peak amplitude to a configurable target ceiling (e.g., 0.95) without clipping or division-by-zero on silence.
  * **Metadata Preservation**: Retains original `sequence_id` and starting `timestamp_ms`, recalculating `duration_ms` from new sample count and sample rate.
* **`AudioPreprocessingConfig`**:
  * `target_sample_rate: int = 16000` (8000, 16000, 22050, 44100, 48000)
  * `target_channels: int = 1` (1=mono, 2=stereo)
  * `target_sample_width: int = 2` (16-bit PCM)
  * `normalize_audio: bool = False`
  * `target_peak_level: float = 0.95`
  * `enabled: bool = True`

### 2.3 Reliability & Retry Policies (`w2_stt.reliability`)

* **`RetryConfig`**:
  * `max_retries: int = 3`: Maximum retry attempts (>= 0).
  * `initial_backoff_seconds: float = 0.05`: Initial backoff delay (>= 0.0).
  * `max_backoff_seconds: float = 1.0`: Maximum backoff ceiling.
  * `backoff_multiplier: float = 2.0`: Exponential multiplier per attempt.
  * `timeout_seconds: Optional[float] = 5.0`: Maximum execution time per attempt.
  * `retry_on_transient_only: bool = True`: Only transient errors are retried.
* **`execute_with_retry`**:
  * Wraps provider invocations with per-call thread pool timeouts.
  * Computes bounded exponential backoff delays.
  * Short-circuits immediately on permanent errors without wasting retries.
  * Re-raises normalized errors preserving cause and diagnostic trace.

### 2.4 Error Normalization & Exceptions (`w2_stt.exceptions`)

* **Exception Hierarchy**:
  * `STTError`: Root domain exception.
    * `STTConfigurationError`: Configuration validation errors.
    * `STTInputError`: Corrupted or invalid audio chunk input.
    * `STTPreprocessingError`: Audio resampling or conversion failures.
    * `STTProviderError`: Provider failures.
      * `STTTransientError`: Recoverable issues (HTTP 429, 502, 503, connection drops).
      * `STTTimeoutError`: Specific transient timeout condition.
      * `STTPermanentError`: Non-recoverable failures (HTTP 401 Unauthorized, 403 Forbidden, 400 Bad Request, Quota Exceeded).
* **`normalize_provider_error(error, provider_name)`**: Normalizes arbitrary external or system exceptions into structured `STTProviderError` instances.
* **`to_transcript_error_info(error)`**: Converts exceptions to validated `TranscriptErrorInfo` models.

### 2.5 Accumulator & Reconciliation (`w2_stt.accumulator`)

* **`OrderedTranscriptAccumulator`**:
  * **Duplicate Event Suppression**: Deduplicates incoming events based on `event_id`, tracking `duplicate_events_count`.
  * **Chronological Ordering**: Maintains strict sort order `(start_time, end_time, segment_id)`.
  * **Interim Replacement**: Supersedes and purges earlier interim hypotheses when newer interims or final segments arrive for that `segment_id`.
  * **Late Interim Protection**: Discards stale interim events arriving after a final segment has already landed.
  * **Session Metrics**: Tracks `session_id`, `final_count`, `total_duration`, `total_event_count`, and `duplicate_events_count`.

---

## 3. Installation & Setup

### Prerequisites

* Python 3.10+ (Tested on Python 3.12.10)
* `pip`

### Installation

```bash
# Clone repository and navigate to W2 directory
cd W2

# Set PYTHONPATH to include src
$env:PYTHONPATH = "src;."

# Install required dependencies
pip install -r requirements.txt
```

### Dependencies (`requirements.txt`)

* `pydantic>=2.0.0` (Strict schema contract validation)
* `numpy>=1.24.0` (Deterministic audio resampling and normalization)

---

## 4. Running the Tests

The entire test suite uses Python's standard `unittest` framework and is also 100% compatible with `pytest`.

### Run All Tests via Unittest:

```bash
$env:PYTHONPATH = "src;."
python -m unittest discover -s tests -p "test_*.py" -v
```

### Run by Functional Area:

```bash
# Week 2 Orchestrator tests
python -m unittest tests/test_orchestrator.py -v

# Week 2 Audio Preprocessing tests
python -m unittest tests/test_preprocessing.py -v

# Week 2 Reliability and Error Handling tests
python -m unittest tests/test_reliability.py -v

# Week 2 End-to-End Integration tests
python -m unittest tests/test_integration.py -v

# Week 3 Stage 1 tests
python -m unittest tests/test_session_transcription.py -v

# Week 3 Stage 2 & review-fix regression tests
python -m unittest tests/test_week3_stage2.py tests/test_week3_review_fixes.py -v

# Week 1 Regression tests
python -m unittest tests/test_schemas.py tests/test_adapter.py tests/test_fake_transcriber.py tests/test_accumulator.py -v
```

### Test Suite Summary:
* **Total Tests:** 163
* **Failures / Errors:** 0 (100% Passing)
* **Execution Time:** < 1 second

---

## 5. Running the Demonstration

To execute the Week 2 end-to-end demonstration:

```bash
python demo.py
```

### What the Demo Shows:
1. **Audio Preprocessing**: Ingests synthetic 48kHz Stereo `AudioChunk`s, resamples to 16kHz Mono, and normalizes peak amplitude.
2. **Orchestrated Ingestion**: Streams chunks into `DeterministicFakeTranscriber` through `STTOrchestrator`.
3. **Live Interim Progression**: Displays provisional interim hypotheses being superseded in real time.
4. **Buffer Flushing**: Flushes pending interim state upon stream closure.
5. **Out-of-Order Handling**: Reorders out-of-order packets chronologically.
6. **Deduplication**: Suppresses duplicate events by `event_id`.
7. **Reliability & Recovery**: Simulates a flaky provider that drops connections twice, proving automatic recovery on the 3rd attempt via bounded exponential retries.
8. **Final Timeline**: Displays structured timeline of all finalized segments.

---

## 6. Example Usage

```python
from academiaai.audio.schemas import AudioChunk, AudioFormat
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.orchestrator import STTOrchestrator, OrchestratorConfig
from w2_stt.preprocessing import AudioPreprocessingConfig
from w2_stt.reliability import RetryConfig

# 1. Configure audio preprocessing (48kHz Stereo -> 16kHz Mono)
pre_cfg = AudioPreprocessingConfig(
    target_sample_rate=16000,
    target_channels=1,
    normalize_audio=True,
    target_peak_level=0.95,
)

# 2. Configure reliability and retries
retry_cfg = RetryConfig(
    max_retries=3,
    initial_backoff_seconds=0.05,
    backoff_multiplier=2.0,
    timeout_seconds=5.0,
)

# 3. Initialize Orchestrator with adapter
adapter = DeterministicFakeTranscriber()
orchestrator = STTOrchestrator(
    adapter=adapter,
    config=OrchestratorConfig(
        session_id="lecture-demo-101",
        preprocessing_config=pre_cfg,
        retry_config=retry_cfg,
    ),
)

# 4. Stream audio chunks (e.g. from Worker 1 VAD)
fmt = AudioFormat(sample_rate=48000, channels=2, sample_width=2)
raw_pcm_bytes = bytes(48000 * 2 * 2 // 10)  # 100ms
chunk = AudioChunk(data=raw_pcm_bytes, format=fmt, sequence_id=0, timestamp_ms=0.0)

events = orchestrator.process_chunk(chunk)

# 5. Flush trailing buffers upon stream end
orchestrator.flush()

# 6. Retrieve continuous transcript
print("Final Transcript:", orchestrator.get_transcript())
```

---

## 7. Known Limitations & Future Scope

1. **Deterministic Mock vs Cloud Providers**: All current demonstrations use `DeterministicFakeTranscriber` for zero-cost, offline repeatability. Real cloud providers (Deepgram, Whisper API, AssemblyAI) implement `BaseTranscriptionAdapter` in subsequent workstreams.
2. **Sample Width**: Preprocessing supports 8-bit, 16-bit (standard), and 32-bit PCM. Exotic encodings (e.g. mu-law / a-law) should be decoded prior to ingestion or handled by external decoders.
3. **Resampling Algorithm**: Resampling uses linear interpolation for fast deterministic execution without external C library bindings. Band-limited polyphase sinc interpolation can be enabled if acoustic fidelity at high Nyquist cutoffs is needed.

---

## 8. Week 3 Stage 1: Session-Aware Revisions and Confidence Review

`SessionAwareTranscriptionManager` adds session-isolated transcript update events on top of
the Week 2 `STTOrchestrator`. It creates a separate adapter, orchestrator, and accumulator
per session; pass an adapter factory rather than sharing a stateful provider instance.

Each emitted `SessionTranscriptEvent` includes a session ID, correlation ID, sequence ID,
event type, timestamp, segment ID and text where applicable, plus confidence when the
provider supplies it. Interim events are emitted as `revision` updates with per-segment revision numbers.
Final events are emitted as `finalization` updates and cannot be replaced by later interim
events. Duplicate provider event IDs and stale interim sequence IDs are suppressed. The
underlying Week 2 accumulator continues to order segments chronologically.

Confidence threshold is configurable from `0.0` to `1.0`. Segments below the threshold
remain in the transcript and carry `review_required=True`; they are not discarded. If a
provider has no confidence score, the segment confidence is `None` and the event is flagged
for review. Existing numeric confidence values and adapter behavior remain supported.

```python
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.session_transcription import SessionAwareTranscriptionManager

manager = SessionAwareTranscriptionManager(
    adapter_factory=DeterministicFakeTranscriber,
    confidence_threshold=0.90,
)
session_id = manager.create_session(correlation_id="lecture-correlation")
updates = manager.process_chunk(session_id, b"\x00\x01" * 80)
for update in updates:
    print(update.event_type.value, update.segment_id, update.review_required, update.text)
manager.finalize_session(session_id)
print(manager.get_transcript(session_id))
```

Run the offline Week 3 end-to-end demonstration (W1 audio events, synthetic outage with deterministic mock fallback, W3 mock reasoning, and in-memory event sink) from `W2/`:

```powershell
$env:PYTHONPATH = "src;."
python demo_week3.py
```

Stage 1 (`SessionAwareTranscriptionManager` / `ConfidencePolicy`) provides session-scoped transcription updates, revision/finalization semantics, and confidence review flags around the synchronous W2 pipeline; Stage 2 (Section 9) layers cooperative cancellation, fallback, audio-event ordering, and W3/W5 adapters on top.

---

## 9. Week 3 D17-D21: Cancellation and Integration Adapters

`SessionAwareTranscriptionManager.cancel_session(session_id)` is idempotent and signals
cancellation for only that session. It prevents subsequent chunks and retries, discards a
provider result if cancellation was requested while that synchronous call was running, clears
pending interim/provider buffers after the call returns, and preserves already finalized text.
Synchronous Python provider calls cannot be forcibly interrupted; `cancel_session` returns
the cancellation event promptly, but the worker thread and its cleanup may remain active until
the provider call returns. This is cooperative cancellation, not forced termination.

The manager wraps each primary adapter in `FallbackTranscriptionAdapter` by default.
Transient network/service failures (`STTTransientError` / `STTTimeoutError`) or explicit
quota exhaustion (`STTQuotaExceededError` and explicit error codes) switch that session
lazily to its fallback adapter (without invoking the fallback on successful primary chunks);
the fallback remains active until reset. When `OrchestratorConfig.retry_config` is explicitly
configured, transient primary failures are retried with bounded backoff before switching to
fallback; when omitted, failover occurs immediately on the first transient or quota error.
Authentication, permission, input, and configuration errors never fall back. Emitted events
carry `provider_fallback` (`"deterministic_mock"` for `DeterministicFakeTranscriber`, or the
custom fallback adapter's `provider_name`) and a sanitized fallback reason.
`FallbackTranscriptionAdapter` and `SessionAwareTranscriptionManager` sanitize provider error
messages even when fallback is disabled; direct `STTOrchestrator` calls and
`to_transcript_error_info()` retain diagnostic messages for debugging unless callers use
`to_sanitized_transcript_error_info()`.

Timeouts in `execute_with_retry` run the attempt in a daemon thread when `timeout_seconds` is
set so timeouts return promptly without blocking on `ThreadPoolExecutor.shutdown(wait=True)`.
When `timeout_seconds` is `None`, the operation runs directly on the calling thread without
spawning a thread. Synchronous Python provider calls still cannot be forcibly terminated and
run until return or process exit.

`AudioInputEvent` wraps (but does not duplicate) W1's `AudioChunk` with `session_id` and
`correlation_id`. `AudioEventTranscriptionPipeline` accepts this envelope or a mapping containing
the existing W1 chunk fields. Per-session chunks are reordered within a bounded window
(default 8 sequence positions), duplicate/late sequence IDs are suppressed, and a missing
sequence is explicitly emitted as `AUDIO_SEQUENCE_GAP` when the window is exceeded or the
session is finalized. Missing audio is never synthesized, and its transcript is never inferred.

The optional `W3ReasoningAdapter` calls W3 only for finalized transcript events. It builds the
existing `ReasoningRequest` using the session ID and transcript as `user_query`; callers inject
W3's request model and engine, and may provide additional context through a separate W3
integration layer. W4 has no transcript-to-`WorkflowPlan` contract, so W2 does not invent a
workflow planner or bypass W4 approval gates.

`W5SessionEventSink` adapts transcript updates to W5's existing generic `SessionEvent` and
async session repository (`transcript.revision`, `transcript.finalized`, `transcript.error`,
`transcript.cancelled`). The W5 application injects its `SessionEvent` factory and repository.
Repository failures are normalized into sanitized `STTTimeoutError`, `STTTransientError`, or
`STTPermanentError`, and both sinks use a bounded in-memory seen-event-ID cache (default
`10_000`). Because W5's `InMemorySessionRepository.add_event()` does not deduplicate by
`event_id`, sink deduplication is process-local. This persists events for the W5
session-events REST endpoint; it does not create a websocket or push event bus. The included
`InMemoryTranscriptEventSink` provides an idempotent offline sink. W6 currently consumes mock
transcript data and has no live W2 event consumer, so frontend wiring remains an integration
dependency.

Run the end-to-end offline demonstration from `W2/`:

```powershell
$env:PYTHONPATH = "src;."
python demo_week3.py
```

The demo uses deterministic W1 audio fixtures, a synthetic provider outage, the deterministic
mock fallback, the W3 mock reasoning engine, and an in-memory event sink. It performs no
network requests and uses no microphone or recording.
