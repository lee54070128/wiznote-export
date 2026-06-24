from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Type

from .constants import STATE_DB_MODE


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class ExportStateRow:
    note_key: str
    kb_guid: str
    doc_guid: str
    fingerprint: str
    export_path: str
    title: str
    category: str
    source: str
    note_type: str
    status: str
    exported_at: str
    error: str = ""


class ExportState:
    """增量导出状态（SQLite）。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._in_transaction = False
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS export_state (
                note_key TEXT PRIMARY KEY,
                kb_guid TEXT NOT NULL,
                doc_guid TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                export_path TEXT,
                title TEXT,
                category TEXT,
                source TEXT,
                note_type TEXT,
                status TEXT NOT NULL,
                exported_at TEXT,
                error TEXT DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_export_state_status
                ON export_state(status);
            """
        )
        self._conn.commit()
        self._harden_db_permissions()

    def _harden_db_permissions(self) -> None:
        try:
            os.chmod(self.db_path, STATE_DB_MODE)
        except OSError:
            pass

    def __enter__(self) -> ExportState:
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: object,
    ) -> None:
        self.close()

    def transaction(self) -> ExportState:
        """批量写入上下文；退出时统一 commit。"""
        return _ExportTransaction(self)

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        try:
            if self._in_transaction:
                self._conn.rollback()
            else:
                self._conn.commit()
        finally:
            self._conn.close()

    def list_missing_content(
        self,
    ) -> List[Tuple[str, str, str, str, str, str]]:
        """返回缺失正文的笔记记录（doc_guid, kb_guid, title, category, note_type, error）。"""
        rows = self._conn.execute(
            """
            SELECT doc_guid, kb_guid, title, category, note_type, error
            FROM export_state
            WHERE status = ?
            ORDER BY category, title
            """,
            ("missing_content",),
        ).fetchall()
        return [tuple(r) for r in rows]

    def get(self, note_key: str) -> Optional[ExportStateRow]:
        row = self._conn.execute(
            "SELECT * FROM export_state WHERE note_key = ?", (note_key,)
        ).fetchone()
        if not row:
            return None
        return ExportStateRow(**dict(row))

    def all_by_key(self) -> Dict[str, ExportStateRow]:
        rows = self._conn.execute("SELECT * FROM export_state").fetchall()
        return {r["note_key"]: ExportStateRow(**dict(r)) for r in rows}

    def upsert(
        self,
        note_key: str,
        kb_guid: str,
        doc_guid: str,
        fingerprint: str,
        export_path: str,
        title: str,
        category: str,
        source: str,
        note_type: str,
        status: str,
        error: str = "",
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO export_state (
                note_key, kb_guid, doc_guid, fingerprint, export_path,
                title, category, source, note_type, status, exported_at, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(note_key) DO UPDATE SET
                fingerprint = excluded.fingerprint,
                export_path = excluded.export_path,
                title = excluded.title,
                category = excluded.category,
                source = excluded.source,
                note_type = excluded.note_type,
                status = excluded.status,
                exported_at = excluded.exported_at,
                error = excluded.error
            """,
            (
                note_key,
                kb_guid,
                doc_guid,
                fingerprint,
                export_path,
                title,
                category,
                source,
                note_type,
                status,
                _utc_now(),
                error,
            ),
        )

    def summary(self) -> Dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS c FROM export_state GROUP BY status"
        ).fetchall()
        return {r["status"]: r["c"] for r in rows}

    def all_exported_paths(self) -> list:
        """返回所有 status='exported' 记录的 export_path 列表。"""
        rows = self._conn.execute(
            "SELECT export_path FROM export_state WHERE status='exported' AND export_path != ''"
        ).fetchall()
        return [r["export_path"] for r in rows]


class _ExportTransaction:
    def __init__(self, state: ExportState) -> None:
        self._state = state

    def __enter__(self) -> ExportState:
        self._state._conn.execute("BEGIN")
        self._state._in_transaction = True
        return self._state

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: object,
    ) -> None:
        try:
            if exc_type is None:
                self._state.commit()
            else:
                self._state._conn.rollback()
        finally:
            self._state._in_transaction = False
