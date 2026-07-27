from __future__ import annotations

import argparse
import csv
import io
import json
import re
import zipfile
from datetime import UTC, date, datetime, timedelta
from collections import Counter
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from .config import get_db_uri, get_plan_schema
from .db import PlanGeneratorDB
from .plan_analyzer import analyze_source_plan_csv, analyze_source_plan_json
from .plan_engine import generate_plan
from .schema import ensure_schema
from .fit_repair import collect_fit_files, repair_fit_hr_targets_for_file, add_descriptions_to_fit_file
from .workout_library import fetch_workout_library_rows, import_workouts_from_zip, summarize_workout_library


def _load_plan_instance_rows(db: PlanGeneratorDB, schema: str, instance_id: int | None) -> tuple[tuple, list[tuple]]:
    if instance_id is None:
        instance_rows = db.fetchall(
            f"""
            SELECT id, athlete_label, race_distance_km,
                   available_weeks, target_weekly_hours, created_at
            FROM {schema}.plan_instances
            ORDER BY id DESC
            LIMIT 1
            """
        )
    else:
        instance_rows = db.fetchall(
            f"""
            SELECT id, athlete_label, race_distance_km,
                   available_weeks, target_weekly_hours, created_at
            FROM {schema}.plan_instances
            WHERE id = %s
            LIMIT 1
            """,
            (instance_id,),
        )

    if not instance_rows:
        wanted = f"id={instance_id}" if instance_id is not None else "latest"
        raise ValueError(f"no plan instance found for {wanted}")

    inst = instance_rows[0]
    workout_rows = db.fetchall(
        f"""
        SELECT w.week_number, w.day_name, w.workout_uid, w.notes,
               l.workout_name, l.workout_type, l.duration_minutes, l.intensity
        FROM {schema}.plan_instance_workouts w
        LEFT JOIN {schema}.workout_library l ON l.workout_uid = w.workout_uid
        WHERE w.plan_instance_id = %s
        ORDER BY w.week_number, w.day_name
        """,
        (inst[0],),
    )
    return inst, workout_rows


def _cmd_init_db(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        ensure_schema(db, args.schema)
        print(f"OK: schema initialized: {args.schema}")
    finally:
        db.close()


def _cmd_reset_db(args: argparse.Namespace) -> None:
    if not args.yes:
        print("REFUSED: pass --yes to confirm dropping and recreating the schema")
        return

    db = PlanGeneratorDB(get_db_uri())
    try:
        db.execute(f"DROP SCHEMA IF EXISTS {args.schema} CASCADE")
        ensure_schema(db, args.schema)
        print(f"OK: schema reset and initialized: {args.schema}")
    finally:
        db.close()


def _cmd_import_workouts(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        ensure_schema(db, args.schema)
        totals = {"parsed": 0, "upserted": 0}

        for zip_input in args.zip:
            zip_path = Path(zip_input).expanduser().resolve()
            if not zip_path.exists():
                print(f"WARN: ZIP not found, skipping: {zip_path}")
                continue
            result = import_workouts_from_zip(db, args.schema, zip_path)
            totals["parsed"] += result["parsed"]
            totals["upserted"] += result["upserted"]
            print(f"IMPORTED: {result['zip']} parsed={result['parsed']} upserted={result['upserted']}")

        print(f"DONE: parsed={totals['parsed']} upserted={totals['upserted']}")
    finally:
        db.close()


def _cmd_summary(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        rows = summarize_workout_library(db, args.schema)
    finally:
        db.close()

    if not rows:
        print("No workouts found in library.")
        return

    print("Workout Type | Count | Avg Duration (min)")
    print("-" * 42)
    for workout_type, count, avg_minutes in rows:
        print(f"{workout_type} | {count} | {avg_minutes}")


def _cmd_export_csv(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        rows = fetch_workout_library_rows(db, args.schema)
    finally:
        db.close()

    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    headers = [
        "workout_uid",
        "workout_name",
        "workout_type",
        "duration_minutes",
        "tss",
        "intensity",
        "purpose",
        "hr_zones",
        "source_zip",
        "source_file",
    ]

    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)

    print(f"EXPORTED: rows={len(rows)} file={output_path}")


def _unknown_prefix(name: str) -> str:
    core_name = name.split("::", 1)[1] if "::" in name else name
    match = re.search(r"([A-Za-z]{2,4})\s*[-_]?\s*(\d{1,3})", core_name)
    if not match:
        match = re.search(r"\b([A-Za-z]{2,4})\d{1,3}\b", core_name)
    if match:
        return match.group(1).upper()
    return "NO_CODE"


def _cmd_quality_report(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        totals = db.fetchall(
            f"""
            SELECT
                COUNT(*) AS total_workouts,
                COUNT(*) FILTER (WHERE COALESCE(workout_type, 'Unknown') = 'Unknown') AS unknown_workouts,
                COUNT(*) FILTER (WHERE duration_minutes IS NULL) AS missing_duration,
                COUNT(*) FILTER (WHERE tss IS NULL) AS missing_tss,
                COUNT(*) FILTER (WHERE metadata->>'parser_mode' = 'filename_only') AS filename_only_rows
            FROM {args.schema}.workout_library
            """
        )[0]

        unknown_rows = db.fetchall(
            f"""
            SELECT workout_uid, workout_name, source_file
            FROM {args.schema}.workout_library
            WHERE COALESCE(workout_type, 'Unknown') = 'Unknown'
            ORDER BY workout_name, workout_uid
            """
        )
    finally:
        db.close()

    total_workouts, unknown_workouts, missing_duration, missing_tss, filename_only_rows = totals
    known_workouts = total_workouts - unknown_workouts

    prefix_counts = Counter(_unknown_prefix(name) for _, name, _ in unknown_rows)

    print(f"Total workouts: {total_workouts}")
    print(f"Known workouts: {known_workouts}")
    print(f"Unknown workouts: {unknown_workouts}")
    print(f"Missing duration: {missing_duration}")
    print(f"Missing TSS: {missing_tss}")
    print(f"Filename-only FIT rows: {filename_only_rows}")

    if unknown_rows:
        print("Top unknown prefixes:")
        for prefix, count in prefix_counts.most_common(args.limit):
            print(f"  {prefix}: {count}")

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["workout_uid", "workout_name", "source_file", "unknown_prefix"])
            for workout_uid, workout_name, source_file in unknown_rows:
                writer.writerow([workout_uid, workout_name, source_file, _unknown_prefix(workout_name)])
        print(f"EXPORTED: unknown_rows={len(unknown_rows)} file={output_path}")


def _cmd_export_plan_json(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        inst, workout_rows = _load_plan_instance_rows(db, args.schema, args.instance_id)
    except ValueError as exc:
        print(f"EXPORT FAILED: {exc}")
    finally:
        db.close()

    if 'inst' not in locals():
        return

    workouts = [
        {
            "week_number": r[0],
            "day_name": r[1],
            "workout_uid": r[2],
            "notes": r[3],
            "workout_name": r[4],
            "workout_type": r[5],
            "duration_minutes": float(r[6]) if r[6] is not None else None,
            "intensity": r[7],
        }
        for r in workout_rows
    ]

    payload = {
        "plan_instance_id": inst[0],
        "athlete_label": inst[1],
        "race_distance_km": float(inst[2]) if inst[2] is not None else None,
        "available_weeks": inst[3],
        "target_weekly_hours": float(inst[4]) if inst[4] is not None else None,
        "created_at": str(inst[5]),
        "workouts": workouts,
    }

    if args.grouped:
        weeks: dict[int, list[dict]] = {}
        for workout in workouts:
            weeks.setdefault(workout["week_number"], []).append(workout)
        payload["weeks"] = [
            {"week_number": week_number, "workouts": items}
            for week_number, items in sorted(weeks.items())
        ]

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    else:
        output_path = Path(f"exports/plan_instance_{inst[0]}.json").resolve()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)

    print(f"EXPORTED: instance_id={inst[0]} workouts={len(workout_rows)} file={output_path}")


def _cmd_export_plan_csv(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        inst, workout_rows = _load_plan_instance_rows(db, args.schema, args.instance_id)
    except ValueError as exc:
        print(f"EXPORT FAILED: {exc}")
        return
    finally:
        db.close()

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    else:
        output_path = Path(f"exports/plan_instance_{inst[0]}.csv").resolve()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "plan_instance_id",
            "athlete_label",
            "week_number",
            "day_name",
            "workout_uid",
            "workout_name",
            "workout_type",
            "duration_minutes",
            "intensity",
            "notes",
        ])
        for row in workout_rows:
            writer.writerow([
                inst[0],
                inst[1],
                row[0],
                row[1],
                row[2],
                row[4],
                row[5],
                float(row[6]) if row[6] is not None else None,
                row[7],
                row[3],
            ])

    print(f"EXPORTED: instance_id={inst[0]} workouts={len(workout_rows)} file={output_path}")


_DAY_TO_INDEX = {
    "Mon": 0,
    "Tue": 1,
    "Wed": 2,
    "Thu": 3,
    "Fri": 4,
    "Sat": 5,
    "Sun": 6,
}


def _extract_workout_code(name: str | None) -> str | None:
    text = (name or "").upper()
    matches = re.findall(r"\b([A-Z]{2,4}\d{1,3})\b", text)
    for code in matches:
        if code.startswith("WK"):
            continue
        return code
    if matches:
        return matches[0]
    return None


def _normalize_workout_code(code: str | None) -> str | None:
    if not code:
        return None
    match = re.fullmatch(r"([A-Z]{2,4})(\d{1,3})", code.upper())
    if not match:
        return code.upper()
    prefix, num = match.groups()
    return f"{prefix}{int(num)}"


def _compact_prescription(raw_text: str | None, *, max_chars: int = 1800) -> str | None:
    if not raw_text:
        return None
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.strip() for ln in normalized.split("\n") if ln.strip()]
    if not lines:
        return None
    compact = "\n".join(lines)
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 3].rstrip() + "..."


