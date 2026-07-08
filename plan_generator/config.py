import os


def get_db_uri() -> str:
    """Return the configured Postgres URI for the plan generator."""
    db_uri = (
        os.getenv("SUPABASE_POOLER_DB_URI")
        or os.getenv("SUPABASE_DB_URI")
        or os.getenv("DATABASE_URL")
    )
    if not db_uri:
        raise ValueError(
            "Missing database URI. Set SUPABASE_POOLER_DB_URI, SUPABASE_DB_URI, "
            "or DATABASE_URL in .env."
        )
    return db_uri


def get_plan_schema() -> str:
    """Return the SQL schema used for plan generator tables."""
    return os.getenv("PLAN_GEN_SCHEMA", "plan_gen")
