"""SkillContext / SkillResult / Skill Protocol（§07.3）。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .llm.gateway import LLMGateway
from .skill_contract import SkillContract


@dataclass
class SkillContext:
    project_id: str
    target_chapter: int
    mode: str  # "human_gate" | "auto_promote" | "hybrid"
    as_of_chapter: int  # 用于 get_world_state 的时间截面
    budget: Any  # BudgetLedger
    llm: LLMGateway | None
    conn: sqlite3.Connection | None
    workspace: dict = field(default_factory=dict)  # 章内共享黑板
    extra: dict = field(default_factory=dict)  # skill 自定义扩展

    def require_llm(self) -> LLMGateway:
        if self.llm is None:
            raise RuntimeError("SkillContext.llm is required")
        return self.llm

    def require_conn(self) -> sqlite3.Connection:
        if self.conn is None:
            raise RuntimeError("SkillContext.conn is required")
        return self.conn


@dataclass
class DoDOutcome:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class SkillResult:
    skill_name: str
    ok: bool
    payload: dict = field(default_factory=dict)  # skill 输出数据
    dod_outcomes: list[DoDOutcome] = field(default_factory=list)
    error: str | None = None
    usage_summary: str | None = None


@runtime_checkable
class Skill(Protocol):
    contract: SkillContract

    def run(self, ctx: SkillContext) -> SkillResult: ...
