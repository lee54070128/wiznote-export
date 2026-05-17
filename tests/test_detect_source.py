"""数据源自动检测测试。"""

import tempfile
import unittest
from pathlib import Path

from wiznote_export.config import ExportConfig, detect_source


class DetectSourceTests(unittest.TestCase):
    def test_auto_prefers_electron_when_indexeddb_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "legacy"
            legacy.mkdir()
            (legacy / "old-account").mkdir()
            electron = root / "electron"
            leveldb = electron / "IndexedDB" / "https_app.wiz.cn_0.indexeddb.leveldb"
            leveldb.mkdir(parents=True)
            (leveldb / "CURRENT").write_text("MANIFEST-000001", encoding="utf-8")

            cfg = ExportConfig(
                output_dir=root / "out",
                electron_dir=electron,
                legacy_root=legacy,
                source="auto",
            )
            self.assertEqual(detect_source(cfg), "electron")

    def test_auto_uses_legacy_when_no_indexeddb(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "legacy"
            (legacy / "account").mkdir(parents=True)
            electron = root / "electron"
            electron.mkdir()

            cfg = ExportConfig(
                output_dir=root / "out",
                electron_dir=electron,
                legacy_root=legacy,
                source="auto",
            )
            self.assertEqual(detect_source(cfg), "legacy")


if __name__ == "__main__":
    unittest.main()
