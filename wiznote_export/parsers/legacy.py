from __future__ import annotations

import re
import sqlite3
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

from ..metadata_parse import sanitize_category, sanitize_title
from ..models import NoteRecord

from ..path_safety import read_bounded, require_plain_path

HTML_TITLE_RE = re.compile(r"<title[^>]*>([^<]+)</title>", re.IGNORECASE)
LEGACY_BODY_LIMIT = 32 * 1024 * 1024
_GUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


def _find_account_dirs(legacy_root: Path) -> List[Path]:
    if not legacy_root.exists():
        return []
    dirs = []
    for p in legacy_root.iterdir():
        if p.is_dir() and (p / "data" / "index.db").exists():
            dirs.append(p)
    return dirs


def _read_note_zip(notes_dir: Path, guid: str) -> str:
    if not isinstance(guid, str) or not _GUID_RE.fullmatch(guid):
        return ""
    try:
        note_path = require_plain_path(notes_dir / guid)
        if not note_path.is_file() or note_path.stat().st_size > LEGACY_BODY_LIMIT:
            return ""
        if zipfile.is_zipfile(note_path):
            with zipfile.ZipFile(note_path) as archive, archive.open("index.html") as stream:
                data = stream.read(LEGACY_BODY_LIMIT + 1)
        else:
            data = read_bounded(note_path, LEGACY_BODY_LIMIT)
        if len(data) <= LEGACY_BODY_LIMIT:
            if data.startswith((b"\xff\xfe", b"\xfe\xff")):
                return data.decode("utf-16")
            return data.decode("utf-8-sig")
    except (OSError, ValueError, RuntimeError, KeyError, zipfile.BadZipFile):
        pass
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
    for account_dir in _find_account_dirs(legacy_root.expanduser().resolve()):
        data_dir = account_dir / "data"
        try:
            db_path = require_plain_path(data_dir / "index.db")
            notes_dir = require_plain_path(data_dir / "notes")
        except ValueError:
            continue
        conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(_legacy_document_sql(conn)).fetchall()
        finally:
            conn.close()

        kb_guid = account_dir.name
        for row in rows:
            doc = row["DOCUMENT_GUID"]
            if not isinstance(doc, str) or not _GUID_RE.fullmatch(doc):
                continue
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
