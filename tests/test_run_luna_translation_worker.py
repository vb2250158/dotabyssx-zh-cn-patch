from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path
from unittest import mock


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "run_luna_translation_worker.py"
)
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location(
    "run_luna_translation_worker",
    SCRIPT,
)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class LunaTranslationWorkerTests(unittest.TestCase):
    def test_result_requires_every_input_id_and_preserves_tags(self) -> None:
        batch = [
            {
                "id": "a" * 40,
                "source": "司令官は<br>{0}を選んだ。",
            }
        ]
        translations = MODULE.validate_luna_result(
            batch,
            {
                "translations": [
                    {
                        "id": "a" * 40,
                        "target": "司令官选择了<br>{0}。",
                    }
                ]
            },
        )
        self.assertEqual(translations["a" * 40], "司令官选择了<br>{0}。")

        with self.assertRaisesRegex(ValueError, "omitted"):
            MODULE.validate_luna_result(batch, {"translations": []})
        with self.assertRaisesRegex(ValueError, "placeholder"):
            MODULE.validate_luna_result(
                batch,
                {
                    "translations": [
                        {
                            "id": "a" * 40,
                            "target": "司令官选择了<br>{1}。",
                        }
                    ]
                },
            )

    def test_result_rejects_kana_residual(self) -> None:
        batch = [{"id": "b" * 40, "source": "フェリシオーネ"}]
        with self.assertRaisesRegex(ValueError, "kana"):
            MODULE.validate_luna_result(
                batch,
                {
                    "translations": [
                        {
                            "id": "b" * 40,
                            "target": "フェリ希奥妮",
                        }
                    ]
                },
            )

    def test_result_allows_katakana_middle_dot_as_punctuation(self) -> None:
        batch = [
            {
                "id": "h" * 40,
                "source": "・集齐10名角色Lv30",
            }
        ]
        translations = MODULE.validate_luna_result(
            batch,
            {
                "translations": [
                    {
                        "id": "h" * 40,
                        "target": "・集齐10名角色Lv30",
                    }
                ]
            },
        )
        self.assertEqual(
            translations["h" * 40],
            "・集齐10名角色Lv30",
        )

    def test_prompt_protects_and_result_restores_line_breaks(self) -> None:
        batch = [
            {
                "id": "c" * 40,
                "source": "第一行\n第二行\r\n第三行",
            }
        ]
        prompt = MODULE.build_prompt(batch)
        self.assertIn(
            "第一行<codex-line-break-lf>第二行"
            "<codex-line-break-crlf>第三行",
            prompt,
        )
        translations = MODULE.validate_luna_result(
            batch,
            {
                "translations": [
                    {
                        "id": "c" * 40,
                        "target": (
                            "首行<codex-line-break-lf>次行"
                            "<codex-line-break-crlf>末行"
                        ),
                    }
                ]
            },
        )
        self.assertEqual(translations["c" * 40], "首行\n次行\r\n末行")

    def test_prompt_protects_ruby_tags_and_ignores_kana_inside_them(self) -> None:
        batch = [
            {
                "id": "r" * 40,
                "source": "今日は<ruby=しふ>師父</>もおでかけ",
            }
        ]

        prompt = MODULE.build_prompt(batch)

        self.assertNotIn("<ruby=しふ>", prompt)
        self.assertIn("{__CODEX_RICH_TAG_0__}", prompt)
        self.assertIn("{__CODEX_RICH_TAG_1__}", prompt)
        translations = MODULE.validate_luna_result(
            batch,
            {
                "translations": [
                    {
                        "id": "r" * 40,
                        "target": (
                            "今天{__CODEX_RICH_TAG_0__}师父"
                            "{__CODEX_RICH_TAG_1__}也出门了"
                        ),
                    }
                ]
            },
        )
        self.assertEqual(
            translations["r" * 40],
            "今天<ruby=しふ>师父</>也出门了",
        )

    def test_prompt_requires_native_chinese_fluency_and_compact_layout(self) -> None:
        prompt = MODULE.build_prompt(
            [{"id": "i" * 40, "source": "女性としての魅力を備えている。"}]
        )

        self.assertIn("按中文母语习惯重组句法", prompt)
        self.assertIn("不要逐词硬译", prompt)
        self.assertIn("尽量不比原文更长", prompt)
        self.assertIn("静默通读一遍", prompt)
        self.assertIn("<br> 必须等量保留", prompt)

    def test_apply_updates_only_matching_pending_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            source = "新しい物語"
            row_id = MODULE.watcher.source_id(source)
            rows = OrderedDict(
                [
                    (
                        row_id,
                        {
                            "id": row_id,
                            "source": source,
                            "target": "",
                            "status": "pending",
                            "notes": ["downloaded-textasset:mas_test"],
                        },
                    )
                ]
            )
            MODULE.watcher.atomic_write_queue(queue, rows)

            applied = MODULE.apply_translations(
                queue,
                [{"id": row_id, "source": source}],
                {row_id: "新的故事"},
            )
            updated = MODULE.watcher.load_queue(queue)[row_id]

            self.assertEqual(applied, 1)
            self.assertEqual(updated["target"], "新的故事")
            self.assertEqual(updated["status"], "reviewed")
            self.assertIn(
                "translated-by:codex-cli/gpt-5.6-luna",
                updated["notes"],
            )

    def test_concurrent_workers_claim_disjoint_batches(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            rows = OrderedDict()
            for source in ("第一条", "第二条", "第三条"):
                row_id = MODULE.watcher.source_id(source)
                rows[row_id] = {
                    "id": row_id,
                    "source": source,
                    "target": "",
                    "status": "pending",
                }
            MODULE.watcher.atomic_write_queue(queue, rows)

            first = MODULE.claim_pending_rows(
                queue,
                limit=2,
                character_limit=100,
                worker_id="worker-a",
                lease_seconds=60,
            )
            second = MODULE.claim_pending_rows(
                queue,
                limit=2,
                character_limit=100,
                worker_id="worker-b",
                lease_seconds=60,
            )

            self.assertEqual(len(first), 2)
            self.assertEqual(len(second), 1)
            self.assertTrue(
                {row["id"] for row in first}.isdisjoint(
                    {row["id"] for row in second}
                )
            )

    def test_release_claims_returns_only_own_rows_to_pending(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            source = "新しい物語"
            row_id = MODULE.watcher.source_id(source)
            MODULE.watcher.atomic_write_queue(
                queue,
                OrderedDict(
                    [
                        (
                            row_id,
                            {
                                "id": row_id,
                                "source": source,
                                "target": "",
                                "status": "pending",
                            },
                        )
                    ]
                ),
            )
            batch = MODULE.claim_pending_rows(
                queue,
                limit=1,
                character_limit=100,
                worker_id="worker-a",
                lease_seconds=60,
            )

            self.assertEqual(
                MODULE.release_claims(queue, batch, "worker-b"),
                0,
            )
            self.assertEqual(
                MODULE.release_claims(queue, batch, "worker-a"),
                1,
            )
            row = MODULE.watcher.load_queue(queue)[row_id]
            self.assertEqual(row["status"], "pending")
            self.assertNotIn("claimedBy", row)

    def test_apply_tolerates_watcher_removing_localized_echo(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            MODULE.watcher.atomic_write_queue(queue, OrderedDict())
            source = "已经翻译"
            row_id = MODULE.watcher.source_id(source)

            applied = MODULE.apply_translations(
                queue,
                [{"id": row_id, "source": source}],
                {row_id: source},
            )

            self.assertEqual(applied, 0)
            self.assertEqual(len(MODULE.watcher.load_queue(queue)), 0)

    def test_resilient_translation_bisects_a_failing_batch(self) -> None:
        batch = [
            {"id": "d" * 40, "source": "正常な文"},
            {"id": "e" * 40, "source": "難しい文"},
        ]

        def fake_invoke(**kwargs):
            current = kwargs["batch"]
            if len(current) > 1:
                raise ValueError("batch failed")
            if current[0]["id"] == "e" * 40:
                raise ValueError("single failed")
            return {current[0]["id"]: "正常文本"}

        with mock.patch.object(MODULE, "invoke_luna", side_effect=fake_invoke):
            translations, failures = MODULE.invoke_luna_resilient(
                codex_cli=Path("codex.exe"),
                project_root=Path("."),
                schema_path=Path("schema.json"),
                batch=batch,
                timeout_seconds=10,
            )

        self.assertEqual(translations, {"d" * 40: "正常文本"})
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["id"], "e" * 40)

    def test_resilient_translation_keeps_valid_items_without_bisecting(self) -> None:
        batch = [
            {"id": "j" * 40, "source": "正常な文"},
            {"id": "k" * 40, "source": "残留する文"},
        ]
        failure = {
            "id": "k" * 40,
            "source": "残留する文",
            "error": "Luna target still contains kana",
        }

        def fake_invoke(**kwargs):
            current = kwargs["batch"]
            if len(current) == 2:
                raise MODULE.LunaItemValidationError(
                    {"j" * 40: "正常文本"},
                    [failure],
                )
            raise MODULE.LunaItemValidationError({}, [failure])

        with mock.patch.object(
            MODULE,
            "invoke_luna",
            side_effect=fake_invoke,
        ) as invoke:
            translations, failures = MODULE.invoke_luna_resilient(
                codex_cli=Path("codex.exe"),
                project_root=Path("."),
                schema_path=Path("schema.json"),
                batch=batch,
                timeout_seconds=10,
            )

        self.assertEqual(invoke.call_count, 2)
        self.assertEqual(
            invoke.call_args_list[1].kwargs["batch"],
            [{"id": "k" * 40, "source": "残留する文"}],
        )
        self.assertEqual(translations, {"j" * 40: "正常文本"})
        self.assertEqual(failures, [failure])

    def test_resilient_translation_bisects_an_empty_result(self) -> None:
        batch = [
            {"id": "n" * 40, "source": "最初の文"},
            {"id": "o" * 40, "source": "次の文"},
        ]

        def fake_invoke(**kwargs):
            current = kwargs["batch"]
            if len(current) > 1:
                failures = [
                    {
                        "id": row["id"],
                        "source": row["source"],
                        "error": f"Luna omitted id: {row['id']}",
                    }
                    for row in current
                ]
                raise MODULE.LunaItemValidationError({}, failures)
            return {current[0]["id"]: "已恢复"}

        with mock.patch.object(
            MODULE,
            "invoke_luna",
            side_effect=fake_invoke,
        ) as invoke:
            translations, failures = MODULE.invoke_luna_resilient(
                codex_cli=Path("codex.exe"),
                project_root=Path("."),
                schema_path=Path("schema.json"),
                batch=batch,
                timeout_seconds=10,
            )

        self.assertEqual(invoke.call_count, 3)
        self.assertEqual(
            translations,
            {"n" * 40: "已恢复", "o" * 40: "已恢复"},
        )
        self.assertEqual(failures, [])

    def test_pending_rows_prioritizes_fewer_failed_attempts(self) -> None:
        rows = OrderedDict(
            [
                (
                    "f" * 40,
                    {
                        "id": "f" * 40,
                        "source": "先前失败",
                        "status": "pending",
                        "lunaAttemptCount": 2,
                    },
                ),
                (
                    "g" * 40,
                    {
                        "id": "g" * 40,
                        "source": "尚未尝试",
                        "status": "pending",
                    },
                ),
            ]
        )
        self.assertEqual(
            MODULE.pending_rows(rows, 1),
            [{"id": "g" * 40, "source": "尚未尝试"}],
        )

    def test_pending_rows_respects_character_budget_without_starvation(self) -> None:
        rows = OrderedDict(
            [
                (
                    "l" * 40,
                    {
                        "id": "l" * 40,
                        "source": "第一条较长文本",
                        "status": "pending",
                    },
                ),
                (
                    "m" * 40,
                    {
                        "id": "m" * 40,
                        "source": "第二条较长文本",
                        "status": "pending",
                    },
                ),
            ]
        )

        batch = MODULE.pending_rows(rows, 300, character_limit=8)

        self.assertEqual(len(batch), 1)
        self.assertEqual(batch[0]["id"], "l" * 40)

    def test_pending_rows_prioritizes_runtime_then_ui_then_story(self) -> None:
        rows = OrderedDict(
            [
                (
                    "a" * 40,
                    {
                        "id": "a" * 40,
                        "source": "旧下载文本",
                        "status": "pending",
                        "firstSeenAt": "2026-08-02T14:00:00+00:00",
                        "notes": ["downloaded-textasset:old"],
                    },
                ),
                (
                    "b" * 40,
                    {
                        "id": "b" * 40,
                        "source": "新下载文本第一句",
                        "status": "pending",
                        "firstSeenAt": "2026-08-02T15:00:00+00:00",
                        "notes": ["downloaded-textasset:new"],
                    },
                ),
                (
                    "c" * 40,
                    {
                        "id": "c" * 40,
                        "source": "当前屏幕捕获",
                        "status": "pending",
                        "firstSeenAt": "2026-08-02T14:30:00+00:00",
                        "notes": ["runtime-capture"],
                    },
                ),
                (
                    "d" * 40,
                    {
                        "id": "d" * 40,
                        "source": "新下载文本第二句",
                        "status": "pending",
                        "firstSeenAt": "2026-08-02T15:00:00+00:00",
                        "notes": ["downloaded-textasset:new"],
                    },
                ),
                (
                    "e" * 40,
                    {
                        "id": "e" * 40,
                        "source": "施設強化",
                        "status": "pending",
                        "firstSeenAt": "2026-08-02T13:00:00+00:00",
                        "notes": ["downloaded-ui:prefab-text"],
                    },
                ),
            ]
        )
        self.assertEqual(
            MODULE.pending_rows(rows, 5),
            [
                {"id": "c" * 40, "source": "当前屏幕捕获"},
                {"id": "e" * 40, "source": "施設強化"},
            ],
        )

    def test_pending_rows_retries_ui_before_unattempted_story(self) -> None:
        rows = OrderedDict(
            [
                (
                    "a" * 40,
                    {
                        "id": "a" * 40,
                        "source": "物語",
                        "status": "pending",
                        "lunaAttemptCount": 0,
                        "notes": ["downloaded-textasset:story"],
                    },
                ),
                (
                    "b" * 40,
                    {
                        "id": "b" * 40,
                        "source": "検索する",
                        "status": "pending",
                        "lunaAttemptCount": 1,
                        "notes": ["downloaded-ui:prefab-text"],
                    },
                ),
                (
                    "c" * 40,
                    {
                        "id": "c" * 40,
                        "source": "失敗",
                        "status": "pending",
                        "lunaAttemptCount": 3,
                        "notes": ["downloaded-ui:prefab-text"],
                    },
                ),
            ]
        )

        self.assertEqual(
            [row["id"] for row in MODULE.pending_rows(rows, 3)],
            ["b" * 40],
        )

    def test_pending_rows_caps_interactive_batch_without_limiting_story(self) -> None:
        ui_rows = OrderedDict(
            (
                f"{index:040d}",
                {
                    "id": f"{index:040d}",
                    "source": f"UI {index}",
                    "status": "pending",
                    "notes": ["downloaded-ui:prefab-text"],
                },
            )
            for index in range(40)
        )
        story_rows = OrderedDict(
            (
                f"{index + 100:040d}",
                {
                    "id": f"{index + 100:040d}",
                    "source": f"Story {index}",
                    "status": "pending",
                    "notes": ["downloaded-textasset:story"],
                },
            )
            for index in range(40)
        )

        self.assertEqual(len(MODULE.pending_rows(ui_rows, 100)), 10)
        self.assertEqual(len(MODULE.pending_rows(story_rows, 100)), 40)

    def test_luna_uses_fastest_reasoning_and_larger_default_batch(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('FAST_REASONING_EFFORT = "low"', source)
        self.assertIn('model_reasoning_effort="{FAST_REASONING_EFFORT}"', source)
        self.assertIn('default=100', source)
        self.assertIn('default=12000', source)

    def test_active_story_session_state_is_discovered(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root = root / "game"
            target = (
                game_root
                / MODULE.watcher.GAME_DATA_NAME
                / "Caches"
                / "aa"
                / "__data"
            )
            target.parent.mkdir(parents=True)
            target.write_bytes(b"bundle")
            sessions = (
                root
                / "CodexTools"
                / "dotabyss-localization"
                / "sessions"
                / "20260802-000000"
            )
            sessions.mkdir(parents=True)
            state = sessions / "state.json"
            state.write_text(
                __import__("json").dumps(
                    {
                        "status": "armed",
                        "entries": [
                            {
                                "layer": "story-textassets",
                                "target": str(target),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(
                MODULE.os.environ,
                {"LOCALAPPDATA": str(root)},
            ):
                self.assertEqual(
                    MODULE.find_active_story_session_state(game_root),
                    state.resolve(),
                )


if __name__ == "__main__":
    unittest.main()
