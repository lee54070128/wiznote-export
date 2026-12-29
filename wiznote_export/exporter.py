from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import tempfile
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .config import ExportConfig, detect_source
from .constants import BINARY_SAMPLE_CHARS
from .converter import build_markdown, path_identity, preferred_output_path, resolve_output_path
from .metadata_parse import sanitize_category, sanitize_title
from .models import NoteRecord
from .parsers import LoadWarnings, load_electron_notes, load_legacy_notes
from .images import CacheImageIndex, SWCacheImageIndex
from .missing_report import write_missing_report
from .path_safety import require_plain_path, safe_mkdir
from .state import ExportState, ExportStateRow

logger = logging.getLogger(__name__)


def _looks_binary(text: str) -> bool:
    if len(text) < 200:
        return False
    sample = text[:BINARY_SAMPLE_CHARS]
    bad = sum(1 for ch in sample if ord(ch) < 9 and ch not in "\n\r\t")
    return bad / len(sample) > 0.02


def _frontmatter_scalar(value: str) -> str:
    value = value.strip()
    if value.startswith('"'):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return ""
        return decoded if isinstance(decoded, str) else ""
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            return ""
        return value[1:-1].replace("''", "'")
    return value


def _read_wiz_frontmatter(path: Path) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    try:
        require_plain_path(path)
        flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {}
            remaining = 16 * 1024
            header = stream.readline(remaining)
            if header.removeprefix(b"\xef\xbb\xbf").rstrip(b"\r\n") != b"---":
                return {}
            remaining -= len(header)
            while remaining:
                raw_line = stream.readline(remaining)
                remaining -= len(raw_line)
                if not raw_line or (not remaining and not raw_line.endswith(b"\n")):
                    break
                if raw_line.rstrip(b"\r\n") == b"---":
                    return fields
                line = raw_line.decode("utf-8")
                key, separator, value = line.partition(":")
                if separator and key in {"wiz_doc_guid", "wiz_category"}:
                    if key in fields:
                        return {}
                    fields[key] = _frontmatter_scalar(value)
    except (OSError, ValueError) as exc:
        logger.warning("读取旧库元数据失败 %s: %s", path, exc)
    return {}


