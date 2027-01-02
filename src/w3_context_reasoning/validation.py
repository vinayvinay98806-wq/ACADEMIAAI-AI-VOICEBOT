"""
Validation layer for W3 Context & Reasoning requests and results.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Optional, Set, Type
from .schemas import ReasoningRequest, ReasoningResult, SourceReference, ContextItem, ScreenContext


class ValidationError(Exception):
    """Base class for all W3 validation errors."""
    pass


class InvalidRequestError(ValidationError):
    """Raised when an incoming ReasoningRequest fails schema validation."""
    pass


class InvalidResultError(ValidationError):
    """Raised when an outgoing ReasoningResult fails schema validation."""
    pass


class GroundingError(ValidationError):
    """Raised when reasoning output references sources not present in the request."""
    pass


ALLOWED_STATUSES = {"success", "clarification_needed", "error", "unsupported"}
ALLOWED_SOURCE_TYPES = {"textbook", "slide", "code", "syllabus", "transcript", "reference"}


def _validate_non_empty_str(value: Any, field_name: str, exc_cls: Type[ValidationError]) -> None:
    """Validates that a value is a str and not empty or whitespace-only."""
    if not isinstance(value, str):
        raise exc_cls(f"Field '{field_name}' must be a non-empty string, got {type(value).__name__}.")
    if not value.strip():
        raise exc_cls(f"Field '{field_name}' must not be empty.")


def _validate_optional_str(
    value: Any,
    field_name: str,
    exc_cls: Type[ValidationError],
    allow_empty: bool = True,
) -> None:
    """Validates that a value is None or a str (optionally non-empty)."""
    if value is None:
        return
    if not isinstance(value, str):
        raise exc_cls(f"Field '{field_name}' must be a string or None, got {type(value).__name__}.")
    if not allow_empty and not value.strip():
        raise exc_cls(f"Field '{field_name}' must not be empty or whitespace-only when provided.")


def _validate_bool(value: Any, field_name: str, exc_cls: Type[ValidationError]) -> None:
    """Validates that a value is strictly a boolean."""
    if not isinstance(value, bool):
        raise exc_cls(f"Field '{field_name}' must be a bool, got {type(value).__name__}.")


def _validate_dict(value: Any, field_name: str, exc_cls: Type[ValidationError]) -> None:
    """Validates that a value is a dictionary."""
    if not isinstance(value, dict):
        raise exc_cls(f"Field '{field_name}' must be a dict, got {type(value).__name__}.")


def _validate_unit_score(value: Any, field_name: str, exc_cls: Type[ValidationError]) -> None:
    """Validates that a value is a finite real number (not bool) in [0.0, 1.0]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise exc_cls(
            f"Field '{field_name}' must be a numeric value (not bool), got {type(value).__name__}."
        )
    if not math.isfinite(value):
        raise exc_cls(f"Field '{field_name}' ({value!r}) must be a finite number.")
    if not (0.0 <= value <= 1.0):
        raise exc_cls(f"Field '{field_name}' ({value}) must be between 0.0 and 1.0.")


def _validate_iso_timestamp(value: Any, field_name: str, exc_cls: Type[ValidationError]) -> None:
    """Validates that a value is a timezone-aware ISO-8601 datetime string."""
    if not isinstance(value, str) or not value.strip():
        raise exc_cls(f"Field '{field_name}' must be a non-empty ISO-8601 timestamp string.")
    if "T" not in value and "t" not in value and " " not in value:
        raise exc_cls(
            f"Field '{field_name}' ('{value}') must be a full ISO-8601 datetime with timezone."
        )
    clean_ts = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        dt = datetime.fromisoformat(clean_ts)
    except ValueError as exc:
        raise exc_cls(
            f"Field '{field_name}' ('{value}') is not a valid ISO-8601 timestamp: {exc}."
        ) from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise exc_cls(
            f"Field '{field_name}' ('{value}') must include timezone information (e.g., 'Z' or '+00:00')."
        )


