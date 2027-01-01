/**
 * W6 Week 1 / Hardened Foundation Verification Suite
 *
 * Covers:
 * - CopilotApiClient success/errors/retries/timeout (AbortController) & loading state
 * - Deterministic MockApiAdapter separation
 * - Environment-based configuration (VITE_USE_MOCK, VITE_API_BASE_URL, etc.)
 * - 6 microphone permission states, retry, no pre-grant capture, MediaStream cleanup
 * - MockModeBanner accuracy
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, renderHook, act } from '@testing-library/react';
import {
  CopilotApiClient,
  CopilotApiError,
  resolveApiConfig,
} from '../api/copilotApi';
import { MockApiAdapter } from '../mock/mockApiAdapter';
import { useMicrophonePermission } from '../hooks/useMicrophonePermission';
import { MockModeBanner } from '../components/layout/MockModeBanner';
import { VoiceControlPanel } from '../components/voice/VoiceControlPanel';
import type { MicrophoneCaptureStatus } from '../types/copilot';

function createMockStream() {
  const stop = vi.fn();
  const track = { stop, kind: 'audio' } as unknown as MediaStreamTrack;
  const stream = {
    getTracks: () => [track],
  } as unknown as MediaStream;
  return { stream, stop };
}

describe('CopilotApiClient & Deterministic MockApiAdapter', () => {
  let mockAdapter: MockApiAdapter;

  beforeEach(() => {
    mockAdapter = new MockApiAdapter();
    mockAdapter.reset();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it('produces deterministic mock responses for sessions, events, and transcripts', async () => {
    const clientA = new CopilotApiClient({ mockMode: true, mockAdapter: new MockApiAdapter() });
    const clientB = new CopilotApiClient({ mockMode: true, mockAdapter: new MockApiAdapter() });

    const createdA = await clientA.createSession('student-priya');
    const createdB = await clientB.createSession('student-priya');

    expect(createdA.sessionId).toBe('mock-sess-0001');
    expect(createdB.sessionId).toBe('mock-sess-0001');

    const session = await clientA.getSession('mock-sess-0001');
    expect(session.user_id).toBe('student-priya');

    await clientA.transitionSession('mock-sess-0001', 'paused');
    const eventsRes = await clientA.getSessionEvents('mock-sess-0001');
    expect(eventsRes.total).toBe(2);

    const transcriptsRes = await clientA.getTranscripts('mock-sess-0001');
    expect(transcriptsRes.total).toBeGreaterThan(0);
  });

  it('throws typed 404 CopilotApiError for unknown mock session', async () => {
    const client = new CopilotApiClient({ mockMode: true, mockAdapter });
    await expect(client.getSession('missing-sess')).rejects.toMatchObject({
      code: 'SESSION_NOT_FOUND',
      statusCode: 404,
      isRetryable: false,
    });
  });

  it('resolves env configuration with safe mock default', () => {
    vi.stubEnv('VITE_USE_MOCK', 'false');
    vi.stubEnv('VITE_API_BASE_URL', 'https://api.academiaai.example/');
    vi.stubEnv('VITE_API_TIMEOUT_MS', '3200');
    vi.stubEnv('VITE_API_MAX_RETRIES', '3');

    const cfg = resolveApiConfig();
    expect(cfg.mockMode).toBe(false);
    expect(cfg.baseUrl).toBe('https://api.academiaai.example');
    expect(cfg.requestTimeoutMs).toBe(3200);
    expect(cfg.maxRetries).toBe(3);

    vi.stubEnv('VITE_USE_MOCK', 'true');
    expect(resolveApiConfig().mockMode).toBe(true);
  });

  it('tracks loading state and parses structured 4xx error envelopes without retrying', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 404,
      statusText: 'Not Found',
      json: async () => ({
        success: false,
        error: { code: 'SESSION_NOT_FOUND', message: 'Session missing.' },
      }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new CopilotApiClient({
      mockMode: false,
      baseUrl: 'http://localhost:8000',
      maxRetries: 2,
      retryDelayMs: 1,
    });

    const states: boolean[] = [];
    const unsub = client.onLoadingChange((loading) => states.push(loading));

    await expect(client.getSession('bad-id')).rejects.toMatchObject({
      code: 'SESSION_NOT_FOUND',
      statusCode: 404,
      isRetryable: false,
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(states[0]).toBe(true);
    expect(states[states.length - 1]).toBe(false);
    unsub();
  });

  it('retries transient HTTP 5xx errors and recovers', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 503, statusText: 'Unavailable', json: async () => ({}) })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          success: true,
          data: {
            session_id: 'live-ok',
            user_id: 'student-priya',
            state: 'active',
            created_at: '2026-01-15T10:00:00Z',
            updated_at: '2026-01-15T10:00:00Z',
          },
        }),
      });
    vi.stubGlobal('fetch', fetchMock);

    const client = new CopilotApiClient({
      mockMode: false,
      baseUrl: 'http://localhost:8000',
      maxRetries: 2,
      retryDelayMs: 1,
    });

    const session = await client.getSession('live-ok');
    expect(session.session_id).toBe('live-ok');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('aborts hung requests with TIMEOUT error and retries network failures', async () => {
    const abortFetch = vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          const err = new Error('Aborted');
          err.name = 'AbortError';
          reject(err);
        });
      });
    });
    vi.stubGlobal('fetch', abortFetch);

    const timeoutClient = new CopilotApiClient({
      mockMode: false,
      requestTimeoutMs: 20,
      maxRetries: 0,
    });
    await expect(timeoutClient.getSession('slow')).rejects.toMatchObject({
      code: 'TIMEOUT',
      statusCode: 408,
      isRetryable: true,
    });

    const offlineFetch = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
    vi.stubGlobal('fetch', offlineFetch);
    const retryClient = new CopilotApiClient({
      mockMode: false,
      maxRetries: 1,
      retryDelayMs: 1,
    });
    await expect(retryClient.getSession('offline')).rejects.toBeInstanceOf(CopilotApiError);
    expect(offlineFetch).toHaveBeenCalledTimes(2);
  });
});

describe('useMicrophonePermission & MockModeBanner', () => {
  const originalMediaDevices = navigator.mediaDevices;

  afterEach(() => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      writable: true,
      value: originalMediaDevices,
    });
    vi.restoreAllMocks();
  });

  it('covers all 6 permission states and cleans up tracks on release and unmount', async () => {
    const { stream, stop } = createMockStream();
    let resolveMedia!: (s: MediaStream) => void;
    const getUserMedia = vi.fn(
      () => new Promise<MediaStream>((resolve) => { resolveMedia = resolve; })
    );
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      writable: true,
      value: { getUserMedia },
    });

    const { result, unmount } = renderHook(() => useMicrophonePermission());
    expect(result.current.permission).toBe('not-requested');

    let req!: Promise<string>;
    act(() => { req = result.current.requestPermission(); });
    expect(result.current.permission).toBe('requesting');
    expect(result.current.hasActiveStream).toBe(false);

    await act(async () => { resolveMedia(stream); await req; });
    expect(result.current.permission).toBe('granted');
    expect(result.current.hasActiveStream).toBe(true);

    act(() => { result.current.releaseStream(); });
    expect(stop).toHaveBeenCalledTimes(1);

    const denied = new Error('Denied');
    denied.name = 'NotAllowedError';
    getUserMedia.mockRejectedValueOnce(denied);
    await act(async () => { await result.current.requestPermission(); });
    expect(result.current.permission).toBe('denied');

    const hwErr = new Error('Device busy');
    hwErr.name = 'NotReadableError';
    getUserMedia.mockRejectedValueOnce(hwErr);
    await act(async () => { await result.current.retryPermission(); });
    expect(result.current.permission).toBe('error');

    getUserMedia.mockResolvedValueOnce(stream);
    await act(async () => { await result.current.retryPermission(); });
    unmount();
    expect(stop).toHaveBeenCalledTimes(2);

    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      writable: true,
      value: undefined,
    });
    const unsupportedHook = renderHook(() => useMicrophonePermission());
    await act(async () => { await unsupportedHook.result.current.requestPermission(); });
    expect(unsupportedHook.result.current.permission).toBe('unsupported');
  });

  it('renders MockModeBanner accurately and disables Start when mic permission blocked', () => {
    const onRetry = vi.fn();
    const { rerender } = render(<MockModeBanner mockMode={true} baseUrl="http://localhost:8000" />);
    expect(screen.getByText('MOCK MODE')).toBeInTheDocument();

    rerender(<MockModeBanner mockMode={false} baseUrl="https://api.academiaai.test" />);
    expect(screen.getByText('LIVE BACKEND')).toBeInTheDocument();

    const blockedMic: MicrophoneCaptureStatus = {
      isCapturing: false,
      isPaused: false,
      volumeLevel: 0,
      deviceName: 'Studio Array Mic',
      sampleRate: 16000,
      channels: 1,
      permission: 'denied',
      permissionError: 'Access blocked by user.',
    };
    render(
      <VoiceControlPanel
        voiceState="idle"
        audioLevel={0}
        connectionStatus="connected"
        microphoneStatus={blockedMic}
        screenContextEnabled={false}
        onStartListening={vi.fn()}
        onPauseListening={vi.fn()}
        onResumeListening={vi.fn()}
        onStopListening={vi.fn()}
        onSimulatePrompt={vi.fn()}
        onRetryMicPermission={onRetry}
      />
    );
    expect(screen.getByRole('button', { name: /start listening for voice input/i })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /retry permission/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
