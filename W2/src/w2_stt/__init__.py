"""AcademiaAI AI Voice Co-Pilot - Workstream W2: Speech-to-Text (STT).

Week 1 Module:
- Schemas: TranscriptSegment, TranscriptEvent, TranscriptErrorInfo, TranscriptEventType
- Adapter: BaseTranscriptionAdapter
- Fake Transcriber: DeterministicFakeTranscriber
- Accumulator: OrderedTranscriptAccumulator

Week 2 Module Additions:
- Orchestration: STTOrchestrator, OrchestratorConfig
- Preprocessing: AudioPreprocessor, AudioPreprocessingConfig
- Reliability: RetryConfig, execute_with_retry
- Exceptions: STTError, STTConfigurationError, STTInputError, STTPreprocessingError,
  STTProviderError, STTTransientError, STTTimeoutError, STTPermanentError,
  STTQuotaExceededError, normalize_provider_error, to_transcript_error_info,
  to_sanitized_transcript_error_info

Week 3 Module Additions:
- Session Transcription: ConfidencePolicy, SessionAwareTranscriptionManager,
  SessionTranscriptEvent, TranscriptUpdateType
- Cancellation & Fallback: STTCancelledError, CancellationToken,
  FallbackTranscriptionAdapter
- Audio Event Pipeline: AudioInputEvent, AudioEventTranscriptionPipeline,
  normalize_audio_event
- Event Sinks: TranscriptEventSink, InMemoryTranscriptEventSink, W5SessionEventSink
- Reasoning Adapter: W3ReasoningAdapter

Week 4 Module Additions:
- Redacted Logging: LOGGER_NAME, RedactingFilter, get_stt_logger, log_stt_event,
  redact_text, safe_session_ref, sanitize_log_fields
"""

from w2_stt.schemas import (
    TranscriptSegment,
    TranscriptEvent,
    TranscriptEventType,
    TranscriptErrorInfo,
)
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.fake_transcriber import DeterministicFakeTranscriber
from w2_stt.accumulator import OrderedTranscriptAccumulator
from w2_stt.preprocessing import (
    AudioPreprocessor,
    AudioPreprocessingConfig,
)
from w2_stt.reliability import (
    RetryConfig,
    execute_with_retry,
)
from w2_stt.exceptions import (
    STTError,
    STTConfigurationError,
    STTInputError,
    STTPreprocessingError,
    STTProviderError,
    STTTransientError,
    STTTimeoutError,
    STTPermanentError,
    STTQuotaExceededError,
    normalize_provider_error,
    to_transcript_error_info,
    to_sanitized_transcript_error_info,
)
from w2_stt.orchestrator import (
    STTOrchestrator,
    OrchestratorConfig,
)
from w2_stt.session_transcription import (
    ConfidencePolicy,
    SessionAwareTranscriptionManager,
    SessionTranscriptEvent,
    TranscriptUpdateType,
)
from w2_stt.fallback import FallbackTranscriptionAdapter
from w2_stt.reliability import CancellationToken
from w2_stt.audio_events import (
    AudioEventTranscriptionPipeline,
    AudioInputEvent,
    normalize_audio_event,
)
from w2_stt.event_sink import (
    InMemoryTranscriptEventSink,
    TranscriptEventSink,
    W5SessionEventSink,
)
from w2_stt.w3_adapter import W3ReasoningAdapter
from w2_stt.exceptions import STTCancelledError
from w2_stt.logging_utils import (
    LOGGER_NAME,
    RedactingFilter,
    get_stt_logger,
    log_stt_event,
    redact_text,
    safe_session_ref,
    sanitize_log_fields,
)

__all__ = [
    # Schemas
    "TranscriptSegment",
    "TranscriptEvent",
    "TranscriptEventType",
    "TranscriptErrorInfo",
    # Adapter
    "BaseTranscriptionAdapter",
    # Mock Provider
    "DeterministicFakeTranscriber",
    # Accumulator
    "OrderedTranscriptAccumulator",
    # Preprocessing
    "AudioPreprocessor",
    "AudioPreprocessingConfig",
    # Reliability
    "RetryConfig",
    "execute_with_retry",
    # Exceptions
    "STTError",
    "STTConfigurationError",
    "STTInputError",
    "STTPreprocessingError",
    "STTProviderError",
    "STTTransientError",
    "STTTimeoutError",
    "STTPermanentError",
    "STTQuotaExceededError",
    "normalize_provider_error",
    "to_transcript_error_info",
    "to_sanitized_transcript_error_info",
    # Orchestrator
    "STTOrchestrator",
    "OrchestratorConfig",
    # Week 3 session-aware transcription
    "ConfidencePolicy",
    "SessionAwareTranscriptionManager",
    "SessionTranscriptEvent",
    "TranscriptUpdateType",
    "STTCancelledError",
    "CancellationToken",
    "FallbackTranscriptionAdapter",
    "AudioInputEvent",
    "AudioEventTranscriptionPipeline",
    "normalize_audio_event",
    "TranscriptEventSink",
    "InMemoryTranscriptEventSink",
    "W5SessionEventSink",
    "W3ReasoningAdapter",
    # Week 4 redacted logging
    "LOGGER_NAME",
    "RedactingFilter",
    "get_stt_logger",
    "log_stt_event",
    "redact_text",
    "safe_session_ref",
    "sanitize_log_fields",
]
