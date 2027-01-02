"""
Tests enforcing safe capture defaults and synthetic frame protections.
"""

import unittest
from w3_context_reasoning.schemas import ScreenContext, ReasoningRequest
from w3_context_reasoning.fixtures import (
    SYNTHETIC_SCREENS,
    create_sample_reasoning_request,
    create_synthetic_screen_context,
)
from w3_context_reasoning.validation import validate_screen_context, InvalidRequestError


class TestSafeCaptureDefaults(unittest.TestCase):

    def test_default_screen_context_capture_is_disabled(self):
        """Screen capture MUST be disabled by default."""
        sc = ScreenContext()
        self.assertFalse(sc.capture_enabled, "capture_enabled must default to False.")
        self.assertTrue(sc.synthetic, "synthetic must default to True.")

    def test_fixture_generator_defaults_to_disabled(self):
        """create_synthetic_screen_context must default to disabled capture."""
        sc = create_synthetic_screen_context()
        self.assertFalse(sc.capture_enabled, "Synthetic fixtures must default to capture_enabled=False.")
        self.assertTrue(sc.synthetic)
        self.assertIsNotNone(sc.frame_id)
        self.assertIsNotNone(sc.ocr_extracted_text)

    def test_rejection_of_live_screen_capture_in_mock_mode(self):
        """Any attempt to enable live, non-synthetic screen capture is explicitly rejected."""
        live_sc = ScreenContext(capture_enabled=True, synthetic=False)
        with self.assertRaises(InvalidRequestError) as ctx:
            validate_screen_context(live_sc)
        self.assertIn("Live screen capture is not permitted", str(ctx.exception))

    def test_synthetic_capture_allowed_when_explicitly_set(self):
        """Synthetic capture may be enabled for test simulations only when synthetic=True."""
        test_sc = ScreenContext(capture_enabled=True, synthetic=True, frame_id="SYNTH-TEST-01")
        try:
            validate_screen_context(test_sc)
        except InvalidRequestError as e:
            self.fail(f"validate_screen_context rejected valid synthetic test frame: {e}")

    def test_unknown_scenario_and_unsafe_flags_rejected_in_fixtures(self):
        """Fixture helpers reject unknown scenarios and non-bool capture_enabled clearly."""
        with self.assertRaises(ValueError) as ctx:
            create_synthetic_screen_context(scenario="nonexistent_scene")
        self.assertIn("Unknown synthetic scenario", str(ctx.exception))

        with self.assertRaises(ValueError):
            create_sample_reasoning_request(scenario="nonexistent_scene")

        with self.assertRaises(TypeError):
            create_synthetic_screen_context(capture_enabled="false")  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            create_synthetic_screen_context(timestamp="   ")

    def test_all_predefined_scenarios_safe_and_deterministic(self):
        """Every predefined synthetic scenario defaults to disabled capture and is deterministic."""
        for scenario in sorted(SYNTHETIC_SCREENS.keys()):
            with self.subTest(scenario=scenario):
                sc1 = create_synthetic_screen_context(scenario=scenario)
                sc2 = create_synthetic_screen_context(scenario=scenario)
                self.assertFalse(sc1.capture_enabled)
                self.assertTrue(sc1.synthetic)
                self.assertEqual(sc1.to_dict(), sc2.to_dict())


if __name__ == "__main__":
    unittest.main()
