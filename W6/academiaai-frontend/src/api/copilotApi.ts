/**
 * Typed API Client for AcademiaAI Voice Co-Pilot
 * Connects Frontend (W6) with backend session state machine (W5),
 * STT speech transcript engine (W2), and Context & Reasoning (W3).
 *
 * Mock mode is the deterministic default, configured via environment variables:
 * - VITE_USE_MOCK (default: "true")
 * - VITE_API_BASE_URL (default: "http://localhost:8000")
 * - VITE_API_TIMEOUT_MS (default: 5000)
 * - VITE_API_MAX_RETRIES (default: 2)
 */

import type {
  AcademicSourceReference,
  ApiErrorEnvelope,
  ApprovalDecisionPayload,
  CreateSessionRequest,
  ScreenContextData,
  SessionCreateResponse,
  SessionEventsResponse,
  SessionRecord,
  SessionState,
  SingleSessionResponse,
  StreamSubscriptionOptions,
  TranscriptItem,
  TranscriptResponse,
} from '../types/copilot';
import { MockApiAdapter, defaultMockApiAdapter } from '../mock/mockApiAdapter';
import {
  liveBackendClient,
  LiveBackendClient,
  BackendIntegrationError,
  calculateExponentialBackoff,
} from './liveBackendClient';

export { liveBackendClient, LiveBackendClient, BackendIntegrationError, calculateExponentialBackoff };

export interface ApiClientConfig {
  baseUrl?: string;
  mockMode?: boolean;
  requestTimeoutMs?: number;
  maxRetries?: number;
  retryDelayMs?: number;
  mockAdapter?: MockApiAdapter;
}

export interface ResolvedApiConfig {
  baseUrl: string;
  mockMode: boolean;
  requestTimeoutMs: number;
  maxRetries: number;
  retryDelayMs: number;
}

export type LoadingStateListener = (isLoading: boolean, activeRequests: number) => void;

export class CopilotApiError extends Error {
  public readonly code: string;
  public readonly statusCode?: number;
  public readonly isRetryable: boolean;
  public readonly details?: unknown;

  constructor(
    message: string,
    code: string = 'API_ERROR',
    statusCode?: number,
    details?: unknown,
    isRetryable: boolean = false
  ) {
    super(message);
    this.name = 'CopilotApiError';
    this.code = code;
    this.statusCode = statusCode;
    this.details = details;
    this.isRetryable = isRetryable;
  }
}

function isApiErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  if (!value || typeof value !== 'object') return false;
  const record = value as Record<string, unknown>;
  if (record.success !== false || !record.error || typeof record.error !== 'object') return false;
  const errorObj = record.error as Record<string, unknown>;
  return typeof errorObj.code === 'string' && typeof errorObj.message === 'string';
}

function isMockAdapterError(
  err: unknown
): err is { message: string; code: string; statusCode: number } {
  if (!err || typeof err !== 'object') return false;
  const record = err as Record<string, unknown>;
  return (
    typeof record.message === 'string' &&
    typeof record.code === 'string' &&
    typeof record.statusCode === 'number'
  );
}

function isRetryableHttpStatus(status: number): boolean {
  return status === 408 || status === 429 || status >= 500;
}

