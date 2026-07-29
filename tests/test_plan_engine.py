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
            "fnd-2": {"uid": "fnd-2", "name": "RF035 Foundation", "type": "Foundation", "duration_min": 35.0},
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
        self.assertIn("Mon", by_day)
        self.assertEqual(by_day["Mon"][0], "rec-1")
        self.assertTrue(by_day["Mon"][1].startswith("recovery:"))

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

    # -----------------------------------------------------------------------
    # Multi-constraint combination tests
    # -----------------------------------------------------------------------

    def test_max_sessions_plus_off_days_condenses_schedule(self) -> None:
        """Verify that max_sessions and off_days combine to produce a tight schedule."""
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sun",
            max_sessions=4,  # Only 4 sessions allowed
            include_recovery=True,
            unavailable_days=["Wed", "Fri"],  # 2 off days
        )

        # With 4 sessions max and Wed+Fri unavailable, expect 4 or fewer slots
        self.assertLessEqual(len(slots), 4)
        # Verify Wed and Fri are excluded
        self.assertNotIn(("Wed", "foundation"), slots)
        self.assertNotIn(("Fri", "foundation"), slots)
        # Long run should still be on preferred day if possible
        self.assertIn(("Sun", "long"), slots)

    def test_preferred_long_day_unavailable_cascades_correctly(self) -> None:
        """Verify that when preferred_long_run_day is unavailable, fallback is used."""
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sat",
            max_sessions=None,
            include_recovery=True,
            unavailable_days=["Sat", "Fri"],
        )

        # Sat is unavailable (preferred), should fallback to next available
        self.assertNotIn(("Sat", "long"), slots)
        self.assertNotIn(("Fri", "foundation"), slots)  # Fri is also unavailable
        # Fallback should pick Sun or Thu or earlier
        long_slots = [s for s in slots if s[1] == "long"]
        self.assertEqual(len(long_slots), 1)
        self.assertIn(long_slots[0][0], ("Sun", "Thu", "Mon"))

    def test_max_sessions_prioritizes_quality_and_long_run(self) -> None:
        """Verify that when reducing sessions, foundation days are dropped first."""
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sun",
            max_sessions=3,  # Very tight: 3 sessions only
            include_recovery=True,
            unavailable_days=None,
        )

        self.assertEqual(len(slots), 3)
        # Long run and quality should be preserved
        long_present = any(role == "long" for _, role in slots)
        quality_present = any(role.startswith("quality") for _, role in slots)
        self.assertTrue(long_present, "Long run should be preserved with max_sessions=3")
        self.assertTrue(quality_present, "Quality session should be preserved with max_sessions=3")

    def test_max_sessions_with_recovery_week(self) -> None:
        """Verify recovery weeks respect max_sessions."""
        slots = _build_week_slots(
            is_recovery=True,  # Recovery week template
            preferred_long_run_day="Sun",
            max_sessions=3,
            include_recovery=False,
            unavailable_days=None,
        )

        # Recovery week has fewer baseline slots; max_sessions should further limit
        self.assertLessEqual(len(slots), 3)
        # Should still have a long_short run
        long_short_present = any(role == "long_short" for _, role in slots)
        self.assertTrue(long_short_present, "Long short run should be in recovery week")

    def test_three_constraints_combined(self) -> None:
        """Extreme test: preferred_day unavailable + off_days + max_sessions."""
        slots = _build_week_slots(
            is_recovery=False,
            preferred_long_run_day="Sat",  # Preferred day
            max_sessions=4,  # 4 sessions max
            include_recovery=True,
            unavailable_days=["Sat", "Wed"],  # Sat (preferred) is off; Wed is off
        )

        # Constraints:
        # - Wed and Sat unavailable (2 days out)
        # - Max 4 sessions
        # - Preferred long day is unavailable, must fallback
        self.assertLessEqual(len(slots), 4)
        self.assertNotIn(("Sat", "long"), slots)
        self.assertNotIn(("Wed", "foundation"), slots)

        # Long run should be on a fallback day
        long_slots = [s for s in slots if s[1] == "long"]
        self.assertEqual(len(long_slots), 1)
        self.assertNotEqual(long_slots[0][0], "Sat")
        self.assertNotEqual(long_slots[0][0], "Wed")


if __name__ == "__main__":
    unittest.main()
