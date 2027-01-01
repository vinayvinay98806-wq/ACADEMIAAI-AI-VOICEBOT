"""Week 3 integrated W1 audio pipeline (events + recovery + W2 transcription handoff).

Wires:
MockRecoverableDeviceAdapter
  -> AudioLifecycleController
  -> FakeMicrophoneSource
  -> ThresholdVAD
  -> BoundedAudioBuffer
  -> AudioEventEmitter (SpeechStartEvent, AudioDataEvent, SpeechEndEvent)
  -> DeviceRecoveryManager
  -> W2TranscriptionBridge (optional)

Leaves Week 2 `AudioPipeline` completely untouched for backwards compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

from .buffer import BackpressurePolicy, BoundedAudioBuffer, BufferStats
from .events import AudioEvent, AudioEventEmitter
from .lifecycle import AudioLifecycleController, LifecycleState, SessionNotRunningError
from .recovery import (
    DeviceLostError,
    DeviceRecoveryManager,
    MockRecoverableDeviceAdapter,
    RecoveryConfig,
    RecoveryState,
    RecoveryStatus,
    SessionCancelledError,
)
from .schemas import AudioChunk, AudioFormat
from .sources import FakeMicrophoneSource, SignalType
from .transcription_bridge import BridgeStats, W2TranscriptionAdapterProtocol, W2TranscriptionBridge
from .vad import SpeechSegment, ThresholdVAD, VADResult


@dataclass(frozen=True)
class IntegratedStepResult:
    """Result of one integrated Week 3 pipeline step."""

    chunk: AudioChunk
    vad_result: VADResult
    enqueued: bool
    audio_events: List[AudioEvent] = field(default_factory=list)
    transcript_events: List[Any] = field(default_factory=list)


@dataclass(frozen=True)
class IntegratedPipelineSummary:
    """Summary of an integrated Week 3 pipeline session."""

    session_id: str
    lifecycle_state: LifecycleState
    recovery_status: RecoveryStatus
    total_chunks_processed: int
    total_audio_events: int
    buffer_stats: BufferStats
    speech_segments: List[SpeechSegment]
    bridge_stats: Optional[BridgeStats] = None


class IntegratedAudioPipeline:
    """End-to-end Week 3 pipeline preserving all Week 1 and Week 2 components."""

    def __init__(
        self,
        device_adapter: MockRecoverableDeviceAdapter,
        lifecycle: AudioLifecycleController,
        source: FakeMicrophoneSource,
        vad: ThresholdVAD,
        buffer: BoundedAudioBuffer,
        emitter: AudioEventEmitter,
        recovery: DeviceRecoveryManager,
        transcription_bridge: Optional[W2TranscriptionBridge] = None,
    ) -> None:
        self.adapter = device_adapter
        self.lifecycle = lifecycle
        self.source = source
        self.vad = vad
        self.buffer = buffer
        self.emitter = emitter
        self.recovery = recovery
        self.transcription_bridge = transcription_bridge

        self.lifecycle.device_adapter = self.adapter
        self._step_results: List[IntegratedStepResult] = []
        self._all_audio_events: List[AudioEvent] = []
        self._all_transcript_events: List[Any] = []

    @classmethod
    def create_default(
        cls,
        session_id: Optional[str] = None,
        signal_type: SignalType = SignalType.SPEECH_LIKE,
        chunk_duration_ms: float = 20.0,
        sample_rate: int = 16000,
        buffer_capacity: int = 50,
        energy_threshold: float = 0.05,
        min_speech_duration_ms: float = 40.0,
        backpressure_policy: BackpressurePolicy = BackpressurePolicy.DROP_NEWEST,
        recovery_config: Optional[RecoveryConfig] = None,
        transcription_adapter: Optional[W2TranscriptionAdapterProtocol] = None,
        emit_non_speech: bool = False,
        id_factory: Optional[Callable[[str], str]] = None,
        sleep_func: Callable[[float], None] = lambda _: None,
    ) -> IntegratedAudioPipeline:
        """Instantiate a complete deterministic Week 3 pipeline."""
        audio_format = AudioFormat(sample_rate=sample_rate, channels=1, sample_width=2)
        adapter = MockRecoverableDeviceAdapter()
        lifecycle = AudioLifecycleController(device_adapter=adapter)
        source = FakeMicrophoneSource(
            audio_format=audio_format,
            chunk_duration_ms=chunk_duration_ms,
            signal_type=signal_type,
            amplitude=0.5,
        )
        vad = ThresholdVAD(
            energy_threshold=energy_threshold,
            min_speech_duration_ms=min_speech_duration_ms,
        )
        buffer = BoundedAudioBuffer(
            max_capacity=buffer_capacity,
            policy=backpressure_policy,
        )
        emitter = AudioEventEmitter(
            session_id=session_id,
            emit_non_speech=emit_non_speech,
            id_factory=id_factory,
        )
        recovery = DeviceRecoveryManager(
            config=recovery_config,
            sleep_func=sleep_func,
        )
        bridge = (
            W2TranscriptionBridge(adapter=transcription_adapter)
            if transcription_adapter is not None
            else None
        )
        return cls(
            device_adapter=adapter,
            lifecycle=lifecycle,
            source=source,
            vad=vad,
            buffer=buffer,
            emitter=emitter,
            recovery=recovery,
            transcription_bridge=bridge,
        )

    @property
    def session_id(self) -> str:
        return self.emitter.session_id

    @property
    def audio_events(self) -> List[AudioEvent]:
        return list(self._all_audio_events)

    @property
    def transcript_events(self) -> List[Any]:
        return list(self._all_transcript_events)

    def start(self) -> None:
        """Start the session if not cancelled."""
        if not self.recovery.can_restart:
            raise SessionCancelledError("Cannot start a cancelled audio session.")
        self.lifecycle.start()
        self.adapter.open_stream()
        self.recovery.mark_healthy()

    def pause(self) -> None:
        self.lifecycle.pause()

    def resume(self) -> None:
        if not self.recovery.can_restart:
            raise SessionCancelledError("Cannot resume a cancelled audio session.")
        self.lifecycle.resume()
        self.adapter.open_stream()
        self.recovery.mark_healthy()

    def stop(self) -> List[AudioEvent]:
        """Stop capture and flush any pending speech utterance and transcription."""
        flushed = self.emitter.flush(reason="stop")
        self._all_audio_events.extend(flushed)
        if self.transcription_bridge is not None and flushed:
            tx = self.transcription_bridge.handle_events(flushed)
            self._all_transcript_events.extend(tx)
        if self.lifecycle.state in {LifecycleState.RUNNING, LifecycleState.PAUSED}:
            self.lifecycle.stop()
        self.adapter.release()
        return flushed

    def cancel(self) -> List[AudioEvent]:
        """Immediately cancel capture/recovery, release device, and clear buffers."""
        self.recovery.cancel(buffer=self.buffer, on_release=self.adapter.release)
        flushed = self.emitter.flush(reason="cancelled")
        self._all_audio_events.extend(flushed)
        if self.lifecycle.state in {LifecycleState.RUNNING, LifecycleState.PAUSED}:
            self.lifecycle.stop()
        return flushed

    def attempt_recovery(self) -> bool:
        """Run bounded device reconnection if session is not cancelled."""
        return self.recovery.recover(
            reconnect_fn=self.adapter.reconnect,
            buffer=self.buffer,
            on_release=self.adapter.release,
        )

    def step(self) -> Optional[IntegratedStepResult]:
        """Read, validate, classify, buffer, emit events, and hand off to W2."""
        if not self.recovery.can_restart:
            raise SessionCancelledError("Cannot process audio on a cancelled session.")
        if not self.lifecycle.can_accept_chunks():
            raise SessionNotRunningError(
                f"Cannot process chunk while lifecycle is {self.lifecycle.state.value}."
            )

        try:
            self.adapter.validate_capture_allowed()
        except DeviceLostError as exc:
            self.recovery.detect_device_loss(
                error=exc,
                buffer=self.buffer,
                on_release=self.adapter.release,
            )
            raise

        chunk = self.source.read_chunk()
        if chunk is None:
            return None

        accepted_chunk = self.lifecycle.accept_chunk(chunk)
        vad_result = self.vad.process_chunk(accepted_chunk)
        enqueued = self.buffer.push(accepted_chunk)
        emitted_events = self.emitter.process_vad_result(vad_result)
        self._all_audio_events.extend(emitted_events)

        tx_events: List[Any] = []
        if self.transcription_bridge is not None and emitted_events:
            tx_events = self.transcription_bridge.handle_events(emitted_events)
            self._all_transcript_events.extend(tx_events)

        result = IntegratedStepResult(
            chunk=accepted_chunk,
            vad_result=vad_result,
            enqueued=enqueued,
            audio_events=emitted_events,
            transcript_events=tx_events,
        )
        self._step_results.append(result)
        self.recovery.mark_healthy()
        return result

    def finalize(self) -> IntegratedPipelineSummary:
        """Finalize VAD, emitter, and optional transcription bridge."""
        flushed_events = self.emitter.flush(reason="finalize")
        self._all_audio_events.extend(flushed_events)
        if self.transcription_bridge is not None:
            if flushed_events:
                tx = self.transcription_bridge.handle_events(flushed_events)
                self._all_transcript_events.extend(tx)
            else:
                tx = self.transcription_bridge.flush_session()
                self._all_transcript_events.extend(tx)

        segments = self.vad.finalize()
        return IntegratedPipelineSummary(
            session_id=self.session_id,
            lifecycle_state=self.lifecycle.state,
            recovery_status=self.recovery.get_status(),
            total_chunks_processed=len(self._step_results),
            total_audio_events=len(self._all_audio_events),
            buffer_stats=self.buffer.get_stats(),
            speech_segments=segments,
            bridge_stats=(
                self.transcription_bridge.get_stats()
                if self.transcription_bridge is not None
                else None
            ),
        )
