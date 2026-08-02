# Plan Engine Rules Reference

This document describes all the rules and logic that `plan_engine.py` applies when generating a training plan. Use it to identify where the generated plan diverges from your expectations.

---

## 1. Inputs

| Parameter | Default | Range | Purpose |
|-----------|---------|-------|---------|
| `blueprint_id` | — | 1 (L1) or 2 (L2) | Source plan template to scale from |
| `available_weeks` | 18 | 10–22 | Total plan duration |
| `target_hours` | Blueprint avg (~5.7) | 3.5–12.0 | Average weekly hours |
| `current_ctl` | 0 | — | Athlete's CTL; used to skip base weeks |
| `max_long_run_h` | 4.0 | — | Hard cap on long run duration (hours) |
| `include_recovery` | auto | bool | Monday recovery slot on/off |
| `preferred_long_run_day` | Sun | Mon–Sun | Day assigned the "long" role |
| `max_sessions` | None (all 6–7) | — | Cap sessions/week |
| `unavailable_days` | None | list[str] | Days to drop entirely |
| `race_distance_km` | 50 | — | Target race distance |

---

## 2. Week Scaling (`_scale_weeks`)

**Goal:** Stretch or compress the blueprint's native week count to `available_weeks`.

**Rules:**
- Always preserves the first 1 week (orientation) and last 2 weeks (taper/race).
- The "body" (all weeks between those) is resampled using nearest-neighbour interpolation.
- If shrinking: early base weeks are dropped proportionally.
- If expanding: mid-build weeks are repeated.
- If `available_weeks == blueprint length`: no change.

**Potential issue:** Resampling can duplicate a build week or skip a key transition week.

---

## 3. Weekly Hours Distribution (`_compute_weekly_hours`)

**Goal:** Scale each week's hours so the plan average matches `target_hours`.

**Rules:**
- Reads each template week's `target_hours` from the blueprint.
- Computes a `ratio = target_hours / blueprint_avg`.
- Multiplies each week's native hours by that ratio.
- Preserves the load-shape (recovery dips, peak weeks) from the source.

**Effect:** If the blueprint averages 5h and you target 7h, every week is multiplied by 1.4×.

---

## 4. CTL Skip (`_ctl_skip_count`)

**Rules:**
- CTL < 55 → skip 0 weeks.
- CTL ≥ 55 → skip first 2 weeks.
- CTL ≥ 70 → skip first 4 weeks.

**Effect:** Athlete with high fitness starts the plan further into the build phase.

---

## 5. Week Template (Slot Structure)

### 5.1 Normal Week (`_WEEK_SLOTS_NORMAL`)

| Day | Role |
|-----|------|
| Mon | recovery (dropped if `include_recovery=False`) |
| Tue | **quality** |
| Wed | foundation |
| Thu | foundation |
| Fri | **quality** |
| Sat | foundation |
| Sun | **long** |

### 5.2 Recovery Week (`_WEEK_SLOTS_RECOVERY`)

| Day | Role |
|-----|------|
| Mon | recovery |
| Tue | **quality** |
| Wed | foundation |
| Thu | foundation |
| Fri | **quality** |
| Sat | foundation |
| Sun | **long_short** (shorter endurance run) |

### 5.3 Race Week (`_WEEK_SLOTS_RACE`) — final week only

| Day | Role |
|-----|------|
| Tue | quality |
| Wed | foundation |
| Thu | foundation |
| Fri | quality |
| Sat | foundation |

No long run (race is on the weekend). No Monday.

---

## 6. Slot Modifications (`_build_week_slots`)

Applied in order:

1. **Unavailable days**: Any day in `unavailable_days` is removed entirely.
2. **Monday downgrade**: If an explicit off-day is configured that ISN'T Monday, Monday's role changes from "recovery" → "foundation" (avoids two easy days per week).
3. **Long run day swap**: The "long" slot is moved to `preferred_long_run_day` (swap with whatever was originally on that day).
4. **Recovery filter**: If `include_recovery=False`, the recovery slot is dropped (true rest day).
5. **Max sessions cap**: Slots are dropped in this priority order until within limit:
   - Sat foundation → Thu foundation → Wed foundation → Mon foundation → Fri quality → Tue quality → Mon recovery.

---

## 7. Duration Budget Allocation

For each week, the total budget = `target_hours × 60` minutes. Distributed:

| Role | Target duration |
|------|----------------|
| **Long run** | `min(max_long_run_h × 60, max(60, budget × long_run_pct))` where `long_run_pct = 0.25 + 0.10 × week_progression` (25%→35% over the plan) |
| **Long short** (recovery weeks) | `min(long_target × 0.7, 120 min)` |
| **Quality** | Proportional share with 2× weight vs foundation, **capped at 65 min** |
| **Foundation** | Proportional share with 1× weight, min 35 min |
| **Recovery** | Proportional share with 0.6× weight, min 20 min |

### Quality duration cap rule:
- Quality slots are capped at **65 min** (`_QUALITY_MAX_MIN`).
- Any excess is redistributed: 60% → long run, 40% → foundation slots.
- Race week: quality capped at **40 min** (`_QUALITY_RACE_WEEK_MAX_MIN`).

---

## 8. Workout Selection (`_select_week_workouts`)

For each slot (day, role):

### 8.1 Type preference list per role

