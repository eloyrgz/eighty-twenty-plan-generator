from __future__ import annotations

import unittest

from plan_generator.workout_library import _infer_type


class WorkoutLibraryInferTypeTests(unittest.TestCase):
    def test_infers_80_20_code_types(self) -> None:
        self.assertEqual(_infer_type("ER90 Endurance Run", ""), "Endurance")
        self.assertEqual(_infer_type("RRE30 Recovery Run", ""), "Recovery")
        self.assertEqual(_infer_type("RPI32 Progression Intervals", ""), "Progression Intervals")
        self.assertEqual(_infer_type("RFF46 Fast Finish", ""), "Fast Finish")

    def test_preserves_existing_keyword_matching(self) -> None:
        self.assertEqual(_infer_type("Critical Velocity Builder", ""), "CV")
        self.assertEqual(_infer_type("Hill Session", ""), "Hills")


if __name__ == "__main__":
    unittest.main()