def _load_workout_details_for_ics(db: PlanGeneratorDB, schema: str) -> tuple[dict[str, dict], dict[str, dict]]:
    rows = db.fetchall(
        f"""
        SELECT
            workout_uid,
            workout_name,
            source_zip,
            source_file,
            purpose,
            hr_zones,
            tss,
            raw_text
        FROM {schema}.workout_library
        """
    )

    by_uid: dict[str, dict] = {}
    by_code: dict[str, dict] = {}
    for workout_uid, workout_name, source_zip, source_file, purpose, hr_zones, tss, raw_text in rows:
        item = {
            "workout_name": workout_name,
            "source_zip": source_zip,
            "source_file": source_file,
            "purpose": purpose,
            "hr_zones": hr_zones,
            "tss": tss,
            "raw_text": raw_text,
        }
        by_uid[workout_uid] = item

        code = _normalize_workout_code(_extract_workout_code(workout_name))
        if code and raw_text and code not in by_code:
            by_code[code] = item

    return by_uid, by_code


def _load_text_prescriptions_from_zip(zip_path: Path | None) -> dict[str, str]:
    if not zip_path:
        return {}

    resolved = zip_path.expanduser().resolve()
    if not resolved.exists():
        return {}

    lookup: dict[str, str] = {}
    try:
        with zipfile.ZipFile(resolved, "r") as zf:
            for name in zf.namelist():
                lower_name = name.lower()
                if lower_name.endswith("/") or not lower_name.endswith(".txt"):
                    continue

                raw = zf.read(name)
                text = raw.decode("utf-8", errors="ignore").replace("\r\n", "\n").strip()
                if not text:
                    continue

                base = Path(name).stem.upper()
                codes = re.findall(r"([A-Z]{2,4}\d{1,3})", base)
                for code in codes:
                    normalized = _normalize_workout_code(code)
                    if normalized and normalized not in lookup:
                        lookup[normalized] = text
    except Exception:
        return {}

    return lookup


def _load_workout_details_from_csv(csv_path: Path | None) -> dict[str, dict]:
    if not csv_path:
        return {}

    resolved = csv_path.expanduser().resolve()
    if not resolved.exists():
        return {}

    by_uid: dict[str, dict] = {}
    try:
        with resolved.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                uid = (row.get("workout_uid") or "").strip()
                if not uid:
                    continue
                by_uid[uid] = {
                    "workout_name": (row.get("workout_name") or "").strip() or None,
                    "source_zip": (row.get("source_zip") or "").strip() or None,
                    "source_file": (row.get("source_file") or "").strip() or None,
                    "purpose": (row.get("purpose") or "").strip() or None,
                    "hr_zones": (row.get("hr_zones") or "").strip() or None,
                    "tss": (row.get("tss") or "").strip() or None,
                }
    except Exception:
        return {}

    return by_uid


def _escape_ics_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _parse_day_name(day_name: str) -> tuple[str, int]:
    match = re.fullmatch(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:\+(\d+))?", (day_name or "").strip())
    if not match:
        raise ValueError(f"invalid day_name '{day_name}'")
    base_day = match.group(1)
    extra_days = int(match.group(2) or "0")
    return base_day, extra_days


def _compute_week_start_offsets(workout_rows: list[tuple]) -> dict[int, int]:
    """Compute the day offset (from the plan's start_date) at which each week begins.

    A week normally spans 7 calendar days, but some weeks include an extra
    "overflow" day (e.g. a post-long-run recovery session encoded as day_name
    "Sun+1", the 8th day of that week). If every week were assumed to be a
    fixed 7-day block, that extra day would land on the exact same calendar
    date as the following week's first day. To avoid that collision, any week
    using an extra day pushes the start of every subsequent week forward by
    the corresponding number of days.
    """
    week_extra_days: dict[int, int] = {}
    for week_number, day_name, *_rest in workout_rows:
        _, extra_days = _parse_day_name(day_name)
        week_num = int(week_number)
        week_extra_days[week_num] = max(extra_days, week_extra_days.get(week_num, 0))

    week_start_offsets: dict[int, int] = {}
    cumulative_offset = 0
    for week_num in sorted(week_extra_days):
        week_start_offsets[week_num] = cumulative_offset
        cumulative_offset += 7 + week_extra_days[week_num]
    return week_start_offsets


def _event_date_for_row(
    start_date: date,
    week_start_offsets: dict[int, int],
    week_number: int,
    day_name: str,
) -> date:
    base_day, extra_days = _parse_day_name(day_name)
    day_offset = week_start_offsets[int(week_number)] + _DAY_TO_INDEX[base_day] + extra_days
    return start_date + timedelta(days=day_offset)


def _resolve_start_date(raw_start_date: str | None, created_at_value: object) -> date:
    if raw_start_date:
        return date.fromisoformat(raw_start_date)

    created_raw = str(created_at_value)
    created_date = datetime.fromisoformat(created_raw).date()
    return created_date - timedelta(days=created_date.weekday())


def _normalize_name_key(value: str | None) -> str:
    text = (value or "").strip().lower()
    text = re.sub(r"\s+", " ", text)
    return text


def _load_intervals_mapping_csv(mapping_csv_path: Path) -> tuple[dict[str, dict], dict[str, dict], dict[str, dict]]:
    by_uid: dict[str, dict] = {}
    by_code: dict[str, dict] = {}
    by_name: dict[str, dict] = {}

    with mapping_csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            intervals_workout_id = (row.get("intervals_workout_id") or "").strip()
            intervals_workout_url = (row.get("intervals_workout_url") or "").strip()
            if not intervals_workout_id and not intervals_workout_url:
                continue

            item = {
                "intervals_workout_id": intervals_workout_id,
                "intervals_workout_url": intervals_workout_url,
            }

            workout_uid = (row.get("workout_uid") or "").strip()
            workout_code = _normalize_workout_code((row.get("workout_code") or "").strip())
            workout_name_key = _normalize_name_key(row.get("workout_name"))

            if workout_uid and workout_uid not in by_uid:
                by_uid[workout_uid] = item
            if workout_code and workout_code not in by_code:
                by_code[workout_code] = item
            if workout_name_key and workout_name_key not in by_name:
                by_name[workout_name_key] = item

    return by_uid, by_code, by_name


