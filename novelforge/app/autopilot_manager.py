"""AutopilotManager：多章连写后台会话（§13 模式2）。

新增（E4/E7/E8）：
- cancel()：协作式取消，_cancel_requested 标志由 _run_loop 各步检查
- session_budget_cap：会话级跨章 token/USD 累计封顶（非单章封顶）
- _last_heartbeat + cleanup_stale_sessions()：TTL 清理僵尸会话

新增（M1-③ 持久化）：
- 会话写穿到项目库 autopilot_sessions 表（start INSERT / 每章 UPDATE / 终态 UPDATE）
- 进程重启后残留的 running/degraded 行在 list 路径被标为 'interrupted'
- resume()：从 DB 行重建启动请求，以断点章为起点开新会话（resumed_from 链回旧会话）

新增（M8 SSE）：
- subscribe()/unsubscribe()：每会话事件队列广播（线程安全 stdlib queue，独立 _sub_lock
  防止与 _lock 嵌套死锁）
- _run_loop 在每章 stage、每章完成、降级、终态处 _emit；终态后发 None 哨兵关流

新增（POST-v15 P0#1 降级熔断闭环）：
- auto_promote 模式下连续 N 批次 hard block / 低分 / 结算降级 →
  策略自动退化为 human_gate 并**暂停挂机**（status='paused'，终态），
  同时向 SSE 客户端广播 reason='degrade_alert' 的降级预警事件。
  hybrid 模式保持旧行为：转 human_gate 后继续连写（status='degraded'）。
- paused 会话可经 /resume 从断点恢复（恢复后以 human_gate 续写）。
"""

from __future__ import annotations

import datetime
import json
import queue as _queue
import threading
import time
from dataclasses import dataclass, field

from ..craft.quality_gate import evaluate_quality
from ..ids import new_id

# 会话 TTL：运行中会话超过此时间无心跳则标为 error（防客户端崩溃后僵死）
_SESSION_TTL_SECONDS = 3600  # 1 小时


@dataclass
class AutopilotSession:
    session_id: str
    project_id: str
    from_chapter: int
    to_chapter: int
    current_chapter: int
    status: str  # running / degraded / paused / circuit_broken / completed / error / canceled
    policy_mode: str  # auto_promote / hybrid / human_gate
    chapters_done: int = 0
    budget_tokens_total: int = 0
    budget_usd_total: float = 0.0
    consecutive_hard_issues: int = 0
    last_error: str | None = None
    started_at: str = ""
    finished_at: str | None = None
    # 会话级预算封顶（None = 不限）
    budget_session_max_tokens: int | None = None
    budget_session_max_usd: float | None = None
    # 内部控制标志（不序列化）
    _degrade_requested: bool = field(default=False, repr=False)
    _cancel_requested: bool = field(default=False, repr=False)
    _last_heartbeat: float = field(default_factory=time.time, repr=False)

    @property
    def chapters_total(self) -> int:
        return self.to_chapter - self.from_chapter + 1

    @property
    def pending_reviews(self) -> int:
        return 0  # 调用侧查 DB，这里不缓存

    def _touch(self) -> None:
        """更新心跳时间戳（每章完成后调用）。"""
        self._last_heartbeat = time.time()

    def _is_stale(self) -> bool:
        """超过 TTL 且仍在运行中 → 视为僵尸。"""
        if self.status not in ("running", "degraded"):
            return False
        return (time.time() - self._last_heartbeat) > _SESSION_TTL_SECONDS


def _session_snapshot(s: AutopilotSession) -> dict:
    """会话状态快照（字段与 AutopilotSessionInfo 对齐，pending_reviews 流内恒 0）。"""
    return {
        "session_id": s.session_id,
        "project_id": s.project_id,
        "from_chapter": s.from_chapter,
        "to_chapter": s.to_chapter,
        "current_chapter": s.current_chapter,
        "status": s.status,
        "policy_mode": s.policy_mode,
        "chapters_done": s.chapters_done,
        "chapters_total": s.chapters_total,
        "budget_tokens_total": s.budget_tokens_total,
        "budget_usd_total": round(s.budget_usd_total, 6),
        "pending_reviews": 0,
        "consecutive_hard_issues": s.consecutive_hard_issues,
        "last_error": s.last_error,
        "started_at": s.started_at,
        "finished_at": s.finished_at,
    }


