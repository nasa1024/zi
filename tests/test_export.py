"""Markdown / TXT / DOCX / EPUB 只读导出端点测试。"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile

import pytest
from docx import Document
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


def _seed_volumes(
    pid: str, volumes: list[tuple[str, int, str, str | None, int | None, int | None]]
):
    from novelforge.app.deps import get_registry

    conn = get_registry().open_conn(pid)
    try:
        for vid, vno, title, synopsis, start_ch, end_ch in volumes:
            conn.execute(
                "INSERT INTO volumes(id, volume_no, title, synopsis, start_chapter, end_chapter)"
                " VALUES(?,?,?,?,?,?)",
                (vid, vno, title, synopsis, start_ch, end_ch),
            )
        conn.commit()
    finally:
        conn.close()


def _set_project_language(pid: str, language: str) -> None:
    from novelforge.app.deps import get_registry
    from novelforge.db.connection import set_meta

    conn = get_registry().open_conn(pid)
    try:
        set_meta(conn, "content_language", language)
        conn.commit()
    finally:
        conn.close()


class TestDocxAndEpubExport:
    DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    EPUB_MIME = "application/epub+zip"

    def test_export_docx_book_chapter_and_bible_scopes(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        # Book with bible (flat chapters, no volumes)
        r_book = client.get(f"/v1/{pid}/export?format=docx&scope=book&include_bible=true")
        assert r_book.status_code == 200
        assert r_book.headers["content-type"].startswith(self.DOCX_MIME)
        assert ".docx" in r_book.headers["content-disposition"]
        assert "filename*=UTF-8''" in r_book.headers["content-disposition"]

        with zipfile.ZipFile(io.BytesIO(r_book.content)) as zf:
            assert "word/document.xml" in zf.namelist()
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert 'w:type="page"' in doc_xml

        doc = Document(io.BytesIO(r_book.content))
        assert doc.core_properties.title == "山海长歌"
        assert doc.core_properties.language == "zh-CN"
        full_text = "\n".join(p.text for p in doc.paragraphs)
        assert "山海长歌" in full_text
        assert "第 1 章 初入山门" in full_text
        assert "第一章最终正文，主角陆天登场。" in full_text
        assert "第一章旧版内容。" not in full_text
        assert "第 2 章 试剑台" in full_text
        assert "第二章最终修订正文。" in full_text
        assert "Story Bible" in full_text
        assert "陆天" in full_text
        assert "炼气三层" in full_text
        assert full_text.index("第 1 章 初入山门") < full_text.index("第 2 章 试剑台")
        assert full_text.index("第二章最终修订正文。") < full_text.index("Story Bible")

        # Single chapter
        r_ch = client.get(f"/v1/{pid}/export?format=docx&scope=chapter&chapter_no=1")
        assert r_ch.status_code == 200
        assert "-ch1.docx" in r_ch.headers["content-disposition"]
        ch_doc = Document(io.BytesIO(r_ch.content))
        ch_text = "\n".join(p.text for p in ch_doc.paragraphs)
        assert "第 1 章 初入山门" in ch_text
        assert "第一章最终正文，主角陆天登场。" in ch_text
        assert "第二章最终修订正文。" not in ch_text

        # Bible only
        r_bible = client.get(f"/v1/{pid}/export?format=docx&scope=bible")
        assert r_bible.status_code == 200
        assert "-world-bible.docx" in r_bible.headers["content-disposition"]
        bible_doc = Document(io.BytesIO(r_bible.content))
        bible_text = "\n".join(p.text for p in bible_doc.paragraphs)
        assert "Story Bible" in bible_text
        assert "炼气三层" in bible_text
        assert "第一章最终正文" not in bible_text

    def test_export_epub_book_chapter_and_bible_scopes(self, client):
        pid = _seed_project_with_chapters_and_facts(client)

        r_book = client.get(f"/v1/{pid}/export?format=epub&scope=book&include_bible=true")
        assert r_book.status_code == 200
        assert r_book.headers["content-type"].startswith(self.EPUB_MIME)
        assert ".epub" in r_book.headers["content-disposition"]
        assert "filename*=UTF-8''" in r_book.headers["content-disposition"]

        with zipfile.ZipFile(io.BytesIO(r_book.content)) as zf:
            names = zf.namelist()
            assert names[0] == "mimetype"
            assert zf.read("mimetype") == b"application/epub+zip"
            assert "META-INF/container.xml" in names
            assert "EPUB/content.opf" in names
            assert "EPUB/nav.xhtml" in names
            assert "EPUB/toc.ncx" in names
            assert "EPUB/ch_1.xhtml" in names
            assert "EPUB/ch_2.xhtml" in names
            assert "EPUB/bible.xhtml" in names
            assert not any("vol_" in n for n in names)

            opf = zf.read("EPUB/content.opf").decode("utf-8")
            assert "<dc:language>zh-CN</dc:language>" in opf
            assert "<dc:title>山海长歌</dc:title>" in opf

            ch1_html = zf.read("EPUB/ch_1.xhtml").decode("utf-8")
            assert "第 1 章 初入山门" in ch1_html
            assert "第一章最终正文，主角陆天登场。" in ch1_html
            assert "第一章旧版内容。" not in ch1_html

            bible_html = zf.read("EPUB/bible.xhtml").decode("utf-8")
            assert "Story Bible" in bible_html
            assert "炼气三层" in bible_html

            # Ensure all XML/XHTML files parse cleanly
            for name in names:
                if name.endswith((".xml", ".xhtml", ".opf", ".ncx")):
                    ET.fromstring(zf.read(name))

        # Single chapter EPUB
        r_ch = client.get(f"/v1/{pid}/export?format=epub&scope=chapter&chapter_no=2")
        assert r_ch.status_code == 200
        assert "-ch2.epub" in r_ch.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(r_ch.content)) as zf:
            assert "EPUB/ch_2.xhtml" in zf.namelist()
            assert "EPUB/ch_1.xhtml" not in zf.namelist()
            assert "第二章最终修订正文。" in zf.read("EPUB/ch_2.xhtml").decode("utf-8")

        # Bible only EPUB
        r_bible = client.get(f"/v1/{pid}/export?format=epub&scope=bible")
        assert r_bible.status_code == 200
        assert "-world-bible.epub" in r_bible.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(r_bible.content)) as zf:
            assert "EPUB/bible.xhtml" in zf.namelist()
            assert "EPUB/ch_1.xhtml" not in zf.namelist()
            assert "炼气三层" in zf.read("EPUB/bible.xhtml").decode("utf-8")

    def test_export_docx_and_epub_group_chapters_by_volumes(self, client):
        pid = _seed_project_with_chapters_and_facts(client)
        _seed_volumes(
            pid,
            [
                ("vol_1", 1, "青云启程", "少年初入仙途。", 1, 1),
                ("vol_2", 2, "试剑天下", "剑锋初露。", 2, None),
            ],
        )

        # DOCX volume headings
        r_docx = client.get(f"/v1/{pid}/export?format=docx&scope=book")
        assert r_docx.status_code == 200
        doc = Document(io.BytesIO(r_docx.content))
        full_text = "\n".join(p.text for p in doc.paragraphs)
        assert "第 1 卷 青云启程" in full_text
        assert "少年初入仙途。" in full_text
        assert "第 2 卷 试剑天下" in full_text
        assert "剑锋初露。" in full_text
        assert (
            full_text.index("第 1 卷 青云启程")
            < full_text.index("第 1 章 初入山门")
            < full_text.index("第 2 卷 试剑天下")
            < full_text.index("第 2 章 试剑台")
        )

        # EPUB nested volume navigation
        r_epub = client.get(f"/v1/{pid}/export?format=epub&scope=book")
        assert r_epub.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_epub.content)) as zf:
            names = zf.namelist()
            assert "EPUB/vol_1.xhtml" in names
            assert "EPUB/vol_2.xhtml" in names
            nav_xml = zf.read("EPUB/nav.xhtml").decode("utf-8")
            assert "vol_1.xhtml" in nav_xml
            assert "第 1 卷 青云启程" in nav_xml
            assert "vol_2.xhtml" in nav_xml
            assert "第 2 卷 试剑天下" in nav_xml
            # Verify nested <ol> inside volume <li>
            nav_root = ET.fromstring(nav_xml.encode("utf-8"))
            ns = {"x": "http://www.w3.org/1999/xhtml"}
            nested_ols = nav_root.findall(".//x:nav/x:ol/x:li/x:ol", ns)
            assert len(nested_ols) == 2

    @pytest.mark.parametrize("lang", ["en-US", "en-GB"])
    def test_export_language_aware_english_docx_and_epub(self, client, lang):
        pid = _seed_project_with_chapters_and_facts(client, name="Starfall")
        _set_project_language(pid, lang)
        _seed_volumes(pid, [("vol_1", 1, "Awakening", "The journey begins.", 1, 2)])

        from novelforge.app.deps import get_registry

        conn = get_registry().open_conn(pid)
        try:
            conn.execute("UPDATE chapter_cards SET title = ? WHERE chapter = 1", ("The Gate",))
            conn.execute("UPDATE chapter_cards SET title = ? WHERE chapter = 2", ("The Duel",))
            conn.commit()
        finally:
            conn.close()

        r_docx = client.get(f"/v1/{pid}/export?format=docx&scope=book")
        assert r_docx.status_code == 200
        doc = Document(io.BytesIO(r_docx.content))
        assert doc.core_properties.language == lang
        assert doc.styles["Normal"].font.name == "Georgia"
        text = "\n".join(p.text for p in doc.paragraphs)
        assert "Volume 1: Awakening" in text
        assert "Chapter 1: The Gate" in text
        assert "Chapter 2: The Duel" in text

        r_epub = client.get(f"/v1/{pid}/export?format=epub&scope=book")
        assert r_epub.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_epub.content)) as zf:
            opf = zf.read("EPUB/content.opf").decode("utf-8")
            assert f"<dc:language>{lang}</dc:language>" in opf
            ch1_html = zf.read("EPUB/ch_1.xhtml").decode("utf-8")
            assert "Chapter 1: The Gate" in ch1_html
            css = zf.read("EPUB/style/main.css").decode("utf-8")
            assert "Georgia" in css

    def test_export_sanitizes_unsafe_xml_control_characters(self, client):
        pid = _seed_project_with_chapters_and_facts(client, name="Safe\x00Book\x0b")

        from novelforge.app.deps import get_registry
        from novelforge.control_plane.orchestrator import _persist_draft

        registry = get_registry()
        meta = registry.get(pid)
        assert meta is not None
        conn = registry.open_conn(pid)
        try:
            _persist_draft(
                conn,
                '正文包含非法控制符\x00\x0b\x0c\x1f以及 <tag> & "quotes"。',
                1,
                pid,
                meta.db_path,
            )
            conn.execute(
                "UPDATE facts SET object = ? WHERE id = 'fact_1'",
                ("炼气\x00三层 & <真元>",),
            )
            conn.commit()
        finally:
            conn.close()

        r_docx = client.get(f"/v1/{pid}/export?format=docx&scope=book&include_bible=true")
        assert r_docx.status_code == 200
        doc = Document(io.BytesIO(r_docx.content))
        docx_text = "\n".join(p.text for p in doc.paragraphs)
        assert '正文包含非法控制符以及 <tag> & "quotes"。' in docx_text
        assert "\x00" not in docx_text
        assert "炼气三层 & <真元>" in docx_text

        r_epub = client.get(f"/v1/{pid}/export?format=epub&scope=book&include_bible=true")
        assert r_epub.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_epub.content)) as zf:
            for name in zf.namelist():
                if name.endswith((".xml", ".xhtml", ".opf", ".ncx")):
                    ET.fromstring(zf.read(name))
            ch1_html = zf.read("EPUB/ch_1.xhtml").decode("utf-8")
            assert "&lt;tag&gt; &amp;" in ch1_html
            assert "\x00" not in ch1_html

    def test_export_docx_and_epub_read_only_and_in_memory(self, client, tmp_data):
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

        before_counts = _counts()
        before_files = sorted(str(p.relative_to(tmp_data)) for p in tmp_data.rglob("*"))

        for fmt in ("docx", "epub"):
            assert (
                client.get(
                    f"/v1/{pid}/export?format={fmt}&scope=book&include_bible=true"
                ).status_code
                == 200
            )
            assert (
                client.get(f"/v1/{pid}/export?format={fmt}&scope=chapter&chapter_no=1").status_code
                == 200
            )
            assert client.get(f"/v1/{pid}/export?format={fmt}&scope=bible").status_code == 200

        after_counts = _counts()
        after_files = sorted(str(p.relative_to(tmp_data)) for p in tmp_data.rglob("*"))
        assert before_counts == after_counts
        assert before_files == after_files

    @pytest.mark.parametrize("fmt", ["docx", "epub"])
    def test_export_docx_and_epub_error_cases(self, client, fmt):
        pid = _seed_project_with_chapters_and_facts(client)

        assert (
            client.get(f"/v1/{pid}/export?format={fmt}&scope=chapter&chapter_no=99").status_code
            == 404
        )
        assert client.get(f"/v1/{pid}/export?format={fmt}&scope=chapter").status_code == 422
        assert client.get(f"/v1/nonexistent_project/export?format={fmt}").status_code == 404
