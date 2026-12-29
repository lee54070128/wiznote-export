from __future__ import annotations

import html2text
import json
import re
import unicodedata
from itertools import count
from pathlib import Path
from typing import Optional

from .html_preprocess import extract_body_html, preprocess_wiz_html
from .images import CacheImageIndex, SWCacheImageIndex, localize_images
from .metadata_parse import is_valid_title, sanitize_category
from .models import NoteRecord
from .path_safety import require_plain_path, safe_mkdir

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
    category = sanitize_category(category)
    if not category:
        return Path("未分类")
    safe_parts = []
    for part in category[1:].split("/"):
        safe = INVALID_FS_CHARS.sub("", part).strip(". ")
        if not safe or len(safe.encode("utf-8")) > 255:
            break
        safe_parts.append(safe)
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


def preferred_output_path(output_dir: Path, note: NoteRecord) -> Path:
    folder = category_to_relative_path(note.category)
    fallback = sanitize_filename(note.doc_guid[:8])
    base = sanitize_filename(note.title, fallback)
    # 留出数字后缀和扩展名空间，也满足按字节计数的文件系统。
    base = base.encode("utf-8")[:230].decode("utf-8", errors="ignore")
    return output_dir / folder / f"{base}.md"


def path_identity(path: Path) -> str:
    """保守地将大小写与 Unicode 归一化等价路径视为同一输出槽位。"""
    return unicodedata.normalize("NFC", str(path)).casefold()


def resolve_output_path(
    preferred: Path,
    occupied: set[str],
    reusable: Optional[Path] = None,
) -> Path:
    folder = require_plain_path(preferred.parent)
    safe_mkdir(folder)
    if reusable is not None:
        return require_plain_path(reusable)

    for index in count():
        candidate = preferred if index == 0 else folder / f"{preferred.stem}_{index}.md"
        if path_identity(candidate) in occupied:
            continue
        try:
            candidate.lstat()
        except FileNotFoundError:
            return require_plain_path(candidate)
    raise AssertionError("无法分配 Markdown 文件名")
