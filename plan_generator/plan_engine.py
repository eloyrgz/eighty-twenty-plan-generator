"""
Plan Generator Engine — Phase 3

Generates a personalised Ultra 50K training plan by:
1. Loading a source blueprint (L1 or L2) from the DB
2. Scaling weekly hours and long-run targets to the athlete's inputs
3. Selecting the best matching workout from the workout_library for each slot
4. Including Monday's native recovery slot (a genuine light run, not a
   synthetic extra day) whenever target_weekly_hours >= 6h, otherwise
   dropping it entirely for a true rest day
5. Storing the result in plan_instances / plan_instance_workouts
6. Validating the plan against multiple quality checks

Inputs (via generate_plan()):
    db                     PlanGeneratorDB
    schema                 str
    blueprint_id           int  — which source blueprint to scale from (1=L1, 2=L2)
    athlete_label          str  — free-text label, e.g. "Eloy 2027 race"
    available_weeks        int  — 10–22, defaults to 18
    target_hours           float — avg weekly hours (3.5–12.0)
    current_ctl            float — athlete's current CTL; used to skip base weeks
    max_long_run_h          float — cap on longest run in hours (default 4.0)
    include_recovery       bool — force Monday's recovery slot on/off; defaults
                                  to auto (on when target_hours >= 6.0)
    preferred_long_run_day str  — which day gets the "long" role (default "Sun")
    max_sessions           int | None — cap on sessions/week, dropping the
                                  lowest-priority slots first
    unavailable_days       list[str] | None — days to drop entirely (e.g. a
                                  real off-day); downgrades Monday's native
                                  "recovery" role to "foundation" if the
                                  configured off-day is a different day
    race_distance_km       float — target race distance (default 50)

Returns: dict with plan_instance_id, week summary, and validation results
"""
from __future__ import annotations

import math
import re
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db import PlanGeneratorDB

from .plan_validator import validate_plan

# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def generate_plan(
    db: "PlanGeneratorDB",
    schema: str,
    blueprint_id: int,
    athlete_label: str,
    available_weeks: int = 18,
    target_hours: float | None = None,
    current_ctl: float = 0.0,
    max_long_run_h: float = 4.0,
    include_recovery: bool | None = None,
    preferred_long_run_day: str = "Sun",
    max_sessions: int | None = None,
    unavailable_days: list[str] | None = None,
    race_distance_km: float = 50.0,
) -> dict:
    unavailable_days = [_normalize_day(day) for day in (unavailable_days or [])]

    # Load source weekly templates
    templates = _load_templates(db, schema, blueprint_id)
    if not templates:
        return {"status": "error", "reason": f"No weekly templates found for blueprint_id={blueprint_id}"}

    # Default target_hours to the blueprint's native average when not specified
    if target_hours is None:
        src_hours = [t.get("target_hours") for t in templates if t.get("target_hours")]
        target_hours = sum(src_hours) / len(src_hours) if src_hours else 5.7

    # Auto-decide recovery runs if caller didn't override
    if include_recovery is None:
        include_recovery = target_hours >= 6.0

    # Scale templates to match available_weeks
    scaled = _scale_weeks(templates, available_weeks)

    # Compute per-week target hours based on athlete volume
    weekly_targets = _compute_weekly_hours(scaled, target_hours)

    # Optionally skip initial base weeks if athlete has high CTL
    skip_weeks = _ctl_skip_count(current_ctl, scaled)

    # Load workout library
    library = _load_workout_library(db, schema)

    # Tracks how many times each role has been assigned a workout so far,
    # across ALL weeks. Used to rotate through the preferred workout types
    # for a role (see _select_week_workouts) instead of always picking the
    # first type in the preference list that happens to have library entries
    # — without this, a role whose "ideal" first-choice types (e.g. "CV") are
    # completely absent from the library will always fall through to the
    # SAME next type (e.g. "Tempo") for every single week.
    role_counters: dict[str, int] = {}

    # Create plan instance
    instance_id = _create_instance(
        db, schema,
        athlete_label=athlete_label,
        race_distance_km=race_distance_km,
        available_weeks=available_weeks,
        target_weekly_hours=target_hours,
        max_long_run_minutes=int(max_long_run_h * 60),
        constraints={
            "preferred_long_run_day": preferred_long_run_day,
            "max_sessions": max_sessions,
            "unavailable_days": unavailable_days,
            "include_recovery": include_recovery,
            "current_ctl": current_ctl,
        },
    )

    week_summaries = []
    for week_num, template in enumerate(scaled, start=1):
        if week_num <= skip_weeks:
            continue

        target_h = weekly_targets[week_num - 1]
        is_recovery = template.get("is_recovery", False)
        focus = template.get("key_focus", "")
        phase = template.get("phase_name", "Build")

        # Week progression (0.0 → 1.0) used to scale long run duration
        # progressively — shorter in early weeks, full length in peak weeks.
        total_weeks = len(scaled)
        week_progression = (week_num - 1) / max(total_weeks - 1, 1)

        # The final week is race week: drop the long run (race is on the
        # weekend) and keep only light Tue-Sat sessions.
        is_race_week = (week_num == total_weeks)

        workouts = _select_week_workouts(
            template=template,
            library=library,
            target_hours=target_h,
            is_recovery=is_recovery,
            max_long_run_h=max_long_run_h,
            include_recovery=include_recovery,
            preferred_long_run_day=preferred_long_run_day,
            max_sessions=max_sessions,
            unavailable_days=unavailable_days,
            role_counters=role_counters,
            week_progression=week_progression,
            is_race_week=is_race_week,
        )

        for day_name, workout_uid, notes in workouts:
            db.execute(
                f"""
                INSERT INTO {schema}.plan_instance_workouts
                    (plan_instance_id, week_number, day_name, workout_uid, notes)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (instance_id, week_num, day_name, workout_uid, notes),
            )

        # Persist this week's actual generated phase/target/recovery flag,
        # plus the SOURCE blueprint week_number it was resampled from by
        # _scale_weeks (template["week_number"] — not the same as this
        # loop's `week_num`, which is the generated week's sequential
        # position). Callers such as import-plan-to-intervals's weekly-note
        # matching need the source week number (data/weekly_notes.csv is
        # authored against the blueprint's native week sequence), not the
        # generated position or the blueprint's own looser phase_name
        # categorization.
        db.execute(
            f"""
            INSERT INTO {schema}.plan_instance_weeks
                (plan_instance_id, week_number, source_week_number, phase_name, target_hours, is_recovery)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (instance_id, week_num, template.get("week_number"), phase, target_h, is_recovery),
        )

        week_summaries.append({
            "week": week_num,
            "phase": phase,
            "target_hours": round(target_h, 1),
            "is_recovery": is_recovery,
            "workouts": len(workouts),
            "workout_ids": [w[1] for w in workouts],
        })

    # Validate the generated plan
    validation = validate_plan(db, schema, instance_id)

    return {
        "status": "ok",
        "plan_instance_id": instance_id,
        "athlete_label": athlete_label,
        "weeks_generated": len(week_summaries),
        "skip_base_weeks": skip_weeks,
        "summary": week_summaries,
        "validation": validation.to_dict(),
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _load_templates(db: "PlanGeneratorDB", schema: str, blueprint_id: int) -> list[dict]:
    rows = db.fetchall(
        f"""
        SELECT week_number, phase_name, target_hours, key_focus, is_recovery
        FROM {schema}.weekly_templates
        WHERE blueprint_id = %s
        ORDER BY week_number
        """,
        (blueprint_id,),
    )
    return [
        {
            "week_number": r[0],
            "phase_name": r[1],
            "target_hours": float(r[2]) if r[2] else None,
            "key_focus": r[3],
            "is_recovery": bool(r[4]),
        }
        for r in rows
    ]


def _scale_weeks(templates: list[dict], available_weeks: int) -> list[dict]:
    """
    Stretch or compress the template list to available_weeks.
    Strategy:
    - If shrinking: drop weeks from the early base proportionally, preserve taper.
    - If expanding: repeat mid-build weeks.
    """
    src_len = len(templates)
    if src_len == available_weeks:
        return list(templates)

    # Always preserve first 1 week (orientation) and last 2 weeks (taper)
    head = templates[:1]
    tail = templates[-2:]
    body = templates[1:-2]

    target_body = available_weeks - 3
    current_body = len(body)

    if target_body <= 0:
        # Degenerate: very short plan
        result = head + tail[:available_weeks - 1]
        return result[:available_weeks]

    if target_body == current_body:
        return list(templates)

    # Resample body using nearest-neighbour indices
    resampled_body = []
    for i in range(target_body):
        src_idx = round(i * (current_body - 1) / max(target_body - 1, 1))
        src_idx = min(src_idx, current_body - 1)
        resampled_body.append(body[src_idx])

    return head + resampled_body + tail


def _compute_weekly_hours(templates: list[dict], avg_target: float) -> list[float]:
    """
    Scale each week's hours so that the plan average matches avg_target.
    Preserves the load-shape of the template (recovery dips, peak weeks).
    """
    src_hours = [t.get("target_hours") or avg_target for t in templates]
    src_avg = sum(src_hours) / len(src_hours)
    if src_avg == 0:
        return [avg_target] * len(templates)
    ratio = avg_target / src_avg
    return [round(h * ratio, 2) for h in src_hours]


def _ctl_skip_count(current_ctl: float, templates: list[dict]) -> int:
    """
    If the athlete already has a high CTL, skip the early base weeks.
    CTL >= 40: skip 0 weeks (already fit enough to start the plan)
    CTL >= 55: skip 2 base weeks
    CTL >= 70: skip 4 base weeks
    Returns number of weeks to skip from the start.
    """
    if current_ctl >= 70:
        return 4
    if current_ctl >= 55:
        return 2
    return 0


def _load_workout_library(db: "PlanGeneratorDB", schema: str) -> dict[str, dict]:
    """
    Load the workout library keyed by workout_uid.
    Falls back to an empty dict if the library is empty — workouts will be
    referenced by their source plan uid instead.
    """
    rows = db.fetchall(
        f"""
        SELECT workout_uid, workout_name, workout_type,
               duration_minutes, intensity, purpose
        FROM {schema}.workout_library
        """,
    )
    return {
        r[0]: {
            "uid": r[0],
            "name": r[1],
            "type": _resolve_workout_type(r[1], r[2]),
            "duration_min": float(r[3]) if r[3] else None,
            "intensity": r[4],
            "purpose": r[5],
        }
        for r in rows
    }


def _create_instance(
    db: "PlanGeneratorDB",
    schema: str,
    *,
    athlete_label: str,
    race_distance_km: float,
    available_weeks: int,
    target_weekly_hours: float,
    max_long_run_minutes: int,
    constraints: dict,
) -> int:
    rows = db.fetchall(
        f"""
        INSERT INTO {schema}.plan_instances
            (athlete_label, race_distance_km, available_weeks,
               target_weekly_hours, max_long_run_minutes, constraints)
           VALUES (%s, %s, %s, %s, %s, %s::jsonb)
        RETURNING id
        """,
        (athlete_label, race_distance_km, available_weeks,
            target_weekly_hours, max_long_run_minutes, json.dumps(constraints)),
    )
    return rows[0][0]


# ---------------------------------------------------------------------------
# Workout slot selection
# ---------------------------------------------------------------------------

# Standard 80/20 week template: each entry is (day_name, role)
# role determines which workout type to slot in
_WEEK_SLOTS_NORMAL = [
    ("Mon", "recovery"),    # light recovery run (only when include_recovery); dropped
                             # entirely otherwise -> true rest day. Matches the real
                             # 8020 Endurance source plans: level1.json has ZERO Monday
                             # workouts across all weeks (always rest), level2.json has
                             # a 30min Recovery Run on Monday in most weeks and rest in
                             # the remainder — Monday is NEVER a hard "quality" day. If
                             # the athlete has an explicit rest day configured elsewhere
                             # (via --off-day) that isn't Monday, `_build_week_slots`
                             # downgrades this to "foundation" instead of doubling up on
                             # easy days (see the unavailable-days handling below).
    ("Tue", "quality"),      # CV / tempo / progression / fartlek / fast finish
    ("Wed", "foundation"),
    ("Thu", "foundation"),
    ("Fri", "quality"),      # hills / progression / descending / variable-intensity
    ("Sat", "foundation"),
    ("Sun", "long"),         # endurance run
]
# NOTE: the source data (data/level1.json, data/level2.json) shows Tue and Fri
# as the true hard/"quality" days each week (Thu is mostly Foundation), not Mon
# and Thu as this template previously assumed. Both quality slots share the
# same "quality" role/preference list (rather than a separate Fri-specific
# role) to keep selection logic simple; duration-matching plus the used_uids
# exclusion set already gives natural variety between the two sessions.

_WEEK_SLOTS_RECOVERY = [
    ("Mon", "recovery"),
    ("Tue", "quality"),      # matches real source data (data/level1.json): recovery
                             # weeks (e.g. week 6) still keep Tue as a genuine quality
                             # day (e.g. RFR43 Fartlek) — volume comes down via the
                             # week's lower target_hours, not by demoting quality days
                             # to Foundation. Previously "foundation" here caused
                             # recovery weeks to have 4/6 Foundation slots instead of
                             # the normal-week pattern of 3/6.
    ("Wed", "foundation"),
    ("Thu", "foundation"),
    ("Fri", "quality"),      # matches source (e.g. week 6: RP21 Progression Run) —
                             # previously "foundation" here, same over-Foundation issue.
    ("Sat", "foundation"),   # matches real source data (data/level1.json): every
                             # recovery/deload week (3,6,9,12,16,17,18) still has
                             # a Saturday Foundation Run, just at reduced weekly
                             # volume overall — Saturday was previously dropped
                             # entirely here, leaving an unintended rest day gap.
    ("Sun", "long_short"),   # shorter endurance run
]

# Race week: the final week before the race. Races are typically on the
# weekend, so the long run (normally Sun) is dropped entirely. The week
# has light workouts Tue-Sat to keep legs fresh, with Mon off.
# Matches the real 8020 source data (data/level2.json): last week has
# Tue Fartlek, Wed Foundation, Thu Foundation, Fri Fast Finish, Sat short
# Foundation — no Sunday workout (race day).
_WEEK_SLOTS_RACE = [
    ("Tue", "quality"),
    ("Wed", "foundation"),
    ("Thu", "foundation"),
    ("Fri", "quality"),
    ("Sat", "foundation"),
]

# Map roles to preferred workout types
_ROLE_TYPE_PREFS: dict[str, list[str]] = {
    "quality":       ["CV", "Cruise", "Tempo", "Steady State", "Progression", "Progression Intervals", "Fartlek", "Over-Under/LI", "Fast Finish", "Hills", "Marathon Pace", "Variable-Int", "Descending-Int", "Threshold", "Intervals"],
    "foundation":    ["Foundation"],
    "long":          ["Long Run", "Depletion", "Endurance", "Foundation"],
    "long_short":    ["Endurance", "Long Run", "Foundation"],
    "recovery":      ["Recovery"],
}

# Synthetic uids used when the library is empty (fallback to role labels)
_FALLBACK_UID = "placeholder:{role}"

# Workouts classified as "Endurance" type are a mix of two distinct source
# families that both feed into the same _resolve_workout_type() bucket:
#   - ER codes ("Endurance Run"): time/duration-based, e.g. "45m Zone 2" —
#     this is what the real 8020 source plans (data/level1.json,
#     data/level2.json) actually schedule on the long day (see e.g.
#     "ER5 (Endurance Run)", "ER007 Endurance Run" entries every Sunday).
#   - RL/RLMS/RLFF/RLSP/RLD codes ("Running Long"/fast-finish/speed-play
#     long variants): distance/km-based long runs — never used for the long
#     day in the original source plans.
# Long-day selection below prefers ER-style (time-based) candidates first to
# match the original plans, only falling back to RL-style (km-based) ones if
# no ER candidate is available.
_RUNNING_LONG_KM_CODE = re.compile(r"\b(rl\d+|rlms|rlff\d*|rlsp\d*|rld\d+)\b", re.IGNORECASE)


def _is_running_long_km_workout(name: str | None) -> bool:
    return bool(name and _RUNNING_LONG_KM_CODE.search(name))


def _select_week_workouts(
    template: dict,
    library: dict[str, dict],
    target_hours: float,
    is_recovery: bool,
    max_long_run_h: float,
    include_recovery: bool,
    preferred_long_run_day: str,
    max_sessions: int | None,
    unavailable_days: list[str] | None,
    role_counters: dict[str, int] | None = None,
    week_progression: float = 1.0,
    is_race_week: bool = False,
) -> list[tuple[str, str, str]]:
    """
    Returns list of (day_name, workout_uid, notes) for one training week.
    Picks workouts from the library if available; otherwise uses role-based
    placeholder uids so the schedule can still be inspected and later matched
    to real workouts.

    `role_counters` (optional, mutated in place) tracks how many times each
    role has been assigned across the WHOLE plan (not just this week) so the
    preferred-type rotation below can keep advancing week over week. Pass the
    same dict across repeated calls (one per week) to get real type variety;
    omit it (or pass a fresh dict) to always start the rotation from scratch.
    """
    if role_counters is None:
        role_counters = {}
    slots = _build_week_slots(
        is_recovery=is_recovery,
        is_race_week=is_race_week,
        preferred_long_run_day=preferred_long_run_day,
        max_sessions=max_sessions,
        include_recovery=include_recovery,
        unavailable_days=unavailable_days,
    )

    # Build a lookup of library workouts by type
    by_type: dict[str, list[dict]] = {}
    for w in library.values():
        t = w.get("type") or "Unknown"
        by_type.setdefault(t, []).append(w)

    # Compute per-role duration targets that sum to the week's budget.
    # Long run gets a progressive share (25%→35%), the remainder is split
    # among the other slots proportionally: quality gets ~2× foundation.
    budget_min = target_hours * 60
    long_run_pct = 0.25 + 0.10 * week_progression  # 25% → 35%
    long_run_target_min = min(
        max_long_run_h * 60,
        max(60.0, budget_min * long_run_pct),
    )

    # Count non-long slots to distribute remaining budget
    num_quality = sum(1 for _, role in slots if role == "quality")
    num_foundation = sum(1 for _, role in slots if role == "foundation")
    num_recovery_slots = sum(1 for _, role in slots if role == "recovery")
    num_long = sum(1 for _, role in slots if role == "long")
    num_long_short = sum(1 for _, role in slots if role == "long_short")

    remaining = budget_min
    if num_long:
        remaining -= long_run_target_min * num_long
    if num_long_short:
        long_short_target_min = min(long_run_target_min * 0.7, 120.0)
        remaining -= long_short_target_min * num_long_short
    else:
        long_short_target_min = 0.0

    # Quality slots get more share than foundation in normal weeks (2×),
    # but in recovery weeks they get equal share (1×) to keep intensity
    # sessions shorter — matching source plans where recovery-week quality
    # sessions are noticeably shorter than normal-week ones.
    quality_weight = 1.2 if is_recovery else 2.0
    weighted_slots = num_quality * quality_weight + num_foundation * 1.0 + num_recovery_slots * 0.6
    if weighted_slots > 0:
        unit = remaining / weighted_slots
        quality_target_min = max(35.0, unit * quality_weight)
        foundation_target_min = max(35.0, unit * 1.0)
        recovery_target_min = max(20.0, unit * 0.6)
    else:
        quality_target_min = max(35.0, budget_min * 0.14)
        foundation_target_min = max(35.0, budget_min * 0.11)
        recovery_target_min = max(20.0, budget_min * 0.08)

    def role_target_minutes(role_name: str) -> float:
        if role_name == "long":
            return long_run_target_min
        if role_name == "long_short":
            return min(long_run_target_min * 0.7, 120.0)
        if role_name == "quality":
            return quality_target_min
        if role_name == "recovery":
            return recovery_target_min
        return foundation_target_min

    result: list[tuple[str, str, str]] = []
    used_uids_quality: set[str] = set()  # Only prevent repeats for quality slots

    for day_name, role in slots:
        prefs = _ROLE_TYPE_PREFS.get(role, ["Foundation"])
        uid = None
        notes = ""

        # Rotate through whichever preferred types actually have entries in
        # the library, instead of always trying `prefs` in its fixed
        # priority order. Without this, a role whose "ideal" first-choice
        # types (e.g. "CV", "Progression", "Fartlek") are entirely absent
        # from the library would always fall through to the SAME next
        # available type (e.g. "Tempo") for every single week, since the
        # original loop stopped at the first type with any candidates.
        #
        # Long/long_short roles skip rotation: their variety comes from
        # different durations each week, and rotating into Foundation too
        # early causes severe duration undershoots (Foundation caps at 120m
        # while Endurance goes to 240m).
        available_types = [t for t in prefs if by_type.get(t)]
        if available_types and role not in ("long", "long_short"):
            offset = role_counters.get(role, 0) % len(available_types)
            ordered_types = available_types[offset:] + available_types[:offset]
            role_counters[role] = role_counters.get(role, 0) + 1
        else:
            ordered_types = available_types or prefs

        for pref_type in ordered_types:
            # Quality slots avoid repeats within the same week to ensure
            # workout variety; foundation/recovery/long slots allow repeats
            # (matching real source plans where the same foundation run is
            # used on Wed, Thu, and Sat).
            exclude = used_uids_quality if role == "quality" else set()
            candidates = [
                w for w in by_type.get(pref_type, [])
                if w["uid"] not in exclude
            ]
            if candidates:
                target_min = role_target_minutes(role)
                prefer_endurance_run = role in ("long", "long_short") and pref_type == "Endurance"

                # Pick the candidate whose duration is closest to role-specific
                # target. For the long-day "Endurance" pool, also deprioritize
                # km-based "Running Long" (RL/RLMS/RLFF/RLSP/RLD) workouts in
                # favor of time-based "Endurance Run" (ER) ones, matching how
                # the original 8020 source plans schedule the long day.
                #
                # For recovery weeks, prefer candidates at-or-below target so
                # total weekly duration stays below the preceding build week.
                def dist(w: dict) -> float:
                    d = w.get("duration_min") or target_min
                    penalty = 100000.0 if (
                        prefer_endurance_run and _is_running_long_km_workout(w.get("name"))
                    ) else 0.0
                    over_penalty = 50.0 if (is_recovery and d > target_min) else 0.0
                    return penalty + over_penalty + abs(d - target_min)

                candidates.sort(key=dist)

            if candidates:
                chosen = candidates[0]
                uid = chosen["uid"]
                if role == "quality":
                    used_uids_quality.add(uid)
                notes = f"{role}:{pref_type}"
                break

        if uid is None:
            uid = _FALLBACK_UID.format(role=role)
            notes = f"placeholder:{role}"

        result.append((day_name, uid, notes))

    # No weekly hour cap — the per-slot target allocation already distributes
    # the budget, and closest-match selection naturally lands near the target.
    # Capping would only swap/drop workouts downward, creating systematic
    # undershooting vs the source plan.

    return result


def _cap_weekly_duration(
    result: list[tuple[str, str, str]],
    library: dict[str, dict],
    by_type: dict[str, list[dict]],
    used_uids: set[str],
    budget_min: float,
) -> list[tuple[str, str, str]]:
    """
    If the total scheduled duration exceeds budget_min, swap lower-priority
    slots (foundation first, then recovery) to shorter alternatives from the
    library. If still over budget after swapping, drop the lowest-priority
    slots entirely. Long and quality slots are never touched.
    """
    def _workout_duration(uid: str) -> float:
        entry = library.get(uid)
        if entry:
            return entry.get("duration_min") or 0.0
        return 0.0

    total = sum(_workout_duration(uid) for _, uid, _ in result)
    if total <= budget_min:
        return result

    # Priority order for swapping/dropping: foundation slots first, then recovery
    swap_priority = ["foundation", "recovery"]

    # --- Phase 1: swap to shorter alternatives ---
    swappable = []
    for idx, (day_name, uid, notes) in enumerate(result):
        role = notes.split(":")[0] if ":" in notes else ""
        if role in swap_priority and not uid.startswith("placeholder:"):
            dur = _workout_duration(uid)
            swappable.append((idx, role, uid, dur))
    swappable.sort(key=lambda x: -x[3])  # longest first

    overshoot = total - budget_min

    for idx, role, current_uid, current_dur in swappable:
        if overshoot <= 0:
            break

        # Find a shorter alternative of the same type
        notes_str = result[idx][2]
        pref_type = notes_str.split(":", 1)[1] if ":" in notes_str else "Foundation"
        candidates = [
            w for w in by_type.get(pref_type, [])
            if w["uid"] not in used_uids
            and (w.get("duration_min") or 0) < current_dur
        ]
        if not candidates:
            continue

        # Pick the longest candidate that still saves time
        candidates.sort(key=lambda w: -(w.get("duration_min") or 0))
        chosen = None
        for c in candidates:
            c_dur = c.get("duration_min") or 0
            savings = current_dur - c_dur
            if savings > 0:
                chosen = c
                break

        if chosen:
            savings = current_dur - (chosen.get("duration_min") or 0)
            used_uids.discard(current_uid)
            used_uids.add(chosen["uid"])
            day_name = result[idx][0]
            result[idx] = (day_name, chosen["uid"], notes_str)
            overshoot -= savings

    # --- Phase 2: drop slots if still over budget ---
    if overshoot > 0:
        # Drop foundation slots (shortest duration first to minimize impact),
        # then recovery, until within budget. Never drop long/quality.
        droppable = []
        for idx, (day_name, uid, notes) in enumerate(result):
            role = notes.split(":")[0] if ":" in notes else ""
            if role in swap_priority:
                dur = _workout_duration(uid)
                droppable.append((idx, dur))
        droppable.sort(key=lambda x: x[1])  # shortest first (least impactful)

        indices_to_remove = set()
        for idx, dur in droppable:
            if overshoot <= 0:
                break
            indices_to_remove.add(idx)
            used_uids.discard(result[idx][1])
            overshoot -= dur

        if indices_to_remove:
            result = [r for i, r in enumerate(result) if i not in indices_to_remove]

    return result


_VALID_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _normalize_day(day_name: str) -> str:
    cleaned = (day_name or "Sun").strip().title()[:3]
    return cleaned if cleaned in _VALID_DAYS else "Sun"


def _choose_long_run_day(preferred_long_run_day: str, unavailable_days: set[str]) -> str:
    preferred = _normalize_day(preferred_long_run_day)
    if preferred not in unavailable_days:
        return preferred

    for candidate in ("Sun", "Sat", "Fri", "Mon", "Thu", "Wed", "Tue"):
        if candidate not in unavailable_days:
            return candidate
    return "Sun"


def _build_week_slots(
    *,
    is_recovery: bool,
    is_race_week: bool = False,
    preferred_long_run_day: str,
    max_sessions: int | None,
    include_recovery: bool,
    unavailable_days: list[str] | None,
) -> list[tuple[str, str]]:
    if is_race_week:
        slots = list(_WEEK_SLOTS_RACE)
    elif is_recovery:
        slots = list(_WEEK_SLOTS_RECOVERY)
    else:
        slots = list(_WEEK_SLOTS_NORMAL)

    long_role = "long_short" if is_recovery else "long"
    unavailable = {_normalize_day(day) for day in (unavailable_days or [])}
    preferred_day = _choose_long_run_day(preferred_long_run_day, unavailable)

    # If the athlete has configured an explicit rest day elsewhere (via
    # --off-day) that ISN'T Monday, Monday is no longer their true rest day —
    # stop forcing the templated "recovery" role onto it (that would otherwise
    # create a second easy day every week on top of their real configured
    # rest day); treat Monday as a normal foundation day instead. If no
    # explicit off-day is set, or Monday itself is one of them, Monday keeps
    # its natural recovery role (dropped entirely in the latter case by the
    # unavailable-day filter below).
    if unavailable and "Mon" not in unavailable:
        slots = [
            (day, "foundation" if role == "recovery" else role)
            for day, role in slots
        ]

    long_idx = next((idx for idx, (_, role) in enumerate(slots) if role == long_role), None)
    preferred_idx = next((idx for idx, (day, _) in enumerate(slots) if day == preferred_day), None)

    if long_idx is not None:
        if preferred_idx is not None and preferred_idx != long_idx:
            long_day, long_role_name = slots[long_idx]
            pref_day, pref_role = slots[preferred_idx]
            slots[long_idx] = (pref_day, long_role_name)
            slots[preferred_idx] = (long_day, pref_role)
        else:
            _, role_name = slots[long_idx]
            slots[long_idx] = (preferred_day, role_name)

    slots = [
        (day, role) for day, role in slots
        if day not in unavailable and not (role == "recovery" and not include_recovery)
    ]

    if max_sessions is not None:
        max_sessions = max(1, max_sessions)
        drop_priority = [
            ("Sat", "foundation"),
            ("Thu", "foundation"),
            ("Wed", "foundation"),
            ("Mon", "foundation"),
            ("Fri", "quality"),
            ("Tue", "quality"),
            ("Mon", "recovery"),
        ]
        while len(slots) > max_sessions:
            removed = False
            for candidate in drop_priority:
                if candidate in slots:
                    slots.remove(candidate)
                    removed = True
                    break
            if not removed:
                slots = slots[:max_sessions]
                break

    return slots


_NAME_TYPE_RULES: list[tuple[str, str]] = [
    (r"\b(rre|recovery)\b", "Recovery"),
    (r"\b(rf\d|rf0|rf2|foundation)\b", "Foundation"),
    (r"\b(er\d|endurance|long\s*run|depletion)\b", "Endurance"),
    (r"\b(rff|fast\s*finish)\b", "Fast Finish"),
    (r"\b(rfr|fartlek)\b", "Fartlek"),
    (r"\b(rpi|progression\s*intervals)\b", "Progression Intervals"),
    (r"\b(rp\d|progression)\b", "Progression"),
    (r"\b(rcv|critical\s*velocity|cv)\b", "CV"),
    (r"\b(rhr|hill)\b", "Hills"),
    (r"\b(rt\d|tempo)\b", "Tempo"),
    (r"\b(rss|steady\s*state)\b", "Steady State"),
    (r"\b(our|over\s*/?\s*under|lir)\b", "Over-Under/LI"),
    (r"\b(rdi|descending)\b", "Descending-Int"),
    (r"\b(rvi|variable)\b", "Variable-Int"),
]


def _resolve_workout_type(name: str | None, raw_type: str | None) -> str:
    if raw_type and raw_type != "Unknown":
        return raw_type

    label = (name or "").lower()
    for pattern, mapped in _NAME_TYPE_RULES:
        if re.search(pattern, label):
            return mapped

    return raw_type or "Unknown"
