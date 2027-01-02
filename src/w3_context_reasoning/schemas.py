"""
Data contracts and schemas for W3 - Context & Reasoning.

These schemas establish the single canonical interfaces for context consumption,
prompt grounding, and reasoning output within the AcademiaAI AI Voice Co-Pilot system.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional
from .clock import get_current_timestamp


def _require_dict(value: Any, field_name: str) -> Dict[str, Any]:
    """Ensures a deserialized value is a plain dictionary."""
    if not isinstance(value, dict):
        raise TypeError(f"Field '{field_name}' must be a dict, got {type(value).__name__}.")
    return value


def _require_str(value: Any, field_name: str) -> str:
    """Ensures a deserialized value is a string."""
    if not isinstance(value, str):
        raise TypeError(f"Field '{field_name}' must be a str, got {type(value).__name__}.")
    return value


def _require_optional_str(value: Any, field_name: str) -> Optional[str]:
    """Ensures a deserialized value is either a string or None."""
    if value is not None and not isinstance(value, str):
        raise TypeError(f"Field '{field_name}' must be a str or None, got {type(value).__name__}.")
    return value


def _require_bool(value: Any, field_name: str) -> bool:
    """Ensures a deserialized value is strictly a bool (rejects strings like 'false' and ints)."""
    if not isinstance(value, bool):
        raise TypeError(f"Field '{field_name}' must be a bool, got {type(value).__name__}.")
    return value


def _require_finite_float(value: Any, field_name: str) -> float:
    """Ensures a deserialized value is a finite real number (rejects bool, str, NaN, inf)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"Field '{field_name}' must be a float or int (not bool), got {type(value).__name__}.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Field '{field_name}' must be finite, got {value!r}.")
    return result


def _require_list_of_str(value: Any, field_name: str) -> List[str]:
    """Ensures a deserialized value is a list containing only strings."""
    if not isinstance(value, list):
        raise TypeError(f"Field '{field_name}' must be a list of str, got {type(value).__name__}.")
    for idx, elem in enumerate(value):
        if not isinstance(elem, str):
            raise TypeError(
                f"Field '{field_name}[{idx}]' must be a str, got {type(elem).__name__}."
            )
    return list(value)


def _require_list_of_dicts(value: Any, field_name: str) -> List[Dict[str, Any]]:
    """Ensures a deserialized value is a list containing only dictionaries."""
    if not isinstance(value, list):
        raise TypeError(f"Field '{field_name}' must be a list of dict, got {type(value).__name__}.")
    for idx, elem in enumerate(value):
        if not isinstance(elem, dict):
            raise TypeError(
                f"Field '{field_name}[{idx}]' must be a dict, got {type(elem).__name__}."
            )
    return value


@dataclass
class SourceReference:
    """
    Represents an external or retrieved academic reference grounded in the student's materials
    (e.g., lecture slide, textbook section, syllabus, code file, transcript, or reference).

    Attributes:
        source_id (str): Required unique non-empty identifier for the reference. No default.
        title (str): Required non-empty human-readable title of the source. No default.
        snippet (str): Required non-empty excerpt used for grounding. No default.
        uri_or_path (Optional[str]): Optional URI or filesystem/library path. Default: ``None``.
            When provided, must be a non-empty string.
        relevance_score (float): Normalized relevance score (unit: unitless probability-like
            score). Default: ``1.0``. Constraint: finite number in ``[0.0, 1.0]`` (booleans rejected).
        source_type (str): Category of academic source. Default: ``"textbook"``.
            Constraint: one of ``{"textbook", "slide", "code", "syllabus", "transcript", "reference"}``.
    """
    source_id: str
    title: str
    snippet: str
    uri_or_path: Optional[str] = None
    relevance_score: float = 1.0
    source_type: str = "textbook"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> SourceReference:
        _require_dict(data, "SourceReference")
        raw_relevance = data["relevance_score"] if "relevance_score" in data else 1.0
        return cls(
            source_id=_require_str(data.get("source_id", ""), "source_id"),
            title=_require_str(data.get("title", ""), "title"),
            snippet=_require_str(data.get("snippet", ""), "snippet"),
            uri_or_path=_require_optional_str(data.get("uri_or_path"), "uri_or_path"),
            relevance_score=_require_finite_float(raw_relevance, "relevance_score"),
            source_type=_require_str(data.get("source_type", "textbook"), "source_type"),
        )


