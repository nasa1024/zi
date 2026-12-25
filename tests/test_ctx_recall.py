"""作品设定 / 上一章结尾 / 世界状态渲染 / 章目标语言的召回层行为回归。"""

from __future__ import annotations

import hashlib

import pytest

from novelforge.app.chapter_suggest import assemble_chapter_goal
from novelforge.db.connection import init_db, set_meta
from novelforge.memory.recall import gather_hard_context
from novelforge.planning.context import PlanContext, gather_plan_context
from novelforge.text_metrics import tail_paragraphs


@pytest.fixture
def conn(tmp_path):
    value = init_db(tmp_path / "novel.db")
    yield value
    value.close()


def _write_draft(conn, tmp_path, chapter: int, text: str, revision: int = 0) -> None:
    (tmp_path / "l0").mkdir(exist_ok=True)
    rel = f"l0/ch{chapter}_r{revision}.md"
    (tmp_path / rel).write_text(text, encoding="utf-8")
    conn.execute(
        "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256) VALUES(?,?,?,?,?)",
        (
            f"d{chapter}_{revision}",
            chapter,
            revision,
            rel,
            hashlib.sha256(text.encode()).hexdigest(),
        ),
    )
    conn.commit()


def _seed_setting(conn) -> None:
    for key, value in (
        ("premise", "少年发现师门藏着一桩旧案"),
        ("world_setting", "大衡朝，边城"),
        ("tone", "克制"),
        ("power_system", "炼气体系"),
        ("opening_hook", "雪夜里一封没有署名的信"),
    ):
        set_meta(conn, key, value)
    for order, name in enumerate(("炼气", "筑基", "金丹"), start=1):
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            (f"prk_{order}", "炼气体系", name, order),
        )
    conn.commit()


# ── 作品设定 ──────────────────────────────────────────────────────────────────


def test_story_bible_renders_first_in_fixed_order_with_rank_ladder(conn):
    _seed_setting(conn)
    pack = gather_hard_context([], 3, conn, enable_summaries=False)

    stable = pack.to_stable_context_str("zh-CN")

    assert stable.startswith("## 作品设定（作者锁定，全书保持一致；不等于本章要揭示的内容）")
    assert (
        stable.index("核心前提")
        < stable.index("世界观")
        < stable.index("力量体系")
        < stable.index("基调")
    )
    assert "炼气 < 筑基 < 金丹" in stable

    english = pack.to_stable_context_str("en-US")
    assert english.startswith("## Story bible (author-locked;")
    assert "- Premise: 少年发现师门藏着一桩旧案" in english
    assert "炼气 < 筑基 < 金丹" in english


def test_opening_hook_only_in_chapter_one_context(conn):
    _seed_setting(conn)

    first = gather_hard_context([], 0, conn, enable_summaries=False)
    later = gather_hard_context([], 1, conn, enable_summaries=False)

    assert "雪夜里一封没有署名的信" in first.to_stable_context_str("zh-CN")
    assert "与本章契约冲突时以契约为准" in first.to_stable_context_str("zh-CN")
    assert "雪夜里一封没有署名的信" not in later.to_stable_context_str("zh-CN")


def test_empty_story_bible_leaves_context_unchanged(conn):
    pack = gather_hard_context([], 0, conn, enable_summaries=False)
    assert pack.story_bible == {}
    assert "作品设定" not in pack.to_context_str("zh-CN")
    assert "Story bible" not in pack.to_context_str("en-US")


# ── 上一章结尾与计划节拍 ─────────────────────────────────────────────────────


def test_tail_paragraphs_cuts_on_paragraph_boundary():
    text = "\n".join(f"第{i}段。" + "字" * 99 for i in range(30))

    tail = tail_paragraphs(text, english=False)

    assert tail.startswith("第") and tail.endswith("字")
    assert 1000 <= len(tail) < 1300
    assert all(line.startswith("第") for line in tail.split("\n"))


