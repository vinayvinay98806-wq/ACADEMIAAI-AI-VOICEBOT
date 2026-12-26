"""Reliability, retry logic, and timeout enforcement for Workstream W2: Speech-to-Text.

This module provides configurable retry policies and execution wrappers to guarantee
resilience against transient provider failures, connection timeouts, and rate limits
without risking infinite loops or state corruption.

Timeout implementation note:
Python cannot forcibly terminate a running synchronous provider call. When
``timeout_seconds`` is configured, ``execute_with_retry`` executes the attempt
in a daemon worker thread and waits on a completion event so timeouts return
promptly without blocking on ``ThreadPoolExecutor.shutdown(wait=True)``. A hung
provider thread continues running in the background until it returns or the
process exits. When ``timeout_seconds`` is ``None``, the operation executes
directly on the calling thread without spawning any worker thread.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, TypeVar

from w2_stt.exceptions import (
    STTCancelledError,
    STTConfigurationError,
    STTProviderError,
    STTTimeoutError,
    normalize_provider_error,
)

T = TypeVar("T")


class CancellationToken:
    """Thread-safe cooperative cancellation signal for one transcription session."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._commit_lock = threading.Lock()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._commit_lock:
            self._event.set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Wait for cancellation, returning whether it was requested."""
        return self._event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise STTCancelledError("Transcription session was cancelled")

    def run_if_active(self, action: Callable[[], T]) -> Optional[T]:
        """Linearize result commitment against a concurrent cancellation request."""
        with self._commit_lock:
            if self.is_cancelled:
                return None
            return action()


@dataclass(frozen=True)
class RetryConfig:
    """Configuration options for timeout enforcement and bounded retries.

    Attributes:
        max_retries: Maximum number of retry attempts after the initial call (>= 0).
        initial_backoff_seconds: Delay before first retry in seconds (>= 0.0).
        max_backoff_seconds: Upper ceiling on backoff delay (>= initial_backoff_seconds).
        backoff_multiplier: Exponential multiplier applied to backoff delay (>= 1.0).
        timeout_seconds: Hard timeout per operation attempt in seconds (None for no timeout).
        retry_on_transient_only: If True, only STTTransientError / timeouts are retried.
    """

    max_retries: int = 3
    initial_backoff_seconds: float = 0.05
    max_backoff_seconds: float = 1.0
    backoff_multiplier: float = 2.0
    timeout_seconds: Optional[float] = 5.0
    retry_on_transient_only: bool = True

    def __post_init__(self) -> None:
        """Validate configuration parameters strictly."""
        if not isinstance(self.max_retries, int) or isinstance(self.max_retries, bool) or self.max_retries < 0:
            raise STTConfigurationError(
                f"max_retries must be a non-negative integer, got {self.max_retries!r}"
            )
        if not isinstance(self.initial_backoff_seconds, (int, float)) or self.initial_backoff_seconds < 0.0:
            raise STTConfigurationError(
                f"initial_backoff_seconds must be non-negative, got {self.initial_backoff_seconds!r}"
            )
        if not isinstance(self.max_backoff_seconds, (int, float)) or self.max_backoff_seconds < self.initial_backoff_seconds:
            raise STTConfigurationError(
                f"max_backoff_seconds ({self.max_backoff_seconds!r}) must be >= initial_backoff_seconds ({self.initial_backoff_seconds!r})"
            )
        if not isinstance(self.backoff_multiplier, (int, float)) or self.backoff_multiplier < 1.0:
            raise STTConfigurationError(
                f"backoff_multiplier must be >= 1.0, got {self.backoff_multiplier!r}"
            )
        if self.timeout_seconds is not None:
            if not isinstance(self.timeout_seconds, (int, float)) or self.timeout_seconds <= 0.0:
                raise STTConfigurationError(
                    f"timeout_seconds must be positive if specified, got {self.timeout_seconds!r}"
                )


def _run_with_timeout(
    operation: Callable[[], T],
    timeout_seconds: float,
    provider_name: str,
    cancellation_token: Optional[CancellationToken],
) -> T:
    """Run a synchronous callable in a daemon thread and return promptly on timeout.

    Synchronous Python calls cannot be forcibly aborted; using a daemon thread
    ensures this helper does not block on ``executor.shutdown(wait=True)`` when
    an operation exceeds ``timeout_seconds``.
    """
    done = threading.Event()
    result_box: list[T] = []
    error_box: list[BaseException] = []

    def _target() -> None:
        try:
            result_box.append(operation())
        except BaseException as exc:  # pragma: no cover - propagated to caller
            error_box.append(exc)
        finally:
            done.set()

    worker = threading.Thread(
        target=_target,
        name=f"w2-stt-{provider_name}",
        daemon=True,
    )
    worker.start()

    finished = done.wait(timeout=timeout_seconds)
    if not finished:
        if cancellation_token is not None and cancellation_token.is_cancelled:
            cancellation_token.raise_if_cancelled()
        raise STTTimeoutError(
            message=f"Operation timed out after {timeout_seconds:.2f}s",
            provider_name=provider_name,
            timeout_seconds=timeout_seconds,
        )

    if error_box:
        if cancellation_token is not None and cancellation_token.is_cancelled:
            cancellation_token.raise_if_cancelled()
        raise error_box[0]

    if cancellation_token is not None:
        cancellation_token.raise_if_cancelled()
    return result_box[0]


def execute_with_retry(
    operation: Callable[[], T],
    config: Optional[RetryConfig] = None,
    provider_name: str = "UnknownProvider",
    sleep_func: Callable[[float], None] = time.sleep,
    cancellation_token: Optional[CancellationToken] = None,
) -> T:
    """Execute a callable with timeout protection and bounded exponential retries.

    Args:
        operation: The zero-argument callable to invoke.
        config: Retry and timeout configuration (defaults to standard RetryConfig()).
        provider_name: Name of the underlying provider for diagnostics.
        sleep_func: Sleep function invoked between retries (can be mocked for instant testing).
        cancellation_token: Optional cooperative cancellation token checked before
            each attempt, after completion, and during backoff waits.

    Returns:
        The result returned by ``operation``.

    Raises:
        STTCancelledError: If cancellation was requested before/during execution or backoff.
        STTProviderError: When retries are exhausted or a non-retryable error occurs.
    """
    cfg = config or RetryConfig()
    attempt = 0

    while True:
        try:
            if cancellation_token is not None:
                cancellation_token.raise_if_cancelled()

            # 1. Execute operation with optional non-blocking timeout
            if cfg.timeout_seconds is not None:
                return _run_with_timeout(
                    operation=operation,
                    timeout_seconds=cfg.timeout_seconds,
                    provider_name=provider_name,
                    cancellation_token=cancellation_token,
                )

            result = operation()
            if cancellation_token is not None:
                cancellation_token.raise_if_cancelled()
            return result

        except STTCancelledError:
            raise
        except Exception as exc:
            if cancellation_token is not None and cancellation_token.is_cancelled:
                cancellation_token.raise_if_cancelled()

            # 2. Normalize caught exception
            normalized = normalize_provider_error(exc, provider_name=provider_name)

            # 3. Check retry eligibility
            can_retry = (not cfg.retry_on_transient_only) or normalized.is_transient
            if not can_retry or attempt >= cfg.max_retries:
                raise normalized

            # 4. Calculate backoff delay and wait
            backoff = min(
                cfg.max_backoff_seconds,
                cfg.initial_backoff_seconds * (cfg.backoff_multiplier ** attempt),
            )
            attempt += 1
            if cancellation_token is not None:
                if cancellation_token.wait(backoff):
                    cancellation_token.raise_if_cancelled()
            else:
                sleep_func(backoff)
