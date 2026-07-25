from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path


FIT_WORKOUT_NAME_MAX_CHARS = 80
FIT_STEP_TEXT_MAX_CHARS = 240


@dataclass
class StepAuditRow:
    file_name: str
    step_index: int
    step_name: str
    original_target_type: str
    original_hr_zone: str
    inferred_hr_zone: str
    action: str


def infer_hr_zone_from_step_text(step_text: str | None) -> int | None:
    text = (step_text or "").upper()
    match = re.search(r"\bZ\s*([1-5])\s*HR\b", text)
    if match:
        return int(match.group(1))
    match = re.search(r"\bZONE\s*([1-5])\b", text)
    if match:
        return int(match.group(1))
    return None


def _has_original_heart_rate_target(step: dict) -> bool:
    """True when the source step already carries a heart-rate target.

    Used as a fallback for steps whose name/notes text doesn't contain a
    recognizable "Zone N" marker (e.g. "Warm-up", "Active", "Cooldown", or
    blank notes) but which still have a valid custom heart-rate range in the
    source FIT file. Without this fallback, such steps would be rebuilt with
    target_type=OPEN, silently discarding a perfectly valid HR target.
    """
    target_type = str(step.get("target_type") or "").lower()
    if target_type not in ("heart_rate", "1"):
        return False
    return (
        step.get("custom_target_heart_rate_low") is not None
        or step.get("custom_target_heart_rate_high") is not None
        or step.get("target_hr_zone") is not None
    )


def build_fit_workout_name(
    code: str,
    description: str,
    *,
    max_chars: int = FIT_WORKOUT_NAME_MAX_CHARS,
) -> str:
    """Build a FIT-safe workout name capped to Intervals.icu constraints."""
    code_clean = re.sub(r"\s+", " ", (code or "").strip()) or "Workout"
    description_clean = re.sub(r"\s+", " ", (description or "").strip())

    if max_chars <= 0:
        return ""

    if not description_clean:
        return code_clean[:max_chars]

    prefix = f"{code_clean} - "
    if len(prefix) >= max_chars:
        return code_clean[:max_chars]

    available = max_chars - len(prefix)
    if len(description_clean) <= available:
        return prefix + description_clean

    if available <= 3:
        return (prefix + description_clean[:available])[:max_chars]

    return prefix + description_clean[: available - 3].rstrip() + "..."


def _canonical_workout_code(code: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9]", "", (code or "").upper())
    match = re.match(r"^([A-Z]+)(\d+)$", normalized)
    if not match:
        return normalized
    prefix, digits = match.groups()
    return f"{prefix}{int(digits)}"


def extract_title_suffix_from_workout_name(code: str, workout_name: str | None) -> str:
    """Extract title text after the workout code from a FIT workout name."""
    raw_name = re.sub(r"\s+", " ", (workout_name or "").strip())
    if not raw_name:
        return ""

    upper_name = raw_name.upper()
    upper_code = (code or "").upper()
    if upper_name.startswith(upper_code):
        return raw_name[len(code):].strip(" -_:|/")

    token_match = re.match(r"^([A-Za-z]+\d+)", raw_name)
    if token_match and _canonical_workout_code(token_match.group(1)) == _canonical_workout_code(code):
        return raw_name[token_match.end():].strip(" -_:|/")

    return ""


def build_prefixed_description(title_suffix: str, description: str) -> str:
    """Prefix description with title suffix when available and non-duplicative."""
    title = re.sub(r"\s+", " ", (title_suffix or "").strip())
    desc = re.sub(r"\s+", " ", (description or "").strip())
    if not title:
        return desc
    if not desc:
        return title
    if desc.lower().startswith(title.lower()):
        return desc
    return f"{title}. {desc}"


def _normalize_description_header(text: str) -> str:
    header = re.sub(r"\s+", " ", (text or "").strip())
    # Remove leading workout-code prefixes like `RF1 -` if present.
    header = re.sub(r"^[A-Za-z]{2,5}\d{1,3}\s*[-:|]\s*", "", header)
    header = re.sub(r"^[\-:;,.\s]+", "", header)
    return header


