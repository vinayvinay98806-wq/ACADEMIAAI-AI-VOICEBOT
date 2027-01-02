"""
Opt-in Screen Capture Adapter for W3 Context & Reasoning.

SAFETY & PRIVACY INVARIANTS:
1. Screen capture is strictly OFF by default (consent_granted=False).
2. Screen capture requires explicit opt-in user consent before any frame is captured.
3. Only synthetic frames are supported in mock/offline mode (synthetic=True).
4. Real desktop capture or recording is strictly prohibited.
5. Maximum image dimension and byte size limits are strictly enforced.
6. Configurable sampling intervals prevent excessive frame captures.
7. Sensitive frame buffers are not retained longer than required for processing.
"""

from __future__ import annotations

import copy
import math
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from .clock import (
    get_current_timestamp,
    get_current_time,
    DEFAULT_FIXTURE_TIMESTAMP,
    is_time_frozen,
)


def _is_valid_iso_timestamp(value: Any) -> bool:
    """Checks that value is a valid timezone-aware ISO-8601 datetime string."""
    if not isinstance(value, str) or not value.strip():
        return False
    if "T" not in value and "t" not in value and " " not in value:
        return False
    clean_ts = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        dt = datetime.fromisoformat(clean_ts)
    except ValueError:
        return False
    return dt.tzinfo is not None and dt.utcoffset() is not None


class CaptureError(Exception):
    """Base exception for all capture-related errors."""
    pass


class CaptureConsentError(CaptureError):
    """Raised when screen capture is attempted without explicit user consent."""
    pass


class CaptureValidationError(CaptureError):
    """Raised when a captured frame violates size, format, or synthetic invariants."""
    pass


class SamplingRateExceededError(CaptureError):
    """Raised when capture requests exceed the configured sampling interval."""
    pass


@dataclass
class CaptureConfig:
    """
    Configuration governing screen capture behavior and constraints.
    Capture is OFF by default and requires explicit opt-in.
    """
    consent_granted: bool = False
    sampling_interval_seconds: float = 2.0
    max_width: int = 1920
    max_height: int = 1080
    max_size_bytes: int = 5_000_000  # 5 MB
    allowed_formats: Tuple[str, ...] = ("png", "jpeg", "rgb_synthetic")
    allow_synthetic_only: bool = True

    def __post_init__(self) -> None:
        CaptureValidator.validate_config(self)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> CaptureConfig:
        if not isinstance(data, dict):
            raise CaptureValidationError(
                f"CaptureConfig data must be a dict, got {type(data).__name__}."
            )

        consent_granted = data["consent_granted"] if "consent_granted" in data else False
        if not isinstance(consent_granted, bool):
            raise CaptureValidationError(
                f"CaptureConfig 'consent_granted' must be a bool, got {type(consent_granted).__name__}."
            )

        allow_synthetic_only = data["allow_synthetic_only"] if "allow_synthetic_only" in data else True
        if not isinstance(allow_synthetic_only, bool):
            raise CaptureValidationError(
                f"CaptureConfig 'allow_synthetic_only' must be a bool, got {type(allow_synthetic_only).__name__}."
            )

        raw_interval = data["sampling_interval_seconds"] if "sampling_interval_seconds" in data else 2.0
        if isinstance(raw_interval, bool) or not isinstance(raw_interval, (int, float)):
            raise CaptureValidationError(
                f"CaptureConfig 'sampling_interval_seconds' must be numeric (not bool), got {type(raw_interval).__name__}."
            )
        sampling_interval_seconds = float(raw_interval)

        raw_max_width = data["max_width"] if "max_width" in data else 1920
        if isinstance(raw_max_width, bool) or not isinstance(raw_max_width, int):
            raise CaptureValidationError(
                f"CaptureConfig 'max_width' must be an int (not bool), got {type(raw_max_width).__name__}."
            )

        raw_max_height = data["max_height"] if "max_height" in data else 1080
        if isinstance(raw_max_height, bool) or not isinstance(raw_max_height, int):
            raise CaptureValidationError(
                f"CaptureConfig 'max_height' must be an int (not bool), got {type(raw_max_height).__name__}."
            )

        raw_max_size = data["max_size_bytes"] if "max_size_bytes" in data else 5_000_000
        if isinstance(raw_max_size, bool) or not isinstance(raw_max_size, int):
            raise CaptureValidationError(
                f"CaptureConfig 'max_size_bytes' must be an int (not bool), got {type(raw_max_size).__name__}."
            )

        raw_formats = (
            data["allowed_formats"] if "allowed_formats" in data else ("png", "jpeg", "rgb_synthetic")
        )
        if not isinstance(raw_formats, (list, tuple)):
            raise CaptureValidationError(
                f"CaptureConfig 'allowed_formats' must be a list or tuple of strings, got {type(raw_formats).__name__}."
            )
        allowed_formats = tuple(raw_formats)

        return cls(
            consent_granted=consent_granted,
            sampling_interval_seconds=sampling_interval_seconds,
            max_width=raw_max_width,
            max_height=raw_max_height,
            max_size_bytes=raw_max_size,
            allowed_formats=allowed_formats,
            allow_synthetic_only=allow_synthetic_only,
        )


