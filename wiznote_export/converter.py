from __future__ import annotations

import html2text
import json
import re
from pathlib import Path
from typing import Optional

from .html_preprocess import extract_body_html, preprocess_wiz_html
from .images import CacheImageIndex, SWCacheImageIndex, localize_images
from .metadata_parse import (
    _segment_looks_valid,
    is_valid_title,
    repair_category_path,
    sanitize_category,
)
from .models import NoteRecord
from .path_safety import ensure_under_output_dir, safe_category_segments, safe_mkdir

INVALID_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f"]')
_BINARY_RUN = re.compile(r"[\x00-\x08\x0e-\x1f]{4,}")


def sanitize_filename(name: str, fallback: str = "untitled") -> str:
    name = (name or "").replace("\x00", "").strip()
    if not is_valid_title(name):
        name = ""
    if not name:
        name = fallback
    name = INVALID_FS_CHARS.sub("", name)
    name = name.strip(". ")
    if name in (".", "..", ""):
        name = fallback
    return name[:180] if name else fallback


def category_to_relative_path(category: str) -> Path:
    if not category:
        return Path("未分类")
    repaired = repair_category_path(category)
    category = sanitize_category(repaired)
    if not category:
        return Path("未分类")
    parts = safe_category_segments(category)
    safe_parts = [
        sanitize_filename(p, "folder")
        for p in parts
        if _segment_looks_valid(p) and len(p) <= 120
    ]
    if not safe_parts:
        return Path("未分类")
    return Path(*safe_parts)


def _html2text_convert(body: str, body_width: int, *, pad_tables: bool) -> str:
    converter = html2text.HTML2Text()
    converter.ignore_links = False
    converter.ignore_images = False
    converter.ignore_emphasis = False
    converter.body_width = body_width
    converter.unicode_snob = True
    converter.single_line_break = False
    converter.mark_code = True
    converter.wrap_links = False
    converter.pad_tables = pad_tables
    converter.bypass_tables = False
    return converter.handle(body or "").strip()


def html_to_markdown(html: str, body_width: int = 0) -> str:
    prepared = preprocess_wiz_html(html)
    body = extract_body_html(prepared)

    try:
        md = _html2text_convert(body, body_width, pad_tables=True)
    except (IndexError, ValueError):
        md = _html2text_convert(body, body_width, pad_tables=False)

    md = md.replace("\x00", "")
    md = _BINARY_RUN.sub("", md)
    md = _normalize_markdown(md)
    return md


def _fence_from_code(code: str) -> str:
    body = code.strip()
    lang = ""
    if re.search(
        r"(?m)^\s*(hive|use\s+\w+|desc\s+\w+|set\s+mapreduce)",
        body,
        re.IGNORECASE,
    ):
        lang = "sql"
    elif re.search(r"^\s*[\{\[]", body):
        lang = "json"
    return f"```{lang}\n{body}\n```"


def _normalize_markdown(md: str) -> str:
    md = re.sub(
        r"\[code\]\s*\n([\s\S]*?)\n\[/code\]",
        lambda m: _fence_from_code(m.group(1)),
        md,
        flags=re.IGNORECASE,
    )
    md = re.sub(
        r"```\n([\s\S]*?)\n```",
        lambda m: _fence_from_code(m.group(1)),
        md,
    )
    md = re.sub(r"\n{4,}", "\n\n\n", md)
    return md


def build_markdown(
    note: NoteRecord,
    *,
    write_frontmatter: bool = True,
    body_width: int = 0,
    note_dir: Optional[Path] = None,
    cache_index: Optional[CacheImageIndex] = None,
    electron_dir: Optional[Path] = None,
    legacy_note_dir: Optional[Path] = None,
    sw_cache_index: Optional[SWCacheImageIndex] = None,
) -> str:
    html = note.html or ""
    body = html_to_markdown(html, body_width=body_width)

    if note_dir and html:
        _, body = localize_images(
            html,
            body,
            note_dir=note_dir,
            cache_index=cache_index,
            electron_dir=electron_dir,
            legacy_note_zip=legacy_note_dir,
            sw_cache_index=sw_cache_index,
            doc_guid=note.doc_guid,
        )

    if not write_frontmatter:
        return body

    display_title = note.title if is_valid_title(note.title) else note.doc_guid[:8]
    lines = ["---"]
    lines.append(f'title: "{_yaml_escape(display_title)}"')
    lines.append(f"wiz_doc_guid: {note.doc_guid}")
    lines.append(f"wiz_kb_guid: {note.kb_guid}")
    cat = sanitize_category(note.category) if note.category else ""
    if cat:
        lines.append(f'wiz_category: "{_yaml_escape(cat)}"')
    if note.data_md5:
        lines.append(f"wiz_data_md5: {note.data_md5}")
    if note.info_md5:
        lines.append(f"wiz_info_md5: {note.info_md5}")
    if note.data_modified:
        lines.append(f"wiz_data_modified: {note.data_modified}")
    lines.append(f"wiz_source: {note.source}")
    lines.append(f"wiz_note_type: {note.note_type}")
    lines.append("---")
    lines.append("")
    lines.append(body)
    content = "\n".join(lines)
    return content.replace("\x00", "")


def _yaml_escape(value: str) -> str:
    """用 JSON 字符串规则转义，避免 YAML 特殊字符问题。"""
    return json.dumps(value, ensure_ascii=False)[1:-1]


def resolve_output_path(
    output_dir: Path,
    note: NoteRecord,
    used_names: dict,
) -> Path:
    folder = category_to_relative_path(note.category)
    fallback = note.doc_guid[:8]
    base = sanitize_filename(note.title, fallback)
    rel_dir = ensure_under_output_dir(output_dir, output_dir / folder)
    safe_mkdir(rel_dir)

    key = str(folder / base)
    count = used_names.get(key, 0)
    used_names[key] = count + 1
    filename = f"{base}.md" if count == 0 else f"{base}_{count}.md"
    return ensure_under_output_dir(output_dir, rel_dir / filename)
