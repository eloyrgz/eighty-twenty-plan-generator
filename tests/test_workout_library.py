from __future__ import annotations

import unittest

from plan_generator.workout_library import _infer_type


class WorkoutLibraryInferTypeTests(unittest.TestCase):
    def test_infers_80_20_code_types(self) -> None:
        self.assertEqual(_infer_type("ER90 Endurance Run", ""), "Endurance")
        self.assertEqual(_infer_type("RRE30 Recovery Run", ""), "Recovery")
        self.assertEqual(_infer_type("RPI32 Progression Intervals", ""), "Progression Intervals")
        self.assertEqual(_infer_type("RFF46 Fast Finish", ""), "Fast Finish")

    def test_infers_additional_code_families(self) -> None:
        self.assertEqual(_infer_type("RSP21", ""), "Variable-Int")
        self.assertEqual(_infer_type("RLFF1", ""), "Fast Finish")
        self.assertEqual(_infer_type("RLSP1", ""), "Variable-Int")
        self.assertEqual(_infer_type("RMP002", ""), "Marathon Pace")
        self.assertEqual(_infer_type("RA005 Acceleration Run", ""), "Accelerations")
        self.assertEqual(_infer_type("RD003 Depletion Run", ""), "Endurance")

    def test_preserves_existing_keyword_matching(self) -> None:
        self.assertEqual(_infer_type("Critical Velocity Builder", ""), "CV")
        self.assertEqual(_infer_type("Hill Session", ""), "Hills")


if __name__ == "__main__":
    unittest.main()
