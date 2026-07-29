PYTHON ?= python

SCHEMA ?= plan_gen
WORKOUT_ZIP ?= data/workouts_from_levels.zip
PLAN_L1 ?= data/level1.json
PLAN_L2 ?= data/level2.json
PLAN_L1_NAME ?= L1-Ultra50K-2026
PLAN_L2_NAME ?= L2-Ultra50K-2024
BLUEPRINT_ID ?= 4
LABEL ?= Eloy 2027 Ultra 50K
WEEKS ?= 18
HOURS ?= 7.0
CTL ?= 42
MAX_LONG_RUN ?= 4.0
DISTANCE ?= 50
QUALITY_LIMIT ?= 10
WORKOUT_FIT_ZIP ?=
START_DATE ?=
INTERVALS_MAPPING_CSV ?=
PLAN_INSTANCE_ID ?=
FIT_INPUT_DIR ?=
FIT_OUTPUT_DIR ?= exports/corrected_fit
FIT_AUDIT_CSV ?= exports/fit_hr_audit.csv

.PHONY: help init-db reset-db clean-exports import-workouts import-workouts-from-intervals analyze-sources generate export-plan-json export-plan-csv export-plan-ics export-plan-workout-files export-intervals-mapping-template export-plan-link-manifest import-plan-to-intervals repair-fit-hr-targets add-fit-descriptions export-library quality-report pipeline

help:
	@printf '%s\n' \
	  'Targets:' \
	  '  make init-db' \
	  '  make reset-db SCHEMA=plan_gen' \
	  '  make clean-exports' \
	  '  make import-workouts WORKOUT_ZIP=data/workouts_from_levels.zip' \
	  '  make import-workouts-from-intervals FOLDER_ID=897374' \
	  '  make analyze-sources PLAN_L1=data/level1.json PLAN_L2=data/level2.json' \
	  '  make generate BLUEPRINT_ID=4 LABEL="Eloy 2027 Ultra 50K"' \
	  '  make export-plan-json' \
	  '  make export-plan-csv' \
	  '  make export-plan-ics' \
	  '  make export-plan-workout-files WORKOUT_FIT_ZIP=/path/to/workouts.zip START_DATE=2026-07-13' \
	  '  make export-intervals-mapping-template PLAN_INSTANCE_ID=2' \
	  '  make export-plan-link-manifest INTERVALS_MAPPING_CSV=exports/intervals_workout_map.csv START_DATE=2026-07-13' \
	  '  make repair-fit-hr-targets FIT_INPUT_DIR=/path/to/fit_dir FIT_OUTPUT_DIR=exports/corrected_fit FIT_AUDIT_CSV=exports/fit_hr_audit.csv' \
	  '  make add-fit-descriptions FIT_INPUT_DIR=exports/corrected_fit FIT_OUTPUT_DIR=exports/enriched_fit' \
	  '  make import-plan-to-intervals PLAN_INSTANCE_ID=2 INTERVALS_MAPPING_CSV=exports/plan_instance_2_link_manifest.csv (add APPLY=1 or UNDO=1)' \
	  '  make export-library' \
	  '  make quality-report' \
	  '  make pipeline'

init-db:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) init-db

reset-db:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) reset-db --yes

clean-exports:
	@find exports -maxdepth 1 -type f \
	  \( -name 'plan_instance_*' -o -name 'quality_unknowns.csv' -o -name 'unknown_workouts.csv' -o -name 'known_workouts.csv' -o -name 'workout_library.csv' \) \
	  -delete
	@find exports -maxdepth 1 -type d -name 'plan_instance_*_workout_files' -exec rm -rf {} +

import-workouts:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) import-workouts --zip $(WORKOUT_ZIP)

import-workouts-from-intervals:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) import-workouts-from-intervals $(if $(FOLDER_ID),--folder-id $(FOLDER_ID),)

analyze-sources:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) analyze-plan --plan $(PLAN_L1) --name $(PLAN_L1_NAME)
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) analyze-plan --plan $(PLAN_L2) --name $(PLAN_L2_NAME)

generate:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) generate-plan \
	  --blueprint $(BLUEPRINT_ID) \
	  --label "$(LABEL)" \
	  --weeks $(WEEKS) \
	  --hours $(HOURS) \
	  --ctl $(CTL) \
	  --max-long-run $(MAX_LONG_RUN) \
	  --distance $(DISTANCE)

export-plan-json:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-plan-json

export-plan-csv:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-plan-csv

export-plan-ics:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-plan-ics

export-plan-workout-files:
	@if [ -z "$(WORKOUT_FIT_ZIP)" ]; then echo "ERROR: set WORKOUT_FIT_ZIP=/path/to/workouts.zip"; exit 1; fi
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-plan-workout-files --workout-fit-zip $(WORKOUT_FIT_ZIP) $(if $(START_DATE),--start-date $(START_DATE),)

export-intervals-mapping-template:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-intervals-mapping-template $(if $(PLAN_INSTANCE_ID),--instance-id $(PLAN_INSTANCE_ID),)

export-plan-link-manifest:
	@if [ -z "$(INTERVALS_MAPPING_CSV)" ]; then echo "ERROR: set INTERVALS_MAPPING_CSV=exports/intervals_workout_map.csv"; exit 1; fi
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-plan-link-manifest --mapping-csv $(INTERVALS_MAPPING_CSV) --write-unmatched $(if $(START_DATE),--start-date $(START_DATE),)

repair-fit-hr-targets:
	@if [ -z "$(FIT_INPUT_DIR)" ]; then echo "ERROR: set FIT_INPUT_DIR=/path/to/fit_dir"; exit 1; fi
	$(PYTHON) -m plan_generator.cli repair-fit-hr-targets --input-dir $(FIT_INPUT_DIR) --output-dir $(FIT_OUTPUT_DIR) --audit-csv $(FIT_AUDIT_CSV)

add-fit-descriptions:
	@if [ -z "$(FIT_INPUT_DIR)" ]; then echo "ERROR: set FIT_INPUT_DIR=/path/to/fit_dir"; exit 1; fi
	$(PYTHON) -m plan_generator.cli add-fit-descriptions --input-dir $(FIT_INPUT_DIR) --output-dir $(FIT_OUTPUT_DIR) --descriptions-csv data/workout_descriptions.csv

import-plan-to-intervals:
	@if [ -z "$(INTERVALS_MAPPING_CSV)" ]; then echo "ERROR: set INTERVALS_MAPPING_CSV=exports/plan_instance_<id>_link_manifest.csv"; exit 1; fi
	@if [ -z "$(PLAN_INSTANCE_ID)" ]; then echo "ERROR: set PLAN_INSTANCE_ID=<id>"; exit 1; fi
	$(PYTHON) -m plan_generator.cli import-plan-to-intervals --instance-id $(PLAN_INSTANCE_ID) --manifest-csv $(INTERVALS_MAPPING_CSV) $(if $(APPLY),--apply,) $(if $(UNDO),--undo,)

export-library:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-csv --output exports/workout_library.csv

quality-report:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) quality-report --limit $(QUALITY_LIMIT) --output exports/quality_unknowns.csv

pipeline: init-db import-workouts analyze-sources generate export-plan-json export-plan-csv export-plan-ics export-library quality-report