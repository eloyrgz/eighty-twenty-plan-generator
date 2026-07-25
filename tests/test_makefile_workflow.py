from __future__ import annotations

import unittest
from pathlib import Path


class MakefileWorkflowTests(unittest.TestCase):
    def test_makefile_contains_pipeline_target(self) -> None:
        makefile = Path(__file__).resolve().parents[1] / "Makefile"
        content = makefile.read_text(encoding="utf-8")

        self.assertIn("pipeline: init-db import-workouts analyze-sources generate export-plan-json export-plan-csv export-plan-ics export-library quality-report", content)
        self.assertIn("make pipeline", content)
        self.assertIn("$(PYTHON) -m plan_generator.cli --schema $(SCHEMA) generate-plan", content)


if __name__ == "__main__":
    unittest.main()