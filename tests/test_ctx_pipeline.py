"""章节流水线的上下文/输出解析修复：围栏容错、摘要失效时机、检查/修订的契约输入、实体集推断。

全部确定性，无网络。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from novelforge.control_plane.orchestrator import (
    Orchestrator,
    _infer_entity_ids,
    _persist_chapter_summary,
    _persist_draft,
)
from novelforge.craft.findings import findings_to_issues_str
from novelforge.craft.patch_revise import generate_patches
from novelforge.skills.chapter_draft_skill import (
    _fmt_beats,
    _parse_output,
    clean_rewrite_output,
    strip_code_fences,
)
from novelforge.skills.continuity_check_skill import _run_soft_check


@pytest.fixture
def tmp_conn(tmp_path):
    from novelforge.db.connection import init_db

    conn = init_db(tmp_path / "novel.db")
    yield conn, tmp_path
    conn.close()


class _CaptureGateway:
    """记录每次 generate 的 messages / cache_hint；按需返回固定文本。"""

    def __init__(self, text: str = "[]") -> None:
        self.text = text
        self.calls: list[dict] = []
        self._provider = SimpleNamespace(
            capabilities=lambda model: SimpleNamespace(max_tokens_out=4096)
        )

    def model_for(self, tier):
        return "fake-model"

    def generate(self, tier, messages, **kw):
        self.calls.append({"user": str(messages[-1].content), **kw})
        return SimpleNamespace(text=self.text, stop_reason="end_turn")


# ── 草稿解析：围栏与章节标题 ────────────────────────────────────────────────────


class TestDraftFenceParsing:
    def test_unclosed_draft_fence_is_not_kept(self):
        body = "She walked into the market.\n\nThe stalls were empty."
        draft, proposals = _parse_output(f"```draft\n{body}", 1)
        assert draft == body
        assert proposals == []

    def test_closed_fence_multi_paragraph(self):
        draft, _ = _parse_output("```draft\n正文第一段。\n\n正文第二段。\n```", 1)
        assert draft == "正文第一段。\n\n正文第二段。"

    def test_draft_like_labels_are_not_draft_fences(self):
        for label in ("drafting", "draft_v2"):
            draft, _ = _parse_output(f"```{label}\n他推开门。", 1)
            assert draft == "他推开门。", label
            draft, _ = _parse_output(f"```{label}\n他推开门。\n```", 1)
            assert draft == "他推开门。", label

    def test_closed_fence_still_extracts_proposals(self):
        text = (
            "```draft\n正文。\n```\n"
            '```proposals\n[{"fact_type":"power_rank","new":{"subject":"甲"}}]\n```'
        )
        draft, proposals = _parse_output(text, 3)
        assert draft == "正文。"
        assert len(proposals) == 1 and proposals[0]["valid_from_chapter"] == 3

    def test_fallback_strips_orphan_fence_lines(self):
        draft, _ = _parse_output("```text\n没有 draft 标签的正文。", 1)
        assert draft == "没有 draft 标签的正文。"

    def test_whole_chapter_wrapped_in_non_draft_fence_survives(self):
        for label in ("text", "", "markdown"):
            draft, _ = _parse_output(f"```{label}\n他推开门。\n\n雨停了。\n```", 1)
            assert draft == "他推开门。\n\n雨停了。", label

    def test_fallback_drops_proposals_block_but_keeps_text(self):
        text = "他推开门。\n```proposals\n[]\n```"
        draft, _ = _parse_output(text, 1)
        assert draft == "他推开门。"

    def test_strip_code_fences_for_full_rewrite_output(self):
        assert strip_code_fences("```draft\n整章改写。\n```") == "整章改写。"
        assert strip_code_fences("整章改写。\n```") == "整章改写。"
        assert strip_code_fences("正文\n```py\n代码\n```\n结尾") == "正文\n```py\n代码\n```\n结尾"

    def test_chinese_chapter_title_line_is_stripped(self):
        for title in ("第 1 章 陌生的笔迹", "第2章 试剑台", "第十二章：渡口浮尸", "# 第3章 夜雨"):
            draft, _ = _parse_output(f"```draft\n{title}\n\n他推开了门。\n```", 1)
            assert draft == "他推开了门。", title

    def test_body_sentence_starting_with_chapter_word_is_kept(self):
        for first in ("第三章的事他早已忘了，只记得雨一直在下。", "第一章 的确很长，他想。"):
            draft, _ = _parse_output(f"```draft\n{first}\n\n后文。\n```", 1)
            assert draft.startswith(first), first

    def test_title_only_text_is_kept(self):
        draft, _ = _parse_output("```draft\n第1章 开端\n```", 1)
        assert draft == "第1章 开端"


# ── 摘要失效时机 ──────────────────────────────────────────────────────────────


def _seed_summaries(conn):
    conn.execute(
        "INSERT INTO volumes(id,volume_no,title,start_chapter,end_chapter,rolling_summary)"
        " VALUES('vol1',1,'第一卷',1,30,'本卷至今')"
    )
    conn.execute(
        "INSERT INTO meta_kv(key,value) VALUES('global_synopsis','全书至此')"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    )
    conn.commit()


class TestSummaryInvalidation:
    def test_first_persist_of_new_chapter_keeps_volume_and_global_summaries(self, tmp_conn):
        conn, tmp_path = tmp_conn
        _seed_summaries(conn)
        _persist_draft(conn, "第六章初稿", 6, "proj", str(tmp_path / "novel.db"))
        assert (
            conn.execute("SELECT rolling_summary FROM volumes WHERE id='vol1'").fetchone()[
                "rolling_summary"
            ]
            == "本卷至今"
        )
        assert (
            conn.execute("SELECT value FROM meta_kv WHERE key='global_synopsis'").fetchone()[
                "value"
            ]
            == "全书至此"
        )

    def test_redraft_rebuilds_volume_summary_in_same_settle(self, tmp_conn):
        conn, _ = tmp_conn

        class _GW:
            def __init__(self):
                self.prompts = []

            def generate(self, tier, messages, **kw):
                user = str(messages[-1].content)
                self.prompts.append(user)
                if "各章摘要" in user:
                    return SimpleNamespace(text="重建后的本卷至今")
                return SimpleNamespace(text="本章摘要。")

        conn.execute(
            "INSERT INTO volumes(id,volume_no,title,start_chapter,end_chapter,rolling_summary)"
            " VALUES('vol1',1,'第一卷',1,30,NULL)"
        )
        conn.commit()
        gw = _GW()
        # 第 7 章不在 5 章节点：普通结算不重建卷摘要
        _persist_chapter_summary(conn, gw, 7, "第七章正文" * 50)
        assert (
            conn.execute("SELECT rolling_summary FROM volumes WHERE id='vol1'").fetchone()[
                "rolling_summary"
            ]
            is None
        )
        # 换稿结算：立即重建
        _persist_chapter_summary(conn, gw, 7, "第七章换稿" * 50, redraft=True)
        assert (
            conn.execute("SELECT rolling_summary FROM volumes WHERE id='vol1'").fetchone()[
                "rolling_summary"
            ]
            == "重建后的本卷至今"
        )


# ── 检查 / 补丁 / 全文修订的契约输入 ────────────────────────────────────────────

_STABLE = "## 项目写作配置（锁定）\nSTABLE-PREFIX"
_CONTRACT = "## 本章契约\n主角必须凭上一轮记忆行动"


def _ws(**extra):
    base = {
        "stable_context": _STABLE,
        "chapter_contract_context": _CONTRACT,
        "dynamic_context": "知情关系：主角记得上一轮",
        "writing_profile": {"content_language": "zh-CN", "prompt_rules": {}, "quality_rules": {}},
    }
    base.update(extra)
    return base


class TestContractInputs:
    def test_soft_check_gets_contract_and_world_state_after_stable(self):
        gw = _CaptureGateway()
        ctx = SimpleNamespace(llm=gw, workspace=_ws(), extra={}, conn=None)
        _run_soft_check("草稿正文" * 20, [], ctx)
        user = gw.calls[0]["user"]
        assert user.startswith(_STABLE)
        assert gw.calls[0]["cache_hint"].user_prefix_chars == len(_STABLE)
        assert user.index(_CONTRACT) > len(_STABLE)
        assert user.index("## 世界状态（当前）") < user.index("草稿：")
        assert "知情关系：主角记得上一轮" in user

    def test_soft_check_falls_back_to_guardrails_and_english_label(self):
        gw = _CaptureGateway()
        profile = {"content_language": "en-US", "prompt_rules": {}, "quality_rules": {}}
        ws = _ws(
            writing_profile=profile,
            chapter_contract_context="",
            future_guardrails="## Guardrails\nDo not reveal the vault.",
        )
        ctx = SimpleNamespace(llm=gw, workspace=ws, extra={}, conn=None)
        _run_soft_check("The draft text. " * 20, [], ctx)
        user = gw.calls[0]["user"]
        assert "Do not reveal the vault." in user
        assert "## Current world state" in user and "## 世界状态" not in user

    def test_patch_call_places_contract_between_stable_and_task(self):
        gw = _CaptureGateway("[]")
        generate_patches(
            gw,
            "MID",
            stable_context=_STABLE,
            draft_text="草稿",
            issues_str="- x",
            task_label="修订补丁任务",
            contract_context=_CONTRACT,
        )
        user = gw.calls[0]["user"]
        assert user.startswith(_STABLE)
        assert user.index(_CONTRACT) < user.index("## 修订补丁任务")
        assert "待修订问题：" in user and "草稿全文：" in user
        assert gw.calls[0]["cache_hint"].user_prefix_chars == len(_STABLE)

    def test_patch_call_english_labels(self):
        gw = _CaptureGateway("[]")
        generate_patches(
            gw,
            "MID",
            stable_context=_STABLE,
            draft_text="Draft",
            issues_str="- x",
            task_label="Revision Patch Task",
            english=True,
        )
        user = gw.calls[0]["user"]
        assert "Issues to fix:" in user and "Full draft:" in user
        assert "待修订问题" not in user and "草稿全文" not in user

    @pytest.mark.parametrize("method", ["_revise", "_polish"])
    def test_full_rewrite_gets_contract_and_strips_fence(self, method):
        gw = _CaptureGateway("```draft\n改写后的整章。\n```")
        orch = Orchestrator.__new__(Orchestrator)
        orch._gw = gw
        orch._cfg = SimpleNamespace(patch_revise=False)
        ctx = SimpleNamespace(
            llm=gw,
            workspace=_ws(draft_text="旧稿正文" * 10),
            conn=None,
            target_chapter=2,
        )
        issue = {
            "severity": "block",
            "category": "x",
            "issue": "问题",
            "repair_scope": "structural",
        }
        result = getattr(orch, method)(ctx, [issue])
        user = gw.calls[0]["user"]
        assert user.startswith(_STABLE)
        assert user.index(_CONTRACT) > len(_STABLE)
        assert gw.calls[0]["cache_hint"].user_prefix_chars == len(_STABLE)
        revised = result["draft_text"] if isinstance(result, dict) else result
        assert revised == "改写后的整章。"


class TestCleanRewriteOutput:
    def test_draft_block_after_preamble_and_before_commentary(self):
        text = "以下是修订后的全文：\n```draft\n他推开门。\n\n雨停了。\n```\n修改说明：删了一句。"
        assert clean_rewrite_output(text) == "他推开门。\n\n雨停了。"

    def test_unclosed_draft_block_anywhere(self):
        assert clean_rewrite_output("好的。\n```draft\n他推开门。") == "他推开门。"

    def test_leading_fence_cut_at_first_lone_fence(self):
        assert clean_rewrite_output("```\n他推开门。\n```\n修改说明：xx") == "他推开门。"
        assert clean_rewrite_output("```text\n他推开门。\n```") == "他推开门。"

    def test_plain_text_unchanged_and_chinese_title_stripped(self):
        assert clean_rewrite_output("他推开门。\n\n雨停了。\n") == "他推开门。\n\n雨停了。"
        assert clean_rewrite_output("第3章 夜雨\n\n他推开门。") == "他推开门。"
        assert clean_rewrite_output("第3章 夜雨\n\n他推开门。", english=True).startswith("第3章")


class TestEnglishLabels:
    def test_findings_labels(self):
        f = [{"category": "c", "issue": "i", "evidence": "ev", "fix": "do it"}]
        assert "原文：" in findings_to_issues_str(f) and "建议：" in findings_to_issues_str(f)
        en = findings_to_issues_str(f, english=True)
        assert 'Excerpt: "ev"' in en and "Fix: do it" in en
        assert "原文" not in en and "建议" not in en

    def test_no_beats_placeholder(self):
        assert _fmt_beats([]) == "(无 beats)"
        assert _fmt_beats([], english=True) == "(no beats)"


# ── 实体集推断 ────────────────────────────────────────────────────────────────


class TestInferEntityIds:
    def _seed(self, conn, n=6):
        for i in range(n):
            conn.execute(
                "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,'character')",
                (f"e{i}", f"角色{chr(65 + i)}{chr(65 + i)}"),
            )
        conn.commit()

    def test_goal_mentions_beat_power_log_only_and_fill_is_stable(self, tmp_conn):
        conn, _ = tmp_conn
        self._seed(conn)
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order)"
            " VALUES('r1','修仙','炼气',1)"
        )
        conn.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type) VALUES('l1','e0','修仙','r1',1,1,'init')"
        )
        conn.execute("INSERT INTO entity_aliases(id, entity_id, alias) VALUES('a1','e4','小五')")
        conn.commit()
        ids = _infer_entity_ids(conn, 3, limit=4, chapter_goal="小五去见角色CC")
        # 入选优先级：目标里出现的名字/别名（e2、e4）> 境界日志（e0）> 按创建顺序补满（e1）；
        # 输出按创建先后，集合不变时稳定前缀跨章一致
        assert ids == ["e0", "e1", "e2", "e4"]
        assert ids == _infer_entity_ids(conn, 3, limit=4, chapter_goal="小五去见角色CC")

    def test_power_log_entities_ordered_by_latest_change(self, tmp_conn):
        conn, _ = tmp_conn
        self._seed(conn)
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order)"
            " VALUES('r1','修仙','炼气',1)"
        )
        for lid, eid, ch in (("l1", "e0", 1), ("l2", "e0", 9), ("l3", "e1", 5), ("l4", "e2", 3)):
            conn.execute(
                "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
                " change_chapter, change_type) VALUES(?,?,'修仙','r1',1,?,'init')",
                (lid, eid, ch),
            )
        conn.commit()
        # 最近变化优先：e0(9) > e1(5)，limit=2 时 e2 被截掉
        assert _infer_entity_ids(conn, 10, limit=2) == ["e0", "e1"]

    def test_ascii_names_match_on_word_boundaries(self, tmp_conn):
        conn, _ = tmp_conn
        for i, name in enumerate(("Al", "Kit", "小满")):
            conn.execute(
                "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,'character')",
                (f"e{i}", name),
            )
        for i in range(3, 6):
            conn.execute(
                "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,'character')",
                (f"e{i}", f"路人{i}号"),
            )
        conn.commit()
        ids = _infer_entity_ids(conn, 1, limit=1, chapter_goal="Also, Kit left the Kitchen; 小满")
        assert ids == ["e1"]
        ids = _infer_entity_ids(conn, 1, limit=1, chapter_goal="Also, Kitchen; 小满去了")
        assert ids == ["e2"]

    def test_without_goal_or_logs_falls_back_to_ordered_prefix(self, tmp_conn):
        conn, _ = tmp_conn
        self._seed(conn)
        assert _infer_entity_ids(conn, 1, limit=3) == ["e0", "e1", "e2"]
