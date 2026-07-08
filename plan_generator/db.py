from __future__ import annotations

import psycopg2


class PlanGeneratorDB:
    """Small DB helper for plan generator operations."""

    def __init__(self, db_uri: str):
        self.conn = psycopg2.connect(db_uri)
        self.conn.autocommit = True

    def close(self) -> None:
        self.conn.close()

    def execute(self, sql: str, params: tuple | None = None) -> None:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)

    def fetchall(self, sql: str, params: tuple | None = None) -> list[tuple]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
