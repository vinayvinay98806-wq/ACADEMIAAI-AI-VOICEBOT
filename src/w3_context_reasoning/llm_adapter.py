"""
LLM Client Adapter for W3 Context & Reasoning.

Provides a modular LLM adapter interface supporting timeout handling, configurable retries,
JSON payload parsing, and strict schema & grounding validation.
Defaults to 100% offline MockLLMClient requiring zero API keys or external network calls.
"""

from __future__ import annotations

import json
import math
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar
from .schemas import ReasoningRequest, ReasoningResult, SourceReference, ScreenContext, ContextItem
from .validation import validate_result, InvalidResultError, GroundingError
from .prompts.manager import RenderedPrompt
from .clock import get_current_timestamp, is_time_frozen
from .context_builder import tokenize_text
from .security import (
    SecurityValidationError,
    extract_safe_evidence_text,
    redact_sensitive_text,
    validate_output_safety,
)

_T = TypeVar("_T")


def _validate_positive_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0.0:
        raise ValueError(
            f"Field '{field_name}' must be a finite positive number (not bool), got {value!r}."
        )
    return float(value)


def _validate_non_negative_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0.0:
        raise ValueError(
            f"Field '{field_name}' must be a finite non-negative number (not bool), got {value!r}."
        )
    return float(value)


def _validate_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(
            f"Field '{field_name}' must be a non-negative int (not bool), got {value!r}."
        )
    return value


def _run_with_timeout(func: Callable[[], _T], timeout_seconds: float) -> _T:
    """
    Executes func in a daemon thread and enforces a real wall-clock timeout deadline.
    Cross-platform (Windows/Linux/macOS); never blocks on a hung worker thread.
    """
    result_box: List[_T] = []
    error_box: List[BaseException] = []
    done = threading.Event()

    def _target() -> None:
        try:
            result_box.append(func())
        except BaseException as exc:
            error_box.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()

    if not done.wait(timeout=timeout_seconds):
        raise LLMTimeoutError(
            f"LLM execution exceeded timeout deadline of {timeout_seconds:.3f}s."
        )

    if error_box:
        raise error_box[0]
    return result_box[0]


class LLMClientError(Exception):
    """Base exception for all LLM client errors."""
    pass


class LLMTimeoutError(LLMClientError):
    """Raised when an LLM inference request exceeds the configured timeout."""
    pass


class LLMMalformedResponseError(LLMClientError):
    """Raised when an LLM returns unparseable or non-JSON content."""
    pass


class LLMValidationError(LLMClientError):
    """Raised when an LLM structured response fails schema or grounding validation."""
    pass


class MaxRetriesExceededError(LLMClientError):
    """Raised when request attempts exhaust the configured retry budget."""
    pass