def _atomic_write(path: Path, content: bytes, *, replace: bool) -> None:
    require_plain_path(path)
    fd, temp_name = tempfile.mkstemp(prefix=".wiznote-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        require_plain_path(path)
        if replace:
            os.replace(temp_name, path)
        else:
            # 不覆盖刚由其他进程创建、未经过归属校验的文件。
            os.link(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


@dataclass
class ExportResult:
    exported: int = 0
    skipped: int = 0
    failed: int = 0
    missing_content: int = 0
    deleted_skipped: int = 0


@dataclass(frozen=True)
class _Migration:
    old_path: Path
    old_digest: str
    new_path: Path
    new_digest: str
    doc_guid: str


class NoteExporter:
    def __init__(self, config: ExportConfig) -> None:
        self.config = config
        self.output_dir = config.output_dir.expanduser().resolve()
        safe_mkdir(self.output_dir)
        self.state_path = self.output_dir / ".wiznote-export" / "state.db"
        safe_mkdir(require_plain_path(self.state_path.parent))
        self.state = ExportState(self.state_path)
        self.load_warnings = LoadWarnings()

    def close(self) -> None:
        self.state.close()

    def _record_failure(
        self,
        note: NoteRecord,
        fingerprint: str,
        exc: BaseException,
        detail: str = "",
    ) -> None:
        msg = f"{type(exc).__name__}: {exc}"
        if detail:
            msg = f"{msg}\n{detail}"
        logger.warning("导出失败 %s: %s", note.doc_guid[:8], exc)
        self.state.upsert(
            note.key,
            note.kb_guid,
            note.doc_guid,
            fingerprint,
            "",
            sanitize_title(note.title),
            sanitize_category(note.category),
            note.source,
            note.note_type,
            "failed",
            error=msg[:4000],
        )

    def _audit(self, action: str, doc_guid: str, path: str = "") -> None:
        log_path = self.output_dir / ".wiznote-export" / "audit.log"
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = f"{ts}\t{action}\t{doc_guid}\t{path}\n"
        try:
            require_plain_path(log_path)
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK
            fd = os.open(log_path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(f"拒绝非独占普通日志文件: {log_path}")
                f.write(line)
        except (OSError, ValueError) as exc:
            logger.warning("审计日志写入失败: %s", exc)

    def _stored_markdown(self, value: str) -> Optional[Path]:
        if not value:
            return None
        path = Path(value)
        try:
            rel = path.relative_to(self.output_dir)
        except ValueError:
            return None
        if path.suffix.lower() != ".md" or ".." in rel.parts:
            return None
        if not rel.parts or rel.parts[0].casefold() == ".wiznote-export":
            return None
        return path

    @staticmethod
    def _file_digest(path: Path) -> Optional[str]:
        """只接受当前仍为普通文件的正文；不可验证的路径不视为自有。"""
        try:
            require_plain_path(path)
            if not stat.S_ISREG(path.lstat().st_mode):
                return None
            flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
            digest = hashlib.sha256()
            with os.fdopen(os.open(path, flags), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return None
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            return digest.hexdigest()
        except (OSError, ValueError):
            return None

    def _load_category_index(self) -> Dict[str, str]:
        root = self.config.category_source
        if root is None:
            return {}
        root = require_plain_path(root.expanduser().absolute())
        if not root.is_dir():
            raise FileNotFoundError(f"旧分类来源目录不存在: {root}")

        categories: Dict[str, str] = {}
        conflicts = set()
        for path in sorted(root.rglob("*.md")):
            if path.is_symlink() or not path.is_file():
                continue
            fields = _read_wiz_frontmatter(path)
            doc_guid = fields.get("wiz_doc_guid", "").strip().lower()
            category = sanitize_category(fields.get("wiz_category", ""))
            if not doc_guid or not category:
                continue
            if doc_guid in conflicts:
                continue
            previous = categories.get(doc_guid)
            if previous and previous != category:
                conflicts.add(doc_guid)
                categories.pop(doc_guid, None)
            else:
                categories[doc_guid] = category

        if conflicts:
            logger.warning(
                "旧分类来源中有 %d 个 GUID 对应多个分类，已跳过这些条目",
                len(conflicts),
            )
        return categories

    def _apply_category_metadata(
        self, notes: Dict[Tuple[str, str], NoteRecord]
    ) -> None:
        categories = self._load_category_index()
        overrides = {
            str(guid).strip().lower(): sanitize_category(category)
            for guid, category in self.config.category_overrides.items()
        }
        backfilled = 0
        overridden = 0
        for note in notes.values():
            override = overrides.get(note.doc_guid.strip().lower(), "")
            if override:
                note.category = override
                overridden += 1
                continue
            cleaned = sanitize_category(note.category)
            # 有效的现有分类优先；仅当缺失或原值被截断时尝试旧库回填。
            if not cleaned or cleaned.count("/") < note.category.rstrip("/").count("/"):
                category = categories.get(note.doc_guid.strip().lower(), "")
                if category:
                    note.category = category
                    backfilled += 1
        if backfilled or overridden:
            logger.info(
                "分类元数据：旧库回填 %d 篇，GUID 覆盖 %d 篇",
                backfilled,
                overridden,
            )

    def load_notes(self) -> Dict[Tuple[str, str], NoteRecord]:
        source = detect_source(self.config)
        if source == "legacy":
            self.load_warnings = LoadWarnings()
            notes = load_legacy_notes(self.config.legacy_root)
        else:
            notes, self.load_warnings = load_electron_notes(self.config.electron_dir)
        self._apply_category_metadata(notes)
        return notes

    def run(self) -> ExportResult:
        notes = self.load_notes()
        logger.info("发现 %d 条笔记记录", len(notes))
        result = ExportResult()
        prior = self.state.all_by_key()
        prior_paths: Dict[str, Path] = {}
        owners: Dict[str, set[str]] = {}
        for key, row in prior.items():
            path = self._stored_markdown(row.export_path)
            if path is not None:
                prior_paths[key] = path
                owners.setdefault(path_identity(path), set()).add(key)
        occupied = set(owners)
        migrations: List[_Migration] = []

        source = detect_source(self.config)
        settings = json.dumps((
            self.config.write_frontmatter,
            self.config.body_width,
            source,
            str(self.config.electron_dir if source == "electron" else self.config.legacy_root),
        ))
        settings_digest = hashlib.sha256(settings.encode("ascii")).hexdigest()
        cache_index: Optional[CacheImageIndex] = None
        sw_cache_index: Optional[SWCacheImageIndex] = None
        if source == "electron":
            cache_index = CacheImageIndex(self.config.electron_dir / "Cache")
            sw_cache_index = SWCacheImageIndex.from_electron_dir(self.config.electron_dir)

        with self.state.transaction():
            for _, note in sorted(notes.items()):
                fp = f"{note.fingerprint}|{settings_digest}"
                if self.config.skip_deleted and note.deleted:
                    self.state.upsert(
                        note.key,
                        note.kb_guid,
                        note.doc_guid,
                        fp,
                        "",
                        sanitize_title(note.title),
                        sanitize_category(note.category),
                        note.source,
                        note.note_type,
                        "deleted",
                        error="笔记在客户端已标记删除",
                    )
                    result.deleted_skipped += 1
                    continue

                if not note.html:
                    self.state.upsert(
                        note.key,
                        note.kb_guid,
                        note.doc_guid,
                        fp,
                        "",
                        sanitize_title(note.title),
                        sanitize_category(note.category),
                        note.source,
                        note.note_type,
                        "missing_content",
                        error="本地缓存中无 HTML 正文（协作笔记或未打开过的笔记需先在客户端同步并打开）",
                    )
                    result.missing_content += 1
                    continue

                try:
                    if "\x00" in note.html or _looks_binary(note.html):
                        raise ValueError("笔记正文含无效二进制数据，已跳过")

                    preferred = preferred_output_path(self.output_dir, note)
                    prev: Optional[ExportStateRow] = prior.get(note.key)
                    old_path = prior_paths.get(note.key)
                    old_digest = None
                    can_reuse = False
                    if prev and old_path and owners[path_identity(old_path)] == {note.key}:
                        old_digest = self._file_digest(old_path)
                        previous_base = prev.export_base or str(preferred_output_path(
                            self.output_dir,
                            NoteRecord(prev.kb_guid, prev.doc_guid, title=prev.title, category=prev.category),
                        ))
                        can_reuse = (
                            previous_base == str(preferred)
                            and old_path.parent == preferred.parent
                            and (old_digest is not None or not os.path.lexists(old_path))
                            and (not prev.output_digest or old_digest in (None, prev.output_digest))
                        )
                    if (
                        self.config.incremental
                        and not self.config.full_resync
                        and can_reuse
                        and prev.status == "exported"
                        and prev.fingerprint == fp
                        and old_digest == prev.output_digest
                        and old_digest is not None
                    ):
                        result.skipped += 1
                        continue

                    # 附件只依赖 Markdown 所在目录，与名称后缀无关。
                    out_path = resolve_output_path(preferred, occupied, old_path if can_reuse else None)
                    legacy_zip = None
                    if note.source == "legacy":
                        legacy_zip = (
                            self.config.legacy_root
                            / note.kb_guid
                            / "data"
                            / "notes"
                            / note.doc_guid
                        )
                    md = build_markdown(
                        note,
                        write_frontmatter=self.config.write_frontmatter,
                        body_width=self.config.body_width,
                        note_dir=out_path.parent,
                        cache_index=cache_index,
                        legacy_note_dir=legacy_zip,
                        sw_cache_index=sw_cache_index,
                    )
                    content = md.encode("utf-8")
                    output_digest = hashlib.sha256(content).hexdigest()
                    replace = can_reuse and old_digest is not None
                    if replace:
                        if not prev.output_digest and old_digest != output_digest:
                            # 旧状态没有内容摘要；字节不一致时不能区分旧导出与手工编辑。
                            out_path = resolve_output_path(preferred, occupied)
                            replace = False
                        elif self._file_digest(out_path) != old_digest:
                            raise OSError(f"输出文件在转换期间发生变化: {out_path}")
                    if not replace or old_digest != output_digest:
                        _atomic_write(out_path, content, replace=replace)
                    occupied.add(path_identity(out_path))
                    self.state.upsert(
                        note.key,
                        note.kb_guid,
                        note.doc_guid,
                        fp,
                        str(out_path),
                        sanitize_title(note.title),
                        sanitize_category(note.category),
                        note.source,
                        note.note_type,
                        "exported",
                        export_base=str(preferred),
                        output_digest=output_digest,
                    )
                    if (
                        self.config.prune_orphans
                        and prev and old_path and old_digest
                        and old_digest == prev.output_digest
                        and path_identity(old_path) != path_identity(out_path)
                    ):
                        migrations.append(_Migration(old_path, old_digest, out_path, output_digest, note.doc_guid))
                    self._audit("exported", note.doc_guid, str(out_path))
                    result.exported += 1
                except (ValueError, OSError, UnicodeError) as exc:
                    self._record_failure(note, fp, exc)
                    result.failed += 1
                except Exception as exc:
                    self._record_failure(
                        note,
                        fp,
                        exc,
                        detail=traceback.format_exc(limit=3),
                    )
                    result.failed += 1

        if migrations:
            self._cleanup_migrations(migrations)
        self._write_report(notes, result)
        if result.missing_content:
            path = write_missing_report(self.output_dir, self.state)
            logger.info("缺失正文清单: %s", path)
        return result

    def _cleanup_migrations(self, migrations: List[_Migration]) -> None:
        """仅清理成功提交的路径迁移；不遍历输出目录删除未知文件。"""
        current_paths = {
            path_identity(path)
            for value in self.state.all_exported_paths()
            if (path := self._stored_markdown(value)) is not None
        }
        removed = 0
        for migration in migrations:
            old_path = migration.old_path
            if (
                path_identity(old_path) in current_paths
                or path_identity(migration.new_path) not in current_paths
                or self._file_digest(migration.new_path) != migration.new_digest
                or self._file_digest(old_path) != migration.old_digest
            ):
                continue
            try:
                require_plain_path(old_path).unlink()
                self._audit("removed_migrated", migration.doc_guid, str(old_path))
                removed += 1
            except (OSError, ValueError) as exc:
                logger.warning("清理已迁移笔记失败 %s: %s", old_path, exc)
        if removed:
            logger.info("清理已迁移的旧 Markdown %d 个", removed)

    def _write_report(
        self,
        notes: Dict[Tuple[str, str], NoteRecord],
        result: ExportResult,
    ) -> None:
        report_dir = self.output_dir / ".wiznote-export"
        summary = {
            "total_discovered": len(notes),
            "exported": result.exported,
            "skipped_unchanged": result.skipped,
            "failed": result.failed,
            "missing_content": result.missing_content,
            "deleted_skipped": result.deleted_skipped,
            "indexeddb_truncated": self.load_warnings.indexeddb_truncated,
            "indexeddb_files_skipped": self.load_warnings.indexeddb_files_skipped,
            "state_summary": self.state.summary(),
        }
        try:
            _atomic_write(
                report_dir / "last_run.json",
                json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8"),
                replace=True,
            )
        except (OSError, ValueError) as exc:
            logger.warning("导出报告写入失败: %s", exc)
