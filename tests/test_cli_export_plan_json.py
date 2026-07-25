import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from plan_generator import cli


class FakeDB:
    def __init__(self):
        self.closed = False

    def fetchall(self, sql, params=None):
        if "COUNT(*) AS total_workouts" in sql:
            return [(10, 3, 4, 5, 2)]

        if "WHERE COALESCE(workout_type, 'Unknown') = 'Unknown'" in sql:
            return [
                ("uid-a", "RSP21", "Running_Speed_Play.zip::RSP21.fit"),
                ("uid-b", "RSP22", "Running_Speed_Play.zip::RSP22.fit"),
                ("uid-c", "RFF032 Fast Finish", "Running_Fast_Finish.zip::RFF032.fit"),
            ]

        if "FROM plan_gen.plan_instances" in sql and "WHERE id = %s" in sql:
            if params == (99,):
                return []
            return [(2, "Athlete", 50.0, 18, 7.0, "2026-07-08 00:00:00+00")]

        if "FROM plan_gen.plan_instances" in sql and "ORDER BY id DESC" in sql:
            return [(2, "Athlete", 50.0, 18, 7.0, "2026-07-08 00:00:00+00")]

        if "FROM plan_gen.plan_instance_workouts" in sql:
            return [
                (1, "Mon", "uid-1", "quality:CV", "RCV 1", "CV", 45.0, "Moderate-High"),
                (1, "Tue", "uid-2", "foundation:Foundation", "RF 2", "Foundation", 40.0, "Low"),
            ]

        if "FROM plan_gen.workout_library" in sql:
            return [
                ("uid-1", "RCV 1", "workouts_from_levels.zip", "workouts/026_rcv001.txt", "VO2max", "Z2, Z4", 65.0, "Warm up 10 min\n6x3 min Z4\nCool down 10 min"),
                ("uid-2", "RF 2", "workouts_from_levels.zip", "workouts/101_rf2.txt", "Aerobic", "Z1-Z2", 40.0, "Easy run 40 min"),
            ]

        return []

    def close(self):
        self.closed = True


