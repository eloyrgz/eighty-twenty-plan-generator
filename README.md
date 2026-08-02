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

# Optional: only needed for --auto-match / import-plan-to-intervals / import-workouts-from-intervals
INTERVALS_API_KEY=your_api_key_here
INTERVALS_ATHLETE_ID=i12345

# Intervals.icu workout library folder to import from / match against.
# IMPORTANT: Without this, auto-match may pick workouts from wrong folders
# (e.g. W/watts-based instead of HR-based versions with the same code).
INTERVALS_WORKOUT_FOLDER_ID=897374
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

Start from a clean slate (drop/recreate schema + clear generated exports):

```bash
make reset-db
make clean-exports
```

Example athlete-specific generation constraints:

```bash
python -m plan_generator.cli generate-plan --blueprint 4 --label "Eloy 2027 Ultra 50K" --hours 7.0 --ctl 42 --long-run-day Sat --max-sessions 5
```

Keep specific days free of scheduled workouts:

```bash
python -m plan_generator.cli generate-plan --blueprint 4 --label "Eloy 2027 Ultra 50K" --long-run-day Sat --max-sessions 5 --off-day Wed --off-day Fri
```

#### Weekly day-role template and workout-type selection

The plan engine supports two modes, selected automatically based on whether
the blueprint has per-week slot data stored (populated during `analyze-plan`):

##### Hybrid Engine (preferred — requires re-analysis of source plan)

When `blueprint_week_slots` exist for the chosen blueprint, the engine uses the
**source plan's actual per-week workout assignments** instead of a fixed template.
This preserves the hand-curated workout-type progressions from the original 8020
plan (e.g. "week 5 Tue = Tempo, Fri = Descending-Int, Sun = Endurance Run").

**How it works:**
1. `_scale_weeks` resamples the blueprint's native weeks to `available_weeks`
   (same nearest-neighbour logic as before — preserves first week + last 2 taper weeks).
2. For each generated week, the engine looks up the **source week's actual slots**
   (day → workout type + duration) from `blueprint_week_slots`.
3. Duration scaling: `ratio = target_week_minutes / source_week_minutes`. Each
   slot's source duration is multiplied by this ratio.
4. Library matching: finds the workout of the **same type** with the closest
   duration to the scaled target from `workout_library`.
5. Athlete constraints (unavailable days, max sessions, preferred long-run day,
   include_recovery) are applied as filters/swaps on the source slots.

**Benefits over the legacy engine:**
- Workout types per day match the curated source plan exactly (no rotation artifacts).
- Progressive intensity comes from the source plan's built-in week-over-week
  type progression, not from algorithmic phase gates.
- Depletion runs, race-week patterns, and recovery-week quality sessions appear
  only where the source plan intended them.

**To enable:** Re-analyze the source plan JSON after `init-db`:
```bash
python -m plan_generator.cli analyze-plan --plan data/level1.json --name "L1-Ultra50K"
```

##### Legacy Engine (fallback — fixed template)

When no `blueprint_week_slots` exist (older blueprints or pre-analysis state),
the engine falls back to the fixed day→role template approach described below.

Each generated week is built from a fixed day -> role template (`plan_engine.py`,
`_WEEK_SLOTS_NORMAL` / `_WEEK_SLOTS_RECOVERY`), then each role is mapped to a
preferred list of `workout_library.workout_type` values (`_ROLE_TYPE_PREFS`).
These templates were reverse-engineered from the real source plans
(`data/level1.json`, `data/level2.json`), not invented — see the day-role
rationale comments directly above `_WEEK_SLOTS_NORMAL` in `plan_engine.py`.

**Normal (non-recovery) week — `_WEEK_SLOTS_NORMAL`:**

| Day | Role | Preferred workout types (in rotation order) |
|-----|------|----------------------------------------------|
| Mon | `recovery` (dropped entirely -> true rest day if `include_recovery` is off, or downgraded to `foundation` if a different `--off-day` is configured) | Recovery |
| Tue | `quality` (hard session) | CV, Cruise, Tempo, Steady State, Progression, Progression Intervals, Fartlek, Over-Under/LI, Fast Finish, Hills, Marathon Pace, Variable-Int, Descending-Int, Threshold, Intervals |
| Wed | `foundation` (easy) | Foundation |
| Thu | `foundation` (easy) | Foundation |
| Fri | `quality` (hard session, same role/pref list as Tue) | CV, Cruise, Tempo, Steady State, Progression, Progression Intervals, Fartlek, Over-Under/LI, Fast Finish, Hills, Marathon Pace, Variable-Int, Descending-Int, Threshold, Intervals |
| Sat | `foundation` (easy) | Foundation |
| Sun | `long` (moved to `--long-run-day` if set) | Long Run, Depletion, Endurance, Foundation |

