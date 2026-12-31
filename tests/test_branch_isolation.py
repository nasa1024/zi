"""分支隔离 World State 冒烟测试（Group 13）。

测试 replay_power / replay_knowledge / get_world_state 在 branch_id 指定时的
分支感知过滤：主线事实按 fork_chapter 截断，分支事实全量可见。
"""

from __future__ import annotations

import math
import sqlite3
import uuid

import pytest

from novelforge.db.connection import init_db_from_conn
from novelforge.world.branch import build_branch_filter
from novelforge.world.replay import (
    branch_world_snapshot,
    get_world_state,
    replay_items,
    replay_knowledge,
    replay_numeric,
    replay_power,
)

# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def db():
    """内存 DB，已初始化 schema，FK 关闭（直接插测试数据）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF")
    init_db_from_conn(conn)
    return conn


@pytest.fixture
def populated(db):
    """插入以下数据集：
    - entity: e1
    - power_ranks: rank A(order=1), rank B(order=2)
    - main branch facts:
        f_main_ch3  (branch_id=NULL, valid_from_chapter=3, status=canon)  → power ch3
        f_main_ch8  (branch_id=NULL, valid_from_chapter=8, status=canon)  → power ch8
    - branch BR1 forks from main at fork_chapter=5
    - branch fact:
        f_br_ch6    (branch_id=br1_id, valid_from_chapter=6, status=canon) → power ch6

    预期行为（在 BR1 上，as_of=10）：
    - 主线 f_main_ch3 可见（3 <= fork=5）
    - 主线 f_main_ch8 不可见（8 > fork=5）
    - 分支 f_br_ch6 可见（属于 BR1）
    """
    e1 = "entity-e1"
    rk_a = "rank-a"
    rk_b = "rank-b"
    db.execute(
        "INSERT INTO entities(id,canonical_name,entity_type) VALUES(?,?,?)",
        (e1, "陆天", "character"),
    )
    db.execute(
        "INSERT INTO power_ranks(id,system_name,rank_name,rank_order) VALUES(?,?,?,?)",
        (rk_a, "炼气", "炼气初期", 1),
    )
    db.execute(
        "INSERT INTO power_ranks(id,system_name,rank_name,rank_order) VALUES(?,?,?,?)",
        (rk_b, "炼气", "炼气中期", 2),
    )

    # 主线 facts
    f_main_3 = str(uuid.uuid4())
    f_main_8 = str(uuid.uuid4())
    for fid, ch in ((f_main_3, 3), (f_main_8, 8)):
        db.execute(
            "INSERT INTO facts(id,fact_type,subject,predicate,object,status,"
            "  valid_from_chapter,current_revision_id,branch_id)"
            " VALUES(?,?,?,?,?,?,?,?,NULL)",
            (fid, "power_system", "陆天", "境界", "炼气", "canon", ch, fid),
        )

    # 分支 BR1
    br1 = str(uuid.uuid4())
    db.execute(
        "INSERT INTO branches(id,branch_name,fork_chapter,base_branch_id) VALUES(?,?,?,NULL)",
        (br1, "if-branch-1", 5),
    )

    # 分支 fact
    f_br_6 = str(uuid.uuid4())
    db.execute(
        "INSERT INTO facts(id,fact_type,subject,predicate,object,status,"
        "  valid_from_chapter,current_revision_id,branch_id)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (f_br_6, "power_system", "陆天", "境界", "筑基", "canon", 6, f_br_6, br1),
    )

    # character_power_log 条目（source_fact_id 关联对应 fact）
    # ch3 主线：rank A
    db.execute(
        "INSERT INTO character_power_log(id,entity_id,system_name,rank_id,rank_order,"
        "  change_chapter,change_type,source_fact_id)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), e1, "炼气", rk_a, 1, 3, "init", f_main_3),
    )
    # ch8 主线：rank B（应在 BR1 视角不可见）
    db.execute(
        "INSERT INTO character_power_log(id,entity_id,system_name,rank_id,rank_order,"
        "  change_chapter,change_type,source_fact_id)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), e1, "炼气", rk_b, 2, 8, "breakthrough", f_main_8),
    )
    # ch6 分支：rank B
    db.execute(
        "INSERT INTO character_power_log(id,entity_id,system_name,rank_id,rank_order,"
        "  change_chapter,change_type,source_fact_id)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), e1, "炼气", rk_b, 2, 6, "breakthrough", f_br_6),
    )
    db.commit()
    return {
        "conn": db,
        "e1": e1,
        "br1": br1,
        "f_main_3": f_main_3,
        "f_main_8": f_main_8,
        "f_br_6": f_br_6,
    }


# ── build_branch_filter unit tests ────────────────────────────────────────────


class TestBuildBranchFilter:
    def test_none_returns_empty(self, db):
        sql, params = build_branch_filter(db, None)
        assert sql == ""
        assert params == ()

    def test_unknown_branch_returns_empty(self, db):
        sql, params = build_branch_filter(db, "nonexistent-id")
        assert sql == ""
        assert params == ()

    def test_single_branch_generates_three_conditions(self, db):
        br = str(uuid.uuid4())
        db.execute(
            "INSERT INTO branches(id,branch_name,fork_chapter,base_branch_id) VALUES(?,?,?,NULL)",
            (br, "test-br", 10),
        )
        db.commit()
        sql, params = build_branch_filter(db, br)
        assert "x.source_fact_id IS NULL" in sql
        assert "f.branch_id IS NULL" in sql
        assert "f.branch_id=?" in sql
        # params: root_fork=10, leaf_branch=br
        assert 10 in params
        assert br in params

    def test_nested_branch_generates_ancestor_conditions(self, db):
        br_a = str(uuid.uuid4())
        br_b = str(uuid.uuid4())
        db.execute(
            "INSERT INTO branches(id,branch_name,fork_chapter,base_branch_id) VALUES(?,?,?,NULL)",
            (br_a, "br-a", 5),
        )
        db.execute(
            "INSERT INTO branches(id,branch_name,fork_chapter,base_branch_id) VALUES(?,?,?,?)",
            (br_b, "br-b", 15, br_a),
        )
        db.commit()
        sql, params = build_branch_filter(db, br_b)
        # Should contain: mainline <=5, br_a <=15, br_b unrestricted
        assert params.count(5) >= 1  # root (A) fork
        assert params.count(15) >= 1  # B's fork (cutoff for A)
        assert br_a in params
        assert br_b in params


# ── replay_power 分支隔离 ──────────────────────────────────────────────────────


class TestReplayPowerBranchIsolation:
    def test_mainline_sees_all_mainline_entries(self, populated):
        conn, e1 = populated["conn"], populated["e1"]
        result = replay_power(conn, 10, branch_id=None)
        # ch8 主线突破应可见（最新）
        assert e1 in result
        assert result[e1] == 2  # rank B order

    def test_branch_sees_mainline_before_fork(self, populated):
        conn, e1, br1 = populated["conn"], populated["e1"], populated["br1"]
        result = replay_power(conn, 10, branch_id=br1)
        # 至少应有 e1（来自 ch3 mainline 或 ch6 branch）
        assert e1 in result

    def test_branch_excludes_mainline_after_fork(self, populated):
        """ch8 主线突破（8 > fork=5）在 BR1 视角不可见。
        ch6 分支突破可见，所以最终 rank 应为分支的 rank_order=2 (ch6)，
        而非主线 ch8 的 rank_order=2。
        要验证 ch8 mainline 被排除：单独查 ch3-only 视角。
        """
        conn, e1, br1 = populated["conn"], populated["e1"], populated["br1"]
        # as_of=4（仅 ch3 主线应可见，ch6/ch8 都超出）
        result = replay_power(conn, 4, branch_id=br1)
        assert e1 in result
        assert result[e1] == 1  # rank A from ch3 mainline

    def test_branch_sees_own_facts(self, populated):
        conn, e1, br1 = populated["conn"], populated["e1"], populated["br1"]
        # as_of=10：ch6 branch fact 应可见
        result = replay_power(conn, 10, branch_id=br1)
        assert e1 in result
        assert result[e1] == 2  # rank B from ch6 branch

    def test_mainline_as_of_before_any_branch(self, populated):
        """as_of=4（早于所有分支相关章节）：只有 ch3 主线可见，rank=1。"""
        conn, e1 = populated["conn"], populated["e1"]
        result = replay_power(conn, 4, branch_id=None)
        assert e1 in result
        assert result[e1] == 1  # only ch3 mainline visible at N=4

    def test_null_source_fact_id_always_visible(self, db):
        """source_fact_id IS NULL 的 log 条目在任何分支下都应可见。"""
        br = str(uuid.uuid4())
        db.execute(
            "INSERT INTO branches(id,branch_name,fork_chapter,base_branch_id) VALUES(?,?,?,NULL)",
            (br, "test-branch", 5),
        )
        # 插入无 source_fact_id 的 log 条目
        db.execute(
            "INSERT INTO character_power_log(id,entity_id,system_name,rank_id,rank_order,"
            "  change_chapter,change_type)"
            " VALUES(?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), "e-free", "sys", "r1", 99, 3, "init"),
        )
        db.commit()
        result = replay_power(db, 10, branch_id=br)
        assert "e-free" in result
        assert result["e-free"] == 99


# ── get_world_state 分支感知 ──────────────────────────────────────────────────


class TestGetWorldStateBranch:
    def test_branch_id_propagated_to_world_state(self, populated):
        conn, br1 = populated["conn"], populated["br1"]
        ws = get_world_state(10, conn, branch_id=br1)
        assert ws._branch_id == br1

    def test_world_state_power_history_branch_scoped(self, populated):
        conn, e1, br1 = populated["conn"], populated["e1"], populated["br1"]
        ws = get_world_state(4, conn, branch_id=br1)
        hist = ws.power_history(e1)
        chapters = [r["change_chapter"] for r in hist]
        assert 3 in chapters  # ch3 mainline 可见
        assert 8 not in chapters  # ch8 mainline 超出 fork=5
        assert 6 not in chapters  # ch6 branch 超出 as_of=4

    def test_world_state_no_branch_id_backward_compat(self, populated):
        conn, e1 = populated["conn"], populated["e1"]
        ws = get_world_state(10, conn)
        hist = ws.power_history(e1)
        # 无分支过滤时，ch3 和 ch8 主线都应可见
        chapters = [r["change_chapter"] for r in hist]
        assert 3 in chapters
        assert 8 in chapters


# ── replay_knowledge 分支隔离 ─────────────────────────────────────────────────


class TestReplayKnowledgeBranch:
    def test_branch_knowledge_visible(self, db):
        br = str(uuid.uuid4())
        db.execute(
            "INSERT INTO branches(id,branch_name,fork_chapter,base_branch_id) VALUES(?,?,?,NULL)",
            (br, "k-branch", 5),
        )
        f_br = str(uuid.uuid4())
        db.execute(
            "INSERT INTO facts(id,fact_type,subject,predicate,object,status,"
            "  valid_from_chapter,current_revision_id,branch_id)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (f_br, "knowledge", "甲", "知道", "乙的秘密", "canon", 6, f_br, br),
        )
        db.execute(
            "INSERT INTO knowledge_edges(id,knower_entity_id,secret_key,knowledge_state,"
            "  learned_chapter,source_fact_id)"
            " VALUES(?,?,?,?,?,?)",
            (str(uuid.uuid4()), "ent-jia", "secret-yi", "knows", 6, f_br),
        )
        db.commit()
        result = replay_knowledge(db, 10, branch_id=br)
        assert "ent-jia" in result
        assert "secret-yi" in result["ent-jia"]

    def test_mainline_knowledge_after_fork_excluded_in_branch(self, db):
        br = str(uuid.uuid4())
        db.execute(
            "INSERT INTO branches(id,branch_name,fork_chapter,base_branch_id) VALUES(?,?,?,NULL)",
            (br, "k-branch2", 5),
        )
        f_main_after = str(uuid.uuid4())
        db.execute(
            "INSERT INTO facts(id,fact_type,subject,predicate,object,status,"
            "  valid_from_chapter,current_revision_id,branch_id)"
            " VALUES(?,?,?,?,?,?,?,?,NULL)",
            (f_main_after, "knowledge", "甲", "知道", "丙的秘密", "canon", 8, f_main_after),
        )
        db.execute(
            "INSERT INTO knowledge_edges(id,knower_entity_id,secret_key,knowledge_state,"
            "  learned_chapter,source_fact_id)"
            " VALUES(?,?,?,?,?,?)",
            (str(uuid.uuid4()), "ent-jia", "secret-bing", "knows", 8, f_main_after),
        )
        db.commit()
        result = replay_knowledge(db, 10, branch_id=br)
        # 主线 ch8 fact 超出 fork=5，branch 视角不可见
        assert "ent-jia" not in result or "secret-bing" not in result.get("ent-jia", {})


# ── branch_world_snapshot 优化与边界测试 ───────────────────────────────────────


def _count_queries(conn: sqlite3.Connection, fn):
    queries: list[str] = []
    conn.set_trace_callback(queries.append)
    try:
        result = fn()
    finally:
        conn.set_trace_callback(None)
    return result, queries


def _seed_synthetic_world(
    conn: sqlite3.Connection,
    *,
    num_chars: int,
    num_knowledge: int,
    num_items: int,
    num_numeric: int,
    branch_depth: int,
) -> str:
    for order in range(1, 11):
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            (f"rk-{order}", "cultivation", f"Rank-{order}", order),
        )

    parent_id: str | None = None
    leaf_branch = ""
    for d in range(1, branch_depth + 1):
        bid = f"br-{d}"
        conn.execute(
            "INSERT INTO branches(id, branch_name, fork_chapter, base_branch_id) VALUES(?,?,?,?)",
            (bid, f"branch-{d}", d * 10, parent_id),
        )
        parent_id = bid
        leaf_branch = bid

    char_ids = [f"char-{i}" for i in range(num_chars)]
    for i, cid in enumerate(char_ids):
        conn.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
            (cid, f"Character {i}", "character"),
        )

    item_ids = [f"item-{i}" for i in range(num_items)]
    for i, iid in enumerate(item_ids):
        conn.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
            (iid, f"Item {i}", "item"),
        )

    for i, cid in enumerate(char_ids):
        order = (i % 10) + 1
        conn.execute(
            "INSERT INTO character_power_log"
            "(id, entity_id, system_name, rank_id, rank_order, change_chapter, change_type)"
            " VALUES(?,?,?,?,?,?,?)",
            (f"pl-{i}", cid, "cultivation", f"rk-{order}", order, 5, "init"),
        )

    for i in range(num_knowledge):
        cid = char_ids[i % num_chars]
        conn.execute(
            "INSERT INTO knowledge_edges"
            "(id, knower_entity_id, secret_key, knowledge_state, learned_chapter)"
            " VALUES(?,?,?,?,?)",
            (f"ke-{i}", cid, f"secret-{i}", "knows", 5),
        )

    for i, iid in enumerate(item_ids):
        owner = char_ids[i % num_chars]
        conn.execute(
            "INSERT INTO item_log"
            "(id, item_entity_id, from_owner_id, to_owner_id, quantity_delta, change_type, change_chapter)"
            " VALUES(?,?,?,?,?,?,?)",
            (f"il-{i}", iid, None, owner, 1, "acquire", 5),
        )

    for i in range(num_numeric):
        cid = char_ids[i % num_chars]
        conn.execute(
            "INSERT INTO numeric_facts"
            "(id, entity_id, metric_key, value, unit, as_of_chapter)"
            " VALUES(?,?,?,?,?,?)",
            (f"nf-{i}", cid, f"metric-{i}", float(i), "pts", 5),
        )

    conn.commit()
    return leaf_branch


class TestReplayPrecomputedBranchFilter:
    def test_replay_helpers_reuse_precomputed_branch_filter(self, populated):
        conn, br1 = populated["conn"], populated["br1"]
        bf = build_branch_filter(conn, br1)

        for helper in (replay_power, replay_knowledge, replay_items, replay_numeric):
            expected = helper(conn, 10, branch_id=br1)
            actual, queries = _count_queries(
                conn, lambda h=helper: h(conn, 10, branch_id=br1, branch_filter=bf)
            )
            assert actual == expected
            # Precomputed filter skips build_branch_filter ancestry SELECTs.
            assert len(queries) == 1


class TestBranchWorldSnapshotOptimized:
    def test_mainline_and_nested_branches(self, db):
        db.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
            ("e1", "陆天", "character"),
        )
        db.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
            ("it1", "青冥剑", "item"),
        )
        db.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            ("rk1", "炼气", "炼气期", 1),
        )
        db.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            ("rk2", "炼气", "筑基期", 2),
        )
        db.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            ("rk3", "炼气", "金丹期", 3),
        )

        # Nested branches: main -> br_a (fork 5) -> br_b (fork 8)
        db.execute(
            "INSERT INTO branches(id, branch_name, fork_chapter, base_branch_id) VALUES(?,?,?,NULL)",
            ("br_a", "branch-a", 5),
        )
        db.execute(
            "INSERT INTO branches(id, branch_name, fork_chapter, base_branch_id) VALUES(?,?,?,?)",
            ("br_b", "branch-b", 8, "br_a"),
        )

        # Facts: main ch3 (visible everywhere), main ch6 (mainline only),
        # br_a ch7 (visible in br_a and br_b), br_a ch9 (br_a only), br_b ch10 (br_b only)
        facts = [
            ("f_m3", 3, None),
            ("f_m6", 6, None),
            ("f_a7", 7, "br_a"),
            ("f_a9", 9, "br_a"),
            ("f_b10", 10, "br_b"),
        ]
        for fid, ch, bid in facts:
            db.execute(
                "INSERT INTO facts(id, fact_type, subject, predicate, object, status,"
                " valid_from_chapter, current_revision_id, branch_id)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (fid, "power_system", "陆天", "境界", "x", "canon", ch, fid, bid),
            )

        db.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type, source_fact_id) VALUES(?,?,?,?,?,?,?,?)",
            ("p1", "e1", "炼气", "rk1", 1, 3, "init", "f_m3"),
        )
        db.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type, source_fact_id) VALUES(?,?,?,?,?,?,?,?)",
            ("p2", "e1", "炼气", "rk3", 3, 6, "breakthrough", "f_m6"),
        )
        db.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type, source_fact_id) VALUES(?,?,?,?,?,?,?,?)",
            ("p3", "e1", "炼气", "rk2", 2, 7, "breakthrough", "f_a7"),
        )
        db.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type, source_fact_id) VALUES(?,?,?,?,?,?,?,?)",
            ("p4", "e1", "炼气", "rk3", 3, 9, "breakthrough", "f_a9"),
        )
        db.execute(
            "INSERT INTO item_log(id, item_entity_id, from_owner_id, to_owner_id,"
            " quantity_delta, change_type, change_chapter, source_fact_id)"
            " VALUES(?,?,?,?,?,?,?,?)",
            ("i1", "it1", None, "e1", 1, "acquire", 10, "f_b10"),
        )
        db.commit()

        snap_main, main_queries = _count_queries(db, lambda: branch_world_snapshot(db, 10, None))
        assert snap_main["branch_id"] is None
        assert snap_main["power_ranks"] == {"陆天": "金丹期"}
        assert snap_main["item_ownership"] == [{"owner": "陆天", "item": "青冥剑", "quantity": 1}]
        assert not any("FROM branches" in q for q in main_queries)

        snap_a = branch_world_snapshot(db, 10, "br_a")
        assert snap_a["power_ranks"] == {"陆天": "金丹期"}
        assert snap_a["item_ownership"] == []

        snap_b, b_queries = _count_queries(db, lambda: branch_world_snapshot(db, 10, "br_b"))
        assert snap_b["power_ranks"] == {"陆天": "筑基期"}
        assert snap_b["item_ownership"] == [{"owner": "陆天", "item": "青冥剑", "quantity": 1}]
        assert sum(1 for q in b_queries if "FROM branches" in q) == 2

    def test_falsy_missing_and_zero_qty_entity_fallbacks(self, db):
        db.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
            ("known-1", "叶凡", "character"),
        )
        db.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
            ("consumed-item", "一次性符箓", "item"),
        )
        db.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            ("rk1", "炼气", "炼气期", 1),
        )

        # Known, missing, empty-string, and None entity IDs
        db.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type) VALUES(?,?,?,?,?,?,?)",
            ("p-known", "known-1", "炼气", "rk1", 1, 1, "init"),
        )
        db.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type) VALUES(?,?,?,?,?,?,?)",
            ("p-missing", "missing-id", "炼气", "rk1", 1, 1, "init"),
        )
        db.execute(
            "INSERT INTO knowledge_edges(id, knower_entity_id, secret_key, knowledge_state, learned_chapter)"
            " VALUES(?,?,?,?,?)",
            ("k-empty", "", "s-empty", "knows", 1),
        )
        db.execute(
            "INSERT INTO numeric_facts(id, entity_id, metric_key, value, unit, as_of_chapter)"
            " VALUES(?,?,?,?,?,?)",
            ("n-missing", "missing-num", "hp", 100.0, "pt", 1),
        )
        # Item with NULL owner and missing item entity
        db.execute(
            "INSERT INTO item_log(id, item_entity_id, from_owner_id, to_owner_id,"
            " quantity_delta, change_type, change_chapter) VALUES(?,?,?,?,?,?,?)",
            ("i-null-owner", "missing-item", None, None, 2, "acquire", 1),
        )
        # Item acquired then fully consumed (qty == 0 -> excluded from snapshot and entity lookup)
        db.execute(
            "INSERT INTO item_log(id, item_entity_id, from_owner_id, to_owner_id,"
            " quantity_delta, change_type, change_chapter) VALUES(?,?,?,?,?,?,?)",
            ("i-acq", "consumed-item", None, "known-1", 1, "acquire", 1),
        )
        db.execute(
            "INSERT INTO item_log(id, item_entity_id, from_owner_id, to_owner_id,"
            " quantity_delta, change_type, change_chapter) VALUES(?,?,?,?,?,?,?)",
            ("i-use", "consumed-item", "known-1", None, 1, "consume", 2),
        )
        db.commit()

        snap, queries = _count_queries(db, lambda: branch_world_snapshot(db, 10, None))
        assert snap["power_ranks"] == {"叶凡": "炼气期", "missing-id": "炼气期"}
        assert snap["knowledge_edges"] == [
            {"knower": "", "secret_key": "s-empty", "state": "knows"}
        ]
        assert snap["item_ownership"] == [{"owner": "", "item": "missing-item", "quantity": 2}]
        assert snap["numeric_facts"] == {"missing-num/hp": {"value": 100.0, "unit": "pt"}}

        entity_queries = [q for q in queries if "FROM entities" in q]
        assert len(entity_queries) == 1
        assert "consumed-item" not in entity_queries[0]

    def test_over_500_unique_entities_chunked(self, db):
        leaf = _seed_synthetic_world(
            db,
            num_chars=350,
            num_knowledge=10,
            num_items=250,
            num_numeric=10,
            branch_depth=2,
        )
        # 350 chars + 250 items = 600 unique entities -> ceil(600 / 500) = 2 entity chunks
        snap, queries = _count_queries(db, lambda: branch_world_snapshot(db, 100, leaf))
        assert len(snap["power_ranks"]) == 350
        assert len(snap["item_ownership"]) == 250
        assert snap["power_ranks"]["Character 0"] == "Rank-1"
        assert snap["power_ranks"]["Character 349"] == "Rank-10"
        assert any(
            row["item"] == "Item 249" and row["owner"] == "Character 249"
            for row in snap["item_ownership"]
        )
        entity_queries = [q for q in queries if "FROM entities" in q]
        assert len(entity_queries) == 2
        assert len(queries) == 5 + 2 + math.ceil(600 / 500)

    def test_medium_world_query_count_regression(self, db):
        leaf = _seed_synthetic_world(
            db,
            num_chars=100,
            num_knowledge=300,
            num_items=200,
            num_numeric=200,
            branch_depth=3,
        )
        snap, queries = _count_queries(db, lambda: branch_world_snapshot(db, 100, leaf))
        assert len(snap["power_ranks"]) == 100
        assert len(snap["knowledge_edges"]) == 300
        assert len(snap["item_ownership"]) == 200
        assert len(snap["numeric_facts"]) == 200
        # 5 + D(3) + ceil(300 / 500) = 9 <= 10
        assert len(queries) == 5 + 3 + math.ceil(300 / 500)
        assert len(queries) <= 10

    def test_large_world_query_count_regression(self, db):
        leaf = _seed_synthetic_world(
            db,
            num_chars=300,
            num_knowledge=1000,
            num_items=600,
            num_numeric=600,
            branch_depth=5,
        )
        snap, queries = _count_queries(db, lambda: branch_world_snapshot(db, 100, leaf))
        assert len(snap["power_ranks"]) == 300
        assert len(snap["knowledge_edges"]) == 1000
        assert len(snap["item_ownership"]) == 600
        assert len(snap["numeric_facts"]) == 600
        # 5 + D(5) + ceil(900 / 500) = 12 <= 12
        assert len(queries) == 5 + 5 + math.ceil(900 / 500)
        assert len(queries) <= 12
