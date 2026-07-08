from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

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

    analyze_plan = subparsers.add_parser("analyze-plan", help="Analyze a source 80/20 plan to learn weekly templates")
    analyze_plan.add_argument("--plan", required=True, help="Path to source plan file (CSV format)")
    analyze_plan.add_argument("--name", help="Plan name (default: filename stem)")
    analyze_plan.add_argument("--verbose", action="store_true", help="Show weekly summary")
    analyze_plan.set_defaults(func=_cmd_analyze_plan)

    gen = subparsers.add_parser("generate-plan", help="Generate a personalised training plan from a blueprint")
    gen.add_argument("--blueprint", type=int, required=True, help="Blueprint ID (1=L1, 2=L2)")
    gen.add_argument("--label", required=True, help="Athlete label, e.g. 'Eloy 2027 Ultra'")
    gen.add_argument("--weeks", type=int, default=18, help="Available weeks until race (default: 18)")
    gen.add_argument("--hours", type=float, default=5.7, help="Target average weekly hours (default: 5.7)")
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
