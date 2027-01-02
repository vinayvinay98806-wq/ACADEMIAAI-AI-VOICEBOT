"""
Unit tests for OCR / Vision Adapter (Phase 7B).

Verifies:
- Valid synthetic frame processed.
- Empty extraction handled gracefully.
- Invalid input rejected with proper exceptions.
- Mock response validated against schema.
- Confidence scores calculated.
- Conversion to ScreenContext.
"""

import unittest
from w3_context_reasoning.capture import CapturedFrame
from w3_context_reasoning.vision import (
    MockOCRVisionAdapter,
    OCRResult,
    InvalidFrameError,
)
from w3_context_reasoning.schemas import ScreenContext


class TestOCRVisionAdapter(unittest.TestCase):

    def setUp(self):
        self.adapter = MockOCRVisionAdapter(default_confidence=0.95)

    def test_valid_synthetic_frame_processed(self):
        """Processes valid synthetic frame and returns structured OCRResult."""
        frame = CapturedFrame(
            frame_id="FRAME-BST-01",
            timestamp="2026-01-01T12:00:00Z",
            width=1280,
            height=720,
            format="rgb_synthetic",
            data="Binary Search Tree: left < node < right.\nTime Complexity: O(log n).",
            synthetic=True,
            active_window="Lecture 7 Slides.pdf",
        )
        result = self.adapter.extract_text(frame)

        self.assertIsInstance(result, OCRResult)
        self.assertEqual(result.frame_id, "FRAME-BST-01")
        self.assertEqual(result.active_window, "Lecture 7 Slides.pdf")
        self.assertIn("Binary Search Tree", result.extracted_text)
        self.assertEqual(len(result.lines), 2)
        self.assertGreaterEqual(result.confidence_score, 0.90)

    def test_empty_extraction_handled_gracefully(self):
        """Empty frame string returns empty OCRResult with 0 confidence without crashing."""
        frame = CapturedFrame(
            frame_id="FRAME-EMPTY",
            timestamp="2026-01-01T12:00:00Z",
            width=640,
            height=480,
            format="rgb_synthetic",
            data="   \n   ",
            synthetic=True,
        )
        result = self.adapter.extract_text(frame)
        self.assertEqual(result.extracted_text, "")
        self.assertEqual(result.confidence_score, 0.0)
        self.assertEqual(len(result.lines), 0)
        self.assertTrue(result.metadata.get("empty_frame"))

    def test_invalid_input_rejected(self):
        """Rejects None, wrong types, or missing IDs with InvalidFrameError."""
        with self.assertRaises(InvalidFrameError):
            self.adapter.extract_text(None)

        with self.assertRaises(InvalidFrameError):
            self.adapter.extract_text("not-a-frame")  # type: ignore

        # Frame with empty frame_id
        bad_frame = CapturedFrame(
            frame_id="",
            timestamp="2026-01-01T12:00:00Z",
            width=640,
            height=480,
            format="rgb_synthetic",
            data="some text",
            synthetic=True,
        )
        with self.assertRaises(InvalidFrameError):
            self.adapter.extract_text(bad_frame)

    def test_byte_payload_decoding(self):
        """Supports frames containing UTF-8 encoded bytes."""
        byte_data = "def quicksort(arr): return arr".encode("utf-8")
        frame = CapturedFrame(
            frame_id="FRAME-BYTES-01",
            timestamp="2026-01-01T12:00:00Z",
            width=1024,
            height=768,
            format="rgb_synthetic",
            data=byte_data,
            synthetic=True,
            active_window="editor.py",
        )
        result = self.adapter.extract_text(frame)
        self.assertIn("quicksort", result.extracted_text)
        self.assertEqual(result.active_window, "editor.py")

    def test_corrupted_byte_payload_raises(self):
        """Invalid non-UTF-8 bytes trigger InvalidFrameError."""
        corrupted_bytes = b"\x80\x81\xff\xfe"
        frame = CapturedFrame(
            frame_id="FRAME-CORRUPT",
            timestamp="2026-01-01T12:00:00Z",
            width=1024,
            height=768,
            format="rgb_synthetic",
            data=corrupted_bytes,
            synthetic=True,
        )
        with self.assertRaises(InvalidFrameError):
            self.adapter.extract_text(frame)

    def test_to_screen_context_conversion(self):
        """OCRResult cleanly converts to Week 1 ScreenContext."""
        result = OCRResult(
            frame_id="FRAME-CONVERT",
            extracted_text="Sample lecture slide content",
            confidence_score=0.96,
            active_window="Acrobat Reader",
            lines=["Sample lecture slide content"],
        )
        sc = result.to_screen_context(capture_enabled=True)
        self.assertIsInstance(sc, ScreenContext)
        self.assertEqual(sc.frame_id, "FRAME-CONVERT")
        self.assertEqual(sc.ocr_extracted_text, "Sample lecture slide content")
        self.assertEqual(sc.active_window_title, "Acrobat Reader")
        self.assertTrue(sc.capture_enabled)
        self.assertTrue(sc.synthetic)

    def test_invalid_ocr_confidence_rejected(self):
        """OCRResult and MockOCRVisionAdapter reject out-of-range, bool, string, and non-finite confidence."""
        for bad_conf in (-0.01, 1.01, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad_conf=bad_conf):
                with self.assertRaises(ValueError):
                    OCRResult(frame_id="F1", extracted_text="ok", confidence_score=bad_conf)
                with self.assertRaises(ValueError):
                    MockOCRVisionAdapter(default_confidence=bad_conf)

        for bad_type in (True, False, "0.9", None):
            with self.subTest(bad_type=bad_type):
                with self.assertRaises(TypeError):
                    OCRResult(frame_id="F1", extracted_text="ok", confidence_score=bad_type)  # type: ignore[arg-type]
                with self.assertRaises(TypeError):
                    MockOCRVisionAdapter(default_confidence=bad_type)  # type: ignore[arg-type]

    def test_malformed_ocr_result_fields_and_from_dict_rejected(self):
        """OCRResult validates all field types and rejects unsafe from_dict coercions."""
        with self.assertRaises(ValueError):
            OCRResult(frame_id="  ", extracted_text="ok", confidence_score=0.9)
        with self.assertRaises(TypeError):
            OCRResult(frame_id="F1", extracted_text=123, confidence_score=0.9)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OCRResult(frame_id="F1", extracted_text="ok", confidence_score=0.9, lines="abc")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            OCRResult(frame_id="F1", extracted_text="ok", confidence_score=0.9, detected_language=" ")
        with self.assertRaises(ValueError):
            OCRResult(frame_id="F1", extracted_text="ok", confidence_score=0.9, timestamp="2026-01-01T00:00:00")
        with self.assertRaises(TypeError):
            OCRResult(frame_id="F1", extracted_text="ok", confidence_score=0.9, metadata="bad")  # type: ignore[arg-type]

        for bad_dict in (
            "not-a-dict",
            {"frame_id": "F1", "extracted_text": "ok", "confidence_score": True},
            {"frame_id": "F1", "extracted_text": "ok", "lines": "not-a-list"},
            {"frame_id": "F1", "extracted_text": "ok", "metadata": []},
            {"frame_id": "F1", "extracted_text": "ok", "timestamp": 12345},
        ):
            with self.subTest(bad_dict=bad_dict):
                with self.assertRaises(TypeError):
                    OCRResult.from_dict(bad_dict)  # type: ignore[arg-type]

        # to_screen_context rejects non-bool capture_enabled and preserves metadata.synthetic
        res = OCRResult(
            frame_id="F1",
            extracted_text="ok",
            confidence_score=0.9,
            metadata={"synthetic": False},
        )
        with self.assertRaises(TypeError):
            res.to_screen_context(capture_enabled="false")  # type: ignore[arg-type]
        sc = res.to_screen_context(capture_enabled=False)
        self.assertFalse(sc.synthetic)
        self.assertFalse(sc.capture_enabled)

    def test_malformed_frame_metadata_rejected_by_adapter(self):
        """Non-str frame_id and invalid frame timestamp raise InvalidFrameError."""
        bad_id = CapturedFrame(
            frame_id=123,  # type: ignore[arg-type]
            timestamp="2026-01-01T12:00:00Z",
            width=640, height=480, format="rgb_synthetic", data="text", synthetic=True,
        )
        with self.assertRaises(InvalidFrameError):
            self.adapter.extract_text(bad_id)

        bad_ts = CapturedFrame(
            frame_id="F-BAD-TS",
            timestamp="not-a-timestamp",
            width=640, height=480, format="rgb_synthetic", data="text", synthetic=True,
        )
        with self.assertRaises(InvalidFrameError):
            self.adapter.extract_text(bad_ts)


if __name__ == "__main__":
    unittest.main()
