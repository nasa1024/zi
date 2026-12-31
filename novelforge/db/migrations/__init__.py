"""Schema migration runner for NovelForge novel.db.

migrate(conn) checks current schema_version in meta_kv and applies all pending
migrations in order. Each migration is idempotent (uses IF NOT EXISTS checks).

Usage:
    from novelforge.db.migrations import migrate, check_and_migrate
    old_v, new_v = migrate(conn)
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from novelforge import SCHEMA_VERSION
from novelforge.db.connection import get_meta, set_meta

# Registry: version string → migration function
_MIGRATIONS: dict[str, Callable[[sqlite3.Connection], None]] = {}


def register(version: str):
    def decorator(fn):
        _MIGRATIONS[version] = fn
        return fn

    return decorator


# ── 公共辅助 ──────────────────────────────────────────────────────────────────


def column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r[1] == column for r in rows)


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def get_db_version(conn: sqlite3.Connection) -> str:
    """读取当前数据库 schema 版本（不触发迁移）。"""
    return get_meta(conn, "schema_version") or "1"


# ── 核心运行器 ────────────────────────────────────────────────────────────────


def migrate(conn: sqlite3.Connection) -> tuple[str, str]:
    """Apply all pending migrations.

    Returns:
        (old_version, new_version) — same string means nothing was applied.
    """
    # 延迟导入，确保所有版本模块已注册
    from . import (  # noqa: F401
        v3,
        v4,
        v5,
        v6,
        v7,
        v8,
        v9,
        v10,
        v11,
        v12,
        v13,
        v14,
        v15,
        v16,
        v17,
        v18,
        v19,
        v20,
        v21,
        v22,
        v23,
        v24,
        v25,
        v26,
        v27,
    )

    current = get_meta(conn, "schema_version") or "1"
    applied = []
    # 数值序比较：字符串序到 v10 会错（"10" < "9"）
    for v, fn in sorted(_MIGRATIONS.items(), key=lambda kv: int(kv[0])):
        if int(v) > int(current):
            try:
                fn(conn)
                set_meta(conn, "schema_version", v)
                conn.commit()
                applied.append(v)
            except Exception as exc:
                conn.rollback()
                raise RuntimeError(f"迁移 →v{v} 失败: {exc}") from exc
    new_version = get_meta(conn, "schema_version") or current
    return current, new_version


def check_and_migrate(conn: sqlite3.Connection) -> None:
    """启动期门控：迁移失败或未到达当前版本时直接中断启动。"""
    import sys

    current = get_meta(conn, "schema_version") or "1"
    if current == SCHEMA_VERSION:
        return
    old, new = migrate(conn)
    if new != SCHEMA_VERSION:
        raise RuntimeError(f"DB 迁移未到达当前 schema 版本：{old} → {new}，期望 {SCHEMA_VERSION}")
    if old != new:
        print(f"[NovelForge] DB 迁移 {old} → {new}", file=sys.stderr)
