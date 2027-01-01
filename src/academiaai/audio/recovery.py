"""Device-loss detection, reconnection, and cancellation recovery for Worker 1 (D17–D18).

Provides:
- RecoveryState: Explicit state machine for device health and recovery.
- RecoveryConfig: Configurable retry limits, retry delays, and buffer cleanup flags.
- MockRecoverableDeviceAdapter: Extends Week 2 MockAudioDeviceAdapter with deterministic
  disconnection, read-failure, and reconnection simulation.
- DeviceRecoveryManager: Thread-safe bounded retry loop with immediate cancellation,
  resource release, safe buffer cleanup, and duplicate-recovery prevention.
"""

from __future__ import annotations

import enum
import logging
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

from .buffer import BoundedAudioBuffer
from .devices import (
    AudioDevice,
    DeviceError,
    MockAudioDeviceAdapter,
    PermissionState,
)
from .lifecycle import AudioLifecycleError

logger = logging.getLogger("academiaai.audio.recovery")


# ============================================================================
# Recovery Exceptions
# ============================================================================

class DeviceLostError(DeviceError):
    """Raised when the active audio device disconnects or fails unexpectedly."""
    pass


class DeviceRecoveryExhaustedError(DeviceError):
    """Raised when device reconnection fails after exhausting retry limits."""
    pass


class SessionCancelledError(AudioLifecycleError):
    """Raised when an operation is attempted on a cancelled audio session."""
    pass


# ============================================================================
# Recovery States & Configuration
# ============================================================================

class RecoveryState(str, enum.Enum):
    """Explicit states for audio device health and recovery."""

    HEALTHY = "HEALTHY"
    DEVICE_LOST = "DEVICE_LOST"
    RECOVERING = "RECOVERING"
    RECOVERED = "RECOVERED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class RecoveryConfig:
    """Configuration controlling retry limits, delays, and cleanup behavior."""

    max_retries: int = 3
    retry_delay_seconds: float = 0.0
    clear_buffer_on_loss: bool = True
    clear_buffer_on_cancel: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise DeviceError(
                f"max_retries must be a non-negative integer, got {self.max_retries!r}"
            )
        if (
            isinstance(self.retry_delay_seconds, bool)
            or not isinstance(self.retry_delay_seconds, (int, float))
            or not math.isfinite(float(self.retry_delay_seconds))
            or self.retry_delay_seconds < 0.0
        ):
            raise DeviceError(
                f"retry_delay_seconds must be a non-negative finite number, got {self.retry_delay_seconds!r}"
            )


@dataclass(frozen=True)
class RecoveryAttempt:
    """Record of one reconnection attempt."""

    attempt_number: int
    succeeded: bool
    error: Optional[str] = None


@dataclass(frozen=True)
class RecoveryStatus:
    """Observable snapshot of recovery state and counters."""

    state: RecoveryState
    loss_count: int
    recovery_attempts: int
    successful_recoveries: int
    failed_recoveries: int
    resources_released: int
    buffers_cleared: int
    cancelled: bool
    last_error: Optional[str] = None
    attempts: Tuple[RecoveryAttempt, ...] = field(default_factory=tuple)


# ============================================================================
# Mock Recoverable Device Adapter
# ============================================================================

class MockRecoverableDeviceAdapter(MockAudioDeviceAdapter):
    """Deterministic mock device adapter supporting disconnect/reconnect simulation.

    Preserves full compatibility with Week 2 `MockAudioDeviceAdapter`.
    """

    def __init__(
        self,
        devices: Optional[Sequence[AudioDevice]] = None,
        default_device_id: Optional[str] = None,
        initial_permission: PermissionState = PermissionState.UNKNOWN,
        fail_next_reconnects: int = 0,
    ) -> None:
        super().__init__(
            devices=devices,
            default_device_id=default_device_id,
            initial_permission=initial_permission,
        )
        self._connected: bool = True
        self._fail_next_reconnects: int = max(0, int(fail_next_reconnects))
        self._disconnect_reason: Optional[str] = None
        self._release_count: int = 0
        self._active_stream_count: int = 0

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def disconnect_reason(self) -> Optional[str]:
        return self._disconnect_reason

    @property
    def release_count(self) -> int:
        return self._release_count

    @property
    def active_stream_count(self) -> int:
        return self._active_stream_count

    def open_stream(self) -> None:
        """Mark a capture stream open, ensuring no duplicate active streams."""
        self.validate_capture_allowed()
        if self._active_stream_count == 0:
            self._active_stream_count = 1

    def disconnect(self, reason: str = "Simulated microphone disconnect") -> None:
        """Simulate sudden microphone disconnection."""
        self._connected = False
        self._disconnect_reason = reason
        self._active_stream_count = 0

    def set_fail_next_reconnects(self, count: int) -> None:
        """Configure how many upcoming reconnect() attempts will fail."""
        if count < 0:
            raise DeviceError(f"fail_next_reconnects must be >= 0, got {count}")
        self._fail_next_reconnects = count

    def reconnect(self) -> bool:
        """Attempt to reconnect the mock device.

        Returns True when reconnection succeeds, False when simulated failure occurs.
        """
        if self._fail_next_reconnects > 0:
            self._fail_next_reconnects -= 1
            return False
        self._connected = True
        self._disconnect_reason = None
        self._active_stream_count = 1 if self.is_capture_allowed() else 0
        return True

    def release(self) -> None:
        """Safely release active mock stream resources."""
        self._active_stream_count = 0
        self._release_count += 1

    def validate_capture_allowed(self) -> None:
        """Verify device selection, permission, and connection health."""
        super().validate_capture_allowed()
        if not self._connected:
            raise DeviceLostError(
                f"Audio capture blocked: Device disconnected ({self._disconnect_reason or 'unknown reason'})."
            )


