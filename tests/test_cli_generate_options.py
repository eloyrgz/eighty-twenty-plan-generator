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

    def test_reset_db_requires_yes_flag_parsing(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(["reset-db", "--yes"])

        self.assertTrue(args.yes)

    def test_export_plan_link_manifest_parses_options(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "export-plan-link-manifest",
                "--instance-id", "5",
                "--start-date", "2026-07-13",
                "--mapping-csv", "exports/intervals_workout_map.csv",
                "--output", "exports/plan_instance_5_link_manifest.csv",
                "--write-unmatched",
                "--unmatched-output", "exports/plan_instance_5_link_manifest_unmatched.csv",
            ]
        )

        self.assertEqual(args.instance_id, 5)
        self.assertEqual(args.start_date, "2026-07-13")
        self.assertEqual(args.mapping_csv, "exports/intervals_workout_map.csv")
        self.assertEqual(args.output, "exports/plan_instance_5_link_manifest.csv")
        self.assertTrue(args.write_unmatched)
        self.assertEqual(args.unmatched_output, "exports/plan_instance_5_link_manifest_unmatched.csv")

    def test_export_intervals_mapping_template_parses_options(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "export-intervals-mapping-template",
                "--instance-id", "5",
                "--output", "exports/intervals_workout_map.csv",
            ]
        )

        self.assertEqual(args.instance_id, 5)
        self.assertEqual(args.output, "exports/intervals_workout_map.csv")

    def test_repair_fit_hr_targets_parses_options(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "repair-fit-hr-targets",
                "--input-dir", "exports/raw_fit",
                "--output-dir", "exports/corrected_fit",
                "--dry-run",
                "--audit-csv", "exports/fit_hr_audit.csv",
            ]
        )

        self.assertEqual(args.input_dir, "exports/raw_fit")
        self.assertEqual(args.output_dir, "exports/corrected_fit")
        self.assertTrue(args.dry_run)
        self.assertEqual(args.audit_csv, "exports/fit_hr_audit.csv")

    def test_add_fit_descriptions_parses_group_by_category(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "add-fit-descriptions",
                "--input-dir", "exports/corrected_fit",
                "--output-dir", "exports/enriched_fit",
                "--descriptions-csv", "data/workout_descriptions.csv",
                "--group-by-category",
            ]
        )

        self.assertEqual(args.input_dir, "exports/corrected_fit")
        self.assertEqual(args.output_dir, "exports/enriched_fit")
        self.assertEqual(args.descriptions_csv, "data/workout_descriptions.csv")
        self.assertTrue(args.group_by_category)


if __name__ == "__main__":
    unittest.main()