@dataclass
class CapturedFrame:
    """
    Represents an individual captured frame with associated metadata.
    """
    frame_id: str
    timestamp: str
    width: int
    height: int
    format: str
    data: bytes | str
    synthetic: bool = True
    active_window: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def size_bytes(self) -> int:
        """Returns the size of frame payload in bytes."""
        if isinstance(self.data, bytes):
            return len(self.data)
        elif isinstance(self.data, str):
            return len(self.data.encode("utf-8"))
        return 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "timestamp": self.timestamp,
            "width": self.width,
            "height": self.height,
            "format": self.format,
            "synthetic": self.synthetic,
            "active_window": self.active_window,
            "size_bytes": self.size_bytes,
            "metadata": copy.deepcopy(self.metadata),
        }


class CaptureValidator:
    """
    Validates capture permissions, configuration, rate limits, frame dimensions, and payload sizes.
    """

    @staticmethod
    def validate_config(config: CaptureConfig) -> None:
        """Validates CaptureConfig fields and safety invariants."""
        if not isinstance(config, CaptureConfig):
            raise CaptureValidationError("Configuration must be an instance of CaptureConfig.")
        if not isinstance(config.consent_granted, bool):
            raise CaptureValidationError(
                f"CaptureConfig 'consent_granted' must be a bool, got {type(config.consent_granted).__name__}."
            )
        if not isinstance(config.allow_synthetic_only, bool):
            raise CaptureValidationError(
                f"CaptureConfig 'allow_synthetic_only' must be a bool, got {type(config.allow_synthetic_only).__name__}."
            )
        if (
            isinstance(config.sampling_interval_seconds, bool)
            or not isinstance(config.sampling_interval_seconds, (int, float))
            or not math.isfinite(config.sampling_interval_seconds)
            or config.sampling_interval_seconds < 0.0
        ):
            raise CaptureValidationError(
                f"Invalid sampling_interval_seconds ({config.sampling_interval_seconds!r}). "
                "Must be a finite non-negative number."
            )
        for field_name in ("max_width", "max_height", "max_size_bytes"):
            value = getattr(config, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise CaptureValidationError(
                    f"Invalid {field_name} ({value!r}). Must be a positive integer."
                )
        if not isinstance(config.allowed_formats, tuple) or not config.allowed_formats:
            raise CaptureValidationError(
                "CaptureConfig 'allowed_formats' must be a non-empty tuple of format strings."
            )
        for fmt in config.allowed_formats:
            if not isinstance(fmt, str) or not fmt.strip():
                raise CaptureValidationError(
                    f"CaptureConfig 'allowed_formats' entries must be non-empty strings, got {fmt!r}."
                )

    @staticmethod
    def validate_consent(config: CaptureConfig) -> None:
        """Enforces that explicit user consent has been granted."""
        CaptureValidator.validate_config(config)
        if not config.consent_granted:
            raise CaptureConsentError(
                "Screen capture is disabled. Explicit user consent is required (consent_granted=True)."
            )

    @staticmethod
    def validate_sampling_interval(
        last_capture_time: Optional[float],
        current_time: float,
        config: CaptureConfig,
    ) -> None:
        """Enforces minimum elapsed time between consecutive frame captures."""
        CaptureValidator.validate_config(config)
        if (
            isinstance(current_time, bool)
            or not isinstance(current_time, (int, float))
            or not math.isfinite(current_time)
        ):
            raise CaptureValidationError(
                f"Invalid current_time ({current_time!r}). Must be a finite numeric timestamp."
            )
        if last_capture_time is not None:
            if (
                isinstance(last_capture_time, bool)
                or not isinstance(last_capture_time, (int, float))
                or not math.isfinite(last_capture_time)
            ):
                raise CaptureValidationError(
                    f"Invalid last_capture_time ({last_capture_time!r}). Must be a finite numeric timestamp."
                )
            elapsed = current_time - last_capture_time
            if elapsed < config.sampling_interval_seconds:
                raise SamplingRateExceededError(
                    f"Capture rate limit exceeded: {elapsed:.2f}s elapsed since last capture, "
                    f"minimum interval is {config.sampling_interval_seconds:.2f}s."
                )

    @staticmethod
    def validate_frame(frame: CapturedFrame, config: CaptureConfig) -> None:
        """
        Validates frame against security, type, dimension, format, and size limits.
        """
        CaptureValidator.validate_config(config)

        if not isinstance(frame, CapturedFrame):
            raise CaptureValidationError("Provided frame must be an instance of CapturedFrame.")

        if not isinstance(frame.frame_id, str) or not frame.frame_id.strip():
            raise CaptureValidationError("CapturedFrame frame_id must be a non-empty string.")

        if not _is_valid_iso_timestamp(frame.timestamp):
            raise CaptureValidationError(
                f"CapturedFrame timestamp ({frame.timestamp!r}) must be a valid timezone-aware ISO-8601 datetime."
            )

        if not isinstance(frame.synthetic, bool):
            raise CaptureValidationError(
                f"CapturedFrame synthetic must be a bool, got {type(frame.synthetic).__name__}."
            )

        if config.allow_synthetic_only and not frame.synthetic:
            raise CaptureValidationError(
                "Live screen capture is not permitted in mock mode. Only synthetic frames (synthetic=True) are allowed."
            )

        if (
            isinstance(frame.width, bool)
            or not isinstance(frame.width, int)
            or isinstance(frame.height, bool)
            or not isinstance(frame.height, int)
            or frame.width <= 0
            or frame.height <= 0
        ):
            raise CaptureValidationError(
                f"Invalid frame dimensions ({frame.width!r}x{frame.height!r}). Dimensions must be positive integers."
            )

        if frame.width > config.max_width or frame.height > config.max_height:
            raise CaptureValidationError(
                f"Frame dimensions ({frame.width}x{frame.height}) exceed maximum allowed "
                f"({config.max_width}x{config.max_height})."
            )

        if not isinstance(frame.format, str) or frame.format not in config.allowed_formats:
            raise CaptureValidationError(
                f"Unsupported frame format '{frame.format}'. Allowed formats: {config.allowed_formats}."
            )

        if not isinstance(frame.data, (bytes, str)):
            raise CaptureValidationError(
                f"CapturedFrame data must be bytes or str, got {type(frame.data).__name__}."
            )

        if frame.size_bytes > config.max_size_bytes:
            raise CaptureValidationError(
                f"Frame size ({frame.size_bytes} bytes) exceeds maximum limit ({config.max_size_bytes} bytes)."
            )

        if frame.active_window is not None and not isinstance(frame.active_window, str):
            raise CaptureValidationError(
                f"CapturedFrame active_window must be a str or None, got {type(frame.active_window).__name__}."
            )

        if not isinstance(frame.metadata, dict):
            raise CaptureValidationError(
                f"CapturedFrame metadata must be a dict, got {type(frame.metadata).__name__}."
            )


class CaptureAdapter(ABC):
    """
    Abstract interface for screen capture adapters.
    """

    def __init__(self, config: Optional[CaptureConfig] = None):
        self.config = config if config is not None else CaptureConfig()
        CaptureValidator.validate_config(self.config)

    def set_consent(self, granted: bool) -> None:
        """Explicitly grant or revoke capture consent."""
        if not isinstance(granted, bool):
            raise CaptureValidationError(
                f"Consent flag must be a bool, got {type(granted).__name__}."
            )
        self.config.consent_granted = granted

    @abstractmethod
    def capture(
        self,
        active_window: Optional[str] = None,
        scenario: str = "binary_search_tree",
        current_time_override: Optional[float] = None,
        timestamp_override: Optional[str] = None,
        frame_id_override: Optional[str] = None,
    ) -> CapturedFrame:
        """Captures a frame if consent and constraints are satisfied."""
        pass


class SyntheticCaptureAdapter(CaptureAdapter):
    """
    Safe mock capture adapter that produces synthetic test frames.
    Strictly enforces consent, rate limits, and dimension/size validation.
    """

    def __init__(
        self,
        config: Optional[CaptureConfig] = None,
        validator: Optional[CaptureValidator] = None,
        deterministic: bool = True,
    ):
        super().__init__(config=config)
        self.validator = validator or CaptureValidator()
        self.deterministic = deterministic
        self._last_capture_time: Optional[float] = None
        self._preconfigured_scenarios: Dict[str, Dict[str, Any]] = {
            "binary_search_tree": {
                "frame_id": "SYNTH-FRAME-BST-001",
                "window": "PDF Viewer - Lecture 7: Tree Structures.pdf",
                "content": (
                    "SLIDE 14: Binary Search Trees (BST)\n"
                    "Property: For any node X, all keys in left subtree are < key(X), "
                    "and all keys in right subtree are > key(X).\n"
                    "Search Time Complexity: Average O(log N), Worst Case O(N)."
                ),
                "width": 1280,
                "height": 720,
            },
            "recursion_debug": {
                "frame_id": "SYNTH-FRAME-CODE-002",
                "window": "VS Code - recursion_exercise.py",
                "content": (
                    "def factorial(n):\n"
                    "    # Missing base case! Causes RecursionError\n"
                    "    return n * factorial(n - 1)\n"
                    "print(factorial(5))"
                ),
                "width": 1280,
                "height": 720,
            },
            "course_syllabus": {
                "frame_id": "SYNTH-FRAME-SYL-003",
                "window": "Browser - Course Outline: CS201 Data Structures",
                "content": (
                    "Unit 3: Balanced Trees and Heaps.\n"
                    "Midterm Assessment: Week 5, covers Units 1 through 3.\n"
                    "Weightage: 25% of final grade."
                ),
                "width": 1024,
                "height": 768,
            },
        }

    def register_scenario(
        self,
        name: str,
        active_window: str,
        content: str,
        width: int = 1280,
        height: int = 720,
        frame_id: Optional[str] = None,
    ) -> None:
        """Registers a custom synthetic screen scenario for testing."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Scenario name must be a non-empty string.")
        if not isinstance(active_window, str) or not active_window.strip():
            raise ValueError("Scenario active_window must be a non-empty string.")
        if not isinstance(content, str):
            raise TypeError(f"Scenario content must be a str, got {type(content).__name__}.")
        if (
            isinstance(width, bool)
            or not isinstance(width, int)
            or width <= 0
            or isinstance(height, bool)
            or not isinstance(height, int)
            or height <= 0
        ):
            raise ValueError(f"Scenario dimensions ({width!r}x{height!r}) must be positive integers.")
        if frame_id is not None and (not isinstance(frame_id, str) or not frame_id.strip()):
            raise ValueError("Scenario frame_id must be a non-empty string when provided.")

        self._preconfigured_scenarios[name] = {
            "frame_id": frame_id or f"SYNTH-FRAME-{name.upper()[:4]}-001",
            "window": active_window,
            "content": content,
            "width": width,
            "height": height,
        }

    def capture(
        self,
        active_window: Optional[str] = None,
        scenario: str = "binary_search_tree",
        current_time_override: Optional[float] = None,
        timestamp_override: Optional[str] = None,
        frame_id_override: Optional[str] = None,
    ) -> CapturedFrame:
        """
        Captures a synthetic frame.
        Raises CaptureConsentError if consent has not been explicitly granted.
        Raises SamplingRateExceededError if called faster than sampling interval.
        Raises CaptureValidationError if frame violates size/format constraints.
        Raises ValueError if scenario is unknown or invalid.
        """
        # 1. Enforce user consent check
        self.validator.validate_consent(self.config)

        # 2. Enforce sampling interval check
        if current_time_override is not None:
            if (
                isinstance(current_time_override, bool)
                or not isinstance(current_time_override, (int, float))
                or not math.isfinite(current_time_override)
            ):
                raise CaptureValidationError(
                    f"Invalid current_time_override ({current_time_override!r}). Must be a finite number."
                )
            now = float(current_time_override)
        elif is_time_frozen():
            now = get_current_time().timestamp()
        else:
            now = time.time()

        self.validator.validate_sampling_interval(self._last_capture_time, now, self.config)

        # 3. Retrieve scenario data (reject unknown scenarios clearly)
        if not isinstance(scenario, str):
            raise ValueError(f"Scenario must be a string, got {type(scenario).__name__}.")
        if scenario not in self._preconfigured_scenarios:
            available = sorted(self._preconfigured_scenarios.keys())
            raise ValueError(
                f"Unknown synthetic capture scenario '{scenario}'. Available scenarios: {available}."
            )
        scene = self._preconfigured_scenarios[scenario]

        window_title = active_window or scene["window"]
        if frame_id_override:
            frame_id = frame_id_override
        elif self.deterministic:
            frame_id = scene.get("frame_id", f"SYNTH-FRAME-{scenario.upper()[:4]}-001")
        else:
            frame_id = f"SYNTH-FRAME-{uuid.uuid4().hex[:8].upper()}"

        if timestamp_override:
            frame_ts = timestamp_override
        elif current_time_override is not None:
            frame_ts = datetime.fromtimestamp(current_time_override, tz=timezone.utc).isoformat()
        elif is_time_frozen():
            frame_ts = get_current_timestamp()
        elif self.deterministic:
            frame_ts = DEFAULT_FIXTURE_TIMESTAMP
        else:
            frame_ts = get_current_timestamp()

        frame = CapturedFrame(
            frame_id=frame_id,
            timestamp=frame_ts,
            width=scene.get("width", 1280),
            height=scene.get("height", 720),
            format="rgb_synthetic",
            data=scene["content"],
            synthetic=True,
            active_window=window_title,
            metadata={
                "scenario": scenario,
                "capture_engine": "SyntheticCaptureAdapter",
            },
        )

        # 4. Enforce frame validation
        self.validator.validate_frame(frame, self.config)

        # 5. Update state
        self._last_capture_time = now
        return frame