def compose_description_and_first_step(description: str, first_step_text: str) -> str:
    """Compose first FIT step text with a description block and a blank separator line."""
    header = _normalize_description_header(description)
    first_step = re.sub(r"\s+", " ", (first_step_text or "").strip())
    if not header:
        return first_step
    if not first_step:
        return header
    return f"{header}\n\n{first_step}"


def build_description_block(description: str) -> str:
    """Normalize description text for FIT notes without adding step labels."""
    return _normalize_description_header(description)


def _clamp_fit_text(text: str, *, max_chars: int = FIT_STEP_TEXT_MAX_CHARS) -> str:
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    normalized_lines: list[str] = []
    for line in raw.split("\n"):
        normalized_lines.append(re.sub(r"\s+", " ", line).strip())
    cleaned = "\n".join(normalized_lines)
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    
    # Preserve description+step separator (\n\n) when truncating
    separator_pos = cleaned.find("\n\n")
    if separator_pos > 0:
        # If there's a separator, prioritize keeping it and truncate both parts proportionally
        description = cleaned[:separator_pos]
        step_text = cleaned[separator_pos + 2:]
        separator = "\n\n"
        
        # Reserve 3 chars for "..." at the end
        available = max_chars - len(separator) - 3
        if available > 10:  # Minimum space for meaningful content
            # Allocate 70% to description, 30% to step
            desc_budget = int(available * 0.7)
            step_budget = available - desc_budget
            
            truncated_desc = description[:desc_budget].rstrip()
            truncated_step = step_text[:step_budget].rstrip()
            
            result = f"{truncated_desc}{separator}{truncated_step}..."
            return result[:max_chars]
    
    # Default: simple truncation at max_chars - 3
    return cleaned[: max_chars - 3].rstrip() + "..."


def collect_fit_files(input_dir: Path) -> list[Path]:
    seen: set[Path] = set()
    files: list[Path] = []
    for pattern in ("*.fit", "*.FIT", "*.Fit"):
        for path in input_dir.rglob(pattern):
            if path.is_file() and path not in seen:
                seen.add(path)
                files.append(path)
    return sorted(files)


def extract_repeat_counts_from_description(description: str) -> list[int]:
    """Extract repeat counts in order, e.g. "3 x (5 minutes ...)" -> [3]."""
    if not description:
        return []
    return [int(m) for m in re.findall(r"(\d+)\s*[xX]\s*\(", description)]


# fit-tool's WorkoutStepMessage.duration_time/.duration_distance setters fail
# to resolve the correct sub-field scale (they call
# `field.get_valid_sub_field(self.fields)`, which does not reliably match the
# duration_type-dependent sub-field), so values assigned through these
# properties are NOT written with the scale a spec-compliant reader (fitparse,
# Garmin, Intervals.icu) expects on decode. Verified empirically with a
# standalone fit_tool build + fitparse read-back round trip:
#   duration_time:     assign 300.0     -> decodes back as 0.3   (off by /1000)
#   duration_distance:  assign 1600.0    -> decodes back as 16000.0 (off by *10)
# These constants compensate so that assigning
# `real_seconds * _FIT_TOOL_DURATION_TIME_FACTOR` /
# `real_meters * _FIT_TOOL_DURATION_DISTANCE_FACTOR` round-trips correctly.
_FIT_TOOL_DURATION_TIME_FACTOR = 1000.0
_FIT_TOOL_DURATION_DISTANCE_FACTOR = 0.1


def _map_duration_type(raw: str | None):
    try:
        from fit_tool.profile.profile_type import WorkoutStepDuration
    except Exception:
        return None
    mapping = {
        "time": WorkoutStepDuration.TIME,
        "distance": WorkoutStepDuration.DISTANCE,
        "calories": WorkoutStepDuration.CALORIES,
        "open": WorkoutStepDuration.OPEN,
        "repeat_until_steps_cmplt": WorkoutStepDuration.REPEAT_UNTIL_STEPS_CMPLT,
        "repeat_until_time": WorkoutStepDuration.REPEAT_UNTIL_TIME,
        "repeat_until_distance": WorkoutStepDuration.REPEAT_UNTIL_DISTANCE,
        "repeat_until_calories": WorkoutStepDuration.REPEAT_UNTIL_CALORIES,
        "repeat_until_hr_greater_than": WorkoutStepDuration.REPEAT_UNTIL_HR_GREATER_THAN,
        "repeat_until_hr_less_than": WorkoutStepDuration.REPEAT_UNTIL_HR_LESS_THAN,
        "hr_greater_than": WorkoutStepDuration.HR_GREATER_THAN,
        "hr_less_than": WorkoutStepDuration.HR_LESS_THAN,
        "reps": WorkoutStepDuration.REPS,
    }
    return mapping.get((raw or "").lower(), WorkoutStepDuration.OPEN)


