from __future__ import annotations

import unittest

from plan_generator.cli import _build_parser


class GenerateOptionParsingTests(unittest.TestCase):
    def test_generate_plan_parses_long_run_day_and_max_sessions(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "generate-plan",
                "--blueprint", "4",
                "--label", "Athlete",
                "--long-run-day", "Sat",
                "--max-sessions", "5",
            ]
        )

        self.assertEqual(args.long_run_day, "Sat")
        self.assertEqual(args.max_sessions, 5)

    def test_generate_plan_parses_multiple_off_days(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "generate-plan",
                "--blueprint", "4",
                "--label", "Athlete",
                "--off-day", "Wed",
                "--off-day", "Fri",
            ]
        )

        self.assertEqual(args.off_day, ["Wed", "Fri"])

    def test_generate_plan_accepts_documented_aliases(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "generate-plan",
                "--blueprint-id", "4",
                "--label", "Athlete",
                "--target-hours", "7.0",
            ]
        )

        self.assertEqual(args.blueprint, 4)
        self.assertEqual(args.hours, 7.0)

    def test_export_plan_ics_parses_start_date(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "export-plan-ics",
                "--instance-id", "5",
                "--start-date", "2026-07-13",
                "--workout-text-zip", "data/workouts_from_levels.zip",
                "--workout-library-csv", "exports/workout_library.csv",
                "--output", "exports/plan_instance_5.ics",
            ]
        )

        self.assertEqual(args.instance_id, 5)
        self.assertEqual(args.start_date, "2026-07-13")
        self.assertEqual(args.workout_text_zip, "data/workouts_from_levels.zip")
        self.assertEqual(args.workout_library_csv, "exports/workout_library.csv")
        self.assertEqual(args.output, "exports/plan_instance_5.ics")

    def test_export_plan_workout_files_parses_options(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "export-plan-workout-files",
                "--instance-id", "5",
                "--start-date", "2026-07-13",
                "--workout-fit-zip", "/tmp/workouts.zip",
                "--workout-library-csv", "exports/workout_library.csv",
                "--output-dir", "exports/plan5_fit",
            ]
        )

        self.assertEqual(args.instance_id, 5)
        self.assertEqual(args.start_date, "2026-07-13")
        self.assertEqual(args.workout_fit_zip, "/tmp/workouts.zip")
        self.assertEqual(args.workout_library_csv, "exports/workout_library.csv")
        self.assertEqual(args.output_dir, "exports/plan5_fit")


if __name__ == "__main__":
    unittest.main()