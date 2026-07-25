from __future__ import annotations

import datetime
import unittest
from unittest.mock import MagicMock, patch

from plan_generator.workout_library import (
    _extract_fit_metadata,
    _fit_duration_plausible,
    _infer_type,
    _parse_zip_member,
    _step_duration_to_seconds,
)


# ---------------------------------------------------------------------------
# Lightweight mock infrastructure for fitparse objects
# ---------------------------------------------------------------------------

class _Field:
    """Minimal stand-in for a fitparse DataMessage field."""
    def __init__(self, name: str, value: object) -> None:
        self.name = name
        self.value = value


class _Message:
    """Minimal stand-in for a fitparse DataMessage."""
    def __init__(self, fields: dict) -> None:
        self._fields = [_Field(k, v) for k, v in fields.items()]

    def __iter__(self):
        return iter(self._fields)


class _FakeFitFile:
    """Minimal stand-in for fitparse.FitFile.

    *messages* maps message-type string to a list of field-dicts, e.g.::

        {"session": [{"total_timer_time": 3600.0, "sport": "running"}],
         "workout_step": [{"duration_type": "time", "duration_time": 1800.0}]}
    """
    def __init__(self, messages: dict[str, list[dict]]) -> None:
        self._messages = messages

    def get_messages(self, msg_type: str):
        return [_Message(fields) for fields in self._messages.get(msg_type, [])]


def _patch_fitfile(messages: dict):
    """Return a context-manager that replaces fitparse.FitFile with _FakeFitFile."""
    fake = _FakeFitFile(messages)
    return patch("fitparse.FitFile", return_value=fake)


class WorkoutLibraryInferTypeTests(unittest.TestCase):
    def test_infers_80_20_code_types(self) -> None:
        self.assertEqual(_infer_type("ER90 Endurance Run", ""), "Endurance")
        self.assertEqual(_infer_type("RRE30 Recovery Run", ""), "Recovery")
        self.assertEqual(_infer_type("RPI32 Progression Intervals", ""), "Progression Intervals")
        self.assertEqual(_infer_type("RFF46 Fast Finish", ""), "Fast Finish")

    def test_infers_additional_code_families(self) -> None:
        self.assertEqual(_infer_type("RSP21", ""), "Variable-Int")
        self.assertEqual(_infer_type("RLFF1", ""), "Endurance")
        self.assertEqual(_infer_type("RLSP1", ""), "Variable-Int")
        self.assertEqual(_infer_type("RMP002", ""), "Marathon Pace")
        self.assertEqual(_infer_type("RA005", ""), "Intervals")
        self.assertEqual(_infer_type("RD003 Depletion Run", ""), "Endurance")
        self.assertEqual(_infer_type("RAe10", ""), "Intervals")
        self.assertEqual(_infer_type("RS001", ""), "Strength")
        self.assertEqual(_infer_type("RLI4", ""), "Over-Under/LI")
        self.assertEqual(_infer_type("RSI6", ""), "Intervals")
        self.assertEqual(_infer_type("RCI10", ""), "Cruise")
        self.assertEqual(_infer_type("RCl7", ""), "Cruise")
        self.assertEqual(_infer_type("RFF032 Fast Finish", ""), "Fast Finish")
        self.assertEqual(_infer_type("RFR014 Fartlek Run", ""), "Fartlek")
        self.assertEqual(_infer_type("RSS010 Steady State Run", ""), "Steady State")
        self.assertEqual(_infer_type("RAN1", ""), "Intervals")
        self.assertEqual(_infer_type("RMI3", ""), "Over-Under/LI")
        self.assertEqual(_infer_type("RL005", ""), "Endurance")

    def test_preserves_existing_keyword_matching(self) -> None:
        self.assertEqual(_infer_type("Critical Velocity Builder", ""), "CV")
        self.assertEqual(_infer_type("Hill Session", ""), "Hills")


class WorkoutLibraryFitTests(unittest.TestCase):
    def test_fit_metadata_returns_empty_without_parser(self) -> None:
        meta = _extract_fit_metadata(b"not-a-real-fit")
        self.assertIsInstance(meta, dict)

    @patch("plan_generator.workout_library._extract_fit_metadata", return_value={"duration_minutes": 42.5, "sport": "running", "parser_mode": "fitparse"})
    def test_parse_fit_member_uses_extracted_metadata(self, _meta_mock) -> None:
        rec = _parse_zip_member("z.zip", "Running_Fast_Finish.zip::RFF032.fit", b"FITBIN")
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.duration_minutes, 42.5)
        self.assertEqual(rec.metadata.get("parser_mode"), "fitparse")
        self.assertEqual(rec.workout_type, "Fast Finish")


