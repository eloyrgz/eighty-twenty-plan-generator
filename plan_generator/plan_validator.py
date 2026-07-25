"""
Plan Quality Validator — Phase 2

Validates generated training plans against:
1. Weekly hour targets (±10% tolerance by default)
2. Long-run day placement compliance
3. Off-day (unavailable) day compliance
4. Max-sessions constraint compliance
5. Placeholder workout detection

Returns a validation report with pass/fail status and detailed findings.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db import PlanGeneratorDB


@dataclass
class ValidationIssue:
    """A single validation finding (pass or fail)."""
    level: str  # "info", "warning", "error"
    category: str  # "hours", "long_run_day", "off_day", "max_sessions", "placeholders"
    message: str
    details: dict = None

    def __post_init__(self):
        if self.details is None:
            self.details = {}


@dataclass
class ValidationReport:
    """Complete validation result for a plan instance."""
    plan_instance_id: int
    status: str  # "pass", "warning", "fail"
    issues: list[ValidationIssue]
    summary: dict

    @property
    def passed(self) -> bool:
        return self.status == "pass"

    @property
    def has_errors(self) -> bool:
        return any(iss.level == "error" for iss in self.issues)

    @property
    def has_warnings(self) -> bool:
        return any(iss.level == "warning" for iss in self.issues)

    def to_dict(self) -> dict:
        """Serialize to a dict suitable for JSON output."""
        return {
            "plan_instance_id": self.plan_instance_id,
            "status": self.status,
            "summary": self.summary,
            "issues": [
                {
                    "level": iss.level,
                    "category": iss.category,
                    "message": iss.message,
                    "details": iss.details,
                }
                for iss in self.issues
            ],
        }


def validate_plan(
    db: "PlanGeneratorDB",
    schema: str,
    plan_instance_id: int,
    hours_tolerance: float = 0.10,  # ±10%
) -> ValidationReport:
    """
    Validate a generated plan instance against multiple criteria.

    Args:
        db: Database connection
        schema: Schema name (e.g., "plan_gen")
        plan_instance_id: ID of the plan_instances row to validate
        hours_tolerance: Acceptable deviation from weekly hour target (e.g., 0.10 = ±10%)

    Returns:
        ValidationReport with pass/fail status and detailed findings
    """
    issues: list[ValidationIssue] = []

    # Load plan instance
    instance_row = _load_plan_instance(db, schema, plan_instance_id)
    if not instance_row:
        return ValidationReport(
            plan_instance_id=plan_instance_id,
            status="fail",
            issues=[
                ValidationIssue(
                    level="error",
                    category="instance",
                    message=f"Plan instance {plan_instance_id} not found",
                )
            ],
            summary={"total_issues": 1},
        )

    # Parse instance and constraints
    raw_constraints = instance_row[5]
    if isinstance(raw_constraints, dict):
        constraints = raw_constraints
    elif raw_constraints:
        constraints = json.loads(raw_constraints)
    else:
        constraints = {}

    instance = {
        "id": instance_row[0],
        "athlete_label": instance_row[1],
        "available_weeks": instance_row[2],
        "target_weekly_hours": float(instance_row[3]) if instance_row[3] else 5.7,
        "max_long_run_minutes": instance_row[4],
        "constraints": constraints,
    }

    # Load workouts for this plan
    workouts_by_week = _load_plan_workouts(db, schema, plan_instance_id)

    # Validate weekly hours
    issues.extend(_validate_weekly_hours(
        workouts_by_week=workouts_by_week,
        target_hours=instance["target_weekly_hours"],
        tolerance=hours_tolerance,
        library=_load_workout_library(db, schema),
    ))

    # Validate long-run day placement
    issues.extend(_validate_long_run_day(
        workouts_by_week=workouts_by_week,
        preferred_day=instance["constraints"].get("preferred_long_run_day", "Sun"),
    ))

    # Validate off-day compliance
    issues.extend(_validate_off_days(
        workouts_by_week=workouts_by_week,
        unavailable_days=instance["constraints"].get("unavailable_days", []),
    ))

    # Validate max_sessions constraint
    issues.extend(_validate_max_sessions(
        workouts_by_week=workouts_by_week,
        max_sessions=instance["constraints"].get("max_sessions"),
    ))

    # Detect placeholder workouts
    issues.extend(_detect_placeholders(workouts_by_week))

    # Compute overall status
    errors = [i for i in issues if i.level == "error"]
    warnings = [i for i in issues if i.level == "warning"]
    overall_status = "fail" if errors else ("warning" if warnings else "pass")

    return ValidationReport(
        plan_instance_id=plan_instance_id,
        status=overall_status,
        issues=issues,
        summary={
            "total_issues": len(issues),
            "errors": len(errors),
            "warnings": len(warnings),
            "weeks_reviewed": len(workouts_by_week),
            "total_workouts": sum(len(ww) for ww in workouts_by_week.values()),
        },
    )


# ---------------------------------------------------------------------------
# Validation checks
# ---------------------------------------------------------------------------

def _validate_weekly_hours(
    workouts_by_week: dict[int, list[dict]],
    target_hours: float,
    tolerance: float,
    library: dict[str, dict],
) -> list[ValidationIssue]:
    """Check that each week's total hours are within tolerance of the target."""
    issues: list[ValidationIssue] = []
    lower_bound = target_hours * (1.0 - tolerance)
    upper_bound = target_hours * (1.0 + tolerance)

    for week_num in sorted(workouts_by_week.keys()):
        workouts = workouts_by_week[week_num]
        total_min = 0.0

        for wo in workouts:
            uid = wo["workout_uid"]
            if uid in library:
                duration_min = library[uid].get("duration_minutes")
                if duration_min:
                    total_min += duration_min

        total_hours = total_min / 60.0

        if total_hours < lower_bound:
            issues.append(ValidationIssue(
                level="warning",
                category="hours",
                message=f"Week {week_num} hours ({total_hours:.1f}h) below tolerance ({lower_bound:.1f}h)",
                details={"week": week_num, "target": target_hours, "actual": total_hours},
            ))
        elif total_hours > upper_bound:
            issues.append(ValidationIssue(
                level="warning",
                category="hours",
                message=f"Week {week_num} hours ({total_hours:.1f}h) above tolerance ({upper_bound:.1f}h)",
                details={"week": week_num, "target": target_hours, "actual": total_hours},
            ))

    return issues


