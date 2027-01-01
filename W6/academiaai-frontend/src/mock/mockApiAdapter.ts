/**
 * Deterministic Mock Backend Adapter
 *
 * Cleanly separates mock API responses from live HTTP integration in CopilotApiClient.
 * Supports deterministic session/event/transcript flows and simulated timeout errors
 * for repeatable Week 4 E2E testing and Demo Mode.
 */

import type {
  AcademicSourceReference,
  CreateSessionRequest,
  ScreenContextData,
  SessionCreateResponse,
  SessionEventRecord,
  SessionEventsResponse,
  SessionRecord,
  SessionState,
  SingleSessionResponse,
  TranscriptItem,
  TranscriptResponse,
} from '../types/copilot';
import {
  INITIAL_ACADEMIC_SOURCES,
  INITIAL_SCREEN_CONTEXT,
  INITIAL_TRANSCRIPTS,
} from './mockData';

const DETERMINISTIC_BASE_TIME = '2026-01-15T10:00:00.000Z';

export interface MockAdapterError extends Error {
  code: string;
  statusCode: number;
}

function createMockError(message: string, code: string, statusCode: number): MockAdapterError {
  const error = new Error(message) as MockAdapterError;
  error.name = 'MockAdapterError';
  error.code = code;
  error.statusCode = statusCode;
  return error;
}

export class MockApiAdapter {
  private sessionCounter = 0;
  private eventCounter = 0;
  private sessions = new Map<string, SessionRecord>();
  private eventsBySession = new Map<string, SessionEventRecord[]>();
  private transcriptsBySession = new Map<string, TranscriptItem[]>();
  private screenContext: ScreenContextData = { ...INITIAL_SCREEN_CONTEXT };

  public reset(): void {
    this.sessionCounter = 0;
    this.eventCounter = 0;
    this.sessions.clear();
    this.eventsBySession.clear();
    this.transcriptsBySession.clear();
    this.screenContext = { ...INITIAL_SCREEN_CONTEXT };
  }

  private nextTimestamp(): string {
    const baseMs = Date.parse(DETERMINISTIC_BASE_TIME);
    return new Date(baseMs + this.eventCounter * 1000).toISOString();
  }

  public async createSession(request: CreateSessionRequest): Promise<SessionCreateResponse> {
    this.sessionCounter += 1;
    this.eventCounter += 1;

    const paddedId = String(this.sessionCounter).padStart(4, '0');
    const sessionId = `mock-sess-${paddedId}`;
    const eventId = `mock-evt-${String(this.eventCounter).padStart(4, '0')}`;
    const timestamp = this.nextTimestamp();

    const session: SessionRecord = {
      session_id: sessionId,
      user_id: request.user_id,
      state: 'active',
      metadata: {
        mode: 'mock',
        team: 'SDE 7',
        workstream: 'W6',
        ...(request.metadata ?? {}),
      },
      created_at: timestamp,
      updated_at: timestamp,
    };

    const event: SessionEventRecord = {
      event_id: eventId,
      session_id: sessionId,
      event_type: 'session.started',
      payload: {
        message: 'Deterministic mock voice session initialized',
        bot_name: 'AcademiaAI-Voicebot',
        sample_rate_hz: 16000,
        mock_mode: true,
      },
      timestamp,
    };

    this.sessions.set(sessionId, session);
    this.eventsBySession.set(sessionId, [event]);
    this.transcriptsBySession.set(
      sessionId,
      INITIAL_TRANSCRIPTS.map((item) => ({ ...item }))
    );

    return {
      success: true,
      data: {
        session: { ...session },
        event: { ...event },
      },
    };
  }

  public async getSession(sessionId: string): Promise<SingleSessionResponse> {
    const session = this.sessions.get(sessionId);
    if (!session) {
      throw createMockError(`Mock session not found: ${sessionId}`, 'SESSION_NOT_FOUND', 404);
    }
    return {
      success: true,
      data: { ...session },
    };
  }

  public async transitionSession(
    sessionId: string,
    targetState: SessionState
  ): Promise<SingleSessionResponse> {
    const existing = this.sessions.get(sessionId);
    const previousState: SessionState = existing?.state ?? 'active';
    this.eventCounter += 1;
    const timestamp = this.nextTimestamp();

    const updated: SessionRecord = existing
      ? { ...existing, state: targetState, updated_at: timestamp }
      : {
          session_id: sessionId,
          user_id: 'student-priya',
          state: targetState,
          metadata: { mode: 'mock' },
          created_at: timestamp,
          updated_at: timestamp,
        };

    this.sessions.set(sessionId, updated);

    const events = this.eventsBySession.get(sessionId) ?? [];
    events.push({
      event_id: `mock-evt-${String(this.eventCounter).padStart(4, '0')}`,
      session_id: sessionId,
      event_type: 'session.state_changed',
      payload: {
        previous_state: previousState,
        new_state: targetState,
      },
      timestamp,
    });
    this.eventsBySession.set(sessionId, events);

    return {
      success: true,
      data: { ...updated },
    };
  }

  public async getSessionEvents(sessionId: string): Promise<SessionEventsResponse> {
    const session = this.sessions.get(sessionId);
    if (!session) {
      throw createMockError(`Mock session not found: ${sessionId}`, 'SESSION_NOT_FOUND', 404);
    }
    const events = this.eventsBySession.get(sessionId) ?? [];
    return {
      success: true,
      session_id: sessionId,
      events: events.map((ev) => ({ ...ev, payload: { ...ev.payload } })),
      total: events.length,
    };
  }

  public async getTranscripts(sessionId: string): Promise<TranscriptResponse> {
    const segments =
      this.transcriptsBySession.get(sessionId) ??
      INITIAL_TRANSCRIPTS.map((item) => ({ ...item }));

    return {
      success: true,
      session_id: sessionId,
      segments: segments.map((seg) => ({ ...seg })),
      total: segments.length,
    };
  }

  public async updateScreenContext(enabled: boolean): Promise<ScreenContextData> {
    this.screenContext = {
      ...this.screenContext,
      captureEnabled: enabled,
      permission: enabled ? 'granted' : 'not-requested',
      timestamp: '10:00:05',
      synthetic: true,
    };
    return { ...this.screenContext };
  }

  public async getAcademicSources(): Promise<AcademicSourceReference[]> {
    return INITIAL_ACADEMIC_SOURCES.map((source) => ({ ...source }));
  }
}

export const defaultMockApiAdapter = new MockApiAdapter();
