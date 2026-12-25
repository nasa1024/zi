"""Migration v25 -> v26: add covering indexes on sessions and decision_sets.

Eliminates full table scans and temporary B-tree sorting when listing recent
agent sessions and looking up the latest resolved decision per session.
"""

from __future__ import annotations

import sqlite3

from . import column_exists, register, table_exists


@register("26")
def migrate_v26(conn: sqlite3.Connection) -> None:
    if table_exists(conn, "sessions") and column_exists(conn, "sessions", "ended_at"):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_started_at"
            " ON sessions(started_at DESC, actor, client, id, ended_at)"
        )
    if table_exists(conn, "decision_sets") and column_exists(conn, "decision_sets", "resolved_at"):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_decision_sets_session_resolved"
            " ON decision_sets(session_id, resolved_at)"
            " WHERE status IN ('selected', 'auto_selected')"
        )
