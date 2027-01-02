"""
AcademiaAI AI Voice Co-Pilot - Worker 3 (W3): Context & Reasoning
Week 1 & Week 2 Implementation.

This module provides data models, deterministic mock reasoning, versioned prompt
management, validation, synthetic demonstration fixtures, opt-in capture adapter,
OCR/Vision extraction, bounded context builder, LLM client adapter, and end-to-end pipeline.
"""

from .schemas import (
    ScreenContext,
    ContextItem,
    SourceReference,
    ReasoningRequest,
    ReasoningResult,
    Observation,
    WorkflowProposal,
)
from .validation import (
    ValidationError,
    InvalidRequestError,
    InvalidResultError,
    GroundingError,
    InvalidObservationError,
    InvalidProposalError,
    ALLOWED_PROPOSAL_STATUSES,
    ALLOWED_PROPOSED_ACTIONS,
    validate_request,
    validate_result,
    validate_observation,
    validate_workflow_proposal,
)
from .engine import DeterministicMockReasoningEngine
from .prompts.manager import PromptManager, RenderedPrompt
from .fixtures import (
    create_synthetic_screen_context,
    create_sample_context_items,
    create_sample_source_references,
    create_sample_reasoning_request,
    SYNTHETIC_SCREENS,
)
from .capture import (
    CaptureAdapter,
    SyntheticCaptureAdapter,
    CaptureConfig,
    CapturedFrame,
    CaptureValidator,
    CaptureError,
    CaptureConsentError,
    CaptureValidationError,
    SamplingRateExceededError,
)
from .vision import (
    OCRVisionAdapter,
    MockOCRVisionAdapter,
    OCRResult,
    VisionError,
    InvalidFrameError,
    ExtractionError,
)
from .context_builder import (
    ContextBuilder,
    ContextBuilderConfig,
    BuiltContext,
    tokenize_text,
)
from .llm_adapter import (
    LLMClientAdapter,
    MockLLMClient,
    LLMConfig,
    LLMRequest,
    LLMResponse,
    LLMClientError,
    LLMTimeoutError,
    LLMMalformedResponseError,
    LLMValidationError,
    MaxRetriesExceededError,
)
from .pipeline import ContextReasoningPipeline
from .observations import (
    ObservationPipelineConfig,
    ObservationIngestResult,
    TrustworthyObservationPipeline,
    compute_content_fingerprint,
)
from .security import (
    SecurityValidationError,
    detect_prompt_injection,
    extract_safe_evidence_text,
    redact_sensitive_text,
    redact_sensitive_value,
    validate_output_safety,
)
from .latency import (
    StageTiming,
    PipelineLatencyReport,
    LatencyRecorder,
    summarize_latencies,
)
from .workflow import (
    WorkflowHandoffError,
    WorkflowHandoffResult,
    WorkflowHandoffAdapter,
    MockWorkflowHandoffAdapter,
    build_workflow_proposal,
)
from .clock import (
    TimeProvider,
    get_current_time,
    get_current_timestamp,
    freeze_time,
    unfreeze_time,
    is_time_frozen,
    frozen_time_context,
    DEFAULT_FIXTURE_TIMESTAMP,
)

__all__ = [
    # Schemas
    "ScreenContext",
    "ContextItem",
    "SourceReference",
    "ReasoningRequest",
    "ReasoningResult",
    "Observation",
    "WorkflowProposal",
    # Validation
    "ValidationError",
    "InvalidRequestError",
    "InvalidResultError",
    "GroundingError",
    "InvalidObservationError",
    "InvalidProposalError",
    "ALLOWED_PROPOSAL_STATUSES",
    "ALLOWED_PROPOSED_ACTIONS",
    "validate_request",
    "validate_result",
    "validate_observation",
    "validate_workflow_proposal",
    # Engine & Prompts
    "DeterministicMockReasoningEngine",
    "PromptManager",
    "RenderedPrompt",
    # Fixtures
    "create_synthetic_screen_context",
    "create_sample_context_items",
    "create_sample_source_references",
    "create_sample_reasoning_request",
    "SYNTHETIC_SCREENS",
    # Capture (Week 2)
    "CaptureAdapter",
    "SyntheticCaptureAdapter",
    "CaptureConfig",
    "CapturedFrame",
    "CaptureValidator",
    "CaptureError",
    "CaptureConsentError",
    "CaptureValidationError",
    "SamplingRateExceededError",
    # Vision (Week 2)
    "OCRVisionAdapter",
    "MockOCRVisionAdapter",
    "OCRResult",
    "VisionError",
    "InvalidFrameError",
    "ExtractionError",
    # Context Builder (Week 2)
    "ContextBuilder",
    "ContextBuilderConfig",
    "BuiltContext",
    "tokenize_text",
    # LLM Adapter (Week 2)
    "LLMClientAdapter",
    "MockLLMClient",
    "LLMConfig",
    "LLMRequest",
    "LLMResponse",
    "LLMClientError",
    "LLMTimeoutError",
    "LLMMalformedResponseError",
    "LLMValidationError",
    "MaxRetriesExceededError",
    # Pipeline (Week 2)
    "ContextReasoningPipeline",
    # Week 3: Observations, Security & Workflow Handoff
    "ObservationPipelineConfig",
    "ObservationIngestResult",
    "TrustworthyObservationPipeline",
    "compute_content_fingerprint",
    "SecurityValidationError",
    "detect_prompt_injection",
    "extract_safe_evidence_text",
    "redact_sensitive_text",
    "redact_sensitive_value",
    "validate_output_safety",
    "StageTiming",
    "PipelineLatencyReport",
    "LatencyRecorder",
    "summarize_latencies",
    "WorkflowHandoffError",
    "WorkflowHandoffResult",
    "WorkflowHandoffAdapter",
    "MockWorkflowHandoffAdapter",
    "build_workflow_proposal",
    # Clock & Determinism
    "TimeProvider",
    "get_current_time",
    "get_current_timestamp",
    "freeze_time",
    "unfreeze_time",
    "is_time_frozen",
    "frozen_time_context",
    "DEFAULT_FIXTURE_TIMESTAMP",
]
