# Academiaai AI Voice Co-Pilot

## Worker 1 (W1): Audio Input & Voice Activity Detection (VAD)

This directory contains the production-grade audio ingestion and Voice Activity Detection (VAD) pipeline for **Worker 1 (W1)** of the Academiaai AI Voice Co-Pilot project. It is entirely self-contained, reproducible, hardware-independent, and deterministic.

---

## Architecture Overview

Worker 1 implements an end-to-end audio ingestion stream designed to deliver validated, continuous audio frames and speech activity decisions to downstream speech recognition and AI dialogue components:

```text
[ MockAudioDeviceAdapter ]
          │ (Enumeration & Permission Checks: UNKNOWN -> GRANTED)
          ▼
[ AudioLifecycleController ] ── (IDLE -> RUNNING -> PAUSED -> STOPPED)
          │
          ▼
[ FakeMicrophoneSource / DeterministicChunker ]
          │ (Atomic, frame-aligned AudioChunks)
          ▼
[ ThresholdVAD ] ── (Normalized RMS energy & min speech duration)
          │
          ▼
[ BoundedAudioBuffer ] ── (FIFO bounded memory & backpressure: DROP_NEWEST)
```

---

## Module Breakdown & Responsibilities

| Module | Responsibilities | Key Classes & Contracts |
| --- | --- | --- |
| `schemas.py` | Audio contracts, sample rates, chunk integrity, and exception hierarchy | `AudioFormat`, `AudioChunk`, `AudioError`, `AudioFormatError`, `AudioChunkError`, `EmptyChunkError`, `CorruptChunkError` |
| `sources.py` | Deterministic synthetic audio generator and stream chunker | `FakeMicrophoneSource`, `DeterministicChunker`, `SignalType` (`SINE_WAVE`, `SILENCE`, `WHITE_NOISE`, `SPEECH_LIKE`) |
| `devices.py` | Audio input device model, permission states, and mock adapter | `AudioDevice`, `AudioDeviceAdapter`, `MockAudioDeviceAdapter`, `PermissionState` (`UNKNOWN`, `REQUESTED`, `GRANTED`, `DENIED`), `DeviceError` hierarchy |
| `lifecycle.py` | Audio capture session state machine and chunk ingestion gates | `AudioLifecycleController`, `LifecycleState` (`IDLE`, `RUNNING`, `PAUSED`, `STOPPED`), `InvalidStateTransitionError`, `SessionNotRunningError` |
| `vad.py` | Baseline Voice Activity Detection using RMS energy and duration filtering | `VADInterface`, `ThresholdVAD`, `VADResult`, `SpeechSegment`, `calculate_chunk_rms`, `VADError`, `VADConfigurationError` |
| `buffer.py` | Bounded FIFO audio buffer with backpressure and sequence tracking | `BoundedAudioBuffer`, `BackpressurePolicy` (`DROP_NEWEST`, `DROP_OLDEST`), `BufferStats`, `AudioBufferError`, `BufferCapacityError` |
| `pipeline.py` | Coordinated integration harness wiring devices, lifecycle, source, VAD, and buffer | `AudioPipeline`, `PipelineStepResult`, `PipelineSummary` |
| `events.py` | Normalized Week 3 audio events and deterministic emitter (D15–D16) | `AudioEvent`, `SpeechStartEvent`, `AudioDataEvent`, `SpeechEndEvent`, `AudioEventType`, `AudioEventEmitter`, `AudioEventError` |
| `recovery.py` | Device-loss detection, bounded retry recovery, and cancellation (D17–D18) | `RecoveryState`, `RecoveryConfig`, `RecoveryStatus`, `MockRecoverableDeviceAdapter`, `DeviceRecoveryManager`, `DeviceLostError`, `SessionCancelledError` |
| `transcription_bridge.py` | W1-to-W2 transcription adapter bridge (D19–D20) | `W2TranscriptionAdapterProtocol`, `W2TranscriptionBridge`, `BridgeStats`, `SequenceGapRecord`, `BridgeErrorRecord`, `TranscriptionBridgeError` |
| `week3_pipeline.py` | Integrated Week 3 pipeline preserving Week 2 `AudioPipeline` | `IntegratedAudioPipeline`, `IntegratedStepResult`, `IntegratedPipelineSummary` |
| `demo_week3.py` | Offline 10-step Week 3 mock integration demonstration | `DemoW2CompatibleAdapter`, `run_week3_demo()` |
| `cli.py` | Interactive command-line interface for Week 1 & Week 2 demonstrations | `main()`, `run_pipeline_demo()`, `run_week2_demo()`, `run_invalid_chunk_demonstration()` |