@dataclass
class ContextItem:
    """
    An individual piece of contextual state, such as conversation history, active task,
    student profile information, or environmental metadata.

    Attributes:
        item_id (str): Required unique non-empty identifier for the context item. No default.
        content (str): Required non-empty textual payload of the context item. No default.
        category (str): Non-empty semantic category label (e.g., ``conversation_history``,
            ``student_profile``, ``active_task``). Default: ``"conversation_history"``.
        timestamp (str): ISO-8601 UTC/timezone-aware timestamp string (unit: wall-clock timestamp).
            Default: current time from :func:`w3_context_reasoning.clock.get_current_timestamp`.
            Constraint: valid timezone-aware ISO-8601 timestamp string.
        metadata (Dict[str, Any]): Arbitrary structured metadata dictionary. Default: ``{}``.
        untrusted (bool): Trust classification flag requiring structural isolation in prompts.
            Default: ``True``. Constraint: strictly boolean (coercion from strings/ints rejected).
    """
    item_id: str
    content: str
    category: str = "conversation_history"
    timestamp: str = field(default_factory=get_current_timestamp)
    metadata: Dict[str, Any] = field(default_factory=dict)
    untrusted: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ContextItem:
        _require_dict(data, "ContextItem")
        if "timestamp" in data and data["timestamp"] is not None:
            timestamp = _require_str(data["timestamp"], "timestamp")
        else:
            timestamp = get_current_timestamp()

        raw_metadata = data["metadata"] if "metadata" in data else {}
        raw_untrusted = data["untrusted"] if "untrusted" in data else True

        return cls(
            item_id=_require_str(data.get("item_id", ""), "item_id"),
            content=_require_str(data.get("content", ""), "content"),
            category=_require_str(data.get("category", "conversation_history"), "category"),
            timestamp=timestamp,
            metadata=copy.deepcopy(_require_dict(raw_metadata, "metadata")),
            untrusted=_require_bool(raw_untrusted, "untrusted"),
        )


@dataclass
class ScreenContext:
    """
    Context derived from the user's screen state.

    SAFETY RULE:
    ``capture_enabled`` MUST default to ``False``. Real screen capture, recordings,
    or personal data collection is prohibited by default. Demonstrations must use
    synthetic fixtures (``synthetic=True``).

    Attributes:
        capture_enabled (bool): Whether screen capture was enabled for this context.
            Default: ``False``. Constraint: strictly boolean; cannot be ``True`` when
            ``synthetic=False`` in mock mode.
        frame_id (Optional[str]): Optional identifier of the captured/synthetic frame.
            Default: ``None``. Constraint: if provided, must be a non-empty string.
        timestamp (Optional[str]): Optional ISO-8601 timezone-aware capture timestamp
            (unit: wall-clock timestamp). Default: ``None``.
        ocr_extracted_text (Optional[str]): Optional OCR text extracted from the frame.
            Default: ``None``.
        active_window_title (Optional[str]): Optional active window title. Default: ``None``.
        synthetic (bool): ``True`` when derived from mock/fixture frames, ``False`` otherwise.
            Default: ``True``. Constraint: strictly boolean.
        metadata (Dict[str, Any]): Arbitrary structured metadata dictionary. Default: ``{}``.
    """
    capture_enabled: bool = False
    frame_id: Optional[str] = None
    timestamp: Optional[str] = None
    ocr_extracted_text: Optional[str] = None
    active_window_title: Optional[str] = None
    synthetic: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ScreenContext:
        _require_dict(data, "ScreenContext")
        raw_capture = data["capture_enabled"] if "capture_enabled" in data else False
        raw_synthetic = data["synthetic"] if "synthetic" in data else True
        raw_metadata = data["metadata"] if "metadata" in data else {}

        return cls(
            capture_enabled=_require_bool(raw_capture, "capture_enabled"),
            frame_id=_require_optional_str(data.get("frame_id"), "frame_id"),
            timestamp=_require_optional_str(data.get("timestamp"), "timestamp"),
            ocr_extracted_text=_require_optional_str(data.get("ocr_extracted_text"), "ocr_extracted_text"),
            active_window_title=_require_optional_str(data.get("active_window_title"), "active_window_title"),
            synthetic=_require_bool(raw_synthetic, "synthetic"),
            metadata=copy.deepcopy(_require_dict(raw_metadata, "metadata")),
        )


