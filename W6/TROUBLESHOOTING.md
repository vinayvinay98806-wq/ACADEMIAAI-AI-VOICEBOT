# AcademiaAI Voice Co-Pilot Ã¢â‚¬â€ Troubleshooting Guide (W6)

A plain-language guide for students, reviewers, and testers using the **W6 Frontend & UX** dashboard.

---

## 1. Microphone Permission Denied
**Symptoms:** Status card shows **Denied**; the **Start** button is disabled.
**Why it happens:** Your browser blocked microphone access (or you clicked **Block** on the permission prompt).
**How to fix:**
1. Click the lock/settings icon next to the URL bar in your browser.
2. Find **Microphone** and change it from **Block** to **Allow**.
3. Reload the page or click **Retry Permission** inside the **Voice Control & Session** panel.

## 2. Microphone Unavailable or Unsupported
**Symptoms:** Status card shows **Unsupported**.
**Why it happens:** No microphone is connected, another app is locking the browser API, or you are accessing the site over plain `http://` on a non-localhost address (browsers require `https://` or `http://localhost`).
**How to fix:**
1. Check that a microphone is plugged in and enabled in your OS sound settings.
2. Open the app via `http://localhost:5173` (or HTTPS).
3. Use a modern browser (Chrome, Edge, or Firefox). You can still click the quick voice simulation prompt buttons in **Mock Mode** without a microphone.

## 3. Backend Offline
**Symptoms:** Red **Offline** badge in the top bar; yellow/red **Offline Mode** banner above voice controls; **Start** button disabled.
**How to fix:**
1. In **Mock Mode**, click **Reconnect** (or click the **Network Status** pill in the header to cycle back to **Online**).
2. In **Live Mode**, verify the backend server is running at the URL shown in the top **LIVE BACKEND** banner (default `http://localhost:8000`) and that CORS allows your frontend origin.

## 4. API Timeout
**Symptoms:** Notification reads **Request Timeout** (or `TIMEOUT` error code after 5 seconds).
**Why it happens:** The backend did not respond before `VITE_API_TIMEOUT_MS` elapsed (default `5000` ms).
**How to fix:**
1. Confirm the app is not stuck loading Ã¢â‚¬â€ buttons remain interactive for recovery.
2. Click **Retry & Reconnect** in the alert banner (or **Reconnect** in the Voice Control panel).
3. You can practice this recovery flow anytime in Demo Mode using the **Simulate Timeout** button in the header.

## 5. Session Creation Failure
**Symptoms:** Error banner mentioning `SESSION_INIT_FAILED` or `SESSION_CREATE_FAILED`.
**How to fix:**
1. Switch back to default **Mock Mode** (`VITE_USE_MOCK=true`) if no backend is running.
2. If using Live Mode, check `VITE_API_BASE_URL` in `.env.local` and verify `POST /sessions/mock` returns HTTP `201`.

## 6. Transcript Not Updating
**Symptoms:** No new text appears after clicking a prompt or speaking.
**How to fix:**
1. Check the top bar **Network Status** Ã¢â‚¬â€ prompts are paused when **Offline**.
2. Check the **Voice Control** badge Ã¢â‚¬â€ if it says **PAUSED**, click **Resume**.
3. Wait a moment for interim hypotheses to finalize; a loading skeleton shows when waiting on a delayed response.

## 7. Reconnection Failure
**Symptoms:** Status stays on **Reconnecting...** after a drop.
**How to fix:**
1. The client retries automatically with exponential backoff.
2. Check your network connection (or backend server health).
3. Click **Reconnect** to trigger an immediate fresh subscription with cursor replay.

## 8. Duplicate Transcript or Event Updates
**Symptoms:** Concern about repeated segments after reconnecting.
**How it works:** The frontend uses a stable `segment_id` to revise interim text **in-place** (showing `rev 1`, `rev 2`) and tracks `seenEventIds` during cursor replay so replayed events are processed **once**. If you still see duplicate rows during live testing, confirm the backend assigns a unique `event_id` to each event and a consistent `id` for interim-to-final revisions of the same utterance.

## 9. Approval Dialog Issues
**Symptoms:** Dialog buttons appear disabled or Escape won't close it.
**How to fix:**
- While a decision is being sent (`Authorizing...` / `Rejecting & Blocking...`), buttons and Escape are intentionally disabled to prevent duplicate submissions.
- Once finished, focus returns automatically to the triggering **Review & Decide** button.
- Clicking **Reject Action** strictly blocks execution and records your reason in the Authorization Audit Trail Ã¢â‚¬â€ it **never** executes the action.
- If the backend rejects a submission, an inline red alert appears inside the dialog so you can retry safely.

## 10. Mock Mode vs. Live Mode
Check the colored banner at the very top of the page:
- **Yellow `MOCK MODE` (`adapter:mock`):** Default safe mode. No backend server, API keys, or external services required. All data is deterministic synthetic demo data.
- **Green `LIVE BACKEND` (`http://localhost:8000`):** Sends HTTP requests to the URL configured in `VITE_API_BASE_URL`.

To switch modes locally, copy `.env.example` to `.env.local` (never commit `.env` or `.env.local`):
```bash
VITE_USE_MOCK=true
VITE_API_BASE_URL=http://localhost:8000
VITE_API_TIMEOUT_MS=5000
VITE_API_MAX_RETRIES=2
```
Restart `npm run dev` after editing `.env.local`.

## 11. Browser Compatibility
- **Recommended:** Latest Google Chrome, Microsoft Edge, or Mozilla Firefox.
- **Safari:** Supported for UI, transcripts, and mock mode; clipboard copy and microphone APIs require HTTPS/localhost permissions.
- **Clipboard Copy:** If copying transcript fails in restricted browsers, the button displays **Copy Failed** safely instead of crashing Ã¢â‚¬â€ you can still select and copy text manually.

## 12. Quick Reset Steps
1. Click **Clear** in the transcript panel to reset the conversation log.
2. Refresh the browser tab to re-initialize a fresh mock session (`screen context` always resets safely to **OFF**).
3. Run the automated checks locally to verify your setup:
   ```bash
   cd academiaai-frontend
   npm test
   npm run build
   ```
