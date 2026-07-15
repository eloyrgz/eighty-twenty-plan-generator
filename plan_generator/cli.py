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


def _resolve_start_date(raw_start_date: str | None, created_at_value: object) -> date:
    if raw_start_date:
        return date.fromisoformat(raw_start_date)

    created_raw = str(created_at_value)
    created_date = datetime.fromisoformat(created_raw).date()
    return created_date - timedelta(days=created_date.weekday())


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

    for week_number, day_name, workout_uid, notes, workout_name, workout_type, duration_minutes, intensity in workout_rows:
        base_day, extra_days = _parse_day_name(day_name)
        day_offset = (int(week_number) - 1) * 7 + _DAY_TO_INDEX[base_day] + extra_days
        event_date = start_date + timedelta(days=day_offset)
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

    uid_to_file: dict[str, str] = {}
    missing_rows: list[list[str]] = []
    manifest_rows: list[list[str]] = []

    for week_number, day_name, workout_uid, notes, workout_name, workout_type, duration_minutes, intensity in workout_rows:
        base_day, extra_days = _parse_day_name(day_name)
        day_offset = (int(week_number) - 1) * 7 + _DAY_TO_INDEX[base_day] + extra_days
        event_date = start_date + timedelta(days=day_offset)

        details = csv_details_by_uid.get(workout_uid, {})
        resolved_name = workout_name or details.get("workout_name") or workout_uid
        resolved_type = workout_type or details.get("workout_type") or ""
        resolved_intensity = intensity or details.get("intensity") or ""
        source_file = details.get("source_file") or ""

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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="80/20 Plan Generator CLI")
    parser.add_argument("--schema", default=get_plan_schema(), help="Target DB schema (default: PLAN_GEN_SCHEMA or plan_gen)")

    subparsers = parser.add_subparsers(dest="command", required=True)

    init_db = subparsers.add_parser("init-db", help="Create plan generator DB schema and tables")
    init_db.set_defaults(func=_cmd_init_db)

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

    return parser


def main() -> None:
    load_dotenv(override=True)
    parser = _build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
