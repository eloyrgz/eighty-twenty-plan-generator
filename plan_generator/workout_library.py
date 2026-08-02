from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from .db import PlanGeneratorDB

ZONE_REGEX = re.compile(r"Z[1-5](?:\s*[-/]\s*Z[1-5])?", re.IGNORECASE)
TSS_REGEX = re.compile(r"\bTSS\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)\b", re.IGNORECASE)
MIN_REGEX = re.compile(r"\b([0-9]{1,4}(?:\.[0-9]+)?)\s*min\b", re.IGNORECASE)
SEC_REGEX = re.compile(r"\bDuration\s*=\s*\"?([0-9]{1,6})\"?", re.IGNORECASE)

TYPE_KEYWORDS = {
    "foundation": "Foundation",
    "recovery": "Recovery",
    "cv": "CV",
    "critical velocity": "CV",
    "cruise": "Cruise",
    "hill": "Hills",
    "strength": "Strength",
    "tempo": "Tempo",
    "threshold": "Threshold",
    "long run": "Long Run",
    "endurance": "Endurance",
    "interval": "Intervals",
}

TYPE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(rre\d*|recovery)\b", re.IGNORECASE), "Recovery"),
    (re.compile(r"\b(rf\d+|foundation)\b", re.IGNORECASE), "Foundation"),
    (re.compile(r"\b(er\d+|rl\d+|rlms|rlff\d+|rld\d+|endurance|long\s*run)\b", re.IGNORECASE), "Endurance"),
    (re.compile(r"\b(rd\d+|depletion)\b", re.IGNORECASE), "Depletion"),
    (re.compile(r"\b(ran\d+|anaerobic\s*intervals?)\b", re.IGNORECASE), "Intervals"),
    (re.compile(r"\b(r10k\d*|10k\s*pace\s*intervals?)\b", re.IGNORECASE), "Intervals"),
    (re.compile(r"\b(r5k\d*|5k\s*pace\s*intervals?)\b", re.IGNORECASE), "Intervals"),
    (re.compile(r"\b(ra\d+|rae\d+|accelerations?|aerobic\s*intervals?)\b", re.IGNORECASE), "Intervals"),
    (re.compile(r"\b(rsp\d+|rlsp\d+|speed\s*play|vo2max\s*/?\s*speed)\b", re.IGNORECASE), "Variable-Int"),
    (re.compile(r"\b(rff\d+|fast\s*finish)\b", re.IGNORECASE), "Fast Finish"),
    (re.compile(r"\b(rfr\d+|fartlek)\b", re.IGNORECASE), "Fartlek"),
    (re.compile(r"\b(rpi\d*|progression\s*intervals)\b", re.IGNORECASE), "Progression Intervals"),
    (re.compile(r"\b(rp\d+|progression)\b", re.IGNORECASE), "Progression"),
    (re.compile(r"\b(rcv\d*|critical\s*velocity|cv)\b", re.IGNORECASE), "CV"),
    (re.compile(r"\b(rci\d*|rcl\d*|cruise\s*intervals?)\b", re.IGNORECASE), "Cruise"),
    (re.compile(r"\b(rhr\d+|hill)\b", re.IGNORECASE), "Hills"),
    (re.compile(r"\b(rt\d+|rta\d+|tempo|taper)\b", re.IGNORECASE), "Tempo"),
    (re.compile(r"\b(rss\d*|steady\s*state)\b", re.IGNORECASE), "Steady State"),
    (re.compile(r"\b(rmp\d+|marathon\s*pace)\b", re.IGNORECASE), "Marathon Pace"),
    (re.compile(r"\b(rli\d*|rmi\d*|lactate\s*intervals?|mixed\s*intervals?)\b", re.IGNORECASE), "Over-Under/LI"),
    (re.compile(r"\b(rsi\d*|short\s*intervals?)\b", re.IGNORECASE), "Intervals"),
    (re.compile(r"\b(rs\d+|strength)\b", re.IGNORECASE), "Strength"),
    (re.compile(r"\b(rd\d+|depletion)\b", re.IGNORECASE), "Depletion"),
    (re.compile(r"\b(our\d*|over\s*/?\s*under|lir\d*)\b", re.IGNORECASE), "Over-Under/LI"),
    (re.compile(r"\b(rdi\d*|descending)\b", re.IGNORECASE), "Descending-Int"),
    (re.compile(r"\b(rvi\d*|variable)\b", re.IGNORECASE), "Variable-Int"),
]