@dataclass
class LLMConfig:
    """
    Configuration governing LLM adapter execution and reliability policies.
    """
    model_name: str = "mock-academic-llm-v1"
    timeout_seconds: float = 2.0
    max_retries: int = 2
    retry_backoff_seconds: float = 0.02
    temperature: float = 0.0
    mock_mode: bool = True

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validates LLM configuration types and bounds."""
        if not isinstance(self.model_name, str) or not self.model_name.strip():
            raise ValueError(f"LLMConfig 'model_name' must be a non-empty string, got {self.model_name!r}.")
        _validate_positive_float(self.timeout_seconds, "timeout_seconds")
        _validate_non_negative_int(self.max_retries, "max_retries")
        _validate_non_negative_float(self.retry_backoff_seconds, "retry_backoff_seconds")
        temp = _validate_non_negative_float(self.temperature, "temperature")
        if temp > 2.0:
            raise ValueError(f"LLMConfig 'temperature' ({temp}) must be between 0.0 and 2.0.")
        if not isinstance(self.mock_mode, bool):
            raise ValueError(
                f"LLMConfig 'mock_mode' must be a bool, got {type(self.mock_mode).__name__}."
            )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> LLMConfig:
        if not isinstance(data, dict):
            raise TypeError(f"LLMConfig data must be a dict, got {type(data).__name__}.")

        model_name = data["model_name"] if "model_name" in data else "mock-academic-llm-v1"
        timeout_seconds = _validate_positive_float(
            data["timeout_seconds"] if "timeout_seconds" in data else 2.0,
            "timeout_seconds",
        )
        max_retries = _validate_non_negative_int(
            data["max_retries"] if "max_retries" in data else 2,
            "max_retries",
        )
        retry_backoff_seconds = _validate_non_negative_float(
            data["retry_backoff_seconds"] if "retry_backoff_seconds" in data else 0.02,
            "retry_backoff_seconds",
        )
        temperature = _validate_non_negative_float(
            data["temperature"] if "temperature" in data else 0.0,
            "temperature",
        )
        mock_mode = data["mock_mode"] if "mock_mode" in data else True
        if not isinstance(mock_mode, bool):
            raise ValueError(f"LLMConfig 'mock_mode' must be a bool, got {type(mock_mode).__name__}.")

        return cls(
            model_name=model_name,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff_seconds,
            temperature=temperature,
            mock_mode=mock_mode,
        )


@dataclass
class LLMRequest:
    """
    Standard request payload dispatched to an LLM client.
    """
    request_id: str
    session_id: str
    rendered_prompt: str
    prompt_version: str = "v1"
    user_query: str = ""
    source_references: List[SourceReference] = field(default_factory=list)
    screen_context: Optional[ScreenContext] = None
    context_items: List[ContextItem] = field(default_factory=list)
    parameters: Dict[str, Any] = field(default_factory=dict)
    timeout_seconds: Optional[float] = None

    def __post_init__(self) -> None:
        if self.timeout_seconds is not None:
            _validate_positive_float(self.timeout_seconds, "timeout_seconds")

    @classmethod
    def from_reasoning_request(
        cls, request: ReasoningRequest, rendered: RenderedPrompt, timeout: Optional[float] = None
    ) -> LLMRequest:
        return cls(
            request_id=request.request_id,
            session_id=request.session_id,
            rendered_prompt=rendered.full_prompt,
            prompt_version=rendered.version,
            user_query=request.user_query,
            source_references=request.source_references,
            screen_context=request.screen_context,
            context_items=request.context_items,
            parameters=request.parameters,
            timeout_seconds=timeout,
        )


@dataclass
class LLMResponse:
    """
    Standard response payload received from an LLM client.
    """
    raw_text: str
    structured_output: Optional[Dict[str, Any]] = None
    reasoning_result: Optional[ReasoningResult] = None
    latency_seconds: float = 0.0
    model: str = "mock-academic-llm-v1"
    attempts: int = 1
    success: bool = True
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "structured_output": self.structured_output,
            "reasoning_result": self.reasoning_result.to_dict() if self.reasoning_result else None,
            "latency_seconds": self.latency_seconds,
            "model": self.model,
            "attempts": self.attempts,
            "success": self.success,
            "error_message": self.error_message,
        }


class LLMClientAdapter(ABC):
    """
    Abstract interface for LLM client adapters.
    Provides standard inference, retries, and output validation hooks.
    """

    def __init__(self, config: Optional[LLMConfig] = None):
        self.config = config if config is not None else LLMConfig()
        if not isinstance(self.config, LLMConfig):
            raise TypeError(f"config must be an LLMConfig instance, got {type(self.config).__name__}.")
        self.config.validate()

    @abstractmethod
    def generate(self, request: LLMRequest) -> LLMResponse:
        """Dispatches an inference request to the underlying model with retry logic."""
        pass

    @abstractmethod
    def generate_reasoning_result(
        self, request: ReasoningRequest, rendered_prompt: RenderedPrompt
    ) -> ReasoningResult:
        """High-level call returning a schema-validated ReasoningResult."""
        pass


class MockLLMClient(LLMClientAdapter):
    """
    Deterministic mock LLM adapter implementing complete Week 2 contracts.
    Simulates timeouts, retries, malformed outputs, and strict schema validation
    100% offline without external network calls or paid API keys.
    """

    def __init__(
        self,
        config: Optional[LLMConfig] = None,
        force_timeout: bool = False,
        force_malformed_json: bool = False,
        force_missing_fields: bool = False,
        force_invalid_status: bool = False,
        force_ungrounded_source: bool = False,
        simulated_timeout_count: int = 0,
        simulated_malformed_count: int = 0,
        simulated_latency_seconds: float = 0.0,
    ):
        super().__init__(config=config)
        for flag_name, flag_val in (
            ("force_timeout", force_timeout),
            ("force_malformed_json", force_malformed_json),
            ("force_missing_fields", force_missing_fields),
            ("force_invalid_status", force_invalid_status),
            ("force_ungrounded_source", force_ungrounded_source),
        ):
            if not isinstance(flag_val, bool):
                raise ValueError(f"'{flag_name}' must be a bool, got {type(flag_val).__name__}.")
        self.force_timeout = force_timeout
        self.force_malformed_json = force_malformed_json
        self.force_missing_fields = force_missing_fields
        self.force_invalid_status = force_invalid_status
        self.force_ungrounded_source = force_ungrounded_source
        self.simulated_timeout_count = _validate_non_negative_int(
            simulated_timeout_count, "simulated_timeout_count"
        )
        self.simulated_malformed_count = _validate_non_negative_int(
            simulated_malformed_count, "simulated_malformed_count"
        )
        self.simulated_latency_seconds = _validate_non_negative_float(
            simulated_latency_seconds, "simulated_latency_seconds"
        )
        self._total_calls_received: int = 0

    def _simulate_raw_generation(self, request: LLMRequest, attempt: int) -> str:
        """
        Simulates raw model string generation (JSON payload formatted as LLM text).
        """
        if self.simulated_latency_seconds > 0:
            time.sleep(self.simulated_latency_seconds)

        # 1. Simulate timeout triggers
        if self.force_timeout:
            raise LLMTimeoutError(f"Simulated request timeout after {self.config.timeout_seconds:.2f}s.")

        if self.simulated_timeout_count > 0:
            self.simulated_timeout_count -= 1
            raise LLMTimeoutError(
                f"Transient timeout on attempt {attempt} after {self.config.timeout_seconds:.2f}s."
            )

        # 2. Simulate malformed JSON triggers
        if self.force_malformed_json:
            return "<<SYSTEM_CORRUPT_OUTPUT: NON_JSON_PAYLOAD_RETURNED>>"

        if self.simulated_malformed_count > 0:
            self.simulated_malformed_count -= 1
            return "{ invalid_json: missing_quotes, bad_data: "

        # 3. Simulate invalid schema / missing fields
        if self.force_missing_fields:
            return json.dumps({
                "result_id": f"RES-{request.request_id}",
                # Missing request_id, status, response_text
                "confidence_score": 0.9,
            })

        if self.force_invalid_status:
            return json.dumps({
                "result_id": f"RES-{request.request_id}",
                "request_id": request.request_id,
                "status": "UNSUPPORTED_STATUS_ENUM_XYZ",
                "response_text": "Invalid status simulated.",
                "confidence_score": 0.95,
            })

        # 4. Normal deterministic evidence-grounded generation (never cites irrelevant sources)
        q = request.user_query.lower()
        q_tokens = tokenize_text(request.user_query)
        matched_sources: List[str] = []
        matched_refs: List[Tuple[int, float, SourceReference, str]] = []
        for ref in request.source_references:
            safe_snippet, _ = extract_safe_evidence_text(ref.snippet)
            if not safe_snippet:
                continue
            ref_tokens = tokenize_text(f"{ref.title} {safe_snippet}")
            overlap = q_tokens.intersection(ref_tokens)
            if overlap:
                matched_refs.append((len(overlap), ref.relevance_score, ref, safe_snippet))

        matched_refs.sort(key=lambda item: (-item[0], -item[1], item[2].source_id))

        safe_screen_text = ""
        screen_matches = False
        if (
            request.screen_context
            and request.screen_context.capture_enabled
            and request.screen_context.ocr_extracted_text
        ):
            safe_screen_text, _ = extract_safe_evidence_text(
                request.screen_context.ocr_extracted_text
            )
            if safe_screen_text and q_tokens.intersection(tokenize_text(safe_screen_text)):
                screen_matches = True

        intent = "general_qa"
        confidence = 0.85
        status = "success"

        # Determine intent deterministically
        if any(w in q for w in ["debug", "error", "bug", "recursion", "factorial"]):
            intent = "debug_code"
        elif any(w in q for w in ["bst", "binary search tree", "complexity"]):
            intent = "explain_concept"
        elif screen_matches:
            intent = "summarize_slide"

        if intent == "debug_code" and matched_refs:
            ref, snippet_text = matched_refs[0][2], matched_refs[0][3]
            matched_sources = [item[2].source_id for item in matched_refs]
            response_text = (
                f"Based on our reference ({ref.title}), your recursive function is missing a base case. "
                f"{snippet_text} To fix this, add a stopping condition such as 'if n <= 1: return 1' before the recursive call."
            )
            confidence = 0.95
        elif intent == "explain_concept" and matched_refs:
            ref, snippet_text = matched_refs[0][2], matched_refs[0][3]
            matched_sources = [item[2].source_id for item in matched_refs]
            response_text = (
                f"According to {ref.title}: {snippet_text} This ordering property guarantees efficient search operations."
            )
            confidence = 0.96
        elif screen_matches and request.screen_context and safe_screen_text:
            intent = "summarize_slide"
            if request.screen_context.frame_id:
                matched_sources.append(request.screen_context.frame_id)
            response_text = (
                f"From your active screen ({request.screen_context.active_window_title}): "
                f"{safe_screen_text}"
            )
            confidence = 0.90
        elif matched_refs:
            ref, snippet_text = matched_refs[0][2], matched_refs[0][3]
            matched_sources = [item[2].source_id for item in matched_refs]
            response_text = f"Grounded in {ref.title}: {snippet_text}"
            confidence = 0.88
        else:
            intent = "clarification"
            status = "clarification_needed"
            confidence = 0.40
            matched_sources = []
            response_text = (
                "No supporting evidence found: I need clarification to answer this query with sufficient "
                "academic confidence because no relevant course references or textbook materials were found "
                "in the current session context."
            )

        # Include matching screen frame_id without duplicating an existing source_id
        if (
            status == "success"
            and screen_matches
            and request.screen_context
            and request.screen_context.frame_id
            and request.screen_context.frame_id not in matched_sources
        ):
            matched_sources.append(request.screen_context.frame_id)

        if self.force_ungrounded_source:
            matched_sources.append("HALLUCINATED-SOURCE-REF-999")

        response_text, _ = redact_sensitive_text(response_text)

        created_at_ts = (
            request.parameters.get("timestamp")
            or (get_current_timestamp() if is_time_frozen() else (
                request.screen_context.timestamp
                if request.screen_context and request.screen_context.timestamp
                else get_current_timestamp()
            ))
        )

        payload = {
            "result_id": f"RES-{request.request_id.replace('REQ-', '')}",
            "request_id": request.request_id,
            "status": status,
            "response_text": response_text,
            "grounded_sources": matched_sources,
            "confidence_score": confidence,
            "intent": intent,
            "reasoning_steps": [
                f"MockLLM: processed prompt version {request.prompt_version}.",
                f"MockLLM: identified intent '{intent}' on attempt {attempt}.",
                f"MockLLM: grounded against sources {matched_sources}.",
            ],
            "prompt_version": request.prompt_version,
            "created_at": created_at_ts,
        }

        return json.dumps(payload)

    def generate(self, request: LLMRequest) -> LLMResponse:
        """
        Executes request with real wall-clock timeout enforcement and transient-only retries.

        Retries transient failures (LLMTimeoutError, LLMMalformedResponseError) with
        exponential backoff. Fails fast without retrying on non-transient contract or
        grounding validation errors (LLMValidationError).
        """
        if not isinstance(request, LLMRequest):
            raise TypeError(f"request must be an LLMRequest instance, got {type(request).__name__}.")
        self.config.validate()
        effective_timeout = (
            _validate_positive_float(request.timeout_seconds, "timeout_seconds")
            if request.timeout_seconds is not None
            else self.config.timeout_seconds
        )

        self._total_calls_received += 1
        max_attempts = self.config.max_retries + 1
        last_error: Optional[Exception] = None
        attempt = 0

        start_time = time.monotonic()

        while attempt < max_attempts:
            attempt += 1
            try:
                raw_json = _run_with_timeout(
                    lambda current_attempt=attempt: self._simulate_raw_generation(
                        request, attempt=current_attempt
                    ),
                    timeout_seconds=effective_timeout,
                )
                elapsed = time.monotonic() - start_time

                # Parse JSON
                try:
                    data = json.loads(raw_json)
                except json.JSONDecodeError as jde:
                    raise LLMMalformedResponseError(
                        f"LLM returned malformed JSON on attempt {attempt} "
                        f"(request_id={request.request_id}, error_type={type(jde).__name__})."
                    )

                # Validate dictionary fields
                if not isinstance(data, dict):
                    raise LLMMalformedResponseError("LLM output must be a valid JSON dictionary object.")

                # Construct and validate ReasoningResult (fail fast on non-transient contract errors)
                request_stub = ReasoningRequest(
                    request_id=request.request_id,
                    session_id=request.session_id,
                    user_query=request.user_query,
                    screen_context=request.screen_context,
                    source_references=request.source_references,
                    context_items=request.context_items,
                    prompt_version=request.prompt_version,
                    parameters=request.parameters,
                )

                try:
                    reasoning_result = ReasoningResult.from_dict(data)
                    validate_result(reasoning_result, original_request=request_stub)
                    validate_output_safety(reasoning_result.response_text)
                except (InvalidResultError, GroundingError, SecurityValidationError, TypeError, ValueError) as ve:
                    raise LLMValidationError(f"LLM output failed contract validation: {ve}")

                return LLMResponse(
                    raw_text=raw_json,
                    structured_output=data,
                    reasoning_result=reasoning_result,
                    latency_seconds=round(elapsed, 4),
                    model=self.config.model_name,
                    attempts=attempt,
                    success=True,
                )

            except LLMValidationError:
                # Non-transient contract/grounding failure: do not retry
                raise

            except (LLMTimeoutError, LLMMalformedResponseError) as err:
                last_error = err
                if attempt < max_attempts:
                    backoff = self.config.retry_backoff_seconds * (2 ** (attempt - 1))
                    if backoff > 0:
                        time.sleep(backoff)
                    continue
                else:
                    break

        err_msg = f"LLM generation failed after {attempt} attempt(s): {last_error}"

        if isinstance(last_error, LLMTimeoutError):
            raise LLMTimeoutError(err_msg)
        elif isinstance(last_error, LLMMalformedResponseError):
            raise LLMMalformedResponseError(err_msg)
        else:
            raise MaxRetriesExceededError(err_msg)

    def generate_reasoning_result(
        self, request: ReasoningRequest, rendered_prompt: RenderedPrompt
    ) -> ReasoningResult:
        """
        High-level helper dispatching request and returning validated ReasoningResult.
        """
        llm_req = LLMRequest.from_reasoning_request(
            request=request,
            rendered=rendered_prompt,
            timeout=self.config.timeout_seconds,
        )
        response = self.generate(llm_req)
        if response.reasoning_result is None:
            raise LLMClientError("LLM response did not contain a valid ReasoningResult.")
        return response.reasoning_result
