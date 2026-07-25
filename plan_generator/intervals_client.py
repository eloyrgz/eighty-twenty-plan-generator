"""Minimal Intervals.icu API client.

Uses HTTP Basic auth with username "API_KEY" and password = the athlete's
Intervals.icu API key, per https://forum.intervals.icu/t/api-access-to-intervals-icu/609

Covers the read/write endpoints needed by this repo's CLI: listing/fetching
workouts (to auto-populate the intervals_workout_id/intervals_workout_url
mapping CSV) and creating/deleting calendar events (to push a generated plan
onto the athlete's Intervals.icu calendar and undo it later). No credentials
are logged or persisted anywhere other than the .env file the user manages
themselves.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request

INTERVALS_BASE_URL = "https://intervals.icu"

# Cloudflare in front of intervals.icu challenges/blocks requests from some
# client libraries' default user agents (e.g. Python-urllib) — send a
# browser-like UA per the API docs' "Cloudflare Note".
_USER_AGENT = (
    "Mozilla/5.0 (compatible; eighty-twenty-plan-generator/1.0; "
    "+https://github.com)"
)


class IntervalsAPIError(RuntimeError):
    """Raised for any Intervals.icu API request failure."""


def get_api_key() -> str | None:
    return os.getenv("INTERVALS_API_KEY") or None


def get_athlete_id() -> str | None:
    return os.getenv("INTERVALS_ATHLETE_ID") or None


def _auth_header(api_key: str) -> str:
    token = base64.b64encode(f"API_KEY:{api_key}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def list_workouts(athlete_id: str, api_key: str) -> list[dict]:
    """Return all workouts in the athlete's Intervals.icu library.

    GET /api/v1/athlete/{id}/workouts
    """
    return _request("GET", f"/api/v1/athlete/{athlete_id}/workouts", api_key)


def get_workout(athlete_id: str, api_key: str, workout_id: str | int) -> dict:
    """Return a single workout's full definition (name/type/description/moving_time/etc).

    GET /api/v1/athlete/{id}/workouts/{workoutId}
    """
    return _request("GET", f"/api/v1/athlete/{athlete_id}/workouts/{workout_id}", api_key)


def create_events_bulk(
    athlete_id: str,
    api_key: str,
    events: list[dict],
    *,
    upsert: bool = True,
    update_plan_applied: bool = False,
) -> list[dict]:
    """Create/update multiple calendar events (planned workouts) in one call.

    POST /api/v1/athlete/{id}/events/bulk
    `upsert=True` updates existing events with a matching external_id instead
    of creating duplicates, so this is safe to re-run.
    """
    query = f"upsert={'true' if upsert else 'false'}&updatePlanApplied={'true' if update_plan_applied else 'false'}"
    return _request(
        "POST",
        f"/api/v1/athlete/{athlete_id}/events/bulk?{query}",
        api_key,
        body=events,
    )


def delete_events_bulk(athlete_id: str, api_key: str, external_ids: list[str]) -> dict:
    """Delete events by external_id (only removes events this client created).

    PUT /api/v1/athlete/{id}/events/bulk-delete
    """
    body = [{"external_id": ext_id} for ext_id in external_ids]
    return _request("PUT", f"/api/v1/athlete/{athlete_id}/events/bulk-delete", api_key, body=body)


def list_events(athlete_id: str, api_key: str, oldest: str, newest: str, category: str | None = None) -> list[dict]:
    """Return calendar events (any category) in the given date range.

    GET /api/v1/athlete/{id}/events?oldest=YYYY-MM-DD&newest=YYYY-MM-DD
    """
    query = f"oldest={oldest}&newest={newest}"
    if category:
        query += f"&category={category}"
    return _request("GET", f"/api/v1/athlete/{athlete_id}/events?{query}", api_key)


def delete_event(athlete_id: str, api_key: str, event_id: int | str) -> dict:
    """Delete a single calendar event by its Intervals.icu event id.

    DELETE /api/v1/athlete/{id}/events/{eventId}
    Use this for events not created by this tool (no external_id to match on).
    """
    return _request("DELETE", f"/api/v1/athlete/{athlete_id}/events/{event_id}", api_key)


def _request(method: str, path: str, api_key: str, body: object = None) -> object:
    url = f"{INTERVALS_BASE_URL}{path}"
    headers = {
        "Authorization": _auth_header(api_key),
        "User-Agent": _USER_AGENT,
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore") if exc.fp else ""
        raise IntervalsAPIError(
            f"Intervals.icu API request failed: HTTP {exc.code} {exc.reason} — {detail[:300]}"
        ) from exc
    except urllib.error.URLError as exc:
        raise IntervalsAPIError(f"Intervals.icu API request failed: {exc.reason}") from exc

    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IntervalsAPIError("Intervals.icu API returned invalid JSON") from exc