PURPOSE_BY_TYPE = {
    "Foundation": "Aerobic development",
    "Recovery": "Recovery and low stress",
    "CV": "VO2max and top-end aerobic power",
    "Cruise": "Lactate clearance and threshold support",
    "Hills": "Strength endurance and climbing economy",
    "Strength": "Neuromuscular strength and resilience",
    "Tempo": "Sustainable race-pace efficiency",
    "Threshold": "Raise lactate threshold",
    "Long Run": "Endurance durability",
    "Endurance": "Aerobic durability",
    "Intervals": "Structured quality session",
    "Fartlek": "Aerobic power and pace variation",
    "Progression": "Finish strong and improve fatigue resistance",
    "Progression Intervals": "Controlled progression under load",
    "Fast Finish": "Late-race stamina and pacing control",
    "Steady State": "Sustained sub-threshold conditioning",
    "Over-Under/LI": "Lactate clearance under variable effort",
    "Marathon Pace": "Race-specific sustained pacing",
    "Accelerations": "Strides and neuromuscular turnover",
    "Variable-Int": "Variable-intensity speed and economy",
}


@dataclass
class WorkoutRecord:
    workout_uid: str
    source_zip: str
    source_file: str
    workout_name: str
    workout_type: str | None
    duration_minutes: float | None
    tss: float | None
    intensity: str | None
    purpose: str | None
    hr_zones: str | None
    metadata: dict
    raw_text: str


def _decode_bytes(raw: bytes) -> str:
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return raw.decode(encoding).replace("\x00", "")
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore").replace("\x00", "")


def _extract_name(text: str, fallback: str) -> str:
    name_match = re.search(r"<name>(.*?)</name>", text, re.IGNORECASE | re.DOTALL)
    if name_match:
        return re.sub(r"\s+", " ", name_match.group(1)).strip()

    first_line = text.strip().splitlines()[0] if text.strip() else ""
    if 2 <= len(first_line) <= 80:
        return first_line.strip()
    return fallback


def _extract_duration_minutes(text: str) -> float | None:
    minute_matches = [float(m) for m in MIN_REGEX.findall(text)]
    if minute_matches:
        return float(max(minute_matches))

    sec_matches = [int(m) for m in SEC_REGEX.findall(text)]
    if sec_matches:
        return round(sum(sec_matches) / 60.0, 2)

    try:
        root = ElementTree.fromstring(text)
        durations = []
        for elem in root.iter():
            duration = elem.attrib.get("Duration")
            if duration and duration.isdigit():
                durations.append(int(duration))
        if durations:
            return round(sum(durations) / 60.0, 2)
    except ElementTree.ParseError:
        return None
    return None


def _extract_hr_zones(text: str) -> str | None:
    zones = sorted({z.upper().replace(" ", "") for z in ZONE_REGEX.findall(text)})
    if not zones:
        return None
    return ", ".join(zones)


def _infer_type(name: str, text: str) -> str | None:
    candidate = f"{name} {text}"
    normalized = re.sub(r"[_\-]+", " ", candidate)
    normalized = re.sub(r"\s+", " ", normalized)

    for pattern, mapped in TYPE_PATTERNS:
        if pattern.search(normalized):
            return mapped

    lower_candidate = normalized.lower()
    for key, normalized_type in TYPE_KEYWORDS.items():
        if key in lower_candidate:
            return normalized_type
    return None


def _infer_intensity(workout_type: str | None, zones: str | None) -> str | None:
    if workout_type in {"Recovery", "Foundation", "Endurance", "Long Run"}:
        return "Low"
    if workout_type in {"CV", "Cruise", "Threshold", "Intervals", "Hills"}:
        return "Moderate-High"
    if zones and ("Z4" in zones or "Z5" in zones):
        return "Moderate-High"
    if zones:
        return "Low-Moderate"
    return None


