"""
Tests for W3 validation layer and error handling.
"""

import unittest
from w3_context_reasoning.schemas import (
    ScreenContext,
    ContextItem,
    SourceReference,
    ReasoningRequest,
    ReasoningResult,
)
from w3_context_reasoning.validation import (
    ValidationError,
    InvalidRequestError,
    InvalidResultError,
    GroundingError,
    ALLOWED_SOURCE_TYPES,
    validate_request,
    validate_result,
)


class TestValidation(unittest.TestCase):

    def setUp(self):
        self.valid_ref = SourceReference(
            source_id="REF-1",
            title="DSA Book",
            snippet="Binary search requires a sorted array.",
            relevance_score=0.9,
        )
        self.valid_ctx = ContextItem(item_id="CTX-1", content="Prior query was about arrays.")
        self.valid_request = ReasoningRequest(
            request_id="REQ-VALID-01",
            session_id="SESS-01",
            user_query="Can I use binary search on an unsorted list?",
            screen_context=ScreenContext(capture_enabled=False, synthetic=True),
            context_items=[self.valid_ctx],
            source_references=[self.valid_ref],
            prompt_version="v1",
        )

    def test_valid_request_passes(self):
        try:
            validate_request(self.valid_request)
        except ValidationError as e:
            self.fail(f"validate_request raised unexpected ValidationError: {e}")

    def test_empty_request_id_raises(self):
        self.valid_request.request_id = ""
        with self.assertRaises(InvalidRequestError) as ctx:
            validate_request(self.valid_request)
        self.assertIn("request_id", str(ctx.exception))

    def test_empty_user_query_raises(self):
        self.valid_request.user_query = "   "
        with self.assertRaises(InvalidRequestError) as ctx:
            validate_request(self.valid_request)
        self.assertIn("user_query", str(ctx.exception))

    def test_invalid_source_relevance_score_raises(self):
        bad_ref = SourceReference(
            source_id="R-BAD",
            title="Bad Ref",
            snippet="Snippet",
            relevance_score=1.5,  # Out of range 0.0 - 1.0
        )
        self.valid_request.source_references = [bad_ref]
        with self.assertRaises(InvalidRequestError) as ctx:
            validate_request(self.valid_request)
        self.assertIn("relevance_score", str(ctx.exception))

    def test_live_screen_capture_prohibited_in_mock(self):
        live_screen = ScreenContext(capture_enabled=True, synthetic=False)
        self.valid_request.screen_context = live_screen
        with self.assertRaises(InvalidRequestError) as ctx:
            validate_request(self.valid_request)
        self.assertIn("Live screen capture is not permitted", str(ctx.exception))

    def test_valid_result_passes(self):
        result = ReasoningResult(
            result_id="RES-01",
            request_id="REQ-VALID-01",
            status="success",
            response_text="No, binary search requires sorted data.",
            grounded_sources=["REF-1"],
            confidence_score=0.95,
        )
        try:
            validate_result(result, original_request=self.valid_request)
        except ValidationError as e:
            self.fail(f"validate_result raised unexpected ValidationError: {e}")

    def test_invalid_status_raises(self):
        result = ReasoningResult(
            result_id="RES-01",
            request_id="REQ-VALID-01",
            status="unknown_status",
            response_text="Some text",
        )
        with self.assertRaises(InvalidResultError) as ctx:
            validate_result(result)
        self.assertIn("status", str(ctx.exception))

    def test_invalid_confidence_raises(self):
        result = ReasoningResult(
            result_id="RES-01",
            request_id="REQ-VALID-01",
            status="success",
            response_text="Some text",
            confidence_score=1.2,
        )
        with self.assertRaises(InvalidResultError) as ctx:
            validate_result(result)
        self.assertIn("confidence_score", str(ctx.exception))

    def test_empty_response_text_on_success_raises(self):
        result = ReasoningResult(
            result_id="RES-01",
            request_id="REQ-VALID-01",
            status="success",
            response_text="",
        )
        with self.assertRaises(InvalidResultError) as ctx:
            validate_result(result)
        self.assertIn("response_text", str(ctx.exception))

    def test_request_id_mismatch_raises(self):
        result = ReasoningResult(
            result_id="RES-01",
            request_id="REQ-MISMATCH-99",
            status="success",
            response_text="Valid text",
        )
        with self.assertRaises(InvalidResultError) as ctx:
            validate_result(result, original_request=self.valid_request)
        self.assertIn("does not match", str(ctx.exception))

    def test_ungrounded_source_raises_grounding_error(self):
        result = ReasoningResult(
            result_id="RES-01",
            request_id="REQ-VALID-01",
            status="success",
            response_text="Hallucinated fact.",
            grounded_sources=["REF-HALLUCINATED-999"],  # Not in valid_request
            confidence_score=0.9,
        )
        with self.assertRaises(GroundingError) as ctx:
            validate_result(result, original_request=self.valid_request)
        self.assertIn("not in the request's supplied source references", str(ctx.exception))

    def test_non_schema_request_and_result_rejected(self):
        with self.assertRaises(InvalidRequestError):
            validate_request({"request_id": "REQ"})  # type: ignore[arg-type]
        with self.assertRaises(InvalidResultError):
            validate_result({"result_id": "RES"})  # type: ignore[arg-type]
        result = ReasoningResult(
            result_id="RES-01",
            request_id="REQ-VALID-01",
            status="success",
            response_text="ok",
        )
        with self.assertRaises(InvalidRequestError):
            validate_result(result, original_request="not-a-request")  # type: ignore[arg-type]

    def test_wrong_types_and_whitespace_on_request_fields(self):
        for field_name, bad_val in (
            ("request_id", 123),
            ("session_id", "   "),
            ("user_query", None),
            ("prompt_version", "  "),
            ("parameters", "not-a-dict"),
            ("context_items", "not-a-list"),
            ("source_references", ()),
        ):
            with self.subTest(field_name=field_name, bad_val=bad_val):
                req = ReasoningRequest(
                    request_id="REQ-VALID-01",
                    session_id="SESS-01",
                    user_query="What is BST?",
                    prompt_version="v1",
                )
                setattr(req, field_name, bad_val)
                with self.assertRaises(InvalidRequestError):
                    validate_request(req)

    def test_source_type_and_uri_validation(self):
        for src_type in sorted(ALLOWED_SOURCE_TYPES):
            with self.subTest(valid_source_type=src_type):
                self.valid_request.source_references = [
                    SourceReference(source_id="R1", title="T", snippet="S", source_type=src_type)
                ]
                validate_request(self.valid_request)

        for bad_type in ("wikipedia", "", "   ", 123):
            with self.subTest(invalid_source_type=bad_type):
                self.valid_request.source_references = [
                    SourceReference(source_id="R1", title="T", snippet="S", source_type=bad_type)  # type: ignore[arg-type]
                ]
                with self.assertRaises(InvalidRequestError):
                    validate_request(self.valid_request)

        for bad_uri in ("", "   ", 42):
            with self.subTest(invalid_uri=bad_uri):
                self.valid_request.source_references = [
                    SourceReference(source_id="R1", title="T", snippet="S", uri_or_path=bad_uri)  # type: ignore[arg-type]
                ]
                with self.assertRaises(InvalidRequestError):
                    validate_request(self.valid_request)

    def test_numeric_bool_and_non_finite_scores_rejected(self):
        for bad_score in (True, False, "0.5", -0.01, 1.01, float("nan"), float("inf"), float("-inf")):
            with self.subTest(relevance_score=bad_score):
                self.valid_request.source_references = [
                    SourceReference(source_id="R1", title="T", snippet="S", relevance_score=bad_score)  # type: ignore[arg-type]
                ]
                with self.assertRaises(InvalidRequestError):
                    validate_request(self.valid_request)

            with self.subTest(confidence_score=bad_score):
                res = ReasoningResult(
                    result_id="RES-01",
                    request_id="REQ-VALID-01",
                    status="success",
                    response_text="ok",
                    confidence_score=bad_score,  # type: ignore[arg-type]
                )
                with self.assertRaises(InvalidResultError):
                    validate_result(res)

        # Boundaries 0.0 and 1.0 are valid
        for edge in (0.0, 1.0, 0, 1):
            res = ReasoningResult(
                result_id="RES-01",
                request_id="REQ-VALID-01",
                status="success",
                response_text="ok",
                confidence_score=edge,
            )
            validate_result(res)

    def test_timestamp_format_and_timezone_validation(self):
        for bad_ts in ("", "   ", "not-a-timestamp", "2026-10-28", "2026-10-28T12:00:00", 12345, None):
            with self.subTest(context_timestamp=bad_ts):
                self.valid_request.context_items = [
                    ContextItem(item_id="C1", content="hello", timestamp=bad_ts)  # type: ignore[arg-type]
                ]
                with self.assertRaises(InvalidRequestError):
                    validate_request(self.valid_request)

            with self.subTest(result_created_at=bad_ts):
                res = ReasoningResult(
                    result_id="RES-01",
                    request_id="REQ-VALID-01",
                    status="success",
                    response_text="ok",
                    created_at=bad_ts,  # type: ignore[arg-type]
                )
                with self.assertRaises(InvalidResultError):
                    validate_result(res)

        for good_ts in ("2026-10-28T12:00:00Z", "2026-10-28T12:00:00+00:00", "2026-10-28T17:30:00+05:30"):
            with self.subTest(good_ts=good_ts):
                self.valid_request.context_items = [
                    ContextItem(item_id="C1", content="hello", timestamp=good_ts)
                ]
                self.valid_request.screen_context = ScreenContext(
                    capture_enabled=False, synthetic=True, frame_id="F1", timestamp=good_ts
                )
                validate_request(self.valid_request)
                res = ReasoningResult(
                    result_id="RES-01",
                    request_id="REQ-VALID-01",
                    status="success",
                    response_text="ok",
                    created_at=good_ts,
                )
                validate_result(res, original_request=self.valid_request)

    def test_screen_context_and_context_item_field_types(self):
        with self.assertRaises(InvalidRequestError):
            self.valid_request.screen_context = ScreenContext(frame_id="   ")
            validate_request(self.valid_request)

        with self.assertRaises(InvalidRequestError):
            self.valid_request.screen_context = ScreenContext(capture_enabled="false")  # type: ignore[arg-type]
            validate_request(self.valid_request)

        self.valid_request.screen_context = ScreenContext(metadata="not-dict")  # type: ignore[arg-type]
        with self.assertRaises(InvalidRequestError):
            validate_request(self.valid_request)

        self.valid_request.screen_context = ScreenContext()
        self.valid_request.context_items = [ContextItem(item_id="C1", content="hello", category="  ")]
        with self.assertRaises(InvalidRequestError):
            validate_request(self.valid_request)

        self.valid_request.context_items = [ContextItem(item_id="C1", content="hello", untrusted="true")]  # type: ignore[arg-type]
        with self.assertRaises(InvalidRequestError):
            validate_request(self.valid_request)

    def test_result_field_types_and_prompt_version_mismatch(self):
        base = dict(
            result_id="RES-01",
            request_id="REQ-VALID-01",
            status="success",
            response_text="Valid text",
            grounded_sources=["REF-1"],
            confidence_score=0.9,
            intent="explain_concept",
            reasoning_steps=["Step 1"],
            prompt_version="v1",
        )
        for field_name, bad_val in (
            ("result_id", "  "),
            ("status", 123),
            ("response_text", 42),
            ("grounded_sources", "REF-1"),
            ("grounded_sources", [""]),
            ("grounded_sources", [123]),
            ("intent", "   "),
            ("reasoning_steps", "Step 1"),
            ("reasoning_steps", [99]),
            ("prompt_version", " "),
        ):
            with self.subTest(field_name=field_name, bad_val=bad_val):
                kwargs = dict(base)
                kwargs[field_name] = bad_val
                with self.assertRaises(InvalidResultError):
                    validate_result(ReasoningResult(**kwargs))  # type: ignore[arg-type]

        # prompt_version mismatch against original_request
        mismatched = ReasoningResult(**{**base, "prompt_version": "v2"})
        with self.assertRaises(InvalidResultError) as ctx:
            validate_result(mismatched, original_request=self.valid_request)
        self.assertIn("prompt_version", str(ctx.exception))

        # Grounding against screen_context.frame_id is allowed
        self.valid_request.screen_context = ScreenContext(frame_id="SYNTH-F1", synthetic=True)
        frame_grounded = ReasoningResult(**{**base, "grounded_sources": ["SYNTH-F1"]})
        validate_result(frame_grounded, original_request=self.valid_request)


if __name__ == "__main__":
    unittest.main()
