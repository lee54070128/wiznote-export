"""配置校验单元测试。"""

import tempfile
import unittest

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

    def test_requires_output_dir(self):
        with self.assertRaises(ValueError):
            ExportConfig.from_dict({"source": "auto"})


if __name__ == "__main__":
    unittest.main()
