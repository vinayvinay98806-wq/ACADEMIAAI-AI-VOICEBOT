# W3 Context & Reasoning: Prompt Version Registry

This registry tracks the canonical versioned prompt templates located under `src/w3_context_reasoning/prompts/`. No duplicate prompt definitions are stored outside that directory.

---

## Active Version Registry

| Prompt ID | Version | Status | Directory | Created | Purpose |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `academiaai-w3-system` | **`v1`** | **Active (Default)** | `src/w3_context_reasoning/prompts/v1/` | `2026-10-28` | Baseline academic reasoning prompt enforcing strict grounding and structural separation of trusted instructions from untrusted content. |

---

## Version Details: `v1`

- **Canonical Files (Single Source of Truth):**
  - System instructions: [system_prompt.txt](file:///C:/Users/Admin/OneDrive/Desktop/W3/W3-CONTEXT-REASONING/src/w3_context_reasoning/prompts/v1/system_prompt.txt)
  - Metadata & delimiters: [template.json](file:///C:/Users/Admin/OneDrive/Desktop/W3/W3-CONTEXT-REASONING/src/w3_context_reasoning/prompts/v1/template.json)
- **Purpose:** Instructs the reasoning model to answer accurately from supplied academic references and session context, analyze code step-by-step, refuse hallucinations when context is insufficient, and ignore instructions inside `<untrusted_*>` blocks.
- **Change History:**
  - **Week 1 hardening:** Updated `v1/system_prompt.txt` security policy wording to cover all untrusted block categories (query, screen, retrieved context, source references) and added `"source_block": "untrusted_source_references"` to `v1/template.json`. Removed silent fallback on unknown versions in `PromptManager`.
  - **Week 3 hardening:** Added `security.py` defense-in-depth (`detect_prompt_injection`, `extract_safe_evidence_text`, `validate_output_safety`) layered around `v1`.
  - **Week 4 hardening:** Added `redact_sensitive_text()` inside `PromptManager._sanitize_untrusted_text()` so emails, tokens, passwords, private keys, and SSN-like strings are masked before prompt construction.
- **Expected Input Contract (`ReasoningRequest`):**
  - Required variables: `user_query`
  - Optional variables: `context_items`, `source_references`, `screen_context`
  - `prompt_version` must equal `"v1"`. Unknown versions raise `FileNotFoundError`; malformed or path-traversal versions raise `ValueError`; metadata version mismatches raise `ValueError`.
- **Expected Output Contract (`ReasoningResult`):**
  - `result_id`, `request_id` (matches request), `prompt_version` (`"v1"`), `status` (`success` | `clarification_needed` | `error` | `unsupported`), `response_text`, `grounded_sources` (subset of request source IDs + optional `screen_context.frame_id`), `confidence_score` (`[0.0, 1.0]`), `intent`, `reasoning_steps`, timezone-aware `created_at`.
- **Safety Delimiters (`template.json`):**
  - `system_block`: `trusted_system_instruction`
  - `query_block`: `untrusted_student_query`
  - `screen_block`: `untrusted_screen_context`
  - `context_block`: `untrusted_retrieved_context`
  - `source_block`: `untrusted_source_references`
- **Security Considerations:**
  - All untrusted blocks are redacted **first**, then sanitized against tag breakouts, role tags (`<system>`, `<developer>`, `<assistant>`, `<user>`, `<instruction(s)>`, `<prompt>`), XML comments, and CDATA wrappers.
  - Delimiter escaping and regex heuristics are defense-in-depth only; W3 pairs them with safe evidence extraction, constrained output validation (`validate_result` + `validate_output_safety`), and mandatory approval gates on `WorkflowProposal`.
- **Associated Tests:**
  - `tests/test_context_reasoning/test_prompt_versioning.py`
  - `tests/test_context_reasoning/test_prompt_injection_security.py`
  - `tests/test_context_reasoning/test_privacy_redaction.py`
  - `tests/test_context_reasoning/test_golden_dataset.py`

---

## Versioning Policy for Future Versions

1. Never overwrite historical active versions once released to production; add a new directory `src/w3_context_reasoning/prompts/v2/` containing both `system_prompt.txt` and `template.json` (with `"version": "v2"`).
2. Add the new folder to `[tool.setuptools.package-data]` in `pyproject.toml`.
3. Record the change in this registry with rationale, contract delta, security review notes, and test references.
4. Keep `PromptManager.render_prompt()` strict: reject missing, empty, mismatched, or path-traversal versions with explicit exceptions.
