"""Reusable deterministic synthetic regression fixtures for W1 (zero real recordings)."""

from __future__ import annotations

from typing import List

from academiaai.audio.schemas import AudioChunk, AudioFormat
from academiaai.audio.sources import FakeMicrophoneSource, SignalType

DEFAULT_FORMAT = AudioFormat(sample_rate=16000, channels=1, sample_width=2)


def normal_speech_chunks(count: int = 25, chunk_duration_ms: float = 20.0) -> List[AudioChunk]:
    """Deterministic synthetic speech-like cycle (voiced + silence)."""
    src = FakeMicrophoneSource(
        audio_format=DEFAULT_FORMAT,
        chunk_duration_ms=chunk_duration_ms,
        signal_type=SignalType.SPEECH_LIKE,
        amplitude=0.5,
        total_chunks=count,
    )
    return list(src)


def silence_chunks(count: int = 10, chunk_duration_ms: float = 20.0) -> List[AudioChunk]:
    """Deterministic digital silence chunks."""
    src = FakeMicrophoneSource(
        audio_format=DEFAULT_FORMAT,
        chunk_duration_ms=chunk_duration_ms,
        signal_type=SignalType.SILENCE,
        total_chunks=count,
    )
    return list(src)


def transient_noise_chunks(count: int = 5, chunk_duration_ms: float = 20.0) -> List[AudioChunk]:
    """Low-amplitude deterministic white noise chunks below default VAD threshold."""
    src = FakeMicrophoneSource(
        audio_format=DEFAULT_FORMAT,
        chunk_duration_ms=chunk_duration_ms,
        signal_type=SignalType.WHITE_NOISE,
        amplitude=0.02,
        seed=42,
        total_chunks=count,
    )
    return list(src)


def gapped_speech_chunks(drop_sequences: tuple = (2, 3)) -> List[AudioChunk]:
    """Synthetic speech chunks with explicit missing sequence IDs."""
    return [c for c in normal_speech_chunks(10) if c.sequence_id not in drop_sequences]


def irregular_byte_packets() -> List[bytes]:
    """Arbitrary byte packet sizes simulating fragmented ring-buffer reads."""
    return [b"\x01\x00" * 50, b"\x02\x00" * 150, b"\x03\x00" * 200, b"\x04\x00" * 240]