@dataclass
class ReasoningRequest:
    """
    The input contract provided to the W3 Context & Reasoning engine
    (e.g., by W2 Orchestration).

    Attributes:
        request_id (str): Required unique non-empty request identifier. No default.
        session_id (str): Required non-empty session identifier. No default.
        user_query (str): Required non-empty user query text (untrusted). No default.
        screen_context (Optional[ScreenContext]): Optional screen state snapshot.
            Default: ``None``.
        context_items (List[ContextItem]): Ordered list of contextual items (untrusted).
            Default: ``[]``.
        source_references (List[SourceReference]): Ordered list of academic source references
            available for grounding. Default: ``[]``.
        prompt_version (str): Non-empty identifier of the versioned prompt template to render.
            Default: ``"v1"``.
        parameters (Dict[str, Any]): Optional runtime parameters (e.g., ``temperature``,
            ``mock_mode``, ``timestamp``). Default: ``{}``.
    """
    request_id: str
    session_id: str
    user_query: str
    screen_context: Optional[ScreenContext] = None
    context_items: List[ContextItem] = field(default_factory=list)
    source_references: List[SourceReference] = field(default_factory=list)
    prompt_version: str = "v1"
    parameters: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "user_query": self.user_query,
            "screen_context": self.screen_context.to_dict() if self.screen_context is not None else None,
            "context_items": [item.to_dict() for item in self.context_items],
            "source_references": [ref.to_dict() for ref in self.source_references],
            "prompt_version": self.prompt_version,
            "parameters": copy.deepcopy(self.parameters),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ReasoningRequest:
        _require_dict(data, "ReasoningRequest")

        if "screen_context" in data and data["screen_context"] is not None:
            screen_obj = ScreenContext.from_dict(
                _require_dict(data["screen_context"], "screen_context")
            )
        else:
            screen_obj = None

        raw_items = data["context_items"] if "context_items" in data else []
        items_data = _require_list_of_dicts(raw_items, "context_items")
        context_items = [ContextItem.from_dict(i) for i in items_data]

        raw_refs = data["source_references"] if "source_references" in data else []
        refs_data = _require_list_of_dicts(raw_refs, "source_references")
        source_refs = [SourceReference.from_dict(r) for r in refs_data]

        raw_params = data["parameters"] if "parameters" in data else {}

        return cls(
            request_id=_require_str(data.get("request_id", ""), "request_id"),
            session_id=_require_str(data.get("session_id", ""), "session_id"),
            user_query=_require_str(data.get("user_query", ""), "user_query"),
            screen_context=screen_obj,
            context_items=context_items,
            source_references=source_refs,
            prompt_version=_require_str(data.get("prompt_version", "v1"), "prompt_version"),
            parameters=copy.deepcopy(_require_dict(raw_params, "parameters")),
        )