def _infer_purpose(workout_type: str | None) -> str | None:
    if not workout_type:
        return None
    return PURPOSE_BY_TYPE.get(workout_type)


def _stable_uid(source_zip: str, source_file: str, workout_name: str) -> str:
    base = f"{source_zip}::{source_file}::{workout_name}".encode("utf-8")
    digest = hashlib.sha1(base).hexdigest()[:12]
    stem = re.sub(r"[^A-Za-z0-9]+", "-", workout_name).strip("-")[:30]
    return f"WK-{stem}-{digest}" if stem else f"WK-{digest}"


_FIT_DURATION_MIN_SEC: float = 60.0        # 1 min — discard obvious noise
_FIT_DURATION_MAX_SEC: float = 36_000.0   # 10 h — safe ceiling for ultras


def _to_seconds(value: object) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if hasattr(value, "total_seconds"):
        try:
            return float(value.total_seconds())
        except Exception:
            return None
    return None


def _fit_duration_plausible(seconds: float) -> bool:
    """Return True when *seconds* is within the realistic range for a training workout."""
    return _FIT_DURATION_MIN_SEC <= seconds <= _FIT_DURATION_MAX_SEC


def _step_duration_to_seconds(raw_value: object) -> float | None:
    """Decode a workout_step ``duration_time`` value to seconds.

    fitparse already applies the FIT profile's scale factor (1000) for this
    field, so the value it returns is already in seconds. If fitparse has
    resolved it to a timedelta instead, delegate to ``total_seconds()``.
    """
    if hasattr(raw_value, "total_seconds"):
        try:
            return float(raw_value.total_seconds())
        except Exception:
            return None
    if isinstance(raw_value, (int, float)):
        return float(raw_value)
    return None


def _fit_message_values(msg: object) -> dict[str, object]:
    values: dict[str, object] = {}
    try:
        for data in msg:
            name = getattr(data, "name", None)
            if name:
                values[str(name)] = getattr(data, "value", None)
    except Exception:
        return values
    return values


def _extract_fit_metadata(raw: bytes) -> dict[str, object]:
    """Best-effort FIT metadata extraction. Falls back silently on parse errors.

    Fallback order (all FIT-derived — no filename/code heuristics):
    1. ``session`` total_timer_time / total_elapsed_time
    2. ``lap``     total_timer_time aggregated
    3. ``workout_step`` duration_type=time (raw ms → seconds)
    4. ``record``  timestamp span (first→last)

    Values outside ``[_FIT_DURATION_MIN_SEC, _FIT_DURATION_MAX_SEC]`` are
    discarded to avoid propagating sensor noise or placeholder zeros.
    """
    try:
        from fitparse import FitFile
    except Exception:
        return {}

    try:
        fit_file = FitFile(io.BytesIO(raw))
        duration_seconds: float | None = None
        sport: str | None = None

        # --- Priority 1: session messages (completed-activity FIT files) --------
        for msg in fit_file.get_messages("session"):
            values = _fit_message_values(msg)
            for key in ("total_timer_time", "total_elapsed_time"):
                sec = _to_seconds(values.get(key))
                if sec and _fit_duration_plausible(sec):
                    duration_seconds = max(duration_seconds or 0.0, sec)
            if not sport and values.get("sport"):
                sport = str(values["sport"])

        # --- Priority 2: lap aggregation (activity files missing full session) --
        if duration_seconds is None:
            lap_total = 0.0
            found_laps = False
            for msg in fit_file.get_messages("lap"):
                values = _fit_message_values(msg)
                sec = _to_seconds(values.get("total_timer_time"))
                if sec and sec > 0:
                    lap_total += sec
                    found_laps = True
            if found_laps and _fit_duration_plausible(lap_total):
                duration_seconds = lap_total

        # --- Priority 3: workout_step (workout-template FIT files) ---------------
        if duration_seconds is None:
            step_total = 0.0
            found_steps = False
            for msg in fit_file.get_messages("workout_step"):
                values = _fit_message_values(msg)
                if str(values.get("duration_type") or "").lower() != "time":
                    continue
                sec = _step_duration_to_seconds(values.get("duration_time"))
                if sec and sec > 0:
                    step_total += sec
                    found_steps = True
            if found_steps and _fit_duration_plausible(step_total):
                duration_seconds = step_total

        # --- Priority 4: record timestamp span (last-resort for activity files) -
        if duration_seconds is None:
            timestamps: list[float] = []
            for msg in fit_file.get_messages("record"):
                values = _fit_message_values(msg)
                ts = values.get("timestamp")
                if ts is None:
                    continue
                if hasattr(ts, "timestamp"):   # datetime object
                    try:
                        timestamps.append(ts.timestamp())
                    except Exception:
                        pass
                elif isinstance(ts, (int, float)):
                    timestamps.append(float(ts))
            if len(timestamps) >= 2:
                span = max(timestamps) - min(timestamps)
                if _fit_duration_plausible(span):
                    duration_seconds = span

        return {
            "duration_minutes": round(duration_seconds / 60.0, 2) if duration_seconds else None,
            "sport": sport,
            "parser_mode": "fitparse",
        }
    except Exception:
        return {}


