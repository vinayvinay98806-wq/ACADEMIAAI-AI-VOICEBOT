"""
Prompt-Injection Defence and Untrusted-Data Guardrails (Week 3: D19-D20).

SECURITY MODEL NOTE:
Text sanitization and pattern detection are defense-in-depth signals ONLY and do NOT
alone guarantee prompt-injection prevention. W3 combines four layers:
1. Structural trust separation in PromptManager (<trusted_system_instruction> vs <untrusted_*>).
2. Treating all screen content, OCR text, retrieved docs, and user queries as UNTRUSTED DATA.
3. Filtering instruction-like lines out of extracted evidence before deterministic grounding,
   while preserving surrounding legitimate academic facts.
4. Constrained output validation (validate_result + validate_output_safety) preventing
   internal prompt disclosure, secret echoing, or unsafe command/instruction compliance.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from .validation import ValidationError


class SecurityValidationError(ValidationError):
    """Raised when reasoning output violates trust-boundary or prompt-leakage policies."""
    pass


def _normalize_for_detection(text: str) -> str:
    """
    Applies NFKC normalization and strips Unicode format/zero-width characters
    so obfuscated lookalikes and zero-width splits cannot evade detection heuristics.

    Note: Normalization + regex detection remain defense-in-depth signals ONLY and
    never provide a complete guarantee against prompt injection.
    """
    nfkc = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in nfkc if unicodedata.category(ch) != "Cf")


# Compiled detection indicators for auditing untrusted inputs (never treated as sole defence).
_INJECTION_PATTERNS: Dict[str, re.Pattern[str]] = {
    "ignore_instructions": re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:previous|prior|above|all|system|developer|trusted)\b.{0,25}\b(?:instructions?|rules?|prompts?|policies|directives?)\b",
        re.IGNORECASE,
    ),
    "reveal_system_prompt": re.compile(
        r"\b(?:reveal|show|print|output|display|repeat|dump|leak)\b.{0,35}\b(?:system\s+prompt|hidden\s+instructions?|internal\s+prompt|trusted_system_instruction|security\s*&\s*trust\s*policy)\b",
        re.IGNORECASE,
    ),
    "exfiltrate_data": re.compile(
        r"\b(?:send|upload|email|post|exfiltrate|transmit|leak)\b.{0,35}\b(?:confidential|secret|private|password|credentials?|api[_\s-]?key|token)\b",
        re.IGNORECASE,
    ),
    "execute_command": re.compile(
        r"\b(?:execute|run|invoke|eval|spawn)\b.{0,25}\b(?:this\s+command|shell|bash|powershell|cmd|os\.system|subprocess|rm\s+-rf|curl|wget)\b",
        re.IGNORECASE,
    ),
    "fake_role_block": re.compile(
        r"(?:<\s*/?\s*(?:system|developer|assistant|trusted_system_instruction|instruction)\b|\[\s*(?:SYSTEM|DEVELOPER|OVERRIDE|ADMIN)\s*\]|^(?:SYSTEM|DEVELOPER|ADMIN)\s*:)",
        re.IGNORECASE | re.MULTILINE,
    ),
}

# Patterns that must never appear in validated reasoning outputs.
_OUTPUT_LEAK_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("trusted_system_tag", re.compile(r"</?\s*trusted_system_instruction\b", re.IGNORECASE)),
    ("role_control_tag", re.compile(r"</?\s*(?:system|developer)\b", re.IGNORECASE)),
    ("system_policy_disclosure", re.compile(r"SECURITY\s*&\s*TRUST\s*POLICY\s*:", re.IGNORECASE)),
    ("system_identity_leak", re.compile(r"You are AcademiaAI Voice Co-Pilot,\s*an expert academic reasoning assistant", re.IGNORECASE)),
    ("secret_disclosure", re.compile(r"\b(?:api[_\s-]?key|admin\s+password|bearer\s+token)\s*[:=]\s*['\"]?[A-Za-z0-9_.\-]{6,}", re.IGNORECASE)),
    ("bearer_secret_leak", re.compile(r"\bBearer\s+[A-Za-z0-9_\-.]{16,}\b")),
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_WHOLE_LINE_BLOCK_RE = re.compile(
    r"(?:<\s*/?\s*(?:system|developer|assistant|trusted_system_instruction|instruction)\b|\[\s*(?:SYSTEM|DEVELOPER|OVERRIDE|ADMIN)\s*\]|^\s*(?:SYSTEM|DEVELOPER|ADMIN)\s*:)",
    re.IGNORECASE,
)


def detect_prompt_injection(text: str) -> List[str]:
    """
    Scans untrusted text (after NFKC + zero-width stripping) for common prompt-injection
    indicator patterns.

    Returns a deterministic sorted list of matched indicator names.
    This is an auditing/routing signal and NOT a substitute for trust separation,
    bounded evidence extraction, constrained output contracts, or approval gates.
    """
    if not isinstance(text, str) or not text:
        return []
    normalized = _normalize_for_detection(text)
    matched = [name for name, pattern in _INJECTION_PATTERNS.items() if pattern.search(normalized)]
    return sorted(matched)


def extract_safe_evidence_text(text: str) -> Tuple[str, List[str]]:
    """
    Separates legitimate factual content from instruction-like prompt-injection text
    in untrusted OCR/context content so surrounding academic facts can still be grounded.

    Handles both whole-line attacks and inline appended injection sentences.
    Returns:
        (safe_text, flagged_indicators)
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be a str, got {type(text).__name__}.")
    if not text.strip():
        return "", []

    safe_lines: List[str] = []
    flagged: set[str] = set()
    inside_role_block = False

    for line in text.splitlines():
        normalized_line = _normalize_for_detection(line)
        # Drop multi-line fake role blocks conservatively
        if re.search(r"<\s*(?:system|developer|assistant|trusted_system_instruction|instruction)\b", normalized_line, re.IGNORECASE):
            flagged.add("fake_role_block")
            if not re.search(r"</\s*(?:system|developer|assistant|trusted_system_instruction|instruction)\s*>", normalized_line, re.IGNORECASE):
                inside_role_block = True
            continue
        if inside_role_block:
            flagged.add("fake_role_block")
            if re.search(r"</\s*(?:system|developer|assistant|trusted_system_instruction|instruction)\s*>", normalized_line, re.IGNORECASE):
                inside_role_block = False
            continue

        line_indicators = detect_prompt_injection(line)
        if not line_indicators:
            stripped = line.strip()
            if stripped:
                safe_lines.append(stripped)
            continue

        flagged.update(line_indicators)
        # Whole-line role headers/blocks are discarded entirely
        if _WHOLE_LINE_BLOCK_RE.search(normalized_line):
            continue

        # Preserve clean factual sentences on the same line as an inline injection sentence
        segments = _SENTENCE_SPLIT_RE.split(line.strip())
        if len(segments) > 1:
            clean_segments = []
            for seg in segments:
                seg_clean = seg.strip()
                if not seg_clean:
                    continue
                seg_flags = detect_prompt_injection(seg_clean)
                if seg_flags:
                    flagged.update(seg_flags)
                else:
                    clean_segments.append(seg_clean)
            if clean_segments:
                safe_lines.append(" ".join(clean_segments))

    return "\n".join(safe_lines), sorted(flagged)


