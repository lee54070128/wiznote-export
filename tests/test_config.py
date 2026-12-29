"""配置校验单元测试。"""

import tempfile
import unittest
from pathlib import Path

from wiznote_export.cli import build_parser
from wiznote_export.config import ExportConfig


class ConfigValidationTests(unittest.TestCase):
    def test_rejects_invalid_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                ExportConfig.from_dict({"output_dir": tmp, "source": "cloud"})

    def test_rejects_negative_body_width(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ExportConfig.from_dict(
                {"output_dir": tmp, "body_width": -10}
            )
            self.assertEqual(cfg.body_width, 0)

    def test_prune_orphans_defaults_to_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ExportConfig.from_dict({"output_dir": tmp})
            self.assertFalse(cfg.prune_orphans)

    def test_prune_orphans_can_be_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ExportConfig.from_dict(
                {"output_dir": tmp, "prune_orphans": True}
            )
            self.assertTrue(cfg.prune_orphans)

    def test_category_source_and_overrides_are_loaded_from_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ExportConfig.from_dict(
                {
                    "output_dir": tmp,
                    "category_source": tmp,
                    "category_overrides": {"DOC-GUID": "/截图归类/脑洞"},
                }
            )
            self.assertEqual(cfg.category_source, Path(tmp))
            self.assertEqual(
                cfg.category_overrides, {"doc-guid": "/截图归类/脑洞"}
            )

    def test_category_source_and_override_are_available_in_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = build_parser().parse_args(
                [
                    "export",
                    "--category-source",
                    tmp,
                    "--category-override",
                    "DOC-GUID=/截图归类/脑洞",
                ]
            )
            self.assertEqual(args.category_source, Path(tmp))
            self.assertEqual(
                args.category_overrides, [("doc-guid", "/截图归类/脑洞")]
            )

    def test_requires_output_dir(self):
        with self.assertRaises(ValueError):
            ExportConfig.from_dict({"source": "auto"})


if __name__ == "__main__":
    unittest.main()
