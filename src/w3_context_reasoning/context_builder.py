"""
Bounded Context Builder for W3 Context & Reasoning.

Collects, filters, ranks, and budgets context items, source references, and
screen context. Enforces recency, relevance, deduplication, stale data removal,
and strict token budget limits.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from .schemas import ContextItem, SourceReference, ScreenContext
from .clock import get_current_time


STOPWORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but",
    "by", "can", "could", "did", "do", "does", "doing", "down", "during", "each", "few", "for",
    "from", "further", "had", "has", "have", "having", "he", "her", "here", "hers", "herself",
    "him", "himself", "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself", "just",
    "me", "more", "most", "my", "myself", "no", "nor", "not", "now", "of", "off", "on", "once",
    "only", "or", "other", "our", "ours", "ourselves", "out", "over", "own", "s", "same", "she",
    "should", "so", "some", "such", "t", "than", "that", "the", "their", "theirs", "them",
    "themselves", "then", "there", "these", "they", "this", "those", "through", "to", "too",
    "under", "until", "up", "very", "was", "we", "were", "what", "when", "where", "which",
    "while", "who", "whom", "why", "will", "with", "would", "you", "your", "yours", "yourself",
}


def tokenize_text(text: str) -> Set[str]:
    """Tokenizes text into lowercase alphanumeric words, filtering stopwords."""
    words = re.findall(r"[a-zA-Z0-9_]+", text.lower())
    return {w for w in words if w not in STOPWORDS and len(w) > 1}


@dataclass
class ContextBuilderConfig:
    """
    Configuration options for the Bounded Context Builder.
    """
    max_token_budget: int = 1500
    max_context_entries: int = 10
    recency_threshold_seconds: float = 3600.0  # 1 hour
    relevance_threshold: float = 0.20  # Minimum relevance score
    stale_context_threshold_seconds: float = 7200.0  # 2 hours (stale data discarded)
    approx_chars_per_token: float = 4.0

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validates all configuration types and numeric bounds."""
        for int_field in ("max_token_budget", "max_context_entries"):
            val = getattr(self, int_field)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(
                    f"ContextBuilderConfig '{int_field}' must be a non-negative int (not bool), got {val!r}."
                )

        for pos_field in ("recency_threshold_seconds", "approx_chars_per_token"):
            val = getattr(self, pos_field)
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val <= 0.0:
                raise ValueError(
                    f"ContextBuilderConfig '{pos_field}' must be a finite positive number (not bool), got {val!r}."
                )

        stale = self.stale_context_threshold_seconds
        if isinstance(stale, bool) or not isinstance(stale, (int, float)) or not math.isfinite(stale) or stale < 0.0:
            raise ValueError(
                "ContextBuilderConfig 'stale_context_threshold_seconds' must be a finite non-negative number "
                f"(not bool), got {stale!r}."
            )

        rel = self.relevance_threshold
        if (
            isinstance(rel, bool)
            or not isinstance(rel, (int, float))
            or not math.isfinite(rel)
            or not (0.0 <= rel <= 1.0)
        ):
            raise ValueError(
                "ContextBuilderConfig 'relevance_threshold' must be a finite number in [0.0, 1.0] "
                f"(not bool), got {rel!r}."
            )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ContextBuilderConfig:
        if not isinstance(data, dict):
            raise TypeError(f"ContextBuilderConfig data must be a dict, got {type(data).__name__}.")

        def _req_int(name: str, default: int) -> int:
            raw = data[name] if name in data else default
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError(f"ContextBuilderConfig '{name}' must be an int (not bool), got {raw!r}.")
            return raw

        def _req_float(name: str, default: float) -> float:
            raw = data[name] if name in data else default
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ValueError(f"ContextBuilderConfig '{name}' must be numeric (not bool), got {raw!r}.")
            return float(raw)

        return cls(
            max_token_budget=_req_int("max_token_budget", 1500),
            max_context_entries=_req_int("max_context_entries", 10),
            recency_threshold_seconds=_req_float("recency_threshold_seconds", 3600.0),
            relevance_threshold=_req_float("relevance_threshold", 0.20),
            stale_context_threshold_seconds=_req_float("stale_context_threshold_seconds", 7200.0),
            approx_chars_per_token=_req_float("approx_chars_per_token", 4.0),
        )


