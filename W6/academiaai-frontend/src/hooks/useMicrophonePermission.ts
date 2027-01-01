/**
 * Microphone Permission Lifecycle Hook
 *
 * Manages all 6 required permission states cleanly:
 * - not-requested, requesting, granted, denied, unsupported, error
 *
 * Guarantees:
 * - Never starts audio capture before permission is granted.
 * - Stops all MediaStreamTracks on release and component unmount.
 * - Supports explicit retry from denied/error states.
 */

import { useState, useCallback, useRef, useEffect } from 'react';
import type { MicrophonePermissionState } from '../types/copilot';

export interface UseMicrophonePermissionResult {
  permission: MicrophonePermissionState;
  errorMessage: string | null;
  hasActiveStream: boolean;
  isSupported: boolean;
  requestPermission: () => Promise<MicrophonePermissionState>;
  retryPermission: () => Promise<MicrophonePermissionState>;
  releaseStream: () => void;
}

function checkMediaDevicesSupport(): boolean {
  return (
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices) &&
    typeof navigator.mediaDevices.getUserMedia === 'function'
  );
}

function stopMediaStream(stream: MediaStream | null): void {
  if (!stream) return;
  for (const track of stream.getTracks()) {
    track.stop();
  }
}

function classifyMicrophoneError(err: unknown): {
  state: MicrophonePermissionState;
  message: string;
} {
  if (err && typeof err === 'object' && 'name' in err) {
    const errorName = String((err as { name: unknown }).name);
    const rawMessage =
      'message' in err && typeof (err as { message: unknown }).message === 'string'
        ? (err as { message: string }).message
        : '';

    if (
      errorName === 'NotAllowedError' ||
      errorName === 'PermissionDeniedError' ||
      errorName === 'SecurityError'
    ) {
      return {
        state: 'denied',
        message:
          'Microphone access was denied. Enable microphone permission in your browser settings and retry.',
      };
    }

    if (
      errorName === 'NotFoundError' ||
      errorName === 'DevicesNotFoundError' ||
      errorName === 'NotSupportedError'
    ) {
      return {
        state: 'unsupported',
        message:
          'No compatible microphone device was detected or audio capture is unavailable.',
      };
    }

    return {
      state: 'error',
      message: rawMessage || `Unable to access microphone (${errorName}). Please try again.`,
    };
  }

  return {
    state: 'error',
    message:
      err instanceof Error
        ? err.message
        : 'An unexpected error occurred while requesting microphone access.',
  };
}

export function useMicrophonePermission(): UseMicrophonePermissionResult {
  const [permission, setPermission] = useState<MicrophonePermissionState>('not-requested');
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [hasActiveStream, setHasActiveStream] = useState<boolean>(false);

  const streamRef = useRef<MediaStream | null>(null);
  const mountedRef = useRef<boolean>(true);
  const requestingRef = useRef<boolean>(false);

  const releaseStream = useCallback(() => {
    if (streamRef.current) {
      stopMediaStream(streamRef.current);
      streamRef.current = null;
    }
    if (mountedRef.current) {
      setHasActiveStream(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (streamRef.current) {
        stopMediaStream(streamRef.current);
        streamRef.current = null;
      }
    };
  }, []);

  const requestPermission = useCallback(async (): Promise<MicrophonePermissionState> => {
    if (requestingRef.current) {
      return 'requesting';
    }

    if (!checkMediaDevicesSupport()) {
      setPermission('unsupported');
      setErrorMessage(
        'Microphone capture is not supported in this browser or environment (HTTPS/localhost required).'
      );
      setHasActiveStream(false);
      return 'unsupported';
    }

    if (streamRef.current) {
      stopMediaStream(streamRef.current);
      streamRef.current = null;
      setHasActiveStream(false);
    }

    requestingRef.current = true;
    setPermission('requesting');
    setErrorMessage(null);

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });

      if (!mountedRef.current) {
        stopMediaStream(stream);
        return 'not-requested';
      }

      streamRef.current = stream;
      setHasActiveStream(true);
      setPermission('granted');
      setErrorMessage(null);
      return 'granted';
    } catch (err: unknown) {
      if (!mountedRef.current) {
        return 'error';
      }

      const classified = classifyMicrophoneError(err);
      setHasActiveStream(false);
      setPermission(classified.state);
      setErrorMessage(classified.message);
      return classified.state;
    } finally {
      requestingRef.current = false;
    }
  }, []);

  const retryPermission = useCallback(async (): Promise<MicrophonePermissionState> => {
    return requestPermission();
  }, [requestPermission]);

  return {
    permission,
    errorMessage,
    hasActiveStream,
    isSupported: checkMediaDevicesSupport(),
    requestPermission,
    retryPermission,
    releaseStream,
  };
}
