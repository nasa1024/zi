"""作品、单章与世界观只读导出端点（Markdown / TXT / DOCX / EPUB）。

GET /v1/{project_id}/export
  query params:
    - format: md | txt | docx | epub (default: md)
    - scope: book | chapter | bible (default: book)
    - chapter_no: int >= 1 (scope=chapter 时必填)
    - include_bible: bool (default: False; scope=book 时可附加 Story Bible)

只读端点：绝不修改 draft_index、facts 或 fact_candidates。
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from ...db.connection import project_content_language
from ...db.l0 import resolve_draft_path
from ...memory.bible_render import render_bible
from ..deps import ProjectRegistry, get_registry
from .export_docx import build_docx
from .export_epub import build_epub

router = APIRouter(tags=["export"])

_CONTROL_OR_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*;]+')
_WHITESPACE_RUN = re.compile(r"\s+")
_ASCII_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_CHAPTER_PREFIX_RE = re.compile(
    r"^\s*(?:第\s*[0-9零一二三四五六七八九十百千两]+\s*[章回节卷]|chapter\s+\w+)",
    re.IGNORECASE,
)
_VOLUME_PREFIX_RE = re.compile(
    r"^\s*(?:第\s*[0-9零一二三四五六七八九十百千两]+\s*[卷部册]|(?:volume|vol\.?|book|part)\s+\w+)",
    re.IGNORECASE,
)

_MEDIA_TYPES: dict[str, str] = {
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "epub": "application/epub+zip",
}


def sanitize_filename_stem(raw: str, fallback: str = "manuscript") -> str:
    """清理项目标题为安全的文件名主干，防止路径穿越与响应头注入。"""
    cleaned = _CONTROL_OR_UNSAFE.sub(" ", raw or "")
    cleaned = cleaned.replace("..", " ")
    cleaned = _WHITESPACE_RUN.sub(" ", cleaned).strip(" ._-\t")
    if not cleaned:
        return fallback
    return cleaned[:80].rstrip(" ._-") or fallback


def build_content_disposition(
    project_name: str,
    project_id: str,
    *,
    scope: str,
    fmt: str,
    chapter_no: int | None = None,
) -> str:
    """构造同时包含 ASCII 回退与 RFC 5987 UTF-8 文件名的 Content-Disposition 头。"""
    suffix = ""
    if scope == "chapter" and chapter_no is not None:
        suffix = f"-ch{chapter_no}"
    elif scope == "bible":
        suffix = "-world-bible"

    utf8_stem = sanitize_filename_stem(project_name, fallback=project_id or "manuscript")
    utf8_filename = f"{utf8_stem}{suffix}.{fmt}"

    ascii_stem = _ASCII_SAFE.sub("_", utf8_stem).strip("._-")
    if not ascii_stem:
        ascii_stem = _ASCII_SAFE.sub("_", project_id or "manuscript").strip("._-") or "manuscript"
    ascii_filename = f"{ascii_stem[:60]}{suffix}.{fmt}"

    encoded_utf8 = quote(utf8_filename, safe="")
    return f"attachment; filename=\"{ascii_filename}\"; filename*=UTF-8''{encoded_utf8}"


def _markdown_bible_to_txt(bible_md: str) -> str:
    """将 render_bible 产出的确定性 Markdown 转为干净可读的纯文本。"""
    out_lines: list[str] = []
    for raw_line in bible_md.splitlines():
        line = raw_line.rstrip()
        if line.startswith("# "):
            out_lines.append(line[2:].strip())
        elif line.startswith("## "):
            out_lines.append(f"[{line[3:].strip()}]")
        elif line.startswith("### "):
            out_lines.append(f"  {line[4:].strip()}:")
        elif line.startswith("> "):
            out_lines.append(line[2:].replace("`", "").strip())
        elif line.startswith("- "):
            item = line[2:].strip()
            item = re.sub(r"\*\*(.+?)\*\*", r"\1", item)
            item = re.sub(r"\*(.+?)\*", r"\1", item)
            out_lines.append(f"  - {item}")
        else:
            out_lines.append(line)
    return "\n".join(out_lines).strip() + "\n"


def _is_english_language(language: str) -> bool:
    return (language or "").strip().lower().startswith("en")


def _chapter_heading(chapter_no: int, title: str | None, language: str = "zh-CN") -> str:
    clean_title = (title or "").strip()
    if _is_english_language(language):
        if not clean_title:
            return f"Chapter {chapter_no}"
        if _CHAPTER_PREFIX_RE.match(clean_title):
            return clean_title
        return f"Chapter {chapter_no}: {clean_title}"
    if not clean_title:
        return f"第 {chapter_no} 章"
    if _CHAPTER_PREFIX_RE.match(clean_title):
        return clean_title
    return f"第 {chapter_no} 章 {clean_title}"


def _volume_heading(volume_no: int, title: str | None, language: str = "zh-CN") -> str:
    clean_title = (title or "").strip()
    if _is_english_language(language):
        if not clean_title:
            return f"Volume {volume_no}"
        if _VOLUME_PREFIX_RE.match(clean_title):
            return clean_title
        return f"Volume {volume_no}: {clean_title}"
    if not clean_title:
        return f"第 {volume_no} 卷"
    if _VOLUME_PREFIX_RE.match(clean_title):
        return clean_title
    return f"第 {volume_no} 卷 {clean_title}"


def _load_volumes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """只读加载分卷定义（按卷号升序）。"""
    try:
        rows = conn.execute(
            "SELECT volume_no, title, synopsis, start_chapter, end_chapter"
            " FROM volumes"
            " ORDER BY volume_no ASC"
        ).fetchall()
    except sqlite3.Error:
        return []
    return [
        {
            "volume_no": int(row["volume_no"]),
            "title": row["title"],
            "synopsis": row["synopsis"],
            "start_chapter": int(row["start_chapter"])
            if row["start_chapter"] is not None
            else None,
            "end_chapter": int(row["end_chapter"]) if row["end_chapter"] is not None else None,
        }
        for row in rows
    ]


def _group_chapters_by_volume(
    chapters: list[dict[str, Any]],
    volumes: list[dict[str, Any]],
    language: str,
) -> list[dict[str, Any]]:
    """按分卷章节范围对已排序章节分组；无分卷或无匹配时回退为平铺章节。"""
    enriched = [
        {
            **ch,
            "heading": _chapter_heading(int(ch["chapter"]), ch.get("title"), language=language),
        }
        for ch in chapters
    ]
    if not enriched:
        return []

    ranged_volumes = [v for v in volumes if v.get("start_chapter") is not None]
    if not ranged_volumes:
        return [{"volume": None, "chapters": enriched}]

    # Resolve open-ended volumes so they stop before the next volume's start_chapter.
    resolved_ranges: list[tuple[dict[str, Any], int, int | None]] = []
    for idx, vol in enumerate(ranged_volumes):
        start_ch = int(vol["start_chapter"])
        end_ch: int | None = vol["end_chapter"]
        if end_ch is None and idx + 1 < len(ranged_volumes):
            next_start = int(ranged_volumes[idx + 1]["start_chapter"])
            if next_start > start_ch:
                end_ch = next_start - 1
        vol_info = {
            **vol,
            "heading": _volume_heading(int(vol["volume_no"]), vol.get("title"), language=language),
        }
        resolved_ranges.append((vol_info, start_ch, end_ch))

    groups: list[dict[str, Any]] = []
    current_vol_no: int | None = None
    current_group: dict[str, Any] | None = None

    for ch in enriched:
        cno = int(ch["chapter"])
        matched_vol: dict[str, Any] | None = None
        for vol_info, start_ch, end_ch in resolved_ranges:
            if cno >= start_ch and (end_ch is None or cno <= end_ch):
                matched_vol = vol_info
                break

        matched_vol_no = int(matched_vol["volume_no"]) if matched_vol is not None else None
        if current_group is None or matched_vol_no != current_vol_no:
            current_group = {"volume": matched_vol, "chapters": [ch]}
            groups.append(current_group)
            current_vol_no = matched_vol_no
        else:
            current_group["chapters"].append(ch)

    return groups


def _load_latest_chapters(
    conn,
    *,
    db_path: str,
    chapter_no: int | None = None,
) -> list[dict]:
    """只读加载每章最新修订版本的正文与标题（按章号升序）。"""
    if chapter_no is not None:
        rows = conn.execute(
            "SELECT d.chapter, d.id, d.file_path, cc.title"
            " FROM draft_index d"
            " LEFT JOIN chapter_cards cc ON cc.chapter = d.chapter"
            " WHERE d.chapter = ?"
            " ORDER BY d.revision_round DESC LIMIT 1",
            (chapter_no,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT d.chapter, d.id, d.file_path, cc.title"
            " FROM draft_index d"
            " INNER JOIN ("
            "   SELECT chapter, MAX(revision_round) AS max_rev"
            "   FROM draft_index"
            "   GROUP BY chapter"
            " ) latest ON d.chapter = latest.chapter AND d.revision_round = latest.max_rev"
            " LEFT JOIN chapter_cards cc ON cc.chapter = d.chapter"
            " ORDER BY d.chapter ASC"
        ).fetchall()

    chapters: list[dict] = []
    for row in rows:
        if not row["file_path"]:
            continue
        try:
            draft_path = resolve_draft_path(conn, row["file_path"], db_path=db_path)
            text = draft_path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        chapters.append(
            {
                "chapter": int(row["chapter"]),
                "title": row["title"],
                "text": text.strip(),
            }
        )
    return chapters


@router.get("/{project_id}/export")
def export_project(
    project_id: str,
    format: Literal["md", "txt", "docx", "epub"] = Query(default="md"),
    scope: Literal["book", "chapter", "bible"] = Query(default="book"),
    chapter_no: int | None = Query(default=None, ge=1),
    include_bible: bool = Query(default=False),
    registry: ProjectRegistry = Depends(get_registry),
):
    """导出全书、单章或 Story Bible 为 Markdown、纯文本、DOCX 或 EPUB 附件。"""
    meta = registry.get(project_id)
    if meta is None:
        raise HTTPException(404, f"项目不存在: {project_id}")

    if scope == "chapter" and chapter_no is None:
        raise HTTPException(422, "scope=chapter 时必须提供 chapter_no")

    payload: bytes
    conn = registry.open_conn(project_id)
    try:
        if format in ("md", "txt"):
            if scope == "bible":
                bible_md, _ = render_bible(conn, fmt="markdown")
                content = bible_md if format == "md" else _markdown_bible_to_txt(bible_md)
            elif scope == "chapter":
                chapters = _load_latest_chapters(conn, db_path=meta.db_path, chapter_no=chapter_no)
                if not chapters:
                    raise HTTPException(404, f"第 {chapter_no} 章不存在")
                ch = chapters[0]
                heading = _chapter_heading(ch["chapter"], ch["title"])
                if format == "md":
                    content = f"# {heading}\n\n{ch['text']}\n"
                else:
                    content = f"{heading}\n\n{ch['text']}\n"
            else:
                chapters = _load_latest_chapters(conn, db_path=meta.db_path)
                parts: list[str] = []
                if format == "md":
                    parts.append(f"# {meta.name}\n")
                    for ch in chapters:
                        heading = _chapter_heading(ch["chapter"], ch["title"])
                        parts.append(f"\n## {heading}\n\n{ch['text']}\n")
                    if include_bible:
                        bible_md, _ = render_bible(conn, fmt="markdown")
                        parts.append(f"\n---\n\n{bible_md.rstrip()}\n")
                else:
                    parts.append(f"{meta.name}\n")
                    for ch in chapters:
                        heading = _chapter_heading(ch["chapter"], ch["title"])
                        parts.append(f"\n{heading}\n\n{ch['text']}\n")
                    if include_bible:
                        bible_md, _ = render_bible(conn, fmt="markdown")
                        bible_txt = _markdown_bible_to_txt(bible_md)
                        parts.append(f"\n====================\n\n{bible_txt}")
                content = "".join(parts)
            payload = content.encode("utf-8")
        else:
            language = project_content_language(conn)
            bible_md_opt: str | None = None
            groups: list[dict[str, Any]] = []

            if scope == "bible":
                bible_md_opt, _ = render_bible(conn, fmt="markdown")
            elif scope == "chapter":
                chapters = _load_latest_chapters(conn, db_path=meta.db_path, chapter_no=chapter_no)
                if not chapters:
                    raise HTTPException(404, f"第 {chapter_no} 章不存在")
                ch = chapters[0]
                groups = [
                    {
                        "volume": None,
                        "chapters": [
                            {
                                **ch,
                                "heading": _chapter_heading(
                                    int(ch["chapter"]), ch.get("title"), language=language
                                ),
                            }
                        ],
                    }
                ]
            else:
                chapters = _load_latest_chapters(conn, db_path=meta.db_path)
                volumes = _load_volumes(conn)
                groups = _group_chapters_by_volume(chapters, volumes, language)
                if include_bible:
                    bible_md_opt, _ = render_bible(conn, fmt="markdown")

            if format == "docx":
                payload = build_docx(
                    project_name=meta.name,
                    scope=scope,
                    language=language,
                    groups=groups,
                    bible_md=bible_md_opt,
                )
            else:
                payload = build_epub(
                    project_id=project_id,
                    project_name=meta.name,
                    scope=scope,
                    language=language,
                    groups=groups,
                    bible_md=bible_md_opt,
                    chapter_no=chapter_no,
                )
    finally:
        conn.close()

    media_type = _MEDIA_TYPES[format]
    disposition = build_content_disposition(
        meta.name,
        project_id,
        scope=scope,
        fmt=format,
        chapter_no=chapter_no,
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
    )
