from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db import PlanGeneratorDB


@dataclass
class WeeklyAnalysis:
    week_number: int
    phase_name: str
    num_workouts: int
    total_minutes: float | None
    workout_types: set[str]
    has_long_run: bool
    has_recovery: bool


def analyze_source_plan_csv(
    db: PlanGeneratorDB,
    schema: str,
    plan_name: str,
    csv_lines: list[str],
) -> dict:
    """
    Analyze a source plan from CSV-like format.

    Expected CSV format (tab or comma-separated):
        Week | Day | WorkoutIdentifier | WorkoutName
        1    | Mon | RCV-1            | Critical Velocity
        1    | Wed | RF-2             | Foundation Easy
        1    | Sat | LR-1             | Long Run
    
    Returns structure with weekly patterns and learned rules.
    """
    try:
        rows = [line.strip() for line in csv_lines if line.strip() and not line.startswith("#")]
        if not rows:
            return {"status": "error", "reason": "No data rows found"}

        header = rows[0]
        is_tab_sep = "\t" in header
        sep = "\t" if is_tab_sep else ","
        columns = [c.strip() for c in header.split(sep)]

        if len(columns) < 3:
            return {"status": "error", "reason": f"Expected at least 3 columns, got {len(columns)}"}

        week_col = next((i for i, c in enumerate(columns) if c.lower() in ("week", "wk", "week_number")), 0)
        day_col = next((i for i, c in enumerate(columns) if c.lower() in ("day", "dow", "day_of_week")), 1)
        workout_col = next((i for i, c in enumerate(columns) if c.lower() in ("workout", "workout_id", "uid")), 2)

        parsed_weeks: dict[int, list[dict]] = {}
        for row in rows[1:]:
            parts = [p.strip() for p in row.split(sep)]
            if len(parts) <= max(week_col, day_col, workout_col):
                continue

            try:
                week_num = int(parts[week_col])
            except (ValueError, IndexError):
                continue

            workout_id = parts[workout_col] if workout_col < len(parts) else ""
            if not workout_id:
                continue

            parsed_weeks.setdefault(week_num, []).append(
                {
                    "day": parts[day_col] if day_col < len(parts) else "",
                    "workout_id": workout_id,
                    "workout_name": parts[workout_col + 1] if workout_col + 1 < len(parts) else "",
                }
            )

        if not parsed_weeks:
            return {"status": "error", "reason": "No valid week/workout rows parsed"}

        return _store_weekly_analysis(db, schema, plan_name, parsed_weeks)
    except Exception as e:
        return {"status": "error", "reason": str(e)}


def analyze_source_plan_json(
    db: PlanGeneratorDB,
    schema: str,
    plan_name: str,
    json_text: str,
) -> dict:
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        return {"status": "error", "reason": f"Invalid JSON: {exc}"}

    events = payload if isinstance(payload, list) else payload.get("events") or payload.get("workouts") or []
    if not isinstance(events, list) or not events:
        return {"status": "error", "reason": "No workout events found in JSON"}

    parsed_weeks: dict[int, list[dict]] = {}
    for event in events:
        if not isinstance(event, dict):
            continue

        week_number = _infer_week_number(event, events)
        if week_number is None:
            continue

        parsed_weeks.setdefault(week_number, []).append(
            {
                "day": event.get("start_date_local", "")[:10],
                "workout_id": event.get("plan_workout_id") or event.get("uid") or event.get("name") or "",
                "workout_name": event.get("name") or "",
                "duration_seconds": event.get("workout_doc", {}).get("duration") if isinstance(event.get("workout_doc"), dict) else None,
                "training_load": event.get("icu_training_load"),
            }
        )

    if not parsed_weeks:
        return {"status": "error", "reason": "Could not infer any weekly groupings"}

    return _store_weekly_analysis(db, schema, plan_name, parsed_weeks)


