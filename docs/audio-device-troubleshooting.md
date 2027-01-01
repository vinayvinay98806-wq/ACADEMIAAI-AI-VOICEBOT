# Audio Device Troubleshooting Guide (W1)

Practical diagnostic and recovery reference for developers and end users of the AcademiaAI Voicebot Worker 1 (W1) audio module.

---

## 1. Device Detection

### No microphone detected
- **Symptoms:** `DeviceError: MockAudioDeviceAdapter requires at least one device`, or empty list from `list_devices()`.
- **Likely causes:** Unplugged hardware, disabled OS input device, or empty custom device catalog passed to the adapter.
- **Diagnostic steps:** Call `adapter.list_devices()` and verify OS sound settings show an active input device.
- **Recommended fixes:** Reconnect microphone, enable input device in OS settings, or pass a valid device list in mock mode.
- **Recovery procedure:** Re-initialize adapter, call `get_default_device()`, then `select_device(device.device_id)`.

### Wrong input device selected
- **Symptoms:** Audio is silent or picks up ambient noise instead of speech.
- **Likely causes:** System default points to a virtual cable, monitor mic, or disconnected headset.
- **Diagnostic steps:** Inspect `adapter.get_selected_device()` and compare with `adapter.list_devices()`.
- **Recommended fixes:** Explicitly select the intended device ID via `select_device(device_id)`.
- **Recovery procedure:** Stop active session, select correct device, restart session.

### Device enumeration failures
- **Symptoms:** `DeviceNotFoundError` during selection.
- **Likely causes:** Stale `device_id` after hot-unplugging or typo in ID string.
- **Diagnostic steps:** Log `adapter.list_devices()` and verify exact `device_id`.
- **Recommended fixes:** Refresh device list before selecting.
- **Recovery procedure:** Fall back to `get_default_device()` if available.

---

## 2. Permissions

### Microphone permission denied
- **Symptoms:** `DevicePermissionError: Audio capture blocked: Microphone permission is DENIED.`
- **Likely causes:** User denied permission prompt or OS privacy policy blocks microphone access.
- **Diagnostic steps:** Check `adapter.get_permission_state()`.
- **Recommended fixes:** Grant microphone access in OS privacy settings (Windows Settings → Privacy → Microphone). In mock mode, call `adapter.grant_permission()`.
- **Recovery procedure:** Re-request permission (`request_permission()`), verify state is `GRANTED`, then call `start()` or `resume()`.

### Permission changes while application is running
- **Symptoms:** `resume()` raises `DevicePermissionError` after pause/resume.
- **Likely causes:** OS revoked microphone access mid-session.
- **Diagnostic steps:** Check `adapter.is_capture_allowed()` and lifecycle state.
- **Recommended fixes:** Re-grant permission and re-verify before resuming capture.
- **Recovery procedure:** Keep UI capture indicator at `PAUSED`/`STOPPED` until permission is restored.

---

## 3. Capture Problems

### No audio received / empty audio chunks
- **Symptoms:** `EmptyChunkError: AudioChunk data is empty (0 bytes)` or zero chunks processed.
- **Likely causes:** Source reached `total_chunks` / `total_duration_ms` limit, session not in `RUNNING` state (`SessionNotRunningError`), or muted device.
- **Diagnostic steps:** Check `lifecycle.state`, `source.read_chunk()`, and `CaptureStateMonitor.get_state()`.
- **Recommended fixes:** Ensure session is started (`start()`) and UI state is `RECORDING`.
- **Recovery procedure:** Reset source/chunker if stream ended and start a new session.

### Unexpected silence
- **Symptoms:** `ThresholdVAD` returns `energy=0.0`, `is_speech=False`, no `SpeechStartEvent` emitted.
- **Likely causes:** Muted microphone, `SignalType.SILENCE` configured, or `energy_threshold` set too high.
- **Diagnostic steps:** Measure `calculate_chunk_rms(chunk)` against `vad.energy_threshold`.
- **Recommended fixes:** Lower `energy_threshold` (default `0.05`) or verify input gain.
- **Recovery procedure:** Adjust threshold and reset VAD before re-testing.

