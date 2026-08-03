from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "audit_translation_queue.py"
)
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("audit_translation_queue", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class TranslationQueueAuditTests(unittest.TestCase):
    def test_cli_stdout_is_ascii_safe_for_hidden_windows_processes(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn(
            "print(json.dumps(report, ensure_ascii=True, indent=2))",
            source,
        )

    def write_queue(self, path: Path, rows: list[dict]) -> None:
        path.write_text(
            "".join(
                json.dumps(row, ensure_ascii=False) + "\n" for row in rows
            ),
            encoding="utf-8",
        )

    def test_complete_reviewed_queue_and_live_dictionary_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue.jsonl"
            live = root / "live.txt"
            source = "司令官、行きましょう！"
            target = "指挥官，我们出发吧！"
            self.write_queue(
                queue,
                [
                    {
                        "id": MODULE.watcher.source_id(source),
                        "source": source,
                        "target": target,
                        "status": "reviewed",
                        "notes": ["downloaded-ui:tutorial-dialogue"],
                    }
                ],
            )
            live.write_text(
                f"{MODULE.live_dictionary.escape(source)}="
                f"{MODULE.live_dictionary.escape(target)}\n",
                encoding="utf-8",
            )

            report = MODULE.audit(queue, live)

            self.assertTrue(report["complete"])
            self.assertEqual(report["counts"]["reviewed"], 1)
            self.assertEqual(report["counts"]["pending"], 0)
            self.assertEqual(report["liveDictionary"]["missingReviewed"], 0)
            self.assertEqual(report["issues"], [])

    def test_kana_inside_preserved_ruby_tag_is_not_visible_residue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue.jsonl"
            live = root / "live.txt"
            source = "今日は<ruby=しふ>師父</>もおでかけ"
            target = "今天<ruby=しふ>师父</>也出门了"
            self.write_queue(
                queue,
                [
                    {
                        "id": MODULE.watcher.source_id(source),
                        "source": source,
                        "target": target,
                        "status": "reviewed",
                    }
                ],
            )
            live.write_text(
                f"{MODULE.live_dictionary.escape(source)}="
                f"{MODULE.live_dictionary.escape(target)}\n",
                encoding="utf-8",
            )

            report = MODULE.audit(queue, live)

            self.assertTrue(report["complete"])
            self.assertEqual(report["issues"], [])

    def test_incomplete_and_invalid_rows_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue.jsonl"
            live = root / "live.txt"
            reviewed_source = "名前は{0}です"
            pending_source = "未翻訳"
            self.write_queue(
                queue,
                [
                    {
                        "id": MODULE.watcher.source_id(reviewed_source),
                        "source": reviewed_source,
                        "target": "名字是{1}です□",
                        "status": "reviewed",
                    },
                    {
                        "id": MODULE.watcher.source_id(pending_source),
                        "source": pending_source,
                        "target": "",
                        "status": "pending",
                    },
                ],
            )
            live.write_text("", encoding="utf-8")

            report = MODULE.audit(queue, live)
            codes = {issue["code"] for issue in report["issues"]}

            self.assertFalse(report["complete"])
            self.assertEqual(report["counts"]["pending"], 1)
            self.assertIn("reviewed-validation", codes)
            self.assertIn("target-kana", codes)
            self.assertIn("target-replacement-glyph", codes)
            self.assertIn("live-missing-reviewed", codes)

    def test_live_mismatch_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue.jsonl"
            live = root / "live.txt"
            source = "確認"
            self.write_queue(
                queue,
                [
                    {
                        "id": MODULE.watcher.source_id(source),
                        "source": source,
                        "target": "确认",
                        "status": "reviewed",
                    }
                ],
            )
            live.write_text("確認=检查\n", encoding="utf-8")

            report = MODULE.audit(queue, live)

            self.assertFalse(report["complete"])
            self.assertEqual(report["liveDictionary"]["mismatchedReviewed"], 1)

    def test_dictionary_directory_combines_all_translation_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue.jsonl"
            dictionary_root = root / "Text"
            dictionary_root.mkdir()
            source = "施設強化"
            target = "设施强化"
            self.write_queue(
                queue,
                [
                    {
                        "id": MODULE.watcher.source_id(source),
                        "source": source,
                        "target": target,
                        "status": "reviewed",
                    }
                ],
            )
            (dictionary_root / "main.txt").write_text(
                f"{source}={target}\n",
                encoding="utf-8",
            )
            (dictionary_root / MODULE.watcher.CAPTURE_NAME).write_text(
                "施設強化=\n",
                encoding="utf-8",
            )

            report = MODULE.audit(queue, dictionary_root)

            self.assertTrue(report["complete"])
            self.assertEqual(report["liveDictionary"]["mappingCount"], 1)

    def test_reviewed_typewriter_history_does_not_require_live_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue.jsonl"
            live = root / "live.txt"
            source = "物<alpha=#00>語<alpha=#FF>"
            self.write_queue(
                queue,
                [
                    {
                        "id": MODULE.watcher.source_id(source),
                        "source": source,
                        "target": "故<alpha=#00>事<alpha=#FF>",
                        "status": "reviewed",
                        "notes": ["runtime-capture"],
                    }
                ],
            )
            live.write_text("", encoding="utf-8")

            report = MODULE.audit(queue, live)

            self.assertTrue(report["complete"])
            self.assertEqual(
                report["liveDictionary"]["excludedTransientReviewed"],
                1,
            )

    def test_downloaded_resource_prefix_requires_live_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue.jsonl"
            live = root / "live.txt"
            source = "確認\n"
            self.write_queue(
                queue,
                [
                    {
                        "id": MODULE.watcher.source_id(source),
                        "source": source,
                        "target": "确认\n",
                        "status": "reviewed",
                        "notes": ["downloaded-ui:prefab-text"],
                    },
                    {
                        "id": MODULE.watcher.source_id("確認事項\n"),
                        "source": "確認事項\n",
                        "target": "确认事项\n",
                        "status": "reviewed",
                        "notes": ["downloaded-ui:prefab-text"],
                    },
                ],
            )
            live.write_text("", encoding="utf-8")

            report = MODULE.audit(queue, live)

            self.assertFalse(report["complete"])
            self.assertEqual(
                report["liveDictionary"]["excludedTransientReviewed"],
                0,
            )
            self.assertEqual(report["liveDictionary"]["missingReviewed"], 2)


if __name__ == "__main__":
    unittest.main()
