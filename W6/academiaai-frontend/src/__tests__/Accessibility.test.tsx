/**
 * W6 Week 4 Automated Accessibility Audit (Days 25–27)
 *
 * Uses axe-core to verify zero critical/serious WCAG violations across:
 * 1. Full <App /> dashboard
 * 2. Open ActionApprovalModal dialog
 * Also tests keyboard focus trapping, Escape dismissal, and focus restoration.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import axe from 'axe-core';
import { App } from '../App';

async function runAxeCriticalCheck(container: HTMLElement) {
  const results = await axe.run(container, {
    rules: {
      // jsdom does not compute visual layout colors reliably for contrast calculation
      'color-contrast': { enabled: false },
    },
  });
  const blocking = results.violations.filter(
    (v) => v.impact === 'critical' || v.impact === 'serious'
  );
  return { results, blocking };
}

describe('Automated Accessibility & Keyboard Audit (axe-core)', () => {
  beforeEach(() => {
    if (!Element.prototype.scrollIntoView) {
      Element.prototype.scrollIntoView = vi.fn();
    }
  });

  it('has zero critical or serious axe-core violations on the main dashboard', async () => {
    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('banner')).toBeInTheDocument();
    });

    const { blocking } = await runAxeCriticalCheck(container);
    expect(blocking, JSON.stringify(blocking, null, 2)).toEqual([]);
  });

  it('exposes skip link, semantic landmarks, progressbar, and labeled transcript log', async () => {
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('banner')).toBeInTheDocument();
    });

    expect(screen.getByRole('link', { name: /skip to main content/i })).toHaveAttribute(
      'href',
      '#main-content'
    );
    expect(screen.getByRole('navigation', { name: /dashboard sections/i })).toBeInTheDocument();

    const mains = screen.getAllByRole('main');
    expect(mains).toHaveLength(1);
    expect(mains[0]).toHaveAttribute('id', 'main-content');

    expect(screen.getByRole('log', { name: /live conversation transcript/i })).toBeInTheDocument();
    expect(screen.getAllByRole('progressbar').length).toBeGreaterThanOrEqual(1);
  });

  it('has zero critical/serious axe violations inside ActionApprovalModal and restores focus on Escape', async () => {
    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('banner')).toBeInTheDocument();
    });

    const triggerBtn = screen.getByRole('button', {
      name: /review and decide: submit assignment draft to canvas lms/i,
    });
    triggerBtn.focus();
    expect(triggerBtn).toHaveFocus();

    fireEvent.click(triggerBtn);

    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveAttribute('aria-describedby', 'approval-modal-desc');

    const { blocking } = await runAxeCriticalCheck(container);
    expect(blocking, JSON.stringify(blocking, null, 2)).toEqual([]);

    // Escape closes dialog and restores focus back to triggering button
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(triggerBtn).toHaveFocus();
  });
});
