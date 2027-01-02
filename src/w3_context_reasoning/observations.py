"""
Trustworthy Observation Pipeline for W3 Context & Reasoning (Week 3: D15-D16).

Enforces:
- Valid timezone-aware ISO-8601 timestamps on every observation.
- Valid SourceReference provenance linked throughout ingestion and export.
- Stale observation rejection against configurable TTL boundaries.
- Deterministic duplicate frame_id and SHA-256 content-fingerprint detection.
- Safe UTC timestamp ordering when draining observations.
- Immediate capture stoppage and clearing of pending/queued observations on consent withdrawal.
- Prevention of post-withdrawal processing of previously queued observations.

Reuses canonical Observation, ContextItem, SourceReference, ScreenContext,
CaptureAdapter, and OCRVisionAdapter contracts without duplicating schemas.
"""

from __future__ import annotations

import hashlib
import math
import threading
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from .capture import CaptureAdapter, CapturedFrame, CaptureConsentError
from .clock import get_current_time, get_current_timestamp, parse_iso_timestamp
from .schemas import ContextItem, Observation, ScreenContext, SourceReference
from .validation import InvalidObservationError, validate_observation
from .vision import MockOCRVisionAdapter, OCRVisionAdapter


def compute_content_fingerprint(
    text: str,
    source_id: Optional[str] = None,
) -> str:
    """
    Computes a deterministic SHA-256 fingerprint over whitespace-normalized text
    (and optional source_id) for duplicate observation detection.
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be a str, got {type(text).__name__}.")
    normalized_text = " ".join(text.strip().lower().split())
    normalized_source = (source_id or "").strip().lower()
    payload = f"{normalized_source}\x1f{normalized_text}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass
class ObservationPipelineConfig:
    """
    Configuration governing TrustworthyObservationPipeline retention, freshness,
    deduplication, and queue capacity.
    """
    max_age_seconds: float = 3600.0
    allow_future_skew_seconds: float = 30.0
    max_pending_observations: int = 100
    deduplicate_by_frame_id: bool = True
    deduplicate_by_content: bool = True

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        for name in ("max_age_seconds", "allow_future_skew_seconds"):
            val = getattr(self, name)
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0.0:
                raise ValueError(
                    f"ObservationPipelineConfig '{name}' must be a finite non-negative number (not bool), got {val!r}."
                )
        cap = self.max_pending_observations
        if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
            raise ValueError(
                f"ObservationPipelineConfig 'max_pending_observations' must be a positive int (not bool), got {cap!r}."
            )
        for flag in ("deduplicate_by_frame_id", "deduplicate_by_content"):
            val = getattr(self, flag)
            if not isinstance(val, bool):
                raise ValueError(
                    f"ObservationPipelineConfig '{flag}' must be a bool, got {type(val).__name__}."
                )


@dataclass
class ObservationIngestResult:
    """Audit outcome for a single observation ingestion attempt."""
    accepted: bool
    status: str
    reason: str
    observation: Optional[Observation] = None
    timestamp: str = field(default_factory=get_current_timestamp)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "accepted": self.accepted,
            "status": self.status,
            "reason": self.reason,
            "observation_id": self.observation.observation_id if self.observation else None,
            "source_id": self.observation.source_reference.source_id if self.observation else None,
            "timestamp": self.timestamp,
        }


class TrustworthyObservationPipeline:
    """
    Stateful, consent-gated, thread-safe observation pipeline linking every ingested
    observation to a validated timestamp and SourceReference provenance.

    SAFETY INVARIANTS:
    - Consent starts disabled (``consent_granted=False``).
    - Consent state and pending observation queues are protected by a re-entrant lock.
    - A monotonic ``_consent_epoch`` ensures in-flight capture/OCR operations started before
      a withdrawal cannot enqueue data after withdrawal (even if consent is later re-granted).
    - Fingerprints are always recomputed from normalized content and source_id; caller-supplied
      mismatches are rejected.
    - Observations are defensively cloned on acceptance and on every read/export.
    """

    def __init__(
        self,
        config: Optional[ObservationPipelineConfig] = None,
        capture_adapter: Optional[CaptureAdapter] = None,
        vision_adapter: Optional[OCRVisionAdapter] = None,
        consent_granted: bool = False,
    ):
        self.config = config if config is not None else ObservationPipelineConfig()
        if not isinstance(self.config, ObservationPipelineConfig):
            raise TypeError(
                f"config must be an ObservationPipelineConfig instance, got {type(self.config).__name__}."
            )
        self.config.validate()
        if not isinstance(consent_granted, bool):
            raise ValueError(
                f"consent_granted must be a bool, got {type(consent_granted).__name__}."
            )

        self._lock = threading.RLock()
        self.capture_adapter = capture_adapter
        self.vision_adapter = vision_adapter or MockOCRVisionAdapter()
        self._consent_granted: bool = consent_granted
        self._consent_epoch: int = 0
        if self.capture_adapter is not None:
            self.capture_adapter.set_consent(consent_granted)

        self._pending_observations: List[Observation] = []
        self._seen_frame_ids: Set[str] = set()
        self._seen_fingerprints: Set[str] = set()
        self._seen_observation_ids: Set[str] = set()
        self._audit_log: List[str] = []
        self._cleared_on_withdrawal_count: int = 0

    @staticmethod
    def _clone_observation(observation: Observation) -> Observation:
        """Creates an isolated deep copy of an Observation via canonical serialization."""
        return Observation.from_dict(observation.to_dict())

    @property
    def consent_granted(self) -> bool:
        with self._lock:
            return self._consent_granted

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending_observations)

    @property
    def cleared_on_withdrawal_count(self) -> int:
        with self._lock:
            return self._cleared_on_withdrawal_count

    @property
    def audit_log(self) -> List[str]:
        with self._lock:
            return list(self._audit_log)

    def grant_consent(self) -> None:
        """Explicitly enables observation ingestion and attached capture adapter."""
        with self._lock:
            self._consent_granted = True
            if self.capture_adapter is not None:
                self.capture_adapter.set_consent(True)
            self._audit_log.append("Consent granted: observation ingestion and capture enabled.")

    def withdraw_consent(self) -> int:
        """
        Atomically revokes consent, advances the consent epoch, stops capture, and clears
        all pending observations and deduplication state. Returns the number of cleared
        pending observations.
        """
        with self._lock:
            cleared = len(self._pending_observations)
            self._consent_granted = False
            self._consent_epoch += 1
            if self.capture_adapter is not None:
                self.capture_adapter.set_consent(False)

            self._pending_observations.clear()
            self._seen_frame_ids.clear()
            self._seen_fingerprints.clear()
            self._seen_observation_ids.clear()
            self._cleared_on_withdrawal_count += cleared
            self._audit_log.append(
                f"Consent withdrawn: capture stopped and {cleared} pending observation(s) cleared."
            )
            return cleared

    def _reject(
        self,
        status: str,
        reason: str,
        obs: Optional[Observation] = None,
        ts: Optional[str] = None,
    ) -> ObservationIngestResult:
        with self._lock:
            self._audit_log.append(f"[{status}] {reason}")
        cloned_obs = self._clone_observation(obs) if isinstance(obs, Observation) else None
        return ObservationIngestResult(
            accepted=False,
            status=status,
            reason=reason,
            observation=cloned_obs,
            timestamp=ts or get_current_timestamp(),
        )

    def ingest_observation(
        self,
        observation: Observation,
        current_time: Optional[datetime] = None,
        expected_consent_epoch: Optional[int] = None,
    ) -> ObservationIngestResult:
        """
        Validates, verifies SHA-256 fingerprint integrity, checks freshness/deduplication,
        and atomically queues a defensive copy of a single Observation.
        """
        now = current_time if current_time is not None else get_current_time()
        if not isinstance(now, datetime):
            raise TypeError(f"current_time must be a datetime or None, got {type(now).__name__}.")
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)
        now_iso = now.isoformat()

        # 1. Validate schema, timestamp, provenance, and recompute fingerprint outside lock
        try:
            validate_observation(observation)
            obs_copy = self._clone_observation(observation)
            obs_dt = parse_iso_timestamp(obs_copy.timestamp)
        except (InvalidObservationError, ValueError, TypeError) as exc:
            return self._reject(
                status="rejected_malformed",
                reason=f"Malformed observation rejected: {exc}",
                ts=now_iso,
            )

        # 2. Always recompute fingerprint; reject caller-supplied mismatches
        expected_fp = compute_content_fingerprint(
            obs_copy.context_item.content,
            source_id=obs_copy.source_reference.source_id,
        )
        if obs_copy.content_fingerprint is not None and obs_copy.content_fingerprint != expected_fp:
            return self._reject(
                status="rejected_malformed",
                reason=(
                    f"Observation '{obs_copy.observation_id}' content_fingerprint mismatch: "
                    "caller-supplied fingerprint does not match recomputed SHA-256 digest."
                ),
                obs=obs_copy,
                ts=now_iso,
            )
        obs_copy.content_fingerprint = expected_fp

        # 3. Future-skew and stale boundary checks
        elapsed = (now - obs_dt).total_seconds()
        if elapsed < -self.config.allow_future_skew_seconds:
            return self._reject(
                status="rejected_malformed",
                reason=(
                    f"Observation '{obs_copy.observation_id}' timestamp ({obs_copy.timestamp}) "
                    f"is {-elapsed:.2f}s in the future (limit: {self.config.allow_future_skew_seconds:.2f}s)."
                ),
                obs=obs_copy,
                ts=now_iso,
            )

        if elapsed > self.config.max_age_seconds:
            return self._reject(
                status="dropped_stale",
                reason=(
                    f"Observation '{obs_copy.observation_id}' is stale "
                    f"({elapsed:.2f}s old > {self.config.max_age_seconds:.2f}s limit)."
                ),
                obs=obs_copy,
                ts=now_iso,
            )

        frame_id = obs_copy.frame_id or (
            obs_copy.screen_context.frame_id if obs_copy.screen_context else None
        )

        # 4. Atomic consent check, deduplication, capacity enforcement, and enqueue
        with self._lock:
            if not self._consent_granted or (
                expected_consent_epoch is not None and self._consent_epoch != expected_consent_epoch
            ):
                reason = "Observation rejected because user consent is not active or was withdrawn."
                self._audit_log.append(f"[blocked_consent_withdrawn] {reason}")
                return ObservationIngestResult(
                    accepted=False,
                    status="blocked_consent_withdrawn",
                    reason=reason,
                    observation=None,
                    timestamp=now_iso,
                )

            if obs_copy.observation_id in self._seen_observation_ids:
                reason = f"Duplicate observation_id '{obs_copy.observation_id}' dropped."
                self._audit_log.append(f"[dropped_duplicate_id] {reason}")
                return ObservationIngestResult(
                    accepted=False,
                    status="dropped_duplicate_id",
                    reason=reason,
                    observation=self._clone_observation(obs_copy),
                    timestamp=now_iso,
                )

            if self.config.deduplicate_by_frame_id and frame_id is not None:
                if frame_id in self._seen_frame_ids:
                    reason = f"Duplicate frame_id '{frame_id}' dropped."
                    self._audit_log.append(f"[dropped_duplicate_frame] {reason}")
                    return ObservationIngestResult(
                        accepted=False,
                        status="dropped_duplicate_frame",
                        reason=reason,
                        observation=self._clone_observation(obs_copy),
                        timestamp=now_iso,
                    )

            if self.config.deduplicate_by_content and expected_fp in self._seen_fingerprints:
                reason = (
                    f"Duplicate observation content fingerprint ({expected_fp[:12]}...) "
                    f"for source '{obs_copy.source_reference.source_id}' dropped."
                )
                self._audit_log.append(f"[dropped_duplicate_content] {reason}")
                return ObservationIngestResult(
                    accepted=False,
                    status="dropped_duplicate_content",
                    reason=reason,
                    observation=self._clone_observation(obs_copy),
                    timestamp=now_iso,
                )

            # Enforce capacity BEFORE recording any deduplication keys
            if len(self._pending_observations) >= self.config.max_pending_observations:
                reason = (
                    f"Pending observation queue full ({self.config.max_pending_observations}). "
                    f"Observation '{obs_copy.observation_id}' dropped."
                )
                self._audit_log.append(f"[dropped_capacity] {reason}")
                return ObservationIngestResult(
                    accepted=False,
                    status="dropped_capacity",
                    reason=reason,
                    observation=self._clone_observation(obs_copy),
                    timestamp=now_iso,
                )

            self._pending_observations.append(obs_copy)
            self._seen_observation_ids.add(obs_copy.observation_id)
            if frame_id is not None:
                self._seen_frame_ids.add(frame_id)
            self._seen_fingerprints.add(expected_fp)
            self._audit_log.append(
                f"[accepted] Observation '{obs_copy.observation_id}' linked to source "
                f"'{obs_copy.source_reference.source_id}' (ts={obs_copy.timestamp})."
            )
            return ObservationIngestResult(
                accepted=True,
                status="accepted",
                reason="Observation validated and queued with verified provenance.",
                observation=self._clone_observation(obs_copy),
                timestamp=now_iso,
            )

    def ingest_frame(
        self,
        frame: CapturedFrame,
        source_reference: SourceReference,
        session_id: str,
        observation_id: Optional[str] = None,
        current_time: Optional[datetime] = None,
        expected_consent_epoch: Optional[int] = None,
    ) -> ObservationIngestResult:
        """
        Extracts OCR text from a synthetic CapturedFrame outside the pipeline lock,
        rechecks consent/epoch, attaches SourceReference provenance, and ingests it.
        """
        with self._lock:
            if not self._consent_granted or (
                expected_consent_epoch is not None and self._consent_epoch != expected_consent_epoch
            ):
                return self._reject(
                    status="blocked_consent_withdrawn",
                    reason="Frame ingestion blocked because user consent is not active.",
                )
            start_epoch = self._consent_epoch if expected_consent_epoch is None else expected_consent_epoch

        # Run OCR adapter without holding self._lock
        try:
            ocr_result = self.vision_adapter.extract_text(frame)
            screen_ctx = ocr_result.to_screen_context(capture_enabled=True)
            text = ocr_result.extracted_text.strip()
            if not text:
                return self._reject(
                    status="rejected_malformed",
                    reason=f"Frame '{frame.frame_id}' produced empty OCR text and cannot form an observation.",
                )

            fingerprint = compute_content_fingerprint(text, source_id=source_reference.source_id)
            obs_id = observation_id or f"OBS-{frame.frame_id}-{fingerprint[:8]}"
            ctx_item = ContextItem(
                item_id=f"CTX-{obs_id}",
                content=text,
                category="screen_observation",
                timestamp=ocr_result.timestamp,
                metadata={
                    "frame_id": frame.frame_id,
                    "source_id": source_reference.source_id,
                    "ocr_confidence": ocr_result.confidence_score,
                    "synthetic": frame.synthetic,
                },
                untrusted=True,
            )
            obs = Observation(
                observation_id=obs_id,
                session_id=session_id,
                timestamp=ocr_result.timestamp,
                context_item=ctx_item,
                source_reference=SourceReference.from_dict(source_reference.to_dict()),
                screen_context=screen_ctx,
                content_fingerprint=fingerprint,
                frame_id=frame.frame_id,
                untrusted=True,
                metadata={
                    "origin": "synthetic_frame_ocr",
                    "active_window": frame.active_window,
                },
            )
        except Exception as exc:
            return self._reject(
                status="rejected_malformed",
                reason=f"Failed to build observation from frame: {exc}",
            )

        # Recheck consent & epoch atomically inside ingest_observation
        return self.ingest_observation(
            obs,
            current_time=current_time,
            expected_consent_epoch=start_epoch,
        )

    def capture_and_observe(
        self,
        source_reference: SourceReference,
        session_id: str,
        scenario: str = "binary_search_tree",
        current_time: Optional[datetime] = None,
        current_time_override: Optional[float] = None,
        timestamp_override: Optional[str] = None,
        frame_id_override: Optional[str] = None,
        observation_id: Optional[str] = None,
    ) -> ObservationIngestResult:
        """
        Captures a synthetic frame outside the pipeline lock, rechecks consent epoch,
        and ingests it through the observation pipeline.
        """
        if self.capture_adapter is None:
            raise RuntimeError("No capture_adapter configured on TrustworthyObservationPipeline.")
        with self._lock:
            if not self._consent_granted:
                raise CaptureConsentError(
                    "Capture blocked: user consent is not active or has been withdrawn."
                )
            start_epoch = self._consent_epoch
            adapter = self.capture_adapter

        # Perform capture outside lock to avoid blocking withdraw_consent()
        frame = adapter.capture(
            scenario=scenario,
            current_time_override=current_time_override,
            timestamp_override=timestamp_override,
            frame_id_override=frame_id_override,
        )

        # Recheck consent & epoch immediately after capture returns
        with self._lock:
            if not self._consent_granted or self._consent_epoch != start_epoch:
                return self._reject(
                    status="blocked_consent_withdrawn",
                    reason="Capture completed after consent withdrawal; frame discarded without processing.",
                )

        return self.ingest_frame(
            frame=frame,
            source_reference=source_reference,
            session_id=session_id,
            observation_id=observation_id,
            current_time=current_time,
            expected_consent_epoch=start_epoch,
        )

    def get_ordered_observations(self) -> List[Observation]:
        """
        Returns defensive copies of queued observations ordered deterministically by
        UTC timestamp ascending, then observation_id ascending. Returns [] when consent
        is not active.
        """
        with self._lock:
            if not self._consent_granted:
                return []
            ordered = sorted(
                self._pending_observations,
                key=lambda obs: (parse_iso_timestamp(obs.timestamp), obs.observation_id),
            )
            return [self._clone_observation(obs) for obs in ordered]

    def drain_observations(self) -> List[Observation]:
        """
        Atomically removes and returns defensive copies of all queued observations in
        deterministic timestamp order. Guarantees zero observations are ever returned
        after consent withdrawal.
        """
        with self._lock:
            if not self._consent_granted:
                if self._pending_observations:
                    cleared = len(self._pending_observations)
                    self._pending_observations.clear()
                    self._cleared_on_withdrawal_count += cleared
                    self._audit_log.append(
                        f"Blocked drain after consent withdrawal; cleared {cleared} residual observation(s)."
                    )
                return []

            ordered = sorted(
                self._pending_observations,
                key=lambda obs: (parse_iso_timestamp(obs.timestamp), obs.observation_id),
            )
            self._pending_observations.clear()
            return [self._clone_observation(obs) for obs in ordered]

    def export_context_bundle(
        self,
        drain: bool = False,
    ) -> Tuple[List[ContextItem], List[SourceReference], Optional[ScreenContext]]:
        """
        Exports isolated copies into canonical Week 1/2 types preserving source provenance.
        Returns empty context immediately when consent is not granted.
        """
        observations = self.drain_observations() if drain else self.get_ordered_observations()
        if not observations:
            return [], [], None

        items: List[ContextItem] = []
        refs: List[SourceReference] = []
        seen_source_ids: Set[str] = set()
        latest_screen: Optional[ScreenContext] = None

        for obs in observations:
            items.append(ContextItem.from_dict(obs.context_item.to_dict()))
            if obs.source_reference.source_id not in seen_source_ids:
                refs.append(SourceReference.from_dict(obs.source_reference.to_dict()))
                seen_source_ids.add(obs.source_reference.source_id)
            if obs.screen_context is not None:
                latest_screen = ScreenContext.from_dict(obs.screen_context.to_dict())

        return items, refs, latest_screen