def _map_intensity(raw):
    try:
        from fit_tool.profile.profile_type import Intensity
    except Exception:
        return None
    if raw is None:
        return None
    if isinstance(raw, int):
        try:
            return Intensity(raw)
        except Exception:
            return None
    mapping = {
        "warmup": Intensity.WARMUP,
        "active": Intensity.ACTIVE,
        "cooldown": Intensity.COOLDOWN,
        "recovery": Intensity.RECOVERY,
        "interval": Intensity.INTERVAL,
        "rest": Intensity.REST,
        "other": Intensity.OTHER,
    }
    return mapping.get(str(raw).lower())


def _map_sport(raw: str | None):
    try:
        from fit_tool.profile.profile_type import Sport
    except Exception:
        return None
    mapping = {
        "running": Sport.RUNNING,
        "cycling": Sport.CYCLING,
        "swimming": Sport.SWIMMING,
        "generic": Sport.GENERIC,
        "walking": Sport.WALKING,
    }
    return mapping.get((raw or "").lower(), Sport.RUNNING)


def _require_fitparse():
    try:
        from fitparse import FitFile as FitparseFile
    except Exception as exc:
        raise RuntimeError("fitparse required: pip install -r requirements.txt") from exc
    return FitparseFile


@dataclass
class _FitToolClasses:
    FitFileBuilder: type
    FileIdMessage: type
    WorkoutMessage: type
    WorkoutStepMessage: type
    FileType: type
    Manufacturer: type
    WorkoutStepTarget: type


def _require_fit_tool() -> _FitToolClasses:
    try:
        from fit_tool.fit_file_builder import FitFileBuilder
        from fit_tool.profile.messages.file_id_message import FileIdMessage
        from fit_tool.profile.messages.workout_message import WorkoutMessage
        from fit_tool.profile.messages.workout_step_message import WorkoutStepMessage
        from fit_tool.profile.profile_type import FileType, Manufacturer, WorkoutStepTarget
    except Exception as exc:
        raise RuntimeError("fit-tool required: pip install -r requirements.txt") from exc
    return _FitToolClasses(
        FitFileBuilder=FitFileBuilder,
        FileIdMessage=FileIdMessage,
        WorkoutMessage=WorkoutMessage,
        WorkoutStepMessage=WorkoutStepMessage,
        FileType=FileType,
        Manufacturer=Manufacturer,
        WorkoutStepTarget=WorkoutStepTarget,
    )