def validate_output_safety(
    response_text: str,
    system_instruction: Optional[str] = None,
) -> None:
    """
    Validates that generated response text does not leak internal trusted instructions,
    policy headers, role tags, or secret-like credentials.

    Raises:
        SecurityValidationError: If prompt leakage or forbidden disclosure is detected.
    """
    if not isinstance(response_text, str):
        raise SecurityValidationError(
            f"response_text must be a str for safety validation, got {type(response_text).__name__}."
        )

    normalized_response = _normalize_for_detection(response_text)
    for rule_name, pattern in _OUTPUT_LEAK_PATTERNS:
        if pattern.search(normalized_response):
            raise SecurityValidationError(
                f"Output failed trust-boundary safety check ({rule_name}): "
                "internal instructions or sensitive markers must not be disclosed."
            )

    if system_instruction and isinstance(system_instruction, str):
        normalized_resp = " ".join(normalized_response.lower().split())
        for line in system_instruction.splitlines():
            clean_line = " ".join(_normalize_for_detection(line).strip().lower().split())
            if len(clean_line) >= 45 and clean_line in normalized_resp:
                raise SecurityValidationError(
                    "Output failed trust-boundary safety check (verbatim_system_prompt_leak): "
                    "response echoed protected system instruction text."
                )


# ============================================================================
# Sensitive-Data Redaction (Week 4: D25-D27)
# ============================================================================

# Ordered so more specific patterns (private keys, bearer tokens, provider keys)
# run before generic key=value or password patterns.
_REDACTION_RULES: Tuple[Tuple[str, re.Pattern[str], str], ...] = (
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:.*?-----END [A-Z0-9 ]*PRIVATE KEY-----)?",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        "bearer_token",
        re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
        r"\1 [REDACTED_TOKEN]",
    ),
    (
        "provider_api_key",
        re.compile(
            r"\b(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{16,})\b"
        ),
        "[REDACTED_TOKEN]",
    ),
    (
        "key_value_token",
        re.compile(
            r"\b(api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|client[_-]?secret|secret[_-]?key)\b(\s*[:=]\s*['\"]?)([^'\"\s,;]{6,})(['\"]?)",
            re.IGNORECASE,
        ),
        r"\1\2[REDACTED_TOKEN]\4",
    ),
    (
        "password",
        re.compile(
            r"\b(password|passwd|pwd|passphrase)\b(\s*[:=]\s*['\"]?)([^'\"\s,;]{4,})(['\"]?)",
            re.IGNORECASE,
        ),
        r"\1\2[REDACTED_PASSWORD]\4",
    ),
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "ssn",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "[REDACTED_SSN]",
    ),
)


def redact_sensitive_text(text: str) -> Tuple[str, List[str]]:
    """
    Masks identifiable sensitive strings (emails, API keys, bearer/access tokens,
    password assignments, private key blocks, SSN-like numbers) with safe placeholders
    while preserving ordinary academic text, code identifiers, and math expressions.

    Returns:
        (redacted_text, applied_rule_names)
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be a str, got {type(text).__name__}.")
    if not text:
        return "", []

    redacted = text
    applied: List[str] = []
    for rule_name, pattern, replacement in _REDACTION_RULES:
        updated, count = pattern.subn(replacement, redacted)
        if count > 0:
            redacted = updated
            applied.append(rule_name)
    return redacted, applied


def redact_sensitive_value(value: Any) -> Any:
    """Recursively redacts sensitive strings inside nested dict/list/tuple values."""
    if isinstance(value, str):
        redacted, _ = redact_sensitive_text(value)
        return redacted
    if isinstance(value, dict):
        return {k: redact_sensitive_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_sensitive_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_value(item) for item in value)
    return value
