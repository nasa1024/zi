"""In-memory EPUB manuscript builder powered by ebooklib.

Produces valid EPUB 3 archives in memory via ``io.BytesIO`` without writing
temporary files to disk. Supports ``book``, ``chapter``, and ``bible`` scopes,
nested volume/chapter navigation, Story Bible back matter, and language-aware
metadata and typography.
"""

from __future__ import annotations

import html
import io
import re
from typing import Any, Literal

from ebooklib import epub

_UNSAFE_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")
_BULLET_FACT_RE = re.compile(r"^\*\*(.+?)\*\*:\s*(.*?)(?:\s+\*\((.+?)\)\*)?$")


def sanitize_xml_text(text: str | None) -> str:
    """Strip XML 1.0 illegal control characters and normalize line endings."""
    if not text:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return _UNSAFE_XML_CHARS.sub("", normalized)


def _escape(text: str | None) -> str:
    return html.escape(sanitize_xml_text(text), quote=False)


def _is_english(language: str) -> bool:
    return (language or "").strip().lower().startswith("en")


def _build_stylesheet(language: str) -> str:
    if _is_english(language):
        return (
            "body {\n"
            '  font-family: Georgia, "Times New Roman", serif;\n'
            "  line-height: 1.6;\n"
            "  margin: 1.2em;\n"
            "}\n"
            "h1, h2, h3 {\n"
            "  font-weight: 700;\n"
            "  line-height: 1.3;\n"
            "  text-indent: 0;\n"
            "  margin: 1.2em 0 0.6em 0;\n"
            "}\n"
            "p {\n"
            "  text-indent: 1.5em;\n"
            "  margin: 0 0 0.6em 0;\n"
            "}\n"
            "p.subtitle, p.synopsis, p.bible-note {\n"
            "  text-indent: 0;\n"
            "  font-style: italic;\n"
            "  margin-bottom: 1em;\n"
            "}\n"
            "ul { margin: 0.4em 0 0.8em 1.2em; }\n"
            "li { margin-bottom: 0.35em; text-indent: 0; }\n"
        )
    return (
        "body {\n"
        '  font-family: "Songti SC", "Noto Serif CJK SC", "SimSun", serif;\n'
        "  line-height: 1.8;\n"
        "  margin: 1.2em;\n"
        "}\n"
        "h1, h2, h3 {\n"
        "  font-weight: 700;\n"
        "  line-height: 1.4;\n"
        "  text-indent: 0;\n"
        "  margin: 1.2em 0 0.6em 0;\n"
        "}\n"
        "p {\n"
        "  text-indent: 2em;\n"
        "  margin: 0 0 0.7em 0;\n"
        "}\n"
        "p.subtitle, p.synopsis, p.bible-note {\n"
        "  text-indent: 0;\n"
        "  font-style: italic;\n"
        "  margin-bottom: 1em;\n"
        "}\n"
        "ul { margin: 0.4em 0 0.8em 1.2em; }\n"
        "li { margin-bottom: 0.35em; text-indent: 0; }\n"
    )


def _render_paragraphs_html(text: str) -> str:
    clean = sanitize_xml_text(text)
    parts: list[str] = []
    for raw_line in clean.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        parts.append(f"<p>{html.escape(line, quote=False)}</p>")
    return "\n".join(parts)


def _render_bible_html(bible_md: str) -> str:
    clean_md = sanitize_xml_text(bible_md)
    parts: list[str] = []
    in_list = False

    def _close_list() -> None:
        nonlocal in_list
        if in_list:
            parts.append("</ul>")
            in_list = False

    for raw_line in clean_md.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# "):
            _close_list()
            parts.append(f"<h1>{html.escape(line[2:].strip(), quote=False)}</h1>")
        elif line.startswith("## "):
            _close_list()
            parts.append(f"<h2>{html.escape(line[3:].strip(), quote=False)}</h2>")
        elif line.startswith("### "):
            _close_list()
            parts.append(f"<h3>{html.escape(line[4:].strip(), quote=False)}</h3>")
        elif line.startswith("> "):
            _close_list()
            note = line[2:].replace("`", "").strip()
            parts.append(f'<p class="bible-note">{html.escape(note, quote=False)}</p>')
        elif line.startswith("- "):
            if not in_list:
                parts.append("<ul>")
                in_list = True
            item = line[2:].strip()
            match = _BULLET_FACT_RE.match(item)
            if match:
                predicate, obj, ref = match.groups()
                pred_html = f"<strong>{html.escape(predicate, quote=False)}</strong>"
                obj_html = html.escape(obj, quote=False)
                ref_html = f" <em>({html.escape(ref, quote=False)})</em>" if ref else ""
                parts.append(f"<li>{pred_html}: {obj_html}{ref_html}</li>")
            else:
                plain = re.sub(r"\*\*(.+?)\*\*", r"\1", item)
                plain = re.sub(r"\*(.+?)\*", r"\1", plain)
                parts.append(f"<li>{html.escape(plain, quote=False)}</li>")
        else:
            _close_list()
            parts.append(f"<p>{html.escape(line, quote=False)}</p>")

    _close_list()
    if not parts:
        parts.append("<h1>Story Bible</h1>")
    return "\n".join(parts)


