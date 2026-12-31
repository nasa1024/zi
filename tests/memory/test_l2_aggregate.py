"""L2 场景聚合测试（§06.2.2）。

split_scenes 确定性切分；aggregate_chapter_scenes 写 l2_scenes 幂等 + 可选向量索引；
run_l2_window 回填窗口内缺 L2 的章。全程 FakeProvider，无网络。
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from novelforge.control_plane.budget import BudgetLedger
from novelforge.control_plane.llm.fake_provider import FakeProvider
from novelforge.control_plane.llm.gateway import LLMGateway
from novelforge.db.connection import connect, init_db, init_db_from_conn
from novelforge.memory.embedding import HashEmbedder
from novelforge.memory.l2_aggregate import (
    aggregate_chapter_scenes,
    pending_l2_chapters,
    run_l2_window,
    should_run_l2,
    split_scenes,
)


@pytest.fixture
def conn():
    c = connect(":memory:")
    init_db_from_conn(c)
    yield c
    c.close()


def _gw():
    return LLMGateway(FakeProvider(), BudgetLedger(max_tokens=200_000, max_usd=5.0))


def _seed_draft(conn, chapter: int):
    """在 draft_index 登记一章（run_l2_window 据此判定 pending）。"""
    conn.execute(
        "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, status)"
        " VALUES(?,?,?,?,?, 'committed')",
        (f"d{chapter}", chapter, 0, f"/tmp/ch{chapter}.md", "x"),
    )
    conn.commit()


# ── split_scenes ───────────────────────────────────────────────────────────────


class TestSplitScenes:
    def test_empty(self):
        assert split_scenes("") == []
        assert split_scenes("   \n  ") == []

    def test_single_block(self):
        out = split_scenes("叶凡走进荒古禁地，四下寂静无声。", max_scenes=6)
        assert out == ["叶凡走进荒古禁地，四下寂静无声。"]

    def test_split_on_markers(self):
        text = (
            "第一幕的内容写在这里，足够长来当一个场景。\n***\n第二幕在分隔线之后，同样写得足够长。"
        )
        out = split_scenes(text, max_scenes=6)
        assert len(out) == 2
        assert "第一幕" in out[0] and "第二幕" in out[1]

    def test_caps_at_max(self):
        parts = [
            f"这是第{i}个段落，内容写得足够长足够长足够长以避免被按长度合并进相邻段落里去，"
            "凑够四十字以上让它能独立成块参与封顶逻辑的检验。"
            for i in range(10)
        ]
        text = "\n\n".join(parts)
        out = split_scenes(text, max_scenes=4)
        assert len(out) <= 4
        # 末尾溢出段落被并入最后一个场景，不丢内容
        assert "第9个段落" in out[-1]

    def test_deterministic(self):
        text = "甲段足够长足够长足够长。\n\n乙段也足够长足够长足够长。\n\n丙段同样足够长足够长。"
        assert split_scenes(text, max_scenes=3) == split_scenes(text, max_scenes=3)

    def test_merges_short_fragments(self):
        """过短片段并入相邻场景，不单独成场景。"""
        text = "短。\n\n这是一个内容足够长的正常场景段落，应当独立成块不被合并。"
        out = split_scenes(text, max_scenes=6, min_chars=20)
        assert len(out) == 1
        assert "短" in out[0] and "正常场景" in out[0]


# ── aggregate_chapter_scenes ─────────────────────────────────────────────────


class TestAggregate:
    def test_writes_scenes(self, conn):
        text = "开场写得足够长足够长足够长。\n***\n转折写得足够长足够长足够长。"
        n = aggregate_chapter_scenes(conn, _gw(), 1, text, max_scenes=6)
        assert n == 2
        rows = conn.execute(
            "SELECT chapter, scene_seq, scene_text, summary FROM l2_scenes"
            " WHERE chapter=1 ORDER BY scene_seq"
        ).fetchall()
        assert [r["scene_seq"] for r in rows] == [0, 1]
        assert all(r["summary"] for r in rows)  # 摘要非空

    def test_idempotent(self, conn):
        text = "甲场景足够长足够长。\n***\n乙场景足够长足够长。"
        aggregate_chapter_scenes(conn, _gw(), 3, text, max_scenes=6)
        aggregate_chapter_scenes(conn, _gw(), 3, text, max_scenes=6)
        n = conn.execute("SELECT COUNT(*) AS c FROM l2_scenes WHERE chapter=3").fetchone()["c"]
        assert n == 2  # 不重复

    def test_revision_removes_stale_tail_and_vectors(self, conn):
        emb = HashEmbedder(dim=64)
        aggregate_chapter_scenes(
            conn,
            _gw(),
            4,
            "旧稿第一场足够长足够长。\n***\n旧稿第二场足够长足够长。",
            embedder=emb,
        )
        aggregate_chapter_scenes(
            conn,
            _gw(),
            4,
            "新稿只剩一个场景但内容足够长足够长。",
            embedder=None,
        )
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM l2_scenes WHERE chapter=4").fetchone()["c"] == 1
        )
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM scene_vec WHERE chapter=4").fetchone()["c"] == 0
        )
        row = conn.execute(
            "SELECT embedding_model, indexed_at FROM l2_scenes WHERE chapter=4"
        ).fetchone()
        assert row["embedding_model"] is None and row["indexed_at"] is None

    def test_degrade_without_gateway(self, conn):
        """无 gateway（LLM 不可用）也能写场景，摘要降级为截断原文。"""
        text = "一段没有 LLM 摘要时直接截断当摘要的正文，内容足够长足够长。"
        n = aggregate_chapter_scenes(conn, None, 5, text, max_scenes=6)
        assert n == 1
        row = conn.execute("SELECT summary FROM l2_scenes WHERE chapter=5").fetchone()
        assert row["summary"]  # 非空（截断原文）

    def test_maintenance_without_gateway_preserves_existing_summary(self, conn):
        text = "这一段正文保持不变，但已有摘要来自高质量模型。"
        aggregate_chapter_scenes(conn, None, 6, text)
        conn.execute("UPDATE l2_scenes SET summary='高质量场景摘要' WHERE chapter=6")
        conn.commit()

        aggregate_chapter_scenes(conn, None, 6, text, preserve_existing_summaries=True)
        row = conn.execute("SELECT summary FROM l2_scenes WHERE chapter=6").fetchone()
        assert row["summary"] == "高质量场景摘要"

    def test_with_embedder_indexes_vectors(self, conn):
        text = "施法场景足够长足够长。\n***\n战斗场景足够长足够长。"
        emb = HashEmbedder(dim=128)
        aggregate_chapter_scenes(conn, _gw(), 2, text, max_scenes=6, embedder=emb)
        nvec = conn.execute("SELECT COUNT(*) AS c FROM scene_vec WHERE chapter=2").fetchone()["c"]
        assert nvec == 2

    def test_embedding_failure_rolls_back_partial_scenes(self, conn):
        class BrokenEmbedder:
            name = "broken"
            version = "v1"
            dim = 8

            def embed(self, texts):
                raise RuntimeError("embedding unavailable")

        with pytest.raises(RuntimeError, match="embedding unavailable"):
            aggregate_chapter_scenes(
                conn,
                _gw(),
                7,
                "第一场足够长足够长。\n***\n第二场足够长足够长。",
                max_scenes=6,
                embedder=BrokenEmbedder(),
            )
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM l2_scenes WHERE chapter=7").fetchone()["c"] == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM scene_vec WHERE chapter=7").fetchone()["c"] == 0
        )

    def test_empty_text_no_rows(self, conn):
        assert aggregate_chapter_scenes(conn, _gw(), 9, "", max_scenes=6) == 0
        n = conn.execute("SELECT COUNT(*) AS c FROM l2_scenes WHERE chapter=9").fetchone()["c"]
        assert n == 0

    def test_empty_draft_skips_embedder_and_removes_stale_scenes(self, conn):
        class CountingEmbedder(HashEmbedder):
            def __init__(self) -> None:
                super().__init__(dim=32)
                self.batch_sizes: list[int] = []

            def embed(self, texts: list[str]) -> list[list[float]]:
                self.batch_sizes.append(len(texts))
                return super().embed(texts)

        emb = CountingEmbedder()
        aggregate_chapter_scenes(
            conn,
            _gw(),
            8,
            "旧第一场足够长足够长。\n***\n旧第二场足够长足够长。",
            embedder=emb,
        )
        assert emb.batch_sizes == [2]

        emb.batch_sizes.clear()
        assert aggregate_chapter_scenes(conn, _gw(), 8, "   ", embedder=emb) == 0
        assert emb.batch_sizes == []
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM l2_scenes WHERE chapter=8").fetchone()["c"] == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM scene_vec WHERE chapter=8").fetchone()["c"] == 0
        )

    @pytest.mark.parametrize(
        ("vecs_factory", "match"),
        [
            (lambda texts: [[1.0, 0.0]] * (len(texts) - 1), "数量不匹配"),
            (lambda texts: [[] for _ in texts], "空向量"),
        ],
    )
    def test_invalid_embedding_response_marks_failed_without_partial_rows(
        self, conn, vecs_factory, match
    ):
        _seed_draft(conn, 10)

        class InvalidEmbedder:
            name = "invalid"
            version = "v1"
            dim = 2

            def embed(self, texts: list[str]) -> list[list[float]]:
                return vecs_factory(texts)

        with pytest.raises(ValueError, match=match):
            aggregate_chapter_scenes(
                conn,
                _gw(),
                10,
                "第一场足够长足够长。\n***\n第二场足够长足够长。",
                embedder=InvalidEmbedder(),
            )
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM l2_scenes WHERE chapter=10").fetchone()["c"]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM scene_vec WHERE chapter=10").fetchone()["c"]
            == 0
        )
        row = conn.execute("SELECT l2_status FROM draft_index WHERE chapter=10").fetchone()
        assert row["l2_status"] == "failed"

    def test_concurrent_writer_succeeds_during_slow_io_and_embeds_in_one_batch(self, tmp_path):
        db_path = tmp_path / "l2_concurrent.db"
        conn = init_db(db_path)
        _seed_draft(conn, 1)
        conn.close()

        in_llm = threading.Event()
        release_llm = threading.Event()
        in_embed = threading.Event()
        release_embed = threading.Event()

        class BlockingGateway:
            def __init__(self) -> None:
                self.calls = 0

            def generate(self, tier, messages, *, system=None, max_tokens=200):
                self.calls += 1
                if self.calls == 1:
                    in_llm.set()
                    assert release_llm.wait(timeout=5.0)
                return SimpleNamespace(text=f"场景摘要{self.calls}")

        class BlockingBatchEmbedder(HashEmbedder):
            def __init__(self) -> None:
                super().__init__(dim=32)
                self.batch_sizes: list[int] = []

            def embed(self, texts: list[str]) -> list[list[float]]:
                self.batch_sizes.append(len(texts))
                in_embed.set()
                assert release_embed.wait(timeout=5.0)
                return super().embed(texts)

        gateway = BlockingGateway()
        embedder = BlockingBatchEmbedder()
        draft = "\n***\n".join(
            f"第{i}幕场景正文内容足够长以保持独立切分，角色在山门前展开行动。" for i in range(6)
        )

        result: dict[str, object] = {}

        def _run_aggregate() -> None:
            worker_conn = connect(db_path)
            try:
                result["count"] = aggregate_chapter_scenes(
                    worker_conn,
                    gateway,
                    1,
                    draft,
                    max_scenes=6,
                    embedder=embedder,
                )
            except BaseException as exc:
                result["error"] = exc
            finally:
                worker_conn.close()

        thread = threading.Thread(target=_run_aggregate)
        thread.start()

        writer_conn = connect(db_path)
        try:
            writer_conn.execute("PRAGMA busy_timeout = 200")
            assert in_llm.wait(timeout=5.0)
            writer_conn.execute(
                "INSERT INTO meta_kv(key, value) VALUES('concurrent_llm', 'ok')"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value"
            )
            writer_conn.commit()
            release_llm.set()

            assert in_embed.wait(timeout=5.0)
            writer_conn.execute(
                "INSERT INTO meta_kv(key, value) VALUES('concurrent_embed', 'ok')"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value"
            )
            writer_conn.commit()
            release_embed.set()

            thread.join(timeout=5.0)
            assert not thread.is_alive()
            assert "error" not in result
            assert result["count"] == 6
            assert gateway.calls == 6
            assert embedder.batch_sizes == [6]
            assert (
                writer_conn.execute(
                    "SELECT COUNT(*) AS c FROM l2_scenes WHERE chapter=1"
                ).fetchone()["c"]
                == 6
            )
            assert (
                writer_conn.execute(
                    "SELECT COUNT(*) AS c FROM scene_vec WHERE chapter=1"
                ).fetchone()["c"]
                == 6
            )
            assert (
                writer_conn.execute("SELECT l2_status FROM draft_index WHERE chapter=1").fetchone()[
                    "l2_status"
                ]
                == "completed"
            )
        finally:
            release_llm.set()
            release_embed.set()
            writer_conn.close()


# ── run_l2_window + 触发判定 ──────────────────────────────────────────────────


class TestWindow:
    def test_should_run_l2(self):
        assert should_run_l2(4, every_n=4) is True
        assert should_run_l2(8, every_n=4) is True
        assert should_run_l2(5, every_n=4) is False
        assert should_run_l2(0, every_n=4) is False

    def test_pending_excludes_aggregated(self, conn):
        for ch in (1, 2, 3):
            _seed_draft(conn, ch)
        aggregate_chapter_scenes(conn, _gw(), 2, "已聚合的一章正文足够长足够长。", max_scenes=6)
        pending = pending_l2_chapters(conn, up_to_chapter=3)
        assert pending == [1, 3]  # 2 已聚合被排除，顺序升序

    def test_pending_status_replays_even_when_legacy_scene_exists(self, conn):
        _seed_draft(conn, 4)
        conn.execute(
            "INSERT INTO l2_scenes(id,chapter,scene_seq,scene_text,summary)"
            " VALUES('legacy',4,0,'旧场景','旧摘要')"
        )
        conn.commit()
        assert pending_l2_chapters(conn, 4) == [4]

        out = run_l2_window(conn, None, 4, lambda _: "迁移后应从最新 L0 重放的新场景正文。")
        assert out["processed"] == 1
        row = conn.execute("SELECT l2_status FROM draft_index WHERE chapter=4").fetchone()
        assert row["l2_status"] == "completed"
        assert (
            "迁移后"
            in conn.execute("SELECT scene_text FROM l2_scenes WHERE chapter=4").fetchone()[
                "scene_text"
            ]
        )

    def test_only_latest_revision_controls_pending_state(self, conn):
        _seed_draft(conn, 5)
        conn.execute(
            "INSERT INTO draft_index(id,chapter,revision_round,file_path,sha256,status,l2_status)"
            " VALUES('d5r1',5,1,'/tmp/ch5r1.md','x','committed','completed')"
        )
        conn.execute(
            "INSERT INTO l2_scenes(id,chapter,scene_seq,scene_text,summary)"
            " VALUES('current5',5,0,'当前场景','当前摘要')"
        )
        conn.commit()
        assert pending_l2_chapters(conn, 5) == []

    def test_completed_without_scene_is_repairable(self, conn):
        _seed_draft(conn, 6)
        conn.execute("UPDATE draft_index SET l2_status='completed' WHERE chapter=6")
        conn.commit()
        assert pending_l2_chapters(conn, 6) == [6]

    def test_run_window_processes_pending(self, conn):
        for ch in (1, 2):
            _seed_draft(conn, ch)
        texts = {1: "第一章正文足够长足够长足够长。", 2: "第二章正文足够长足够长足够长。"}
        out = run_l2_window(
            conn, _gw(), up_to_chapter=2, draft_loader=lambda c: texts.get(c), max_scenes=6
        )
        assert out["processed"] == 2
        assert out["scenes"] >= 2
        n = conn.execute("SELECT COUNT(DISTINCT chapter) AS c FROM l2_scenes").fetchone()["c"]
        assert n == 2

    def test_run_window_skips_unloadable(self, conn):
        """draft_loader 返回 None 的章跳过，不报错。"""
        for ch in (1, 2):
            _seed_draft(conn, ch)
        out = run_l2_window(
            conn,
            _gw(),
            up_to_chapter=2,
            draft_loader=lambda c: "正文足够长足够长足够长。" if c == 1 else None,
            max_scenes=6,
        )
        assert out["processed"] == 1

    def test_aggregate_keeps_l2_scenes_fts_synchronized(self, conn):
        from novelforge.memory.recall import _lexical_rank_scenes

        aggregate_chapter_scenes(
            conn,
            None,
            1,
            "旧稿第一场：林枫在青云山门遭遇袭击。\n***\n旧稿第二场：玄铁矿洞坍塌。",
        )
        assert conn.execute("SELECT COUNT(*) FROM l2_scenes_fts").fetchone()[0] == 2
        assert len(_lexical_rank_scenes(conn, "玄铁矿洞", as_of=5, limit=5)) == 1

        # 修订后场景变少：尾部场景的 FTS 索引必须一并清理
        aggregate_chapter_scenes(
            conn,
            None,
            1,
            "新稿仅留一场：林枫独守青云山门。",
        )
        assert conn.execute("SELECT COUNT(*) FROM l2_scenes_fts").fetchone()[0] == 1
        assert _lexical_rank_scenes(conn, "玄铁矿洞", as_of=5, limit=5) == []
        assert len(_lexical_rank_scenes(conn, "青云山门", as_of=5, limit=5)) == 1
