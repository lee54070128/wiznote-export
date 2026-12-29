"""导出状态事务语义测试。"""

import tempfile
import unittest
from pathlib import Path

from wiznote_export.state import ExportState


class StateTransactionTests(unittest.TestCase):
    def test_transaction_rolls_back_on_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp).resolve() / "state.db"
            state = ExportState(db)
            try:
                with self.assertRaises(RuntimeError):
                    with state.transaction():
                        state.upsert(
                            note_key="k:d",
                            kb_guid="k",
                            doc_guid="d",
                            fingerprint="fp",
                            export_path="/tmp/a.md",
                            title="t",
                            category="/C",
                            source="electron",
                            note_type="html",
                            status="exported",
                        )
                        raise RuntimeError("boom")
                self.assertEqual(state.all_by_key(), {})
            finally:
                state.close()

    def test_category_source_fills_only_missing_and_override_wins(self):
        from wiznote_export.config import ExportConfig
        from wiznote_export.exporter import NoteExporter
        from wiznote_export.models import NoteRecord

        source_guid = "11111111-1111-1111-1111-111111111111"
        existing_guid = "22222222-2222-2222-2222-222222222222"
        override_guid = "33333333-3333-3333-3333-333333333333"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            category_source = root / "old-library"
            category_source.mkdir()
            (category_source / "old-note.md").write_text(
                "\n".join(
                    [
                        "---",
                        f"wiz_doc_guid: {source_guid}",
                        'wiz_category: "/旧库/已有分类"',
                        "---",
                        "正文",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            notes = {
                ("kb", source_guid): NoteRecord(
                    kb_guid="kb", doc_guid=source_guid, category="/旧库/\ufffd/无效子级"
                ),
                ("kb", existing_guid): NoteRecord(
                    kb_guid="kb",
                    doc_guid=existing_guid,
                    category="/当前分类/保留",
                ),
                ("kb", override_guid): NoteRecord(
                    kb_guid="kb",
                    doc_guid=override_guid,
                    category="/旧分类/需覆盖",
                ),
            }
            exporter = NoteExporter(
                ExportConfig(
                    output_dir=root / "output",
                    category_source=category_source,
                    category_overrides={override_guid: "/截图归类/脑洞"},
                )
            )
            try:
                exporter._apply_category_metadata(notes)
                self.assertEqual(notes[("kb", source_guid)].category, "/旧库/已有分类")
                self.assertEqual(notes[("kb", existing_guid)].category, "/当前分类/保留")
                self.assertEqual(notes[("kb", override_guid)].category, "/截图归类/脑洞")
            finally:
                exporter.close()


    def test_category_index_requires_closed_bounded_frontmatter(self):
        from wiznote_export.config import ExportConfig
        from wiznote_export.exporter import NoteExporter

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            old = root / "old"
            old.mkdir()
            prefix = '---\nwiz_doc_guid: note\nwiz_category: "/Old"\n'
            (old / "unclosed.md").write_text(prefix, encoding="utf-8")
            (old / "too-long.md").write_text(prefix + "#" * 16384 + "\n---\n", encoding="utf-8")
            exporter = NoteExporter(ExportConfig(output_dir=root / "out", category_source=old))
            try:
                self.assertEqual(exporter._load_category_index(), {})
                (old / "closed.md").write_text(prefix + "---\n正文", encoding="utf-8")
                self.assertEqual(exporter._load_category_index(), {"note": "/Old"})
            finally:
                exporter.close()


class IncrementalExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name).resolve() / "export"
        self.output.mkdir()

    def _note(self, guid, title="Same title", category="/Folder", html="<p>alpha</p>"):
        from wiznote_export.models import NoteRecord

        return NoteRecord("kb", guid, title=title, category=category, html=html)

    def _run(self, *notes, **options):
        from unittest.mock import patch

        from wiznote_export.config import ExportConfig
        from wiznote_export.exporter import NoteExporter

        exporter = NoteExporter(ExportConfig(output_dir=self.output, source="legacy", **options))
        try:
            with patch.object(exporter, "load_notes", return_value={(n.kb_guid, n.doc_guid): n for n in notes}):
                result = exporter.run()
            return result, exporter.state.all_by_key()
        finally:
            exporter.close()

    def test_unchanged_and_unscanned_owners_reserve_names_including_suffixes(self):
        folder = self.output / "Folder"
        folder.mkdir()
        manual = folder / "Same title.md"
        manual.write_text("manual", encoding="utf-8")
        original = self._note("b")
        suffix = self._note("c", title="Same title_1")
        first, rows = self._run(original, suffix)
        self.assertEqual(first.exported, 2)
        paths = {key: Path(row.export_path) for key, row in rows.items()}
        self.assertEqual(paths["kb:b"].name, "Same title_1.md")
        self.assertEqual(paths["kb:c"].name, "Same title_1_1.md")
        unchanged, rows = self._run(self._note("a"), original)
        self.assertEqual((unchanged.exported, unchanged.skipped), (1, 1))
        self.assertEqual(Path(rows["kb:b"].export_path), paths["kb:b"])
        self.assertEqual(Path(rows["kb:c"].export_path), paths["kb:c"])
        self.assertEqual(Path(rows["kb:a"].export_path).name, "Same title_2.md")
        self.assertEqual(manual.read_text(encoding="utf-8"), "manual")
        rerun, rows = self._run(original, suffix, full_resync=True)
        self.assertEqual(rerun.exported, 2)
        self.assertEqual(Path(rows["kb:b"].export_path), paths["kb:b"])
        self.assertEqual(Path(rows["kb:c"].export_path), paths["kb:c"])

    def test_failed_missing_deleted_and_unscanned_preserve_last_success(self):
        notes = [self._note(guid) for guid in ("failed", "missing", "deleted", "unscanned")]
        _, initial = self._run(*notes)
        paths = {key: Path(row.export_path) for key, row in initial.items()}
        contents = {key: path.read_bytes() for key, path in paths.items()}
        failed = self._note("failed", category="/New", html="<p>\x00</p>")
        missing = self._note("missing", category="/New", html="")
        deleted = self._note("deleted", category="/New")
        deleted.deleted = True
        result, rows = self._run(failed, missing, deleted, prune_orphans=True)
        self.assertEqual((result.failed, result.missing_content, result.deleted_skipped), (1, 1, 1))
        self.assertEqual({key: row.status for key, row in rows.items()}, {
            "kb:failed": "failed", "kb:missing": "missing_content",
            "kb:deleted": "deleted", "kb:unscanned": "exported",
        })
        for key, path in paths.items():
            self.assertEqual(Path(rows[key].export_path), path)
            self.assertEqual(path.read_bytes(), contents[key])
        recovered, rows = self._run(self._note("missing", category="/New"), prune_orphans=True)
        self.assertEqual(recovered.exported, 1)
        self.assertNotEqual(Path(rows["kb:missing"].export_path), paths["kb:missing"])
        self.assertFalse(paths["kb:missing"].exists())

    def test_only_owned_successfully_migrated_markdown_is_pruned(self):
        for prune in (False, True):
            with self.subTest(prune=prune):
                guid = str(prune)
                old_note = self._note(guid, category=f"/Old/{guid}")
                _, rows = self._run(old_note)
                old_path = Path(rows[old_note.key].export_path)
                manual = old_path.parent / "manual.md"
                manual.write_text("manual", encoding="utf-8")
                attachments = old_path.parent / f"{old_path.stem}_images"
                attachments.mkdir()
                moved, rows = self._run(self._note(guid, category=f"/New/{guid}"), prune_orphans=prune)
                self.assertEqual(moved.exported, 1)
                self.assertTrue(Path(rows[old_note.key].export_path).is_file())
                self.assertEqual(old_path.exists(), not prune)
                self.assertTrue(attachments.is_dir())
                self.assertEqual(manual.read_text(encoding="utf-8"), "manual")

    def test_old_state_without_digest_is_not_pruned_on_migration(self):
        from wiznote_export.state import ExportState

        note = self._note("a", category="/Old")
        _, rows = self._run(note)
        old_path = Path(rows[note.key].export_path)
        db_path = self.output / ".wiznote-export" / "state.db"
        with ExportState(db_path) as state:
            with state.transaction():
                row = state.get(note.key)
                state.upsert(
                    row.note_key, row.kb_guid, row.doc_guid, row.fingerprint,
                    row.export_path, row.title, row.category, row.source, row.note_type, row.status,
                )
        note.category = "/New"
        result, rows = self._run(note, prune_orphans=True)
        self.assertEqual(result.exported, 1)
        self.assertTrue(Path(rows[note.key].export_path).is_file())
        self.assertTrue(old_path.is_file())

    def test_manual_edits_are_not_overwritten_or_cleaned_up(self):
        original = self._note("a")
        _, rows = self._run(original)
        old_path = Path(rows[original.key].export_path)
        old_path.write_text("manual edit", encoding="utf-8")
        new, rows = self._run(original, prune_orphans=True)
        self.assertEqual(new.exported, 1)
        self.assertNotEqual(Path(rows[original.key].export_path), old_path)
        self.assertEqual(old_path.read_text(encoding="utf-8"), "manual edit")

    def test_body_title_and_output_settings_invalidate_incremental_skip(self):
        note = self._note("a", html="<p>alpha beta gamma delta</p>")
        _, rows = self._run(note)
        path = Path(rows[note.key].export_path)
        note.html = "<p>omega beta gamma delta</p>"
        changed, _ = self._run(note)
        self.assertEqual(changed.exported, 1)
        self.assertIn("omega", path.read_text(encoding="utf-8"))
        wrapped, _ = self._run(note, body_width=11)
        self.assertEqual(wrapped.exported, 1)
        plain, _ = self._run(note, body_width=11, write_frontmatter=False)
        self.assertEqual(plain.exported, 1)
        self.assertFalse(path.read_text(encoding="utf-8").startswith("---"))
        note.title = "Renamed title"
        renamed, rows = self._run(note, body_width=11, write_frontmatter=False, prune_orphans=True)
        self.assertEqual(renamed.exported, 1)
        self.assertEqual(Path(rows[note.key].export_path).name, "Renamed title.md")
        self.assertFalse(path.exists())

    def test_atomic_replace_failure_preserves_markdown_and_removes_temp_file(self):
        import os
        from unittest.mock import patch

        note = self._note("a")
        _, rows = self._run(note)
        markdown = Path(rows[note.key].export_path)
        previous = markdown.read_bytes()
        replace = os.replace

        def fail_markdown_replace(source, target):
            if target == markdown:
                raise OSError("simulated replace failure")
            return replace(source, target)

        note.html = "<p>omega</p>"
        with patch("os.replace", side_effect=fail_markdown_replace):
            failed, rows = self._run(note, prune_orphans=True)
        self.assertEqual(failed.failed, 1)
        self.assertEqual(Path(rows[note.key].export_path), markdown)
        self.assertEqual(markdown.read_bytes(), previous)
        self.assertEqual(list(markdown.parent.iterdir()), [markdown])


if __name__ == "__main__":
    unittest.main()
