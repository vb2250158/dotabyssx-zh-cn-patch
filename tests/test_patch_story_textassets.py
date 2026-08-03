from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "patch_story_textassets.py"
)
SPEC = importlib.util.spec_from_file_location("patch_story_textassets", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class StoryTextAssetPatchTests(unittest.TestCase):
    def test_reviewed_downloaded_story_rows_are_grouped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            rows = [
                {
                    "id": "one",
                    "source": "丘の上から見下ろしていた。",
                    "target": "从山丘上俯瞰着。",
                    "status": "reviewed",
                    "notes": [
                        "downloaded-textasset:mas_story_1",
                        "downloaded-bundle:aa/bb/__data",
                    ],
                },
                {
                    "id": "capture-only",
                    "source": "確認",
                    "target": "确认",
                    "status": "reviewed",
                    "notes": ["runtime-capture"],
                },
                {
                    "id": "pending",
                    "source": "未翻訳",
                    "target": "",
                    "status": "pending",
                    "notes": [
                        "downloaded-textasset:mas_story_1",
                        "downloaded-bundle:aa/bb/__data",
                    ],
                },
            ]
            queue.write_text(
                "".join(
                    json.dumps(row, ensure_ascii=False) + "\n"
                    for row in rows
                ),
                encoding="utf-8",
            )

            groups, summary = MODULE.load_story_groups(queue)

            self.assertEqual(summary["reviewedSourceCount"], 1)
            self.assertEqual(summary["pendingSourceCount"], 1)
            self.assertEqual(
                groups["aa/bb/__data"]["mas_story_1"],
                {"丘の上から見下ろしていた。": "从山丘上俯瞰着。"},
            )

    def test_exact_replacement_preserves_commands_and_replaces_longest_first(self) -> None:
        source = (
            "message,,短い文。\n"
            "message,,短い文。続き。,voice001\n"
            "wait,0.15\n"
        )
        replacements = {
            "短い文。": "短句。",
            "短い文。続き。": "较长的句子。",
        }

        patched, counts = MODULE.apply_exact_replacements(source, replacements)

        self.assertEqual(
            patched,
            "message,,短句。\n"
            "message,,较长的句子。,voice001\n"
            "wait,0.15\n",
        )
        self.assertEqual(counts["短い文。"], 1)
        self.assertEqual(counts["短い文。続き。"], 1)

    def test_missing_reviewed_source_is_rejected(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "not found"):
            MODULE.apply_exact_replacements(
                "message,,別の文章。\n",
                {"存在しない文章。": "不存在的句子。"},
            )

    def test_session_story_backups_are_verified_as_source_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "Caches"
            target = cache / "aa" / "bb" / "__data"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"localized")
            session = root / "session"
            backup = session / "backups" / "0001.bin"
            backup.parent.mkdir(parents=True)
            backup.write_bytes(b"original")
            state = session / "state.json"
            state.write_text(
                json.dumps(
                    {
                        "status": "armed",
                        "entries": [
                            {
                                "layer": "story-textassets",
                                "target": str(target),
                                "hadOriginal": True,
                                "backupRelativePath": "backups/0001.bin",
                                "originalSha256": MODULE.sha256_file(backup),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            overrides = MODULE.load_session_source_overrides(state, cache)

            self.assertEqual(
                overrides,
                {Path("aa/bb/__data"): backup.resolve()},
            )


if __name__ == "__main__":
    unittest.main()
