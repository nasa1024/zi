"""Migration v24 -> v25: add nullable vec_blob column and composite lookup index to scene_vec.

Existing rows preserve vec_json with vec_blob=NULL so semantic recall falls back
to vec_json seamlessly without requiring an immediate full re-embed on startup.
"""

from __future__ import annotations

import sqlite3

from . import column_exists, register, table_exists


@register("25")
def migrate_v25(conn: sqlite3.Connection) -> None:
    if not table_exists(conn, "scene_vec"):
        return
    if not column_exists(conn, "scene_vec", "vec_blob"):
        conn.execute("ALTER TABLE scene_vec ADD COLUMN vec_blob BLOB")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_scene_vec_lookup ON scene_vec(model, version, dim, chapter)"
    )
