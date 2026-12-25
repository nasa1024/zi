"""写作配置块（profile_prompt_block）的渲染契约。"""

from __future__ import annotations

from novelforge.writing_profiles import normalize_writing_selection, profile_prompt_block


def test_english_block_scopes_hard_constraints_and_marks_default_ending():
    profile = normalize_writing_selection(
        {
            "content_language": "en-US",
            "writing_profile_id": "en_cozy_fantasy_v1",
            "story_tags": ["cozy", "found family"],
        }
    )
    block = profile_prompt_block(profile)

    assert block.startswith("## Locked Writing Profile")
    assert "en_cozy_fantasy_v1" in block
    assert "Chapter length: [1500, 3000] words." in block
    assert "Preserve stable JSON keys in English." in block
    # 默认章末只在契约没有章末承诺时生效，不再被「硬约束」覆盖
    assert (
        "Default chapter ending: gentle invitation "
        "(used only when the chapter contract gives no ending beat or hook)"
    ) in block
    assert "Treat these as hard project constraints" not in block
    assert "Language, POV and tense are hard project constraints" in block
    assert "Genre focus: Lower-pressure conflict" in block
    assert "Progress feedback: relational" in block
    assert "Genre: Fantasy; tags: cozy, found family." in block
    assert "Cache identity" not in block


def test_chinese_block_renders_all_rules_with_chinese_labels():
    profile = normalize_writing_selection(
        {
            "content_language": "zh-CN",
            "primary_genre": "xuanyi",
            "story_tags": ["权谋", "小吏逆袭"],
        }
    )
    block = profile_prompt_block(profile)

    assert block.startswith("## 项目写作配置（锁定）")
    assert "配置：cn_web_novel_v1" in block
    assert "题材：悬疑；标签：权谋、小吏逆袭" in block
    assert "视角：第三人称有限：只写视角人物能感知的内容" in block
    for label in ("节奏：", "文风：", "对白：", "进度反馈："):
        assert label in block
    assert "默认章末：推动追读的钩子（本章契约给出章末情境时以契约为准）" in block
    assert "缓存标识" not in block
    # 英文枚举不应以原文泄漏进中文块
    for raw in ("third_person_limited", "accessible", "forward-driving hook"):
        assert raw not in block


def test_chinese_block_keeps_unknown_values_and_omits_missing_genre():
    profile = normalize_writing_selection(
        {
            "content_language": "zh-CN",
            "writing_profile_overrides": {"pace": "跳跃式"},
        }
    )
    block = profile_prompt_block(profile)

    assert "节奏：跳跃式" in block
    assert "题材" not in block and "标签" not in block


def test_bare_profile_does_not_render_none():
    block = profile_prompt_block({"content_language": "zh-CN", "quality_rules": {}})
    assert block.startswith("## 项目写作配置（锁定）")
    assert "None" not in block