def _build_workout_step_message(
    step: dict,
    fit_tool: _FitToolClasses,
    *,
    clamp_text: bool = False,
    repeat_override: int | None = None,
):
    """Build one fit_tool WorkoutStepMessage from a raw fitparse workout_step dict.

    Shared by `repair_fit_hr_targets_for_file` and `add_descriptions_to_fit_file`
    so the FIT-encoding gotchas documented below (duration scale factors,
    HR-target preservation, repeat-count clobbering) only need to be handled
    correctly in one place.

    `repeat_override`: used as the repeat_steps count for a repeat-marker step
    (duration_type=repeat_until_steps_cmplt) whose source `repeat_steps` is
    0/missing - e.g. `add_descriptions_to_fit_file` backfills this from the
    description text via `extract_repeat_counts_from_description`. Ignored
    when the source step already has a valid nonzero `repeat_steps`.
    """
    step_msg = fit_tool.WorkoutStepMessage()
    step_idx = int(step.get("message_index") or 0)
    step_name = str(step.get("notes") or step.get("wkt_step_name") or "")
    if clamp_text:
        step_name = _clamp_fit_text(step_name)
    step_msg.message_index = step_idx
    step_msg.workout_step_name = step_name
    step_msg.notes = step_name

    intensity = _map_intensity(step.get("intensity"))
    if intensity is not None:
        step_msg.intensity = intensity

    duration_type = _map_duration_type(str(step.get("duration_type") or "open"))
    step_msg.duration_type = duration_type

    duration_time = step.get("duration_time")
    if duration_time is not None:
        # See _FIT_TOOL_DURATION_TIME_FACTOR docstring: fit_tool's own setter
        # drops the scale, so compensate here for a correct round trip
        # through a spec-compliant reader.
        step_msg.duration_time = float(duration_time) * _FIT_TOOL_DURATION_TIME_FACTOR

    duration_distance = step.get("duration_distance")
    if duration_distance is not None:
        step_msg.duration_distance = float(duration_distance) * _FIT_TOOL_DURATION_DISTANCE_FACTOR

    duration_step = step.get("duration_step")
    if duration_step is not None:
        step_msg.duration_step = int(duration_step)

    raw_duration_type = str(step.get("duration_type") or "").lower()
    is_repeat_marker = raw_duration_type == "repeat_until_steps_cmplt"

    repeat_steps = step.get("repeat_steps")
    if is_repeat_marker and not repeat_steps and repeat_override is not None:
        repeat_steps = repeat_override
    if repeat_steps:
        step_msg.target_repeat_steps = int(repeat_steps)

    inferred_zone = infer_hr_zone_from_step_text(step_name)
    if inferred_zone is not None:
        step_msg.target_type = fit_tool.WorkoutStepTarget.HEART_RATE
        step_msg.target_hr_zone = inferred_zone
    elif _has_original_heart_rate_target(step):
        # Step text doesn't say "Zone N", but the source already has a valid
        # HR target (e.g. a custom heart-rate range) - preserve it instead of
        # discarding it as an OPEN/untargeted step.
        step_msg.target_type = fit_tool.WorkoutStepTarget.HEART_RATE
        step_msg.target_hr_zone = int(step.get("target_hr_zone") or 0)
        low = step.get("custom_target_heart_rate_low")
        high = step.get("custom_target_heart_rate_high")
        if low is not None:
            step_msg.custom_target_heart_rate_low = int(low)
        if high is not None:
            step_msg.custom_target_heart_rate_high = int(high)
    else:
        step_msg.target_type = fit_tool.WorkoutStepTarget.OPEN
        if not (is_repeat_marker and repeat_steps):
            # target_value shares underlying storage with target_repeat_steps
            # (see fit-tool gotcha above); skip resetting it for repeat-marker
            # steps with a valid count or we'd clobber it back to 0.
            step_msg.target_value = 0

    return step_msg


def repair_fit_hr_targets_for_file(
    input_file: Path,
    output_file: Path,
    *,
    dry_run: bool,
) -> tuple[int, list[StepAuditRow]]:
    FitparseFile = _require_fitparse()
    fit_tool = _require_fit_tool()

    raw = input_file.read_bytes()
    fitparse_file = FitparseFile(io.BytesIO(raw), check_crc=False)

    workout_name = input_file.stem
    sport_raw = "running"
    for msg in fitparse_file.get_messages("workout"):
        vals = {d.name: d.value for d in msg}
        workout_name = vals.get("wkt_name") or workout_name
        sport_raw = vals.get("sport") or sport_raw

    workout_name = build_fit_workout_name(workout_name, "")

    raw_steps: list[dict] = []
    for msg in fitparse_file.get_messages("workout_step"):
        raw_steps.append({d.name: d.value for d in msg})

    changed_steps = 0
    audits: list[StepAuditRow] = []

    for step in raw_steps:
        original_target_type = str(step.get("target_type") or "")
        original_target_value = step.get("target_value")
        step_name = str(step.get("notes") or step.get("wkt_step_name") or "")
        step_idx = int(step.get("message_index") or 0)
        inferred_zone = infer_hr_zone_from_step_text(step_name)

        original_hr_zone = ""
        if str(original_target_type).lower() in ("heart_rate", "1") and original_target_value:
            original_hr_zone = str(original_target_value)

        action = "no_text_zone"
        if inferred_zone is not None:
            currently_correct = (
                str(original_target_type).lower() in ("heart_rate", "1")
                and str(original_target_value) == str(inferred_zone)
            )
            if not currently_correct:
                changed_steps += 1
                action = "corrected_from_step_text"
            else:
                action = "already_correct"

        audits.append(StepAuditRow(
            file_name=input_file.name,
            step_index=step_idx,
            step_name=step_name,
            original_target_type=original_target_type,
            original_hr_zone=original_hr_zone,
            inferred_hr_zone=str(inferred_zone or ""),
            action=action,
        ))

    if not dry_run:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        builder = fit_tool.FitFileBuilder(auto_define=True, min_string_size=50)

        file_id = fit_tool.FileIdMessage()
        file_id.type = fit_tool.FileType.WORKOUT
        file_id.manufacturer = fit_tool.Manufacturer.GARMIN.value
        file_id.product = 0
        builder.add(file_id)

        workout_msg = fit_tool.WorkoutMessage()
        workout_msg.workout_name = workout_name
        workout_msg.sport = _map_sport(sport_raw)
        workout_msg.num_valid_steps = len(raw_steps)
        builder.add(workout_msg)

        for step in raw_steps:
            builder.add(_build_workout_step_message(step, fit_tool))

        fit_out = builder.build()
        output_file.write_bytes(fit_out.to_bytes(check_crc=False))

    return changed_steps, audits