# ============================================================================
# Device Recovery Manager
# ============================================================================

class DeviceRecoveryManager:
    """Deterministic device-loss recovery coordinator with cancellation support.

    Guarantees:
    - Bounded retry attempts (never loops infinitely).
    - Immediate cooperative cancellation during capture or recovery.
    - Never restarts a cancelled session.
    - Never runs duplicate concurrent recovery loops.
    - Safely releases resources and clears bounded audio buffers.
    """

    def __init__(
        self,
        config: Optional[RecoveryConfig] = None,
        sleep_func: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or RecoveryConfig()
        self._sleep_func = sleep_func
        self._lock = threading.RLock()
        self._cancel_event = threading.Event()

        self._state: RecoveryState = RecoveryState.HEALTHY
        self._loss_count: int = 0
        self._recovery_attempts: int = 0
        self._successful_recoveries: int = 0
        self._failed_recoveries: int = 0
        self._resources_released: int = 0
        self._buffers_cleared: int = 0
        self._last_error: Optional[str] = None
        self._attempts: List[RecoveryAttempt] = []
        self._released_for_current_loss: bool = False

    @property
    def state(self) -> RecoveryState:
        with self._lock:
            return self._state

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    @property
    def can_restart(self) -> bool:
        """A cancelled session can never be restarted."""
        with self._lock:
            return self._state != RecoveryState.CANCELLED and not self._cancel_event.is_set()

    def get_status(self) -> RecoveryStatus:
        """Return an immutable snapshot of recovery state and telemetry."""
        with self._lock:
            return RecoveryStatus(
                state=self._state,
                loss_count=self._loss_count,
                recovery_attempts=self._recovery_attempts,
                successful_recoveries=self._successful_recoveries,
                failed_recoveries=self._failed_recoveries,
                resources_released=self._resources_released,
                buffers_cleared=self._buffers_cleared,
                cancelled=self._cancel_event.is_set(),
                last_error=self._last_error,
                attempts=tuple(self._attempts),
            )

    def _safe_release(self, on_release: Optional[Callable[[], None]]) -> None:
        if on_release is None:
            return
        try:
            on_release()
        except Exception as exc:
            logger.warning("Ignoring error while releasing audio resource: %s", exc)
        with self._lock:
            self._resources_released += 1

    def _safe_clear_buffer(self, buffer: Optional[BoundedAudioBuffer]) -> None:
        if buffer is None:
            return
        buffer.clear()
        with self._lock:
            self._buffers_cleared += 1

    def mark_healthy(self) -> None:
        """Mark device healthy after successful capture (no-op if cancelled)."""
        with self._lock:
            if self._cancel_event.is_set() or self._state == RecoveryState.CANCELLED:
                return
            self._state = RecoveryState.HEALTHY
            self._released_for_current_loss = False

    def detect_device_loss(
        self,
        error: Optional[Exception] = None,
        buffer: Optional[BoundedAudioBuffer] = None,
        on_release: Optional[Callable[[], None]] = None,
    ) -> None:
        """Transition into DEVICE_LOST and release/clean resources once."""
        with self._lock:
            if self._cancel_event.is_set() or self._state == RecoveryState.CANCELLED:
                return
            self._state = RecoveryState.DEVICE_LOST
            self._loss_count += 1
            self._last_error = str(error) if error is not None else "Device lost"
            should_release = not self._released_for_current_loss
            self._released_for_current_loss = True

        logger.warning("Audio device loss detected: %s", self._last_error)

        if should_release:
            self._safe_release(on_release)
        if self.config.clear_buffer_on_loss:
            self._safe_clear_buffer(buffer)

    def recover(
        self,
        reconnect_fn: Callable[[], bool],
        buffer: Optional[BoundedAudioBuffer] = None,
        on_release: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Attempt bounded reconnection without crashing or restarting cancelled sessions.

        Args:
            reconnect_fn: Callable returning True on reconnect success, False otherwise.
            buffer: Optional BoundedAudioBuffer to clear on loss/cancel.
            on_release: Optional resource cleanup hook invoked on loss/cancel.

        Returns:
            True if device reconnected successfully; False if failed, exhausted,
            cancelled, or another recovery loop is already active.
        """
        with self._lock:
            if self._cancel_event.is_set() or self._state == RecoveryState.CANCELLED:
                return False
            if self._state == RecoveryState.RECOVERING:
                # Guard against duplicate concurrent recovery streams
                return False
            if self._state not in {RecoveryState.DEVICE_LOST, RecoveryState.FAILED}:
                self._loss_count += 1
            self._state = RecoveryState.RECOVERING
            need_release = not self._released_for_current_loss
            self._released_for_current_loss = True

        if need_release:
            self._safe_release(on_release)
        if self.config.clear_buffer_on_loss:
            self._safe_clear_buffer(buffer)

        for attempt_idx in range(1, self.config.max_retries + 1):
            if self._cancel_event.is_set():
                self._finalize_cancelled(buffer=buffer, on_release=None)
                return False

            if self.config.retry_delay_seconds > 0.0 and attempt_idx > 1:
                self._sleep_func(self.config.retry_delay_seconds)
                if self._cancel_event.is_set():
                    self._finalize_cancelled(buffer=buffer, on_release=None)
                    return False

            with self._lock:
                self._recovery_attempts += 1

            try:
                ok = bool(reconnect_fn())
                error_msg: Optional[str] = None if ok else "Reconnect returned False"
            except Exception as exc:
                ok = False
                error_msg = f"{type(exc).__name__}: {exc}"

            if self._cancel_event.is_set():
                with self._lock:
                    self._attempts.append(
                        RecoveryAttempt(attempt_number=attempt_idx, succeeded=False, error="Cancelled during recovery")
                    )
                self._finalize_cancelled(buffer=buffer, on_release=on_release)
                return False

            with self._lock:
                self._attempts.append(
                    RecoveryAttempt(attempt_number=attempt_idx, succeeded=ok, error=error_msg)
                )

            if ok:
                with self._lock:
                    self._state = RecoveryState.RECOVERED
                    self._successful_recoveries += 1
                    self._last_error = None
                    self._released_for_current_loss = False
                logger.info("Audio device recovered on attempt %d/%d", attempt_idx, self.config.max_retries)
                return True

            with self._lock:
                self._last_error = error_msg
            logger.warning(
                "Device reconnect attempt %d/%d failed: %s",
                attempt_idx,
                self.config.max_retries,
                error_msg,
            )

        with self._lock:
            if self._cancel_event.is_set():
                self._state = RecoveryState.CANCELLED
                return False
            self._state = RecoveryState.FAILED
            self._failed_recoveries += 1
            if self._last_error is None:
                self._last_error = f"Recovery exhausted after {self.config.max_retries} attempt(s)"
        logger.error("Audio device recovery failed: %s", self._last_error)
        return False

    def _finalize_cancelled(
        self,
        buffer: Optional[BoundedAudioBuffer] = None,
        on_release: Optional[Callable[[], None]] = None,
    ) -> None:
        with self._lock:
            self._state = RecoveryState.CANCELLED
            self._last_error = "Session cancelled"
        if self.config.clear_buffer_on_cancel:
            self._safe_clear_buffer(buffer)
        self._safe_release(on_release)

    def cancel(
        self,
        buffer: Optional[BoundedAudioBuffer] = None,
        on_release: Optional[Callable[[], None]] = None,
    ) -> None:
        """Immediately cancel capture or ongoing recovery and clean up resources."""
        already_cancelled = self._cancel_event.is_set()
        self._cancel_event.set()
        with self._lock:
            self._state = RecoveryState.CANCELLED
            self._last_error = "Session cancelled"

        if not already_cancelled:
            logger.info("Audio session cancelled; stopping recovery and releasing resources.")
            if self.config.clear_buffer_on_cancel:
                self._safe_clear_buffer(buffer)
            self._safe_release(on_release)

    def reset_for_new_session(self) -> None:
        """Explicitly clear state for a brand-new session."""
        with self._lock:
            self._cancel_event.clear()
            self._state = RecoveryState.HEALTHY
            self._loss_count = 0
            self._recovery_attempts = 0
            self._successful_recoveries = 0
            self._failed_recoveries = 0
            self._resources_released = 0
            self._buffers_cleared = 0
            self._last_error = None
            self._attempts.clear()
            self._released_for_current_loss = False
