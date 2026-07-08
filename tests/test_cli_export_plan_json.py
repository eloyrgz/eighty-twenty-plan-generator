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


if __name__ == "__main__":
    unittest.main()