**Recovery/deload week — `_WEEK_SLOTS_RECOVERY`** (used for weeks flagged
`is_recovery=true` in `weekly_templates`, i.e. lower-volume deload weeks):

| Day | Role | Preferred workout types (in rotation order) |
|-----|------|----------------------------------------------|
| Mon | `recovery` | Recovery |
| Tue | `foundation` | Foundation |
| Wed | `quality_light` (shorter/easier hard session) | Fartlek, Fast Finish, Progression Intervals, Steady State, Tempo, CV |
| Thu | `foundation` | Foundation |
| Fri | `foundation` | Foundation |
| Sat | `foundation` (added so deload weeks still get a Saturday session, matching every recovery week in the real source plans) | Foundation |
| Sun | `long_short` (moved to `--long-run-day` if set) | Endurance, Long Run, Foundation |

**Race week — `_WEEK_SLOTS_RACE`** (the final week of the plan; race is on
the weekend so the long run is dropped entirely):

| Day | Role | Preferred workout types |
|-----|------|-------------------------|
| Tue | `quality` | (same as normal quality) |
| Wed | `foundation` | Foundation |
| Thu | `foundation` | Foundation |
| Fri | `quality` | (same as normal quality) |
| Sat | `foundation` | Foundation |

**How a specific workout is chosen for a slot** (`_select_week_workouts`):
1. Take the role's preferred-type list above and filter to only the types
   that actually have entries in `workout_library` for this athlete's data
   (types with zero matching workouts, e.g. "CV" if none were imported, are
   skipped rather than silently blocking everything after them).
2. **Rotate** through that filtered list using a per-role counter that
   persists across the WHOLE plan (all weeks, not reset each week) — so a
   role's first pick this week becomes its second-choice fallback next week,
   etc. This gives real week-to-week variety instead of always defaulting to
   whichever type happens to be first in the priority list. Long/long_short
   roles skip rotation (their variety comes from different durations each week).
3. Within the chosen type, pick the workout whose duration is closest to a
   role-specific target derived from proportional budget allocation (see below),
   excluding any workout already used by a quality slot earlier in the SAME
   week. Foundation/recovery/long slots allow repeats, matching real source plans.
4. In recovery weeks, candidates above the target duration receive an extra
   penalty to prevent overshooting the reduced weekly budget.
5. If no candidate exists for any type in the rotated list (empty library),
   fall back to a synthetic `placeholder:{role}` uid so the schedule can
   still be inspected/matched later.

**Budget allocation per slot:**
- The week's total budget (`target_hours × 60 min`) is distributed proportionally.
- Long run gets a progressive share: 25% in week 1, ramping to 35% at peak.
- Remaining budget is split by weighted slots: quality gets ~2× the share of
  foundation (1.2× in recovery weeks to keep intensity sessions shorter);
  recovery slots get 0.6×.
- There is no post-hoc weekly cap — the per-slot allocation inherently
  distributes the budget, and closest-match selection lands near the target.

Other modifiers applied on top of the base template (`_build_week_slots`):
- `--long-run-day` swaps the `long`/`long_short` slot onto the requested day.
- `--off-day` removes that day's slot entirely; if the off-day isn't Monday,
  Monday's `recovery` role is downgraded to `foundation` instead of adding a
  second easy day on top of the athlete's real configured rest day.
- `--max-sessions` trims lowest-priority `foundation`/`quality` slots (in a
  fixed drop order: Sat, Thu, Wed, Mon foundation, then Fri/Tue quality) down
  to the requested session count per week.

### Phase 1: Build Workout Library

Phase 1 sets up and fills the workout catalog used later by plan analysis and generation.

Initialize schema (Postgres namespace):

```bash
python -m plan_generator.cli init-db
```

What this does in the background:
- Connects using `SUPABASE_DB_URI` from `.env`.
- Creates (or verifies) the schema named by `PLAN_GEN_SCHEMA` (default `plan_gen`).
- Creates required tables inside that schema (for example `workout_library`, `plan_blueprints`, `weekly_templates`, `plan_instances`, `plan_instance_workouts`).
- This is idempotent: running it again keeps existing data and only ensures required objects exist.

Import workouts from ZIP files:

```bash
python -m plan_generator.cli import-workouts --zip /path/to/zip1.zip /path/to/zip2.zip
```

What this does in the background:
- Opens each ZIP (including nested ZIP members).
- Parses supported workout files (`.fit`, `.txt`, `.zwo`, `.xml`, `.json`, `.mrc`, `.csv`).
- Extracts metadata such as workout name, inferred type, intensity, and any available duration/TSS.
- Generates a stable `workout_uid` and upserts into `plan_gen.workout_library`.
- Upsert means existing rows are updated if the same `workout_uid` appears again.

Import workouts from Intervals.icu library (API):

```bash
python -m plan_generator.cli import-workouts-from-intervals --folder-id 897374
```