function parsePositiveInt(raw: string | undefined, fallback: number): number {
  if (!raw) return fallback;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

export function resolveApiConfig(overrides: ApiClientConfig = {}): ResolvedApiConfig {
  const env =
    typeof import.meta !== 'undefined' && import.meta.env
      ? (import.meta.env as Record<string, string | undefined>)
      : {};

  const envBaseUrl = env.VITE_API_BASE_URL;
  const envMockMode = env.VITE_USE_MOCK !== undefined ? env.VITE_USE_MOCK !== 'false' : true;
  const envTimeout = parsePositiveInt(env.VITE_API_TIMEOUT_MS, 5000);
  const envMaxRetries = parsePositiveInt(env.VITE_API_MAX_RETRIES, 2);

  return {
    baseUrl: (overrides.baseUrl ?? envBaseUrl ?? 'http://localhost:8000').replace(/\/+$/, ''),
    mockMode: overrides.mockMode ?? envMockMode,
    requestTimeoutMs: overrides.requestTimeoutMs ?? envTimeout,
    maxRetries: overrides.maxRetries ?? envMaxRetries,
    retryDelayMs: overrides.retryDelayMs ?? 250,
  };
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

export class CopilotApiClient {
  private readonly config: ResolvedApiConfig;
  private readonly mockAdapter: MockApiAdapter;
  private activeSessionId: string | null = null;
  private currentSessionState: SessionState = 'idle';
  private activeRequestCount = 0;
  private loadingListeners = new Set<LoadingStateListener>();

  constructor(config: ApiClientConfig = {}) {
    this.config = resolveApiConfig(config);
    this.mockAdapter = config.mockAdapter ?? defaultMockApiAdapter;
  }

  public getConfig(): ResolvedApiConfig {
    return { ...this.config };
  }

  public isMockMode(): boolean {
    return this.config.mockMode;
  }

  public getSessionId(): string | null {
    return this.activeSessionId;
  }

  public getSessionState(): SessionState {
    return this.currentSessionState;
  }

  public getActiveRequestCount(): number {
    return this.activeRequestCount;
  }

  public isLoading(): boolean {
    return this.activeRequestCount > 0;
  }

  public onLoadingChange(listener: LoadingStateListener): () => void {
    this.loadingListeners.add(listener);
    return () => {
      this.loadingListeners.delete(listener);
    };
  }

  private beginRequest(): void {
    this.activeRequestCount += 1;
    this.emitLoadingState();
  }

  private endRequest(): void {
    this.activeRequestCount = Math.max(0, this.activeRequestCount - 1);
    this.emitLoadingState();
  }

  private emitLoadingState(): void {
    const loading = this.activeRequestCount > 0;
    for (const listener of this.loadingListeners) {
      listener(loading, this.activeRequestCount);
    }
  }

  private async trackLoading<T>(operation: () => Promise<T>): Promise<T> {
    this.beginRequest();
    try {
      return await operation();
    } finally {
      this.endRequest();
    }
  }

  private async fetchJson<T>(
    path: string,
    init: RequestInit = {},
    fallbackCode: string = 'HTTP_ERROR'
  ): Promise<T> {
    const url = `${this.config.baseUrl}${path}`;
    const totalAttempts = this.config.maxRetries + 1;
    let lastError: CopilotApiError | null = null;

    for (let attempt = 0; attempt < totalAttempts; attempt += 1) {
      const controller = new AbortController();
      let didTimeout = false;
      const timeoutId = setTimeout(() => {
        didTimeout = true;
        controller.abort();
      }, this.config.requestTimeoutMs);

      try {
        const response = await fetch(url, {
          ...init,
          headers: {
            'Content-Type': 'application/json',
            ...(init.headers ?? {}),
          },
          signal: controller.signal,
        });

        clearTimeout(timeoutId);

        if (!response.ok) {
          let errorCode = fallbackCode;
          let errorMessage = `HTTP ${response.status}: ${response.statusText || 'Request failed'}`;
          let errorDetails: unknown;

          try {
            const parsedError: unknown = await response.json();
            if (isApiErrorEnvelope(parsedError)) {
              errorCode = parsedError.error.code;
              errorMessage = parsedError.error.message;
              errorDetails = parsedError.error.details;
            }
          } catch {
            // Non-JSON error body; keep HTTP status message.
          }

          const retryable = isRetryableHttpStatus(response.status);
          const apiErr = new CopilotApiError(
            errorMessage,
            errorCode,
            response.status,
            errorDetails,
            retryable
          );

          if (retryable && attempt < totalAttempts - 1) {
            lastError = apiErr;
            await delay(this.config.retryDelayMs * Math.pow(2, attempt));
            continue;
          }

          throw apiErr;
        }

        const json: unknown = await response.json();
        return json as T;
      } catch (err: unknown) {
        clearTimeout(timeoutId);

        if (err instanceof CopilotApiError) {
          throw err;
        }

        const isAbort =
          didTimeout ||
          (err instanceof Error && err.name === 'AbortError') ||
          (typeof err === 'object' && err !== null && 'name' in err && (err as { name: unknown }).name === 'AbortError');

        const apiErr = isAbort
          ? new CopilotApiError(
              `Request timed out after ${this.config.requestTimeoutMs}ms`,
              'TIMEOUT',
              408,
              err,
              true
            )
          : new CopilotApiError(
              'Network error connecting to backend service',
              'NETWORK_OFFLINE',
              0,
              err,
              true
            );

        if (apiErr.isRetryable && attempt < totalAttempts - 1) {
          lastError = apiErr;
          await delay(this.config.retryDelayMs * Math.pow(2, attempt));
          continue;
        }

        throw apiErr;
      }
    }

    throw (
      lastError ??
      new CopilotApiError('Request failed after retries', fallbackCode, undefined, undefined, false)
    );
  }

  private async runMock<T>(operation: () => Promise<T>): Promise<T> {
    try {
      return await operation();
    } catch (err: unknown) {
      if (isMockAdapterError(err)) {
        throw new CopilotApiError(err.message, err.code, err.statusCode, err, false);
      }
      throw new CopilotApiError(
        err instanceof Error ? err.message : 'Mock backend error',
        'MOCK_ERROR',
        500,
        err,
        false
      );
    }
  }

  public async createSession(
    userId: string = 'student-priya',
    metadata?: CreateSessionRequest['metadata']
  ): Promise<{ sessionId: string; state: SessionState }> {
    return this.trackLoading(async () => {
      const requestBody: CreateSessionRequest = { user_id: userId, metadata };

      if (this.config.mockMode) {
        const mockRes = await this.runMock(() => this.mockAdapter.createSession(requestBody));
        this.activeSessionId = mockRes.data.session.session_id;
        this.currentSessionState = mockRes.data.session.state;
        return { sessionId: this.activeSessionId, state: this.currentSessionState };
      }

      const json = await this.fetchJson<SessionCreateResponse>(
        '/sessions/mock',
        {
          method: 'POST',
          body: JSON.stringify(requestBody),
        },
        'SESSION_CREATE_FAILED'
      );

      this.activeSessionId = json.data.session.session_id;
      this.currentSessionState = json.data.session.state || 'active';
      return { sessionId: this.activeSessionId, state: this.currentSessionState };
    });
  }

  public async getSession(sessionId: string): Promise<SessionRecord> {
    return this.trackLoading(async () => {
      if (this.config.mockMode) {
        const mockRes = await this.runMock(() => this.mockAdapter.getSession(sessionId));
        this.activeSessionId = mockRes.data.session_id;
        this.currentSessionState = mockRes.data.state;
        return mockRes.data;
      }

      const json = await this.fetchJson<SingleSessionResponse>(
        `/sessions/${encodeURIComponent(sessionId)}`,
        { method: 'GET' },
        'SESSION_NOT_FOUND'
      );

      this.currentSessionState = json.data.state;
      return json.data;
    });
  }

  public async getSessionEvents(sessionId: string): Promise<SessionEventsResponse> {
    return this.trackLoading(async () => {
      if (this.config.mockMode) {
        return this.runMock(() => this.mockAdapter.getSessionEvents(sessionId));
      }

      return this.fetchJson<SessionEventsResponse>(
        `/sessions/${encodeURIComponent(sessionId)}/events`,
        { method: 'GET' },
        'EVENTS_FETCH_FAILED'
      );
    });
  }

  public async getTranscripts(sessionId: string): Promise<TranscriptResponse> {
    return this.trackLoading(async () => {
      if (this.config.mockMode) {
        return this.runMock(() => this.mockAdapter.getTranscripts(sessionId));
      }

      return this.fetchJson<TranscriptResponse>(
        `/sessions/${encodeURIComponent(sessionId)}/transcripts`,
        { method: 'GET' },
        'TRANSCRIPTS_FETCH_FAILED'
      );
    });
  }

  public async transitionSession(
    sessionId: string,
    targetState: SessionState
  ): Promise<{ success: boolean; state: SessionState }> {
    return this.trackLoading(async () => {
      if (this.config.mockMode) {
        const mockRes = await this.runMock(() =>
          this.mockAdapter.transitionSession(sessionId, targetState)
        );
        this.currentSessionState = mockRes.data.state;
        return { success: true, state: this.currentSessionState };
      }

      const json = await this.fetchJson<SingleSessionResponse>(
        `/sessions/${encodeURIComponent(sessionId)}/transition`,
        {
          method: 'POST',
          body: JSON.stringify({ target_state: targetState }),
        },
        'INVALID_TRANSITION'
      );

      this.currentSessionState = json.data.state || targetState;
      return { success: true, state: this.currentSessionState };
    });
  }

  public async pauseSession(sessionId: string): Promise<void> {
    await this.transitionSession(sessionId, 'paused');
  }

  public async resumeSession(sessionId: string): Promise<void> {
    await this.transitionSession(sessionId, 'active');
  }

  public async stopSession(sessionId: string): Promise<void> {
    await this.transitionSession(sessionId, 'completed');
  }

  public async updateScreenContext(enabled: boolean): Promise<ScreenContextData> {
    return this.trackLoading(async () => {
      if (this.config.mockMode) {
        return this.runMock(() => this.mockAdapter.updateScreenContext(enabled));
      }

      return this.fetchJson<ScreenContextData>(
        '/context/screen',
        {
          method: 'POST',
          body: JSON.stringify({ capture_enabled: enabled }),
        },
        'SCREEN_CONTEXT_ERROR'
      );
    });
  }

  public async getAcademicSources(): Promise<AcademicSourceReference[]> {
    return this.trackLoading(async () => {
      if (this.config.mockMode) {
        return this.runMock(() => this.mockAdapter.getAcademicSources());
      }

      return this.fetchJson<AcademicSourceReference[]>(
        '/context/sources',
        { method: 'GET' },
        'SOURCES_FETCH_FAILED'
      );
    });
  }

  public streamTranscriptUtterance(
    utteranceText: string,
    callbacks: {
      onInterim: (segment: TranscriptItem) => void;
      onFinal: (segment: TranscriptItem) => void;
    }
  ): () => void {
    const stableSegmentId = `seg-stt-${Date.now().toString(36)}`;
    const words = utteranceText.split(' ');
    let currentWordIndex = 0;
    let cancelled = false;

    const stepCount = Math.min(4, Math.max(2, Math.floor(words.length / 2)));
    const wordsPerStep = Math.max(1, Math.ceil(words.length / stepCount));

    let revisionCounter = 0;

    const interval = setInterval(() => {
      if (cancelled) {
        clearInterval(interval);
        return;
      }

      currentWordIndex = Math.min(words.length, currentWordIndex + wordsPerStep);
      const isLastStep = currentWordIndex >= words.length;
      revisionCounter += 1;

      const partialText = words.slice(0, currentWordIndex).join(' ');
      const now = new Date().toLocaleTimeString([], {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      });

      const segment: TranscriptItem = {
        id: stableSegmentId,
        speaker: 'user',
        speakerId: 'Student (You)',
        text: partialText,
        timestamp: now,
        startTime: 0.0,
        endTime: +(revisionCounter * 0.4).toFixed(1),
        confidence: isLastStep ? 0.98 : +(0.75 + revisionCounter * 0.06).toFixed(2),
        isFinal: isLastStep,
        language: 'en-US',
        revisionCount: revisionCounter,
        isRevision: true,
      };

      if (isLastStep) {
        clearInterval(interval);
        callbacks.onFinal(segment);
      } else {
        callbacks.onInterim(segment);
      }
    }, 450);

    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }

  public subscribeToEvents(
    sessionId: string,
    options: StreamSubscriptionOptions
  ): () => void {
    return liveBackendClient.subscribeToEvents(sessionId, options);
  }

  public async submitApproval(
    requestId: string,
    actionId: string,
    note?: string
  ): Promise<ApprovalDecisionPayload> {
    return liveBackendClient.submitApproval(requestId, actionId, note);
  }

  public async submitRejection(
    requestId: string,
    actionId: string,
    reason?: string
  ): Promise<ApprovalDecisionPayload> {
    return liveBackendClient.submitRejection(requestId, actionId, reason);
  }
}

export const copilotApi = new CopilotApiClient();
