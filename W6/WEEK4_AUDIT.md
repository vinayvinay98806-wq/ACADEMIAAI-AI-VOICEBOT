# W6 Week 4 Audit â€” Weeks 1â€“3 Baseline & Hardening Plan

**Workstream:** W6 â€“ Frontend & UX (Priya)
**Branch:** `feat/w6-week4-hardening-e2e` (branched from `feat/w6-week3-backend-workflow` @ `fda5cba`)
**Workspace:** `W6/academiaai-frontend/`
**Audit Date:** 2027-01-01

> **Repository Configuration Note:** This workspace tracks `vinayvinay98806-wq/AI-VOICE-BOT` (`origin`) and `vinayvinay98806-wq/ACADEMIAAI-AI-VOICEBOT.git` (`destination`) with top-level folders `W1/`â€“`W6/`. Working inside `W6/academiaai-frontend/` on `feat/w6-week4-hardening-e2e` (based on `fda5cba`) was explicitly approved to preserve Weeks 2â€“3 commits (`0c8cde3`, `fda5cba`).

---

## 1. Existing Architecture & Files Audited

| Layer | Files Inspected | Notes |
| :--- | :--- | :--- |
| **Root Shell** | `src/App.tsx`, `src/main.tsx`, `index.html` | 3-column dark glassmorphic dashboard; single `<main>` |
| **Types** | `src/types/copilot.ts` | Voice, session, transcript, workflow (8 statuses), approval, privacy, backend event types |
| **API Layer** | `src/api/copilotApi.ts`, `src/api/liveBackendClient.ts` | `LiveBackendClient` has replay/backoff/dedup; `copilotApi.ts` lacks timeout/retry/env config |
| **State Hook** | `src/hooks/useVoiceCopilot.ts` | Central session, transcript, workflow, approval, privacy, notification state |
| **UI Components** | `Header.tsx`, `AlertBanner.tsx`, `VoiceControlPanel.tsx`, `AudioWaveform.tsx`, `ContextSourcePanel.tsx`, `PrivacyPanel.tsx`, `TranscriptPanel.tsx`, `AIResponsePanel.tsx`, `WorkflowTracker.tsx`, `PendingActionsList.tsx`, `ActionApprovalModal.tsx` | Full Week 2 & Week 3 UI present |
| **Fixtures & Scripts** | `src/mock/mockData.ts`, `scripts/demo_week2.js`, `scripts/demo_week3.js` | Deterministic sample fixtures + CLI demo scripts |
| **Styling** | `src/styles/dashboard.css` | Dark theme with responsive rules only at `1200px` and `860px` |
| **Tests** | 9 Vitest + RTL test files (48 tests) | No E2E journey tests, no automated `axe-core` tests |
| **CI Workflows** | None found in `.github/` | No GitHub Actions workflow present in repo |

---

## 2. Working Features (Weeks 1â€“3 Preserved)

- **Voice controls:** Start, Pause, Resume, Stop session state transitions and waveform visualization.
- **Live transcripts:** Interim vs. final segments, in-place revisions keyed by stable `segment_id`, confidence pills, speaker badges, timestamps.
- **Live backend adapter:** `LiveBackendClient` supports session lifecycle, exponential backoff reconnection, cursor replay (`lastEventId`), duplicate event filtering (`seenEventIds`), and clean teardown.
- **Workflow tracker:** Displays all 8 backend statuses (`pending`, `running`, `completed`, `failed`, `awaiting_approval`, `rejected`, `cancelled`, `skipped`) with step retry.
- **Safe HITL approval/rejection:** `ActionApprovalModal` enforces independent rejection path (never calls `onApprove` / execution), disables duplicate clicks while submitting, shows risk/impact/target metadata, and handles Escape dismissal.
- **Privacy defaults:** Screen context is strictly `OFF` by default (`captureEnabled: false`); synthetic fixture badge distinguishes mock data from real screen capture; Privacy Shield toggle present.
- **Mock mode default:** Runs completely standalone without backend API keys.

---

## 3. Missing Features & Gaps Identified

1. **Separated Mock Adapter & Hardened REST Client (Week 1 carry-over):**
   - `src/mock/mockApiAdapter.ts` is missing.
   - `copilotApi.ts` does not read `VITE_USE_MOCK` / `VITE_API_BASE_URL`, does not pass `AbortController` signal for `requestTimeoutMs`, lacks retry logic for transient errors, lacks loading-state tracking, and is missing `getSession()`, `getSessionEvents()`, and `getTranscripts()`.
   - `.env.example` is missing.
2. **Microphone Permission Lifecycle:**
   - `useVoiceCopilot.ts` hardcodes `permission: 'granted'` instead of supporting all 6 states (`not-requested`, `requesting`, `granted`, `denied`, `unsupported`, `error`), retry, and `MediaStreamTrack` cleanup.