def _cmd_export_plan_link_manifest(args: argparse.Namespace) -> None:
    mapping_csv_path = Path(args.mapping_csv).expanduser().resolve()
    if not mapping_csv_path.exists():
        print(f"EXPORT FAILED: mapping CSV not found: {mapping_csv_path}")
        return

    db = PlanGeneratorDB(get_db_uri())
    try:
        inst, workout_rows = _load_plan_instance_rows(db, args.schema, args.instance_id)
    except ValueError as exc:
        print(f"EXPORT FAILED: {exc}")
        return
    finally:
        db.close()

    try:
        start_date = _resolve_start_date(args.start_date, inst[5])
    except ValueError as exc:
        print(f"EXPORT FAILED: invalid --start-date ({exc})")
        return

    by_uid, by_code, by_name = _load_intervals_mapping_csv(mapping_csv_path)
    week_start_offsets = _compute_week_start_offsets(workout_rows)

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    else:
        output_path = Path(f"exports/plan_instance_{inst[0]}_link_manifest.csv").resolve()

    unmatched_output_path: Path | None = None
    if args.unmatched_output:
        unmatched_output_path = Path(args.unmatched_output).expanduser().resolve()
    elif args.write_unmatched:
        unmatched_output_path = output_path.with_name(output_path.stem + "_unmatched.csv")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if unmatched_output_path:
        unmatched_output_path.parent.mkdir(parents=True, exist_ok=True)

    manifest_rows: list[list[str]] = []
    unmatched_rows: list[list[str]] = []

    for week_number, day_name, workout_uid, notes, workout_name, workout_type, duration_minutes, intensity in workout_rows:
        event_date = _event_date_for_row(start_date, week_start_offsets, week_number, day_name)

        resolved_name = str(workout_name or workout_uid)
        code = _normalize_workout_code(
            _extract_workout_code_loose(resolved_name)
            or _extract_workout_code(resolved_name)
            or _extract_workout_code(str(workout_uid))
        )
        name_key = _normalize_name_key(resolved_name)

        mapping = by_uid.get(str(workout_uid))
        matched_by = "workout_uid"
        if mapping is None and code:
            mapping = by_code.get(code)
            matched_by = "workout_code"
        if mapping is None and name_key:
            mapping = by_name.get(name_key)
            matched_by = "workout_name"

        intervals_workout_id = (mapping or {}).get("intervals_workout_id", "")
        intervals_workout_url = (mapping or {}).get("intervals_workout_url", "")

        manifest_rows.append([
            event_date.isoformat(),
            str(week_number),
            str(day_name),
            str(workout_uid),
            resolved_name,
            code or "",
            str(workout_type or ""),
            str(intensity or ""),
            str(duration_minutes) if duration_minutes is not None else "",
            str(notes or ""),
            intervals_workout_id,
            intervals_workout_url,
            matched_by if mapping else "",
        ])

        if not mapping:
            unmatched_rows.append([
                event_date.isoformat(),
                str(week_number),
                str(day_name),
                str(workout_uid),
                resolved_name,
                code or "",
                "no_mapping",
            ])

    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "date",
            "week_number",
            "day_name",
            "workout_uid",
            "workout_name",
            "workout_code",
            "workout_type",
            "intensity",
            "duration_minutes",
            "notes",
            "intervals_workout_id",
            "intervals_workout_url",
            "matched_by",
        ])
        writer.writerows(manifest_rows)

    if unmatched_output_path and unmatched_rows:
        with unmatched_output_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow([
                "date",
                "week_number",
                "day_name",
                "workout_uid",
                "workout_name",
                "workout_code",
                "reason",
            ])
            writer.writerows(unmatched_rows)

    print(
        f"EXPORTED: instance_id={inst[0]} scheduled={len(manifest_rows)} "
        f"matched={len(manifest_rows) - len(unmatched_rows)} unmatched={len(unmatched_rows)} file={output_path}"
    )


def _plan_event_external_id(instance_id: int, row: dict) -> str:
    return f"plan-{instance_id}-{row['workout_uid']}-w{row['week_number']}-{row['day_name']}"


def _weekly_note_external_id(instance_id: int, week_number: int) -> str:
    return f"plan-{instance_id}-note-w{week_number}"


def _load_weekly_notes_csv(path: Path) -> dict[int, dict[str, str]]:
    """Load per-week goal/phase notes (e.g. data/weekly_notes.csv).

    Expected columns: week_number, phase_name, note.
    """
    notes: dict[int, dict[str, str]] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            week_number = int(row["week_number"])
            notes[week_number] = {
                "phase_name": (row.get("phase_name") or "").strip(),
                "note": (row.get("note") or "").strip(),
            }
    return notes


def _group_weekly_notes_by_phase(notes: dict[int, dict[str, str]]) -> dict[str, list[str]]:
    """Group note text by phase_name, preserving the CSV's week_number order.

    Not used for matching notes to a plan (weekly_notes.csv's phase_name
    vocabulary — "General Preparation"/"Transition"/"Race Specific"/etc. —
    does not correspond to weekly_templates.phase_name in the DB —
    "Endurance Build"/"Peak"/"Recovery" — so phase-based matching would
    silently match nothing). Kept only as a small utility in case a future
    caller wants a phase-grouped view of the CSV text itself.
    """
    by_phase: dict[str, list[str]] = {}
    for week_number in sorted(notes):
        info = notes[week_number]
        phase = info["phase_name"] or "General Preparation"
        by_phase.setdefault(phase, []).append(info["note"])
    return by_phase


def _load_plan_instance_source_weeks(
    db: PlanGeneratorDB, schema: str, instance_id: int
) -> dict[int, int]:
    """generated week_number -> source blueprint week_number for a plan instance.

    `source_week_number` is the ORIGINAL blueprint week (1..N) that
    `_scale_weeks` resampled a given generated week from — this is what
    data/weekly_notes.csv (authored against blueprint 1's native 18-week
    sequence) is actually keyed by. Empty for plan instances created before
    plan_instance_weeks existed (pre-migration) — callers should fall back
    to matching weekly notes directly by the generated week_number instead.
    """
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


