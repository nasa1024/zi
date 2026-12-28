"""In-memory DOCX manuscript builder powered by python-docx.

Produces valid OpenXML (.docx) bytes in memory via ``io.BytesIO`` without
writing temporary files to disk. Supports ``book``, ``chapter``, and ``bible``
scopes, volume grouping, Story Bible appendices, and language-aware typography.
"""

from __future__ import annotations

import io
import re
from typing import Any, Literal

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

_UNSAFE_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")
_BULLET_FACT_RE = re.compile(r"^\*\*(.+?)\*\*:\s*(.*?)(?:\s+\*\((.+?)\)\*)?$")


def sanitize_xml_text(text: str | None) -> str:
    """Strip XML 1.0 illegal control characters and normalize line endings."""
    if not text:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return _UNSAFE_XML_CHARS.sub("", normalized)


def _is_english(language: str) -> bool:
    return (language or "").strip().lower().startswith("en")


def _configure_styles(doc: Any, language: str) -> None:
    """Configure base typography for CJK (zh-CN) or English (en-US/en-GB)."""
    normal = doc.styles["Normal"]
    if _is_english(language):
        normal.font.name = "Georgia"
        normal.font.size = Pt(11)
        normal.paragraph_format.line_spacing = 1.4
        normal.paragraph_format.space_after = Pt(6)
    else:
        normal.font.name = "Songti SC"
        normal.font.size = Pt(11)
        normal.paragraph_format.line_spacing = 1.5
        normal.paragraph_format.space_after = Pt(6)
        rpr = normal.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = rpr.makeelement(qn("w:rFonts"))
            rpr.append(rfonts)
        rfonts.set(qn("w:eastAsia"), "Songti SC")
        rfonts.set(qn("w:ascii"), "Georgia")
        rfonts.set(qn("w:hAnsi"), "Georgia")


def _add_body_paragraphs(doc: Any, text: str, *, language: str) -> None:
    clean = sanitize_xml_text(text)
    indent = Inches(0.3) if _is_english(language) else Pt(22)
    for raw_line in clean.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        para = doc.add_paragraph(line)
        para.paragraph_format.first_line_indent = indent


def _add_bible_section(doc: Any, bible_md: str, *, language: str) -> None:
    clean_md = sanitize_xml_text(bible_md)
    for raw_line in clean_md.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# "):
            doc.add_heading(line[2:].strip(), level=1)
        elif line.startswith("## "):
            doc.add_heading(line[3:].strip(), level=2)
        elif line.startswith("### "):
            doc.add_heading(line[4:].strip(), level=3)
        elif line.startswith("> "):
            note = line[2:].replace("`", "").strip()
            para = doc.add_paragraph()
            para.paragraph_format.space_after = Pt(8)
            run = para.add_run(note)
            run.italic = True
        elif line.startswith("- "):
            item = line[2:].strip()
            para = doc.add_paragraph(style="List Bullet")
            para.paragraph_format.space_after = Pt(3)
            match = _BULLET_FACT_RE.match(item)
            if match:
                predicate, obj, ref = match.groups()
                pred_run = para.add_run(predicate)
                pred_run.bold = True
                para.add_run(f": {obj}")
                if ref:
                    ref_run = para.add_run(f" ({ref})")
                    ref_run.italic = True
            else:
                plain = re.sub(r"\*\*(.+?)\*\*", r"\1", item)
                plain = re.sub(r"\*(.+?)\*", r"\1", plain)
                para.add_run(plain)
        else:
            para = doc.add_paragraph(line)
            if not _is_english(language):
                para.paragraph_format.line_spacing = 1.5


def build_docx(
    *,
    project_name: str,
    scope: Literal["book", "chapter", "bible"],
    language: str,
    groups: list[dict[str, Any]],
    bible_md: str | None = None,
) -> bytes:
    """Build a DOCX document in memory and return its raw bytes."""
    doc = Document()
    _configure_styles(doc, language)

    safe_project_name = sanitize_xml_text(project_name).strip() or "Manuscript"
    doc.core_properties.title = safe_project_name
    doc.core_properties.language = sanitize_xml_text(language).strip() or "zh-CN"

    if scope == "bible":
        if bible_md:
            _add_bible_section(doc, bible_md, language=language)
        else:
            doc.add_heading("Story Bible", level=1)
    elif scope == "chapter":
        if groups and groups[0].get("chapters"):
            ch = groups[0]["chapters"][0]
            heading = sanitize_xml_text(ch.get("heading") or "")
            doc.add_heading(heading, level=1)
            _add_body_paragraphs(doc, ch.get("text") or "", language=language)
    else:
        doc.add_heading(safe_project_name, level=0)
        has_volumes = any(g.get("volume") is not None for g in groups)
        first_section = True

        for group in groups:
            volume = group.get("volume")
            chapters = group.get("chapters") or []
            if volume is not None:
                if not first_section:
                    doc.add_page_break()
                vol_heading = sanitize_xml_text(volume.get("heading") or "")
                doc.add_heading(vol_heading, level=1)
                synopsis = sanitize_xml_text(volume.get("synopsis") or "").strip()
                if synopsis:
                    syn_para = doc.add_paragraph()
                    syn_para.paragraph_format.space_after = Pt(10)
                    syn_run = syn_para.add_run(synopsis)
                    syn_run.italic = True
                first_section = False

            for idx, ch in enumerate(chapters):
                if not first_section and (volume is None or idx > 0):
                    doc.add_page_break()
                ch_heading = sanitize_xml_text(ch.get("heading") or "")
                doc.add_heading(ch_heading, level=2 if has_volumes and volume is not None else 1)
                _add_body_paragraphs(doc, ch.get("text") or "", language=language)
                first_section = False

        if bible_md:
            if not first_section:
                doc.add_page_break()
            _add_bible_section(doc, bible_md, language=language)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
