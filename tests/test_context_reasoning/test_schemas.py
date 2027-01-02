"""
Tests for W3 Context & Reasoning data contracts and schemas.
"""

import unittest
from w3_context_reasoning.clock import frozen_time_context
from w3_context_reasoning.schemas import (
    ScreenContext,
    ContextItem,
    SourceReference,
    ReasoningRequest,
    ReasoningResult,
)


class TestSchemas(unittest.TestCase):

    def test_source_reference_creation_and_dict(self):
        ref = SourceReference(
            source_id="REF-101",
            title="Introduction to Algorithms",
            snippet="Sorting algorithms have lower bound O(n log n).",
            uri_or_path="textbook://algorithms.pdf",
            relevance_score=0.98,
            source_type="textbook",
        )
        self.assertEqual(ref.source_id, "REF-101")
        self.assertEqual(ref.relevance_score, 0.98)

        data = ref.to_dict()
        self.assertIsInstance(data, dict)
        self.assertEqual(data["source_id"], "REF-101")

        reconstructed = SourceReference.from_dict(data)
        self.assertEqual(reconstructed.source_id, ref.source_id)
        self.assertEqual(reconstructed.snippet, ref.snippet)

    def test_context_item_defaults_and_untrusted(self):
        item = ContextItem(item_id="CTX-01", content="User asked for help with queues.")
        self.assertEqual(item.item_id, "CTX-01")
        self.assertEqual(item.category, "conversation_history")
        self.assertTrue(item.untrusted, "ContextItem must be untrusted by default.")
        self.assertIsNotNone(item.timestamp)

        data = item.to_dict()
        reconstructed = ContextItem.from_dict(data)
        self.assertEqual(reconstructed.item_id, item.item_id)
        self.assertTrue(reconstructed.untrusted)

    def test_screen_context_safe_defaults(self):
        sc = ScreenContext()
        self.assertFalse(sc.capture_enabled, "capture_enabled MUST default to False.")
        self.assertTrue(sc.synthetic, "synthetic flag MUST default to True for mock context.")
        self.assertIsNone(sc.frame_id)

        data = sc.to_dict()
        reconstructed = ScreenContext.from_dict(data)
        self.assertFalse(reconstructed.capture_enabled)
        self.assertTrue(reconstructed.synthetic)

    def test_reasoning_request_serialization_roundtrip(self):
        ref = SourceReference(source_id="R1", title="Title", snippet="Snippet")
        ctx = ContextItem(item_id="C1", content="Content")
        screen = ScreenContext(frame_id="F1", synthetic=True)

        req = ReasoningRequest(
            request_id="REQ-001",
            session_id="SESS-100",
            user_query="How does quicksort work?",
            screen_context=screen,
            context_items=[ctx],
            source_references=[ref],
            prompt_version="v1",
            parameters={"temperature": 0.0},
        )

        data = req.to_dict()
        self.assertEqual(data["request_id"], "REQ-001")
        self.assertEqual(len(data["source_references"]), 1)
        self.assertEqual(len(data["context_items"]), 1)
        self.assertIsNotNone(data["screen_context"])

        reconstructed = ReasoningRequest.from_dict(data)
        self.assertEqual(reconstructed.request_id, req.request_id)
        self.assertEqual(reconstructed.user_query, req.user_query)
        self.assertEqual(reconstructed.source_references[0].source_id, "R1")
        self.assertEqual(reconstructed.context_items[0].item_id, "C1")
        self.assertEqual(reconstructed.screen_context.frame_id, "F1")

    def test_reasoning_result_serialization_roundtrip(self):
        result = ReasoningResult(
            result_id="RES-001",
            request_id="REQ-001",
            status="success",
            response_text="Quicksort is a divide and conquer algorithm.",
            grounded_sources=["R1"],
            confidence_score=0.95,
            intent="explain_concept",
            reasoning_steps=["Step 1", "Step 2"],
            prompt_version="v1",
        )
        data = result.to_dict()
        self.assertEqual(data["result_id"], "RES-001")
        self.assertEqual(data["grounded_sources"], ["R1"])

        reconstructed = ReasoningResult.from_dict(data)
        self.assertEqual(reconstructed.result_id, result.result_id)
        self.assertEqual(reconstructed.status, "success")
        self.assertEqual(reconstructed.confidence_score, 0.95)

    def test_from_dict_rejects_non_dict_inputs(self):
        for cls in (SourceReference, ContextItem, ScreenContext, ReasoningRequest, ReasoningResult):
            for bad in (None, "str", 123, [], True):
                with self.subTest(schema=cls.__name__, bad=bad):
                    with self.assertRaises(TypeError):
                        cls.from_dict(bad)  # type: ignore[arg-type]

    def test_unsafe_boolean_coercion_rejected(self):
        for bad_bool in ("false", "true", "0", "1", 0, 1, None, []):
            with self.subTest(field="untrusted", bad_bool=bad_bool):
                with self.assertRaises(TypeError):
                    ContextItem.from_dict({"item_id": "C1", "content": "hi", "untrusted": bad_bool})
            with self.subTest(field="capture_enabled", bad_bool=bad_bool):
                with self.assertRaises(TypeError):
                    ScreenContext.from_dict({"capture_enabled": bad_bool})
            with self.subTest(field="synthetic", bad_bool=bad_bool):
                with self.assertRaises(TypeError):
                    ScreenContext.from_dict({"synthetic": bad_bool})

    def test_numeric_fields_reject_bool_strings_and_non_finite(self):
        for bad_type in (True, False, "0.5", None, []):
            with self.subTest(field="relevance_score", bad_type=bad_type):
                with self.assertRaises(TypeError):
                    SourceReference.from_dict(
                        {"source_id": "R1", "title": "T", "snippet": "S", "relevance_score": bad_type}
                    )
            with self.subTest(field="confidence_score", bad_type=bad_type):
                with self.assertRaises(TypeError):
                    ReasoningResult.from_dict(
                        {"result_id": "RS1", "request_id": "RQ1", "status": "success", "response_text": "ok", "confidence_score": bad_type}
                    )

        for non_finite in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(field="relevance_score", non_finite=non_finite):
                with self.assertRaises(ValueError):
                    SourceReference.from_dict(
                        {"source_id": "R1", "title": "T", "snippet": "S", "relevance_score": non_finite}
                    )
            with self.subTest(field="confidence_score", non_finite=non_finite):
                with self.assertRaises(ValueError):
                    ReasoningResult.from_dict(
                        {"result_id": "RS1", "request_id": "RQ1", "status": "success", "response_text": "ok", "confidence_score": non_finite}
                    )

    def test_malformed_nested_and_optional_fields_rejected(self):
        # screen_context malformed non-None values
        for bad_screen in ({}, [], "bad", False, 0):
            with self.subTest(bad_screen=bad_screen):
                if bad_screen == {}:
                    obj = ReasoningRequest.from_dict(
                        {"request_id": "R", "session_id": "S", "user_query": "Q", "screen_context": bad_screen}
                    )
                    self.assertIsNotNone(obj.screen_context)
                else:
                    with self.assertRaises(TypeError):
                        ReasoningRequest.from_dict(
                            {"request_id": "R", "session_id": "S", "user_query": "Q", "screen_context": bad_screen}
                        )

        # context_items / source_references must be lists of dicts
        for bad_list in (None, "bad", {}, 123, ["not-a-dict"], [123]):
            with self.subTest(bad_list=bad_list):
                with self.assertRaises(TypeError):
                    ReasoningRequest.from_dict(
                        {"request_id": "R", "session_id": "S", "user_query": "Q", "context_items": bad_list}
                    )
                with self.assertRaises(TypeError):
                    ReasoningRequest.from_dict(
                        {"request_id": "R", "session_id": "S", "user_query": "Q", "source_references": bad_list}
                    )

        # metadata / parameters must be dicts
        with self.assertRaises(TypeError):
            ContextItem.from_dict({"item_id": "C1", "content": "hi", "metadata": None})
        with self.assertRaises(TypeError):
            ScreenContext.from_dict({"metadata": ["not", "dict"]})
        with self.assertRaises(TypeError):
            ReasoningRequest.from_dict({"request_id": "R", "session_id": "S", "user_query": "Q", "parameters": "bad"})

        # optional str fields must be str or None
        with self.assertRaises(TypeError):
            SourceReference.from_dict({"source_id": "R1", "title": "T", "snippet": "S", "uri_or_path": 42})
        with self.assertRaises(TypeError):
            ScreenContext.from_dict({"frame_id": 123})
        with self.assertRaises(TypeError):
            ScreenContext.from_dict({"ocr_extracted_text": ["line1"]})
        with self.assertRaises(TypeError):
            ScreenContext.from_dict({"active_window_title": True})

        # list of str fields on ReasoningResult
        with self.assertRaises(TypeError):
            ReasoningResult.from_dict({"result_id": "RS", "request_id": "RQ", "grounded_sources": "R1"})
        with self.assertRaises(TypeError):
            ReasoningResult.from_dict({"result_id": "RS", "request_id": "RQ", "grounded_sources": [123]})
        with self.assertRaises(TypeError):
            ReasoningResult.from_dict({"result_id": "RS", "request_id": "RQ", "reasoning_steps": [None]})

    def test_timestamp_none_uses_clock_and_wrong_type_raises(self):
        frozen_ts = "2026-10-28T12:00:00+00:00"
        with frozen_time_context(frozen_ts):
            item = ContextItem.from_dict({"item_id": "C1", "content": "hi", "timestamp": None})
            res = ReasoningResult.from_dict(
                {"result_id": "RS1", "request_id": "RQ1", "status": "success", "response_text": "ok", "created_at": None}
            )
            self.assertEqual(item.timestamp, frozen_ts)
            self.assertEqual(res.created_at, frozen_ts)

        with self.assertRaises(TypeError):
            ContextItem.from_dict({"item_id": "C1", "content": "hi", "timestamp": 12345})
        with self.assertRaises(TypeError):
            ReasoningResult.from_dict(
                {"result_id": "RS1", "request_id": "RQ1", "status": "success", "response_text": "ok", "created_at": 12345}
            )

    def test_defensive_copy_on_serialization_and_deserialization(self):
        raw = {
            "request_id": "REQ-COPY",
            "session_id": "SESS-COPY",
            "user_query": "Q",
            "parameters": {"nested": {"k": "v"}},
        }
        req = ReasoningRequest.from_dict(raw)
        raw["parameters"]["nested"]["k"] = "mutated"
        self.assertEqual(req.parameters["nested"]["k"], "v")

        out = req.to_dict()
        out["parameters"]["nested"]["k"] = "mutated-again"
        self.assertEqual(req.parameters["nested"]["k"], "v")


if __name__ == "__main__":
    unittest.main()
