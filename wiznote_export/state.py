from __future__ import annotations

import os
import sqlite3
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Type

from .constants import STATE_DB_MODE
from .path_safety import require_plain_path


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
    export_base: str = ""
    output_digest: str = ""


def _check_sqlite_paths(db_path: Path) -> None:
    # SQLite 还可能打开同名的日志和共享内存文件。
    for suffix in ("", "-journal", "-wal", "-shm"):
        path = require_plain_path(db_path.with_name(db_path.name + suffix))
        try:
            existing = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(existing.st_mode) or existing.st_nlink != 1:
            raise ValueError(f"拒绝非独占普通状态文件: {path}")


class ExportState:
    """增量导出状态（SQLite）。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.absolute()
        _check_sqlite_paths(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._in_transaction = False
        try:
            self._init_schema()
        except BaseException:
            self._conn.close()
            raise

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
                error TEXT DEFAULT '',
                export_base TEXT NOT NULL DEFAULT '',
                output_digest TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_export_state_status
                ON export_state(status);
            """
        )
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(export_state)")}
        if "export_base" not in columns:
            self._conn.execute("ALTER TABLE export_state ADD COLUMN export_base TEXT NOT NULL DEFAULT ''")
        if "output_digest" not in columns:
            self._conn.execute("ALTER TABLE export_state ADD COLUMN output_digest TEXT NOT NULL DEFAULT ''")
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
        *,
        export_base: str = "",
        output_digest: str = "",
    ) -> None:
        # 状态和错误记录当前尝试；路径、内容摘要和导出时间保留最后一次成功。
        self._conn.execute(
            """
            INSERT INTO export_state (
                note_key, kb_guid, doc_guid, fingerprint, export_path,
                title, category, source, note_type, status, exported_at, error,
                export_base, output_digest
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(note_key) DO UPDATE SET
                fingerprint = excluded.fingerprint,
                export_path = CASE WHEN excluded.status = 'exported' THEN excluded.export_path ELSE export_state.export_path END,
                export_base = CASE WHEN excluded.status = 'exported' THEN excluded.export_base ELSE export_state.export_base END,
                output_digest = CASE WHEN excluded.status = 'exported' THEN excluded.output_digest ELSE export_state.output_digest END,
                title = excluded.title,
                category = excluded.category,
                source = excluded.source,
                note_type = excluded.note_type,
                status = excluded.status,
                exported_at = CASE WHEN excluded.status = 'exported' THEN excluded.exported_at ELSE export_state.exported_at END,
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
                _utc_now() if status == "exported" else "",
                error,
                export_base,
                output_digest,
            ),
        )

    def summary(self) -> Dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS c FROM export_state GROUP BY status"
        ).fetchall()
        return {r["status"]: r["c"] for r in rows}

    def all_exported_paths(self) -> list:
        """返回所有已成功写过的路径，包含当前处于失败、缺正文或删除状态的笔记。"""
        rows = self._conn.execute(
            "SELECT export_path FROM export_state WHERE export_path != ''"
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