def validate_source_reference(ref: SourceReference, index: int) -> None:
    """Validates an individual SourceReference."""
    prefix = f"source_references[{index}]"
    if not isinstance(ref, SourceReference):
        raise InvalidRequestError(f"{prefix} must be a SourceReference instance.")
    _validate_non_empty_str(ref.source_id, f"{prefix}.source_id", InvalidRequestError)
    _validate_non_empty_str(ref.title, f"{prefix}.title", InvalidRequestError)
    _validate_non_empty_str(ref.snippet, f"{prefix}.snippet", InvalidRequestError)
    _validate_optional_str(ref.uri_or_path, f"{prefix}.uri_or_path", InvalidRequestError, allow_empty=False)
    _validate_unit_score(ref.relevance_score, f"{prefix}.relevance_score", InvalidRequestError)
    if not isinstance(ref.source_type, str) or ref.source_type not in ALLOWED_SOURCE_TYPES:
        raise InvalidRequestError(
            f"{prefix}.source_type must be one of {sorted(ALLOWED_SOURCE_TYPES)}, got {ref.source_type!r}."
        )


def validate_context_item(item: ContextItem, index: int) -> None:
    """Validates an individual ContextItem."""
    prefix = f"context_items[{index}]"
    if not isinstance(item, ContextItem):
        raise InvalidRequestError(f"{prefix} must be a ContextItem instance.")
    _validate_non_empty_str(item.item_id, f"{prefix}.item_id", InvalidRequestError)
    _validate_non_empty_str(item.content, f"{prefix}.content", InvalidRequestError)
    _validate_non_empty_str(item.category, f"{prefix}.category", InvalidRequestError)
    _validate_iso_timestamp(item.timestamp, f"{prefix}.timestamp", InvalidRequestError)
    _validate_dict(item.metadata, f"{prefix}.metadata", InvalidRequestError)
    _validate_bool(item.untrusted, f"{prefix}.untrusted", InvalidRequestError)


def validate_screen_context(screen: ScreenContext) -> None:
    """Validates ScreenContext and enforces safe capture defaults."""
    if not isinstance(screen, ScreenContext):
        raise InvalidRequestError("screen_context must be a ScreenContext instance.")
    _validate_bool(screen.capture_enabled, "screen_context.capture_enabled", InvalidRequestError)
    _validate_bool(screen.synthetic, "screen_context.synthetic", InvalidRequestError)
    _validate_optional_str(screen.frame_id, "screen_context.frame_id", InvalidRequestError, allow_empty=False)
    if screen.timestamp is not None:
        _validate_iso_timestamp(screen.timestamp, "screen_context.timestamp", InvalidRequestError)
    _validate_optional_str(screen.ocr_extracted_text, "screen_context.ocr_extracted_text", InvalidRequestError)
    _validate_optional_str(screen.active_window_title, "screen_context.active_window_title", InvalidRequestError)
    _validate_dict(screen.metadata, "screen_context.metadata", InvalidRequestError)

    # Safe demonstration requirement: Real screen capture is prohibited in mock mode
    if screen.capture_enabled and not screen.synthetic:
        raise InvalidRequestError(
            "Live screen capture is not permitted in mock mode. Use synthetic frames (synthetic=True) only."
        )


def validate_request(request: ReasoningRequest) -> None:
    """
    Validates an incoming ReasoningRequest against W3 contracts.

    Raises:
        InvalidRequestError: If any required field is missing or invalid.
    """
    if not isinstance(request, ReasoningRequest):
        raise InvalidRequestError("Request must be an instance of ReasoningRequest.")

    _validate_non_empty_str(request.request_id, "request_id", InvalidRequestError)
    _validate_non_empty_str(request.session_id, "session_id", InvalidRequestError)
    _validate_non_empty_str(request.user_query, "user_query", InvalidRequestError)
    _validate_non_empty_str(request.prompt_version, "prompt_version", InvalidRequestError)
    _validate_dict(request.parameters, "parameters", InvalidRequestError)

    if request.screen_context is not None:
        validate_screen_context(request.screen_context)

    if not isinstance(request.context_items, list):
        raise InvalidRequestError(
            f"Field 'context_items' must be a list, got {type(request.context_items).__name__}."
        )
    for idx, item in enumerate(request.context_items):
        validate_context_item(item, idx)

    if not isinstance(request.source_references, list):
        raise InvalidRequestError(
            f"Field 'source_references' must be a list, got {type(request.source_references).__name__}."
        )
    for idx, ref in enumerate(request.source_references):
        validate_source_reference(ref, idx)


