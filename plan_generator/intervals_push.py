"""Shared logic for pushing training plans to Intervals.icu.

Used by both the CLI (import-plan-to-intervals) and the agent (plan_tools.py)
to ensure identical event construction, workout matching, and weekly note
resolution regardless of the entry point.
"""
from __future__ import annotations

import csv
import re
from datetime import date, timedelta
from pathlib import Path

from .db import PlanGeneratorDB


# ---------------------------------------------------------------------------
# Workout code extraction and normalization
# ---------------------------------------------------------------------------

def extract_workout_code(name: str | None) -> str | None:
    """Extract a strict workout code like RF5, RRE2, RMI4 from a name."""
    text = (name or "").upper()
    matches = re.findall(r"\b([A-Z]{2,4}\d{1,3})\b", text)
    for code in matches:
        if code.startswith("WK"):
            continue
        return code
    if matches:
        return matches[0]
    return None


def extract_workout_code_loose(text: str | None) -> str | None:
    """Extract codes like RF24, RCV1, RRe12 from noisy names/filenames."""
    value = (text or "").upper()
    match = re.search(r"([A-Z]{2,4})\s*[-_ ]?\s*0*(\d{1,3})", value)
    if not match:
        return None
    prefix, number = match.groups()
    return f"{prefix}{int(number)}"


def normalize_workout_code(code: str | None) -> str | None:
    """Normalize a workout code to canonical form (e.g. RF05 -> RF5)."""
    if not code:
        return None
    match = re.fullmatch(r"([A-Z]{2,4})(\d{1,3})", code.upper())
    if not match:
        return code.upper()
    prefix, num = match.groups()
    return f"{prefix}{int(num)}"


# ---------------------------------------------------------------------------
# Intervals.icu library lookup
# ---------------------------------------------------------------------------

def build_intervals_lookup(
    remote_workouts: list[dict],
    folder_id: int | None = None,
) -> dict[str, dict[str, dict]]:
    """Index Intervals.icu workouts by normalized code and by exact name.

    Args:
        remote_workouts: List of workout dicts from IntervalsClient.get_workouts().
        folder_id: Optional folder to filter to before indexing.

    Returns dict with keys "by_code" and "by_name", each mapping
    upper-cased keys to the workout dict.
    """
    if folder_id is not None:
        remote_workouts = [w for w in remote_workouts if w.get("folder_id") == folder_id]

    by_code: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    for workout in remote_workouts:
        remote_name = str(workout.get("name") or "").strip()
        if not remote_name:
            continue
        by_name.setdefault(remote_name.upper(), workout)
        code = normalize_workout_code(
            extract_workout_code_loose(remote_name) or extract_workout_code(remote_name)
        )
        if code:
            by_code.setdefault(code.upper(), workout)
    return {"by_code": by_code, "by_name": by_name}


def match_workout(
    workout_name: str | None,
    lookup: dict[str, dict[str, dict]],
) -> dict | None:
    """Match a plan workout to an Intervals.icu library workout.

    Tries code-based matching first, then exact name match.
    Returns the matched remote workout dict, or None.
    """
    code = normalize_workout_code(
        extract_workout_code_loose(workout_name) or extract_workout_code(workout_name)
    )
    if code:
        remote = lookup["by_code"].get(code.upper())
        if remote:
            return remote
    if workout_name:
        remote = lookup["by_name"].get(workout_name.upper())
        if remote:
            return remote
    return None


# ---------------------------------------------------------------------------
# Workout doc / description normalization
# ---------------------------------------------------------------------------

_REPEAT_TEXT_RE = re.compile(r".*?(\d+)\s*x\b.*", re.IGNORECASE | re.DOTALL)
_DESC_REPEAT_LINE_RE = re.compile(
    r"^([ \t]*)(?:.*?\b)?(\d+)\s*(?:repetitions?|repetittions?)?\s*(\d+)?x\s*$",
    re.IGNORECASE,
)


def _normalize_repeat_step_text(step: dict) -> dict:
    """Normalize the text field of a repeat step to just 'Nx'.

    Intervals.icu requires the repeat header to be exactly 'Nx' (e.g. '3x')
    without leading whitespace or extra words for proper rendering.
    """
    reps = step.get("reps")
    if reps is None:
        return step
    step = dict(step)  # shallow copy
    step["text"] = f"{reps}x"
    if "steps" in step:
        step["steps"] = [_normalize_repeat_step_text(s) if "reps" in s else s for s in step["steps"]]
    return step


