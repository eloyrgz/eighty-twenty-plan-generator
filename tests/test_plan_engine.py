from __future__ import annotations

import unittest

from plan_generator.plan_engine import _build_week_slots, _resolve_workout_type, _select_week_workouts


class PlanEngineTests(unittest.TestCase):
    def test_resolve_workout_type_prefers_known_raw_type(self) -> None:
        self.assertEqual(_resolve_workout_type("anything", "Tempo"), "Tempo")

    def test_resolve_workout_type_infers_from_name(self) -> None:
        self.assertEqual(_resolve_workout_type("ER80 Endurance Run", None), "Endurance")
        self.assertEqual(_resolve_workout_type("RRE30 Recovery Run", "Unknown"), "Recovery")
        self.assertEqual(_resolve_workout_type("Tempo Builder", None), "Tempo")

    def test_select_week_workouts_uses_endurance_for_long_slot(self) -> None:
        library = {
            "fnd-1": {"uid": "fnd-1", "name": "RF060 Foundation", "type": "Foundation", "duration_min": 60.0},
            "cv-1": {"uid": "cv-1", "name": "RCV36", "type": "CV", "duration_min": 50.0},
            "end-1": {"uid": "end-1", "name": "ER180", "type": "Endurance", "duration_min": 180.0},
            "rec-1": {"uid": "rec-1", "name": "RRE30", "type": "Recovery", "duration_min": 30.0},
        }

        workouts = _select_week_workouts(
            template={"phase_name": "Build", "is_recovery": False},
            library=library,
            target_hours=7.0,
            is_recovery=False,
            max_long_run_h=4.0,
            include_recovery=True,
            preferred_long_run_day="Sun",
            max_sessions=None,
            unavailable_days=None,
        )

        by_day = {day: (uid, notes) for day, uid, notes in workouts}

        self.assertIn("Sun", by_day)
        self.assertEqual(by_day["Sun"][0], "end-1")
        self.assertTrue(by_day["Sun"][1].startswith("long:"))
        self.assertNotIn("placeholder:long", [uid for _, uid, _ in workouts])
        self.assertIn("Sun+1", by_day)
        self.assertEqual(by_day["Sun+1"][0], "rec-1")

    def test_build_week_slots_moves_long_run_to_preferred_day(self) -> None:
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sat",
            max_sessions=None,
            include_recovery=True,
            unavailable_days=None,
        )

        self.assertIn(("Sat", "long"), slots)
        self.assertNotIn(("Sun", "long"), slots)

    def test_build_week_slots_respects_max_sessions(self) -> None:
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sun",
            max_sessions=5,
            include_recovery=True,
            unavailable_days=None,
        )

        self.assertEqual(len(slots), 5)
        self.assertIn(("Sun", "long"), slots)

    def test_build_week_slots_removes_unavailable_days(self) -> None:
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sun",
            max_sessions=None,
            include_recovery=True,
            unavailable_days=["Wed", "Fri"],
        )

        self.assertNotIn(("Wed", "foundation"), slots)
        self.assertNotIn(("Fri", "foundation"), slots)
        self.assertIn(("Sun", "long"), slots)

    def test_build_week_slots_falls_back_when_preferred_long_day_unavailable(self) -> None:
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sun",
            max_sessions=None,
            include_recovery=True,
            unavailable_days=["Sun"],
        )

        self.assertNotIn(("Sun", "long"), slots)
        self.assertIn(("Sat", "long"), slots)


if __name__ == "__main__":
    unittest.main()