---

## Detailed Component Specifications

### 1. Audio Device & Permission Workflow (`devices.py`)

The audio device layer abstracts hardware microphones without requiring OS audio drivers, native audio bindings, or paid cloud APIs:

- **Permission States**:
  - `UNKNOWN`: Initial unprompted state. Capture is disallowed.
  - `REQUESTED`: Permission request currently pending.
  - `GRANTED`: Capture is permitted.
  - `DENIED`: Capture is explicitly blocked.
- **Access Guard**: `validate_capture_allowed()` ensures that both a device is explicitly selected and permission is `GRANTED`. If no device is selected, `DeviceNotSelectedError` is raised; if permission is not granted, `DevicePermissionError` is raised.

### 2. Audio Lifecycle Controller (`lifecycle.py`)

Enforces a deterministic finite-state machine (FSM) over the capture session:

- **Valid Transitions**:
  - `IDLE -> RUNNING`: Triggered via `start()`. Validates device selection and permission state.
  - `RUNNING -> PAUSED`: Triggered via `pause()`. Suspends chunk ingestion while preserving sequence tracking.
  - `PAUSED -> RUNNING`: Triggered via `resume()`. Re-enables chunk ingestion seamlessly.
  - `RUNNING -> STOPPED` or `PAUSED -> STOPPED`: Triggered via `stop()`. Cleanly terminates session.
  - `STOPPED -> IDLE`: Triggered via `reset()`. Clears counters to permit a new session.
- **Chunk Gate**: `accept_chunk(chunk)` strictly requires `LifecycleState.RUNNING`. Attempting to ingest audio during `IDLE`, `PAUSED`, or `STOPPED` states raises `SessionNotRunningError` and increments rejection diagnostics.

### 3. Voice Activity Detection (`vad.py`)

A deterministic baseline energy/amplitude Voice Activity Detector:

- **Energy Metric**: Normalized Root-Mean-Square (RMS) amplitude:
  $$\text{RMS} = \sqrt{\frac{1}{N} \sum_{i=1}^{N} \left(\frac{s_i}{32768}\right)^2}$$
- **Units**: Dimensionless normalized amplitude in $[0.0, 1.0]$.
  - `0.000`: Digital silence (`SignalType.SILENCE`).
  - `~0.012`: Low-level background noise (`SignalType.WHITE_NOISE`, amplitude=0.02).
  - `~0.354`: Pure sine wave tone at 0.5 amplitude.
- **Default Threshold**: `0.05` separates ambient silence/noise from voiced phonemes.
- **Minimum Speech Duration (`min_speech_duration_ms`)**:
  - Eliminates transient noise bursts (clicks, thumps).
  - Continuous speech duration is accumulated while chunks exceed the threshold. Only when cumulative duration reaches `min_speech_duration_ms` is `is_speech` confirmed `True`.
  - Ongoing speech runs are finalized into `SpeechSegment` records upon returning to silence or when the stream terminates via `finalize()`.

### 4. Bounded Audio Buffer (`buffer.py`)

A bounded FIFO buffer ensuring deterministic memory consumption:

- **Capacity**: Enforces a strict upper bound `max_capacity` on retained chunks.
- **Backpressure Policy**:
  - `DROP_NEWEST` (Default): When full, incoming chunks are dropped to safeguard historical audio frames.
  - `DROP_OLDEST`: When full, the oldest chunk in the FIFO is evicted (`popleft()`) to prioritize recent audio.
- **Sequence Continuity & Diagnostic Counters**:
  - Rejects late chunks (`sequence_id <= last_seen_sequence_id`) to prevent silent reordering or duplicates.
  - Tracks sequence gaps if sequence IDs arrive with missing intervals.
  - Exposes `dropped_chunks`, `overflow_count`, `sequence_gaps`, `late_chunks`, and `total_duration_ms`.

