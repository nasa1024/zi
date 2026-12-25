"""craft 提示块的上下文质量：爽点块不漏口号/不造义务、伏笔结算按项目语言。全部确定性、无网络。"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from novelforge.config import NovelForgeConfig
from novelforge.craft import foreshadow_settle as fsettle
from novelforge.craft import payoff_reactions as pr
from novelforge.db.connection import init_db, init_db_from_conn, set_meta
from tests.test_v22_f1_promise_ledger import _ctx as _ledger_ctx
from tests.test_v22_f1_promise_ledger import _fs
from tests.test_v22_f5_payoff_reactions import (
    _ROUTING_MARKERS,
    _cast,
    _commit_chapter,
    _entity,
    _store_contract,
)

_SOLO = [{"seq": 1, "beat_type": "payoff_beat", "summary": "林凡闭关突破，周身灵气翻涌"}]
_PUBLIC = [{"seq": 1, "beat_type": "payoff_beat", "summary": "林凡当众打脸赵师兄"}]
_PLAIN = [{"seq": 1, "beat_type": "setup", "summary": "收拾残局", "value_axis": "动→静"}]


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    init_db_from_conn(c)
    yield c
    c.close()


# ── 爽点块 ────────────────────────────────────────────────────────────────────


class TestPayoffBrief:
    def test_no_slogan_in_brief_or_repair_text(self, conn):
        beats = [dict(_SOLO[0], witnesses=["王长老"])]
        zh = pr.draft_brief(conn, 5, {"beats": beats}, language="zh-CN", cfg=NovelForgeConfig())
        en = pr.draft_brief(
            conn,
            5,
            {"beats": [dict(beats[0], summary="Lin Fan wins")]},
            language="en-US",
            cfg=NovelForgeConfig(),
        )
        assert zh.splitlines()[0].startswith("## 爽点三段式") and len(zh.splitlines()) == 2
        assert "看对方怎么输" not in zh and "watching the other side" not in en
        issue = pr._crowd_only_issue(["王长老"], [], en=False)
        assert "看对方怎么输" not in issue["fix"] and "让反应落到具体人物身上" in issue["fix"]

    def test_solo_payoff_does_not_ask_for_onlookers(self, conn):
        cfg = NovelForgeConfig()
        zh = pr.draft_brief(conn, 5, {"beats": _SOLO}, language="zh-CN", cfg=cfg)
        assert "无需安排旁观者" in zh and "可安排对手或旁观者" not in zh
        en = pr.draft_brief(
            conn,
            5,
            {"beats": [dict(_SOLO[0], summary="Lin Fan breaks through")]},
            language="en-US",
            cfg=cfg,
        )
        assert "no onlookers are needed" in en and "put a rival or onlookers" not in en
        assert not pr._CJK_RE.search(en)
        # 全是独处拍：标题不再提"在场者反应"；有在场者要求的拍，标题照旧
        assert zh.splitlines()[0] == "## 爽点（动作→收获重要性展示）"
        assert en.splitlines()[0] == "## Payoff beats (action → why the gain matters)"
        # 本拍写明要有人看着（打脸/当众）：照旧要求在场者
        public = pr.draft_brief(conn, 5, {"beats": _PUBLIC}, language="zh-CN", cfg=cfg)
        assert "可安排对手或旁观者在场" in public
        assert public.splitlines()[0] == "## 爽点三段式（动作→在场者反应→收获重要性展示）"

    def test_summary_is_cut_at_a_boundary(self):
        text = (
            "Lin Fan finally lets the crowd see what the old sword can really do, whatever it costs"
        )
        out = pr._clip_summary(text, 60)
        assert out.endswith("…") and out[:-1] in text and not out[:-1].endswith("cro")
        assert text.startswith(out[:-1].rstrip()) and " " not in out[-2:]
        zh = "林凡在众人面前亮出残剑，剑意一出，全场鸦雀无声，赵师兄当场认输，长老们面面相觑，再无人敢质疑"
        assert pr._clip_summary(zh, 30) == "林凡在众人面前亮出残剑，剑意一出，全场鸦雀无声…"
        assert pr._clip_summary("短摘要", 60) == "短摘要"
        # 前 limit 个字符同属一个拉丁词：词界回退后为空，硬截而不是只剩「…」
        assert pr._clip_summary("x" * 100, 70) == "x" * 70 + "…"


class TestPendingAftermath:
    @pytest.fixture
    def db(self, tmp_path):
        value = init_db(tmp_path / "novel.db")
        self.path = tmp_path / "novel.db"
        _cast(value)
        yield value
        value.close()

    def _brief(self, db):
        return pr.draft_brief(db, 5, {}, language="zh-CN", cfg=NovelForgeConfig())

    def test_named_character_reaction_means_no_obligation(self, db):
        # 契约没点名在场者；成稿里具名的赵师兄血色全无、瘫坐，余波已经写了
        _store_contract(db, 4, _SOLO)
        _commit_chapter(
            db, self.path, 4, "林凡闭关突破。赵师兄面色惨白，血色全无，瘫坐在地。", _SOLO
        )
        assert "第4章的爽点" not in self._brief(db)
        assert pr.craft_checks(_ctx(db, 5, "林凡缓缓睁眼。")) == []

    def test_missing_aftermath_cites_summary_not_pronoun(self, db):
        _store_contract(db, 4, _SOLO)
        _commit_chapter(db, self.path, 4, "林凡闭关突破，周身灵气翻涌。", _SOLO)
        brief = self._brief(db)
        assert "第4章的爽点「林凡闭关突破，周身灵气翻涌」还没有写出可见反应" in brief
        assert "他们" not in brief
        assert not any(marker in brief for marker in _ROUTING_MARKERS)

    def test_aliases_of_named_characters_count(self, db):
        db.execute(
            "INSERT INTO entity_aliases(id, entity_id, alias) VALUES('a1',"
            " (SELECT id FROM entities WHERE canonical_name='赵师兄'), '赵老四')"
        )
        db.commit()
        _store_contract(db, 4, _SOLO)
        _commit_chapter(db, self.path, 4, "林凡闭关突破。赵老四颤抖着后退，血色全无。", _SOLO)
        assert "第4章的爽点" not in self._brief(db)

    def test_craft_checks_accepts_a_named_characters_aftermath(self, db):
        # 契约没点名在场者，第4章没写反应；第5章用具名角色写了余波 → 不再报 deferred
        _store_contract(db, 4, _SOLO)
        _commit_chapter(db, self.path, 4, "林凡闭关突破，周身灵气翻涌。", _SOLO)
        assert "第4章的爽点" in self._brief(db)
        deferred = lambda draft: [  # noqa: E731
            i
            for i in pr.craft_checks(_ctx(db, 5, draft))
            if i["category"] == "craft.payoff_reaction_deferred"
        ]
        assert deferred("林凡缓缓睁眼，窗外落雪。")
        assert not deferred("消息传开，赵师兄脸色大变，半晌说不出话。")

    def test_roster_is_not_capped_by_project_size(self, db):
        # 角色数超过旧上限后，按名字排序靠后的人物仍参与检测
        for i in range(91):
            _entity(db, f"丁{i:02d}号")
        db.commit()
        _store_contract(db, 4, _SOLO)
        _commit_chapter(db, self.path, 4, "林凡闭关突破。赵师兄血色全无，瘫坐在地。", _SOLO)
        assert "第4章的爽点" not in self._brief(db)


def _ctx(conn, chapter, draft):
    from novelforge.control_plane.skill_base import SkillContext

    return SkillContext(
        project_id="p",
        target_chapter=chapter,
        mode="human_gate",
        as_of_chapter=chapter - 1,
        budget=None,
        llm=None,
        conn=conn,
        workspace={"draft_text": draft, "beats": _PLAIN},
    )


# ── 伏笔结算按项目语言 ─────────────────────────────────────────────────────────


class _Gateway:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply or {"settlements": [], "new_hooks": []}

    def generate_validated(self, tier, messages, *, parse, system, **kwargs):
        self.calls.append({"system": system, "user": messages[0].content})
        return SimpleNamespace(value=parse(json.dumps(self.reply)))


class TestSettleLanguage:
    def test_english_project_gets_english_prompt_and_labels(self, conn):
        set_meta(conn, "content_language", "en-US")
        _fs(
            conn,
            "fs_1",
            "The missing teapot",
            desc="Who took the brass teapot?",
            line_type="short",
            planted=1,
        )
        conn.commit()
        gateway = _Gateway(
            {
                "settlements": [],
                "new_hooks": [
                    {
                        "label": "The mayor's ultimatum",
                        "description": "Closing at the full moon",
                        "entity": "",
                    }
                ],
            }
        )
        draft = "Nora checked the shelf. " * 50
        fsettle.settle_foreshadow(gateway, "fast", conn, 3, draft)
        call = gateway.calls[0]
        assert call["system"] is fsettle._SETTLE_SYSTEM_EN
        assert call["user"].startswith("## Open foreshadowing\n- id=fs_1 label=The missing teapot")
        assert "[short · reader-visible]" in call["user"]
        assert not pr._CJK_RE.search(call["user"])
        assert not any(marker in call["user"] for marker in _ROUTING_MARKERS)
        row = conn.execute("SELECT label FROM foreshadow WHERE origin='settle'").fetchone()
        assert row["label"] == "The mayor's ultimatum"

    def test_chinese_project_and_unreadable_profile_keep_chinese(self, conn, monkeypatch):
        _fs(conn, "fs_1", "断剑之谜", desc="断剑从何而来", line_type="short")
        gateway = _Gateway()
        fsettle.settle_foreshadow(gateway, "fast", conn, 3, "林凡望着断剑。")
        assert gateway.calls[0]["system"] is fsettle._SETTLE_SYSTEM
        assert gateway.calls[0]["user"].startswith("## 未解伏笔列表\n")
        # profile 读取失败 → 退回中文
        set_meta(conn, "content_language", "en-US")
        monkeypatch.setattr(
            "novelforge.writing_profiles.get_project_writing_profile",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        fsettle.settle_foreshadow(gateway, "fast", conn, 4, "林凡望着断剑。")
        assert gateway.calls[1]["system"] is fsettle._SETTLE_SYSTEM

    def test_long_chapter_keeps_the_ending(self, conn):
        # 常见长度（约 1 万字）的中文章整章进入结算 prompt：中段句子在，没有省略标记
        zh = (
            "开头一句。"
            + "山风吹过石阶，灯火摇晃。" * 400
            + "中段独有的一句线索。"
            + "山风吹过石阶，灯火摇晃。" * 400
            + "最后一句收尾。"
        )
        assert len(zh) > 9500
        gateway = _Gateway()
        fsettle.settle_foreshadow(gateway, "fast", conn, 2, zh)
        assert zh in gateway.calls[0]["user"] and "中略" not in gateway.calls[0]["user"]
        # 超长才保留首尾，结尾仍在
        set_meta(conn, "content_language", "en-US")
        draft = "Opening line. " + "filler " * 5000 + "Final line of the chapter."
        fsettle.settle_foreshadow(gateway, "fast", conn, 2, draft)
        user = gateway.calls[1]["user"]
        assert "Opening line." in user and user.rstrip().endswith("Final line of the chapter.")
        assert "chars omitted" in user

    def test_english_new_hook_arbitration_is_word_level(self, conn):
        set_meta(conn, "content_language", "en-US")
        _fs(conn, "fs_book", "Grandmother's recipe book", planted=1)
        _fs(conn, "fs_key", "The cellar key", desc="Who copied the cellar key", planted=1)
        conn.commit()
        gateway = _Gateway(
            {
                "settlements": [],
                "new_hooks": [
                    {
                        "label": "The lighthouse keeper's warning",
                        "description": "He begs Nora to leave before the tide turns",
                        "entity": "",
                    },
                    {
                        "label": "Grandmother's old recipe book",
                        "description": "grandmother recipe books",
                        "entity": "",
                    },
                ],
            }
        )
        report = fsettle.settle_foreshadow(gateway, "fast", conn, 3, "Nora met the keeper. " * 20)
        assert report["new_created"] == ["The lighthouse keeper's warning"]
        assert report["mentions"] == 1 and report["rejected"] == []
        # 字符 bigram 会把这类不相关的英文短语算得相似；词级相似度下接近 0
        assert (
            fsettle._similarity(
                "The lighthouse keeper's warning", "Grandmother's recipe book", english=True
            )
            < 0.25
        )

    def test_stale_chinese_rows_are_kept_out_of_english_drafting(self, conn):
        from novelforge.craft import promise_ledger as pl

        set_meta(conn, "content_language", "en-US")
        _fs(conn, "fs_zh", "失踪的黄铜茶壶", desc="谁拿走了茶壶", line_type="short", planted=1)
        _fs(
            conn,
            "fs_en",
            "The missing teapot",
            desc="Who took the brass teapot",
            line_type="short",
            planted=1,
        )
        brief = pl.draft_brief(conn, 8, {}, language="en-US", cfg=None)
        assert "The missing teapot" in brief and "黄铜" not in brief

    def test_craft_checks_skip_chinese_rows_for_english_projects(self, conn):
        from novelforge.craft import promise_ledger as pl

        set_meta(conn, "content_language", "en-US")
        _fs(conn, "fs_zh", "失踪的黄铜茶壶", desc="谁拿走了茶壶", planted=1)
        ctx = _ledger_ctx(conn, 12, "Mara walked to the gate.", language="en-US")
        assert [i for i in pl.craft_checks(ctx) if i["check"] == "promise_dormant"] == []
        assert pl.draft_brief(conn, 12, {}, language="en-US", cfg=None) == ""
        _fs(conn, "fs_en", "The missing teapot", desc="Who took the brass teapot", planted=1)
        issues = pl.craft_checks(ctx)
        dormant = [i for i in issues if i["check"] == "promise_dormant"]
        assert len(dormant) == 1 and "The missing teapot" in dormant[0]["detail"]