@dataclass
class BuiltContext:
    """
    Bounded and ranked context assembled by ContextBuilder.
    """
    selected_context_items: List[ContextItem] = field(default_factory=list)
    selected_source_references: List[SourceReference] = field(default_factory=list)
    screen_context: Optional[ScreenContext] = None
    total_approx_tokens: int = 0
    dropped_items_count: int = 0
    audit_log: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "selected_context_items": [item.to_dict() for item in self.selected_context_items],
            "selected_source_references": [ref.to_dict() for ref in self.selected_source_references],
            "screen_context": self.screen_context.to_dict() if self.screen_context else None,
            "total_approx_tokens": self.total_approx_tokens,
            "dropped_items_count": self.dropped_items_count,
            "audit_log": list(self.audit_log),
        }


class ContextBuilder:
    """
    Selects, deduplicates, scores, and bounds context inputs within a strict token budget.
    """

    def __init__(self, config: Optional[ContextBuilderConfig] = None):
        self.config = config if config is not None else ContextBuilderConfig()
        if not isinstance(self.config, ContextBuilderConfig):
            raise TypeError(
                f"config must be a ContextBuilderConfig instance, got {type(self.config).__name__}."
            )
        self.config.validate()

    def approximate_tokens(self, text: str) -> int:
        """
        Approximates token count based on character length.
        Deterministic rule: ceil(len(text) / approx_chars_per_token).
        """
        if not text:
            return 0
        self.config.validate()
        return max(1, math.ceil(len(text) / self.config.approx_chars_per_token))

    @staticmethod
    def _normalize_utc(dt: datetime) -> datetime:
        """Normalizes a datetime to UTC-aware form."""
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _parse_timestamp(self, ts_str: Optional[str]) -> Optional[datetime]:
        """Safely parses full ISO-8601 datetime strings to UTC-aware datetime."""
        if not isinstance(ts_str, str) or not ts_str.strip():
            return None
        if "T" not in ts_str and "t" not in ts_str and " " not in ts_str:
            return None
        try:
            clean_ts = ts_str[:-1] + "+00:00" if ts_str.endswith(("Z", "z")) else ts_str
            dt = datetime.fromisoformat(clean_ts)
            return self._normalize_utc(dt)
        except (ValueError, TypeError):
            return None

    def is_stale(self, timestamp_str: Optional[str], current_time: datetime) -> bool:
        """
        Determines whether a timestamp strictly exceeds stale_context_threshold_seconds.
        Missing/invalid and future timestamps are not marked stale.
        """
        dt = self._parse_timestamp(timestamp_str)
        if dt is None:
            return False  # If no valid timestamp, don't drop as stale
        now = self._normalize_utc(current_time)
        elapsed = (now - dt).total_seconds()
        return elapsed > self.config.stale_context_threshold_seconds

    def compute_recency_score(self, timestamp_str: Optional[str], current_time: datetime) -> float:
        """
        Computes normalized recency score between 0.0 and 1.0.
        Brand new (or future, clamped to 0 elapsed) = 1.0,
        recency_threshold_seconds old or older = 0.0.
        Missing/invalid timestamps return neutral default 0.5.
        """
        dt = self._parse_timestamp(timestamp_str)
        if dt is None:
            return 0.5  # Neutral default for timeless/invalid items
        now = self._normalize_utc(current_time)
        elapsed = max(0.0, (now - dt).total_seconds())
        if elapsed >= self.config.recency_threshold_seconds:
            return 0.0
        return round(1.0 - (elapsed / self.config.recency_threshold_seconds), 4)

    def compute_relevance(self, query: str, text: str, base_score: float = 1.0) -> float:
        """
        Computes relevance score using token intersection overlap.
        """
        clamped_base = min(1.0, max(0.0, float(base_score)))
        q_tokens = tokenize_text(query)
        if not q_tokens:
            return clamped_base

        t_tokens = tokenize_text(text)
        if not t_tokens:
            return 0.0

        overlap = len(q_tokens.intersection(t_tokens))
        overlap_score = overlap / len(q_tokens)

        # Blend token overlap with base score
        final_score = (0.7 * overlap_score) + (0.3 * clamped_base)
        return min(1.0, max(0.0, round(final_score, 4)))

    def deduplicate_context_items(self, items: List[ContextItem]) -> Tuple[List[ContextItem], int]:
        """Deduplicates items by item_id and content."""
        seen_ids: Set[str] = set()
        seen_contents: Set[str] = set()
        unique_items: List[ContextItem] = []
        dropped = 0

        for item in items:
            normalized_content = " ".join(item.content.strip().lower().split())
            if item.item_id in seen_ids or normalized_content in seen_contents:
                dropped += 1
                continue
            seen_ids.add(item.item_id)
            seen_contents.add(normalized_content)
            unique_items.append(item)

        return unique_items, dropped

    def deduplicate_source_references(self, refs: List[SourceReference]) -> Tuple[List[SourceReference], int]:
        """Deduplicates sources by source_id and snippet."""
        seen_ids: Set[str] = set()
        seen_snippets: Set[str] = set()
        unique_refs: List[SourceReference] = []
        dropped = 0

        for ref in refs:
            normalized_snippet = " ".join(ref.snippet.strip().lower().split())
            if ref.source_id in seen_ids or normalized_snippet in seen_snippets:
                dropped += 1
                continue
            seen_ids.add(ref.source_id)
            seen_snippets.add(normalized_snippet)
            unique_refs.append(ref)

        return unique_refs, dropped

    def build_context(
        self,
        user_query: str,
        context_items: Optional[List[ContextItem]] = None,
        source_references: Optional[List[SourceReference]] = None,
        screen_context: Optional[ScreenContext] = None,
        current_time: Optional[datetime] = None,
    ) -> BuiltContext:
        """
        Builds a bounded, ranked context respecting token budget and recency/relevance thresholds.
        """
        self.config.validate()
        if not isinstance(user_query, str):
            raise TypeError(f"user_query must be a str, got {type(user_query).__name__}.")
        if current_time is not None and not isinstance(current_time, datetime):
            raise TypeError(f"current_time must be a datetime or None, got {type(current_time).__name__}.")
        now = self._normalize_utc(current_time or get_current_time())
        items_in = list(context_items or [])
        sources_in = list(source_references or [])
        audit: List[str] = []
        total_dropped = 0

        audit.append(
            f"ContextBuilder starting with {len(items_in)} context item(s) and {len(sources_in)} source reference(s)."
        )

        # 1. Filter stale context items and audit missing/invalid/future timestamps
        fresh_items: List[ContextItem] = []
        for item in items_in:
            parsed_dt = self._parse_timestamp(item.timestamp)
            if parsed_dt is None:
                audit.append(
                    f"Item '{item.item_id}' has missing or invalid timestamp ({item.timestamp!r}); using neutral recency."
                )
            elif parsed_dt > now:
                audit.append(
                    f"Item '{item.item_id}' has future timestamp ({item.timestamp}); clamped to current time for recency."
                )

            if self.is_stale(item.timestamp, now):
                total_dropped += 1
                audit.append(f"Filtered stale item '{item.item_id}' (timestamp: {item.timestamp}).")
            else:
                fresh_items.append(item)

        # 2. Deduplication
        deduped_items, dropped_item_dups = self.deduplicate_context_items(fresh_items)
        if dropped_item_dups > 0:
            total_dropped += dropped_item_dups
            audit.append(f"Deduplicated {dropped_item_dups} duplicate context item(s).")

        deduped_sources, dropped_source_dups = self.deduplicate_source_references(sources_in)
        if dropped_source_dups > 0:
            total_dropped += dropped_source_dups
            audit.append(f"Deduplicated {dropped_source_dups} duplicate source reference(s).")

        # 3. Score and rank source references
        scored_sources: List[Tuple[float, SourceReference]] = []
        for ref in deduped_sources:
            text_to_match = f"{ref.title} {ref.snippet}"
            rel = self.compute_relevance(user_query, text_to_match, base_score=ref.relevance_score)
            if rel >= self.config.relevance_threshold:
                scored_sources.append((rel, ref))
            else:
                total_dropped += 1
                audit.append(
                    f"Dropped source '{ref.source_id}' due to low relevance ({rel:.2f} < {self.config.relevance_threshold})."
                )

        # Deterministic ranking: relevance descending, then source_id ascending
        scored_sources.sort(key=lambda x: (-x[0], x[1].source_id))

        # 4. Score and rank context items (blending relevance + recency)
        scored_items: List[Tuple[float, ContextItem]] = []
        for item in deduped_items:
            rel = self.compute_relevance(user_query, item.content, base_score=0.5)
            rec = self.compute_recency_score(item.timestamp, now)
            combined_score = round((0.6 * rel) + (0.4 * rec), 4)

            # Keep items with reasonable relevance or recent conversational turns
            if combined_score >= self.config.relevance_threshold or item.category == "student_profile":
                scored_items.append((combined_score, item))
            else:
                total_dropped += 1
                audit.append(
                    f"Dropped item '{item.item_id}' due to low score ({combined_score:.2f} < {self.config.relevance_threshold})."
                )

        # Deterministic ranking: combined score descending, then item_id ascending
        scored_items.sort(key=lambda x: (-x[0], x[1].item_id))

        # 5. Token budget allocation
        remaining_budget = self.config.max_token_budget
        used_tokens = 0

        # Reserve for screen context if capture is enabled
        selected_screen: Optional[ScreenContext] = None
        if screen_context and screen_context.capture_enabled and screen_context.ocr_extracted_text:
            screen_tokens = self.approximate_tokens(
                f"{screen_context.active_window_title or ''} {screen_context.ocr_extracted_text}"
            )
            if screen_tokens <= remaining_budget:
                selected_screen = screen_context
                remaining_budget -= screen_tokens
                used_tokens += screen_tokens
                audit.append(f"Included screen context ({screen_tokens} tokens).")
            else:
                total_dropped += 1
                audit.append(f"Screen context ({screen_tokens} tokens) exceeded token budget.")

        # Allocate to source references first (critical academic grounding)
        selected_sources: List[SourceReference] = []
        for score, ref in scored_sources:
            ref_tokens = self.approximate_tokens(f"{ref.title} {ref.snippet}")
            if ref_tokens <= remaining_budget:
                selected_sources.append(ref)
                remaining_budget -= ref_tokens
                used_tokens += ref_tokens
                audit.append(f"Included source '{ref.source_id}' ({ref_tokens} tokens, score {score:.2f}).")
            else:
                total_dropped += 1
                audit.append(f"Dropped source '{ref.source_id}' - would exceed token budget.")

        # Allocate to context items up to max_context_entries and remaining budget
        selected_items: List[ContextItem] = []
        for score, item in scored_items:
            if len(selected_items) >= self.config.max_context_entries:
                total_dropped += 1
                audit.append(f"Dropped item '{item.item_id}' - reached max_context_entries limit ({self.config.max_context_entries}).")
                continue

            item_tokens = self.approximate_tokens(item.content)
            if item_tokens <= remaining_budget:
                selected_items.append(item)
                remaining_budget -= item_tokens
                used_tokens += item_tokens
                audit.append(f"Included context item '{item.item_id}' ({item_tokens} tokens, score {score:.2f}).")
            else:
                total_dropped += 1
                audit.append(f"Dropped context item '{item.item_id}' - would exceed token budget.")

        audit.append(
            f"ContextBuilder complete: {len(selected_items)} item(s), {len(selected_sources)} source(s), "
            f"{used_tokens}/{self.config.max_token_budget} tokens used, {total_dropped} item(s) dropped."
        )

        return BuiltContext(
            selected_context_items=selected_items,
            selected_source_references=selected_sources,
            screen_context=selected_screen,
            total_approx_tokens=used_tokens,
            dropped_items_count=total_dropped,
            audit_log=audit,
        )
