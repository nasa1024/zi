"""tools/harness2_zi 的 prompt 站点表、可编辑面与 ZiAdapter.validate_tree。

只读取 / 覆盖 novelforge 模块常量（每个测试结束都恢复默认值），不发任何 LLM 调用。
"""

from __future__ import annotations

import os

import pytest

_ENV0 = os.environ.copy()
from tools.harness2_zi import adapter as zi_adapter  # noqa: E402  # isort: skip  会 import harness2.config
from tools.harness2_zi import sites  # noqa: E402  # isort: skip
from tools.harness2_zi.surface import ZI_SURFACE, ZiSubstrate  # noqa: E402  # isort: skip

from harness2.core import tree as harness_tree  # noqa: E402  # isort: skip
from harness2.core.spec import BenchmarkAdapter, BenchPrompts, SubstrateLike  # noqa: E402  # isort: skip

# harness2.config 在 import 时把 cwd/.env（GEMINI_API_KEY、NOVELFORGE_PROVIDER 等）写进
# os.environ；还原，避免同一 pytest 进程里的其它测试被切到真实 provider
os.environ.clear()
os.environ.update(_ENV0)

DRAFT_ZH = "skills.chapter_draft_skill._SYSTEM"
DRAFT_EN = "skills.chapter_draft_skill._SYSTEM_EN"
SOFT_EN = "skills.continuity_check_skill._SOFT_SYSTEM_EN"


@pytest.fixture(autouse=True)
def _restore_constants():
    sites.live_values()  # 先缓存默认值，reset_overrides 才能还原
    yield
    sites.reset_overrides()


def _base_tree() -> dict[str, str]:
    return {sites.prompt_file(pid): sites.base_value(pid) for pid in sites.EDITABLE_PIDS}


# ── 站点表 ────────────────────────────────────────────────────────────────────


def test_every_site_resolves_to_nonempty_str():
    assert len(sites.PROMPT_SITES) >= 50
    for pid, (module, attr) in sites.PROMPT_SITES.items():
        assert module == "novelforge." + pid[: -len(attr) - 1]
        value = sites.resolve(pid)
        assert isinstance(value, str) and value.strip(), pid


def test_site_table_matches_ast_scan():
    found = [f"{mod}.{attr}" for mod, attr in sites.scan_prompt_sites()]
    assert found == list(sites.PROMPT_SITES)
    hoisted = {
        f"control_plane.orchestrator.{name}{suffix}"
        for name in (
            "_POLISH_SYSTEM",
            "_REVISE_SYSTEM",
            "_VOLUME_ROLLUP_SYSTEM",
            "_GLOBAL_SYNOPSIS_SYSTEM",
        )
        for suffix in ("", "_EN")
    }
    assert hoisted <= set(sites.PROMPT_SITES)
    assert "dedup.dedup_engine.DeduplicationEngine._ARBITER_SYSTEM" in sites.PROMPT_SITES


def test_import_time_interpolated_values_are_live():
    # volume_plan 的钩子菜单、setting_gen 的 % GENRE_GENERATABLE 都在 import 时插值
    from novelforge.app.models import GENRE_GENERATABLE

    setting = sites.resolve("skills.setting_gen_skill._SYSTEM")
    assert "%s" not in setting and "/".join(GENRE_GENERATABLE) in setting
    volume = sites.resolve("skills.volume_plan_skill._SYSTEM")
    assert "__OPENING_HOOK_MENU__" not in volume and "__ENDING_HOOK_MENU__" not in volume


def test_protected_tokens_cover_every_site_and_hold_in_defaults():
    assert set(sites.PROTECTED_TOKENS) == set(sites.PROMPT_SITES)
    for pid in sites.PROTECTED_TOKENS:
        assert sites.missing_tokens(pid, sites.base_value(pid)) == [], pid
    assert "```draft" in sites.PROTECTED_TOKENS[DRAFT_ZH]
    assert (
        "=== CHAPTER N START ==="
        in sites.PROTECTED_TOKENS["skills.chapter_batch_draft_skill._SYSTEM_EN"]
    )
    assert "【第N章·开始】" in sites.PROTECTED_TOKENS["skills.chapter_batch_draft_skill._SYSTEM"]


def test_editable_set_excludes_evaluators_and_disabled_stages():
    editable = set(sites.EDITABLE_PIDS)
    assert editable <= set(sites.PROMPT_SITES)
    assert not editable & sites.EVALUATOR_PIDS
    assert not any("candidate_judge" in p or "dedup" in p for p in editable)
    for off in (
        "control_plane.orchestrator._POLISH_SYSTEM",
        "skills.planner_skill._SYSTEM",
        "memory.l2_aggregate._L2_SCENE_SYSTEM",
        "memory.l3_events._L3_SYSTEM",
    ):
        assert off not in editable
    for pid in sites.EDITABLE_PIDS:  # 英文文件的默认值本身不含 CJK
        if sites.is_english_pid(pid):
            assert sites.cjk_runs(sites.base_value(pid)) == [], pid