def normalize_workout_doc(doc: dict | None) -> dict | None:
    """Normalize a workout_doc, fixing repeat step text fields."""
    if not doc or not isinstance(doc, dict):
        return doc
    steps = doc.get("steps")
    if not steps:
        return doc
    new_steps = []
    for step in steps:
        if isinstance(step, dict) and "reps" in step:
            new_steps.append(_normalize_repeat_step_text(step))
        else:
            new_steps.append(step)
    doc = dict(doc)
    doc["steps"] = new_steps
    return doc


def normalize_description_repeats(description: str) -> str:
    """Fix repeat markers in Intervals.icu workout description text.

    Ensures lines like ' 3x ', '10 repetitions 10x', '8 Repetittions 8x'
    become just '3x', '10x', '8x' — which Intervals.icu requires for
    correct repeat-block parsing.
    """
    if not description:
        return description
    lines = description.split("\n")
    result = []
    for line in lines:
        # Match lines that contain a repeat marker pattern
        m = re.match(
            r"^[ \t]*(?:.*?\b)?(\d+)\s*(?:repetitions?|repetittions?)?\s*(?:\d+\s*)?x\s*$",
            line,
            re.IGNORECASE,
        )
        if m:
            result.append(f"{m.group(1)}x")
        else:
            # Also catch simple " 3x " with leading/trailing whitespace
            m2 = re.match(r"^[ \t]+(\d+x)\s*$", line, re.IGNORECASE)
            if m2:
                result.append(m2.group(1))
            else:
                result.append(line)
    return "\n".join(result)


# ---------------------------------------------------------------------------
# Event construction
# ---------------------------------------------------------------------------

_DAY_OFFSETS = {"Mon": 0, "Tue": 1, "Wed": 2, "Thu": 3, "Fri": 4, "Sat": 5, "Sun": 6}


def build_workout_event(
    *,
    event_date: date,
    workout_uid: str,
    workout_name: str | None,
    workout_type: str | None,
    duration_minutes: float | None,
    notes: str | None,
    remote: dict | None,
    instance_id: int,
    week_num: int,
    day_name: str,
) -> dict:
    """Build a single Intervals.icu WORKOUT event dict.

    If a matching remote (library) workout is provided, its fields take
    priority — including workout_doc for structured steps.
    """
    raw_description = (remote.get("description") if remote else None) or notes or ""
    event = {
        "start_date_local": f"{event_date.isoformat()}T00:00:00",
        "category": "WORKOUT",
        "type": (remote.get("type") if remote else None) or "Run",
        "name": (remote.get("name") if remote else None) or workout_name or f"{workout_type} workout",
        "description": normalize_description_repeats(raw_description),
        "moving_time": (remote.get("moving_time") if remote else None) or int((duration_minutes or 60) * 60),
        "external_id": f"plan_{instance_id}_w{week_num}_{day_name}_{workout_uid}",
    }
    if remote and remote.get("workout_doc"):
        event["workout_doc"] = normalize_workout_doc(remote["workout_doc"])
    return event


def compute_event_date(
    plan_start: date,
    week_num: int,
    day_name: str,
) -> date:
    """Compute the calendar date for a workout given plan start, week, and day."""
    day_offset = _DAY_OFFSETS.get(day_name, 0)
    return plan_start + timedelta(weeks=week_num - 1, days=day_offset)


# ---------------------------------------------------------------------------
# Weekly notes resolution
# ---------------------------------------------------------------------------

def load_weekly_notes_csv(path: Path) -> dict[int, dict[str, str]]:
    """Load per-week goal/phase notes from CSV.

    Expected columns: week_number, phase_name, note.
    Returns {week_number: {"phase_name": ..., "note": ...}}.
    """
    notes: dict[int, dict[str, str]] = {}
    if not path.exists():
        return notes
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            week_number = int(row["week_number"])
            notes[week_number] = {
                "phase_name": (row.get("phase_name") or "").strip(),
                "note": (row.get("note") or "").strip(),
            }
    return notes


