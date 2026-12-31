"""zi 的 Harness² 可编辑面：扁平的 prompts/<pid>.md 文件集（每个探针触达的 LLM 阶段一个）。

SurfaceSpec.name 必须是 "zi"：vendored prompts.py 按 surface 名取 zi 专用文案。
没有 skill / 脚本 / 插件 / hooks：skill_dir 指向一个永不使用的目录名；scripts/*.py 与
sub_agents/* 虽被上游 is_allowed 放行，但 ZiAdapter.validate_tree 会拒收。

import 本模块会读取各站点常量的活值（惰性 import novelforge 的对应模块，不触发
deps.py 建目录），用来计算 always_on_max。
"""

from __future__ import annotations

from . import _h2  # noqa: F401  必须先于任何 harness2 导入

# isort: split
from harness2.core.tree import SurfaceSpec

from . import sites

# 单文件 / 全集相对默认值的增长上限，与 ZiAdapter.validate_tree 的单文件上限同口径
MAX_GROWTH = 2.0
UNUSED_SKILL_DIR = "_zi_no_skills"

ALWAYS_ON: tuple[str, ...] = tuple(sites.prompt_file(pid) for pid in sites.EDITABLE_PIDS)
BASE_TOTAL_CHARS: int = sum(len(sites.base_value(pid)) for pid in sites.EDITABLE_PIDS)
# always_on_text 用 "\n\n" 拼接各文件，分隔符也计入上限
ALWAYS_ON_MAX: int = int(MAX_GROWTH * BASE_TOTAL_CHARS) + 2 * (len(ALWAYS_ON) - 1)

ZI_SURFACE = SurfaceSpec(
    name="zi",
    always_on=ALWAYS_ON,
    always_on_max=ALWAYS_ON_MAX,
    always_on_cap_reason=(
        "every prompt file is sent whole on every call of its stage, and the drafting stages "
        f"share their output budget with a full chapter; the whole set may grow to at most "
        f"{MAX_GROWTH:g}x its default size -- cut something redundant before adding"
    ),
    skill_dir=UNUSED_SKILL_DIR,
    skill_name_rule="overrides_dir",
    trigger_hint=(
        "zi has no skills: every stage reads exactly one prompt file. Delete "
        f"{UNUSED_SKILL_DIR}/{{name}}/ and put the instruction into the matching "
        "prompts/<pid>.md instead."
    ),
    autotrigger_file=ALWAYS_ON[0],
    trigger_line="",
    subagent_requires_mode=False,
    plugin_dir=None,
    hooks_file=None,
    compile_skill_scripts=False,
    reject_empty_always_on=True,
)


class ZiSubstrate:
    """满足 harness2.core.spec.SubstrateLike：zi 流水线本身就是"执行器"。"""

    name = "zi"

    def surface(self) -> SurfaceSpec:
        return ZI_SURFACE


__all__ = [
    "ALWAYS_ON",
    "ALWAYS_ON_MAX",
    "BASE_TOTAL_CHARS",
    "MAX_GROWTH",
    "ZI_SURFACE",
    "ZiSubstrate",
]