class FitDurationPlausibilityTests(unittest.TestCase):
    def test_exactly_at_minimum(self) -> None:
        self.assertTrue(_fit_duration_plausible(60.0))

    def test_exactly_at_maximum(self) -> None:
        self.assertTrue(_fit_duration_plausible(36_000.0))

    def test_below_minimum_rejected(self) -> None:
        self.assertFalse(_fit_duration_plausible(59.9))

    def test_above_maximum_rejected(self) -> None:
        self.assertFalse(_fit_duration_plausible(36_001.0))

    def test_typical_workout(self) -> None:
        self.assertTrue(_fit_duration_plausible(3_600.0))  # 1 h


class StepDurationDecoderTests(unittest.TestCase):
    def test_integer_seconds_passthrough(self) -> None:
        # fitparse already applies the FIT profile's scale factor, so the
        # value received here is already in seconds (30 min == 1800 s).
        self.assertAlmostEqual(_step_duration_to_seconds(1800), 1800.0)

    def test_float_seconds_passthrough(self) -> None:
        self.assertAlmostEqual(_step_duration_to_seconds(600.0), 600.0)

    def test_timedelta_handled(self) -> None:
        td = datetime.timedelta(seconds=900)
        self.assertAlmostEqual(_step_duration_to_seconds(td), 900.0)

    def test_none_returns_none(self) -> None:
        self.assertIsNone(_step_duration_to_seconds(None))

    def test_unsupported_type_returns_none(self) -> None:
        self.assertIsNone(_step_duration_to_seconds("thirty minutes"))


class FitMetadataFallbackTests(unittest.TestCase):
    """Tests for the 4-tier fallback chain in _extract_fit_metadata()."""

    # -- Priority 1: session ---------------------------------------------------

    def test_session_total_timer_time(self) -> None:
        with _patch_fitfile({"session": [{"total_timer_time": 3600.0, "sport": "running"}]}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 60.0)
        self.assertEqual(meta["sport"], "running")

    def test_session_prefers_elapsed_when_larger(self) -> None:
        # total_elapsed_time may exceed total_timer_time (pauses included)
        with _patch_fitfile({"session": [{"total_timer_time": 3600.0, "total_elapsed_time": 4200.0}]}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 70.0)

    def test_session_implausibly_short_discarded(self) -> None:
        # 30 s is below the 60 s floor — should not be used
        with _patch_fitfile({"session": [{"total_timer_time": 30.0}]}):
            meta = _extract_fit_metadata(b"fake")
        self.assertIsNone(meta["duration_minutes"])

    # -- Priority 2: lap aggregation -------------------------------------------

    def test_lap_aggregation_used_without_session(self) -> None:
        # Three laps of 10 min each → 30 min total
        laps = [{"total_timer_time": 600.0}, {"total_timer_time": 600.0}, {"total_timer_time": 600.0}]
        with _patch_fitfile({"lap": laps}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 30.0)

    def test_session_takes_priority_over_laps(self) -> None:
        # session says 60 min, laps say 30 min — session wins
        laps = [{"total_timer_time": 600.0}, {"total_timer_time": 1200.0}]
        with _patch_fitfile({"session": [{"total_timer_time": 3600.0}], "lap": laps}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 60.0)

    # -- Priority 3: workout_step (primary for workout-template FIT files) -----

    def test_workout_step_seconds_decoded(self) -> None:
        # Two steps: 15 min (900 s) + 30 min (1800 s) = 45 min
        steps = [
            {"duration_type": "time", "duration_time": 900.0},
            {"duration_type": "time", "duration_time": 1800.0},
        ]
        with _patch_fitfile({"workout_step": steps}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 45.0)

    def test_workout_step_non_time_type_skipped(self) -> None:
        # distance-based step should be ignored
        steps = [
            {"duration_type": "distance", "duration_distance": 10_000},
            {"duration_type": "time", "duration_time": 1200.0},  # 20 min
        ]
        with _patch_fitfile({"workout_step": steps}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 20.0)

    def test_session_takes_priority_over_workout_step(self) -> None:
        steps = [{"duration_type": "time", "duration_time": 1800.0}]  # 30 min
        session = [{"total_timer_time": 3_600.0}]  # 60 min
        with _patch_fitfile({"session": session, "workout_step": steps}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 60.0)

    def test_workout_step_implausible_total_discarded(self) -> None:
        # Step total > 10 h should be discarded
        steps = [{"duration_type": "time", "duration_time": 40_000.0}]  # ~11 h
        with _patch_fitfile({"workout_step": steps}):
            meta = _extract_fit_metadata(b"fake")
        self.assertIsNone(meta["duration_minutes"])

    # -- Priority 4: record timestamp span ------------------------------------

    def test_record_timestamp_span_used(self) -> None:
        # 45 min between first and last record timestamp (unix epoch seconds)
        base = 1_700_000_000.0
        records = [{"timestamp": base}, {"timestamp": base + 1350.0}, {"timestamp": base + 2700.0}]
        with _patch_fitfile({"record": records}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 45.0)

    def test_record_datetime_timestamp_span(self) -> None:
        base = datetime.datetime(2024, 1, 1, 8, 0, 0, tzinfo=datetime.timezone.utc)
        end = base + datetime.timedelta(minutes=30)
        records = [{"timestamp": base}, {"timestamp": end}]
        with _patch_fitfile({"record": records}):
            meta = _extract_fit_metadata(b"fake")
        self.assertAlmostEqual(meta["duration_minutes"], 30.0)

    def test_single_record_not_used(self) -> None:
        # Can't compute a span with only one point
        records = [{"timestamp": 1_700_000_000.0}]
        with _patch_fitfile({"record": records}):
            meta = _extract_fit_metadata(b"fake")
        self.assertIsNone(meta["duration_minutes"])

    # -- Invalid FIT bytes returns empty dict ---------------------------------

    def test_invalid_fit_bytes_returns_empty(self) -> None:
        meta = _extract_fit_metadata(b"not-a-real-fit-file")
        self.assertIsInstance(meta, dict)

    def test_duration_none_when_no_data(self) -> None:
        with _patch_fitfile({}):
            meta = _extract_fit_metadata(b"fake")
        self.assertIsNone(meta.get("duration_minutes"))


