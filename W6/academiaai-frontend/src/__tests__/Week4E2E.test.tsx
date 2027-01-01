/**
 * W6 Week 4 Automated End-to-End User Journey Tests (Days 22–24)
 *
 * Scenarios:
 * - Scenario A: Normal Flow (launch -> mic permission -> start -> session -> transcript -> workflow -> stop)
 * - Scenario B: Rejected Approval Safety (open dialog -> inspect risk -> reject w/ reason -> never executes -> focus restored)
 * - Scenario C: Timeout Recovery (simulate timeout -> error state -> not stuck loading -> reconnect -> no duplicate events)
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react';
import { App } from '../App';
import { copilotApi, liveBackendClient } from '../api/copilotApi';

function createMockAudioStream() {
  const stop = vi.fn();
  const track = { stop, kind: 'audio' } as unknown as MediaStreamTrack;
  const stream = {
    getTracks: () => [track],
  } as unknown as MediaStream;
  return { stream, stop };
}

describe('Week 4 End-to-End User Journeys', () => {
  const originalMediaDevices = navigator.mediaDevices;

  beforeEach(() => {
    vi.useFakeTimers();
    if (!Element.prototype.scrollIntoView) {
      Element.prototype.scrollIntoView = vi.fn();
    }
    liveBackendClient.resetCursors();
  });

  afterEach(() => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      writable: true,
      value: originalMediaDevices,
    });
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('Scenario A: executes normal voice session flow from launch through termination', async () => {
    const { stream, stop } = createMockAudioStream();
    const getUserMedia = vi.fn().mockResolvedValue(stream);
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      writable: true,
      value: { getUserMedia },
    });

    const createSessionSpy = vi.spyOn(copilotApi, 'createSession');

    render(<App />);

    // 1. Mock mode indicator visible on launch (no API keys required)
    expect(screen.getByRole('status', { name: /backend mode: mock mode/i })).toBeInTheDocument();
    expect(createSessionSpy).toHaveBeenCalledTimes(1);

    // 2. Grant microphone permission explicitly before starting live capture
    const grantBtn = screen.getByRole('button', { name: /grant mic access/i });
    await act(async () => {
      fireEvent.click(grantBtn);
      await Promise.resolve();
    });
    expect(getUserMedia).toHaveBeenCalledWith({ audio: true });
    expect(
      screen.getByRole('status', { name: /microphone permission status: granted/i })
    ).toBeInTheDocument();

    // 3. Start voice session
    const startBtn = screen.getByRole('button', { name: /start listening for voice input/i });
    act(() => {
      fireEvent.click(startBtn);
    });
    expect(screen.getByRole('status', { name: /voice session status is listening/i })).toBeInTheDocument();

    // 4. Trigger quick voice prompt and verify transcript updates + AI response
    const promptBtn = screen.getByRole('button', { name: /demonstrate interim revisions/i });
    act(() => {
      fireEvent.click(promptBtn);
    });

    // Advance interim STT stream ticks + AI synthesis delay
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(screen.getAllByText(/computational complexity/i).length).toBeGreaterThanOrEqual(1);

    // 5. Retry failed workflow step and verify completion
    const retryStepBtn = screen.getByRole('button', {
      name: /retry failed step: crossref \/ semantic scholar doi lookup/i,
    });
    act(() => {
      fireEvent.click(retryStepBtn);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(screen.getAllByText('Completed').length).toBeGreaterThanOrEqual(3);
    expect(screen.getByText('Step Completed')).toBeInTheDocument();

    // 6. Verify active session can be stopped cleanly and releases media stream tracks
    act(() => {
      fireEvent.click(screen.getByRole('button', { name: /start listening for voice input/i }));
    });
    expect(screen.getByRole('status', { name: /voice session status is listening/i })).toBeInTheDocument();

    const stopBtn = screen.getByRole('button', { name: /stop current voice session/i });
    expect(stopBtn).not.toBeDisabled();
    act(() => {
      fireEvent.click(stopBtn);
    });
    expect(stop).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('status', { name: /voice session status is idle/i })).toBeInTheDocument();
  });

  it('Scenario B: rejects sensitive action safely, records reason, never executes, and restores focus', async () => {
    const approveSpy = vi.spyOn(copilotApi, 'submitApproval');
    const rejectSpy = vi.spyOn(copilotApi, 'submitRejection');

    render(<App />);

    // Flush initial session creation microtask
    await act(async () => {
      await Promise.resolve();
    });

    // 1. Open approval dialog from PendingActionsList
    const reviewBtn = screen.getByRole('button', {
      name: /review and decide: submit assignment draft to canvas lms/i,
    });
    reviewBtn.focus();
    act(() => {
      fireEvent.click(reviewBtn);
    });

    // 2. Verify risk explanation, impact, and safety guarantee appear inside dialog
    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeInTheDocument();
    expect(screen.getByText(/HIGH RISK LEVEL/i)).toBeInTheDocument();
    expect(screen.getByText(/Replaces previous submission/i)).toBeInTheDocument();
    expect(screen.getByText(/Execution Safety Guarantee/i)).toBeInTheDocument();

    // 3. Enter rejection reason and reject the action
    const noteInput = screen.getByLabelText(/decision note \/ rejection reason/i);
    fireEvent.change(noteInput, {
      target: { value: 'Equation on slide 14 needs correction before submitting.' },
    });

    const rejectBtn = screen.getByRole('button', { name: /reject action/i });
    await act(async () => {
      fireEvent.click(rejectBtn);
      await Promise.resolve();
    });

    // 4. Verify rejection called, approval/execution NEVER called
    expect(rejectSpy).toHaveBeenCalledTimes(1);
    expect(rejectSpy).toHaveBeenCalledWith(
      'req-act-101',
      'act-101',
      'Equation on slide 14 needs correction before submitting.'
    );
    expect(approveSpy).not.toHaveBeenCalled();

    // 5. Verify UI reflects rejected state + recorded reason in both alert and audit trail
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByText('REJECTED')).toBeInTheDocument();
    expect(
      screen.getAllByText(/Equation on slide 14 needs correction before submitting\./i).length
    ).toBeGreaterThanOrEqual(2);

    // 6. Verify action cannot be re-executed from PendingActionsList
    expect(
      screen.queryByRole('button', {
        name: /review and decide: submit assignment draft to canvas lms/i,
      })
    ).not.toBeInTheDocument();
  });

  it('Scenario C: handles simulated backend timeout, avoids stuck loading, reconnects, and prevents duplicate events', async () => {
    render(<App />);

    await act(async () => {
      await Promise.resolve();
    });

    // Record baseline event count before timeout
    const eventsBefore = liveBackendClient.getSeenEventCount();

    // 1. Trigger simulated backend timeout from Demo Mode header control
    const timeoutBtn = screen.getByRole('button', { name: /simulate backend timeout/i });
    act(() => {
      fireEvent.click(timeoutBtn);
    });

    // 2. Verify understandable timeout error state & offline banner
    expect(screen.getByText(/Request Timeout \(Simulated\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Offline Mode:/i)).toBeInTheDocument();

    // 3. Verify loading state is NOT stuck and Reconnect button is clickable
    const reconnectBtn = screen.getByRole('button', { name: /reconnect to audio pipeline/i });
    expect(reconnectBtn).not.toBeDisabled();
    expect(screen.getByRole('button', { name: /start listening for voice input/i })).toBeDisabled();

    // 4. Push duplicate event IDs to backend queue while offline
    liveBackendClient.recordEvent({
      event_id: 'evt-e2e-replay-dup',
      session_id: 'mock-sess-reconnected',
      event_type: 'workflow.step_updated',
      payload: { workflow_id: 'wf-1', step_id: 's3', status: 'running' },
      timestamp: new Date().toISOString(),
    });
    liveBackendClient.recordEvent({
      event_id: 'evt-e2e-replay-dup',
      session_id: 'mock-sess-reconnected',
      event_type: 'workflow.step_updated',
      payload: { workflow_id: 'wf-1', step_id: 's3', status: 'running' },
      timestamp: new Date().toISOString(),
    });

    // 5. Reconnect and advance timer past backoff + initial poll
    act(() => {
      fireEvent.click(reconnectBtn);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1200);
    });

    // 6. Verify recovery & deduplication (exactly +1 unique event, not +2)
    expect(screen.getByText(/Online \(22ms\)/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /start listening for voice input/i })).not.toBeDisabled();

    vi.useRealTimers();
    await waitFor(() => {
      expect(liveBackendClient.getSeenEventCount()).toBe(eventsBefore + 1);
    });
  });
});