def test_is_english_pid():
    assert sites.is_english_pid(DRAFT_EN)
    assert sites.is_english_pid("skills.cold_extract_skill._EN_SYSTEM")
    assert sites.is_english_pid("craft.candidate_judge._ENGLISH_JUDGE_SYSTEM")
    assert not sites.is_english_pid(DRAFT_ZH)


# ── 导出 / 覆盖 ───────────────────────────────────────────────────────────────


def test_export_apply_round_trip_is_byte_identical(tmp_path):
    pids = list(sites.PROMPT_SITES)
    paths = sites.export_base(tmp_path, pids)
    assert [p.relative_to(tmp_path).as_posix() for p in paths] == [
        sites.prompt_file(p) for p in pids
    ]
    before = {pid: sites.resolve(pid) for pid in pids}
    applied = sites.apply_overrides(tmp_path)
    assert sorted(applied) == sorted(pids)
    for pid in pids:
        assert sites.resolve(pid) == before[pid]
        assert (tmp_path / sites.prompt_file(pid)).read_bytes() == before[pid].encode("utf-8")
    # 再导出一次内容不变（确定性）
    sites.export_base(tmp_path, pids)
    assert all((tmp_path / sites.prompt_file(p)).read_bytes() == before[p].encode() for p in pids)


def test_modified_file_changes_live_value(tmp_path):
    from novelforge.dedup.dedup_engine import DeduplicationEngine
    from novelforge.skills import chapter_draft_skill

    sites.export_base(tmp_path, [DRAFT_ZH])
    new = sites.base_value(DRAFT_ZH).rstrip() + "\n章末必须停在契约给定的钩子句上。\n"
    (tmp_path / sites.prompt_file(DRAFT_ZH)).write_text(new, encoding="utf-8")
    arbiter = "dedup.dedup_engine.DeduplicationEngine._ARBITER_SYSTEM"
    (tmp_path / sites.prompt_file(arbiter)).write_text(
        sites.base_value(arbiter) + "\n(changed)", encoding="utf-8"
    )

    assert sorted(sites.apply_overrides(tmp_path)) == sorted([DRAFT_ZH, arbiter])
    assert chapter_draft_skill._SYSTEM == new
    assert sites.resolve(DRAFT_ZH) == new
    assert DeduplicationEngine._ARBITER_SYSTEM.endswith("(changed)")  # 类级常量
    assert sites.SiteMatcher().match(new.rstrip() + "\n\n## 项目写作配置") == DRAFT_ZH
    sites.reset_overrides()
    assert chapter_draft_skill._SYSTEM == sites.base_value(DRAFT_ZH)


def test_apply_overrides_rejects_unknown_and_empty(tmp_path):
    assert sites.apply_overrides(None) == []
    assert sites.apply_overrides(tmp_path) == []  # 没有 prompts/ 目录 = base
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "skills.nope._SYSTEM.md").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown prompt site"):
        sites.apply_overrides(tmp_path)
    (tmp_path / "prompts" / "skills.nope._SYSTEM.md").unlink()
    (tmp_path / sites.prompt_file(DRAFT_ZH)).write_text("  \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty prompt file"):
        sites.apply_overrides(tmp_path)


# ── surface / validate_tree ───────────────────────────────────────────────────


def test_surface_shape():
    assert ZI_SURFACE.name == "zi" and ZiSubstrate().surface() is ZI_SURFACE
    assert isinstance(ZiSubstrate(), SubstrateLike)
    assert ZI_SURFACE.always_on == tuple(sites.prompt_file(p) for p in sites.EDITABLE_PIDS)
    assert ZI_SURFACE.plugin_dir is None and ZI_SURFACE.hooks_file is None
    assert ZI_SURFACE.reject_empty_always_on
    base_total = sum(len(sites.base_value(p)) for p in sites.EDITABLE_PIDS)
    assert 2 * base_total <= ZI_SURFACE.always_on_max <= 2 * base_total + 64


def test_base_harness_is_valid_and_deterministic(tmp_path):
    ad = zi_adapter.ZiAdapter(root=tmp_path, fake=True)
    assert isinstance(ad, BenchmarkAdapter)
    d = ad.base_harness()
    files = sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file())
    assert files == sorted(ZI_SURFACE.always_on)
    tree = harness_tree.read_tree(ZI_SURFACE, d)
    assert tree == _base_tree()
    harness_tree.validate(ZI_SURFACE, tree, allow_subagents=False)
    ad.validate_tree(tree)  # 不抛
    assert zi_adapter.tree_problems(tree) == []


def _problems(tree: dict[str, str]) -> str:
    with pytest.raises(ValueError) as exc:
        zi_adapter.validate_tree(tree)
    return str(exc.value)


def test_validate_tree_rejects_unknown_path():
    tree = _base_tree()
    tree["scripts/helper.py"] = "print(1)\n"
    tree["prompts/skills.nope._SYSTEM.md"] = "x"
    msg = _problems(tree)
    assert "scripts/helper.py is not on zi's editable surface" in msg
    assert "prompts/skills.nope._SYSTEM.md is not on zi's editable surface" in msg


