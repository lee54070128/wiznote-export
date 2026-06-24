"""导出状态事务语义测试。"""

import tempfile
import unittest
from pathlib import Path

from wiznote_export.state import ExportState


class StateTransactionTests(unittest.TestCase):
    def test_transaction_rolls_back_on_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.db"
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


if __name__ == "__main__":
    unittest.main()
