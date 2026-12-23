"""Markdown / TXT 只读导出端点测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("NOVELFORGE_API_KEY", raising=False)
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


def _seed_project_with_chapters_and_facts(client: TestClient, name: str = "山海长歌") -> str:
    resp = client.post("/v1/projects", json={"name": name, "genre": "xuanhuan"})
    assert resp.status_code == 201
    pid = resp.json()["project_id"]

    from novelforge.app.deps import get_registry
    from novelforge.control_plane.orchestrator import _persist_draft

    registry = get_registry()
    meta = registry.get(pid)
    assert meta is not None
    conn = registry.open_conn(pid)
    try:
        # Insert chapter 2 before chapter 1 to verify ascending order
        _persist_draft(conn, "第二章初稿内容。", 2, pid, meta.db_path)
        _persist_draft(conn, "第二章最终修订正文。", 2, pid, meta.db_path)
        _persist_draft(conn, "第一章旧版内容。", 1, pid, meta.db_path)
        _persist_draft(conn, "第一章最终正文，主角陆天登场。", 1, pid, meta.db_path)

        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, title, goal) VALUES(?,?,?,?)",
            ("card_1", 1, "初入山门", "觉醒灵根"),
        )
        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, title, goal) VALUES(?,?,?,?)",
            ("card_2", 2, "试剑台", "初战告捷"),
        )
        conn.execute(
            "INSERT INTO entities(id, entity_type, canonical_name) VALUES(?,?,?)",
            ("ent_1", "character", "陆天"),
        )
        conn.execute(
            "INSERT INTO facts(id, entity_id, fact_type, subject, predicate, object,"
            " valid_from_chapter, status, current_revision_id) VALUES(?,?,?,?,?,?,?,?,?)",
            ("fact_1", "ent_1", "power_system", "陆天", "境界", "炼气三层", 1, "canon", "rev_1"),
        )
        conn.commit()
    finally:
        conn.close()
    return pid


class TestExportEndpoint:
    def test_export_book_md_with_bible_in_ascending_order(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        r = client.get(f"/v1/{pid}/export?format=md&scope=book&include_bible=true")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/markdown")
        assert "charset=utf-8" in r.headers["content-type"].lower()
        assert r.headers["content-disposition"].startswith("attachment;")
        assert ".md" in r.headers["content-disposition"]

        body = r.text
        assert "# 山海长歌" in body
        assert "## 第 1 章 初入山门" in body
        assert "第一章最终正文，主角陆天登场。" in body
        assert "第一章旧版内容。" not in body
        assert "## 第 2 章 试剑台" in body
        assert "第二章最终修订正文。" in body
        assert "第二章初稿内容。" not in body
        assert body.index("第 1 章 初入山门") < body.index("第 2 章 试剑台")
        assert "# Story Bible" in body
        assert "陆天" in body
        assert "炼气三层" in body
        assert body.index("第二章最终修订正文。") < body.index("# Story Bible")

    def test_export_book_txt_without_and_with_bible(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        r_plain = client.get(f"/v1/{pid}/export?format=txt&scope=book&include_bible=false")
        assert r_plain.status_code == 200
        assert r_plain.headers["content-type"].startswith("text/plain")
        assert "山海长歌" in r_plain.text
        assert "第一章最终正文，主角陆天登场。" in r_plain.text
        assert "Story Bible" not in r_plain.text

        r_with_bible = client.get(f"/v1/{pid}/export?format=txt&scope=book&include_bible=true")
        assert r_with_bible.status_code == 200
        assert "Story Bible" in r_with_bible.text
        assert "炼气三层" in r_with_bible.text
        assert "**境界**" not in r_with_bible.text

    def test_export_single_chapter_txt_and_md(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        r_txt = client.get(f"/v1/{pid}/export?format=txt&scope=chapter&chapter_no=1")
        assert r_txt.status_code == 200
        assert r_txt.headers["content-type"].startswith("text/plain")
        assert "-ch1.txt" in r_txt.headers["content-disposition"]
        assert "第 1 章 初入山门" in r_txt.text
        assert "第一章最终正文，主角陆天登场。" in r_txt.text
        assert "第二章最终修订正文。" not in r_txt.text

        r_md = client.get(f"/v1/{pid}/export?format=md&scope=chapter&chapter_no=2")
        assert r_md.status_code == 200
        assert "# 第 2 章 试剑台" in r_md.text
        assert "第二章最终修订正文。" in r_md.text

    def test_export_single_chapter_missing_and_validation(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        r_missing = client.get(f"/v1/{pid}/export?format=txt&scope=chapter&chapter_no=99")
        assert r_missing.status_code == 404

        r_no_param = client.get(f"/v1/{pid}/export?format=txt&scope=chapter")
        assert r_no_param.status_code == 422

    def test_export_bible_only_md_and_txt(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        r_md = client.get(f"/v1/{pid}/export?format=md&scope=bible")
        assert r_md.status_code == 200
        assert "-world-bible.md" in r_md.headers["content-disposition"]
        assert "# Story Bible" in r_md.text
        assert "陆天" in r_md.text
        assert "第一章最终正文" not in r_md.text

        r_txt = client.get(f"/v1/{pid}/export?format=txt&scope=bible")
        assert r_txt.status_code == 200
        assert "-world-bible.txt" in r_txt.headers["content-disposition"]
        assert "Story Bible" in r_txt.text
        assert "陆天" in r_txt.text
        assert "炼气三层" in r_txt.text

    def test_export_missing_project_returns_404(self, client):
        r = client.get("/v1/nonexistent_project/export?format=md&scope=book")
        assert r.status_code == 404

    def test_export_sanitizes_malicious_project_title(self, client):
        pid = _seed_project_with_chapters_and_facts(
            client, name='../../evil"\r\nX-Injected: yes*<>|?.txt'
        )
        r = client.get(f"/v1/{pid}/export?format=md&scope=book")
        assert r.status_code == 200
        cd = r.headers["content-disposition"]
        assert "\r" not in cd
        assert "\n" not in cd
        assert ".." not in cd
        assert "X-Injected" not in r.headers
        assert cd.startswith('attachment; filename="')

    def test_export_respects_api_key_middleware(self, tmp_data, monkeypatch):
        monkeypatch.setenv("NOVELFORGE_API_KEY", "secret-test-key")
        from novelforge.app.main import app

        with TestClient(app) as c:
            resp = c.post(
                "/v1/projects",
                json={"name": "AuthBook", "genre": "xuanhuan"},
                headers={"Authorization": "Bearer secret-test-key"},
            )
            assert resp.status_code == 201
            pid = resp.json()["project_id"]

            unauth = c.get(f"/v1/{pid}/export?format=md&scope=book")
            assert unauth.status_code == 401

            auth = c.get(
                f"/v1/{pid}/export?format=md&scope=book",
                headers={"Authorization": "Bearer secret-test-key"},
            )
            assert auth.status_code == 200
            assert "# AuthBook" in auth.text

    def test_export_is_strictly_read_only(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        from novelforge.app.deps import get_registry

        def _counts():
            conn = get_registry().open_conn(pid)
            try:
                return (
                    conn.execute("SELECT COUNT(*) FROM draft_index").fetchone()[0],
                    conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
                    conn.execute("SELECT COUNT(*) FROM fact_candidates").fetchone()[0],
                )
            finally:
                conn.close()

        before = _counts()
        assert (
            client.get(f"/v1/{pid}/export?format=md&scope=book&include_bible=true").status_code
            == 200
        )
        assert (
            client.get(f"/v1/{pid}/export?format=txt&scope=chapter&chapter_no=1").status_code == 200
        )
        assert client.get(f"/v1/{pid}/export?format=md&scope=bible").status_code == 200
        after = _counts()
        assert before == after
