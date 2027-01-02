"""
Unit tests for Bounded Context Builder (Phase 7C).

Verifies:
- Recency selection.
- Relevance ranking.
- Token budget enforcement.
- Stale context filtering.
- Duplicate removal.
- Empty context handling.
- Oversized context handling.
"""

import unittest
from datetime import datetime, timezone, timedelta
from w3_context_reasoning.schemas import ContextItem, SourceReference, ScreenContext
from w3_context_reasoning.context_builder import (
    ContextBuilder,
    ContextBuilderConfig,
    BuiltContext,
)


class TestContextBuilder(unittest.TestCase):

    def setUp(self):
        self.now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.config = ContextBuilderConfig(
            max_token_budget=200,
            max_context_entries=3,
            recency_threshold_seconds=3600.0,
            relevance_threshold=0.20,
            stale_context_threshold_seconds=7200.0,
            approx_chars_per_token=4.0,
        )
        self.builder = ContextBuilder(config=self.config)

    def test_empty_context_handling(self):
        """Builder handles completely empty context inputs safely."""
        built = self.builder.build_context(
            user_query="What is a binary tree?",
            context_items=[],
            source_references=[],
            screen_context=None,
            current_time=self.now,
        )
        self.assertIsInstance(built, BuiltContext)
        self.assertEqual(len(built.selected_context_items), 0)
        self.assertEqual(len(built.selected_source_references), 0)
        self.assertIsNone(built.screen_context)
        self.assertEqual(built.total_approx_tokens, 0)
        self.assertEqual(built.dropped_items_count, 0)

    def test_stale_context_filtering(self):
        """Context items older than stale_context_threshold_seconds (2 hours) are discarded."""
        fresh_time = (self.now - timedelta(minutes=10)).isoformat()
        stale_time = (self.now - timedelta(hours=3)).isoformat()  # 3 hours old > 2 hours threshold

        items = [
            ContextItem(item_id="CTX-FRESH", content="Fresh discussion on tree balancing", timestamp=fresh_time),
            ContextItem(item_id="CTX-STALE", content="Very old discussion on arrays", timestamp=stale_time),
        ]

        built = self.builder.build_context(
            user_query="tree balancing",
            context_items=items,
            current_time=self.now,
        )

        selected_ids = [item.item_id for item in built.selected_context_items]
        self.assertIn("CTX-FRESH", selected_ids)
        self.assertNotIn("CTX-STALE", selected_ids)
        self.assertGreaterEqual(built.dropped_items_count, 1)

    def test_duplicate_removal(self):
        """Duplicate item IDs and identical content are deduplicated."""
        fresh_time = self.now.isoformat()
        items = [
            ContextItem(item_id="CTX-01", content="Student is enrolled in CS201", timestamp=fresh_time),
            ContextItem(item_id="CTX-01", content="Duplicate ID item", timestamp=fresh_time),
            ContextItem(item_id="CTX-02", content="Student is enrolled in CS201", timestamp=fresh_time),  # Duplicate content
            ContextItem(item_id="CTX-03", content="Distinct unique content", timestamp=fresh_time),
        ]

        sources = [
            SourceReference(source_id="REF-01", title="Title A", snippet="Snippet unique"),
            SourceReference(source_id="REF-01", title="Title A Dup ID", snippet="Snippet other"),
            SourceReference(source_id="REF-02", title="Title B", snippet="Snippet unique"),  # Duplicate snippet
        ]

        built = self.builder.build_context(
            user_query="enrolled CS201",
            context_items=items,
            source_references=sources,
            current_time=self.now,
        )

        self.assertEqual(len(built.selected_context_items), 2)
        self.assertEqual(len(built.selected_source_references), 1)
        self.assertGreaterEqual(built.dropped_items_count, 3)

    def test_relevance_ranking(self):
        """Higher relevance items and sources are ranked first."""
        fresh_time = self.now.isoformat()
        sources = [
            SourceReference(
                source_id="REF-LOW",
                title="Syllabus",
                snippet="General grading policies and academic honesty rules.",
                relevance_score=0.1,
            ),
            SourceReference(
                source_id="REF-HIGH",
                title="BST Chapter",
                snippet="Binary search tree search complexity is O(log n) in average case.",
                relevance_score=0.95,
            ),
        ]

        built = self.builder.build_context(
            user_query="What is binary search tree complexity?",
            source_references=sources,
            current_time=self.now,
        )

        self.assertEqual(len(built.selected_source_references), 1)
        self.assertEqual(built.selected_source_references[0].source_id, "REF-HIGH")

    def test_recency_selection(self):
        """Between similar items, more recent items receive higher rank."""
        recent_time = (self.now - timedelta(minutes=2)).isoformat()
        older_time = (self.now - timedelta(minutes=50)).isoformat()

        items = [
            ContextItem(
                item_id="CTX-OLDER",
                content="User asked question about sorting algorithms",
                timestamp=older_time,
            ),
            ContextItem(
                item_id="CTX-RECENT",
                content="User asked question about sorting algorithms",
                timestamp=recent_time,
            ),
        ]

        # Use distinct contents so they aren't deduplicated
        items[0].content = "User asked about sorting algorithms and quicksort partition."
        items[1].content = "User asked about sorting algorithms and mergesort divide."

        # Configure small budget allowing only 1 item
        small_cfg = ContextBuilderConfig(max_token_budget=30, max_context_entries=1)
        builder = ContextBuilder(config=small_cfg)

        built = builder.build_context(
            user_query="sorting algorithms",
            context_items=items,
            current_time=self.now,
        )

        self.assertEqual(len(built.selected_context_items), 1)
        self.assertEqual(built.selected_context_items[0].item_id, "CTX-RECENT")

    def test_token_budget_enforcement(self):
        """Items that would exceed max_token_budget are dropped."""
        # 100 characters = ~25 tokens
        # Config max_token_budget = 40 tokens
        strict_config = ContextBuilderConfig(max_token_budget=40, approx_chars_per_token=4.0)
        builder = ContextBuilder(config=strict_config)

        sources = [
            SourceReference(
                source_id="REF-1",
                title="Reference 1",
                snippet="A" * 80,  # ~20 tokens
                relevance_score=0.9,
            ),
            SourceReference(
                source_id="REF-2",
                title="Reference 2",
                snippet="B" * 80,  # ~20 tokens
                relevance_score=0.85,
            ),
            SourceReference(
                source_id="REF-3",
                title="Reference 3",
                snippet="C" * 80,  # ~20 tokens
                relevance_score=0.80,
            ),
        ]

        built = builder.build_context(
            user_query="test query",
            source_references=sources,
            current_time=self.now,
        )

        self.assertLessEqual(built.total_approx_tokens, strict_config.max_token_budget)
        self.assertLess(len(built.selected_source_references), len(sources))
        self.assertGreater(built.dropped_items_count, 0)

    def test_oversized_context_handling(self):
        """Oversized lists of hundreds of items are safely truncated within limits without crashing."""
        many_items = [
            ContextItem(
                item_id=f"CTX-MASSIVE-{i}",
                content=f"Context entry number {i} discussing academic material in detail.",
                timestamp=self.now.isoformat(),
            )
            for i in range(100)
        ]

        built = self.builder.build_context(
            user_query="academic material",
            context_items=many_items,
            current_time=self.now,
        )

        self.assertLessEqual(len(built.selected_context_items), self.config.max_context_entries)
        self.assertLessEqual(built.total_approx_tokens, self.config.max_token_budget)
        self.assertGreater(built.dropped_items_count, 90)

    def test_invalid_context_builder_config_rejected(self):
        """ContextBuilderConfig rejects negative/zero/bool/non-finite bounds and bad from_dict inputs."""
        invalid_kwargs = [
            {"max_token_budget": -1},
            {"max_token_budget": True},
            {"max_context_entries": -1},
            {"max_context_entries": False},
            {"recency_threshold_seconds": 0.0},
            {"recency_threshold_seconds": -10.0},
            {"recency_threshold_seconds": float("nan")},
            {"relevance_threshold": -0.1},
            {"relevance_threshold": 1.1},
            {"relevance_threshold": True},
            {"stale_context_threshold_seconds": -1.0},
            {"stale_context_threshold_seconds": float("inf")},
            {"approx_chars_per_token": 0.0},
            {"approx_chars_per_token": -4.0},
        ]
        for kw in invalid_kwargs:
            with self.subTest(kw=kw):
                with self.assertRaises(ValueError):
                    ContextBuilderConfig(**kw)

        with self.assertRaises(TypeError):
            ContextBuilderConfig.from_dict("not-a-dict")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ContextBuilderConfig.from_dict({"max_token_budget": "100"})
        with self.assertRaises(TypeError):
            ContextBuilder(config="not-a-config")  # type: ignore[arg-type]

    def test_invalid_and_missing_timestamp_handling(self):
        """Missing, date-only, and malformed timestamps are handled safely with neutral recency."""
        for bad_ts in ("", "   ", "not-a-timestamp", "2026-01-01", None):
            with self.subTest(bad_ts=bad_ts):
                self.assertFalse(self.builder.is_stale(bad_ts, self.now))  # type: ignore[arg-type]
                self.assertEqual(self.builder.compute_recency_score(bad_ts, self.now), 0.5)  # type: ignore[arg-type]

        item = ContextItem(item_id="CTX-BAD-TS", content="binary trees overview", timestamp="bad-ts")
        built = self.builder.build_context(
            user_query="binary trees",
            context_items=[item],
            current_time=self.now,
        )
        self.assertEqual([i.item_id for i in built.selected_context_items], ["CTX-BAD-TS"])
        self.assertTrue(any("missing or invalid timestamp" in line for line in built.audit_log))

    def test_future_timestamp_handling(self):
        """Future timestamps are never marked stale and clamp recency score to 1.0."""
        future_ts = (self.now + timedelta(hours=2)).isoformat()
        self.assertFalse(self.builder.is_stale(future_ts, self.now))
        self.assertEqual(self.builder.compute_recency_score(future_ts, self.now), 1.0)

        item = ContextItem(item_id="CTX-FUTURE", content="binary search tree future note", timestamp=future_ts)
        built = self.builder.build_context(
            user_query="binary search tree",
            context_items=[item],
            current_time=self.now,
        )
        self.assertEqual([i.item_id for i in built.selected_context_items], ["CTX-FUTURE"])
        self.assertTrue(any("future timestamp" in line for line in built.audit_log))

    def test_exact_stale_threshold_boundary(self):
        """Age == stale_context_threshold_seconds is retained; 1 second older is discarded."""
        exact_boundary = (self.now - timedelta(seconds=self.config.stale_context_threshold_seconds)).isoformat()
        past_boundary = (self.now - timedelta(seconds=self.config.stale_context_threshold_seconds + 1)).isoformat()

        self.assertFalse(self.builder.is_stale(exact_boundary, self.now))
        self.assertTrue(self.builder.is_stale(past_boundary, self.now))

        items = [
            ContextItem(item_id="CTX-AT-LIMIT", content="binary tree traversal limit", timestamp=exact_boundary),
            ContextItem(item_id="CTX-PAST-LIMIT", content="binary tree traversal expired", timestamp=past_boundary),
        ]
        built = self.builder.build_context(
            user_query="binary tree traversal",
            context_items=items,
            current_time=self.now,
        )
        selected_ids = [i.item_id for i in built.selected_context_items]
        self.assertIn("CTX-AT-LIMIT", selected_ids)
        self.assertNotIn("CTX-PAST-LIMIT", selected_ids)

    def test_token_budget_exact_and_zero_boundaries(self):
        """Items fitting exactly are included; 1 char over or zero budget drops cleanly."""
        builder = ContextBuilder(
            config=ContextBuilderConfig(max_token_budget=10, approx_chars_per_token=4.0)
        )
        exact_item = ContextItem(
            item_id="CTX-EXACT",
            content="a" * 40,  # exactly 10 tokens
            timestamp=self.now.isoformat(),
            category="student_profile",
        )
        built_exact = builder.build_context(
            user_query="query",
            context_items=[exact_item],
            current_time=self.now,
        )
        self.assertEqual(built_exact.total_approx_tokens, 10)
        self.assertEqual(len(built_exact.selected_context_items), 1)

        over_item = ContextItem(
            item_id="CTX-OVER",
            content="a" * 41,  # ceil(41/4) = 11 tokens > 10
            timestamp=self.now.isoformat(),
            category="student_profile",
        )
        built_over = builder.build_context(
            user_query="query",
            context_items=[over_item],
            current_time=self.now,
        )
        self.assertEqual(built_over.total_approx_tokens, 0)
        self.assertEqual(len(built_over.selected_context_items), 0)

        zero_builder = ContextBuilder(config=ContextBuilderConfig(max_token_budget=0))
        built_zero = zero_builder.build_context(
            user_query="query",
            context_items=[exact_item],
            screen_context=ScreenContext(
                capture_enabled=True, synthetic=True, frame_id="F1", ocr_extracted_text="slide text"
            ),
            current_time=self.now,
        )
        self.assertEqual(built_zero.total_approx_tokens, 0)
        self.assertIsNone(built_zero.screen_context)
        self.assertEqual(len(built_zero.selected_context_items), 0)
        self.assertGreaterEqual(built_zero.dropped_items_count, 2)

    def test_deterministic_tie_breaking_independent_of_input_order(self):
        """Equal-score items and sources sort deterministically by ID."""
        ts = self.now.isoformat()
        items_a = [
            ContextItem(item_id="CTX-B", content="binary search beta", timestamp=ts),
            ContextItem(item_id="CTX-A", content="binary search alpha", timestamp=ts),
        ]
        items_b = list(reversed(items_a))
        built_a = self.builder.build_context("binary search", context_items=items_a, current_time=self.now)
        built_b = self.builder.build_context("binary search", context_items=items_b, current_time=self.now)
        self.assertEqual(
            [i.item_id for i in built_a.selected_context_items],
            ["CTX-A", "CTX-B"],
        )
        self.assertEqual(
            [i.item_id for i in built_a.selected_context_items],
            [i.item_id for i in built_b.selected_context_items],
        )


if __name__ == "__main__":
    unittest.main()
