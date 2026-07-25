from __future__ import annotations

import unittest

from plan_generator.fit_repair import (
    build_fit_workout_name,
    build_prefixed_description,
    compose_description_and_first_step,
    extract_title_suffix_from_workout_name,
    infer_hr_zone_from_step_text,
)


class FitRepairInferenceTests(unittest.TestCase):
    def test_infer_zone_from_z_notation(self) -> None:
        self.assertEqual(infer_hr_zone_from_step_text("Zone 4 1m Z4 HR"), 4)

    def test_infer_zone_from_zone_word(self) -> None:
        self.assertEqual(infer_hr_zone_from_step_text("Zone 2 5m easy"), 2)

    def test_infer_zone_prefers_explicit_hr_notation(self) -> None:
        # When both are present and disagree, explicit Zx HR wins.
        self.assertEqual(infer_hr_zone_from_step_text("Zone 2 5m Z1 HR"), 1)

    def test_returns_none_without_zone_text(self) -> None:
        self.assertIsNone(infer_hr_zone_from_step_text("Warm up 10 minutes"))

    def test_build_fit_workout_name_clamps_to_80_chars(self) -> None:
        description = (
            "15 minutes Zone 1, 4 x (2.5 minutes Zone 4/5 minutes Zone 1), "
            "15 minutes Zone 1, plus strides"
        )
        name = build_fit_workout_name("RAe8", description)
        self.assertLessEqual(len(name), 80)
        self.assertTrue(name.startswith("RAe8 - "))

    def test_build_fit_workout_name_keeps_short_description(self) -> None:
        name = build_fit_workout_name("RF1", "Easy 45 min Zone 2")
        self.assertEqual(name, "RF1 - Easy 45 min Zone 2")

    def test_build_fit_workout_name_falls_back_to_code_only(self) -> None:
        name = build_fit_workout_name("RAn1", "")
        self.assertEqual(name, "RAn1")

    def test_extract_title_suffix_from_workout_name_strips_code_prefix(self) -> None:
        suffix = extract_title_suffix_from_workout_name("RF1", "RF1 Foundation Run")
        self.assertEqual(suffix, "Foundation Run")

    def test_extract_title_suffix_handles_zero_padded_source_code(self) -> None:
        suffix = extract_title_suffix_from_workout_name("RCI1", "RCI001 Critical Velocity")
        self.assertEqual(suffix, "Critical Velocity")

    def test_build_prefixed_description_adds_title_first(self) -> None:
        result = build_prefixed_description("Foundation Run", "5 minutes Zone 1")
        self.assertEqual(result, "Foundation Run. 5 minutes Zone 1")

    def test_build_prefixed_description_avoids_duplicate_prefix(self) -> None:
        result = build_prefixed_description("Foundation Run", "Foundation Run. 5 minutes Zone 1")
        self.assertEqual(result, "Foundation Run. 5 minutes Zone 1")

    def test_compose_description_and_first_step_adds_blank_line(self) -> None:
        result = compose_description_and_first_step("Foundation Run. Easy aerobic", "Warm up 10 minutes")
        self.assertEqual(result, "Foundation Run. Easy aerobic\n\nWarm up 10 minutes")

    def test_compose_description_and_first_step_strips_leading_dash(self) -> None:
        result = compose_description_and_first_step("- Foundation Run", "Main set")
        self.assertEqual(result, "Foundation Run\n\nMain set")

    def test_compose_description_and_first_step_strips_code_dash_prefix(self) -> None:
        result = compose_description_and_first_step("RF1 - Foundation Run", "Main set")
        self.assertEqual(result, "Foundation Run\n\nMain set")


if __name__ == "__main__":
    unittest.main()