class AutopilotManager:
    def __init__(self):
        self._sessions: dict[str, AutopilotSession] = {}
        self._lock = threading.Lock()
        # M8 SSE：订阅者用独立锁——_emit 会在持有 _lock 的代码路径里被调用
        self._subscribers: dict[str, list[_queue.Queue]] = {}
        self._sub_lock = threading.Lock()

    # ── 事件订阅（M8 SSE）─────────────────────────────────────────────────────

    def subscribe(self, session_id: str) -> _queue.Queue:
        q: _queue.Queue = _queue.Queue(maxsize=256)
        with self._sub_lock:
            self._subscribers.setdefault(session_id, []).append(q)
        return q

    def unsubscribe(self, session_id: str, q: _queue.Queue) -> None:
        with self._sub_lock:
            subs = self._subscribers.get(session_id)
            if subs and q in subs:
                subs.remove(q)
            if subs == []:
                self._subscribers.pop(session_id, None)

    def _emit(self, session: AutopilotSession, payload) -> None:
        """广播事件（payload=None 为关流哨兵）。慢消费者丢弃事件而非阻塞写章。"""
        with self._sub_lock:
            subs = list(self._subscribers.get(session.session_id) or [])
        for q in subs:
            try:
                q.put_nowait(payload)
            except _queue.Full:
                pass

    def _emit_session(self, session: AutopilotSession, reason: str) -> None:
        self._emit(
            session, {"event": "session", "reason": reason, "session": _session_snapshot(session)}
        )

    # ── 公开 API ──────────────────────────────────────────────────────────────

    def start(
        self,
        req,
        registry,
        api_key: str | None = None,
        *,
        resumed_from: str | None = None,
    ) -> AutopilotSession:
        sid = new_id("aps")
        session = AutopilotSession(
            session_id=sid,
            project_id=req.project_id,
            from_chapter=req.from_chapter,
            to_chapter=req.to_chapter,
            current_chapter=req.from_chapter,
            status="running",
            policy_mode=req.mode,
            started_at=datetime.datetime.now(datetime.UTC).isoformat(),
            budget_session_max_tokens=getattr(req, "budget_session_max_tokens", None),
            budget_session_max_usd=getattr(req, "budget_session_max_usd", None),
        )
        with self._lock:
            self._sessions[sid] = session
        self._db_insert(session, req, registry, resumed_from=resumed_from)
        thread = threading.Thread(
            target=self._run_loop,
            args=(session, req, registry, api_key),
            daemon=True,
            name=f"autopilot-{sid}",
        )
        thread.start()
        return session

    def get(self, session_id: str) -> AutopilotSession | None:
        return self._sessions.get(session_id)

    def list_for_project(self, project_id: str) -> list[AutopilotSession]:
        return [s for s in self._sessions.values() if s.project_id == project_id]

    def degrade(self, session_id: str, reason: str) -> bool:
        """请求降级到 human_gate；已完成则返回 False。"""
        with self._lock:
            s = self._sessions.get(session_id)
            if s and s.status == "running":
                s._degrade_requested = True
                return True
        return False

    def cancel(self, session_id: str) -> bool:
        """协作式取消：设置取消标志，_run_loop 在每章开始前检查。

        Returns:
            True  → 会话存在且处于可取消状态（running/degraded），已设置标志
            False → 会话不存在或已结束（可幂等调用）
        """
        with self._lock:
            s = self._sessions.get(session_id)
            if s and s.status in ("running", "degraded"):
                s._cancel_requested = True
                return True
        return False

    def cleanup_stale_sessions(self) -> list[str]:
        """将超过 TTL 的僵尸会话标记为 error，返回已清理的 session_id 列表。"""
        cleaned = []
        with self._lock:
            for sid, s in self._sessions.items():
                if s._is_stale():
                    s.status = "error"
                    s.last_error = "session TTL exceeded — possible client crash"
                    s.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
                    cleaned.append(sid)
        return cleaned

    # ── 持久化（M1-③）─────────────────────────────────────────────────────────

    def load_db_sessions(self, project_id: str, conn) -> list[AutopilotSession]:
        """读取项目库中**不在内存里**的历史会话（进程重启后找回）。

        DB 中仍为 running/degraded 的残留行说明承载线程已随旧进程消失，
        现场标为 'interrupted' 供用户显式 resume。
        """
        try:
            rows = conn.execute(
                "SELECT * FROM autopilot_sessions WHERE project_id=?"
                " ORDER BY started_at DESC LIMIT 20",
                (project_id,),
            ).fetchall()
        except Exception:
            return []
        out: list[AutopilotSession] = []
        for r in rows:
            sid = r["session_id"]
            with self._lock:
                if sid in self._sessions:
                    continue  # 内存中活着的会话以内存为准
            status = r["status"]
            if status in ("running", "degraded"):
                status = "interrupted"
                try:
                    conn.execute(
                        "UPDATE autopilot_sessions SET status='interrupted',"
                        " finished_at=COALESCE(finished_at, datetime('now'))"
                        " WHERE session_id=?",
                        (sid,),
                    )
                    conn.commit()
                except Exception:
                    pass
            out.append(
                AutopilotSession(
                    session_id=sid,
                    project_id=r["project_id"],
                    from_chapter=r["from_chapter"],
                    to_chapter=r["to_chapter"],
                    current_chapter=r["current_chapter"],
                    status=status,
                    policy_mode=r["policy_mode"],
                    chapters_done=r["chapters_done"],
                    budget_tokens_total=r["budget_tokens_total"],
                    budget_usd_total=r["budget_usd_total"],
                    consecutive_hard_issues=r["consecutive_hard_issues"],
                    last_error=r["last_error"],
                    started_at=r["started_at"],
                    finished_at=r["finished_at"],
                )
            )
        return out

    def get_db_session_req(self, session_id: str, conn) -> dict | None:
        """读取持久化行的启动参数（resume 用）。返回 None = 行不存在。"""
        try:
            row = conn.execute(
                "SELECT req_json, current_chapter, to_chapter, status"
                " FROM autopilot_sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
        except Exception:
            return None
        if row is None:
            return None
        try:
            req = json.loads(row["req_json"] or "{}")
        except Exception:
            req = {}
        return {
            "req": req,
            "current_chapter": row["current_chapter"],
            "to_chapter": row["to_chapter"],
            "status": row["status"],
        }

    def _db_insert(
        self, session: AutopilotSession, req, registry, *, resumed_from: str | None = None
    ) -> None:
        try:
            req_json = json.dumps(
                {
                    "chapter_goals": getattr(req, "chapter_goals", {}) or {},
                    "mode": session.policy_mode,
                    "budget_max_tokens_per_chapter": getattr(
                        req, "budget_max_tokens_per_chapter", None
                    ),
                    "budget_max_usd_per_chapter": getattr(req, "budget_max_usd_per_chapter", None),
                    "budget_session_max_tokens": session.budget_session_max_tokens,
                    "budget_session_max_usd": session.budget_session_max_usd,
                    "auto_degrade_after_consecutive_issues": getattr(
                        req, "auto_degrade_after_consecutive_issues", 2
                    ),
                    "pause_on_degrade": getattr(req, "pause_on_degrade", True),
                    "quality_check": getattr(req, "quality_check", False),
                    "n_candidates": getattr(req, "n_candidates", 1),
                    "batch_size": getattr(req, "batch_size", None),
                },
                ensure_ascii=False,
            )
            conn = registry.open_conn(session.project_id)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO autopilot_sessions"
                    "(session_id, project_id, from_chapter, to_chapter, current_chapter,"
                    " status, policy_mode, req_json, resumed_from, started_at, heartbeat_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                    (
                        session.session_id,
                        session.project_id,
                        session.from_chapter,
                        session.to_chapter,
                        session.current_chapter,
                        session.status,
                        session.policy_mode,
                        req_json,
                        resumed_from,
                        session.started_at,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass  # 持久化失败不阻断连写（与 _persist_draft 容错风格一致）

    def _db_update(self, session: AutopilotSession, registry) -> None:
        try:
            conn = registry.open_conn(session.project_id)
            try:
                conn.execute(
                    "UPDATE autopilot_sessions SET"
                    " current_chapter=?, status=?, policy_mode=?, chapters_done=?,"
                    " budget_tokens_total=?, budget_usd_total=?,"
                    " consecutive_hard_issues=?, last_error=?, finished_at=?,"
                    " heartbeat_at=datetime('now')"
                    " WHERE session_id=?",
                    (
                        session.current_chapter,
                        session.status,
                        session.policy_mode,
                        session.chapters_done,
                        session.budget_tokens_total,
                        round(session.budget_usd_total, 6),
                        session.consecutive_hard_issues,
                        session.last_error,
                        session.finished_at,
                        session.session_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass

    # ── 内部循环 ──────────────────────────────────────────────────────────────

    def _run_loop(self, session: AutopilotSession, req, registry, api_key: str | None):
        from ..control_plane.llm.runtime import build_configured_gateway
        from ..control_plane.orchestrator import Orchestrator
        from ..control_plane.skill_registry import SkillRegistry
        from ..skills import register_default_skills

        # v22/F6：长输出模型 → 多章连写窗口；否则（含测试的 gateway=None）走旧的逐章循环
        batch_size = self._batch_window_size(session, req, registry, api_key)
        if batch_size:
            if self._run_batch_loop(session, req, registry, api_key, batch_size):
                return
            self._finish_session(session, registry)
            return

        for chapter in range(session.from_chapter, session.to_chapter + 1):
            with self._lock:
                gate = self._gate_before_chapter(session, registry)
            if gate == "stop":
                return
            if gate == "break":
                break

            conn = None
            try:
                conn = registry.open_conn(session.project_id)
                cfg = self._chapter_cfg(session, req, registry, conn, api_key)

                gw = build_configured_gateway(cfg)
                reg = SkillRegistry()
                register_default_skills(reg)
                orch = Orchestrator(gw, reg, cfg)

                chapter_goal = (
                    req.chapter_goals.get(str(chapter)) or req.chapter_goals.get(chapter) or ""
                )
                if not chapter_goal:
                    # 未显式指定目标 → 按章节卡/上一章钩子/卷大纲/到期伏笔/已计划节拍自动拼装
                    try:
                        from .chapter_suggest import assemble_chapter_goal

                        chapter_goal, _ = assemble_chapter_goal(conn, chapter)
                    except Exception:
                        chapter_goal = ""

                # M8 SSE：章内 stage 级进度实时广播（与单章 SSE 同构）
                def _on_stage(stage, status, detail, _ch=chapter):
                    self._emit(
                        session,
                        {
                            "event": "stage",
                            "chapter": _ch,
                            "stage": stage,
                            "status": status,
                            "detail": detail,
                        },
                    )

                outcome = orch.generate_chapter(
                    chapter, conn, chapter_goal=chapter_goal, progress_cb=_on_stage
                )

                with self._lock:
                    if self._account_chapter(session, req, registry, cfg, chapter, outcome):
                        return

            except Exception as exc:
                from ..control_plane.budget import CircuitTripped

                with self._lock:
                    if isinstance(exc, CircuitTripped):
                        session.status = "circuit_broken"
                    else:
                        session.status = "error"
                    session.last_error = str(exc)[:500]
                    session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
                    self._db_update(session, registry)
                break
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        self._finish_session(session, registry)

    def _finish_session(self, session: AutopilotSession, registry) -> None:
        with self._lock:
            if session.status in ("running", "degraded"):
                session.status = "completed"
            if session.finished_at is None:
                session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._db_update(session, registry)
        self._emit_session(session, "finished")
        self._emit(session, None)

    def _gate_before_chapter(self, session: AutopilotSession, registry) -> str | None:
        """每章开始前（调用方持有 _lock）：取消 / 降级 / 会话预算检查。

        返回 ``"stop"``（已写终态并广播，调用方直接 return）、``"break"``（会话已非
        运行态，跳到收尾）或 ``None``（继续写下一章）。
        """
        # 检查取消标志
        if session._cancel_requested:
            session.status = "canceled"
            session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._db_update(session, registry)
            self._emit_session(session, "canceled")
            self._emit(session, None)
            return "stop"
        # 检查降级标志
        if session._degrade_requested and session.policy_mode != "human_gate":
            session.policy_mode = "human_gate"
            session.status = "degraded"
            session._degrade_requested = False
        elif session.status not in ("running", "degraded"):
            return "break"
        # 检查会话级预算封顶（E4 跨章累计）
        if (
            session.budget_session_max_tokens
            and session.budget_tokens_total >= session.budget_session_max_tokens
        ):
            session.status = "circuit_broken"
            session.last_error = "session token budget exceeded"
            session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._db_update(session, registry)
            self._emit_session(session, "circuit_broken")
            self._emit(session, None)
            return "stop"
        if (
            session.budget_session_max_usd
            and session.budget_usd_total >= session.budget_session_max_usd
        ):
            session.status = "circuit_broken"
            session.last_error = "session USD budget exceeded"
            session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._db_update(session, registry)
            self._emit_session(session, "circuit_broken")
            self._emit(session, None)
            return "stop"
        return None

    def _chapter_cfg(self, session: AutopilotSession, req, registry, conn, api_key: str | None):
        """逐章配置（手工构建，不经 build_project_config；与旧循环逐项一致）。"""
        from ..config import NovelForgeConfig

        cfg = NovelForgeConfig(
            project_id=session.project_id,
            db_path=registry.get(session.project_id).db_path
            if registry.get(session.project_id)
            else "novel.db",
        )
        cfg.governance.mode = session.policy_mode
        if req.budget_max_tokens_per_chapter:
            cfg.budget.max_tokens_per_chapter = req.budget_max_tokens_per_chapter
        if req.budget_max_usd_per_chapter:
            cfg.budget.max_usd_per_chapter = req.budget_max_usd_per_chapter
        if getattr(req, "quality_check", False):
            cfg.quality.enabled = True
        _n_cands = getattr(req, "n_candidates", 1) or 1
        if _n_cands > 1:
            cfg.candidates.n_candidates = max(1, min(3, _n_cands))
        from ..config import apply_project_memory_settings, apply_runtime_env
        from ..control_plane.llm.runtime import apply_provider_env

        apply_project_memory_settings(cfg, conn)
        apply_runtime_env(cfg)  # env 覆盖项目记忆设置（运维优先级最高）
        # 与 build_project_config 同序：provider 端点不得充当 embedding 回退端点
        apply_provider_env(cfg, api_key=api_key)
        return cfg

    def _account_chapter(
        self,
        session: AutopilotSession,
        req,
        registry,
        cfg,
        chapter: int,
        outcome,
        *,
        batch: bool = False,
    ) -> bool:
        """每章完成后的会话记账与降级判定（调用方持有 _lock）。返回 True = 已暂停挂机
        （终态已写入并广播），调用方必须立即结束循环。

        ``batch=True``（多章连写）时未落库的失败章只记成本：连写编排会从该章重写，
        不计入完成数，也不推进断点。
        """
        if batch and not outcome.ok:
            session.budget_tokens_total += outcome.usage_tokens
            session.budget_usd_total += outcome.usage_usd
            session._touch()
            self._db_update(session, registry)
            return False

        # 跨章累计（E4：会话级 budget 累加）
        session.budget_tokens_total += outcome.usage_tokens
        session.budget_usd_total += outcome.usage_usd
        session.chapters_done += 1
        session.current_chapter = chapter + 1
        session._touch()

        hard_issues = [i for i in (outcome.issues or []) if i.get("severity") == "block"]
        # M5-⑦：质量分低于阈值视同一次 hard issue，连续低分同样触发降级
        q_score = getattr(outcome, "quality_score", None)
        low_quality = (
            cfg.quality.enabled
            and evaluate_quality(  # v22/F4 分维度门控
                q_score, getattr(outcome, "quality_dimensions", None), cfg.quality
            ).low
        )
        # P1#11：结算降级计入连续问题——连续失败自然转人审
        degraded = getattr(outcome, "state_degraded", False)
        auto_degraded_now = False
        if hard_issues or low_quality or degraded:
            session.consecutive_hard_issues += 1
            if session.consecutive_hard_issues >= req.auto_degrade_after_consecutive_issues:
                prev_mode = session.policy_mode
                session.policy_mode = "human_gate"
                if session.status == "running":
                    session.status = "degraded"
                # P0#1：auto_promote（无干预连写）连续失败 → 暂停挂机，
                # 抛降级预警交回作者；hybrid 保持旧行为（human_gate 续写）
                auto_degraded_now = prev_mode == "auto_promote" and getattr(
                    req, "pause_on_degrade", True
                )
        else:
            session.consecutive_hard_issues = 0
        if auto_degraded_now:
            session.status = "paused"
            session.last_error = (
                f"auto-degraded: 连续 {session.consecutive_hard_issues} 章"
                " hard block/低分/结算降级未消除（修订上限内无法自愈），"
                "策略已退化为 human_gate 并暂停挂机；处理审核队列后可 resume 续写"
            )
            session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._db_update(session, registry)
            self._emit(
                session,
                {
                    "event": "session",
                    "reason": "degrade_alert",
                    "chapter": chapter,
                    "consecutive_hard_issues": session.consecutive_hard_issues,
                    "session": _session_snapshot(session),
                },
            )
            self._emit(session, None)
            return True
        self._db_update(session, registry)  # 每章一次写穿（天然 checkpoint）
        self._emit_session(session, "chapter_done")
        return False

    # ── v22/F6 多章连写 ────────────────────────────────────────────────────────

    def _batch_window_size(
        self, session: AutopilotSession, req, registry, api_key: str | None
    ) -> int:
        """探测连写容量：返回单次连写章数（≥ 门槛），0 = 走旧逐章循环。

        ``batch_size=1`` 显式要求逐章；gateway 不可构建/不可探测（测试里
        build_gateway 返回 None）或模型未声明 long_output → 0。
        """
        requested = getattr(req, "batch_size", None)
        if requested == 1:
            return 0
        conn = None
        try:
            from ..control_plane.batch import batch_capacity, batch_threshold
            from ..control_plane.llm.runtime import build_configured_gateway
            from ..writing_profiles import get_project_writing_profile

            conn = registry.open_conn(session.project_id)
            cfg = self._chapter_cfg(session, req, registry, conn, api_key)
            gateway = build_configured_gateway(cfg)
            if gateway is None:
                return 0
            capacity = batch_capacity(
                gateway,
                cfg,
                get_project_writing_profile(conn, chapter=session.from_chapter),
            )
            if requested:
                capacity = min(capacity, int(requested))
            return capacity if capacity >= batch_threshold(cfg) else 0
        except Exception:
            return 0
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _run_batch_loop(
        self, session: AutopilotSession, req, registry, api_key: str | None, batch_size: int
    ) -> bool:
        """多章连写窗口（run_batch）。逐章记账/降级复用 ``_account_chapter``；
        取消/降级/预算在每章与每次连写调用前检查。返回 True = 终态已广播。"""
        from ..control_plane.batch import run_batch
        from ..control_plane.llm.runtime import build_configured_gateway
        from ..control_plane.orchestrator import Orchestrator
        from ..control_plane.skill_registry import SkillRegistry
        from ..skills import register_default_skills

        state: dict = {"terminal": False, "gate": None}
        conn = None
        outcome = None
        try:
            conn = registry.open_conn(session.project_id)
            acct_cfg = self._chapter_cfg(session, req, registry, conn, api_key)

            def make_orchestrator(budget_scale: int = 1):
                # 每次全新 cfg/gateway/ledger：policy_mode 随降级实时生效，revise_rounds 不串章
                cfg = self._chapter_cfg(session, req, registry, conn, api_key)
                scale = max(1, int(budget_scale or 1))
                if scale > 1:
                    cfg.budget.max_tokens_per_chapter = int(
                        cfg.budget.max_tokens_per_chapter * scale
                    )
                    cfg.budget.max_usd_per_chapter = float(cfg.budget.max_usd_per_chapter * scale)
                reg = SkillRegistry()
                register_default_skills(reg)
                return Orchestrator(build_configured_gateway(cfg), reg, cfg)

            def cancel_cb() -> bool:
                if state["terminal"] or state["gate"]:
                    return True
                with self._lock:
                    gate = self._gate_before_chapter(session, registry)
                if gate:
                    state["gate"] = gate
                    state["terminal"] = gate == "stop"
                    return True
                return False

            def chapter_cb(chapter: int, chapter_outcome) -> None:
                with self._lock:
                    if self._account_chapter(
                        session, req, registry, acct_cfg, chapter, chapter_outcome, batch=True
                    ):
                        state["terminal"] = True

            def progress_cb(event: dict) -> None:
                kind = event.get("event")
                if kind == "batch_draft":
                    # 连写调用的成本在调用发生时计入会话预算；顺带刷新心跳（长调用防 TTL 误杀）
                    with self._lock:
                        session.budget_tokens_total += int(event.get("tokens") or 0)
                        session.budget_usd_total += float(event.get("usd") or 0.0)
                        session._touch()
                        self._db_update(session, registry)
                if kind in (
                    "stage",
                    "batch_start",
                    "batch_draft",
                    "batch_discarded",
                    "batch_regenerate",
                ):
                    self._emit(session, event)

            outcome = run_batch(
                conn,
                start_chapter=session.from_chapter,
                count=session.to_chapter - session.from_chapter + 1,
                make_orchestrator=make_orchestrator,
                chapter_goals=req.chapter_goals or {},
                origin="autopilot",
                progress_cb=progress_cb,
                cancel_cb=cancel_cb,
                chapter_cb=chapter_cb,
                batch_size=batch_size,
            )
        except Exception as exc:
            from ..control_plane.budget import CircuitTripped

            if state["terminal"]:
                return True
            with self._lock:
                session.status = "circuit_broken" if isinstance(exc, CircuitTripped) else "error"
                session.last_error = str(exc)[:500]
                session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
                self._db_update(session, registry)
            return False
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

        if state["terminal"]:
            return True
        with self._lock:
            session.current_chapter = max(session.current_chapter, outcome.next_chapter)
            if outcome.error and session.status in ("running", "degraded"):
                session.status = (
                    "circuit_broken" if outcome.error_kind == "circuit_broken" else "error"
                )
                session.last_error = outcome.error[:500]
                session.finished_at = datetime.datetime.now(datetime.UTC).isoformat()
            self._db_update(session, registry)
        return False


# 全局单例（与 deps._registry 模式一致）
_manager: AutopilotManager | None = None
_manager_lock = threading.Lock()


def get_autopilot_manager() -> AutopilotManager:
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = AutopilotManager()
    return _manager