def _validate_long_run_day(
    workouts_by_week: dict[int, list[dict]],
    preferred_day: str,
) -> list[ValidationIssue]:
    """Check that long runs are scheduled on or near the preferred day."""
    issues: list[ValidationIssue] = []

    for week_num in sorted(workouts_by_week.keys()):
        workouts = workouts_by_week[week_num]

        long_run_days = [
            wo["day_name"]
            for wo in workouts
            if "long" in wo["notes"].lower()
        ]

        if not long_run_days:
            continue

        preferred_normalized = preferred_day.strip().title()[:3]

        # Check if any long run is on the preferred day (accounting for +1 notation)
        long_on_preferred = any(
            day.split("+")[0] == preferred_normalized
            for day in long_run_days
        )

        if not long_on_preferred:
            issues.append(ValidationIssue(
                level="info",
                category="long_run_day",
                message=f"Week {week_num} long run on {long_run_days}, not on preferred {preferred_normalized}",
                details={"week": week_num, "actual_days": long_run_days, "preferred": preferred_day},
            ))

    return issues


def _validate_off_days(
    workouts_by_week: dict[int, list[dict]],
    unavailable_days: list[str],
) -> list[ValidationIssue]:
    """Check that no workouts are scheduled on unavailable days."""
    issues: list[ValidationIssue] = []

    if not unavailable_days:
        return issues

    unavailable_normalized = {d.strip().title()[:3] for d in unavailable_days}

    for week_num in sorted(workouts_by_week.keys()):
        workouts = workouts_by_week[week_num]

        for wo in workouts:
            day = wo["day_name"].split("+")[0]  # Strip +1 notation
            if day in unavailable_normalized:
                issues.append(ValidationIssue(
                    level="error",
                    category="off_day",
                    message=f"Week {week_num} has workout on unavailable day {day}",
                    details={"week": week_num, "day": day, "workout_uid": wo["workout_uid"]},
                ))

    return issues