| Role | Preferred types (in order) |
|------|---------------------------|
| **quality** | Phase-dependent (see §8.2) |
| **foundation** | Foundation |
| **long** | Long Run, Depletion, Endurance, Foundation |
| **long_short** | Endurance, Long Run, Foundation |
| **recovery** | Recovery |

### 8.2 Phase-aware quality type progression

The plan is divided into phases by `week_progression` (0.0 → 1.0):

| Phase | Progression range | Allowed quality types |
|-------|------------------|-----------------------|
| Base | 0.0 – 0.35 | Fast Finish, Fartlek, Progression, Hills |
| Build | 0.35 – 0.75 | + Tempo, CV, Steady State, Descending-Int, Cruise |
| Peak | 0.75 – 1.0 | + Marathon Pace, Over-Under/LI, Progression Intervals, Variable-Int, Threshold, Intervals |

### 8.3 Type rotation

- For each role (except long/long_short), types are **rotated** across weeks using a counter.
- Offset = `role_counter % len(available_types)` — ensures different quality types are selected each week rather than always picking the first available.
- Long/long_short skip rotation (variety comes from duration differences).

### 8.4 Candidate selection within a type

1. Filter out previously-used UIDs (quality only; foundation/recovery allow repeats).
2. Sort candidates by closeness to the role's target duration:
   - For long-day "Endurance" type: penalize km-based workouts (RL/RLMS/RLFF/RLSP/RLD) by +100000; prefer time-based ER workouts.
   - For recovery weeks: penalize candidates longer than target by +50.
3. Pick the closest match.

### 8.5 Quality duration tolerance

- If the best candidate's duration deviates by more than **±15 min** (`_QUALITY_DURATION_TOLERANCE`) from the target → that workout type is **skipped**, move to next type in rotation.
- Prevents outlier workouts (e.g. 117-min Marathon Pace when target is 40 min).

### 8.6 Fallback

- If no library workout matches any preferred type → assigns `placeholder:{role}` UID.

---

## 9. Workout Type Classification (`_resolve_workout_type`)

When library workouts lack an explicit type, the engine infers it from the workout name using regex patterns:

| Pattern | Mapped type |
|---------|-------------|
| `rre`, `recovery` | Recovery |
| `rf\d`, `foundation` | Foundation |
| `er\d`, `endurance`, `long run`, `depletion` | Endurance |
| `rff`, `fast finish` | Fast Finish |
| `rfr`, `fartlek` | Fartlek |
| `rpi`, `progression intervals` | Progression Intervals |
| `rp\d`, `progression` | Progression |
| `rcv`, `critical velocity`, `cv` | CV |
| `rhr`, `hill` | Hills |
| `rt\d`, `tempo` | Tempo |
| `rss`, `steady state` | Steady State |
| `our`, `over/under`, `lir` | Over-Under/LI |
| `rdi`, `descending` | Descending-Int |
| `rvi`, `variable` | Variable-Int |

---

## 10. Validation (`plan_validator.py`)

After generation, the plan is checked for:

| Check | Tolerance | Severity |
|-------|-----------|----------|
| Weekly hours vs target | ±10% | warning/error |
| Long run on preferred day | exact | warning |
| No workouts on unavailable days | exact | error |
| Sessions ≤ max_sessions | exact | error |
| No placeholder workouts | 0 allowed | warning |

---

## 11. Known Limitations / Decision Points to Review

1. **Fixed 7-day template**: The week structure is always the same pattern (2 quality, 3–4 foundation, 1 long). The blueprint's actual day assignments from the source JSON are NOT directly used — only the phase/hours envelope is preserved.

2. **Rotation can repeat types across adjacent weeks**: The counter rotates types, but if only 2–3 types are available in the library for a phase, the same type can appear every 2–3 weeks.

3. **Duration-matching drives selection, not training stimulus**: Two workouts of the same type but very different intensities/structures will be treated equally if their durations are similar.

4. **Recovery week quality is still "quality"**: Recovery weeks don't demote quality slots to foundation — they reduce volume via lower weekly hours, keeping 2 quality sessions. This matches L1/L2 source data but may feel aggressive for some athletes.

5. **Long run progression is purely duration-based**: `long_run_pct` grows from 25% to 35% of budget. There's no concept of progressive specificity (e.g. adding race-pace segments to late long runs).

6. **No back-to-back load awareness**: The engine doesn't consider that Thu foundation + Fri quality creates different fatigue than Mon recovery + Tue quality. Day ordering within the fixed template is static.

7. **Week scaling can create abrupt phase transitions**: Nearest-neighbour resampling can jump from a base-phase week directly to a build-phase week when compressing, losing the gradual ramp-up.

8. **Workout library dependency**: If the library lacks workouts for a given type (e.g. no "CV" workouts imported), that type is simply skipped in rotation, potentially concentrating all quality sessions on 1–2 types.

---

## 12. How the Source Plans (L1/L2 JSON) Actually Work

For comparison, the source plans (`data/level1.json`, `data/level2.json`) are:
- Hand-authored week-by-week workout assignments from 8020 Endurance.
- Each week explicitly assigns specific workout UIDs to specific days.
- Quality type variety is curated per week (not rotated algorithmically).
- Duration progression is baked into the specific workout selections.
- The engine tries to **replicate this pattern** programmatically using the rules above.
