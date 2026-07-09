"""
Tests for plan quality validation.

Tests cover:
- Weekly hour tolerance checks
- Long-run day placement
- Off-day compliance
- Max-sessions constraint
- Placeholder workout detection
"""
from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from plan_generator.plan_validator import (
    ValidationIssue,
    ValidationReport,
    validate_plan,
    _validate_weekly_hours,
    _validate_long_run_day,
    _validate_off_days,
    _validate_max_sessions,
    _detect_placeholders,
)


class ValidationIssueTests(unittest.TestCase):
    def test_creates_with_defaults(self) -> None:
        iss = ValidationIssue(
            level="warning",
            category="hours",
            message="Test message",
        )
        self.assertEqual(iss.level, "warning")
        self.assertEqual(iss.category, "hours")
        self.assertEqual(iss.details, {})

    def test_serializes_to_dict(self) -> None:
        iss = ValidationIssue(
            level="error",
            category="off_day",
            message="Bad day",
            details={"week": 1, "day": "Wed"},
        )
        d = {
            "level": iss.level,
            "category": iss.category,
            "message": iss.message,
            "details": iss.details,
        }
        self.assertEqual(d["level"], "error")
        self.assertEqual(d["details"]["week"], 1)


class ValidationReportTests(unittest.TestCase):
    def test_status_pass_when_no_errors(self) -> None:
        report = ValidationReport(
            plan_instance_id=1,
            status="pass",
            issues=[],
            summary={"total_issues": 0},
        )
        self.assertTrue(report.passed)
        self.assertFalse(report.has_errors)

    def test_status_warning_detected(self) -> None:
        report = ValidationReport(
            plan_instance_id=1,
            status="warning",
            issues=[
                ValidationIssue(level="warning", category="hours", message="Hours low")
            ],
            summary={"total_issues": 1, "warnings": 1},
        )
        self.assertTrue(report.has_warnings)
        self.assertFalse(report.has_errors)

    def test_status_fail_when_errors(self) -> None:
        report = ValidationReport(
            plan_instance_id=1,
            status="fail",
            issues=[
                ValidationIssue(level="error", category="off_day", message="Workout on off day")
            ],
            summary={"total_issues": 1, "errors": 1},
        )
        self.assertFalse(report.passed)
        self.assertTrue(report.has_errors)

    def test_serializes_to_dict(self) -> None:
        report = ValidationReport(
            plan_instance_id=42,
            status="pass",
            issues=[
                ValidationIssue(level="info", category="long_run_day", message="Info only")
            ],
            summary={"total_issues": 1},
        )
        d = report.to_dict()
        self.assertEqual(d["plan_instance_id"], 42)
        self.assertEqual(d["status"], "pass")
        self.assertEqual(len(d["issues"]), 1)


class WeeklyHoursValidationTests(unittest.TestCase):
    def test_hours_within_tolerance(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
                {"day_name": "Tue", "workout_uid": "WK-2", "notes": "foundation"},
                {"day_name": "Wed", "workout_uid": "WK-3", "notes": "foundation"},
                {"day_name": "Thu", "workout_uid": "WK-4", "notes": "quality"},
                {"day_name": "Fri", "workout_uid": "WK-5", "notes": "foundation"},
                {"day_name": "Sun", "workout_uid": "WK-6", "notes": "long"},
            ]
        }
        library = {
            "WK-1": {"duration_minutes": 60.0},
            "WK-2": {"duration_minutes": 45.0},
            "WK-3": {"duration_minutes": 45.0},
            "WK-4": {"duration_minutes": 60.0},
            "WK-5": {"duration_minutes": 45.0},
            "WK-6": {"duration_minutes": 120.0},
        }
        issues = _validate_weekly_hours(
            workouts_by_week=workouts_by_week,
            target_hours=5.7,
            tolerance=0.10,
            library=library,
        )
        # 60 + 45 + 45 + 60 + 45 + 120 = 375 min = 6.25h; target 5.7h ±10% = [5.13, 6.27]
        self.assertEqual(len(issues), 0)

    def test_hours_below_tolerance_warns(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
            ]
        }
        library = {
            "WK-1": {"duration_minutes": 30.0},
        }
        issues = _validate_weekly_hours(
            workouts_by_week=workouts_by_week,
            target_hours=5.0,
            tolerance=0.10,
            library=library,
        )
        # 30 min = 0.5h; target 5.0h ±10% = [4.5, 5.5]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].level, "warning")
        self.assertIn("below", issues[0].message.lower())

    def test_hours_above_tolerance_warns(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
                {"day_name": "Wed", "workout_uid": "WK-2", "notes": "foundation"},
                {"day_name": "Fri", "workout_uid": "WK-3", "notes": "foundation"},
                {"day_name": "Sun", "workout_uid": "WK-4", "notes": "long"},
            ]
        }
        library = {
            "WK-1": {"duration_minutes": 120.0},
            "WK-2": {"duration_minutes": 60.0},
            "WK-3": {"duration_minutes": 60.0},
            "WK-4": {"duration_minutes": 180.0},
        }
        issues = _validate_weekly_hours(
            workouts_by_week=workouts_by_week,
            target_hours=5.0,
            tolerance=0.10,
            library=library,
        )
        # 120 + 60 + 60 + 180 = 420 min = 7h; target 5.0h ±10% = [4.5, 5.5]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].level, "warning")
        self.assertIn("above", issues[0].message.lower())

    def test_missing_duration_not_counted(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
                {"day_name": "Wed", "workout_uid": "WK-2", "notes": "placeholder"},
            ]
        }
        library = {
            "WK-1": {"duration_minutes": 60.0},
            "WK-2": {"duration_minutes": None},  # Unknown duration
        }
        issues = _validate_weekly_hours(
            workouts_by_week=workouts_by_week,
            target_hours=5.0,
            tolerance=0.10,
            library=library,
        )
        # Only WK-1 counts: 60 min = 1h; target 5.0h ±10% = [4.5, 5.5]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].level, "warning")


