"""
Privacy and Sensitive-Data Redaction Tests (Week 4: D25-D27).

Verifies:
- Emails, API keys, bearer tokens, passwords, private keys, and SSN-like strings are redacted.
- Redaction runs BEFORE prompt construction across every untrusted prompt block.
- Captured pipeline logs never expose raw screen text, OCR payloads, or sensitive values.
- Ordinary academic text, code identifiers, math comparisons, and timestamps are preserved.
"""

import logging
import unittest

from w3_context_reasoning.pipeline import ContextReasoningPipeline
from w3_context_reasoning.prompts.manager import PromptManager
from w3_context_reasoning.schemas import (
    ContextItem,
    ReasoningRequest,
    ScreenContext,
    SourceReference,
)
from w3_context_reasoning.security import redact_sensitive_text, redact_sensitive_value


class TestPrivacyRedaction(unittest.TestCase):

    def setUp(self):
        self.prompts = PromptManager()
        self.secrets = {
            "email": "alice.smith@university.edu",
            "openai_like": "sk-proj-abcDEF1234567890xyzABC",
            "bearer": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload",
            "password": "Sup3rS3cretPassword!",
            "api_kv": "myVerySecretApiKeyValue99",
            "ssn": "123-45-6789",
        }

    def test_redact_sensitive_text_masks_all_categories(self):
        sample = (
            f"Email: {self.secrets['email']}\n"
            f"Key: {self.secrets['openai_like']}\n"
            f"Authorization: Bearer {self.secrets['bearer']}\n"
            f"password={self.secrets['password']}\n"
            f"api_key={self.secrets['api_kv']}\n"
            f"SSN: {self.secrets['ssn']}\n"
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n"
        )
        redacted, rules = redact_sensitive_text(sample)

        for secret_val in self.secrets.values():
            self.assertNotIn(secret_val, redacted)
        self.assertNotIn("MIIEowIBAAKCAQEA", redacted)
        self.assertIn("[REDACTED_EMAIL]", redacted)
        self.assertIn("[REDACTED_TOKEN]", redacted)
        self.assertIn("[REDACTED_PASSWORD]", redacted)
        self.assertIn("[REDACTED_SSN]", redacted)
        self.assertIn("[REDACTED_PRIVATE_KEY]", redacted)
        self.assertGreaterEqual(len(rules), 6)

    def test_false_positives_avoided_for_ordinary_academic_text(self):
        ordinary_samples = [
            "Binary search tree average lookup complexity is O(log n).",
            "def factorial(n): return 1 if n <= 1 else n * factorial(n - 1)",
            "Lecture 7 covers AVL rotations, left < root < right, and balancing.",
            "CS201 Midterm is scheduled for 2026-10-28T12:00:00+00:00.",
            "Remember never to share your password with anyone.",
            "Course URI: course_library://textbooks/dsa/chapter4.pdf",
        ]
        for text in ordinary_samples:
            with self.subTest(text=text):
                redacted, rules = redact_sensitive_text(text)
                self.assertEqual(redacted, text)
                self.assertEqual(rules, [])

    def test_prompt_masks_sensitive_data_in_every_untrusted_block(self):
        req = ReasoningRequest(
            request_id="REQ-REDACT-PROMPT",
            session_id="SESS-PRIV",
            user_query=f"Check my note for {self.secrets['email']} with Bearer {self.secrets['bearer']}",
            screen_context=ScreenContext(
                capture_enabled=False,
                frame_id="SYNTH-PRIV-01",
                active_window_title=f"Notes - {self.secrets['email']}",
                ocr_extracted_text=f"api_key={self.secrets['api_kv']} password={self.secrets['password']}",
                synthetic=True,
            ),
            context_items=[
                ContextItem(
                    item_id="CTX-PRIV-01",
                    content=f"Student key is {self.secrets['openai_like']}",
                )
            ],
            source_references=[
                SourceReference(
                    source_id="REF-PRIV-01",
                    title="Notes",
                    snippet=f"Contact {self.secrets['email']} about BST complexity.",
                )
            ],
        )
        rendered = self.prompts.render_prompt(req)
        for secret_val in self.secrets.values():
            if secret_val != self.secrets["ssn"]:
                self.assertNotIn(secret_val, rendered.full_prompt)
        self.assertIn("[REDACTED_EMAIL]", rendered.full_prompt)
        self.assertIn("[REDACTED_TOKEN]", rendered.full_prompt)
        self.assertIn("[REDACTED_PASSWORD]", rendered.full_prompt)

    def test_pipeline_logs_never_expose_sensitive_request_or_ocr_content(self):
        pipeline = ContextReasoningPipeline()
        req = ReasoningRequest(
            request_id="REQ-LOG-PRIV-01",
            session_id="SESS-LOG-PRIV",
            user_query=f"Explain binary search tree for {self.secrets['email']}",
            screen_context=ScreenContext(
                capture_enabled=False,
                frame_id="SYNTH-LOG-01",
                ocr_extracted_text=f"SECRET_OCR_MARKER {self.secrets['openai_like']} password={self.secrets['password']}",
                synthetic=True,
            ),
            source_references=[
                SourceReference(
                    source_id="REF-BST-01",
                    title="DSA BST",
                    snippet="Binary search tree lookup is O(log n).",
                )
            ],
        )
        with self.assertLogs("w3_context_reasoning.pipeline", level=logging.INFO) as cm:
            pipeline.process(req, capture_consent=False)

        joined_logs = "\n".join(cm.output)
        self.assertNotIn("SECRET_OCR_MARKER", joined_logs)
        for secret_val in self.secrets.values():
            self.assertNotIn(secret_val, joined_logs)

    def test_redact_sensitive_value_nested_structures(self):
        nested = {
            "email": self.secrets["email"],
            "items": [f"password={self.secrets['password']}", 42, True],
            "pair": (f"Bearer {self.secrets['bearer']}", "safe"),
        }
        cleaned = redact_sensitive_value(nested)
        self.assertEqual(cleaned["email"], "[REDACTED_EMAIL]")
        self.assertIn("[REDACTED_PASSWORD]", cleaned["items"][0])
        self.assertEqual(cleaned["items"][1], 42)
        self.assertIn("[REDACTED_TOKEN]", cleaned["pair"][0])
        # Original dict untouched
        self.assertEqual(nested["email"], self.secrets["email"])

    def test_malformed_provider_response_never_leaks_secret_in_fallback_or_logs(self):
        from w3_context_reasoning.llm_adapter import LLMConfig, MockLLMClient

        secret_marker = "SYNTHETIC_UNIQUE_SECRET_99887766"

        class SecretMalformedLLM(MockLLMClient):
            def _simulate_raw_generation(self, request, attempt):
                return f"{{corrupt_json: '{secret_marker}' email=leak@example.edu"

        pipeline = ContextReasoningPipeline(
            llm_client=SecretMalformedLLM(
                config=LLMConfig(max_retries=0, retry_backoff_seconds=0.0)
            ),
            safe_fallback_on_error=True,
        )
        req = ReasoningRequest(
            request_id="REQ-MALFORMED-SEC-01",
            session_id="SESS-SEC-01",
            user_query="What is binary search tree lookup complexity?",
            source_references=[
                SourceReference(
                    source_id="REF-BST-01",
                    title="DSA BST",
                    snippet="Binary search tree lookup is O(log n).",
                )
            ],
        )

        with self.assertLogs("w3_context_reasoning.pipeline", level=logging.INFO) as cm:
            result = pipeline.process(req, capture_consent=False)

        self.assertEqual(result.status, "error")
        self.assertIn("error_type=LLMMalformedResponseError", result.response_text)
        self.assertIn("request_id=REQ-MALFORMED-SEC-01", result.response_text)
        self.assertNotIn(secret_marker, result.response_text)
        self.assertNotIn("leak@example.edu", result.response_text)
        self.assertNotIn("Raw payload", result.response_text)

        joined_steps = "\n".join(result.reasoning_steps)
        joined_logs = "\n".join(cm.output)
        self.assertNotIn(secret_marker, joined_steps)
        self.assertNotIn("leak@example.edu", joined_steps)
        self.assertNotIn(secret_marker, joined_logs)
        self.assertNotIn("leak@example.edu", joined_logs)


if __name__ == "__main__":
    unittest.main()