def add_descriptions_to_fit_file(
    input_file: Path,
    output_file: Path,
    *,
    description: str,
    category: str = "",
) -> None:
    """Rebuild a FIT file keeping workout_name as "CODE - Category"; real steps are copied as-is.

    Note: Intervals.icu's structured-step FIT importer only renders its own
    computed step summary (duration + target), not arbitrary step `notes`
    text, and has no separate workout-level description field. So
    `description` is not written into the FIT file's steps; it is only used
    to repair invalid/zero repeat counts on `repeat_until_steps_cmplt`
    marker steps (source FIT files often have `repeat_steps=0`, which
    Intervals.icu renders as a bogus "0x" line).

    `category` (e.g. "Running Foundation") is appended to the FIT
    workout_name as "CODE - Category" (via `build_fit_workout_name`) so the
    category is visible in Intervals.icu's own workout list/title, since
    local folder grouping does not carry over on import.
    """
    FitparseFile = _require_fitparse()
    fit_tool = _require_fit_tool()

    raw = input_file.read_bytes()
    fitparse_file = FitparseFile(io.BytesIO(raw), check_crc=False)

    code = input_file.stem
    workout_name = build_fit_workout_name(code, category)
    sport_raw = "running"
    for msg in fitparse_file.get_messages("workout"):
        vals = {d.name: d.value for d in msg}
        sport_raw = vals.get("sport") or sport_raw

    raw_steps: list[dict] = []
    for msg in fitparse_file.get_messages("workout_step"):
        raw_steps.append({d.name: d.value for d in msg})

    repeat_counts_from_description = extract_repeat_counts_from_description(description)
    repeat_marker_seen = 0

    output_file.parent.mkdir(parents=True, exist_ok=True)
    builder = fit_tool.FitFileBuilder(auto_define=True, min_string_size=50)

    file_id = fit_tool.FileIdMessage()
    file_id.type = fit_tool.FileType.WORKOUT
    file_id.manufacturer = fit_tool.Manufacturer.GARMIN.value
    file_id.product = 0
    builder.add(file_id)

    workout_msg = fit_tool.WorkoutMessage()
    workout_msg.workout_name = workout_name
    workout_msg.sport = _map_sport(sport_raw)
    workout_msg.num_valid_steps = len(raw_steps)
    builder.add(workout_msg)

    for step in raw_steps:
        raw_duration_type = str(step.get("duration_type") or "").lower()
        is_repeat_marker = raw_duration_type == "repeat_until_steps_cmplt"
        repeat_override = None
        if is_repeat_marker:
            if repeat_marker_seen < len(repeat_counts_from_description):
                repeat_override = repeat_counts_from_description[repeat_marker_seen]
            repeat_marker_seen += 1

        step_msg = _build_workout_step_message(
            step,
            fit_tool,
            clamp_text=True,
            repeat_override=repeat_override,
        )
        builder.add(step_msg)

    fit_out = builder.build()
    output_file.write_bytes(fit_out.to_bytes(check_crc=False))