class LongRunDayValidationTests(unittest.TestCase):
    def test_long_run_on_preferred_day_passes(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Sun", "workout_uid": "WK-LR", "notes": "long:endurance"},
            ]
        }
        issues = _validate_long_run_day(
            workouts_by_week=workouts_by_week,
            preferred_day="Sun",
        )
        self.assertEqual(len(issues), 0)

    def test_long_run_on_different_day_is_info(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Sat", "workout_uid": "WK-LR", "notes": "long:endurance"},
            ]
        }
        issues = _validate_long_run_day(
            workouts_by_week=workouts_by_week,
            preferred_day="Sun",
        )
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].level, "info")

    def test_long_run_with_plus_notation(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Sun+1", "workout_uid": "WK-REC", "notes": "recovery:post-long"},
                {"day_name": "Sun", "workout_uid": "WK-LR", "notes": "long:endurance"},
            ]
        }
        issues = _validate_long_run_day(
            workouts_by_week=workouts_by_week,
            preferred_day="Sun",
        )
        self.assertEqual(len(issues), 0)

    def test_no_long_run_in_week_skipped(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
            ]
        }
        issues = _validate_long_run_day(
            workouts_by_week=workouts_by_week,
            preferred_day="Sun",
        )
        self.assertEqual(len(issues), 0)


class OffDayValidationTests(unittest.TestCase):
    def test_no_unavailable_days_passes(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Wed", "workout_uid": "WK-1", "notes": "quality"},
            ]
        }
        issues = _validate_off_days(
            workouts_by_week=workouts_by_week,
            unavailable_days=[],
        )
        self.assertEqual(len(issues), 0)

    def test_workout_on_unavailable_day_errors(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Wed", "workout_uid": "WK-1", "notes": "quality"},
            ]
        }
        issues = _validate_off_days(
            workouts_by_week=workouts_by_week,
            unavailable_days=["Wed", "Fri"],
        )
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].level, "error")
        self.assertIn("Wed", issues[0].message)

    def test_workout_on_available_day_passes(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
            ]
        }
        issues = _validate_off_days(
            workouts_by_week=workouts_by_week,
            unavailable_days=["Wed", "Fri"],
        )
        self.assertEqual(len(issues), 0)

    def test_plus_notation_day_checked(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Wed+1", "workout_uid": "WK-REC", "notes": "recovery:post-long"},
            ]
        }
        issues = _validate_off_days(
            workouts_by_week=workouts_by_week,
            unavailable_days=["Wed"],
        )
        self.assertEqual(len(issues), 1)


