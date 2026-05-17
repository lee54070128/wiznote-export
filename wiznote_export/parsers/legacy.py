from __future__ import annotations

import re
import sqlite3
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

from ..metadata_parse import sanitize_category, sanitize_title
from ..models import NoteRecord

HTML_TITLE_RE = re.compile(r"<title[^>]*>([^<]+)</title>", re.IGNORECASE)


def _find_account_dirs(legacy_root: Path) -> List[Path]:
    if not legacy_root.exists():
        return []
    dirs = []
    for p in legacy_root.iterdir():
        if p.is_dir() and (p / "data" / "index.db").exists():
            dirs.append(p)
    return dirs


def _read_note_zip(notes_dir: Path, guid: str) -> str:
    note_path = notes_dir / guid
    if not note_path.exists():
        return ""
    try:
        with zipfile.ZipFile(note_path, "r") as zf:
            if "index.html" in zf.namelist():
                return zf.read("index.html").decode("utf-8", errors="replace")
    except zipfile.BadZipFile:
        pass
    # 部分笔记可能未压缩
    try:
        return note_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _legacy_document_sql(conn: sqlite3.Connection) -> str:
    cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(WIZ_DOCUMENT)").fetchall()
    }
    base = """
        SELECT DOCUMENT_GUID, DOCUMENT_TITLE, DOCUMENT_LOCATION,
               DT_MODIFIED, DT_DATA_MODIFIED, DOCUMENT_DATA_MD5,
               DOCUMENT_INFO_MD5
        FROM WIZ_DOCUMENT
    """
    if "DOCUMENT_DELETED" in cols:
        return base + " WHERE COALESCE(DOCUMENT_DELETED, 0) = 0"
    return base


def load_legacy_notes(legacy_root: Path) -> Dict[Tuple[str, str], NoteRecord]:
    """从旧版 ~/.wiznote 目录加载笔记。"""
    records: Dict[Tuple[str, str], NoteRecord] = {}
    for account_dir in _find_account_dirs(legacy_root):
        data_dir = account_dir / "data"
        db_path = data_dir / "index.db"
        notes_dir = data_dir / "notes"
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(_legacy_document_sql(conn)).fetchall()
        finally:
            conn.close()

        kb_guid = account_dir.name
        for row in rows:
            doc = row["DOCUMENT_GUID"]
            html = _read_note_zip(notes_dir, doc)
            title = row["DOCUMENT_TITLE"] or ""
            if not title and html:
                tm = HTML_TITLE_RE.search(html)
                if tm:
                    title = tm.group(1).strip()
            records[(kb_guid, doc)] = NoteRecord(
                kb_guid=kb_guid,
                doc_guid=doc,
                title=sanitize_title(title),
                category=sanitize_category(row["DOCUMENT_LOCATION"] or ""),
                html=html,
                data_md5=row["DOCUMENT_DATA_MD5"] or "",
                info_md5=row["DOCUMENT_INFO_MD5"] or "",
                data_modified=str(row["DT_DATA_MODIFIED"] or ""),
                info_modified=str(row["DT_MODIFIED"] or ""),
                source="legacy",
                note_type="html",
            )
    return records
