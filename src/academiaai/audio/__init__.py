"""Worker 1 (W1) - Audio Input & Voice Activity Detection Module.

Scope:
- Week 1: Core audio schemas (AudioChunk, AudioFormat, AudioError hierarchy),
  deterministic chunking, and fake microphone source.
- Week 2: Audio device adapters, lifecycle controller, Voice Activity Detection (VAD),
  bounded audio buffer, and stream pipeline integration.
- Week 3: Normalized audio events (D15-D16), device-loss recovery & cancellation
  (D17-D18), W2 transcription bridge (D19-D20), and integrated pipeline.
- Week 4: UI capture-state indicator, synthetic latency/memory profiling (D22-D24),
  privacy verification, stress testing, and release readiness (D25-D30).
"""

# Week 1 Exports
from .schemas import (
    AudioChunk,
    AudioFormat,
    AudioError,
    AudioFormatError,
    AudioChunkError,
    EmptyChunkError,
    CorruptChunkError,
)
from .sources import (
    DeterministicChunker,
    FakeMicrophoneSource,
    SignalType,
)

# Week 2 Exports
from .devices import (
    AudioDevice,
    AudioDeviceAdapter,
    MockAudioDeviceAdapter,
    PermissionState,
    DeviceError,
    DeviceNotFoundError,
    DevicePermissionError,
    DeviceNotSelectedError,
)
from .lifecycle import (
    AudioLifecycleController,
    LifecycleState,
    AudioLifecycleError,
    InvalidStateTransitionError,
    SessionNotRunningError,
)
from .vad import (
    VADInterface,
    ThresholdVAD,
    VADResult,
    SpeechSegment,
    VADError,
    VADConfigurationError,
    calculate_chunk_rms,
)
from .buffer import (
    BoundedAudioBuffer,
    BackpressurePolicy,
    BufferStats,
    AudioBufferError,
    BufferCapacityError,
)
from .pipeline import (
    AudioPipeline,
    PipelineStepResult,
    PipelineSummary,
)

# Week 3 Exports
from .events import (
    AudioEvent,
    AudioEventError,
    AudioEventEmitter,
    AudioEventType,
    AudioDataEvent,
    SpeechStartEvent,
    SpeechEndEvent,
)
from .recovery import (
    DeviceLostError,
    DeviceRecoveryExhaustedError,
    DeviceRecoveryManager,
    MockRecoverableDeviceAdapter,
    RecoveryAttempt,
    RecoveryConfig,
    RecoveryState,
    RecoveryStatus,
    SessionCancelledError,
)
from .transcription_bridge import (
    BridgeErrorRecord,
    BridgeStats,
    SequenceGapRecord,
    TranscriptionBridgeError,
    W2TranscriptionAdapterProtocol,
    W2TranscriptionBridge,
)
from .week3_pipeline import (
    IntegratedAudioPipeline,
    IntegratedPipelineSummary,
    IntegratedStepResult,
)

# Week 4 Exports
from .capture_state import (
    CaptureState,
    CaptureStateMonitor,
    derive_capture_state,
)
from .profiling import (
    LatencyStats,
    MemoryStats,
    ProfileReport,
    run_profile,
)

__all__ = [
    # Week 1
    "AudioChunk",
    "AudioFormat",
    "AudioError",
    "AudioFormatError",
    "AudioChunkError",
    "EmptyChunkError",
    "CorruptChunkError",
    "DeterministicChunker",
    "FakeMicrophoneSource",
    "SignalType",
    # Week 2 - Devices
    "AudioDevice",
    "AudioDeviceAdapter",
    "MockAudioDeviceAdapter",
    "PermissionState",
    "DeviceError",
    "DeviceNotFoundError",
    "DevicePermissionError",
    "DeviceNotSelectedError",
    # Week 2 - Lifecycle
    "AudioLifecycleController",
    "LifecycleState",
    "AudioLifecycleError",
    "InvalidStateTransitionError",
    "SessionNotRunningError",
    # Week 2 - VAD
    "VADInterface",
    "ThresholdVAD",
    "VADResult",
    "SpeechSegment",
    "VADError",
    "VADConfigurationError",
    "calculate_chunk_rms",
    # Week 2 - Buffer
    "BoundedAudioBuffer",
    "BackpressurePolicy",
    "BufferStats",
    "AudioBufferError",
    "BufferCapacityError",
    # Week 2 - Pipeline
    "AudioPipeline",
    "PipelineStepResult",
    "PipelineSummary",
    # Week 3 - Events (D15-D16)
    "AudioEvent",
    "AudioEventError",
    "AudioEventEmitter",
    "AudioEventType",
    "AudioDataEvent",
    "SpeechStartEvent",
    "SpeechEndEvent",
    # Week 3 - Recovery (D17-D18)
    "DeviceLostError",
    "DeviceRecoveryExhaustedError",
    "DeviceRecoveryManager",
    "MockRecoverableDeviceAdapter",
    "RecoveryAttempt",
    "RecoveryConfig",
    "RecoveryState",
    "RecoveryStatus",
    "SessionCancelledError",
    # Week 3 - Transcription Bridge (D19-D20)
    "BridgeErrorRecord",
    "BridgeStats",
    "SequenceGapRecord",
    "TranscriptionBridgeError",
    "W2TranscriptionAdapterProtocol",
    "W2TranscriptionBridge",
    # Week 3 - Integrated Pipeline
    "IntegratedAudioPipeline",
    "IntegratedPipelineSummary",
    "IntegratedStepResult",
    # Week 4 - Capture State & Profiling
    "CaptureState",
    "CaptureStateMonitor",
    "derive_capture_state",
    "LatencyStats",
    "MemoryStats",
    "ProfileReport",
    "run_profile",
]
