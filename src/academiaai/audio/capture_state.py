"""UI-facing capture-state indicator for Worker 1 (D22–D24).

Derives deterministic UI capture states strictly from the existing
`AudioLifecycleController` (`LifecycleState`) and `DeviceRecoveryManager`
(`RecoveryState`) without duplicating lifecycle state definitions.

Required UI states:
- RECORDING: Session is RUNNING and device is healthy/recovered (not cancelled/lost).
- PAUSED: Session is PAUSED, or device is temporarily lost/recovering.
- STOPPED: Session is IDLE, STOPPED, CANCELLED, or recovery FAILED.
"""

from __future__ import annotations

import enum
from typing import Callable, List, Optional

from .lifecycle import AudioLifecycleController, LifecycleState
from .recovery import DeviceRecoveryManager, RecoveryState


class CaptureState(str, enum.Enum):
    """Simplified UI-facing audio capture indicator state."""

    RECORDING = "RECORDING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"


CaptureStateListener = Callable[[CaptureState, CaptureState], None]


def derive_capture_state(
    lifecycle_state: LifecycleState,
    recovery_state: Optional[RecoveryState] = None,
) -> CaptureState:
    """Deterministically map existing lifecycle and recovery states to UI CaptureState."""
    if recovery_state is not None:
        if recovery_state in {RecoveryState.CANCELLED, RecoveryState.FAILED}:
            return CaptureState.STOPPED
        if recovery_state in {RecoveryState.DEVICE_LOST, RecoveryState.RECOVERING}:
            return CaptureState.PAUSED

    if lifecycle_state == LifecycleState.RUNNING:
        return CaptureState.RECORDING
    if lifecycle_state == LifecycleState.PAUSED:
        return CaptureState.PAUSED
    return CaptureState.STOPPED


class CaptureStateMonitor:
    """Observable UI capture-state facade over existing W1 controllers."""

    def __init__(
        self,
        lifecycle: AudioLifecycleController,
        recovery: Optional[DeviceRecoveryManager] = None,
    ) -> None:
        self._lifecycle = lifecycle
        self._recovery = recovery
        self._listeners: List[CaptureStateListener] = []
        self._last_state: CaptureState = self.get_state()

    def get_state(self) -> CaptureState:
        """Query the live UI capture state directly from pipeline controllers."""
        recovery_state = self._recovery.state if self._recovery is not None else None
        return derive_capture_state(self._lifecycle.state, recovery_state)

    def add_listener(self, listener: CaptureStateListener) -> None:
        """Register a callback invoked as `(old_state, new_state)` on state change."""
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: CaptureStateListener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def notify(self) -> CaptureState:
        """Re-evaluate state and notify listeners only if the state changed."""
        current = self.get_state()
        if current != self._last_state:
            previous = self._last_state
            self._last_state = current
            for listener in list(self._listeners):
                listener(previous, current)
        return current