---

## Quick Start & Verification

### 1. Running Unit Tests

Execute the comprehensive test suite (102 tests across Week 1, Week 2, and Week 3) using Python's standard `unittest`:

```powershell
$env:PYTHONPATH="src"
python -m unittest discover -s tests -v
```

### 2. Running the Week 3 Demonstration

Run the offline 10-step Week 3 integration demo (mock device, events, W2-compatible handoff, device loss, reconnection, and cancellation cleanup):

```powershell
$env:PYTHONPATH="src"
python -m academiaai.audio.demo_week3
```

### 3. Running the Week 2 Demonstration

Run the complete 11-step end-to-end pipeline demonstration:

```powershell
$env:PYTHONPATH="src"
python -m academiaai.audio.cli --demo-week2
```

The demonstration guides you through:

1. Enumerating mock devices.
2. Selecting an active input device.
3. Requesting and simulating microphone permission.
4. Starting the audio lifecycle controller.
5. Generating synthetic speech-like audio.
6. Performing real-time RMS Voice Activity Detection.
7. Pushing chunks into the bounded FIFO buffer.
8. Demonstrating buffer capacity enforcement and overflow counters.
9. Pausing the stream (verifying chunk rejection) and resuming.
10. Stopping the session cleanly.
11. Printing a diagnostic execution summary.

### 3. Running Week 1 Demonstrations (Preserved)

Streaming synthetic speech-like chunks:

```powershell
$env:PYTHONPATH="src"
python -m academiaai.audio.cli --signal speech_like --chunks 10 --verbose
```

Demonstrating error rejection for invalid formats, corrupt chunks, and empty payloads:

```powershell
$env:PYTHONPATH="src"
python -m academiaai.audio.cli --test-invalid
```

---

## Week 3: Events, Recovery & W2 Transcription Integration (D15–D21)

### 1. Normalized Audio Events (`events.py`, D15–D16)

Every event emitted by `AudioEventEmitter` is immutable (`frozen=True`) and carries:

| Field | Type | Description |
| --- | --- | --- |
| `session_id` | `str` | Session identifier shared across all events in a capture session |
| `correlation_id` | `str` | Utterance-scoped identifier preserved from `SpeechStartEvent` through `SpeechEndEvent` |
| `event_id` | `str` | Unique event identifier |
| `sequence_number` | `int` | Strictly monotonic event sequence number (`0, 1, 2, ...`) within a session |
| `timestamp` | `float` | Non-negative finite timestamp in seconds |
| `event_type` | `AudioEventType` | `speech_start`, `audio_data`, or `speech_end` |

- `SpeechStartEvent`: Emitted once when speech crosses the VAD threshold (new `correlation_id` allocated per utterance).
- `AudioDataEvent`: Wraps the authoritative `academiaai.audio.schemas.AudioChunk` (no duplicate audio schema). Exposes `to_w2_payload()` returning `{"session_id", "correlation_id", "chunk"}` matching W2's `w2_stt.audio_events.normalize_audio_event()`.
- `SpeechEndEvent`: Emitted once when speech returns to silence or `flush()` is called.
- Duplicate `SpeechStartEvent`, duplicate `SpeechEndEvent`, and replayed chunk `sequence_id`s are suppressed deterministically.

### 2. Device-Loss Recovery & Cancellation (`recovery.py`, D17–D18)

- `RecoveryState`: `HEALTHY -> DEVICE_LOST -> RECOVERING -> RECOVERED | FAILED | CANCELLED`.
- `RecoveryConfig`: Configurable `max_retries`, `retry_delay_seconds`, `clear_buffer_on_loss`, and `clear_buffer_on_cancel`.
- `MockRecoverableDeviceAdapter`: Extends `MockAudioDeviceAdapter` with `disconnect()`, `reconnect()`, `set_fail_next_reconnects()`, `open_stream()`, and `release()`.
- `DeviceRecoveryManager`: Enforces bounded retries (no infinite loops), prevents duplicate concurrent recovery loops, safely releases unavailable device resources, clears the bounded buffer, and guarantees a **cancelled session can never be restarted**.

### 3. W2 Transcription Integration (`transcription_bridge.py`, D19–D20)