def _make_html_item(
    *,
    title: str,
    file_name: str,
    language: str,
    body_html: str,
    css_item: epub.EpubItem,
) -> epub.EpubHtml:
    safe_title = sanitize_xml_text(title).strip() or "Section"
    item = epub.EpubHtml(title=safe_title, file_name=file_name, lang=language)
    item.content = f"<div>\n{body_html}\n</div>"
    item.add_item(css_item)
    return item


def build_epub(
    *,
    project_id: str,
    project_name: str,
    scope: Literal["book", "chapter", "bible"],
    language: str,
    groups: list[dict[str, Any]],
    bible_md: str | None = None,
    chapter_no: int | None = None,
) -> bytes:
    """Build an EPUB archive in memory and return its raw bytes."""
    clean_lang = sanitize_xml_text(language).strip() or "zh-CN"
    safe_project_name = sanitize_xml_text(project_name).strip() or "Manuscript"

    book = epub.EpubBook()
    ident_suffix = f"-ch{chapter_no}" if scope == "chapter" and chapter_no is not None else ""
    book.set_identifier(f"zi-{sanitize_xml_text(project_id)}-{scope}{ident_suffix}")
    book.set_language(clean_lang)
    book.add_author("zi")

    css_item = epub.EpubItem(
        uid="style_main",
        file_name="style/main.css",
        media_type="text/css",
        content=_build_stylesheet(clean_lang).encode("utf-8"),
    )
    book.add_item(css_item)

    spine: list[Any] = ["nav"]
    toc: list[Any] = []

    if scope == "bible":
        bible_title = f"{safe_project_name} - Story Bible"
        book.set_title(bible_title)
        bible_item = _make_html_item(
            title="Story Bible",
            file_name="bible.xhtml",
            language=clean_lang,
            body_html=_render_bible_html(bible_md or ""),
            css_item=css_item,
        )
        book.add_item(bible_item)
        spine.append(bible_item)
        toc.append(bible_item)
    elif scope == "chapter":
        ch = groups[0]["chapters"][0] if groups and groups[0].get("chapters") else {}
        ch_heading = sanitize_xml_text(ch.get("heading") or f"Chapter {chapter_no or 1}")
        book.set_title(f"{safe_project_name} - {ch_heading}")
        body_html = (
            f"<h1>{_escape(ch_heading)}</h1>\n{_render_paragraphs_html(ch.get('text') or '')}"
        )
        ch_item = _make_html_item(
            title=ch_heading,
            file_name=f"ch_{ch.get('chapter', chapter_no or 1)}.xhtml",
            language=clean_lang,
            body_html=body_html,
            css_item=css_item,
        )
        book.add_item(ch_item)
        spine.append(ch_item)
        toc.append(ch_item)
    else:
        book.set_title(safe_project_name)
        title_item = _make_html_item(
            title=safe_project_name,
            file_name="title.xhtml",
            language=clean_lang,
            body_html=f"<h1>{_escape(safe_project_name)}</h1>",
            css_item=css_item,
        )
        book.add_item(title_item)
        spine.append(title_item)

        for group in groups:
            volume = group.get("volume")
            chapters = group.get("chapters") or []
            ch_items: list[epub.EpubHtml] = []

            for ch in chapters:
                cno = int(ch["chapter"])
                ch_heading = sanitize_xml_text(ch.get("heading") or f"Chapter {cno}")
                body_html = (
                    f"<h1>{_escape(ch_heading)}</h1>\n"
                    f"{_render_paragraphs_html(ch.get('text') or '')}"
                )
                ch_item = _make_html_item(
                    title=ch_heading,
                    file_name=f"ch_{cno}.xhtml",
                    language=clean_lang,
                    body_html=body_html,
                    css_item=css_item,
                )
                book.add_item(ch_item)
                ch_items.append(ch_item)

            if volume is not None:
                vno = int(volume["volume_no"])
                vol_heading = sanitize_xml_text(volume.get("heading") or f"Volume {vno}")
                synopsis = sanitize_xml_text(volume.get("synopsis") or "").strip()
                vol_body = f"<h1>{_escape(vol_heading)}</h1>"
                if synopsis:
                    vol_body += f'\n<p class="synopsis">{_escape(synopsis)}</p>'
                vol_item = _make_html_item(
                    title=vol_heading,
                    file_name=f"vol_{vno}.xhtml",
                    language=clean_lang,
                    body_html=vol_body,
                    css_item=css_item,
                )
                book.add_item(vol_item)
                spine.append(vol_item)
                spine.extend(ch_items)
                toc.append((epub.Section(vol_heading, href=vol_item.file_name), ch_items))
            else:
                spine.extend(ch_items)
                toc.extend(ch_items)

        if bible_md:
            bible_item = _make_html_item(
                title="Story Bible",
                file_name="bible.xhtml",
                language=clean_lang,
                body_html=_render_bible_html(bible_md),
                css_item=css_item,
            )
            book.add_item(bible_item)
            spine.append(bible_item)
            toc.append(bible_item)

        if not toc:
            toc.append(title_item)

    book.toc = toc
    book.add_item(epub.EpubNcx())
    nav_item = epub.EpubNav()
    nav_item.add_item(css_item)
    book.add_item(nav_item)
    book.spine = spine

    buf = io.BytesIO()
    epub.write_epub(buf, book)
    return buf.getvalue()
