# 80/20 Plan Generator

Reusable training-plan generator focused on reverse-engineering official 80/20 workout libraries and producing new plans from structured rules.

## Scope

This repository is responsible for:

- Workout library ingestion from source ZIP files
- Isolated Postgres schema for planning data
- Reverse-engineering source plans into structured templates
- Generating new plans from reusable rules
- Exporting plans to downstream tools

This repository is not responsible for chatbot runtime, injury workflows, or Telegram delivery.

## Requirements

- Python 3.10+
- Postgres or Supabase Postgres
- `.env` file with database connection

## Environment

```env
SUPABASE_DB_URI=postgresql://...
SUPABASE_POOLER_DB_URI=postgresql://...
PLAN_GEN_SCHEMA=plan_gen
```

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

### One-Command Workflow

Run the full workflow with defaults from this repo:

```bash
make pipeline
```

Useful overrides:

```bash
make generate BLUEPRINT_ID=4 LABEL="Eloy 2027 Ultra 50K" HOURS=7.0 CTL=42
make pipeline WORKOUT_ZIP=/path/to/workouts.zip PLAN_L1=/path/to/level1.json PLAN_L2=/path/to/level2.json
```

Example athlete-specific generation constraints:

```bash
python -m plan_generator.cli generate-plan --blueprint 4 --label "Eloy 2027 Ultra 50K" --hours 7.0 --ctl 42 --long-run-day Sat --max-sessions 5
```

Keep specific days free of scheduled workouts:

```bash
python -m plan_generator.cli generate-plan --blueprint 4 --label "Eloy 2027 Ultra 50K" --long-run-day Sat --max-sessions 5 --off-day Wed --off-day Fri
```

### Phase 1: Build Workout Library

Initialize schema:

```bash
python -m plan_generator.cli init-db
```

Import workouts from ZIP files:

```bash
python -m plan_generator.cli import-workouts --zip /path/to/zip1.zip /path/to/zip2.zip
```

Show workout summary:

```bash
python -m plan_generator.cli summary
```

Export the workout library to CSV:

```bash
python -m plan_generator.cli export-csv --output exports/workout_library.csv
```

Show import quality diagnostics and export unresolved rows:

```bash
python -m plan_generator.cli quality-report --limit 10 --output exports/quality_unknowns.csv
```

Export a generated plan instance to JSON:

```bash
python -m plan_generator.cli export-plan-json --instance-id 2 --output exports/plan_instance_2.json
```

Include workouts grouped by week in the JSON payload:

```bash
python -m plan_generator.cli export-plan-json --instance-id 2 --grouped --output exports/plan_instance_2_grouped.json
```

Export a generated plan instance to CSV:

```bash
python -m plan_generator.cli export-plan-csv --instance-id 2 --output exports/plan_instance_2.csv
```

Export a generated plan instance to iCalendar (Intervals.icu-friendly calendar import):

```bash
python -m plan_generator.cli export-plan-ics --instance-id 2 --start-date 2026-07-13 --output exports/plan_instance_2.ics
```

If `--start-date` is omitted, week 1 starts on the Monday of the plan instance `created_at` week.

To enrich event descriptions with workout details and text prescriptions:

```bash
python -m plan_generator.cli export-plan-ics \
	--instance-id 2 \
	--start-date 2026-07-13 \
	--workout-library-csv exports/workout_library.csv \
	--workout-text-zip data/workouts_from_levels.zip \
	--output exports/plan_instance_2.ics
```

Export fully structured FIT workout objects plus a dated schedule manifest:

```bash
python -m plan_generator.cli export-plan-workout-files \
	--instance-id 2 \
	--start-date 2026-07-13 \
	--workout-fit-zip /path/to/workouts.zip \
	--workout-library-csv exports/workout_library.csv \
	--output-dir exports/plan_instance_2_workout_files
```

This creates:
- `workouts/*.fit` — unique structured workout objects suitable for device/workout-library import.
- `schedule_manifest.csv` — date-by-date mapping of plan sessions to workout files.
- `missing_workouts.csv` — any sessions that could not be resolved to a FIT source.

If `--instance-id` is omitted, the latest generated plan instance is exported.

### Phase 2: Analyze Source Plans

Analyze a source 80/20 plan to learn weekly templates and progression patterns:

```bash
python -m plan_generator.cli analyze-plan --plan /path/to/official_plan.csv --verbose
```

**Plan CSV format** (minimal example):

```
Week,Day,Workout,Name
1,Mon,RCV-1,Critical Velocity
1,Wed,RF-2,Foundation
1,Sat,LR-1,Long Run
2,Mon,RCV-2,Critical Velocity
2,Wed,RF-3,Foundation
2,Fri,T-1,Tempo
2,Sat,LR-2,Long Run
```

The analyzer will:
1. Map workout identifiers to the imported library
2. Extract weekly structures, phases, and progressions
3. Store templates in the database for later plan generation

## Implementation Status

**Phase 1 – Workout Library (✓ Complete)**
- Create isolated DB schema and tables ✅
- Import workout metadata from ZIP files ✅
- Handle nested ZIPs and binary FIT files ✅
- Summarize the imported workout library ✅
- Export library to CSV ✅

**Phase 2 – Reverse-engineer Plans (✓ In Progress)**
- Analyze source plans to extract weekly templates ✅
- Learn progression patterns and phase structure ✅
- Map workouts to library UIDs ✅
- Store blueprints for future generation ✅

**Phase 3 – Plan Generation (Planned)**
- Build a rules engine for adaptive 8/10/12/16-week plans
- CSV, Markdown, PDF exports
- Intervals.icu and TrainingPeaks format support

## Current Data Model

**workout_library** — indexed by `workout_uid`

```
workout_uid | workout_name | workout_type | intensity | purpose | source_zip | source_file
```

**plan_blueprints** — stores analyzed plans

```
id | blueprint_name | total_weeks | created_at
```

**weekly_templates** — learned weekly structures

```
id | blueprint_id | week_number | phase_name | target_hours | key_focus | is_recovery
```