def test_prev_chapter_tail_uses_latest_revision_and_renders_after_summaries(conn, tmp_path):
    _write_draft(conn, tmp_path, 1, "旧稿。" * 50)
    _write_draft(conn, tmp_path, 1, "开头。\n\n结尾的最后一句话。", revision=1)
    conn.execute("INSERT INTO chapter_summaries(id, chapter, summary) VALUES('s1', 1, '摘要一')")
    conn.commit()

    pack = gather_hard_context([], 1, conn)
    dynamic = pack.to_dynamic_context_str("zh-CN")

    assert pack.prev_chapter_tail.endswith("结尾的最后一句话。")
    assert "旧稿" not in pack.prev_chapter_tail
    assert dynamic.index("## 前情摘要") < dynamic.index(
        "## 上一章结尾（原文，已发生；本章紧接其后写，不要复述）"
    )
    assert gather_hard_context([], 0, conn).prev_chapter_tail == ""


def test_planned_beats_exclude_drafted_chapters_and_sort_ascending(conn, tmp_path):
    for chapter, seq, summary in (
        (1, 1, "已写第一章"),
        (2, 2, "二后"),
        (2, 1, "二先"),
        (3, 1, "三"),
    ):
        conn.execute(
            "INSERT INTO beats(id, chapter, seq, beat_type, summary) VALUES(?,?,?,?,?)",
            (f"b{chapter}{seq}", chapter, seq, "setup", summary),
        )
    conn.commit()
    _write_draft(conn, tmp_path, 1, "第一章正文")

    pack = gather_hard_context([], 3, conn, enable_summaries=False)

    assert [b["summary"] for b in pack.recent_beats] == ["二先", "二后", "三"]
    assert "## 计划节拍（尚未写成正文）" in pack.to_dynamic_context_str("zh-CN")
    assert "## Planned beats (not yet written)" in pack.to_dynamic_context_str("en-US")


def test_chapter_goal_omits_planned_hook_once_previous_chapter_is_drafted(conn, tmp_path):
    conn.execute(
        "INSERT INTO chapter_cards(id, chapter, title, goal, hook_text) VALUES('c1',1,'一','目标一','计划的钩子')"
    )
    conn.execute("INSERT INTO chapter_cards(id, chapter, title, goal) VALUES('c2',2,'二','目标二')")
    conn.commit()

    before, _ = assemble_chapter_goal(conn, 2)
    _write_draft(conn, tmp_path, 1, "第一章正文")
    after, sources = assemble_chapter_goal(conn, 2)

    assert "承接上一章钩子：计划的钩子" in before
    assert "承接上一章钩子" not in after and "prev_hook" not in sources


# ── 英文章目标 ────────────────────────────────────────────────────────────────


def test_english_chapter_goal_uses_english_labels_and_hook_keys(conn):
    set_meta(conn, "content_language", "en-US")
    conn.execute(
        "INSERT INTO chapter_cards(id, chapter, title, goal, target_emotion, opening_hook_type,"
        " hook_type, expectation_score) VALUES('c1',1,'Lending Day','Open the stall','dread',"
        "'anomaly','new_threat',4)"
    )
    conn.commit()

    goal, _ = assemble_chapter_goal(conn, 1)

    assert "opening hook = anomaly (within the first ~100 words)" in goal
    assert "ending hook = new threat (expectation 4/5)" in goal
    assert "Chapter goal: " not in goal
    assert not any("一" <= ch <= "鿿" for ch in goal)


# ── 世界状态渲染 ──────────────────────────────────────────────────────────────