def _store_weekly_analysis(
    db: "PlanGeneratorDB",
    schema: str,
    plan_name: str,
    parsed_weeks: dict[int, list[dict]],
) -> dict:
    # First pass: collect weekly volumes so we can detect recovery weeks by dip
    week_volumes: dict[int, float] = {}
    week_raw: list[tuple] = []

    for week_num in sorted(parsed_weeks.keys()):
        week_rows = parsed_weeks[week_num]
        workout_names = [row.get("workout_name", "") for row in week_rows]
        workout_types = Counter(_infer_workout_type_from_name(name) for name in workout_names if name)
        total_minutes = sum(_duration_minutes_from_row(row) for row in week_rows)
        has_long_run = any("long" in name.lower() or "endurance" in name.lower() for name in workout_names)
        week_volumes[week_num] = total_minutes
        week_raw.append((week_num, week_rows, workout_names, workout_types, total_minutes, has_long_run))

    # Detect recovery weeks by volume dip (<80% of local 5-week window max)
    sorted_wk = sorted(week_volumes.keys())
    vols = [week_volumes[w] for w in sorted_wk]
    is_recovery_week: dict[int, bool] = {}
    for i, wk in enumerate(sorted_wk):
        window = vols[max(0, i - 2): i + 3]
        window_max = max(window) if window else vols[i]
        is_recovery_week[wk] = vols[i] < window_max * 0.80

    weekly_analyses = []
    for week_num, week_rows, workout_names, workout_types, total_minutes, has_long_run in week_raw:
        is_rec = is_recovery_week.get(week_num, False)
        # Exclude the "Recovery" run type from phase inference — it's a workout
        # type that exists in all weeks of L2 and is not a phase signal.
        phase_types = {t for t in workout_types.keys() if t != "Recovery"}
        weekly_analyses.append(
            WeeklyAnalysis(
                week_number=week_num,
                phase_name=_infer_phase(phase_types, is_recovery=is_rec),
                num_workouts=len(week_rows),
                total_minutes=total_minutes if total_minutes > 0 else None,
                workout_types=set(workout_types.keys()),
                has_long_run=has_long_run,
                has_recovery=is_rec,
            )
        )

    blueprint_sql = f"""
    INSERT INTO {schema}.plan_blueprints (blueprint_name, total_weeks, notes)
    VALUES (%s, %s, %s)
    RETURNING id;
    """
    result = db.fetchall(blueprint_sql, (plan_name, len(parsed_weeks), "Analyzed from source plan"))
    plan_id = result[0][0] if result else None

    if plan_id:
        for wa in weekly_analyses:
            template_sql = f"""
            INSERT INTO {schema}.weekly_templates
            (blueprint_id, week_number, phase_name, target_hours, key_focus, is_recovery)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (blueprint_id, week_number) DO UPDATE SET
                phase_name = EXCLUDED.phase_name,
                target_hours = EXCLUDED.target_hours,
                key_focus = EXCLUDED.key_focus,
                is_recovery = EXCLUDED.is_recovery;
            """
            hours = (wa.total_minutes or 0) / 60.0 if wa.total_minutes else None
            db.execute(
                template_sql,
                (
                    plan_id,
                    wa.week_number,
                    wa.phase_name,
                    hours,
                    " + ".join(sorted(wa.workout_types)),
                    wa.has_recovery,
                ),
            )

    return {
        "status": "ok",
        "plan_id": plan_id,
        "weeks_analyzed": len(weekly_analyses),
        "total_workouts": sum(len(rows) for rows in parsed_weeks.values()),
        "summary": [
            {
                "week": wa.week_number,
                "phase": wa.phase_name,
                "workouts": wa.num_workouts,
                "hours": round((wa.total_minutes or 0) / 60, 1),
                "types": sorted(wa.workout_types),
                "long_run": wa.has_long_run,
                "recovery": wa.has_recovery,
            }
            for wa in weekly_analyses
        ],
    }


def _infer_week_number(event: dict, all_events: list[dict]) -> int | None:
    start_text = str(event.get("start_date_local") or "")
    if start_text:
        try:
            start_date = datetime.fromisoformat(start_text.replace("Z", "+00:00"))
            first_dates = []
            for other in all_events:
                other_text = str(other.get("start_date_local") or "")
                if not other_text:
                    continue
                try:
                    first_dates.append(datetime.fromisoformat(other_text.replace("Z", "+00:00")))
                except ValueError:
                    continue
            if first_dates:
                first_date = min(first_dates)
                return ((start_date.date() - first_date.date()).days // 7) + 1
        except ValueError:
            pass
    return None


def _duration_minutes_from_row(row: dict) -> float:
    if row.get("duration_seconds"):
        return float(row["duration_seconds"]) / 60.0
    training_load = row.get("training_load")
    if isinstance(training_load, (int, float)):
        return float(training_load)
    return 0.0


def _infer_workout_type_from_name(name: str) -> str:
    lowered = name.lower()
    if "foundation" in lowered:
        return "Foundation"
    if "endurance" in lowered or "long" in lowered:
        return "Long Run"
    if "recovery" in lowered:
        return "Recovery"
    if "tempo" in lowered or "threshold" in lowered or "cruise" in lowered:
        return "Threshold"
    if "hill" in lowered:
        return "Hills"
    if "interval" in lowered or "fartlek" in lowered or "cv" in lowered:
        return "Intervals"
    if "steady state" in lowered:
        return "Steady State"
    return "Mixed"


def _infer_phase(workout_types: set[str], is_recovery: bool = False) -> str:
    """Infer a phase name from the collection of workout types in a week."""
    if is_recovery:
        return "Recovery"
    type_str = " ".join(sorted(workout_types)).lower()
    if "long run" in type_str:
        if "cv" in type_str or "threshold" in type_str or "steady state" in type_str:
            return "Peak"
        if "tempo" in type_str or "progression" in type_str:
            return "Endurance + Quality"
        return "Endurance Build"
    if "cv" in type_str or "intervals" in type_str:
        if "tempo" in type_str or "threshold" in type_str:
            return "Quality + Threshold"
        return "VO2max / Speed"
    if "tempo" in type_str or "steady state" in type_str:
        return "Threshold"
    if "hills" in type_str:
        return "Strength / Hills"
    if "foundation" in type_str:
        return "Aerobic Base"
    return "Mixed"
