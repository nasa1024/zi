"""Migration v26 -> v27: create l2_scenes_fts and backfill from l2_scenes.

Replaces linear Python prose scans during similar-scene lexical recall with an
indexed SQLite FTS5 BM25 table kept in sync with l2_scenes.
"""

from __future__ import annotations

import sqlite3

from novelforge.db.connection import rebuild_scenes_fts

from . import register, table_exists


@register("27")
def migrate_v27(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS l2_scenes_fts USING fts5(
            scene_id       UNINDEXED,
            chapter        UNINDEXED,
            summary_tok,
            scene_text_tok,
            tokenize = "unicode61 remove_diacritics 2"
        )
        """
    )
    if table_exists(conn, "l2_scenes"):
        rebuild_scenes_fts(conn, commit=False)