def test_world_state_uses_names_latest_rows_and_drops_duplicate_knowledge(conn):
    conn.executemany(
        "INSERT INTO entities(id, canonical_name, entity_type, detail_json) VALUES(?,?,?,?)",
        [
            ("e1", "温照", "character", '{"identity": "外门弟子"}'),
            ("e2", "藏经阁", "location", None),
        ],
    )
    conn.execute("INSERT INTO entity_aliases(id, entity_id, alias) VALUES('a1','e1','小照')")
    for order, name in enumerate(("炼气一层", "炼气三层"), start=1):
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            (f"r{order}", "修仙", name, order),
        )
        conn.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type) VALUES(?,?,?,?,?,?,?)",
            (f"p{order}", "e1", "修仙", f"r{order}", order, order * 5, "breakthrough"),
        )
    secret = "五年前温家满门被灭口的真相另有隐情"
    conn.executemany(
        "INSERT INTO knowledge_edges(id, knower_entity_id, secret_key, knowledge_state, learned_chapter)"
        " VALUES(?,?,?,?,?)",
        [
            ("k1", "e1", secret, "knows", 2),
            ("k2", "e1", "师父的真名", "suspects", 3),
            ("k3", "e2", "地点不会知道事", "knows", 1),
        ],
    )
    conn.executemany(
        "INSERT INTO facts(id, entity_id, fact_type, subject, predicate, object, status,"
        " valid_from_chapter, current_revision_id) VALUES(?,?,?,?,?,?,'canon',0,'rev')",
        [
            ("f1", None, "world_rule", "天道", "规则", "无人能越阶"),
            ("f2", "e1", "misc", "温照", "公开说法", secret),
        ],
    )
    conn.commit()

    pack = gather_hard_context(["e1"], 20, conn, enable_summaries=False)
    stable = pack.to_stable_context_str("zh-CN")
    dynamic = pack.to_dynamic_context_str("zh-CN")

    assert "温照（人物；别名：小照；身份：外门弟子）" in stable
    assert "天道·规则：无人能越阶" in stable  # entity_id 为空的 world_rule 仍保留
    assert "温照·公开说法：" + secret in stable  # 谓词保留
    assert "valid_from_chapter" not in stable
    assert "温照：炼气三层（第10章起）" in dynamic and "炼气一层" not in dynamic
    assert "温照 怀疑：师父的真名" in dynamic
    assert secret not in dynamic  # 与 canon 重复的知情边被去掉
    assert "地点不会知道事" not in dynamic  # 知情者不是人物
    assert "e1" not in dynamic


def test_item_state_follows_item_past_the_recalled_entity_set(conn):
    conn.executemany(
        "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
        [("e1", "温照", "character"), ("e2", "韩烈", "character"), ("i1", "玉佩", "item")],
    )
    conn.executemany(
        "INSERT INTO item_log(id, item_entity_id, from_owner_id, to_owner_id, quantity_delta,"
        " change_chapter, change_type) VALUES(?,?,?,?,?,?,?)",
        [("l1", "i1", None, "e1", 1, 1, "acquire"), ("l2", "i1", "e1", "e2", 1, 4, "transfer")],
    )
    conn.commit()

    pack = gather_hard_context(["e1"], 6, conn, enable_summaries=False)

    assert pack.to_dynamic_context_str("zh-CN").count("玉佩") == 1
    assert "玉佩：由 韩烈 持有（第4章起）" in pack.to_dynamic_context_str("zh-CN")


def _seed_entities(conn, *rows) -> None:
    conn.executemany("INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)", rows)


def test_knowledge_dedupe_only_drops_exact_knows_edges(conn):
    _seed_entities(conn, ("e1", "Dana", "character"))
    conn.execute(
        "INSERT INTO facts(id, entity_id, fact_type, subject, predicate, object, status,"
        " valid_from_chapter, current_revision_id) VALUES('f1','e1','misc','Dana','mentor of',"
        "'Kit Moreno','canon',0,'rev')"
    )
    conn.executemany(
        "INSERT INTO knowledge_edges(id, knower_entity_id, secret_key, knowledge_state, learned_chapter)"
        " VALUES(?,?,?,?,?)",
        [
            ("k1", "e1", "Kit Moreno", "knows", 1),  # 完全相同 -> 去重
            ("k2", "e1", "Kit Moreno's father is still alive", "knows", 2),  # 更长的秘密 -> 保留
            ("k3", "e1", "Kit  Moreno", "suspects", 3),  # 非 knows -> 保留
            ("k4", "e1", "Kit Moreno", "unaware", 4),
        ],
    )
    conn.commit()

    dynamic = gather_hard_context(["e1"], 10, conn, enable_summaries=False).to_dynamic_context_str(
        "en-US"
    )

    assert "Dana knows: Kit Moreno's father is still alive" in dynamic
    assert "Dana suspects: Kit  Moreno" in dynamic
    assert "Dana is unaware of: Kit Moreno" in dynamic
    assert "Dana knows: Kit Moreno\n" not in dynamic + "\n"