class ExportPlanJsonTests(unittest.TestCase):
    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_json_writes_payload(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan.json"
            args = argparse.Namespace(schema="plan_gen", instance_id=2, output=str(out), grouped=False)
            cli._cmd_export_plan_json(args)

            self.assertTrue(out.exists())
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["plan_instance_id"], 2)
            self.assertEqual(len(payload["workouts"]), 2)
            self.assertEqual(payload["workouts"][0]["workout_uid"], "uid-1")

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_json_grouped_includes_weeks(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan_grouped.json"
            args = argparse.Namespace(schema="plan_gen", instance_id=2, output=str(out), grouped=True)
            cli._cmd_export_plan_json(args)

            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertIn("weeks", payload)
            self.assertEqual(len(payload["weeks"]), 1)
            self.assertEqual(payload["weeks"][0]["week_number"], 1)
            self.assertEqual(len(payload["weeks"][0]["workouts"]), 2)

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_json_handles_missing_instance(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()
        args = argparse.Namespace(schema="plan_gen", instance_id=99, output=None, grouped=False)

        with patch("builtins.print") as mocked_print:
            cli._cmd_export_plan_json(args)

        mocked_print.assert_any_call("EXPORT FAILED: no plan instance found for id=99")

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_csv_writes_rows(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan.csv"
            args = argparse.Namespace(schema="plan_gen", instance_id=2, output=str(out))
            cli._cmd_export_plan_csv(args)

            self.assertTrue(out.exists())
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn("plan_instance_id,athlete_label,week_number,day_name", lines[0])
            self.assertIn("uid-1", lines[1])

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_ics_writes_calendar(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan.ics"
            args = argparse.Namespace(
                schema="plan_gen",
                instance_id=2,
                start_date="2026-07-13",
                workout_text_zip=None,
                workout_library_csv=None,
                output=str(out),
            )
            cli._cmd_export_plan_ics(args)

            self.assertTrue(out.exists())
            text = out.read_text(encoding="utf-8")
            self.assertIn("BEGIN:VCALENDAR", text)
            self.assertIn("SUMMARY:RCV 1", text)
            self.assertIn("DTSTART;VALUE=DATE:20260713", text)
            self.assertIn("DTSTART;VALUE=DATE:20260714", text)
            self.assertIn("Prescription:\\nWarm up 10 min\\n6x3 min Z4", text)
            self.assertIn("Purpose: VO2max", text)

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_ics_falls_back_to_code_match_for_prescription(self, db_cls, _db_uri):
        class FallbackDB(FakeDB):
            def fetchall(self, sql, params=None):
                if "FROM plan_gen.plan_instance_workouts" in sql:
                    return [
                        (1, "Mon", "uid-fit", "quality:CV", "Running Critical Velocity.zip::RCV005 Critical Velocity Run", "CV", None, "Moderate-High"),
                    ]
                if "FROM plan_gen.workout_library" in sql:
                    return [
                        ("uid-fit", "Running Critical Velocity.zip::RCV005 Critical Velocity Run", "workouts.zip", "Running_Critical_Velocity.zip::RCV005.fit", "VO2max", None, None, ""),
                        ("uid-text", "RCV005 Critical Velocity Run", "workouts_from_levels.zip", "workouts/026_rcv005_critical_velocity_run.txt", "VO2max", "Z2, Z4", 65.0, "WU 10 min\nMain 6x3 min Z4\nCD 10 min"),
                    ]
                return super().fetchall(sql, params)

        db_cls.return_value = FallbackDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan_fallback.ics"
            args = argparse.Namespace(
                schema="plan_gen",
                instance_id=2,
                start_date="2026-07-13",
                workout_text_zip=None,
                workout_library_csv=None,
                output=str(out),
            )
            cli._cmd_export_plan_ics(args)

            text = out.read_text(encoding="utf-8")
            self.assertIn("SUMMARY:Running Critical Velocity.zip::RCV005 Critical Velocity Run", text)
            self.assertIn("Prescription:\\nWU 10 min\\nMain 6x3 min Z4", text)

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_ics_defaults_start_date_from_created_week(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan_default_start.ics"
            args = argparse.Namespace(
                schema="plan_gen",
                instance_id=2,
                start_date=None,
                workout_text_zip=None,
                workout_library_csv=None,
                output=str(out),
            )
            cli._cmd_export_plan_ics(args)

            text = out.read_text(encoding="utf-8")
            # created_at is 2026-07-08 (Wednesday), so default week start is Monday 2026-07-06.
            self.assertIn("DTSTART;VALUE=DATE:20260706", text)

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_quality_report_exports_unknown_rows(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "quality.csv"
            args = argparse.Namespace(schema="plan_gen", limit=2, output=str(out))

            with patch("builtins.print") as mocked_print:
                cli._cmd_quality_report(args)

            self.assertTrue(out.exists())
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 4)
            mocked_print.assert_any_call("Total workouts: 10")
            mocked_print.assert_any_call("Unknown workouts: 3")
            mocked_print.assert_any_call("Top unknown prefixes:")

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_workout_files_handles_missing_fit_zip(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()
        args = argparse.Namespace(
            schema="plan_gen",
            instance_id=2,
            start_date="2026-07-13",
            workout_fit_zip="/tmp/does-not-exist.zip",
            workout_library_csv=None,
            output_dir=None,
        )

        with patch("builtins.print") as mocked_print:
            cli._cmd_export_plan_workout_files(args)

        mocked_print.assert_any_call("EXPORT FAILED: workout FIT ZIP not found: /tmp/does-not-exist.zip")

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_link_manifest_writes_mapping(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            mapping = Path(tmp) / "mapping.csv"
            mapping.write_text(
                "workout_uid,workout_code,workout_name,intervals_workout_id,intervals_workout_url\n"
                "uid-1,,,111,https://intervals.icu/workout/111\n"
                ",RF2,,222,https://intervals.icu/workout/222\n",
                encoding="utf-8",
            )

            out = Path(tmp) / "link_manifest.csv"
            unmatched = Path(tmp) / "unmatched.csv"
            args = argparse.Namespace(
                schema="plan_gen",
                instance_id=2,
                start_date="2026-07-13",
                mapping_csv=str(mapping),
                output=str(out),
                write_unmatched=True,
                unmatched_output=str(unmatched),
            )

            cli._cmd_export_plan_link_manifest(args)

            self.assertTrue(out.exists())
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn("intervals_workout_id", lines[0])
            self.assertIn(",111,https://intervals.icu/workout/111,workout_uid", lines[1])
            self.assertIn(",222,https://intervals.icu/workout/222,workout_code", lines[2])
            self.assertFalse(unmatched.exists())

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_plan_link_manifest_handles_missing_mapping_csv(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()
        args = argparse.Namespace(
            schema="plan_gen",
            instance_id=2,
            start_date="2026-07-13",
            mapping_csv="/tmp/does-not-exist.csv",
            output=None,
            write_unmatched=False,
            unmatched_output=None,
        )

        with patch("builtins.print") as mocked_print:
            cli._cmd_export_plan_link_manifest(args)

        mocked_print.assert_any_call("EXPORT FAILED: mapping CSV not found: /tmp/does-not-exist.csv")

    @patch("plan_generator.cli.get_db_uri", return_value="postgres://ignored")
    @patch("plan_generator.cli.PlanGeneratorDB")
    def test_export_intervals_mapping_template_writes_unique_workouts(self, db_cls, _db_uri):
        db_cls.return_value = FakeDB()

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "intervals_map.csv"
            args = argparse.Namespace(
                schema="plan_gen",
                instance_id=2,
                output=str(out),
            )

            cli._cmd_export_intervals_mapping_template(args)

            self.assertTrue(out.exists())
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn("workout_uid,workout_code,workout_name", lines[0])
            self.assertIn("uid-1,RCV1,RCV 1", lines[1])
            self.assertIn("uid-2,RF2,RF 2", lines[2])


if __name__ == "__main__":
    unittest.main()