def _resolve_weekly_notes_for_instance(
    weekly_notes: dict[int, dict[str, str]],
    instance_source_weeks: dict[int, int],
    plan_week_numbers: list[int],
) -> dict[int, dict[str, str]]:
    """Build the final generated week_number -> {phase_name, note} mapping.

    Prefers looking up each generated week's REAL source blueprint week
    (from plan_instance_weeks) against the CSV, so a plan with a different
    week count than the CSV's native 18 still gets the note text for the
    equivalent point in the resampled schedule. Falls back to matching the
    CSV directly by the generated week_number when the instance predates
    plan_instance_weeks (instance_source_weeks is empty) — identical to the
    original behavior, which only worked correctly at exactly 18 weeks.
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


def _cmd_import_plan_to_intervals(args: argparse.Namespace) -> None:
    from .intervals_client import IntervalsAPIError, create_events_bulk, delete_events_bulk, get_api_key, get_athlete_id, get_workout

    manifest_path = Path(args.manifest_csv).expanduser().resolve()
    if not manifest_path.exists():
        print(f"IMPORT FAILED: manifest CSV not found: {manifest_path}")
        return

    api_key = get_api_key()
    athlete_id = get_athlete_id()
    if not api_key or not athlete_id:
        print(
            "IMPORT FAILED: set INTERVALS_API_KEY and INTERVALS_ATHLETE_ID in .env "
            "(see README for how to generate an API key in Intervals.icu Settings)."
        )
        return

    with manifest_path.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    if not rows:
        print(f"IMPORT FAILED: no rows in {manifest_path}")
        return

    usable_rows = [row for row in rows if (row.get("intervals_workout_id") or "").strip()]
    skipped_count = len(rows) - len(usable_rows)

    # Earliest date seen per week, used to place one weekly-goal NOTE event
    # at the start of each week (from every manifest row, not just matched
    # ones, so a week still gets its note even if all its workouts are
    # unmatched).
    week_dates: dict[int, str] = {}
    week_day_names: dict[int, str] = {}
    for row in rows:
        week_number = int(row["week_number"])
        row_date = row["date"]
        if week_number not in week_dates or row_date < week_dates[week_number]:
            week_dates[week_number] = row_date
            week_day_names[week_number] = row["day_name"]

    # Weekly notes are always placed on that week's Monday (the start of the
    # training week), regardless of which day happens to have the earliest
    # scheduled workout (e.g. when Monday itself is an off-day with no
    # workout row at all).
    week_mondays: dict[int, str] = {}
    for week_number, row_date in week_dates.items():
        base_day, extra_days = _parse_day_name(week_day_names[week_number])
        offset_within_week = _DAY_TO_INDEX[base_day] + extra_days
        monday = date.fromisoformat(row_date) - timedelta(days=offset_within_week)
        week_mondays[week_number] = monday.isoformat()

    weekly_notes: dict[int, dict[str, str]] = {}
    weekly_notes_path: Path | None = None
    if args.weekly_notes_csv:
        candidate_path = Path(args.weekly_notes_csv).expanduser().resolve()
        if candidate_path.exists():
            weekly_notes_path = candidate_path
            weekly_notes = _load_weekly_notes_csv(candidate_path)
        else:
            print(f"IMPORT WARNING: weekly notes CSV not found, skipping weekly notes: {candidate_path}")

    resolved_notes: dict[int, dict[str, str]] = {}
    if weekly_notes_path:
        db = PlanGeneratorDB(get_db_uri())
        try:
            instance_source_weeks = _load_plan_instance_source_weeks(db, args.schema, args.instance_id)
        finally:
            db.close()
        if not instance_source_weeks:
            print(
                "IMPORT WARNING: no plan_instance_weeks rows for this instance (pre-dates source-week tracking) — "
                "falling back to matching weekly notes by raw week_number, which only lines up correctly when this "
                "plan's week count matches the notes CSV's native week count."
            )
        resolved_notes = _resolve_weekly_notes_for_instance(
            weekly_notes, instance_source_weeks, sorted(week_mondays)
        )

    note_weeks = sorted(resolved_notes)

    if args.undo:
        external_ids = [_plan_event_external_id(args.instance_id, row) for row in usable_rows]
        external_ids += [_weekly_note_external_id(args.instance_id, w) for w in note_weeks]
        try:
            delete_events_bulk(athlete_id, api_key, external_ids)
        except IntervalsAPIError as exc:
            print(f"UNDO FAILED: {exc}")
            return
        print(f"UNDO: requested deletion of {len(external_ids)} events (instance_id={args.instance_id})")
        return

    workout_cache: dict[str, dict] = {}
    events: list[dict] = []
    for row in usable_rows:
        workout_id = row["intervals_workout_id"].strip()
        if workout_id not in workout_cache:
            try:
                workout_cache[workout_id] = get_workout(athlete_id, api_key, workout_id)
            except IntervalsAPIError as exc:
                print(f"IMPORT WARNING: failed to fetch workout {workout_id}: {exc}")
                continue
        workout = workout_cache[workout_id]
        events.append({
            "start_date_local": f"{row['date']}T00:00:00",
            "category": "WORKOUT",
            "type": workout.get("type") or "Run",
            "name": workout.get("name") or row.get("workout_name") or row.get("workout_code") or "Planned Workout",
            "description": workout.get("description") or "",
            "moving_time": workout.get("moving_time"),
            "external_id": _plan_event_external_id(args.instance_id, row),
        })

    note_events: list[dict] = []
    for week_number in note_weeks:
        info = resolved_notes[week_number]
        phase_name = info["phase_name"]
        title = f"Week {week_number} - {phase_name}" if phase_name else f"Week {week_number}"
        note_events.append({
            "start_date_local": f"{week_mondays[week_number]}T00:00:00",
            "category": "NOTE",
            "name": title,
            "description": info["note"],
            "for_week": True,
            "external_id": _weekly_note_external_id(args.instance_id, week_number),
        })

    if not events and not note_events:
        print("IMPORT FAILED: no events to create (check the intervals_workout_id column is filled in)")
        return

    all_events = events + note_events

    if not args.apply:
        print(
            f"DRY RUN: would create/update {len(events)} workout events + {len(note_events)} weekly note events "
            f"(instance_id={args.instance_id}); skipped {skipped_count} rows with no intervals_workout_id. "
            f"Re-run with --apply to write them."
        )
        for event in events[:5]:
            print(f"  {event['start_date_local'][:10]}  {event['name']}  ({event['type']}, {event['moving_time']}s)")
        for event in note_events[:5]:
            print(f"  {event['start_date_local'][:10]}  {event['name']}  (NOTE)")
        return

    created = 0
    batch_size = 50
    try:
        for start in range(0, len(all_events), batch_size):
            batch = all_events[start:start + batch_size]
            create_events_bulk(athlete_id, api_key, batch, upsert=True, update_plan_applied=False)
            created += len(batch)
    except IntervalsAPIError as exc:
        print(f"IMPORT FAILED after {created}/{len(all_events)} events: {exc}")
        return

    print(
        f"IMPORTED: created/updated {created} calendar events on Intervals.icu (instance_id={args.instance_id}), "
        f"including {len(note_events)} weekly note events; "
        f"skipped {skipped_count} rows with no intervals_workout_id."
    )
    print(
        f"To undo: python -m plan_generator.cli import-plan-to-intervals --instance-id {args.instance_id} "
        f"--manifest-csv {manifest_path} --undo"
    )


def _build_intervals_lookup(remote_workouts: list[dict]) -> dict[str, dict]:
    """Index Intervals.icu workouts by normalized code and by exact name.

    Keys are upper-cased so callers can look up with `_normalize_workout_code`
    output or a raw workout name and get a case-insensitive match.
    """
    by_code: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    for workout in remote_workouts:
        remote_name = str(workout.get("name") or "").strip()
        if not remote_name:
            continue
        by_name.setdefault(remote_name.upper(), workout)
        code = _normalize_workout_code(_extract_workout_code_loose(remote_name) or _extract_workout_code(remote_name))
        if code:
            by_code.setdefault(code.upper(), workout)
    return {"by_code": by_code, "by_name": by_name}


def _cmd_export_intervals_mapping_template(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        inst, workout_rows = _load_plan_instance_rows(db, args.schema, args.instance_id)
    except ValueError as exc:
        print(f"EXPORT FAILED: {exc}")
        return
    finally:
        db.close()

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    else:
        output_path = Path("exports/intervals_workout_map.csv").resolve()

    output_path.parent.mkdir(parents=True, exist_ok=True)

    unique_by_uid: dict[str, tuple[str, str]] = {}
    for _, _, workout_uid, _, workout_name, _, _, _ in workout_rows:
        uid = str(workout_uid)
        if uid in unique_by_uid:
            continue
        resolved_name = str(workout_name or uid)
        code = _normalize_workout_code(
            _extract_workout_code_loose(resolved_name)
            or _extract_workout_code(resolved_name)
            or _extract_workout_code(uid)
        ) or ""
        unique_by_uid[uid] = (code, resolved_name)

    lookup: dict[str, dict] = {"by_code": {}, "by_name": {}}
    matched_count = 0
    if getattr(args, "auto_match", False):
        from .intervals_client import IntervalsAPIError, get_api_key, get_athlete_id, list_workouts

        api_key = get_api_key()
        athlete_id = get_athlete_id()
        if not api_key or not athlete_id:
            print(
                "AUTO-MATCH SKIPPED: set INTERVALS_API_KEY and INTERVALS_ATHLETE_ID in .env "
                "(see README for how to generate an API key in Intervals.icu Settings)."
            )
        else:
            try:
                remote_workouts = list_workouts(athlete_id, api_key)
            except IntervalsAPIError as exc:
                print(f"AUTO-MATCH FAILED: {exc}")
            else:
                print(f"AUTO-MATCH: fetched {len(remote_workouts)} workouts from Intervals.icu library")
                folder_id = getattr(args, "folder_id", None)
                if folder_id:
                    remote_workouts = [w for w in remote_workouts if str(w.get("folder_id")) == str(folder_id)]
                    print(f"AUTO-MATCH: restricted to folder_id={folder_id} ({len(remote_workouts)} workouts)")
                lookup = _build_intervals_lookup(remote_workouts)

    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "workout_uid",
            "workout_code",
            "workout_name",
            "intervals_workout_id",
            "intervals_workout_url",
        ])
        for workout_uid, (workout_code, workout_name) in sorted(unique_by_uid.items(), key=lambda item: item[1][1]):
            remote = None
            if workout_code:
                remote = lookup["by_code"].get(workout_code.upper())
            if remote is None:
                remote = lookup["by_name"].get(workout_name.upper())

            intervals_id = ""
            intervals_url = ""
            if remote is not None:
                remote_id = remote.get("id")
                if remote_id is not None:
                    intervals_id = str(remote_id)
                    intervals_url = f"https://intervals.icu/workout/{remote_id}"
                    matched_count += 1

            writer.writerow([workout_uid, workout_code, workout_name, intervals_id, intervals_url])

    if getattr(args, "auto_match", False) and (lookup["by_code"] or lookup["by_name"]):
        print(f"AUTO-MATCH: matched {matched_count}/{len(unique_by_uid)} unique workouts")

    print(
        f"EXPORTED: instance_id={inst[0]} unique_workouts={len(unique_by_uid)} file={output_path}"
    )


def _build_ics_calendar(
    inst: tuple,
    workout_rows: list[tuple],
    start_date: date,
    workout_details_by_uid: dict[str, dict],
    workout_details_by_code: dict[str, dict],
    text_prescriptions_by_code: dict[str, str],
    csv_details_by_uid: dict[str, dict],
) -> str:
    now_utc = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    events: list[tuple[date, str]] = []
    week_start_offsets = _compute_week_start_offsets(workout_rows)

    for week_number, day_name, workout_uid, notes, workout_name, workout_type, duration_minutes, intensity in workout_rows:
        event_date = _event_date_for_row(start_date, week_start_offsets, week_number, day_name)
        event_end_date = event_date + timedelta(days=1)

        library_item = workout_details_by_uid.get(workout_uid) or {}
        csv_item = csv_details_by_uid.get(workout_uid) or {}

        resolved_workout_name = workout_name or library_item.get("workout_name") or csv_item.get("workout_name")
        resolved_workout_type = workout_type or library_item.get("workout_type") or csv_item.get("workout_type")
        resolved_intensity = intensity or library_item.get("intensity") or csv_item.get("intensity")
        resolved_duration = duration_minutes

        code = _normalize_workout_code(_extract_workout_code(resolved_workout_name or workout_uid))
        if code and not library_item.get("raw_text"):
            library_item = {**(workout_details_by_uid.get(workout_uid) or {}), **workout_details_by_code.get(code, {})}

        summary = resolved_workout_name or workout_uid or "Planned Workout"
        details = [
            f"Week {week_number}",
            f"Day {day_name}",
            f"Workout UID: {workout_uid}",
        ]
        if resolved_workout_type:
            details.append(f"Type: {resolved_workout_type}")
        if resolved_intensity:
            details.append(f"Intensity: {resolved_intensity}")
        if resolved_duration is not None:
            details.append(f"Duration (min): {resolved_duration}")
        if notes:
            details.append(f"Notes: {notes}")
        purpose = library_item.get("purpose") or csv_item.get("purpose")
        hr_zones = library_item.get("hr_zones") or csv_item.get("hr_zones")
        tss = library_item.get("tss") if library_item.get("tss") is not None else csv_item.get("tss")
        source_zip = library_item.get("source_zip") or csv_item.get("source_zip")
        source_file = library_item.get("source_file") or csv_item.get("source_file")
        if purpose:
            details.append(f"Purpose: {purpose}")
        if hr_zones:
            details.append(f"HR Zones: {hr_zones}")
        if tss is not None and tss != "":
            details.append(f"TSS: {tss}")
        if source_file:
            details.append(f"Source: {source_zip}::{source_file}")

        prescription = _compact_prescription(library_item.get("raw_text"))
        if not prescription and code:
            prescription = _compact_prescription(text_prescriptions_by_code.get(code))
        if prescription:
            details.append("Prescription:")
            details.append(prescription)

        uid = f"plan-{inst[0]}-{week_number}-{day_name}-{uuid4().hex}@eighty-twenty-plan-generator"
        event_lines = [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{now_utc}",
            f"DTSTART;VALUE=DATE:{event_date.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{event_end_date.strftime('%Y%m%d')}",
            f"SUMMARY:{_escape_ics_text(summary)}",
            f"DESCRIPTION:{_escape_ics_text(chr(10).join(details))}",
            "STATUS:CONFIRMED",
            "END:VEVENT",
        ]
        events.append((event_date, "\n".join(event_lines)))

    events.sort(key=lambda pair: pair[0])

    calendar_name = _escape_ics_text(f"{inst[1]} (Instance {inst[0]})")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//eighty-twenty-plan-generator//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{calendar_name}",
    ]
    lines.extend(event for _, event in events)
    lines.append("END:VCALENDAR")
    return "\n".join(lines) + "\n"


def _cmd_export_plan_ics(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        inst, workout_rows = _load_plan_instance_rows(db, args.schema, args.instance_id)
        workout_details_by_uid, workout_details_by_code = _load_workout_details_for_ics(db, args.schema)
    except ValueError as exc:
        print(f"EXPORT FAILED: {exc}")
        return
    finally:
        db.close()

    try:
        start_date = _resolve_start_date(args.start_date, inst[5])
    except ValueError as exc:
        print(f"EXPORT FAILED: invalid --start-date ({exc})")
        return

    try:
        text_prescriptions_by_code = _load_text_prescriptions_from_zip(
            Path(args.workout_text_zip) if args.workout_text_zip else None
        )
        csv_details_by_uid = _load_workout_details_from_csv(
            Path(args.workout_library_csv) if args.workout_library_csv else None
        )
        calendar_text = _build_ics_calendar(
            inst,
            workout_rows,
            start_date,
            workout_details_by_uid,
            workout_details_by_code,
            text_prescriptions_by_code,
            csv_details_by_uid,
        )
    except ValueError as exc:
        print(f"EXPORT FAILED: {exc}")
        return

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    else:
        output_path = Path(f"exports/plan_instance_{inst[0]}.ics").resolve()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(calendar_text, encoding="utf-8")

    print(
        f"EXPORTED: instance_id={inst[0]} workouts={len(workout_rows)} "
        f"start_date={start_date.isoformat()} file={output_path}"
    )


def _read_nested_zip_member(outer_zip_path: Path, source_file: str) -> bytes:
    """Read a member from a zip, supporting nested `a.zip::b.fit` paths."""
    parts = [p for p in (source_file or "").split("::") if p]
    if not parts:
        raise ValueError("empty source_file path")

    with zipfile.ZipFile(outer_zip_path, "r") as root_zip:
        current_zip = root_zip
        opened_nested: list[zipfile.ZipFile] = []
        try:
            for nested_name in parts[:-1]:
                nested_bytes = current_zip.read(nested_name)
                nested_zip = zipfile.ZipFile(io.BytesIO(nested_bytes), "r")
                opened_nested.append(nested_zip)
                current_zip = nested_zip

            return current_zip.read(parts[-1])
        finally:
            for nested in reversed(opened_nested):
                nested.close()


def _extract_workout_code_loose(text: str | None) -> str | None:
    """Extract codes like RF24, RCV1, RRe12 from noisy names/filenames."""
    value = (text or "").upper()
    match = re.search(r"([A-Z]{2,4})\s*[-_ ]?\s*0*(\d{1,3})", value)
    if not match:
        return None
    prefix, number = match.groups()
    return f"{prefix}{int(number)}"


def _index_fit_members_by_code(outer_zip_path: Path) -> dict[str, str]:
    """Build a best-effort map of workout code -> source member path for .fit files."""
    by_code: dict[str, str] = {}

    def walk_zip(current_zip: zipfile.ZipFile, prefix: str = "") -> None:
        for name in current_zip.namelist():
            member_path = f"{prefix}{name}" if prefix else name
            lower_name = name.lower()
            if lower_name.endswith("/"):
                continue
            if lower_name.endswith(".zip"):
                nested_bytes = current_zip.read(name)
                with zipfile.ZipFile(io.BytesIO(nested_bytes), "r") as nested:
                    walk_zip(nested, prefix=f"{member_path}::")
                continue
            if not lower_name.endswith(".fit"):
                continue

            code = _normalize_workout_code(_extract_workout_code_loose(Path(name).stem))
            if code and code not in by_code:
                by_code[code] = member_path

    with zipfile.ZipFile(outer_zip_path, "r") as root_zip:
        walk_zip(root_zip)

    return by_code


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return slug or "workout"


def _cmd_export_plan_workout_files(args: argparse.Namespace) -> None:
    fit_zip_path = Path(args.workout_fit_zip).expanduser().resolve()
    if not fit_zip_path.exists():
        print(f"EXPORT FAILED: workout FIT ZIP not found: {fit_zip_path}")
        return

    db = PlanGeneratorDB(get_db_uri())
    try:
        inst, workout_rows = _load_plan_instance_rows(db, args.schema, args.instance_id)
    except ValueError as exc:
        print(f"EXPORT FAILED: {exc}")
        return
    finally:
        db.close()

    try:
        start_date = _resolve_start_date(args.start_date, inst[5])
    except ValueError as exc:
        print(f"EXPORT FAILED: invalid --start-date ({exc})")
        return

    csv_details_by_uid = _load_workout_details_from_csv(
        Path(args.workout_library_csv) if args.workout_library_csv else None
    )

    if args.output_dir:
        output_dir = Path(args.output_dir).expanduser().resolve()
    else:
        output_dir = Path(f"exports/plan_instance_{inst[0]}_workout_files").resolve()

    workout_files_dir = output_dir / "workouts"
    workout_files_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "schedule_manifest.csv"
    missing_path = output_dir / "missing_workouts.csv"
    fit_source_by_code = _index_fit_members_by_code(fit_zip_path)
    week_start_offsets = _compute_week_start_offsets(workout_rows)

    uid_to_file: dict[str, str] = {}
    missing_rows: list[list[str]] = []
    manifest_rows: list[list[str]] = []

    for week_number, day_name, workout_uid, notes, workout_name, workout_type, duration_minutes, intensity in workout_rows:
        event_date = _event_date_for_row(start_date, week_start_offsets, week_number, day_name)

        details = csv_details_by_uid.get(workout_uid, {})
        resolved_name = workout_name or details.get("workout_name") or workout_uid
        resolved_type = workout_type or details.get("workout_type") or ""
        resolved_intensity = intensity or details.get("intensity") or ""
        source_file = details.get("source_file") or ""
        source_code = _normalize_workout_code(_extract_workout_code_loose(resolved_name or str(workout_uid)))

        # If source_file points at non-FIT content, prefer code-based lookup in the FIT zip.
        if source_file and not source_file.lower().endswith(".fit"):
            source_file = fit_source_by_code.get(source_code or "", "")

        if not source_file and source_code:
            source_file = fit_source_by_code.get(source_code, "")

        exported_file_name = uid_to_file.get(workout_uid)
        if exported_file_name is None:
            if source_file:
                try:
                    fit_bytes = _read_nested_zip_member(fit_zip_path, source_file)
                    code = _normalize_workout_code(_extract_workout_code(resolved_name) or "") or ""
                    base_name = code or _safe_slug(resolved_name)[:48]
                    exported_file_name = f"{base_name}_{workout_uid[-8:]}.fit"
                    (workout_files_dir / exported_file_name).write_bytes(fit_bytes)
                    uid_to_file[workout_uid] = exported_file_name
                except Exception as exc:
                    exported_file_name = ""
                    missing_rows.append([
                        str(workout_uid),
                        str(resolved_name),
                        str(source_file),
                        f"extract_error:{exc}",
                    ])
            else:
                exported_file_name = ""
                missing_rows.append([
                    str(workout_uid),
                    str(resolved_name),
                    "",
                    "missing_source_file",
                ])

        manifest_rows.append([
            event_date.isoformat(),
            str(week_number),
            str(day_name),
            str(workout_uid),
            str(resolved_name),
            str(resolved_type),
            str(resolved_intensity),
            str(duration_minutes) if duration_minutes is not None else "",
            str(notes or ""),
            str(exported_file_name or ""),
        ])

    with manifest_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "date",
            "week_number",
            "day_name",
            "workout_uid",
            "workout_name",
            "workout_type",
            "intensity",
            "duration_minutes",
            "notes",
            "workout_file",
        ])
        writer.writerows(manifest_rows)

    if missing_rows:
        with missing_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["workout_uid", "workout_name", "source_file", "reason"])
            writer.writerows(missing_rows)

    print(
        f"EXPORTED: instance_id={inst[0]} scheduled={len(manifest_rows)} unique_workout_files={len(uid_to_file)} "
        f"missing={len(missing_rows)} dir={output_dir}"
    )


def _cmd_analyze_plan(args: argparse.Namespace) -> None:
    plan_path = Path(args.plan).expanduser().resolve()
    if not plan_path.exists():
        print(f"PLAN file not found: {plan_path}")
        return

    plan_name = args.name or plan_path.stem
    with plan_path.open("r", encoding="utf-8") as f:
        content = f.read()

    db = PlanGeneratorDB(get_db_uri())
    try:
        if plan_path.suffix.lower() == ".json":
            result = analyze_source_plan_json(db, args.schema, plan_name, content)
        else:
            result = analyze_source_plan_csv(db, args.schema, plan_name, content.splitlines())
    finally:
        db.close()

    if result.get("status") != "ok":
        print(f"ANALYZE FAILED: {result.get('reason')}")
        return

    print(f"ANALYZED: plan={plan_name} plan_id={result['plan_id']} weeks={result['weeks_analyzed']}")
    if args.verbose:
        print(json.dumps(result.get("summary", []), indent=2))


def _cmd_generate_plan(args: argparse.Namespace) -> None:
    db = PlanGeneratorDB(get_db_uri())
    try:
        ensure_schema(db, args.schema)
        result = generate_plan(
            db=db,
            schema=args.schema,
            blueprint_id=args.blueprint,
            athlete_label=args.label,
            available_weeks=args.weeks,
            target_hours=args.hours,
            current_ctl=args.ctl,
            max_long_run_h=args.max_long_run,
            include_recovery=args.recovery if args.recovery is not None else None,
            preferred_long_run_day=args.long_run_day,
            max_sessions=args.max_sessions,
            unavailable_days=args.off_day,
            race_distance_km=args.distance,
        )
    finally:
        db.close()

    if result.get("status") != "ok":
        print(f"GENERATE FAILED: {result.get('reason')}")
        return

    print(f"GENERATED: instance_id={result['plan_instance_id']} athlete={result['athlete_label']}")
    print(f"  weeks={result['weeks_generated']}  skipped_base={result['skip_base_weeks']}")
    if args.verbose:
        for wk in result.get("summary", []):
            flag = " [recovery]" if wk["is_recovery"] else ""
            print(f"  Wk {wk['week']:>2} {wk['phase']:<22} {wk['target_hours']}h  {wk['workouts']} workouts{flag}")


def _cmd_repair_fit_hr_targets(args: argparse.Namespace) -> None:
    input_dir = Path(args.input_dir).expanduser().resolve()
    if not input_dir.exists() or not input_dir.is_dir():
        print(f"REPAIR FAILED: input directory not found: {input_dir}")
        return

    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    fit_files = collect_fit_files(input_dir)
    if not fit_files:
        print(f"REPAIR FAILED: no .fit files found under: {input_dir}")
        return

    changed_files = 0
    changed_steps = 0
    total_steps = 0
    audits: list[list[str]] = []

    for fit_file in fit_files:
        relative = fit_file.relative_to(input_dir)
        output_file = output_dir / relative
        try:
            file_changed_steps, file_audits = repair_fit_hr_targets_for_file(
                fit_file,
                output_file,
                dry_run=args.dry_run,
            )
        except RuntimeError as exc:
            print(f"REPAIR FAILED: {exc}")
            return
        except Exception as exc:
            print(f"REPAIR FAILED: could not process {fit_file}: {exc}")
            return

        if file_changed_steps > 0:
            changed_files += 1
            changed_steps += file_changed_steps

        total_steps += len(file_audits)
        for row in file_audits:
            audits.append([
                row.file_name,
                str(row.step_index),
                row.step_name,
                row.original_target_type,
                row.original_hr_zone,
                row.inferred_hr_zone,
                row.action,
            ])

    if args.audit_csv:
        audit_path = Path(args.audit_csv).expanduser().resolve()
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow([
                "file_name",
                "step_index",
                "step_name",
                "original_target_type",
                "original_hr_zone",
                "inferred_hr_zone",
                "action",
            ])
            writer.writerows(audits)

    mode = "DRY_RUN" if args.dry_run else "APPLIED"
    print(
        f"REPAIR {mode}: files={len(fit_files)} steps={total_steps} "
        f"changed_files={changed_files} changed_steps={changed_steps} output_dir={output_dir}"
    )


def _load_workout_descriptions_csv(csv_path: Path) -> dict[str, str]:
    """Load workout_code -> description mapping from CSV, case-insensitive keys."""
    lookup: dict[str, str] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            code = (row.get("workout_code") or "").strip().upper()
            description = (row.get("description") or "").strip()
            if code and description:
                lookup[code] = description
    return lookup


def _infer_fit_category_folder(workout_code: str) -> str:
    """Return a deterministic folder label for a workout code."""
    code = (workout_code or "").upper()

    patterns: list[tuple[str, str]] = [
        (r"^RRE\d+", "Running Recovery"),
        (r"^RF\d+", "Running Foundation"),
        (r"^ER\d+", "Endurance Run"),
        (r"^RLFF\d+", "Running Long Fast Finish"),
        (r"^RL(?:\d+|MS|SP\d+)", "Running Long"),
        (r"^RFF\d+", "Running Fast Finish"),
        (r"^RA(?:E\d+|N\d+|\d+)", "Running Intervals"),
        (r"^RSI\d+", "Running Short Intervals"),
        (r"^RLI\d+", "Running Lactate Intervals"),
        (r"^RMI\d+", "Running Mixed Intervals"),
        (r"^RSP\d+", "Running Speed Play"),
        (r"^RHR\d+", "Running Hills"),
        (r"^RC(?:V\d*|I\d+|L\d+)", "Running Critical Velocity"),
        (r"^RT(?:A\d+|\d+)", "Running Tempo"),
        (r"^RS\d+", "Running Strength"),
    ]

    for pattern, folder in patterns:
        if re.match(pattern, code):
            return folder

    return "Running Uncategorized"


def _cmd_add_fit_descriptions(args: argparse.Namespace) -> None:
    input_dir = Path(args.input_dir).expanduser().resolve()
    if not input_dir.exists() or not input_dir.is_dir():
        print(f"FAILED: input directory not found: {input_dir}")
        return

    descriptions_csv_path = Path(args.descriptions_csv).expanduser().resolve()
    if not descriptions_csv_path.exists():
        print(f"FAILED: descriptions CSV not found: {descriptions_csv_path}")
        return

    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    descriptions = _load_workout_descriptions_csv(descriptions_csv_path)
    fit_files = collect_fit_files(input_dir)

    if not fit_files:
        print(f"FAILED: no .fit files found under: {input_dir}")
        return

    enriched = 0
    skipped = 0

    for fit_file in fit_files:
        code = fit_file.stem.upper()
        description = descriptions.get(code)
        category = _infer_fit_category_folder(code)
        relative = fit_file.relative_to(input_dir)
        canonical_name = f"{code}.FIT"
        if args.group_by_category:
            relative = Path(category) / canonical_name
        else:
            relative = relative.parent / canonical_name
        output_file = output_dir / relative

        if description is None:
            skipped += 1
            if args.verbose:
                print(f"SKIP (no description): {fit_file.name}")
            continue

        try:
            add_descriptions_to_fit_file(fit_file, output_file, description=description, category=category)
            enriched += 1
            if args.verbose:
                print(f"ENRICHED: {fit_file.name} -> {description[:60]}")
        except Exception as exc:
            print(f"ERROR: {fit_file.name}: {exc}")
            skipped += 1

    print(
        f"ADD-DESCRIPTIONS: files={len(fit_files)} enriched={enriched} skipped={skipped} output_dir={output_dir}"
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="80/20 Plan Generator CLI")
    parser.add_argument("--schema", default=get_plan_schema(), help="Target DB schema (default: PLAN_GEN_SCHEMA or plan_gen)")

    subparsers = parser.add_subparsers(dest="command", required=True)

    init_db = subparsers.add_parser("init-db", help="Create plan generator DB schema and tables")
    init_db.set_defaults(func=_cmd_init_db)

    reset_db = subparsers.add_parser("reset-db", help="Drop and recreate the plan generator DB schema")
    reset_db.add_argument("--yes", action="store_true", help="Required confirmation to drop schema")
    reset_db.set_defaults(func=_cmd_reset_db)

    import_workouts = subparsers.add_parser("import-workouts", help="Import workout metadata from one or more ZIP files")
    import_workouts.add_argument("--zip", nargs="+", required=True, help="Path(s) to source workout ZIP files")
    import_workouts.set_defaults(func=_cmd_import_workouts)

    summary = subparsers.add_parser("summary", help="Show workout library summary")
    summary.set_defaults(func=_cmd_summary)

    export_csv = subparsers.add_parser("export-csv", help="Export the workout library to a CSV file")
    export_csv.add_argument("--output", default="exports/workout_library.csv", help="Destination CSV path")
    export_csv.set_defaults(func=_cmd_export_csv)

    quality_report = subparsers.add_parser("quality-report", help="Show workout-library import health and unresolved patterns")
    quality_report.add_argument("--limit", type=int, default=10, help="How many unknown prefixes to show (default: 10)")
    quality_report.add_argument("--output", help="Optional CSV path for unknown workout rows")
    quality_report.set_defaults(func=_cmd_quality_report)

    export_plan_json = subparsers.add_parser("export-plan-json", help="Export a generated plan instance to JSON")
    export_plan_json.add_argument("--instance-id", type=int, help="Plan instance ID (default: latest instance)")
    export_plan_json.add_argument("--output", help="Destination JSON path (default: exports/plan_instance_<id>.json)")
    export_plan_json.add_argument("--grouped", action="store_true", help="Include workouts grouped by week in a top-level weeks array")
    export_plan_json.set_defaults(func=_cmd_export_plan_json)

    export_plan_csv = subparsers.add_parser("export-plan-csv", help="Export a generated plan instance to CSV")
    export_plan_csv.add_argument("--instance-id", type=int, help="Plan instance ID (default: latest instance)")
    export_plan_csv.add_argument("--output", help="Destination CSV path (default: exports/plan_instance_<id>.csv)")
    export_plan_csv.set_defaults(func=_cmd_export_plan_csv)

    export_plan_ics = subparsers.add_parser("export-plan-ics", help="Export a generated plan instance to iCalendar (ICS)")
    export_plan_ics.add_argument("--instance-id", type=int, help="Plan instance ID (default: latest instance)")
    export_plan_ics.add_argument("--start-date", help="Week-1 Monday in YYYY-MM-DD (default: Monday of plan created_at week)")
    export_plan_ics.add_argument("--workout-text-zip", default="data/workouts_from_levels.zip",
                                 help="Optional ZIP with workout text prescriptions for enrichment")
    export_plan_ics.add_argument("--workout-library-csv", default="exports/workout_library.csv",
                                 help="Optional workout library CSV fallback for workout UID metadata")
    export_plan_ics.add_argument("--output", help="Destination ICS path (default: exports/plan_instance_<id>.ics)")
    export_plan_ics.set_defaults(func=_cmd_export_plan_ics)

    export_plan_workout_files = subparsers.add_parser(
        "export-plan-workout-files",
        help="Export structured FIT workout files and a dated schedule manifest for a plan instance",
    )
    export_plan_workout_files.add_argument("--instance-id", type=int, help="Plan instance ID (default: latest instance)")
    export_plan_workout_files.add_argument("--start-date", help="Week-1 Monday in YYYY-MM-DD (default: Monday of plan created_at week)")
    export_plan_workout_files.add_argument("--workout-fit-zip", required=True,
                                           help="Path to original workouts ZIP containing FIT files")
    export_plan_workout_files.add_argument("--workout-library-csv", default="exports/workout_library.csv",
                                           help="Workout library CSV for source_file/workout_name lookup")
    export_plan_workout_files.add_argument("--output-dir",
                                           help="Output directory (default: exports/plan_instance_<id>_workout_files)")
    export_plan_workout_files.set_defaults(func=_cmd_export_plan_workout_files)

    export_plan_link_manifest = subparsers.add_parser(
        "export-plan-link-manifest",
        help="Export plan schedule mapped to preloaded Intervals.icu workout IDs/URLs",
    )
    export_plan_link_manifest.add_argument("--instance-id", type=int, help="Plan instance ID (default: latest instance)")
    export_plan_link_manifest.add_argument("--start-date", help="Week-1 Monday in YYYY-MM-DD (default: Monday of plan created_at week)")
    export_plan_link_manifest.add_argument("--mapping-csv", required=True,
                                           help="CSV with workout_uid/workout_code/workout_name to intervals_workout_id/intervals_workout_url mapping")
    export_plan_link_manifest.add_argument("--output",
                                           help="Destination CSV path (default: exports/plan_instance_<id>_link_manifest.csv)")
    export_plan_link_manifest.add_argument("--write-unmatched", action="store_true",
                                           help="Also write unmatched rows to a sidecar CSV")
    export_plan_link_manifest.add_argument("--unmatched-output",
                                           help="Destination CSV path for unmatched rows")
    export_plan_link_manifest.set_defaults(func=_cmd_export_plan_link_manifest)

    import_plan_to_intervals = subparsers.add_parser(
        "import-plan-to-intervals",
        help="Create/update calendar events on Intervals.icu from a link manifest CSV",
    )
    import_plan_to_intervals.add_argument("--instance-id", type=int, required=True,
                                          help="Plan instance ID (used to namespace event external_ids)")
    import_plan_to_intervals.add_argument("--manifest-csv", required=True,
                                          help="Link manifest CSV produced by export-plan-link-manifest")
    import_plan_to_intervals.add_argument("--apply", action="store_true",
                                          help="Actually write events to Intervals.icu (default is a dry run preview)")
    import_plan_to_intervals.add_argument("--undo", action="store_true",
                                          help="Delete previously imported events instead of creating them")
    import_plan_to_intervals.add_argument("--weekly-notes-csv", default="data/weekly_notes.csv",
                                          help="CSV (week_number,phase_name,note) used to add one NOTE calendar "
                                               "event per week with that week's phase/goal text (default: "
                                               "data/weekly_notes.csv; pass '' to skip)")
    import_plan_to_intervals.set_defaults(func=_cmd_import_plan_to_intervals)

    export_intervals_mapping_template = subparsers.add_parser(
        "export-intervals-mapping-template",
        help="Export a starter Intervals mapping CSV from planned workouts",
    )
    export_intervals_mapping_template.add_argument("--instance-id", type=int,
                                                   help="Plan instance ID (default: latest instance)")
    export_intervals_mapping_template.add_argument("--output",
                                                   help="Destination CSV path (default: exports/intervals_workout_map.csv)")
    export_intervals_mapping_template.add_argument("--auto-match", action="store_true",
                                                   help="Auto-fill intervals_workout_id/url by matching against the "
                                                        "athlete's Intervals.icu workout library via the API "
                                                        "(requires INTERVALS_API_KEY and INTERVALS_ATHLETE_ID in .env)")
    export_intervals_mapping_template.add_argument("--folder-id",
                                                   help="Restrict --auto-match matching to workouts in this "
                                                        "Intervals.icu folder_id (avoids collisions with duplicate "
                                                        "codes/names in other folders)")
    export_intervals_mapping_template.set_defaults(func=_cmd_export_intervals_mapping_template)

    analyze_plan = subparsers.add_parser("analyze-plan", help="Analyze a source 80/20 plan to learn weekly templates")
    analyze_plan.add_argument("--plan", required=True, help="Path to source plan file (CSV format)")
    analyze_plan.add_argument("--name", help="Plan name (default: filename stem)")
    analyze_plan.add_argument("--verbose", action="store_true", help="Show weekly summary")
    analyze_plan.set_defaults(func=_cmd_analyze_plan)

    gen = subparsers.add_parser("generate-plan", help="Generate a personalised training plan from a blueprint")
    gen.add_argument("--blueprint", "--blueprint-id", dest="blueprint", type=int, required=True,
                     help="Blueprint ID (1=L1, 2=L2)")
    gen.add_argument("--label", required=True, help="Athlete label, e.g. 'Eloy 2027 Ultra'")
    gen.add_argument("--weeks", type=int, default=18, help="Available weeks until race (default: 18)")
    gen.add_argument("--hours", "--target-hours", dest="hours", type=float, default=5.7,
                     help="Target average weekly hours (default: 5.7)")
    gen.add_argument("--ctl", type=float, default=0.0, help="Current CTL / fitness baseline (default: 0)")
    gen.add_argument("--max-long-run", type=float, default=4.0, dest="max_long_run", help="Cap on longest run in hours (default: 4.0)")
    gen.add_argument("--distance", type=float, default=50.0, help="Race distance in km (default: 50)")
    gen.add_argument("--long-run-day", default="Sun", choices=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
                     help="Preferred long-run day (default: Sun)")
    gen.add_argument("--max-sessions", type=int, help="Maximum scheduled workouts per week")
    gen.add_argument("--off-day", action="append", choices=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], default=[],
                     help="Day to keep free of scheduled workouts; may be supplied multiple times")
    gen.add_argument("--recovery", type=lambda x: x.lower() == "true", default=None, metavar="true|false",
                     help="Force recovery runs on/off (default: auto based on --hours)")
    gen.add_argument("--verbose", action="store_true", help="Print week-by-week summary")
    gen.set_defaults(func=_cmd_generate_plan)

    repair_fit = subparsers.add_parser(
        "repair-fit-hr-targets",
        help="Repair FIT workout_step HR targets to match step text zone labels",
    )
    repair_fit.add_argument("--input-dir", required=True, help="Directory containing original .fit files")
    repair_fit.add_argument("--output-dir", required=True, help="Destination directory for repaired .fit files")
    repair_fit.add_argument("--dry-run", action="store_true", help="Analyze only; do not write repaired FIT files")
    repair_fit.add_argument("--audit-csv", help="Optional CSV path to write per-step audit rows")
    repair_fit.set_defaults(func=_cmd_repair_fit_hr_targets)

    add_desc = subparsers.add_parser(
        "add-fit-descriptions",
        help="Embed workout descriptions into FIT files from a descriptions CSV",
    )
    add_desc.add_argument("--input-dir", required=True, help="Directory containing .fit files to enrich")
    add_desc.add_argument("--output-dir", required=True, help="Destination directory for enriched .fit files")
    add_desc.add_argument("--descriptions-csv", default="data/workout_descriptions.csv",
                          help="CSV with workout_code and description columns (default: data/workout_descriptions.csv)")
    add_desc.add_argument("--group-by-category", action="store_true",
                          help="Place enriched FIT files into category subfolders inferred from workout codes")
    add_desc.add_argument("--verbose", action="store_true", help="Print per-file results")
    add_desc.set_defaults(func=_cmd_add_fit_descriptions)

    return parser


def main() -> None:
    load_dotenv(override=True)
    parser = _build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
