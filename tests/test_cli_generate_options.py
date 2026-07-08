from __future__ import annotations

import unittest

from plan_generator.cli import _build_parser


class GenerateOptionParsingTests(unittest.TestCase):
    def test_generate_plan_parses_long_run_day_and_max_sessions(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "generate-plan",
                "--blueprint", "4",
                "--label", "Athlete",
                "--long-run-day", "Sat",
                "--max-sessions", "5",
            ]
        )

        self.assertEqual(args.long_run_day, "Sat")
        self.assertEqual(args.max_sessions, 5)

    def test_generate_plan_parses_multiple_off_days(self) -> None:
        parser = _build_parser()
        args = parser.parse_args(
            [
                "generate-plan",
                "--blueprint", "4",
                "--label", "Athlete",
                "--off-day", "Wed",
                "--off-day", "Fri",
            ]
        )

        self.assertEqual(args.off_day, ["Wed", "Fri"])


if __name__ == "__main__":
    unittest.main()