class MaxSessionsValidationTests(unittest.TestCase):
    def test_no_limit_passes(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
                {"day_name": "Tue", "workout_uid": "WK-2", "notes": "foundation"},
                {"day_name": "Wed", "workout_uid": "WK-3", "notes": "foundation"},
                {"day_name": "Thu", "workout_uid": "WK-4", "notes": "quality"},
                {"day_name": "Fri", "workout_uid": "WK-5", "notes": "foundation"},
                {"day_name": "Sat", "workout_uid": "WK-6", "notes": "foundation"},
                {"day_name": "Sun", "workout_uid": "WK-7", "notes": "long"},
            ]
        }
        issues = _validate_max_sessions(
            workouts_by_week=workouts_by_week,
            max_sessions=None,
        )
        self.assertEqual(len(issues), 0)

    def test_within_limit_passes(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
                {"day_name": "Wed", "workout_uid": "WK-3", "notes": "foundation"},
                {"day_name": "Sun", "workout_uid": "WK-7", "notes": "long"},
            ]
        }
        issues = _validate_max_sessions(
            workouts_by_week=workouts_by_week,
            max_sessions=5,
        )
        self.assertEqual(len(issues), 0)

    def test_exceeds_limit_errors(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1", "notes": "quality"},
                {"day_name": "Tue", "workout_uid": "WK-2", "notes": "foundation"},
                {"day_name": "Wed", "workout_uid": "WK-3", "notes": "foundation"},
                {"day_name": "Thu", "workout_uid": "WK-4", "notes": "quality"},
                {"day_name": "Fri", "workout_uid": "WK-5", "notes": "foundation"},
                {"day_name": "Sun", "workout_uid": "WK-7", "notes": "long"},
            ]
        }
        issues = _validate_max_sessions(
            workouts_by_week=workouts_by_week,
            max_sessions=4,
        )
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].level, "error")
        self.assertIn("exceeds", issues[0].message.lower())


class PlaceholderDetectionTests(unittest.TestCase):
    def test_no_placeholders_passes(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1-abc", "notes": "quality:cv"},
            ]
        }
        issues = _detect_placeholders(workouts_by_week)
        self.assertEqual(len(issues), 0)

    def test_detects_placeholder_warns(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "placeholder:quality", "notes": "placeholder:quality"},
            ]
        }
        issues = _detect_placeholders(workouts_by_week)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].level, "warning")
        self.assertIn("placeholder", issues[0].message.lower())

    def test_mixed_placeholders_and_real(self) -> None:
        workouts_by_week = {
            1: [
                {"day_name": "Mon", "workout_uid": "WK-1-abc", "notes": "quality:cv"},
                {"day_name": "Wed", "workout_uid": "placeholder:foundation", "notes": "placeholder:foundation"},
                {"day_name": "Sun", "workout_uid": "WK-7-xyz", "notes": "long:endurance"},
            ]
        }
        issues = _detect_placeholders(workouts_by_week)
        self.assertEqual(len(issues), 1)


class IntegrationValidationTests(unittest.TestCase):
    """End-to-end validation tests with mock database."""

    def _make_mock_db(
        self,
        instance: tuple,
        workouts: list[tuple],
        library: list[tuple],
    ) -> MagicMock:
        """Create a mock DB that returns instance, workouts, and library."""
        db = MagicMock()

        def fetchall_impl(sql: str, params: tuple | None = None) -> list[tuple]:
            if "plan_instances" in sql and "WHERE id =" in sql:
                return [instance]
            elif "plan_instance_workouts" in sql:
                return workouts
            elif "workout_library" in sql:
                return library
            return []

        db.fetchall = fetchall_impl
        return db

    def test_full_validation_pass(self) -> None:
        """Validate a well-formed plan."""
        constraints = {
            "preferred_long_run_day": "Sun",
            "unavailable_days": [],
            "max_sessions": None,
        }
        instance = (
            1,  # id
            "Test Plan",  # athlete_label
            12,  # available_weeks
            5.0,  # target_weekly_hours
            240,  # max_long_run_minutes
            json.dumps(constraints),  # constraints
        )
        workouts = [
            (1, "Mon", "WK-Q1", "quality"),
            (1, "Tue", "WK-F1", "foundation"),
            (1, "Wed", "WK-F2", "foundation"),
            (1, "Thu", "WK-Q2", "quality"),
            (1, "Fri", "WK-F3", "foundation"),
            (1, "Sun", "WK-LR", "long"),
        ]
        library = [
            ("WK-Q1", "Quality 1", "CV", 60.0, "High", "Power"),
            ("WK-F1", "Foundation", "Foundation", 45.0, "Low", "Build"),
            ("WK-F2", "Foundation 2", "Foundation", 45.0, "Low", "Build"),
            ("WK-Q2", "Quality 2", "Tempo", 45.0, "High", "Threshold"),
            ("WK-F3", "Foundation 3", "Foundation", 45.0, "Low", "Build"),
            ("WK-LR", "Long Run", "Endurance", 60.0, "Low", "Endurance"),
        ]

        db = self._make_mock_db(instance, workouts, library)

        report = validate_plan(db, "plan_gen", 1)

        # 60 + 45 + 45 + 45 + 45 + 60 = 300 min = 5.0h; target 5.0h ±10% = [4.5, 5.5]
        self.assertEqual(report.status, "pass")
        self.assertFalse(report.has_errors)


if __name__ == "__main__":
    unittest.main()
