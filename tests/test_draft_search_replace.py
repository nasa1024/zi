"""Tests for manuscript-wide draft search and batch find-and-replace APIs."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    import novelforge.app.autopilot_manager as ap_mod
    import novelforge.app.deps as deps_mod

    deps_mod._registry = None
    ap_mod._manager = None
    yield tmp_path
    deps_mod._registry = None
    ap_mod._manager = None


@pytest.fixture
def client(tmp_data):
    from novelforge.app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def project(client):
    r = client.post("/v1/projects", json={"name": "检索替换测试", "genre": "xuanhuan"})
    assert r.status_code == 201
    return r.json()


def _save_draft(client: TestClient, project_id: str, chapter: int, text: str, base_rev=None):
    r = client.patch(
        f"/v1/{project_id}/chapters/{chapter}/draft",
        json={"draft_text": text, "base_revision_id": base_rev},
    )
    assert r.status_code == 200, r.text
    return r.json()


class TestSearchDrafts:
    def test_cjk_english_punctuation_and_offsets(self, client, project):
        pid = project["project_id"]
        ch1 = _save_draft(
            client,
            pid,
            1,
            "第一行：少年林风站在“青云宗”山门前。\n第二行：LinFeng looked at the dragon, and Dragon roared!",
        )
        ch2 = _save_draft(
            client,
            pid,
            2,
            "林风推开石门，听见师兄喊道：「青云宗不收懦夫！」\nA dragon-rider passed by.",
        )

        # CJK search across chapters
        res = client.get(f"/v1/{pid}/search/drafts", params={"q": "林风"})
        assert res.status_code == 200
        body = res.json()
        assert body["total_matches"] == 2
        assert body["total_chapters"] == 2
        assert body["search_mode"] == "l0_scan"
        assert [c["chapter"] for c in body["chapters"]] == [1, 2]
        assert body["chapters"][0]["revision_id"] == ch1["revision_id"]
        assert body["chapters"][1]["revision_id"] == ch2["revision_id"]

        hit1 = body["chapters"][0]["matches"][0]
        assert hit1["line_no"] == 1
        assert hit1["match_text"] == "林风"
        assert hit1["snippet"][hit1["snippet_match_start"] : hit1["snippet_match_end"]] == "林风"

        # Punctuation search (falls back to L0 scan)
        punct = client.get(f"/v1/{pid}/search/drafts", params={"q": "“青云宗”"})
        assert punct.status_code == 200
        pbody = punct.json()
        assert pbody["total_matches"] == 1
        assert pbody["chapters"][0]["chapter"] == 1
        assert pbody["search_mode"] == "l0_scan"

        # Case-insensitive vs case-sensitive English search
        ci = client.get(f"/v1/{pid}/search/drafts", params={"q": "dragon"})
        assert ci.status_code == 200
        assert ci.json()["total_matches"] == 3

        cs = client.get(
            f"/v1/{pid}/search/drafts",
            params={"q": "Dragon", "case_sensitive": "true"},
        )
        assert cs.status_code == 200
        assert cs.json()["total_matches"] == 1

        # Whole-word English search uses FTS narrowing when all chapters are indexed
        ww = client.get(
            f"/v1/{pid}/search/drafts",
            params={"q": "dragon", "whole_word": "true"},
        )
        assert ww.status_code == 200
        wbody = ww.json()
        assert wbody["search_mode"] == "fts_narrowed"
        assert wbody["total_matches"] == 3  # 'dragon,' 'Dragon' 'dragon-rider'

        # Whole-word excludes partial word match
        _save_draft(client, pid, 3, "He saw a dragonfly in the garden.")
        ww_after = client.get(
            f"/v1/{pid}/search/drafts",
            params={"q": "dragon", "whole_word": "true"},
        )
        assert ww_after.status_code == 200
        assert ww_after.json()["total_matches"] == 3
        assert [c["chapter"] for c in ww_after.json()["chapters"]] == [1, 2]

    def test_chapter_bounds_and_pagination(self, client, project):
        pid = project["project_id"]
        _save_draft(client, pid, 1, "星辰一 星辰二")
        _save_draft(client, pid, 2, "星辰三 星辰四")
        _save_draft(client, pid, 3, "星辰五")

        bounded = client.get(
            f"/v1/{pid}/search/drafts",
            params={"q": "星辰", "chapter_from": 2, "chapter_to": 3},
        )
        assert bounded.status_code == 200
        bbody = bounded.json()
        assert bbody["total_matches"] == 3
        assert [c["chapter"] for c in bbody["chapters"]] == [2, 3]

        page1 = client.get(
            f"/v1/{pid}/search/drafts",
            params={"q": "星辰", "limit": 2, "offset": 0},
        )
        assert page1.status_code == 200
        p1 = page1.json()
        assert p1["total_matches"] == 5
        assert p1["returned_matches"] == 2
        assert p1["truncated"] is True

        page2 = client.get(
            f"/v1/{pid}/search/drafts",
            params={"q": "星辰", "limit": 2, "offset": 4},
        )
        assert page2.status_code == 200
        p2 = page2.json()
        assert p2["returned_matches"] == 1
        assert p2["truncated"] is False

        # Invalid chapter bounds -> 422
        invalid = client.get(
            f"/v1/{pid}/search/drafts",
            params={"q": "星辰", "chapter_from": 5, "chapter_to": 2},
        )
        assert invalid.status_code == 422

    def test_only_searches_latest_revision(self, client, project):
        pid = project["project_id"]
        r0 = _save_draft(client, pid, 1, "旧名字林风出场。")
        _save_draft(client, pid, 1, "新名字林渊出场。", base_rev=r0["revision_id"])

        old_res = client.get(f"/v1/{pid}/search/drafts", params={"q": "林风"})
        assert old_res.status_code == 200
        assert old_res.json()["total_matches"] == 0

        new_res = client.get(f"/v1/{pid}/search/drafts", params={"q": "林渊"})
        assert new_res.status_code == 200
        assert new_res.json()["total_matches"] == 1


class TestBatchReplaceDrafts:
    def test_dry_run_preview_does_not_mutate_files_or_db(self, client, project):
        pid = project["project_id"]
        db_path = Path(project["db_path"])
        l0_dir = db_path.parent / "l0"

        ch1 = _save_draft(client, pid, 1, "林风走进青云殿，林风抬头看天。")
        ch2 = _save_draft(client, pid, 2, "众人都在呼喊林风的名字。")

        l0_files_before = sorted(p.name for p in l0_dir.iterdir())

        res = client.post(
            f"/v1/{pid}/drafts/replace",
            json={
                "query": "林风",
                "replacement": "林渊",
                "dry_run": True,
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["dry_run"] is True
        assert body["total_replacements"] == 3
        assert body["affected_chapters"] == 2
        assert body["chapters"][0]["base_revision_id"] == ch1["revision_id"]
        assert body["chapters"][0]["new_revision_id"] is None
        assert body["chapters"][0]["replacement_count"] == 2
        assert body["chapters"][1]["base_revision_id"] == ch2["revision_id"]
        assert body["chapters"][1]["replacement_count"] == 1
        assert "林风" in body["chapters"][0]["snippets"][0]["before"]
        assert "林渊" in body["chapters"][0]["snippets"][0]["after"]

        # Verify nothing changed on disk or in DB
        assert sorted(p.name for p in l0_dir.iterdir()) == l0_files_before
        latest1 = client.get(f"/v1/{pid}/chapters/1/draft").json()
        assert latest1["revision_id"] == ch1["revision_id"]
        assert "林风" in latest1["draft_text"]

    def test_commit_creates_append_only_revisions_updates_fts_and_supersedes_alignment(
        self, client, project
    ):
        from novelforge.app.deps import get_registry

        pid = project["project_id"]
        db_path = Path(project["db_path"])
        l0_dir = db_path.parent / "l0"

        ch1 = _save_draft(client, pid, 1, "林风拔剑，林风冲向妖兽。")
        ch2 = _save_draft(client, pid, 2, "长老拍了拍林风的肩膀。")
        l0_files_before = set(p.name for p in l0_dir.iterdir())

        # Seed current chapter_actuals & plan_alignment_reports rows for chapter 1
        conn = get_registry().open_conn(pid)
        try:
            conn.execute(
                "INSERT INTO chapter_actuals(id, chapter, draft_id, payload_json, extractor_version, status)"
                " VALUES('act_1', 1, ?, '{}', 'v1', 'current')",
                (ch1["revision_id"],),
            )
            conn.execute(
                "INSERT INTO plan_alignment_reports("
                "id, chapter, actuals_id, goal_score, beat_score, arc_score,"
                " volume_score, reveal_score, divergence_score, divergence_level,"
                " evaluator_version, status"
                ") VALUES('rep_1', 1, 'act_1', 1.0, 1.0, 1.0, 1.0, 1.0, 0.0, 'normal', 'v1', 'current')"
            )
            conn.commit()
        finally:
            conn.close()

        preview = client.post(
            f"/v1/{pid}/drafts/replace",
            json={"query": "林风", "replacement": "林渊", "dry_run": True},
        ).json()
        expected = {str(item["chapter"]): item["base_revision_id"] for item in preview["chapters"]}

        commit = client.post(
            f"/v1/{pid}/drafts/replace",
            json={
                "query": "林风",
                "replacement": "林渊",
                "dry_run": False,
                "expected_base_revisions": expected,
            },
        )
        assert commit.status_code == 200, commit.text
        cbody = commit.json()
        assert cbody["dry_run"] is False
        assert cbody["total_replacements"] == 3
        assert cbody["affected_chapters"] == 2
        assert cbody["chapters"][0]["new_revision_id"] != ch1["revision_id"]
        assert cbody["chapters"][1]["new_revision_id"] != ch2["revision_id"]

        # Append-only L0 history preserved
        l0_files_after = set(p.name for p in l0_dir.iterdir())
        assert l0_files_before.issubset(l0_files_after)
        assert len(l0_files_after) == len(l0_files_before) + 2

        # Latest draft text updated and old revision still restorable
        latest1 = client.get(f"/v1/{pid}/chapters/1/draft").json()
        assert latest1["draft_text"] == "林渊拔剑，林渊冲向妖兽。"
        revs1 = client.get(f"/v1/{pid}/chapters/1/draft/revisions").json()
        assert revs1["total"] == 2

        # FTS updated: old term gone, new term present
        assert (
            client.get(f"/v1/{pid}/search/drafts", params={"q": "林风"}).json()["total_matches"]
            == 0
        )
        assert (
            client.get(f"/v1/{pid}/search/drafts", params={"q": "林渊"}).json()["total_matches"]
            == 3
        )

        # chapter_actuals & plan_alignment_reports marked superseded
        conn = get_registry().open_conn(pid)
        try:
            act_status = conn.execute(
                "SELECT status FROM chapter_actuals WHERE id='act_1'"
            ).fetchone()["status"]
            rep_status = conn.execute(
                "SELECT status FROM plan_alignment_reports WHERE id='rep_1'"
            ).fetchone()["status"]
            assert act_status == "superseded"
            assert rep_status == "superseded"
        finally:
            conn.close()

    def test_stale_revision_returns_409_and_writes_no_partial_replacements(self, client, project):
        pid = project["project_id"]
        ch1 = _save_draft(client, pid, 1, "林风站在山顶。")
        ch2 = _save_draft(client, pid, 2, "林风走下石阶。")

        # Chapter 2 advances after preview
        ch2_newer = _save_draft(
            client,
            pid,
            2,
            "林风走下石阶，望见远方。",
            base_rev=ch2["revision_id"],
        )

        res = client.post(
            f"/v1/{pid}/drafts/replace",
            json={
                "query": "林风",
                "replacement": "林渊",
                "dry_run": False,
                "expected_base_revisions": {
                    "1": ch1["revision_id"],
                    "2": ch2["revision_id"],  # stale!
                },
            },
        )
        assert res.status_code == 409, res.text
        err = res.json()["error"]
        assert err["code"] == "revision_conflict"
        assert err["details"]["chapter"] == 2
        assert err["details"]["current_revision_id"] == ch2_newer["revision_id"]

        # Chapter 1 must NOT have been partially replaced
        latest1 = client.get(f"/v1/{pid}/chapters/1/draft").json()
        assert latest1["revision_id"] == ch1["revision_id"]
        assert latest1["draft_text"] == "林风站在山顶。"

    def test_active_generation_lock_blocks_commit_unless_excluded(self, client, project):
        from novelforge.app.deps import get_registry

        pid = project["project_id"]
        ch1 = _save_draft(client, pid, 1, "林风在第一章。")
        ch2 = _save_draft(client, pid, 2, "林风在第二章。")

        # Insert an active running pipeline_run on chapter 2
        conn = get_registry().open_conn(pid)
        try:
            conn.execute(
                "INSERT INTO pipeline_run(run_id, chapter, project_id, status)"
                " VALUES('run_active_2', 2, ?, 'running')",
                (pid,),
            )
            conn.commit()
        finally:
            conn.close()

        # Trying to replace both chapters -> 409 active_generation_lock
        blocked = client.post(
            f"/v1/{pid}/drafts/replace",
            json={
                "query": "林风",
                "replacement": "林渊",
                "dry_run": False,
                "expected_base_revisions": {
                    "1": ch1["revision_id"],
                    "2": ch2["revision_id"],
                },
            },
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "active_generation_lock"
        assert blocked.json()["error"]["details"]["locked_chapters"] == [2]

        # Excluding locked chapter 2 succeeds for chapter 1
        allowed = client.post(
            f"/v1/{pid}/drafts/replace",
            json={
                "query": "林风",
                "replacement": "林渊",
                "dry_run": False,
                "exclude_chapters": [2],
                "expected_base_revisions": {
                    "1": ch1["revision_id"],
                },
            },
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["affected_chapters"] == 1
        assert client.get(f"/v1/{pid}/chapters/1/draft").json()["draft_text"] == "林渊在第一章。"
        assert client.get(f"/v1/{pid}/chapters/2/draft").json()["draft_text"] == "林风在第二章。"
