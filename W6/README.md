# AcademiaAI AI Voice Co-Pilot — W6 Frontend & UX (Weeks 1–4)

Complete frontend, UX, live-backend adapter, automated testing, accessibility, and demo implementation for **Workstream W6 (Priya)** of the AcademiaAI AI Voice Co-Pilot project.

**Default Mode:** **Mock Mode (`VITE_USE_MOCK=true`)** — runs completely standalone with zero backend API keys or external services required.

---

## Key Capabilities

- **Week 1 Foundation (Hardened in Week 4):**
  - Strongly typed REST client (`src/api/copilotApi.ts`) with env config (`VITE_USE_MOCK`, `VITE_API_BASE_URL`, `VITE_API_TIMEOUT_MS`, `VITE_API_MAX_RETRIES`), `AbortController` timeouts, exponential retry for transient errors, W5 error envelope parsing, and loading-state tracking.
  - Deterministic, cleanly separated `MockApiAdapter` (`src/mock/mockApiAdapter.ts`).
  - 6-state microphone permission lifecycle (`src/hooks/useMicrophonePermission.ts`): `not-requested`, `requesting`, `granted`, `denied`, `unsupported`, `error`, with retry support and `MediaStreamTrack` cleanup.
  - Visible `MockModeBanner` reflecting actual runtime configuration.
- **Week 2 Core UX:**
  - Start, Pause, Resume, Stop voice controls with capture indicators.
  - Live interim/final transcript segments with in-place revisions (`segment_id`), speaker attribution, timestamps, confidence pills, and safe clipboard copy.
  - Context & Source panel with **screen context strictly OFF by default**, synthetic fixture labeling, and Privacy Shield toggle.
- **Week 3 Integration & Workflow Safety:**
  - `LiveBackendClient` (`src/api/liveBackendClient.ts`) with exponential backoff reconnection, cursor-based event replay (`lastEventId`), and duplicate filtering (`seenEventIds`).
  - Live `WorkflowTracker` supporting all 8 backend statuses with semantic `role="progressbar"` and retry controls.
  - Safe `ActionApprovalModal` with independent rejection path (**never** triggers execution), duplicate-click prevention, focus trapping, Escape dismissal, and **focus restoration** to trigger element.
- **Week 4 Hardening, E2E, Accessibility & Demo:**
  - Automated E2E user journeys (`src/__tests__/Week4E2E.test.tsx`): Normal Flow (Scenario A), Rejected Approval Safety (Scenario B), Backend Timeout Recovery & Dedup (Scenario C).
  - Automated `axe-core` WCAG accessibility audit (`src/__tests__/Accessibility.test.tsx`): 0 critical/serious violations.
  - Skip-to-content link, semantic `<header>`, `<nav>`, single `<main>`, live regions, accessible button names, and responsive layout fixes for `320px`, `375px`, `390px`, `768px`, `1024px`, and `1440px`.
  - Interactive **Simulate Timeout** control in the header for repeatable failure/recovery demos.
  - User-facing [TROUBLESHOOTING.md](TROUBLESHOOTING.md), [WEEK4_AUDIT.md](WEEK4_AUDIT.md), and [WEEK4_FINAL_REPORT.md](WEEK4_FINAL_REPORT.md).

---

## Quick Start (Clean Clone)

```bash
cd academiaai-frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Mock Mode is active automatically — no `.env` file or API keys needed.

To configure optional overrides locally, copy `.env.example` to `.env.local` (never commit `.env` files):

```bash
VITE_USE_MOCK=true
VITE_API_BASE_URL=http://localhost:8000
VITE_API_TIMEOUT_MS=5000
VITE_API_MAX_RETRIES=2
```

---

## Testing, Verification & Demo Commands

Run inside `academiaai-frontend/`:

```bash
# Run all unit, component, E2E, and axe-core accessibility tests
npm test

# Run only Week 4 E2E journey tests (Scenarios A, B, C)
npx vitest run src/__tests__/Week4E2E.test.tsx

# Run only automated axe-core accessibility tests
npx vitest run src/__tests__/Accessibility.test.tsx

# Type-check & build production bundle
npm run build

# Lint codebase
npm run lint

# Run repeatable Week 4 CLI demo
npm run demo:week4

# Previous milestone demos
npm run demo
npm run demo:week3
```

---

## Documentation Index

- [WEEK4_AUDIT.md](WEEK4_AUDIT.md) — Baseline audit of Weeks 1–3, identified bugs (B1–B9), and Week 4 plan.
- [WEEK4_FINAL_REPORT.md](WEEK4_FINAL_REPORT.md) — Verification results, accessibility report, build output, demo instructions, known limitations, and PR readiness.
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — Plain-language guide for resolving mic, backend, timeout, transcript, approval, and browser issues.
