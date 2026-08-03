from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "update_live_dictionary.py"
SPEC = importlib.util.spec_from_file_location("update_live_dictionary", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class LiveDictionaryTests(unittest.TestCase):
    def test_escape_round_trip(self) -> None:
        source = "確認={0}<br>\n次"
        self.assertEqual(MODULE.unescape(MODULE.escape(source)), source)

    def test_load_and_atomic_update(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "live.txt"
            path.write_text("# live\n確認=确认\n", encoding="utf-8")
            comments, mappings = MODULE.load_dictionary(path)
            mappings["終了"] = "退出"
            text = "\n".join(
                comments
                + [
                    f"{MODULE.escape(source)}={MODULE.escape(target)}"
                    for source, target in mappings.items()
                ]
            ) + "\n"
            MODULE.atomic_write(path, text, create_backup=True)
            _, reloaded = MODULE.load_dictionary(path)
            self.assertEqual(reloaded["確認"], "确认")
            self.assertEqual(reloaded["終了"], "退出")
            self.assertTrue(path.with_suffix(".txt.bak").exists())

    def test_validation_rejects_changed_placeholder(self) -> None:
        with self.assertRaisesRegex(ValueError, "placeholder"):
            MODULE.validate_pair("{0}を確認", "确认{1}")

    def test_validation_allows_translating_japanese_angle_bracket_title(self) -> None:
        MODULE.validate_pair(
            "ヒマリ<メモリアル・ブレザー>",
            "向日葵<纪念西装>",
        )

    def test_validation_still_protects_real_tmp_tags(self) -> None:
        with self.assertRaisesRegex(ValueError, "rich-text"):
            MODULE.validate_pair(
                "<color=#fff>強調</color>",
                "<color=#000>强调</color>",
            )

    def test_validation_protects_anonymous_ruby_closing_tag(self) -> None:
        with self.assertRaisesRegex(ValueError, "rich-text"):
            MODULE.validate_pair(
                "<ruby=しふ>師父</>",
                "<ruby=しふ>师父",
            )

    def test_sanitize_removes_typewriter_frames_but_keeps_complete_text(self) -> None:
        mappings = MODULE.OrderedDict(
            [
                (
                    "<size=48>物<alpha=#00>語の始まり<alpha=#FF>",
                    "<size=48>故<alpha=#00>事开始<alpha=#FF>",
                ),
                ("り", "里"),
                ("どう\n\n", "看\n\n"),
                ("どうやら\n\n", "看来\n\n"),
                (
                    "どうやら成功したらしい。",
                    "看来似乎成功了。",
                ),
                ("確認", "确认"),
                ("確認事項", "确认事项"),
                ("末尾改行\n", "末尾换行\n"),
            ]
        )

        sanitized, removed = MODULE.sanitize_runtime_mappings(mappings)

        self.assertEqual(removed, 4)
        self.assertNotIn(
            "<size=48>物<alpha=#00>語の始まり<alpha=#FF>",
            sanitized,
        )
        self.assertNotIn("り", sanitized)
        self.assertNotIn("どう\n\n", sanitized)
        self.assertNotIn("どうやら\n\n", sanitized)
        self.assertIn("どうやら成功したらしい。", sanitized)
        self.assertIn("確認", sanitized)
        self.assertIn("確認事項", sanitized)
        self.assertIn("末尾改行\n", sanitized)

    def test_sanitize_preserves_static_resource_prefixes(self) -> None:
        mappings = MODULE.OrderedDict(
            [
                ("確認\n", "确认\n"),
                ("確認事項\n", "确认事项\n"),
            ]
        )

        sanitized, removed = MODULE.sanitize_runtime_mappings(
            mappings,
            preserve_sources={"確認\n"},
        )

        self.assertEqual(removed, 0)
        self.assertEqual(sanitized["確認\n"], "确认\n")


if __name__ == "__main__":
    unittest.main()