def _parse_zip_member(zip_name: str, member_name: str, raw: bytes) -> WorkoutRecord | None:
    lower_name = member_name.lower()
    if lower_name.endswith("/"):
        return None
    if not lower_name.endswith((".txt", ".zwo", ".json", ".xml", ".mrc", ".csv", ".fit")):
        return None

    if lower_name.endswith(".fit"):
        fallback_name = Path(member_name).stem.replace("_", " ").strip()
        fit_meta = _extract_fit_metadata(raw)
        fit_sport = str(fit_meta.get("sport") or "")
        workout_type = _infer_type(fallback_name, f"{member_name} {fit_sport}")
        purpose = _infer_purpose(workout_type)
        workout_uid = _stable_uid(zip_name, member_name, fallback_name)

        return WorkoutRecord(
            workout_uid=workout_uid,
            source_zip=zip_name,
            source_file=member_name,
            workout_name=fallback_name or member_name,
            workout_type=workout_type,
            duration_minutes=fit_meta.get("duration_minutes") if fit_meta else None,
            tss=None,
            intensity=_infer_intensity(workout_type, None),
            purpose=purpose,
            hr_zones=None,
            metadata={
                "byte_size": len(raw),
                "file_extension": ".fit",
                "parser_mode": fit_meta.get("parser_mode", "filename_only") if fit_meta else "filename_only",
                "fit_sport": fit_sport or None,
            },
            raw_text="",
        )

    text = _decode_bytes(raw)
    if not text.strip():
        return None

    fallback_name = Path(member_name).stem.replace("_", " ").strip()
    workout_name = _extract_name(text, fallback=fallback_name or member_name)
    duration_minutes = _extract_duration_minutes(text)

    tss_match = TSS_REGEX.search(text)
    tss = float(tss_match.group(1)) if tss_match else None

    hr_zones = _extract_hr_zones(text)
    workout_type = _infer_type(workout_name, text)
    intensity = _infer_intensity(workout_type, hr_zones)
    purpose = _infer_purpose(workout_type)
    workout_uid = _stable_uid(zip_name, member_name, workout_name)

    metadata = {
        "byte_size": len(raw),
        "file_extension": Path(member_name).suffix.lower(),
        "has_xml_name_tag": "<name>" in text.lower(),
    }

    return WorkoutRecord(
        workout_uid=workout_uid,
        source_zip=zip_name,
        source_file=member_name,
        workout_name=workout_name,
        workout_type=workout_type,
        duration_minutes=duration_minutes,
        tss=tss,
        intensity=intensity,
        purpose=purpose,
        hr_zones=hr_zones,
        metadata=metadata,
        raw_text=text[:12000],
    )


