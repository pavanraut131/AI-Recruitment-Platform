"""Helpers of the agents' tests (imported by test modules, after the session has started)."""

from __future__ import annotations

import uuid

from app.modules.agents import checkpointer


def raw_rows(agency_id: uuid.UUID, sql: str, *params: object) -> list[dict[str, object]]:
    """Rows read as the application role with ``agency_id`` set (the checkpointer's connection)."""
    conn = checkpointer.connect(agency_id)
    try:
        return list(conn.execute(sql, params).fetchall())  # type: ignore[arg-type]
    finally:
        conn.close()
