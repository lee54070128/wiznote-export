from __future__ import annotations

import json
import logging
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .config import ExportConfig, detect_source
from .constants import BINARY_SAMPLE_CHARS
from .converter import build_markdown, resolve_output_path
from .metadata_parse import sanitize_category, sanitize_title
from .models import NoteRecord
from .parsers import LoadWarnings, load_electron_notes, load_legacy_notes
from .images import CacheImageIndex, SWCacheImageIndex
from .missing_report import write_missing_report
from .path_safety import ensure_under_output_dir, safe_mkdir
from .state import ExportState

logger = logging.getLogger(__name__)


def _looks_binary(text: str) -> bool:
    if len(text) < 200:
        return False
    sample = text[:BINARY_SAMPLE_CHARS]
    bad = sum(1 for ch in sample if ord(ch) < 9 and ch not in "\n\r\t")
    return bad / len(sample) > 0.02


@dataclass
class ExportResult:
    exported: int = 0
    skipped: int = 0
    failed: int = 0
    missing_content: int = 0
    deleted_skipped: int = 0


class NoteExporter:
    def __init__(self, config: ExportConfig) -> None:
        self.config = config
        self.output_dir = config.output_dir.expanduser().resolve()
        safe_mkdir(self.output_dir)
        self.state_path = self.output_dir / ".wiznote-export" / "state.db"
        safe_mkdir(self.state_path.parent)
        self.state = ExportState(self.state_path)
        self.used_names: Dict[str, int] = {}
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
            with log_path.open("a", encoding="utf-8") as f:
                f.write(line)
        except OSError as exc:
            logger.warning("审计日志写入失败: %s", exc)

    def load_notes(self) -> Dict[Tuple[str, str], NoteRecord]:
        source = detect_source(self.config)
        if source == "legacy":
            self.load_warnings = LoadWarnings()
            return load_legacy_notes(self.config.legacy_root)
        notes, self.load_warnings = load_electron_notes(self.config.electron_dir)
        return notes

    def run(self) -> ExportResult:
        notes = self.load_notes()
        logger.info("发现 %d 条笔记记录", len(notes))
        result = ExportResult()
        prior = {} if self.config.full_resync else self.state.all_by_key()

        source = detect_source(self.config)
        cache_index: Optional[CacheImageIndex] = None
        sw_cache_index: Optional[SWCacheImageIndex] = None
        if source == "electron":
            cache_index = CacheImageIndex(self.config.electron_dir / "Cache")
            sw_cache_index = SWCacheImageIndex.from_electron_dir(self.config.electron_dir)

        with self.state.transaction():
            for key, note in sorted(notes.items(), key=lambda x: x[0][1]):
                fp = note.fingerprint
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

                prev = prior.get(note.key)

                if (
                    self.config.incremental
                    and not self.config.full_resync
                    and prev
                    and prev.fingerprint == fp
                    and prev.status == "exported"
                    and prev.export_path
                    and Path(prev.export_path).exists()
                ):
                    result.skipped += 1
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

                    out_path = resolve_output_path(
                        self.output_dir, note, self.used_names
                    )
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
                    ensure_under_output_dir(self.output_dir, out_path)
                    out_path.write_text(md, encoding="utf-8")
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
                    )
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

        self._cleanup_orphans()
        self._write_report(notes, result)
        if result.missing_content:
            path = write_missing_report(self.output_dir, self.state)
            logger.info("缺失正文清单: %s", path)
        return result

    def _cleanup_orphans(self) -> None:
        """
        删除磁盘上不在当前 state.db 记录中的 Markdown 文件（旧版残留/路径变更后遗留），
        并清理随之产生的空目录（不含 .wiznote-export 元数据目录）。
        """
        meta_dir = self.output_dir / ".wiznote-export"
        current_paths = {
            Path(row)
            for row in self.state.all_exported_paths()
            if row
        }
        removed = 0
        for md_path in list(self.output_dir.rglob("*.md")):
            if meta_dir in md_path.parents:
                continue
            if md_path not in current_paths:
                try:
                    md_path.unlink()
                    removed += 1
                    # 同时清理同名 images 目录（如 foo.md → foo_images/）
                    img_dir = md_path.parent / (md_path.stem + "_images")
                    if img_dir.is_dir():
                        import shutil
                        shutil.rmtree(img_dir, ignore_errors=True)
                except OSError as exc:
                    logger.warning("清理孤儿文件失败 %s: %s", md_path, exc)

        # 清理空目录（反复执行直至稳定，跳过 .wiznote-export）
        changed = True
        while changed:
            changed = False
            for d in sorted(self.output_dir.rglob("*"), reverse=True):
                if not d.is_dir():
                    continue
                if meta_dir in d.parents or d == meta_dir:
                    continue
                try:
                    if not any(d.iterdir()):
                        d.rmdir()
                        changed = True
                except OSError:
                    pass

        if removed:
            logger.info("清理孤儿文件 %d 个", removed)

    def _write_report(
        self,
        notes: Dict[Tuple[str, str], NoteRecord],
        result: ExportResult,
    ) -> None:
        report_dir = self.output_dir / ".wiznote-export"
        safe_mkdir(report_dir)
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
        (report_dir / "last_run.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