def resolve_weekly_notes(
    weekly_notes: dict[int, dict[str, str]],
    instance_source_weeks: dict[int, int],
    plan_week_numbers: list[int],
) -> dict[int, dict[str, str]]:
    """Resolve weekly notes for a plan instance using source_week_number mapping.

    Maps each generated week to its source blueprint week to look up the
    correct note from weekly_notes.csv. Falls back to direct week_number
    lookup when no source week mapping exists.
    """
    if not instance_source_weeks:
        return {w: weekly_notes[w] for w in plan_week_numbers if w in weekly_notes}

    resolved: dict[int, dict[str, str]] = {}
    for week_number in plan_week_numbers:
        source_week = instance_source_weeks.get(week_number)
        if source_week is None:
            continue
        info = weekly_notes.get(source_week)
        if info is None:
            continue
        resolved[week_number] = info
    return resolved


def load_instance_source_weeks(
    db: PlanGeneratorDB,
    schema: str,
    instance_id: int,
) -> dict[int, int]:
    """Load generated_week_number -> source_blueprint_week_number mapping."""
    rows = db.fetchall(
        f"""
        SELECT week_number, source_week_number
        FROM {schema}.plan_instance_weeks
        WHERE plan_instance_id = %s
        ORDER BY week_number
        """,
        (instance_id,),
    )
    return {int(r[0]): int(r[1]) for r in rows if r[1] is not None}


def build_note_event(
    *,
    week_num: int,
    plan_start: date,
    phase_name: str,
    note_text: str,
    instance_id: int,
) -> dict:
    """Build a single Intervals.icu NOTE event dict for a week."""
    monday = plan_start + timedelta(weeks=week_num - 1)
    title = f"Week {week_num} - {phase_name}" if phase_name else f"Week {week_num}"
    return {
        "start_date_local": f"{monday.isoformat()}T00:00:00",
        "category": "NOTE",
        "name": title,
        "description": note_text,
        "for_week": True,
        "external_id": f"plan_{instance_id}_note_w{week_num}",
    }


# ---------------------------------------------------------------------------
# High-level push orchestrator
# ---------------------------------------------------------------------------

def build_plan_events(
    *,
    db: PlanGeneratorDB,
    schema: str,
    instance_id: int,
    plan_start: date,
    lookup: dict[str, dict[str, dict]],
    weekly_notes_csv_path: Path,
) -> dict:
    """Build all Intervals.icu events (workouts + notes) for a plan instance.

    Args:
        db: Database connection.
        schema: DB schema name.
        instance_id: Plan instance ID.
        plan_start: Monday of week 1.
        lookup: Result of build_intervals_lookup().
        weekly_notes_csv_path: Path to weekly_notes.csv.

    Returns dict with keys: events, note_events, matched_count.
    """
    # Get workouts for this plan
    workouts = db.fetchall(
        f"""
        SELECT w.week_number, w.day_name, w.workout_uid, w.notes,
               l.workout_name, l.workout_type, l.duration_minutes
        FROM {schema}.plan_instance_workouts w
        LEFT JOIN {schema}.workout_library l ON l.workout_uid = w.workout_uid
        WHERE w.plan_instance_id = %s
        ORDER BY w.week_number, w.day_name
        """,
        (instance_id,),
    )

    if not workouts:
        return {"events": [], "note_events": [], "matched_count": 0, "error": "no workouts found"}

    # Build workout events
    matched = 0
    events = []
    for wo in workouts:
        week_num, day_name, workout_uid, notes, name, wtype, duration = wo
        event_date = compute_event_date(plan_start, week_num, day_name)
        remote = match_workout(name, lookup)

        event = build_workout_event(
            event_date=event_date,
            workout_uid=workout_uid,
            workout_name=name,
            workout_type=wtype,
            duration_minutes=float(duration) if duration is not None else None,
            notes=notes,
            remote=remote,
            instance_id=instance_id,
            week_num=week_num,
            day_name=day_name,
        )
        if remote:
            matched += 1
        events.append(event)

    # Build weekly note events
    weekly_notes = load_weekly_notes_csv(weekly_notes_csv_path)
    instance_source_weeks = load_instance_source_weeks(db, schema, instance_id)
    plan_week_numbers = sorted({int(wo[0]) for wo in workouts})
    resolved_notes = resolve_weekly_notes(weekly_notes, instance_source_weeks, plan_week_numbers)

    note_events = []
    for wk_num in sorted(resolved_notes):
        info = resolved_notes[wk_num]
        note_events.append(build_note_event(
            week_num=wk_num,
            plan_start=plan_start,
            phase_name=info["phase_name"],
            note_text=info["note"],
            instance_id=instance_id,
        ))

    return {
        "events": events,
        "note_events": note_events,
        "matched_count": matched,
    }
