"""Migration v23 -> v24: add composite indexes on pipeline_run for sorted lookups.

Covers both project-wide and chapter-filtered queries ordered by started_at DESC
without requiring SQLite temporary B-tree sorting.
"""

from __future__ import annotations

import sqlite3

from . import register, table_exists


@register("24")
def migrate_v24(conn: sqlite3.Connection) -> None:
    if not table_exists(conn, "pipeline_run"):
        return
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pipeline_run_project_started"
        " ON pipeline_run(project_id, started_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pipeline_run_project_chapter_started"
        " ON pipeline_run(project_id, chapter, started_at DESC)"
    )
