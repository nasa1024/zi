"""auto_promote：章节抽取的事实带原文证据才能自动入 canon，入库后能被后续章节召回。"""

from __future__ import annotations

import json

import pytest

from novelforge.config import NovelForgeConfig
from novelforge.control_plane.orchestrator import _proposals_to_candidates
from novelforge.db.connection import init_db
from novelforge.governance.conflict import classify_risk
from novelforge.governance.gate import Route
from novelforge.governance.promotion_policy import PromotionPolicy
from novelforge.memory.recall import gather_hard_context

DRAFT = (
    "清晨，温照推开灯铺的门。\n\n"
    "季红药把药碗放在桌上：“你腕骨上的剑痕，是昨夜才浮出来的。”\n\n"
    "温照低头，看见那道剑痕正隐隐发烫。"
)


@pytest.fixture
def conn(tmp_path):
    value = init_db(tmp_path / "novel.db")
    yield value
    value.close()


def _auto_cfg():
    cfg = NovelForgeConfig()
    cfg.governance.mode = "auto_promote"
    return cfg


def _route(conn, proposal, draft_text=DRAFT):
    cfg = _auto_cfg()
    cand = _proposals_to_candidates([proposal], 2, conn, draft_text=draft_text)[0]
    cand.risk_tier = classify_risk(cand, cfg)
    return cand, PromotionPolicy.decide(cand, None, cfg)


def test_proposal_grounded_in_text_is_committed_with_its_quote(conn):
    proposal = {
        "op": "add",
        "fact_type": "character_trait",
        "entity": "温照",
        "new": {"subject": "温照", "predicate": "身体标记", "object": "腕骨上的剑痕"},
        "evidence_refs": [{"chapter": 2, "quote": "温照低头，看见那道剑痕正隐隐发烫。"}],
    }
    cand, route = _route(conn, proposal)
    refs = json.loads(cand.evidence_refs)
    assert refs == [{"chapter": 2, "quote": "温照低头，看见那道剑痕正隐隐发烫。"}]
    assert route == Route.COMMIT
    stored = conn.execute(
        "SELECT evidence_refs FROM fact_candidates WHERE candidate_id=?",
        (cand.candidate_id,),
    ).fetchone()["evidence_refs"]
    assert json.loads(stored) == refs


def test_value_found_verbatim_counts_as_evidence(conn):
    proposal = {
        "op": "add",
        "fact_type": "character_trait",
        "entity": "温照",
        "new": {"subject": "温照", "predicate": "身体标记", "object": "腕骨上的剑痕"},
    }
    cand, route = _route(conn, proposal)
    assert json.loads(cand.evidence_refs)[0]["quote"] == "腕骨上的剑痕"
    assert route == Route.COMMIT


def test_unsupported_or_misquoted_proposal_stays_in_review(conn):
    proposal = {
        "op": "add",
        "fact_type": "character_trait",
        "entity": "温照",
        "new": {"subject": "温照", "predicate": "师承", "object": "玄霄剑派掌门的关门弟子"},
        "evidence_refs": [{"chapter": 2, "quote": "温照是掌门亲传。"}],  # 正文里没有这句
    }
    cand, route = _route(conn, proposal)
    assert cand.evidence_refs is None
    assert route == Route.REVIEW


def test_high_risk_fact_needs_review_even_with_evidence(conn):
    proposal = {
        "op": "add",
        "fact_type": "item",
        "entity": "温照",
        "new": {"subject": "温照", "predicate": "持有", "object": "药碗"},
    }
    cand, route = _route(conn, proposal)
    assert cand.evidence_refs is not None
    assert route == Route.REVIEW


def _canon(conn, fid, subject, obj, chapter, *, entity_id=None, fact_type="character_trait"):
    conn.execute(
        "INSERT INTO facts(id, entity_id, fact_type, subject, predicate, object, status,"
        " valid_from_chapter, current_revision_id) VALUES(?,?,?,?,?,?,'canon',?,'rev')",
        (fid, entity_id, fact_type, subject, "状态", obj, chapter),
    )


def test_canon_recall_keeps_new_subjects_and_opening_facts(conn):
    conn.execute(
        "INSERT INTO entities(id, canonical_name, entity_type) VALUES('e1','温照','character')"
    )
    _canon(conn, "f_seed", "温照", "灵根残缺", 0, entity_id="e1")
    _canon(conn, "f_new", "老秦", "渡口的摆渡人，左手缺两指", 2)  # 正文新出场、尚未建实体
    for i in range(60):  # 之后陆续入库的事实
        _canon(conn, f"f_{i:02d}", "温照", f"第{i}条近况", 3 + i, entity_id="e1")
    conn.commit()
    objects = {f["object"] for f in gather_hard_context(["e1"], 80, conn).canon_facts}
    assert "灵根残缺" in objects  # 开书设定不被新事实挤出 LIMIT
    early = {f["object"] for f in gather_hard_context(["e1"], 5, conn).canon_facts}
    assert "渡口的摆渡人，左手缺两指" in early  # 不挂实体的新人物事实也能召回


def test_extraction_quote_becomes_evidence_refs():
    from novelforge.skills.cold_extract_skill import _parse_proposals

    text = (
        '```proposals\n[{"fact_type": "character_trait", "entity": "温照",'
        ' "new": {"subject": "温照", "predicate": "身体标记", "object": "剑痕"},'
        ' "evidence": "温照低头，看见那道剑痕正隐隐发烫。"}]\n```'
    )
    (proposal,) = _parse_proposals(text, 2)
    assert "evidence" not in proposal
    assert proposal["evidence_refs"] == [
        {"chapter": 2, "quote": "温照低头，看见那道剑痕正隐隐发烫。"}
    ]


def test_event_without_story_time_is_routed_to_review_not_a_crash(conn):
    """章节抽取的 event 没有 story_time_start：投影失败转人审，不让整批结算失败。"""
    from novelforge.contracts import RunContext
    from novelforge.governance.gate import apply_gate_routes
    from novelforge.governance.promotion_policy import PromotionPolicy

    cfg = _auto_cfg()
    proposal = {
        "op": "add",
        "fact_type": "event",
        "entity": "温照",
        "new": {"subject": "温照", "predicate": "发现", "object": "腕骨上的剑痕"},
    }
    conn.execute(
        "INSERT INTO entities(id, canonical_name, entity_type) VALUES('e1','温照','character')"
    )
    cand = _proposals_to_candidates([proposal], 2, conn, draft_text=DRAFT)[0]
    cand.risk_tier = classify_risk(cand, cfg)
    gate = PromotionPolicy.decide_batch([cand], None, cfg)
    assert gate.routes[0][1] == Route.COMMIT
    outcome = apply_gate_routes(
        RunContext(conn=conn, policy_mode="auto_promote", actor="test"),
        gate,
        {"chapter": 2},
    )
    assert not outcome.committed and outcome.queued == [cand.candidate_id]
    assert conn.execute("SELECT COUNT(*) FROM facts WHERE status='canon'").fetchone()[0] == 0
