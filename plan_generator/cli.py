from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from dotenv import load_dotenv

from .config import get_db_uri, get_plan_schema
from .db import PlanGeneratorDB
from .plan_analyzer import analyze_source_plan_csv, analyze_source_plan_json
from .plan_engine import generate_plan
from .schema import ensure_schema
from .workout_library import fetch_workout_library_rows, import_workouts_from_zip, summarize_workout_library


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