What this does in the background:
- Fetches all library workouts from the Intervals.icu API using `INTERVALS_API_KEY` / `INTERVALS_ATHLETE_ID`.
- Filters to the specified `--folder-id` (or `INTERVALS_WORKOUT_FOLDER_ID` env var).
- Extracts duration from the workout document steps when available, or from `moving_time`.
- Infers workout type, intensity, and purpose from the workout name.
- Generates a stable `workout_uid` and upserts into `plan_gen.workout_library`.

Show workout summary:

```bash
python -m plan_generator.cli summary
```

What this does in the background:
- Aggregates `workout_library` by workout type.
- Prints count and average duration per type so you can quickly spot catalog balance.

Export the workout library to CSV:

```bash
python -m plan_generator.cli export-csv --output exports/workout_library.csv
```

What this does in the background:
- Reads all rows from `workout_library`.
- Writes a flat CSV with key fields (`workout_uid`, `workout_name`, `workout_type`, `source_zip`, `source_file`, etc.).
- This CSV is also used by downstream exports (`export-plan-ics`, `export-plan-workout-files`) for richer metadata and source-file mapping.

Show import quality diagnostics and export unresolved rows:

```bash
python -m plan_generator.cli quality-report --limit 10 --output exports/quality_unknowns.csv
```

What this does in the background:
- Computes health metrics (unknown workout types, missing duration/TSS, filename-only FIT parsing).
- Groups unknowns by detected code prefix to highlight parser gaps.
- Exports unresolved rows to CSV for cleanup or parser-rule updates.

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

For a schedule-first Intervals.icu workflow, you can skip FIT bundle export and use calendar import only:

```bash
python -m plan_generator.cli export-plan-ics \
	--instance-id 2 \
	--start-date 2026-07-13 \
	--output exports/plan_instance_2.ics
```

Export a link manifest that maps planned sessions to workouts you already uploaded in Intervals.icu:

First generate a starter mapping file from your planned workouts:

```bash
python -m plan_generator.cli export-intervals-mapping-template \
	--instance-id 2 \
	--output exports/intervals_workout_map.csv
```

To auto-fill `intervals_workout_id`/`intervals_workout_url` instead of looking them up by hand, generate an
API key in Intervals.icu at **Settings → Developer Settings**, then add it to `.env` (do not paste it in
chat/commits):

```
INTERVALS_API_KEY=your_api_key_here
INTERVALS_ATHLETE_ID=i12345
```

Then pass `--auto-match` — this calls `GET /api/v1/athlete/{id}/workouts` and matches each planned workout to
your Intervals.icu library by workout code/name:

```bash
python -m plan_generator.cli export-intervals-mapping-template \
	--instance-id 2 \
	--output exports/intervals_workout_map.csv \
	--auto-match
```

If your Intervals.icu library has duplicate/similar workout codes spread across multiple folders (e.g. old
imports, other plans), matching against your *entire* library can pick the wrong workout. Add `--folder-id`
to restrict matching to a single folder. Find the folder ID by opening any workout inside it in the web UI
(the URL is `https://intervals.icu/workout/{id}`, and the workout's `folder_id` field — visible via the API —
identifies its folder), or list all your workouts grouped by folder via the API to find it:

```bash
python -m plan_generator.cli export-intervals-mapping-template \
	--instance-id 2 \
	--output exports/intervals_workout_map.csv \
	--auto-match \
	--folder-id 897062
```

Rows that couldn't be matched automatically are left blank for manual fill-in. Once the CSV is complete,
export the dated linked schedule:

```bash
python -m plan_generator.cli export-plan-link-manifest \
	--instance-id 2 \
	--start-date 2026-07-13 \
	--mapping-csv exports/intervals_workout_map.csv \
	--write-unmatched \
	--output exports/plan_instance_2_link_manifest.csv
```

Expected mapping CSV columns:

```csv
workout_uid,workout_code,workout_name,intervals_workout_id,intervals_workout_url
WK-Running-Critical-Velocity-zip--44d04e9726d9,RCV5,Running Critical Velocity.zip::RCV005 Critical Velocity Run,123456,https://intervals.icu/workout/123456
```

Matching priority is `workout_uid` -> `workout_code` -> `workout_name`.

Output columns include schedule date plus mapped target fields:
- `date`, `week_number`, `day_name`, `workout_uid`, `workout_name`, `workout_code`
- `intervals_workout_id`, `intervals_workout_url`, `matched_by`
- sidecar unmatched CSV when `--write-unmatched` is enabled

Note on dates: every week is a fixed 7 calendar days. Monday is the recovery/rest slot (a light recovery
run when `include_recovery` is enabled, otherwise no session at all), matching the real 8020 Endurance
source plans — it is never a hard "quality" day and never a bolted-on extra day, so the plan's total span
is always exactly `available_weeks * 7` days with zero date collisions.

