"""Intervals.icu API helpers for plan_generator CLI.

Thin wrappers around ``intervals_icu_client.IntervalsClient`` that preserve
the module-level function signatures used by ``cli.py`` (athlete_id + api_key
as explicit arguments) so callers don't need to manage a client instance.
"""
from __future__ import annotations

import os

from intervals_icu_client import IntervalsClient, IntervalsAPIError  # noqa: F401


def get_api_key() -> str | None:
    return os.getenv("INTERVALS_API_KEY") or None


def get_athlete_id() -> str | None:
    return os.getenv("INTERVALS_ATHLETE_ID") or None


def _client(athlete_id: str, api_key: str) -> IntervalsClient:
    return IntervalsClient(athlete_id=athlete_id, api_key=api_key)


def list_workouts(athlete_id: str, api_key: str) -> list[dict]:
    return _client(athlete_id, api_key).get_workouts()


def get_workout(athlete_id: str, api_key: str, workout_id: str | int) -> dict:
    return _client(athlete_id, api_key).get_workout(workout_id)


def create_events_bulk(
    athlete_id: str,
    api_key: str,
    events: list[dict],
    *,
    upsert: bool = True,
    update_plan_applied: bool = False,
) -> list[dict]:
    return _client(athlete_id, api_key).create_events_bulk(
        events, upsert=upsert, update_plan_applied=update_plan_applied,
    )


def delete_events_bulk(athlete_id: str, api_key: str, external_ids: list[str]) -> dict:
    return _client(athlete_id, api_key).delete_events_bulk(external_ids)


def list_events(athlete_id: str, api_key: str, oldest: str, newest: str, category: str | None = None) -> list[dict]:
    return _client(athlete_id, api_key).get_events(oldest, newest, category=category)


def delete_event(athlete_id: str, api_key: str, event_id: int | str) -> dict:
    return _client(athlete_id, api_key).delete_event(event_id)