def test_validate_tree_rejects_frozen_site_file():
    tree = _base_tree()
    judge = "craft.candidate_judge._SCORE_SYSTEM"
    tree[sites.prompt_file(judge)] = sites.base_value(judge)
    assert "not editable" in _problems(tree)


def test_validate_tree_rejects_empty_and_missing_file():
    tree = _base_tree()
    tree[sites.prompt_file(DRAFT_ZH)] = "\n  \n"
    del tree[sites.prompt_file(SOFT_EN)]
    msg = _problems(tree)
    assert f"{sites.prompt_file(DRAFT_ZH)} is empty" in msg
    assert f"{sites.prompt_file(SOFT_EN)} is missing" in msg


def test_validate_tree_rejects_missing_protected_token():
    tree = _base_tree()
    rel = sites.prompt_file(DRAFT_EN)
    tree[rel] = tree[rel].replace("```draft", "```text")
    msg = _problems(tree)
    assert rel in msg and "'```draft'" in msg


def test_protected_enum_templates_not_bare_words():
    # 把 severity 模板改成 minor|major、"block" 改成 "blocking"：裸单词检查会放过，模板检查拦下
    tree = _base_tree()
    rel = sites.prompt_file(SOFT_EN)
    tree[rel] = (
        tree[rel]
        .replace("warn|block", "minor|major")
        .replace("Use block only", "Use blocking only")
    )
    msg = _problems(tree)
    assert rel in msg and '\'"severity":"warn|block"\'' in msg
    # 排版改动（冒号、竖线两侧加空格）不算破坏
    tree = _base_tree()
    tree[rel] = tree[rel].replace('"severity":"warn|block"', '"severity": "warn | block"')
    zi_adapter.validate_tree(tree)
    settle = sites.prompt_file("craft.foreshadow_settle._SETTLE_SYSTEM")
    tree = _base_tree()
    tree[settle] = tree[settle].replace("mention|advance|payoff", "mention|advance")
    assert "mention|advance|payoff" in _problems(tree)
    # 纯标识符按词边界：item 不能由 items 冒充
    assert sites.token_regex("item").search("items only") is None
    assert sites.token_regex("item").search("(fact_type: item)")


def test_validate_tree_rejects_project_facts():
    tree = _base_tree()
    rel = sites.prompt_file(DRAFT_ZH)
    tree[rel] += "\n例如顾临在铺门外看见一辆黑色轿车，来人放下名片。\n"
    rel_en = sites.prompt_file(DRAFT_EN)
    tree[rel_en] += "\nFor example, Nora Quill finds a report.\n"
    msg = _problems(tree)
    assert "project-specific text" in msg and "'顾临'" in msg and "zh_dushi" in msg
    assert "'Nora Quill'" in msg and "en_mystery" in msg
    # 通用的写作规则不受影响；默认值里本来就有的词也不算
    tree = _base_tree()
    tree[rel] += "\n章末最后一句落在本章契约的收尾钩子上。\n"
    tree[rel_en] += "\nEnd the chapter on the contract's closing hook line.\n"
    zi_adapter.validate_tree(tree)


def test_validate_tree_rejects_cjk_in_english_file():
    tree = _base_tree()
    rel = sites.prompt_file(SOFT_EN)
    tree[rel] = tree[rel] + "\n注意：只报告真实问题。"
    msg = _problems(tree)
    assert "English-profile prompt but contains CJK" in msg
    # 中文文件里写英文不受限
    tree = _base_tree()
    tree[sites.prompt_file(DRAFT_ZH)] += "\nKeep the hook."
    zi_adapter.validate_tree(tree)


def test_validate_tree_rejects_oversize_and_undersize():
    tree = _base_tree()
    rel = sites.prompt_file(DRAFT_EN)
    lo, hi = zi_adapter.length_bounds(DRAFT_EN)
    tree[rel] = tree[rel] + "x" * (hi - len(tree[rel]))
    zi_adapter.validate_tree(tree)  # 恰好在上限内
    tree[rel] += "x"
    assert "over its cap" in _problems(tree)
    tree = _base_tree()
    tree[rel] = "```draft\n```\n"  # 保留 token 但删光规则
    assert len(tree[rel]) < lo
    assert "under its floor" in _problems(tree)


def test_validate_tree_lists_every_problem_at_once():
    tree = _base_tree()
    tree["notes.md"] = "scratch"
    tree[sites.prompt_file(DRAFT_ZH)] = ""
    tree[sites.prompt_file(SOFT_EN)] += "中文"
    assert len(zi_adapter.tree_problems(tree)) == 3


def test_bench_spec_and_prompts():
    spec = zi_adapter.make_bench_spec()
    assert spec.name == "zi" and spec.obs_trunc >= 10_000
    assert spec.channels["proposer"] == spec.channels["selector"]
    for domain in ("zh", "en", None):
        bp = zi_adapter.zi_prompts(domain)
        assert isinstance(bp, BenchPrompts) and bp.deliverable_word == "chapter"
    assert zi_adapter.zi_prompts("zh").domain_word != zi_adapter.zi_prompts("en").domain_word
