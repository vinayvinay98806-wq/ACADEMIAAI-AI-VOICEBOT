"""Week 4 D25-D27 redacted logging regression tests."""

import json
import logging
import unittest
from typing import Any, Dict, List, Optional

from academiaai.audio.schemas import AudioChunk, AudioFormat
from w2_stt.adapter import BaseTranscriptionAdapter
from w2_stt.audio_events import AudioEventTranscriptionPipeline, AudioInputEvent
from w2_stt.event_sink import InMemoryTranscriptEventSink
from w2_stt.logging_utils import (
    LOGGER_NAME,
    get_stt_logger,
    log_stt_event,
    redact_text,
    safe_session_ref,
    sanitize_log_fields,
)
from w2_stt.schemas import TranscriptEvent, TranscriptEventType, TranscriptSegment
from w2_stt.session_transcription import SessionAwareTranscriptionManager


TRANSCRIPT_MARKER = "CONFIDENTIAL_LECTURE_TRANSCRIPT_MARKER_991"
AUDIO_MARKER = b"RAW_AUDIO_SECRET_PAYLOAD_MARKER_773_"
FAKE_API_KEY = "sk-fakeTEST1234567890SECRET"
FAKE_BEARER = "Bearer fake-jwt-token-xyz12345"
FAKE_GOOGLE_KEY = "AIzaSyFAKEKEY123456789012"
RAW_SESSION_ID = "student.private@example.edu"


class SensitiveMarkerAdapter(BaseTranscriptionAdapter):
    def __init__(self, fail_with_secret: bool = False) -> None:
        self._fail = fail_with_secret

    @property
    def provider_name(self) -> str:
        return "SensitiveMarkerAdapter"

    def process_audio_chunk(
        self,
        chunk: bytes,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[TranscriptEvent]:
        if self._fail:
            raise PermissionError(f"401 {FAKE_BEARER} api_key={FAKE_API_KEY}")
        return [
            TranscriptEvent(
                session_id=(context or {}).get("session_id"),
                event_type=TranscriptEventType.FINAL,
                timestamp=1.0,
                segment=TranscriptSegment(
                    segment_id="seg-secret-1",
                    start_time=0.0,
                    end_time=1.0,
                    text=TRANSCRIPT_MARKER,
                    confidence=0.95,
                    is_final=True,
                ),
            )
        ]

    def flush(self) -> List[TranscriptEvent]:
        return []

    def reset(self) -> None:
        pass


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class TestWeek4RedactedLogging(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.logger = get_stt_logger(LOGGER_NAME)
        self.handler = _ListLogHandler()
        self.previous_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.logger.addHandler(self.handler)

    def tearDown(self) -> None:
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.previous_level)

    async def test_pipeline_logs_never_leak_transcript_audio_session_or_secrets(self) -> None:
        # Ensure byte length is aligned to 16-bit mono (36 bytes).
        chunk = AudioChunk(
            data=AUDIO_MARKER,
            format=AudioFormat(sample_rate=16000, channels=1, sample_width=2),
            sequence_id=0,
            timestamp_ms=0.0,
        )
        sink = InMemoryTranscriptEventSink()
        manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: SensitiveMarkerAdapter(fail_with_secret=False),
        )
        pipeline = AudioEventTranscriptionPipeline(manager, sink)
        sid = pipeline.create_session(RAW_SESSION_ID, "corr-redact")
        await pipeline.ingest_audio_event(AudioInputEvent(sid, "corr-redact", chunk))
        await pipeline.cancel_session(sid)

        # Also exercise auth-error logging path with embedded fake credentials.
        err_manager = SessionAwareTranscriptionManager(
            adapter_factory=lambda: SensitiveMarkerAdapter(fail_with_secret=True),
            fallback_adapter_factory=None,
        )
        err_sid = err_manager.create_session("secret-err-session")
        err_manager.process_chunk(err_sid, chunk)

        combined = "\n".join(self.handler.messages)
        self.assertTrue(len(self.handler.messages) > 0)

        # Sensitive data MUST NOT appear anywhere in emitted logs.
        self.assertNotIn(TRANSCRIPT_MARKER, combined)
        self.assertNotIn("RAW_AUDIO_SECRET_PAYLOAD_MARKER_773", combined)
        self.assertNotIn(RAW_SESSION_ID, combined)
        self.assertNotIn(FAKE_API_KEY, combined)
        self.assertNotIn("fake-jwt-token-xyz12345", combined)
        self.assertNotIn(FAKE_GOOGLE_KEY, combined)

        # Safe operational diagnostics MUST be present.
        parsed_events = [json.loads(msg) for msg in self.handler.messages]
        event_types = {e["event_type"] for e in parsed_events}
        self.assertIn("session_created", event_types)
        self.assertIn("chunk_processed", event_types)
        self.assertIn("transcription_error", event_types)
        self.assertIn("session_cancelled", event_types)

        expected_ref = safe_session_ref(RAW_SESSION_ID)
        chunk_log = next(
            e for e in parsed_events if e["event_type"] == "chunk_processed"
        )
        self.assertEqual(chunk_log["session_ref"], expected_ref)
        self.assertEqual(chunk_log["provider_name"], "SensitiveMarkerAdapter")
        self.assertEqual(chunk_log["sequence_id"], 0)
        self.assertIn("duration_ms", chunk_log)
        self.assertEqual(chunk_log["status"], "ok")

    def test_direct_logger_redacts_keys_bytes_and_sensitive_fields(self) -> None:
        self.logger.warning(
            "debug auth %s key=%s gkey=%s raw=%r",
            FAKE_BEARER,
            FAKE_API_KEY,
            FAKE_GOOGLE_KEY,
            AUDIO_MARKER,
        )
        output = self.handler.messages[-1]
        self.assertNotIn("fake-jwt-token-xyz12345", output)
        self.assertNotIn(FAKE_API_KEY, output)
        self.assertNotIn(FAKE_GOOGLE_KEY, output)
        self.assertNotIn("RAW_AUDIO_SECRET_PAYLOAD_MARKER_773", output)
        self.assertIn("[REDACTED]", output)

        sanitized = sanitize_log_fields(
            {
                "text": TRANSCRIPT_MARKER,
                "audio": AUDIO_MARKER,
                "api_key": FAKE_API_KEY,
                "provider_name": "SafeMock",
                "duration_ms": 1.23,
            }
        )
        self.assertEqual(sanitized["text"], "[REDACTED]")
        self.assertEqual(sanitized["audio"], "[REDACTED]")
        self.assertEqual(sanitized["api_key"], "[REDACTED]")
        self.assertEqual(sanitized["provider_name"], "SafeMock")
        self.assertEqual(sanitized["duration_ms"], 1.23)

        self.assertEqual(redact_text(f"token={FAKE_API_KEY}"), "[REDACTED]")
        log_stt_event(
            self.logger,
            logging.INFO,
            "manual_check",
            session_id="u@example.com",
            extra={"transcript": TRANSCRIPT_MARKER, "chunk": AUDIO_MARKER},
        )
        manual_line = self.handler.messages[-1]
        self.assertNotIn(TRANSCRIPT_MARKER, manual_line)
        self.assertNotIn("RAW_AUDIO_SECRET_PAYLOAD_MARKER_773", manual_line)
        self.assertNotIn("u@example.com", manual_line)


if __name__ == "__main__":
    unittest.main()
