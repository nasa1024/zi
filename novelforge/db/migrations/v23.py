"""Migration v22 -> v23: add nullable content_hash column to scene_vec.

Existing rows keep content_hash=NULL so the next non-forced vector rebuild
re-embeds them once and populates deterministic content hashes without losing
any rows.
"""

from __future__ import annotations

import sqlite3

from . import column_exists, register, table_exists


@register("23")
def migrate_v23(conn: sqlite3.Connection) -> None:
    if not table_exists(conn, "scene_vec"):
        return
    if not column_exists(conn, "scene_vec", "content_hash"):
        conn.execute("ALTER TABLE scene_vec ADD COLUMN content_hash TEXT")