class WorkoutLibraryInferTypeTests(unittest.TestCase):
    def test_infers_80_20_code_types(self) -> None:
        self.assertEqual(_infer_type("ER90 Endurance Run", ""), "Endurance")
        self.assertEqual(_infer_type("RRE30 Recovery Run", ""), "Recovery")
        self.assertEqual(_infer_type("RPI32 Progression Intervals", ""), "Progression Intervals")
        self.assertEqual(_infer_type("RFF46 Fast Finish", ""), "Fast Finish")

    def test_infers_additional_code_families(self) -> None:
        self.assertEqual(_infer_type("RSP21", ""), "Variable-Int")
        self.assertEqual(_infer_type("RLFF1", ""), "Endurance")
        self.assertEqual(_infer_type("RLSP1", ""), "Variable-Int")
        self.assertEqual(_infer_type("RMP002", ""), "Marathon Pace")
        self.assertEqual(_infer_type("RA005", ""), "Intervals")
        self.assertEqual(_infer_type("RD003 Depletion Run", ""), "Endurance")
        self.assertEqual(_infer_type("RAe10", ""), "Intervals")
        self.assertEqual(_infer_type("RS001", ""), "Strength")
        self.assertEqual(_infer_type("RLI4", ""), "Over-Under/LI")
        self.assertEqual(_infer_type("RSI6", ""), "Intervals")
        self.assertEqual(_infer_type("RCI10", ""), "Cruise")
        self.assertEqual(_infer_type("RCl7", ""), "Cruise")
        self.assertEqual(_infer_type("RFF032 Fast Finish", ""), "Fast Finish")
        self.assertEqual(_infer_type("RFR014 Fartlek Run", ""), "Fartlek")
        self.assertEqual(_infer_type("RSS010 Steady State Run", ""), "Steady State")
        self.assertEqual(_infer_type("RAN1", ""), "Intervals")
        self.assertEqual(_infer_type("RMI3", ""), "Over-Under/LI")
        self.assertEqual(_infer_type("RL005", ""), "Endurance")

    def test_preserves_existing_keyword_matching(self) -> None:
        self.assertEqual(_infer_type("Critical Velocity Builder", ""), "CV")
        self.assertEqual(_infer_type("Hill Session", ""), "Hills")


class WorkoutLibraryFitTests(unittest.TestCase):
    def test_fit_metadata_returns_empty_without_parser(self) -> None:
        meta = _extract_fit_metadata(b"not-a-real-fit")
        self.assertIsInstance(meta, dict)

    @patch("plan_generator.workout_library._extract_fit_metadata", return_value={"duration_minutes": 42.5, "sport": "running", "parser_mode": "fitparse"})
    def test_parse_fit_member_uses_extracted_metadata(self, _meta_mock) -> None:
        rec = _parse_zip_member("z.zip", "Running_Fast_Finish.zip::RFF032.fit", b"FITBIN")
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.duration_minutes, 42.5)
        self.assertEqual(rec.metadata.get("parser_mode"), "fitparse")
        self.assertEqual(rec.workout_type, "Fast Finish")


if __name__ == "__main__":
    unittest.main()