@dataclass
class ReasoningResult:
    """
    The output contract produced by the W3 Context & Reasoning engine.

    Attributes:
        result_id (str): Required unique non-empty result identifier. No default.
        request_id (str): Required non-empty identifier of the originating request. No default.
        status (str): Execution outcome status. No default.
            Constraint: one of ``{"success", "clarification_needed", "error", "unsupported"}``.
        response_text (str): Generated response text. No default.
            Constraint: must be non-empty when ``status == "success"``.
        grounded_sources (List[str]): List of cited source IDs (source_reference IDs or
            screen_context ``frame_id``). Default: ``[]``. Constraint: every ID must exist in
            the originating request when validated against ``original_request``.
        confidence_score (float): Normalized confidence score (unit: unitless probability-like
            score). Default: ``1.0``. Constraint: finite number in ``[0.0, 1.0]`` (booleans rejected).
        intent (str): Non-empty classified intent label (e.g., ``explain_concept``,
            ``debug_code``, ``summarize_slide``, ``academic_advising``, ``general_qa``).
            Default: ``"general_qa"``.
        reasoning_steps (List[str]): Ordered trace of deterministic reasoning steps. Default: ``[]``.
        prompt_version (str): Non-empty prompt version used to generate this result.
            Default: ``"v1"``.
        created_at (str): ISO-8601 UTC/timezone-aware creation timestamp (unit: wall-clock
            timestamp). Default: current time from :func:`w3_context_reasoning.clock.get_current_timestamp`.
    """
    result_id: str
    request_id: str
    status: str
    response_text: str
    grounded_sources: List[str] = field(default_factory=list)
    confidence_score: float = 1.0
    intent: str = "general_qa"
    reasoning_steps: List[str] = field(default_factory=list)
    prompt_version: str = "v1"
    created_at: str = field(default_factory=get_current_timestamp)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ReasoningResult:
        _require_dict(data, "ReasoningResult")

        raw_grounded = data["grounded_sources"] if "grounded_sources" in data else []
        raw_steps = data["reasoning_steps"] if "reasoning_steps" in data else []
        raw_confidence = data["confidence_score"] if "confidence_score" in data else 1.0

        if "created_at" in data and data["created_at"] is not None:
            created_at = _require_str(data["created_at"], "created_at")
        else:
            created_at = get_current_timestamp()

        return cls(
            result_id=_require_str(data.get("result_id", ""), "result_id"),
            request_id=_require_str(data.get("request_id", ""), "request_id"),
            status=_require_str(data.get("status", "success"), "status"),
            response_text=_require_str(data.get("response_text", ""), "response_text"),
            grounded_sources=_require_list_of_str(raw_grounded, "grounded_sources"),
            confidence_score=_require_finite_float(raw_confidence, "confidence_score"),
            intent=_require_str(data.get("intent", "general_qa"), "intent"),
            reasoning_steps=_require_list_of_str(raw_steps, "reasoning_steps"),
            prompt_version=_require_str(data.get("prompt_version", "v1"), "prompt_version"),
            created_at=created_at,
        )