def validate_result(result: ReasoningResult, original_request: Optional[ReasoningRequest] = None) -> None:
    """
    Validates an outgoing ReasoningResult against W3 contracts.

    Raises:
        InvalidRequestError: If original_request is provided and is not a ReasoningRequest.
        InvalidResultError: If any required result field is missing or invalid.
        GroundingError: If grounded_sources refers to sources absent from original_request.
    """
    if not isinstance(result, ReasoningResult):
        raise InvalidResultError("Result must be an instance of ReasoningResult.")

    _validate_non_empty_str(result.result_id, "result_id", InvalidResultError)
    _validate_non_empty_str(result.request_id, "request_id", InvalidResultError)

    if not isinstance(result.status, str) or result.status not in ALLOWED_STATUSES:
        raise InvalidResultError(
            f"Field 'status' must be one of {sorted(ALLOWED_STATUSES)}, got {result.status!r}."
        )

    if not isinstance(result.response_text, str):
        raise InvalidResultError(
            f"Field 'response_text' must be a string, got {type(result.response_text).__name__}."
        )

    if result.status == "success" and not result.response_text.strip():
        raise InvalidResultError("Field 'response_text' cannot be empty when status is 'success'.")

    if not isinstance(result.grounded_sources, list):
        raise InvalidResultError(
            f"Field 'grounded_sources' must be a list of strings, got {type(result.grounded_sources).__name__}."
        )
    for idx, source_id in enumerate(result.grounded_sources):
        _validate_non_empty_str(source_id, f"grounded_sources[{idx}]", InvalidResultError)

    _validate_unit_score(result.confidence_score, "confidence_score", InvalidResultError)
    _validate_non_empty_str(result.intent, "intent", InvalidResultError)

    if not isinstance(result.reasoning_steps, list):
        raise InvalidResultError(
            f"Field 'reasoning_steps' must be a list of strings, got {type(result.reasoning_steps).__name__}."
        )
    for idx, step in enumerate(result.reasoning_steps):
        if not isinstance(step, str):
            raise InvalidResultError(
                f"Field 'reasoning_steps[{idx}]' must be a string, got {type(step).__name__}."
            )

    _validate_non_empty_str(result.prompt_version, "prompt_version", InvalidResultError)
    _validate_iso_timestamp(result.created_at, "created_at", InvalidResultError)

    # If original request is provided, verify request_id linkage, prompt version, and grounding authenticity
    if original_request is not None:
        if not isinstance(original_request, ReasoningRequest):
            raise InvalidRequestError(
                f"original_request must be a ReasoningRequest instance, got {type(original_request).__name__}."
            )

        if result.request_id != original_request.request_id:
            raise InvalidResultError(
                f"Result request_id '{result.request_id}' does not match original request_id '{original_request.request_id}'."
            )

        if result.prompt_version != original_request.prompt_version:
            raise InvalidResultError(
                f"Result prompt_version '{result.prompt_version}' does not match "
                f"original request prompt_version '{original_request.prompt_version}'."
            )

        valid_source_ids: Set[str] = {ref.source_id for ref in original_request.source_references}
        # Screen context frame_id can also be a valid grounded source if present
        if original_request.screen_context and original_request.screen_context.frame_id:
            valid_source_ids.add(original_request.screen_context.frame_id)

        for source_id in result.grounded_sources:
            if source_id not in valid_source_ids:
                raise GroundingError(
                    f"Grounded source '{source_id}' is not in the request's supplied source references: {sorted(valid_source_ids)}."
                )