def _iter_workout_records(zip_name: str, zf: zipfile.ZipFile, prefix: str = ""):
    for member in zf.namelist():
        raw = zf.read(member)
        member_path = f"{prefix}{member}" if prefix else member

        if member.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw), "r") as nested_zip:
                yield from _iter_workout_records(zip_name, nested_zip, prefix=f"{member_path}::")
            continue

        rec = _parse_zip_member(zip_name, member_path, raw)
        if rec:
            yield rec


def import_workouts_from_zip(db: PlanGeneratorDB, schema: str, zip_path: Path) -> dict:
    """Parse one ZIP and upsert extracted workout metadata into workout_library."""
    inserted = 0
    parsed = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        for rec in _iter_workout_records(zip_path.name, zf):
            parsed += 1

            upsert_sql = f"""
            INSERT INTO {schema}.workout_library (
                workout_uid, source_zip, source_file, workout_name, workout_type,
                duration_minutes, tss, intensity, purpose, hr_zones, metadata, raw_text
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (workout_uid) DO UPDATE SET
                source_zip = EXCLUDED.source_zip,
                source_file = EXCLUDED.source_file,
                workout_name = EXCLUDED.workout_name,
                workout_type = EXCLUDED.workout_type,
                duration_minutes = EXCLUDED.duration_minutes,
                tss = EXCLUDED.tss,
                intensity = EXCLUDED.intensity,
                purpose = EXCLUDED.purpose,
                hr_zones = EXCLUDED.hr_zones,
                metadata = EXCLUDED.metadata,
                raw_text = EXCLUDED.raw_text;
            """
            db.execute(
                upsert_sql,
                (
                    rec.workout_uid,
                    rec.source_zip,
                    rec.source_file,
                    rec.workout_name,
                    rec.workout_type,
                    rec.duration_minutes,
                    rec.tss,
                    rec.intensity,
                    rec.purpose,
                    rec.hr_zones,
                    json.dumps(rec.metadata),
                    rec.raw_text,
                ),
            )
            inserted += 1

    return {
        "zip": str(zip_path),
        "parsed": parsed,
        "upserted": inserted,
    }


def summarize_workout_library(db: PlanGeneratorDB, schema: str) -> list[tuple]:
    sql = f"""
    SELECT
        COALESCE(workout_type, 'Unknown') AS workout_type,
        COUNT(*) AS workouts,
        ROUND(AVG(duration_minutes)::numeric, 1) AS avg_minutes
    FROM {schema}.workout_library
    GROUP BY 1
    ORDER BY workouts DESC;
    """
    return db.fetchall(sql)


def fetch_workout_library_rows(db: PlanGeneratorDB, schema: str) -> list[tuple]:
    sql = f"""
    SELECT
        workout_uid,
        workout_name,
        COALESCE(workout_type, 'Unknown') AS workout_type,
        duration_minutes,
        tss,
        intensity,
        purpose,
        hr_zones,
        source_zip,
        source_file
    FROM {schema}.workout_library
    ORDER BY workout_type, workout_name, workout_uid;
    """
    return db.fetchall(sql)


# ---------------------------------------------------------------------------
# Import from Intervals.icu API
# ---------------------------------------------------------------------------

def _extract_duration_from_workout_doc(doc: dict | None) -> float | None:
    """Sum step durations from an Intervals.icu workout_doc to get total minutes."""
    if not doc or not isinstance(doc, dict):
        return None
    steps = doc.get("steps")
    if not steps:
        return None

    def _step_seconds(step: dict) -> float:
        duration = step.get("duration", {})
        if isinstance(duration, dict):
            value = duration.get("value", 0)
            units = (duration.get("units") or "").lower()
            if units in ("min", "minutes"):
                return float(value) * 60
            elif units in ("sec", "seconds", "s"):
                return float(value)
            elif units == "km":
                return float(value) * 330  # ~5:30/km estimate
            elif units == "mi":
                return float(value) * 530
            elif value > 0:
                return float(value)
        elif isinstance(duration, (int, float)):
            return float(duration)
        return 0.0

    def _walk_steps(steps_list: list) -> float:
        secs = 0.0
        for step in steps_list:
            if not isinstance(step, dict):
                continue
            reps = step.get("reps", 1) or 1
            if "steps" in step:
                secs += reps * _walk_steps(step["steps"])
            else:
                secs += reps * _step_seconds(step)
        return secs

    total_seconds = _walk_steps(steps)
    if total_seconds > 0:
        return round(total_seconds / 60.0, 2)
    return None