### Distorted, corrupted, or misaligned audio
- **Symptoms:** `CorruptChunkError: data length (...) is not aligned to frame size`.
- **Likely causes:** Partial frame buffer flushed or mismatched `sample_width` / `channels`.
- **Diagnostic steps:** Check `len(chunk.data) % chunk.format.bytes_per_frame == 0` and verify `duration_ms`.
- **Recommended fixes:** Use `DeterministicChunker` to slice byte streams into frame-aligned chunks.
- **Recovery procedure:** Discard corrupt fragment (`flush(drop_incomplete=True)`) and continue with aligned chunks.

### Incorrect sample rate or channel configuration
- **Symptoms:** `AudioFormatError: Unsupported sample rate` or `Invalid channel count`.
- **Likely causes:** Non-standard rate (e.g. `12345 Hz`) or >2 channels.
- **Diagnostic steps:** Validate against `STANDARD_SAMPLE_RATES` and `SUPPORTED_CHANNELS` (`1` or `2`).
- **Recommended fixes:** Use `AudioFormat(sample_rate=16000, channels=1, sample_width=2)`.

---

## 4. Runtime Failures

### Device disconnected during capture
- **Symptoms:** `DeviceLostError: Audio capture blocked: Device disconnected (...)`; log: `Audio device loss detected: ...`.
- **Likely causes:** USB unplug, Bluetooth drop, or driver reset.
- **Diagnostic steps:** Inspect `recovery.get_status()` (`state=DEVICE_LOST`, `loss_count`). UI state moves from `RECORDING` to `PAUSED`.
- **Recommended fixes:** Allow `DeviceRecoveryManager` bounded retries via `attempt_recovery()`.
- **Recovery procedure:** On `RECOVERED`, resume capture. On `FAILED`, surface error to user and start a fresh session after reconnecting hardware.

### Reconnection failures / retry exhaustion
- **Symptoms:** Log: `Audio device recovery failed: ...`; `status.state == RecoveryState.FAILED`.
- **Likely causes:** Hardware remains unplugged or driver unavailable beyond `max_retries`.
- **Diagnostic steps:** Inspect `status.attempts` and `status.last_error`.
- **Recommended fixes:** Increase `max_retries` / `retry_delay_seconds` in `RecoveryConfig` if transient, otherwise check physical hardware.
- **Recovery procedure:** Confirm buffer is cleared (`buffer.size == 0`) and start a new session once device is healthy.

### Buffer overflow
- **Symptoms:** `buffer.get_stats().overflow_count > 0`, `dropped_chunks > 0`.
- **Likely causes:** Producer outpaces consumer while buffer is at `max_capacity`.
- **Diagnostic steps:** Inspect `BufferStats` (`current_size`, `capacity`, `overflow_count`, `dropped_chunks`).
- **Recommended fixes:** Increase `buffer_capacity`, consume faster, or choose `BackpressurePolicy.DROP_OLDEST` if newest audio should be favored.

### High latency or memory growth
- **Symptoms:** Slow chunk handling or rising `tracemalloc` usage.
- **Diagnostic steps:** Run `python -m academiaai.audio.profiling --chunks 500`.
- **Recommended fixes:** Verify `buffer.clear()`, `emitter.reset()`, and `bridge.reset_session()` are called at session boundaries.

### Cancellation problems
- **Symptoms:** `SessionCancelledError: Cannot start/resume/process audio on a cancelled session.`
- **Likely causes:** Calling `start()` or `step()` after `cancel()`. This is intentional: a cancelled session must never restart.
- **Diagnostic steps:** Check `recovery.is_cancelled` and `recovery.can_restart`.
- **Recommended fixes:** Instantiate a new pipeline or call `recovery.reset_for_new_session()` only for a brand-new session.
