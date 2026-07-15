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

.PHONY: help init-db import-workouts analyze-sources generate export-plan-json export-plan-csv export-plan-ics export-plan-workout-files export-library quality-report pipeline

help:
	@printf '%s\n' \
	  'Targets:' \
	  '  make init-db' \
	  '  make import-workouts WORKOUT_ZIP=data/workouts_from_levels.zip' \
	  '  make analyze-sources PLAN_L1=data/level1.json PLAN_L2=data/level2.json' \
	  '  make generate BLUEPRINT_ID=4 LABEL="Eloy 2027 Ultra 50K"' \
	  '  make export-plan-json' \
	  '  make export-plan-csv' \
	  '  make export-plan-ics' \
	  '  make export-plan-workout-files WORKOUT_FIT_ZIP=/path/to/workouts.zip START_DATE=2026-07-13' \
	  '  make export-library' \
	  '  make quality-report' \
	  '  make pipeline'

init-db:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) init-db

import-workouts:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) import-workouts --zip $(WORKOUT_ZIP)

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

export-library:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) export-csv --output exports/workout_library.csv

quality-report:
	$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) quality-report --limit $(QUALITY_LIMIT) --output exports/quality_unknowns.csv

pipeline: init-db import-workouts analyze-sources generate export-plan-json export-plan-csv export-plan-ics export-library quality-report