3. **Mock-Mode Indicator Banner:**
   - No visible banner in the UI shows whether the app is running in Mock Mode or Live Backend Mode from actual config.
4. **End-to-End Automated Scenarios (Days 22â€“24):**
   - No E2E tests covering full user journeys: (A) Normal Flow, (B) Rejected Approval Safety, (C) Backend Timeout Recovery & Reconnection.
5. **Automated Accessibility Testing (Days 25â€“27):**
   - `axe-core` is not integrated.
6. **Demo Mode Failure Simulation (Days 28â€“29):**
   - No interactive UI control to trigger a real simulated backend API timeout with retry/recovery flow inside Demo Mode.
7. **Documentation (Days 28â€“30):**
   - Missing `TROUBLESHOOTING.md`, `WEEK4_FINAL_REPORT.md`, and Week 4 README updates.

---

## 4. Known Bugs Found in Existing Code

| ID | File | Severity | Bug Description |
| :--- | :--- | :---: | :--- |
| **B1** | `useVoiceCopilot.ts` | High | `reconnect()` leaks an untracked `setTimeout(800ms)` with no cleanup on unmount and no double-call guard; `isLoading` can stick or flap. |
| **B2** | `useVoiceCopilot.ts` | Medium | `subscribeSession` and startup `useEffect` reference `reconnect()` before declaration (4 `oxlint` warnings, potential stale closure). |
| **B3** | `ActionApprovalModal.tsx` | High | Does not restore focus to the triggering element after closing; missing `aria-describedby`; focus trap fails if focus starts outside modal; `parameters-table` uses `<td>` instead of `<th scope="row">`. |
| **B4** | `App.tsx` | High | Missing skip-to-content link, missing semantic `<nav>` landmark, missing `id="main-content"` on `<main>`. |
| **B5** | `TranscriptPanel.tsx` | Medium | `navigator.clipboard.writeText()` has no error handling/fallback; `role="log"` lacks explicit `aria-label`. |
| **B6** | `WorkflowTracker.tsx` | Medium | Progress bar is `aria-hidden` instead of accessible `role="progressbar"`; status changes lack live-region announcement. |
| **B7** | `PendingActionsList.tsx` | Low | Multiple "Review & Decide" buttons share identical accessible names without action context; pending count lacks live announcement. |
| **B8** | `dashboard.css` | High | Missing responsive layout fixes for `320px`, `375px`, `390px`, and `768px` (header wrapping, modal viewport fit, grid `min-width: 0`, touch target sizing); `:focus-visible` omits `a`, `textarea`, `[tabindex]`. |
| **B9** | `copilotApi.ts` | High | `requestTimeoutMs` is unused; HTTP/network failures lack retry logic and structured W5 error envelope parsing. |

---

## 5. Existing Test Coverage (Baseline)

- **Vitest + React Testing Library:** 9 suites, 48 tests passing (`ApprovalSafety`, `ContextSourcePanel`, `HeaderAndAlerts`, `LiveBackendIntegration`, `ReconnectionAndReplay`, `TranscriptPanel`, `VoiceControlPanel`, `WorkflowUX`, `useVoiceCopilot`).
- **Missing Coverage:** Full `<App />` E2E user journeys (A, B, C), `copilotApi` timeout/retry/error-envelope tests, 6-state microphone permission lifecycle tests, automated `axe-core` accessibility audit tests, and responsive viewport verification.

---

## 6. Week 4 Implementation Plan

- **Phase 1 (Complete):** Branch created (`feat/w6-week4-hardening-e2e`), Weeks 1â€“3 audited, `WEEK4_AUDIT.md` created.
- **Phase 2 (Days 22â€“24):** Harden `copilotApi.ts` + `mockApiAdapter.ts` + `useMicrophonePermission.ts` + fix `useVoiceCopilot.ts` bugs B1/B2/B9; implement full automated E2E journey tests (Scenarios A, B, C) in `src/__tests__/Week4E2E.test.tsx`.
- **Phase 3 (Days 25â€“27):** Fix all accessibility & keyboard bugs (B3â€“B8), add `MockModeBanner`, skip link, `<nav>` landmark, modal focus restoration & `aria-describedby`, live regions, `progressbar`, responsive CSS for `320px`â€“`1440px`; integrate `axe-core` automated accessibility test suite (`src/__tests__/Accessibility.test.tsx`).
- **Phase 4 (Days 28â€“29):** Add interactive Demo Mode timeout/recovery control in the dashboard, create `TROUBLESHOOTING.md`, and refine `scripts/demo_week4.js` repeatable demo runner.
- **Phase 5 (Day 30):** Run full regression suite (unit, component, E2E, `axe-core`), `tsc -b`, `oxlint`, production build, `git diff --check`, and responsive/browser check if Playwright is available.
- **Phase 6:** Create `WEEK4_FINAL_REPORT.md`, update `W6/README.md`, verify `git status` & zero `W1`â€“`W5` changes, and present PR-ready Git commands.