`W2TranscriptionBridge` connects normalized W1 audio events to Worker 2's actual `BaseTranscriptionAdapter` contract inspected on `origin/feature/w2:W2/src/w2_stt/adapter.py`:

- `provider_name: str`
- `process_audio_chunk(chunk: bytes, context: Optional[Dict[str, Any]] = None) -> List[Any]`
- `flush() -> List[Any]`
- `reset() -> None`

No W2 schemas (`TranscriptSegment`, `TranscriptEvent`, `TranscriptErrorInfo`, `SessionTranscriptEvent`) are duplicated in W1; events returned by the W2 adapter are forwarded untouched.

Guarantees:
- Preserves `session_id`, `correlation_id`, `event_id`, `sequence_number`, `timestamp_ms`, `duration_ms`, and audio format metadata in W2's `context` dict.
- Enforces strict session isolation (`TranscriptionBridgeError` on cross-session event injection).
- Explicitly records sequence gaps (`SequenceGapRecord`) without fabricating missing audio.
- Safely skips duplicate chunks, late chunks, and non-speech/silence chunks (configurable via `transcribe_silence`).
- Flushes W2 on `SpeechEndEvent` (configurable via `flush_on_speech_end`) and resets both bridge and adapter on `reset_session()`.
- Contains adapter failures safely as `BridgeErrorRecord` telemetry without crashing audio capture.

### 4. Day 21 Team Integration Contract

```text
W1 Audio (AudioFormat, AudioChunk, SpeechStartEvent, AudioDataEvent, SpeechEndEvent)
  -> W2 Transcription (BaseTranscriptionAdapter / AudioEventTranscriptionPipeline)
  -> W3 Reasoning (via W2 W3ReasoningAdapter)
  -> W4 Workflow Policy
  -> W5 Backend
  -> W6 Frontend
```

Note on standalone W1 environment: `w2_stt` lives on `origin/feature/w2` and depends on `pydantic>=2.0.0`, which is not installed in the standalone W1 zero-dependency environment. Week 3 tests verify structural conformance against the exact `BaseTranscriptionAdapter` contract using an offline test double.

---

## Audio Release Readiness (Week 4, D22–D30)

- **Capture State UI Indicator (`capture_state.py`)**: `CaptureState` (`RECORDING`, `PAUSED`, `STOPPED`) derived directly from `LifecycleState` and `RecoveryState` via `CaptureStateMonitor`.
- **Privacy & No-Disk-Write Guarantee**: Default capture, buffering, recovery, cancellation, and profiling never persist audio to disk (`tests/test_audio/test_privacy.py`).
- **Performance & Memory Profiling (`profiling.py`)**:
  ```powershell
  $env:PYTHONPATH="src"
  python -m academiaai.audio.profiling --chunks 500
  ```
- **Stress Testing & Regression Fixtures**: `tests/test_audio/test_stress.py` and `tests/test_audio/fixtures.py` cover 1,000-chunk bounded-memory streams, backpressure policies, repeated disconnects, recovery exhaustion, and zero-recording fixtures.
- **Offline Release Demo (`demo_week4.py`)**:
  ```powershell
  $env:PYTHONPATH="src"
  python -m academiaai.audio.demo_week4
  ```
- **Documentation**:
  - [Audio Device Troubleshooting Guide](docs/audio-device-troubleshooting.md)
  - [W1 Week 4 Release Report](docs/w1-week4-release-report.md)

---

## Limitations of Deterministic Mock VAD

- **Energy Metric Baseline**: The current VAD calculates time-domain RMS energy across the raw PCM frame. It does not perform frequency-domain spectral analysis (e.g. FFT, spectral tilt, zero-crossing rate) or machine-learning feature extraction (e.g. Silero VAD, WebRTC VAD GMMs).
- **Acoustic Noise Sensitivity**: High-energy non-speech sounds (e.g. loud uniform white noise with amplitude > 0.1) will exceed the RMS threshold. Downstream production systems should front this with acoustic echo cancellation (AEC) and spectral noise suppression.
- **Purpose**: This implementation provides a deterministic, zero-dependency, testable software contract for pipeline integration and co-pilot state coordination without physical audio hardware dependencies.