def _workout_uid_from_intervals(workout: dict) -> str:
    """Generate a stable UID from an Intervals.icu library workout."""
    name = (workout.get("name") or "").strip()
    intervals_id = str(workout.get("id", ""))
    source = f"intervals.icu::folder:{workout.get('folder_id', '')}::{intervals_id}::{name}"
    digest = hashlib.sha1(source.encode("utf-8")).hexdigest()[:12]
    stem = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:30]
    return f"WK-{stem}-{digest}" if stem else f"WK-{digest}"


def import_workouts_from_intervals(
    db: PlanGeneratorDB,
    schema: str,
    workouts: list[dict],
    *,
    folder_id: int | None = None,
) -> dict:
    """Import workouts fetched from the Intervals.icu API into workout_library.

    Args:
        db: Database connection.
        schema: DB schema name.
        workouts: List of workout dicts from IntervalsClient.get_workouts().
        folder_id: If provided, only import workouts from this folder.

    Returns dict with counts: total, imported, skipped.
    """
    if folder_id is not None:
        workouts = [w for w in workouts if w.get("folder_id") == folder_id]

    imported = 0
    skipped = 0

    for workout in workouts:
        name = (workout.get("name") or "").strip()
        if not name:
            skipped += 1
            continue

        uid = _workout_uid_from_intervals(workout)
        intervals_id = workout.get("id")
        workout_doc = workout.get("workout_doc")

        # Duration: prefer moving_time from API, fall back to workout_doc parsing
        moving_time = workout.get("moving_time")
        if moving_time and moving_time > 0:
            duration_minutes = round(moving_time / 60.0, 2)
        else:
            duration_minutes = _extract_duration_from_workout_doc(workout_doc)

        # Infer type from normalized name
        workout_type = _infer_type(name, "")
        intensity = _infer_intensity(workout_type, None)
        purpose = _infer_purpose(workout_type)

        # Store Intervals.icu metadata
        metadata = {
            "intervals_id": intervals_id,
            "folder_id": workout.get("folder_id"),
            "source": "intervals_api",
        }
        if workout.get("category"):
            metadata["category"] = workout["category"]

        source_zip = f"intervals.icu/folder/{folder_id or workout.get('folder_id', 'unknown')}"
        source_file = f"workout_{intervals_id}"

        description = workout.get("description") or ""

        upsert_sql = f"""
        INSERT INTO {schema}.workout_library (
            workout_uid, source_zip, source_file, workout_name, workout_type,
            duration_minutes, tss, intensity, purpose, hr_zones, metadata, raw_text
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
        ON CONFLICT (workout_uid) DO UPDATE SET
            source_zip = EXCLUDED.source_zip,
            source_file = EXCLUDED.source_file,
            workout_name = EXCLUDED.workout_name,
            workout_type = EXCLUDED.workout_type,
            duration_minutes = EXCLUDED.duration_minutes,
            tss = EXCLUDED.tss,
            intensity = EXCLUDED.intensity,
            purpose = EXCLUDED.purpose,
            hr_zones = EXCLUDED.hr_zones,
            metadata = EXCLUDED.metadata,
            raw_text = EXCLUDED.raw_text;
        """
        db.execute(
            upsert_sql,
            (
                uid,
                source_zip,
                source_file,
                name,
                workout_type,
                duration_minutes,
                None,  # tss
                intensity,
                purpose,
                None,  # hr_zones
                json.dumps(metadata),
                description,
            ),
        )
        imported += 1

    return {
        "total": len(workouts) + skipped,
        "imported": imported,
        "skipped": skipped,
        "folder_id": folder_id,
    }