@dataclass
class Observation:
    """
    Canonical source-linked observation contract for the W3 trustworthy observation pipeline (Week 3).

    Reuses ``ContextItem``, ``SourceReference``, and optional ``ScreenContext`` directly so
    provenance and schema definitions are never duplicated.

    Attributes:
        observation_id (str): Required unique non-empty observation identifier.
        session_id (str): Required non-empty session identifier.
        timestamp (str): Required timezone-aware ISO-8601 datetime string (unit: wall-clock timestamp).
        context_item (ContextItem): Underlying untrusted contextual payload.
        source_reference (SourceReference): Required provenance reference linking back to the origin.
        screen_context (Optional[ScreenContext]): Optional synthetic screen state snapshot.
        content_fingerprint (Optional[str]): Optional deterministic SHA-256 fingerprint for duplicate detection.
        frame_id (Optional[str]): Optional source frame identifier for frame-level duplicate detection.
        untrusted (bool): Always defaults to ``True``; observations are untrusted evidence only.
        metadata (Dict[str, Any]): Additional provenance/pipeline metadata.
    """
    observation_id: str
    session_id: str
    timestamp: str
    context_item: ContextItem
    source_reference: SourceReference
    screen_context: Optional[ScreenContext] = None
    content_fingerprint: Optional[str] = None
    frame_id: Optional[str] = None
    untrusted: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "session_id": self.session_id,
            "timestamp": self.timestamp,
            "context_item": self.context_item.to_dict(),
            "source_reference": self.source_reference.to_dict(),
            "screen_context": self.screen_context.to_dict() if self.screen_context is not None else None,
            "content_fingerprint": self.content_fingerprint,
            "frame_id": self.frame_id,
            "untrusted": self.untrusted,
            "metadata": copy.deepcopy(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Observation:
        _require_dict(data, "Observation")
        raw_ctx = _require_dict(data.get("context_item"), "context_item")
        raw_src = _require_dict(data.get("source_reference"), "source_reference")

        if "screen_context" in data and data["screen_context"] is not None:
            screen_obj = ScreenContext.from_dict(
                _require_dict(data["screen_context"], "screen_context")
            )
        else:
            screen_obj = None

        raw_untrusted = data["untrusted"] if "untrusted" in data else True
        raw_metadata = data["metadata"] if "metadata" in data else {}

        return cls(
            observation_id=_require_str(data.get("observation_id", ""), "observation_id"),
            session_id=_require_str(data.get("session_id", ""), "session_id"),
            timestamp=_require_str(data.get("timestamp", ""), "timestamp"),
            context_item=ContextItem.from_dict(raw_ctx),
            source_reference=SourceReference.from_dict(raw_src),
            screen_context=screen_obj,
            content_fingerprint=_require_optional_str(data.get("content_fingerprint"), "content_fingerprint"),
            frame_id=_require_optional_str(data.get("frame_id"), "frame_id"),
            untrusted=_require_bool(raw_untrusted, "untrusted"),
            metadata=copy.deepcopy(_require_dict(raw_metadata, "metadata")),
        )


@dataclass
class WorkflowProposal:
    """
    Canonical schema-validated proposal contract handed off from W3 reasoning to a workflow
    module and approval gate (Week 3).

    Reasoning NEVER executes proposed actions automatically. Every proposal must be validated
    and routed through an approval gate before any downstream execution occurs.

    Attributes:
        proposal_id (str): Required unique non-empty proposal identifier.
        request_id (str): Required originating ``ReasoningRequest.request_id``.
        result_id (str): Required originating ``ReasoningResult.result_id``.
        session_id (str): Required non-empty session identifier.
        action_type (str): Required proposal action identifier (must be in ``ALLOWED_PROPOSED_ACTIONS``).
        summary (str): Required concise human-readable description of the proposed action.
        rationale (str): Required evidence-based rationale explaining why the action is proposed.
        grounded_sources (List[str]): Source IDs supporting the proposal. Must be non-empty.
        parameters (Dict[str, Any]): Structured non-executable payload describing the action details.
        requires_approval (bool): Mandatory approval-gate flag. Default: ``True`` (must be ``True``).
        status (str): Proposal lifecycle state. Default: ``"pending_approval"``.
            Constraint: one of ``{"pending_approval", "approved", "rejected", "failed"}``.
        confidence_score (float): Normalized confidence in ``[0.0, 1.0]`` (not bool). Default: ``0.0``.
        created_at (str): Timezone-aware ISO-8601 creation timestamp.
        metadata (Dict[str, Any]): Additional non-sensitive audit metadata.
    """
    proposal_id: str
    request_id: str
    result_id: str
    session_id: str
    action_type: str
    summary: str
    rationale: str
    grounded_sources: List[str] = field(default_factory=list)
    parameters: Dict[str, Any] = field(default_factory=dict)
    requires_approval: bool = True
    status: str = "pending_approval"
    confidence_score: float = 0.0
    created_at: str = field(default_factory=get_current_timestamp)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> WorkflowProposal:
        _require_dict(data, "WorkflowProposal")
        raw_sources = data["grounded_sources"] if "grounded_sources" in data else []
        raw_params = data["parameters"] if "parameters" in data else {}
        raw_meta = data["metadata"] if "metadata" in data else {}
        raw_requires = data["requires_approval"] if "requires_approval" in data else True
        raw_conf = data["confidence_score"] if "confidence_score" in data else 0.0

        if "created_at" in data and data["created_at"] is not None:
            created_at = _require_str(data["created_at"], "created_at")
        else:
            created_at = get_current_timestamp()

        return cls(
            proposal_id=_require_str(data.get("proposal_id", ""), "proposal_id"),
            request_id=_require_str(data.get("request_id", ""), "request_id"),
            result_id=_require_str(data.get("result_id", ""), "result_id"),
            session_id=_require_str(data.get("session_id", ""), "session_id"),
            action_type=_require_str(data.get("action_type", ""), "action_type"),
            summary=_require_str(data.get("summary", ""), "summary"),
            rationale=_require_str(data.get("rationale", ""), "rationale"),
            grounded_sources=_require_list_of_str(raw_sources, "grounded_sources"),
            parameters=copy.deepcopy(_require_dict(raw_params, "parameters")),
            requires_approval=_require_bool(raw_requires, "requires_approval"),
            status=_require_str(data.get("status", "pending_approval"), "status"),
            confidence_score=_require_finite_float(raw_conf, "confidence_score"),
            created_at=created_at,
            metadata=copy.deepcopy(_require_dict(raw_meta, "metadata")),
        )
