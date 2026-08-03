from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / "scripts" / "patch_runtime_assets.py"
)
SPEC = importlib.util.spec_from_file_location("patch_runtime_assets", SCRIPT_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class RuntimeAssetPatchTests(unittest.TestCase):
    def test_nested_field_round_trip(self) -> None:
        tree = {"_texts": [{"_value": "引き直す"}]}
        path = ["_texts", "0", "_value"]
        self.assertEqual(MODULE.get_field(tree, path), "引き直す")
        MODULE.set_field(tree, path, "重新抽取")
        self.assertEqual(MODULE.get_field(tree, path), "重新抽取")

    def test_validation_accepts_preserved_tokens_and_line_breaks(self) -> None:
        sources = [
            {
                "id": "sample",
                "source": "{0}を<br>\n確認",
            }
        ]
        translations = [
            {
                "id": "sample",
                "source": "{0}を<br>\n確認",
                "target": "确认{0}<br>\n内容",
                "status": "reviewed",
            }
        ]
        result = MODULE.validate_translations(sources, translations)
        self.assertEqual(result["sample"]["target"], "确认{0}<br>\n内容")

    def test_validation_rejects_modified_placeholder(self) -> None:
        sources = [{"id": "sample", "source": "{0}を確認"}]
        translations = [
            {
                "id": "sample",
                "source": "{0}を確認",
                "target": "确认{1}",
                "status": "reviewed",
            }
        ]
        with self.assertRaisesRegex(RuntimeError, "token mismatch"):
            MODULE.validate_translations(sources, translations)

    def test_validation_rejects_pending_row(self) -> None:
        sources = [{"id": "sample", "source": "確認"}]
        translations = [
            {
                "id": "sample",
                "source": "確認",
                "target": "",
                "status": "pending",
            }
        ]
        with self.assertRaisesRegex(RuntimeError, "expected reviewed"):
            MODULE.validate_translations(sources, translations)

    def test_game_running_check_matches_case_insensitively(self) -> None:
        original = MODULE.running_process_names
        try:
            MODULE.running_process_names = lambda: ["other", "ドットアビスx"]
            self.assertTrue(MODULE.is_game_running())
            MODULE.running_process_names = lambda: ["other"]
            self.assertFalse(MODULE.is_game_running())
        finally:
            MODULE.running_process_names = original


if __name__ == "__main__":
    unittest.main()
