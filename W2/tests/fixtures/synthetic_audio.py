"""Reusable deterministic synthetic audio fixtures for W2 Week 4 tests and demos.

Reuses W1's authoritative ``AudioChunk``, ``AudioFormat``, ``FakeMicrophoneSource``,
and ``SignalType`` without duplicating any audio schemas.
"""

from __future__ import annotations

from typing import List

from academiaai.audio.schemas import AudioChunk, AudioFormat
from academiaai.audio.sources import FakeMicrophoneSource, SignalType


def generate_synthetic_chunks(
    chunk_count: int = 10,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
    chunk_duration_ms: float = 20.0,
    signal_type: SignalType = SignalType.SPEECH_LIKE,
    seed: int = 42,
) -> List[AudioChunk]:
    """Generate deterministic synthetic W1 ``AudioChunk`` fixtures (no real recordings)."""
    if chunk_count <= 0:
        return []
    audio_format = AudioFormat(
        sample_rate=sample_rate,
        channels=channels,
        sample_width=sample_width,
    )
    source = FakeMicrophoneSource(
        audio_format=audio_format,
        chunk_duration_ms=chunk_duration_ms,
        signal_type=signal_type,
        total_chunks=chunk_count,
        seed=seed,
    )
    return source.generate_chunks(chunk_count)