def _log_items(conn, *rows) -> None:
    conn.executemany(
        "INSERT INTO item_log(id, item_entity_id, from_owner_id, to_owner_id, quantity_delta,"
        " change_chapter, change_type) VALUES(?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()


def test_item_state_folds_ledger_quantities(conn):
    _seed_entities(
        conn,
        ("e1", "温照", "character"),
        ("i1", "灵石", "item"),
        ("i2", "丹药", "item"),
        ("i3", "符箓", "item"),
    )
    _log_items(
        conn,
        ("a1", "i1", None, "e1", 10, 1, "acquire"),
        ("a2", "i1", "e1", None, 3, 2, "consume"),
        ("b1", "i2", None, "e1", 1, 1, "acquire"),
        ("b2", "i2", None, "e1", 1, 2, "acquire"),
        ("b3", "i2", "e1", None, 1, 3, "consume"),
        ("c1", "i3", None, "e1", 1, 1, "acquire"),
        ("c2", "i3", "e1", None, 1, 4, "consume"),
    )

    dynamic = gather_hard_context(["e1"], 6, conn, enable_summaries=False).to_dynamic_context_str(
        "zh-CN"
    )

    assert "灵石 ×7：由 温照 持有（第2章起）" in dynamic
    assert "丹药：由 温照 持有（第3章起）" in dynamic
    assert "符箓：已消耗（第4章起）" in dynamic


def test_item_selection_ignores_links_after_as_of(conn):
    _seed_entities(
        conn, ("e1", "温照", "character"), ("e2", "韩烈", "character"), ("i1", "玉佩", "item")
    )
    _log_items(
        conn, ("l1", "i1", None, "e2", 1, 1, "acquire"), ("l2", "i1", "e2", "e1", 1, 9, "transfer")
    )

    dynamic = gather_hard_context(["e1"], 5, conn, enable_summaries=False).to_dynamic_context_str(
        "zh-CN"
    )

    assert "玉佩" not in dynamic


def test_tail_paragraphs_ascii_period_needs_trailing_whitespace():
    text = (
        "Wind howled over the ridge for hours. " * 5
        + "The rope was 3.5 meters long and frayed at the end. He climbed down."
    )

    # 预算落在「3.5」中间：小数点不是句末，应对齐到下一个真正的句首
    assert tail_paragraphs(text, english=True, budget=11) == "He climbed down."


def test_tail_paragraphs_fills_budget_when_last_paragraph_is_short():
    long_para = "".join(f"第{i}句话在这里。" for i in range(1, 200))
    text = long_para + "\n结尾。"

    tail = tail_paragraphs(text, english=False, budget=100)

    assert tail.endswith("\n结尾。")
    assert len(tail) > 60
    assert tail.startswith("第") and "句话在这里。\n" in tail


def test_first_person_note_on_ending_beat_line(conn):
    from novelforge.writing_profiles import initialize_project_writing_profile

    initialize_project_writing_profile(
        conn,
        {
            "content_language": "en-US",
            "target_market": "global_english",
            "publication_format": "web_serial",
            "writing_profile_id": "en_ya_speculative_v1",
        },
    )
    conn.execute(
        "INSERT INTO chapter_cards(id, chapter, title, goal, hook_text, status, locked)"
        " VALUES('c3', 3, 'T', 'G', 'I opened the door.', 'planned', 0)"
    )
    conn.commit()

    plan = gather_plan_context(conn, 3)
    rendered = plan.render_contract_for_draft("en-US")

    assert plan.pov == "first_person"
    assert "I opened the door. (narrated in first person by the POV character)" in rendered
    assert "pov" not in plan.to_dict()
    assert "narrated in first person" not in PlanContext(
        target_chapter=3, current_contract=plan.current_contract
    ).render_contract_for_draft("en-US")
