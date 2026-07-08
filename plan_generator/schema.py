from __future__ import annotations

from pathlib import Path

from .db import PlanGeneratorDB


def _read_template_sql() -> str:
    root = Path(__file__).resolve().parent.parent
    sql_path = root / "sql" / "plan_generator_schema.sql"
    return sql_path.read_text(encoding="utf-8")


def ensure_schema(db: PlanGeneratorDB, schema: str) -> None:
    """Create all plan-generator schema objects if they do not exist."""
    template = _read_template_sql()
    rendered = template.format(schema=schema)
    db.execute(rendered)
