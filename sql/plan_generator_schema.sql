CREATE SCHEMA IF NOT EXISTS {schema};

CREATE TABLE IF NOT EXISTS {schema}.workout_library (
    id BIGSERIAL PRIMARY KEY,
    workout_uid TEXT UNIQUE NOT NULL,
    source_zip TEXT NOT NULL,
    source_file TEXT NOT NULL,
    workout_name TEXT NOT NULL,
    workout_type TEXT,
    duration_minutes NUMERIC(8,2),
    tss NUMERIC(8,2),
    intensity TEXT,
    purpose TEXT,
    hr_zones TEXT,
    metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    raw_text TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS {schema}.plan_blueprints (
    id BIGSERIAL PRIMARY KEY,
    blueprint_name TEXT NOT NULL,
    race_distance_km NUMERIC(8,2),
    total_weeks INTEGER NOT NULL,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS {schema}.weekly_templates (
    id BIGSERIAL PRIMARY KEY,
    blueprint_id BIGINT NOT NULL REFERENCES {schema}.plan_blueprints(id) ON DELETE CASCADE,
    week_number INTEGER NOT NULL,
    phase_name TEXT NOT NULL,
    target_hours NUMERIC(8,2),
    key_focus TEXT,
    is_recovery BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (blueprint_id, week_number)
);

CREATE TABLE IF NOT EXISTS {schema}.plan_instances (
    id BIGSERIAL PRIMARY KEY,
    athlete_label TEXT,
    race_distance_km NUMERIC(8,2),
    available_weeks INTEGER NOT NULL,
    target_weekly_hours NUMERIC(8,2),
    max_long_run_minutes INTEGER,
    constraints JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS {schema}.plan_instance_workouts (
    id BIGSERIAL PRIMARY KEY,
    plan_instance_id BIGINT NOT NULL REFERENCES {schema}.plan_instances(id) ON DELETE CASCADE,
    week_number INTEGER NOT NULL,
    day_name TEXT NOT NULL,
    workout_uid TEXT NOT NULL,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_{schema}_workout_type ON {schema}.workout_library(workout_type);
CREATE INDEX IF NOT EXISTS idx_{schema}_workout_name ON {schema}.workout_library(workout_name);
CREATE INDEX IF NOT EXISTS idx_{schema}_instance_week ON {schema}.plan_instance_workouts(plan_instance_id, week_number);

CREATE OR REPLACE FUNCTION {schema}.set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_{schema}_workout_updated_at ON {schema}.workout_library;
CREATE TRIGGER trg_{schema}_workout_updated_at
BEFORE UPDATE ON {schema}.workout_library
FOR EACH ROW EXECUTE FUNCTION {schema}.set_updated_at();
