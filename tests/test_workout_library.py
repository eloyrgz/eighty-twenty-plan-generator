from __future__ import annotations

import unittest
from unittest.mock import patch

from plan_generator.workout_library import _extract_fit_metadata, _infer_type, _parse_zip_member


class WorkoutLibraryInferTypeTests(unittest.TestCase):
    def test_infers_80_20_code_types(self) -> None:
        self.assertEqual(_infer_type("ER90 Endurance Run", ""), "Endurance")
        self.assertEqual(_infer_type("RRE30 Recovery Run", ""), "Recovery")
        self.assertEqual(_infer_type("RPI32 Progression Intervals", ""), "Progression Intervals")
        self.assertEqual(_infer_type("RFF46 Fast Finish", ""), "Fast Finish")

    def test_infers_additional_code_families(self) -> None:
        self.assertEqual(_infer_type("RSP21", ""), "Variable-Int")
        self.assertEqual(_infer_type("RLFF1", ""), "Endurance")
        self.assertEqual(_infer_type("RLSP1", ""), "Variable-Int")
        self.assertEqual(_infer_type("RMP002", ""), "Marathon Pace")
        self.assertEqual(_infer_type("RA005", ""), "Intervals")
        self.assertEqual(_infer_type("RD003 Depletion Run", ""), "Endurance")
        self.assertEqual(_infer_type("RAe10", ""), "Intervals")
        self.assertEqual(_infer_type("RS001", ""), "Strength")
        self.assertEqual(_infer_type("RLI4", ""), "Over-Under/LI")
        self.assertEqual(_infer_type("RSI6", ""), "Intervals")
        self.assertEqual(_infer_type("RCI10", ""), "Cruise")
        self.assertEqual(_infer_type("RCl7", ""), "Cruise")
        self.assertEqual(_infer_type("RFF032 Fast Finish", ""), "Fast Finish")
        self.assertEqual(_infer_type("RFR014 Fartlek Run", ""), "Fartlek")
        self.assertEqual(_infer_type("RSS010 Steady State Run", ""), "Steady State")
        self.assertEqual(_infer_type("RAN1", ""), "Intervals")
        self.assertEqual(_infer_type("RMI3", ""), "Over-Under/LI")
        self.assertEqual(_infer_type("RL005", ""), "Endurance")

    def test_preserves_existing_keyword_matching(self) -> None:
        self.assertEqual(_infer_type("Critical Velocity Builder", ""), "CV")
        self.assertEqual(_infer_type("Hill Session", ""), "Hills")


class WorkoutLibraryFitTests(unittest.TestCase):
    def test_fit_metadata_returns_empty_without_parser(self) -> None:
        meta = _extract_fit_metadata(b"not-a-real-fit")
        self.assertIsInstance(meta, dict)

    @patch("plan_generator.workout_library._extract_fit_metadata", return_value={"duration_minutes": 42.5, "sport": "running", "parser_mode": "fitparse"})
    def test_parse_fit_member_uses_extracted_metadata(self, _meta_mock) -> None:
        rec = _parse_zip_member("z.zip", "Running_Fast_Finish.zip::RFF032.fit", b"FITBIN")
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.duration_minutes, 42.5)
        self.assertEqual(rec.metadata.get("parser_mode"), "fitparse")
        self.assertEqual(rec.workout_type, "Fast Finish")


if __name__ == "__main__":
    unittest.main()
