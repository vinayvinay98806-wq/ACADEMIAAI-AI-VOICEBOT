"""
OCR / Vision Adapter for W3 Context & Reasoning.

Provides a modular interface for extracting structured text and metadata from
captured screen frames. Designed with pluggable architecture for future real OCR/Vision
providers (e.g. Tesseract, Google Cloud Vision, Apple Vision), while providing a
deterministic mock adapter for 100% offline testing without external API keys.
"""

from __future__ import annotations

import copy
import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional
from .schemas import ScreenContext
from .capture import CapturedFrame
from .clock import get_current_timestamp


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


def _validate_confidence(value: Any, field_name: str = "confidence_score") -> float:
    """Validates a normalized confidence score in [0.0, 1.0], rejecting bool and non-finite values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(
            f"Field '{field_name}' must be a numeric value (not bool), got {type(value).__name__}."
        )
    if not math.isfinite(value):
        raise ValueError(f"Field '{field_name}' must be finite, got {value!r}.")
    if not (0.0 <= value <= 1.0):
        raise ValueError(f"Field '{field_name}' ({value}) must be between 0.0 and 1.0.")
    return float(value)


class VisionError(Exception):
    """Base exception for all vision and OCR processing errors."""
    pass


class InvalidFrameError(VisionError):
    """Raised when an input frame is malformed, corrupted, or unsupported."""
    pass


class ExtractionError(VisionError):
    """Raised when text extraction fails catastrophically."""
    pass


@dataclass
class OCRResult:
    """
    Structured extraction result emitted by an OCR/Vision adapter.
    """
    frame_id: str
    extracted_text: str
    confidence_score: float  # Normalized between 0.0 and 1.0
    active_window: Optional[str] = None
    lines: List[str] = field(default_factory=list)
    detected_language: str = "en"
    timestamp: str = field(default_factory=get_current_timestamp)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.frame_id, str) or not self.frame_id.strip():
            raise ValueError("OCRResult 'frame_id' must be a non-empty string.")
        if not isinstance(self.extracted_text, str):
            raise TypeError(
                f"OCRResult 'extracted_text' must be a str, got {type(self.extracted_text).__name__}."
            )
        _validate_confidence(self.confidence_score, "confidence_score")
        if self.active_window is not None and not isinstance(self.active_window, str):
            raise TypeError(
                f"OCRResult 'active_window' must be a str or None, got {type(self.active_window).__name__}."
            )
        if not isinstance(self.lines, list) or any(not isinstance(line, str) for line in self.lines):
            raise TypeError("OCRResult 'lines' must be a list of strings.")
        if not isinstance(self.detected_language, str) or not self.detected_language.strip():
            raise ValueError("OCRResult 'detected_language' must be a non-empty string.")
        if not _is_valid_iso_timestamp(self.timestamp):
            raise ValueError(
                f"OCRResult 'timestamp' ({self.timestamp!r}) must be a valid timezone-aware ISO-8601 datetime."
            )
        if not isinstance(self.metadata, dict):
            raise TypeError(
                f"OCRResult 'metadata' must be a dict, got {type(self.metadata).__name__}."
            )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> OCRResult:
        if not isinstance(data, dict):
            raise TypeError(f"OCRResult data must be a dict, got {type(data).__name__}.")

        raw_frame_id = data.get("frame_id", "")
        if not isinstance(raw_frame_id, str):
            raise TypeError(f"Field 'frame_id' must be a str, got {type(raw_frame_id).__name__}.")

        raw_text = data.get("extracted_text", "")
        if not isinstance(raw_text, str):
            raise TypeError(f"Field 'extracted_text' must be a str, got {type(raw_text).__name__}.")

        raw_confidence = data["confidence_score"] if "confidence_score" in data else 0.0
        confidence = _validate_confidence(raw_confidence, "confidence_score")

        raw_lines = data["lines"] if "lines" in data else []
        if not isinstance(raw_lines, list) or any(not isinstance(line, str) for line in raw_lines):
            raise TypeError("Field 'lines' must be a list of strings.")

        raw_metadata = data["metadata"] if "metadata" in data else {}
        if not isinstance(raw_metadata, dict):
            raise TypeError(f"Field 'metadata' must be a dict, got {type(raw_metadata).__name__}.")

        if "timestamp" in data and data["timestamp"] is not None:
            timestamp = data["timestamp"]
            if not isinstance(timestamp, str):
                raise TypeError(f"Field 'timestamp' must be a str, got {type(timestamp).__name__}.")
        else:
            timestamp = get_current_timestamp()

        return cls(
            frame_id=raw_frame_id,
            extracted_text=raw_text,
            confidence_score=confidence,
            active_window=data.get("active_window"),
            lines=list(raw_lines),
            detected_language=data.get("detected_language", "en"),
            timestamp=timestamp,
            metadata=copy.deepcopy(raw_metadata),
        )

    def to_screen_context(self, capture_enabled: bool = True) -> ScreenContext:
        """
        Converts the OCR result into a standard W3 ScreenContext dataclass.
        """
        if not isinstance(capture_enabled, bool):
            raise TypeError(
                f"capture_enabled must be a bool, got {type(capture_enabled).__name__}."
            )
        synthetic_flag = self.metadata.get("synthetic", True)
        if not isinstance(synthetic_flag, bool):
            raise ValueError(
                f"OCRResult metadata['synthetic'] must be a bool, got {type(synthetic_flag).__name__}."
            )
        return ScreenContext(
            capture_enabled=capture_enabled,
            frame_id=self.frame_id,
            timestamp=self.timestamp,
            ocr_extracted_text=self.extracted_text,
            active_window_title=self.active_window,
            synthetic=synthetic_flag,
            metadata={
                **copy.deepcopy(self.metadata),
                "confidence_score": self.confidence_score,
                "detected_language": self.detected_language,
                "line_count": len(self.lines),
            },
        )


class OCRVisionAdapter(ABC):
    """
    Abstract base interface for OCR / Vision adapters.
    Real providers (Tesseract, Vision API) or mock providers implement this interface.
    """

    @abstractmethod
    def extract_text(self, frame: CapturedFrame) -> OCRResult:
        """
        Extracts structured text from a CapturedFrame.
        Raises InvalidFrameError if the frame is invalid, None, or corrupted.
        """
        pass


class MockOCRVisionAdapter(OCRVisionAdapter):
    """
    Deterministic mock OCR/Vision adapter for testing and offline execution.
    Extracts structured text from synthetic frames, calculates confidence scores,
    and handles empty or malformed frame inputs.
    """

    def __init__(self, default_confidence: float = 0.95):
        self.default_confidence = _validate_confidence(default_confidence, "default_confidence")

    def _validate_frame(self, frame: Any) -> None:
        """Validates that input frame meets contract requirements."""
        if frame is None:
            raise InvalidFrameError("Frame cannot be None.")
        if not isinstance(frame, CapturedFrame):
            raise InvalidFrameError(f"Expected CapturedFrame instance, got {type(frame).__name__}.")
        if not isinstance(frame.frame_id, str) or not frame.frame_id.strip():
            raise InvalidFrameError("Frame frame_id cannot be empty.")
        if frame.data is None:
            raise InvalidFrameError("Frame data payload cannot be None.")
        if frame.active_window is not None and not isinstance(frame.active_window, str):
            raise InvalidFrameError(
                f"Frame active_window must be a str or None, got {type(frame.active_window).__name__}."
            )
        if not isinstance(frame.synthetic, bool):
            raise InvalidFrameError(
                f"Frame synthetic flag must be a bool, got {type(frame.synthetic).__name__}."
            )
        if frame.timestamp is not None and frame.timestamp != "" and not _is_valid_iso_timestamp(frame.timestamp):
            raise InvalidFrameError(
                f"Frame timestamp ({frame.timestamp!r}) must be a valid timezone-aware ISO-8601 datetime."
            )

    def extract_text(self, frame: CapturedFrame) -> OCRResult:
        """
        Performs deterministic text extraction on a CapturedFrame.
        """
        self._validate_frame(frame)

        # Decode data payload
        if isinstance(frame.data, bytes):
            try:
                raw_text = frame.data.decode("utf-8")
            except UnicodeDecodeError:
                raise InvalidFrameError("Frame byte payload could not be decoded as text.")
        elif isinstance(frame.data, str):
            raw_text = frame.data
        else:
            raise InvalidFrameError(f"Unsupported frame data type: {type(frame.data).__name__}.")

        cleaned_text = raw_text.strip()

        frame_ts = frame.timestamp or get_current_timestamp()

        if not cleaned_text:
            # Handle empty frame safely with 0 confidence
            return OCRResult(
                frame_id=frame.frame_id,
                extracted_text="",
                confidence_score=0.0,
                active_window=frame.active_window,
                lines=[],
                detected_language="en",
                timestamp=frame_ts,
                metadata={"ocr_engine": "MockOCRVisionAdapter", "empty_frame": True},
            )

        # Split into structured lines
        lines = [line.strip() for line in cleaned_text.splitlines() if line.strip()]

        # Confidence calculation heuristic: higher for well-formed academic text
        # Penalize if very short or corrupted
        word_count = len(re.findall(r"\w+", cleaned_text))
        if word_count < 3:
            confidence = max(0.40, self.default_confidence * 0.5)
        else:
            confidence = self.default_confidence

        return OCRResult(
            frame_id=frame.frame_id,
            extracted_text=cleaned_text,
            confidence_score=confidence,
            active_window=frame.active_window,
            lines=lines,
            detected_language="en",
            timestamp=frame_ts,
            metadata={
                "ocr_engine": "MockOCRVisionAdapter",
                "character_count": len(cleaned_text),
                "word_count": word_count,
                "synthetic": frame.synthetic,
            },
        )