def _validate_max_sessions(
    workouts_by_week: dict[int, list[dict]],
    max_sessions: int | None,
) -> list[ValidationIssue]:
    """Check that each week respects the max_sessions constraint."""
    issues: list[ValidationIssue] = []

    if max_sessions is None:
        return issues

    for week_num in sorted(workouts_by_week.keys()):
        workouts = workouts_by_week[week_num]
        session_count = len(workouts)

        if session_count > max_sessions:
            issues.append(ValidationIssue(
                level="error",
                category="max_sessions",
                message=f"Week {week_num} has {session_count} sessions, exceeds max of {max_sessions}",
                details={"week": week_num, "actual": session_count, "limit": max_sessions},
            ))

    return issues


def _detect_placeholders(workouts_by_week: dict[int, list[dict]]) -> list[ValidationIssue]:
    """Detect placeholder workouts (e.g., 'placeholder:foundation')."""
    issues: list[ValidationIssue] = []

    for week_num in sorted(workouts_by_week.keys()):
        workouts = workouts_by_week[week_num]

        for wo in workouts:
            uid = wo["workout_uid"]
            if uid.startswith("placeholder:"):
                issues.append(ValidationIssue(
                    level="warning",
                    category="placeholders",
                    message=f"Week {week_num} {wo['day_name']} uses placeholder {uid}",
                    details={"week": week_num, "day": wo["day_name"], "uid": uid},
                ))

    return issues


# ---------------------------------------------------------------------------
# Database queries
# ---------------------------------------------------------------------------

def _load_plan_instance(
    db: "PlanGeneratorDB",
    schema: str,
    plan_instance_id: int,
) -> tuple | None:
    """Load plan_instances row: (id, athlete_label, available_weeks, target_weekly_hours, max_long_run_minutes, constraints)."""
    rows = db.fetchall(
        f"""
        SELECT id, athlete_label, available_weeks, target_weekly_hours,
               max_long_run_minutes, constraints
        FROM {schema}.plan_instances
        WHERE id = %s
        """,
        (plan_instance_id,),
    )
    return rows[0] if rows else None


def _load_plan_workouts(
    db: "PlanGeneratorDB",
    schema: str,
    plan_instance_id: int,
) -> dict[int, list[dict]]:
    """
    Load all workouts for a plan, grouped by week.
    Returns: {week_number: [{"day_name": ..., "workout_uid": ..., "notes": ...}, ...]}
    """
    rows = db.fetchall(
        f"""
        SELECT week_number, day_name, workout_uid, notes
        FROM {schema}.plan_instance_workouts
        WHERE plan_instance_id = %s
        ORDER BY week_number, day_name
        """,
        (plan_instance_id,),
    )

    by_week: dict[int, list[dict]] = {}
    for row in rows:
        week_num = row[0]
        if week_num not in by_week:
            by_week[week_num] = []
        by_week[week_num].append({
            "day_name": row[1],
            "workout_uid": row[2],
            "notes": row[3],
        })

    return by_week


def _load_workout_library(
    db: "PlanGeneratorDB",
    schema: str,
) -> dict[str, dict]:
    """
    Load all workouts from the library.
    Returns: {workout_uid: {"name": ..., "duration_minutes": ..., ...}}
    """
    rows = db.fetchall(
        f"""
        SELECT workout_uid, workout_name, workout_type, duration_minutes, intensity, purpose
        FROM {schema}.workout_library
        """,
    )
    return {
        r[0]: {
            "name": r[1],
            "type": r[2],
            "duration_minutes": float(r[3]) if r[3] else None,
            "intensity": r[4],
            "purpose": r[5],
        }
        for r in rows
    }