Finally, push the linked schedule onto your Intervals.icu calendar as real planned workouts (requires
`INTERVALS_API_KEY`/`INTERVALS_ATHLETE_ID` in `.env`, same as `--auto-match` above). Each calendar event
copies the name/description/duration from the matched Intervals.icu library workout. Run without `--apply`
first to preview what will be created:

```bash
python -m plan_generator.cli import-plan-to-intervals \
	--instance-id 2 \
	--manifest-csv exports/plan_instance_2_link_manifest.csv
```

Then add `--apply` to actually write the events:

```bash
python -m plan_generator.cli import-plan-to-intervals \
	--instance-id 2 \
	--manifest-csv exports/plan_instance_2_link_manifest.csv \
	--apply
```

The command is idempotent — re-running with `--apply` updates the same calendar events instead of creating
duplicates (matched via a stable `external_id` derived from `--instance-id` + workout + week/day). Rows with
no `intervals_workout_id` are skipped. To remove everything this command created:

```bash
python -m plan_generator.cli import-plan-to-intervals \
	--instance-id 2 \
	--manifest-csv exports/plan_instance_2_link_manifest.csv \
	--undo
```

### FIT Workout Repair & Description Enrichment (optional)

If your source FIT workout files have incorrect/zero heart-rate targets or repeat
counts (common in exported/rebuilt FIT files), this repo includes a two-step
FIT repair pipeline. Both steps depend on the `fit-tool` package (see
`requirements.txt`) in addition to `fitparse`.

Step 1 — repair heart-rate targets and duration scale on each step, inferring
the HR zone from step text (e.g. "Zone 3") and preserving any pre-existing
valid HR target when step text has no zone marker:

```bash
python -m plan_generator.cli repair-fit-hr-targets \
	--input-dir /path/to/original_fit_files \
	--output-dir exports/corrected_fit \
	--audit-csv exports/fit_hr_audit.csv
```

Add `--dry-run` to only print/audit intended changes without writing files.
`--audit-csv` writes one row per step with the original vs. inferred HR zone
and the action taken (`corrected_from_step_text`, `already_correct`, or
`no_text_zone`).

Step 2 — embed a category label into the FIT workout name (`"CODE - Category"`,
e.g. `RF10 - Running Foundation`) and repair invalid `0x` repeat-count markers
by parsing the true repeat count from a workout description CSV:

```bash
python -m plan_generator.cli add-fit-descriptions \
	--input-dir exports/corrected_fit \
	--output-dir exports/enriched_fit_by_category \
	--descriptions-csv data/workout_descriptions.csv \
	--group-by-category
```

`--descriptions-csv` expects `workout_code,description` columns keyed by the
FIT file's stem (e.g. `RF10`); codes with no matching row are skipped (not
enriched). Omit `--group-by-category` to keep the input directory's existing
layout instead of sorting output into per-category subfolders. Note:
Intervals.icu's FIT importer only renders its own computed step summary, not
arbitrary step text, so `description` text itself is not written into the
FIT — it is only used to backfill repeat counts. Re-importing the enriched
FIT files into your Intervals.icu workout library is a manual step via the
Intervals.icu website (no bulk workout-library upload API exists).

Both steps are also available as Makefile targets:

```bash
make repair-fit-hr-targets FIT_INPUT_DIR=/path/to/original_fit_files
make add-fit-descriptions FIT_INPUT_DIR=exports/corrected_fit FIT_OUTPUT_DIR=exports/enriched_fit
```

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

**Phase 2 – Reverse-engineer Plans (✓ Complete)**
- Analyze source plans to extract weekly templates ✅
- Learn progression patterns and phase structure ✅
- Map workouts to library UIDs ✅
- Store blueprints for future generation ✅

**Phase 3 – Plan Generation (✓ Complete)**
- Rules-based weekly generation engine with day-role templates, workout-type
  rotation, and configurable constraints (`--long-run-day`, `--off-day`,
  `--max-sessions`, `--hours`, `--ctl`, `--max-long-run`) ✅
- CSV, JSON, and iCalendar (.ics) exports ✅
- Structured FIT workout file export + schedule manifest ✅

**Phase 4 – Intervals.icu Integration & FIT Repair (✓ Complete)**
- Link-manifest workflow mapping generated plan sessions to existing
  Intervals.icu library workouts, with API-based auto-matching
  (`export-intervals-mapping-template --auto-match`) ✅
- Calendar event creation/undo directly against the Intervals.icu API
  (`import-plan-to-intervals`, idempotent via stable `external_id`) ✅
- FIT heart-rate-target repair and category/description enrichment pipeline
  (`repair-fit-hr-targets`, `add-fit-descriptions`) ✅

**Planned / not yet implemented**
- Markdown/PDF plan exports
- TrainingPeaks format support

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
