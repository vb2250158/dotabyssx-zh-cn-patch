from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from collections import OrderedDict
from pathlib import Path
from unittest import mock


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "watch_runtime_translation.py"
)
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("watch_runtime_translation", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class RuntimeTranslationWatcherTests(unittest.TestCase):
    def test_queue_write_lock_retries_transient_os_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            lock_path = queue.with_name(queue.name + ".write.lock")
            original_mkdir = Path.mkdir
            attempts = 0

            def flaky_mkdir(path: Path, *args: object, **kwargs: object) -> None:
                nonlocal attempts
                if path == lock_path and attempts == 0:
                    attempts += 1
                    error = OSError(4, "transient mapped-drive open failure")
                    error.winerror = 4
                    raise error
                original_mkdir(path, *args, **kwargs)

            with mock.patch.object(Path, "mkdir", flaky_mkdir):
                with MODULE.queue_write_lock(
                    queue,
                    timeout_seconds=1,
                    retry_delay_seconds=0,
                ):
                    self.assertTrue(lock_path.is_dir())

            self.assertEqual(attempts, 1)
            self.assertFalse(lock_path.exists())

    def test_watch_iteration_recovers_transient_io_error(self) -> None:
        attempts = 0

        def flaky_operation() -> dict[str, object]:
            nonlocal attempts
            attempts += 1
            raise OSError(4, "transient mapped-drive open failure")

        result, warning = MODULE.run_watch_iteration(
            flaky_operation,
            watch=True,
        )

        self.assertIsNone(result)
        self.assertEqual(attempts, 1)
        self.assertEqual(warning["status"], "transient-io-error")

    def test_one_shot_iteration_still_raises_io_error(self) -> None:
        def failing_operation() -> dict[str, object]:
            raise OSError(4, "fixture failure")

        with self.assertRaises(OSError):
            MODULE.run_watch_iteration(
                failing_operation,
                watch=False,
            )

    def test_load_queue_retries_transient_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            source = "新しい物語"
            row_id = MODULE.source_id(source)
            payload = json.dumps(
                {
                    "id": row_id,
                    "source": source,
                    "target": "",
                    "status": "pending",
                },
                ensure_ascii=False,
            )
            queue.write_text(payload + "\n", encoding="utf-8")

            original_read_text = Path.read_text
            attempts = 0

            def flaky_read_text(path: Path, *args: object, **kwargs: object) -> str:
                nonlocal attempts
                if path == queue and attempts == 0:
                    attempts += 1
                    raise PermissionError(13, "transient mapped-drive denial")
                return original_read_text(path, *args, **kwargs)

            with mock.patch.object(Path, "read_text", flaky_read_text):
                rows = MODULE.load_queue(
                    queue,
                    retry_attempts=2,
                    retry_delay_seconds=0,
                )

            self.assertEqual(attempts, 1)
            self.assertEqual(list(rows), [row_id])

    def test_atomic_write_queue_retries_transient_replace_denial(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            source = "新しい物語"
            row_id = MODULE.source_id(source)
            rows = OrderedDict(
                [
                    (
                        row_id,
                        {
                            "id": row_id,
                            "source": source,
                            "target": "新的故事",
                            "status": "reviewed",
                        },
                    )
                ]
            )
            original_replace = os.replace
            attempts = 0

            def flaky_replace(source_path: object, target_path: object) -> None:
                nonlocal attempts
                if Path(target_path) == queue and attempts == 0:
                    attempts += 1
                    raise PermissionError(13, "transient mapped-drive denial")
                original_replace(source_path, target_path)

            with mock.patch.object(os, "replace", flaky_replace):
                MODULE.atomic_write_queue(
                    queue,
                    rows,
                    retry_attempts=2,
                    retry_delay_seconds=0,
                )

            self.assertEqual(attempts, 1)
            self.assertEqual(
                MODULE.load_queue(queue),
                rows,
            )

    def test_merge_preserves_reviewed_worker_result_and_scan_notes(self) -> None:
        row_id = "z" * 40
        candidate = OrderedDict(
            [
                (
                    row_id,
                    {
                        "id": row_id,
                        "source": "新しい物語",
                        "target": "",
                        "status": "pending",
                        "notes": ["downloaded-textasset:new"],
                    },
                )
            ]
        )
        latest = OrderedDict(
            [
                (
                    row_id,
                    {
                        "id": row_id,
                        "source": "新しい物語",
                        "target": "新的故事",
                        "status": "reviewed",
                        "reviewedAt": "2026-08-03T00:00:00+00:00",
                        "notes": ["translated-by:codex-cli/gpt-5.6-luna"],
                    },
                )
            ]
        )

        merged = MODULE.merge_concurrent_queue_updates(candidate, latest)

        self.assertEqual(merged[row_id]["status"], "reviewed")
        self.assertEqual(merged[row_id]["target"], "新的故事")
        self.assertEqual(
            merged[row_id]["notes"],
            [
                "downloaded-textasset:new",
                "translated-by:codex-cli/gpt-5.6-luna",
            ],
        )

    def test_merge_preserves_active_translation_claim(self) -> None:
        row_id = "y" * 40
        candidate = OrderedDict(
            [
                (
                    row_id,
                    {
                        "id": row_id,
                        "source": "進行中",
                        "target": "",
                        "status": "pending",
                    },
                )
            ]
        )
        latest = OrderedDict(
            [
                (
                    row_id,
                    {
                        "id": row_id,
                        "source": "進行中",
                        "target": "",
                        "status": "translating",
                        "claimedBy": "worker-a",
                        "claimExpiresAt": "2026-08-03T01:00:00+00:00",
                    },
                )
            ]
        )

        merged = MODULE.merge_concurrent_queue_updates(candidate, latest)

        self.assertEqual(merged[row_id]["status"], "translating")
        self.assertEqual(merged[row_id]["claimedBy"], "worker-a")

    def make_layout(self, root: Path) -> tuple[Path, Path, Path]:
        game_root = root / "game"
        dictionary_root = (
            game_root / "AutoTranslator" / "Translation" / "zh-CN" / "Text"
        )
        dictionary_root.mkdir(parents=True)
        capture = dictionary_root / MODULE.CAPTURE_NAME
        live = dictionary_root / MODULE.LIVE_NAME
        live.write_text("# live\n", encoding="utf-8")
        return game_root, capture, live

    def test_pending_capture_then_reviewed_sync(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, capture, live = self.make_layout(root)
            queue = root / "queue.jsonl"
            capture.write_text("# capture\n新しい物語=\n", encoding="utf-8")

            first = MODULE.run_once(game_root, queue)
            self.assertEqual(first["addedPendingCount"], 1)
            rows = MODULE.load_queue(queue)
            row = next(iter(rows.values()))
            row["target"] = "新的故事"
            row["status"] = "reviewed"
            MODULE.atomic_write_queue(queue, rows)

            second = MODULE.run_once(game_root, queue)
            self.assertEqual(second["syncedReviewedCount"], 1)
            self.assertIn("新しい物語=新的故事", live.read_text(encoding="utf-8"))

    def test_known_translation_is_not_queued(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, capture, _ = self.make_layout(root)
            dictionary_root = capture.parent
            (dictionary_root / "main.txt").write_text(
                "確認=确认\n", encoding="utf-8"
            )
            capture.write_text("確認=\n", encoding="utf-8")
            queue = root / "queue.jsonl"
            result = MODULE.run_once(game_root, queue)
            self.assertEqual(result["addedPendingCount"], 0)
            self.assertFalse(queue.exists())

    def test_typewriter_frames_are_not_queued(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, capture, _ = self.make_layout(root)
            queue = root / "queue.jsonl"
            capture.write_text(
                "\n".join(
                    [
                        "# capture",
                        "<size\\=48>物<alpha\\=#00>語の始まり<alpha\\=#FF>=",
                        "どう\\n\\n=",
                        "どうやら\\n\\n=",
                        "どうやら成功したらしい。=",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = MODULE.run_once(game_root, queue)
            rows = MODULE.load_queue(queue)
            sources = [row["source"] for row in rows.values()]

            self.assertEqual(result["addedPendingCount"], 1)
            self.assertEqual(result["pendingQueueCount"], 1)
            self.assertEqual(sources, ["どうやら成功したらしい。"])

    def test_single_kana_typewriter_capture_is_not_queued(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, capture, _ = self.make_layout(root)
            queue = root / "queue.jsonl"
            capture.write_text("り=\n", encoding="utf-8")

            result = MODULE.run_once(game_root, queue)

            self.assertEqual(result["addedPendingCount"], 0)
            self.assertFalse(queue.exists())

    def test_katakana_middle_dot_is_not_treated_as_kana(self) -> None:
        self.assertFalse(MODULE.contains_japanese("・集齐10名角色"))
        self.assertTrue(MODULE.contains_japanese("スキップ"))

    def test_reviewed_typewriter_history_is_not_readded_on_each_sync(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, _, live = self.make_layout(root)
            queue = root / "queue.jsonl"
            sources = [
                "<size=48>物<alpha=#00>語の始まり<alpha=#FF>",
                "どう\n\n",
                "どうやら成功したらしい。",
            ]
            rows = MODULE.OrderedDict()
            for source, target in zip(
                sources,
                [
                    "<size=48>故<alpha=#00>事开始<alpha=#FF>",
                    "看\n\n",
                    "看来似乎成功了。",
                ],
            ):
                rows[MODULE.source_id(source)] = {
                    "id": MODULE.source_id(source),
                    "source": source,
                    "target": target,
                    "status": "reviewed",
                    "notes": ["historical"],
                }
            MODULE.atomic_write_queue(queue, rows)

            first = MODULE.run_once(game_root, queue)
            first_text = live.read_text(encoding="utf-8")
            second = MODULE.run_once(game_root, queue)
            second_text = live.read_text(encoding="utf-8")

            self.assertEqual(first["syncedReviewedCount"], 1)
            self.assertEqual(second["syncedReviewedCount"], 0)
            self.assertEqual(first_text, second_text)
            self.assertNotIn("<alpha", first_text)
            self.assertNotIn("どう\\n\\n", first_text)
            self.assertIn("どうやら成功したらしい。=看来似乎成功了。", first_text)

    def test_downloaded_resource_prefix_is_synced_even_with_trailing_newline(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, _, live = self.make_layout(root)
            queue = root / "queue.jsonl"
            rows = MODULE.OrderedDict()
            for source, target in [
                ("確認\n", "确认\n"),
                ("確認事項\n", "确认事项\n"),
            ]:
                rows[MODULE.source_id(source)] = {
                    "id": MODULE.source_id(source),
                    "source": source,
                    "target": target,
                    "status": "reviewed",
                    "notes": ["downloaded-ui:prefab-text"],
                }
            MODULE.atomic_write_queue(queue, rows)

            result = MODULE.run_once(game_root, queue)
            _, mappings = MODULE.live_dictionary.load_dictionary(live)

            self.assertEqual(result["syncedReviewedCount"], 2)
            self.assertEqual(mappings["確認\n"], "确认\n")
            self.assertEqual(mappings["確認事項\n"], "确认事项\n")

    def test_downloaded_resource_source_is_queued_once_per_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, _, _ = self.make_layout(root)
            cache_file = (
                game_root
                / MODULE.GAME_DATA_NAME
                / "Caches"
                / "bundle"
                / "__data"
            )
            cache_file.parent.mkdir(parents=True)
            cache_file.write_bytes(b"test")
            queue = root / "queue.jsonl"
            state = root / "resource-state.json"
            discovered = MODULE.OrderedDict(
                [("炎の試練", ["downloaded-textasset:mas_event_1"])]
            )
            details = {
                "unityBundleCount": 1,
                "narrativeTextAssetCount": 1,
                "visibleUiSourceCount": 0,
                "discoveredSourceCount": 1,
                "parseFailureCount": 0,
            }

            with mock.patch.object(
                MODULE,
                "discover_downloaded_story_sources",
                return_value=(discovered, details),
            ) as discover:
                first = MODULE.run_once(
                    game_root,
                    queue,
                    resource_state_path=state,
                    scan_downloaded_resources=True,
                )
                second = MODULE.run_once(
                    game_root,
                    queue,
                    resource_state_path=state,
                    scan_downloaded_resources=True,
                )

            self.assertEqual(first["addedDownloadedResourceCount"], 1)
            self.assertTrue(first["resourceScanPerformed"])
            self.assertEqual(second["addedDownloadedResourceCount"], 0)
            self.assertFalse(second["resourceScanPerformed"])
            self.assertEqual(second["resourceScan"]["unityBundleCount"], 1)
            self.assertEqual(second["resourceScan"]["discoveredSourceCount"], 1)
            self.assertEqual(discover.call_count, 1)
            self.assertEqual(len(MODULE.load_queue(queue)), 1)

    def test_resource_scan_loads_bundle_from_owned_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            game_root = Path(directory) / "game"
            cache_file = (
                game_root
                / MODULE.GAME_DATA_NAME
                / "Caches"
                / "bundle"
                / "__data"
            )
            cache_file.parent.mkdir(parents=True)
            cache_file.write_bytes(b"UnityFS fixture")
            load = mock.Mock(
                return_value=types.SimpleNamespace(
                    objects=[],
                    files={},
                    cabs={},
                    file=None,
                )
            )
            fake_unitypy = types.SimpleNamespace(load=load)

            with mock.patch.dict(sys.modules, {"UnityPy": fake_unitypy}):
                _, details = MODULE.discover_downloaded_story_sources(
                    game_root
                )

            self.assertEqual(details["unityBundleCount"], 1)
            argument = load.call_args.args[0]
            self.assertIsInstance(argument, bytes)
            self.assertEqual(argument, b"UnityFS fixture")

    def test_find_unity_bundle_paths_filters_candidates_in_stable_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "a" / "__data"
            second = root / "b" / "__data"
            non_bundle = root / "c" / "__data"
            for path, payload in (
                (first, b"UnityFS first"),
                (second, b"UnityFS second"),
                (non_bundle, b"not a bundle"),
            ):
                path.parent.mkdir(parents=True)
                path.write_bytes(payload)

            found = MODULE.find_unity_bundle_paths(
                [second, non_bundle, first],
                max_workers=2,
            )

            self.assertEqual(found, [second, first])

    def test_localized_downloaded_resource_echo_is_not_queued(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, capture, _ = self.make_layout(root)
            (capture.parent / "main.txt").write_text(
                "炎の試練=火焰试炼\n", encoding="utf-8"
            )
            cache_file = (
                game_root
                / MODULE.GAME_DATA_NAME
                / "Caches"
                / "bundle"
                / "__data"
            )
            cache_file.parent.mkdir(parents=True)
            cache_file.write_bytes(b"test")
            queue = root / "queue.jsonl"
            state = root / "resource-state.json"
            discovered = MODULE.OrderedDict(
                [("火焰试炼", ["downloaded-textasset:mas_event_1"])]
            )
            details = {
                "unityBundleCount": 1,
                "narrativeTextAssetCount": 1,
                "visibleUiSourceCount": 0,
                "discoveredSourceCount": 1,
                "parseFailureCount": 0,
            }

            with mock.patch.object(
                MODULE,
                "discover_downloaded_story_sources",
                return_value=(discovered, details),
            ):
                result = MODULE.run_once(
                    game_root,
                    queue,
                    resource_state_path=state,
                    scan_downloaded_resources=True,
                )

            self.assertEqual(result["addedDownloadedResourceCount"], 0)
            self.assertFalse(queue.exists())

    def test_visible_runtime_ui_fields_are_classified(self) -> None:
        tree = {
            "root": {
                "m_text": "編成",
                "_texts": [{"_value": "炎の試練"}],
                "_dataList": [{"_text": "急いで編成しましょう！"}],
                "internal": {"name": "翻訳対象外"},
            }
        }
        found = {
            (MODULE.classify_display_field(path), value)
            for path, value in MODULE.walk_strings(tree)
            if MODULE.classify_display_field(path)
        }
        self.assertEqual(
            found,
            {
                ("prefab-text", "編成"),
                ("localized-table", "炎の試練"),
                ("tutorial-dialogue", "急いで編成しましょう！"),
            },
        )

    def test_changed_resource_paths_only_returns_new_or_modified_files(self) -> None:
        snapshot = {
            "files": [
                {"relativePath": "same/__data", "size": 10, "modifiedNs": 1},
                {"relativePath": "changed/__data", "size": 20, "modifiedNs": 3},
                {"relativePath": "new/__data", "size": 30, "modifiedNs": 4},
            ]
        }
        previous = {
            "schemaVersion": MODULE.RESOURCE_STATE_SCHEMA,
            "files": [
                {"relativePath": "same/__data", "size": 10, "modifiedNs": 1},
                {"relativePath": "changed/__data", "size": 20, "modifiedNs": 2},
                {"relativePath": "deleted/__data", "size": 40, "modifiedNs": 5},
            ],
        }
        self.assertEqual(
            MODULE.changed_resource_paths(snapshot, previous),
            ["changed/__data", "new/__data"],
        )

    def test_existing_pending_localized_echo_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, capture, _ = self.make_layout(root)
            (capture.parent / "main.txt").write_text(
                "炎の試練=火焰试炼\n", encoding="utf-8"
            )
            queue = root / "queue.jsonl"
            source = "火焰试炼"
            rows = MODULE.OrderedDict(
                [
                    (
                        MODULE.source_id(source),
                        {
                            "id": MODULE.source_id(source),
                            "source": source,
                            "target": "",
                            "status": "pending",
                            "notes": ["downloaded-textasset:mas_event_1"],
                        },
                    )
                ]
            )
            MODULE.atomic_write_queue(queue, rows)

            result = MODULE.run_once(game_root, queue)

            self.assertEqual(result["removedLocalizedEchoCount"], 1)
            self.assertEqual(result["queueRowCount"], 0)
            self.assertEqual(result["pendingQueueCount"], 0)
            self.assertEqual(len(MODULE.load_queue(queue)), 0)

    def test_luna_worker_command_uses_explicit_model_worker_inputs(self) -> None:
        command = MODULE.build_luna_worker_command(
            python_executable=Path("python.exe"),
            worker_script=Path("worker.py"),
            game_root=Path("game"),
            queue_path=Path("queue.jsonl"),
            codex_cli=Path("codex.exe"),
        )
        self.assertEqual(command[0:2], ["python.exe", "worker.py"])
        self.assertIn("--game-root", command)
        self.assertIn("--queue", command)
        self.assertIn("--codex-cli", command)
        self.assertEqual(
            command[-6:],
            [
                "--batch-size",
                "100",
                "--batch-character-limit",
                "12000",
                "--allow-concurrent",
                "--skip-story-build",
            ],
        )

    def test_texture_scanner_command_uses_game_data_directory(self) -> None:
        command = MODULE.build_texture_scan_command(
            python_executable=Path("python.exe"),
            scanner_script=Path("scanner.py"),
            game_root=Path("game"),
        )
        self.assertEqual(command[0:2], ["python.exe", "scanner.py"])
        self.assertEqual(command[2], "--game-data")
        self.assertEqual(
            Path(command[3]),
            Path("game") / MODULE.GAME_DATA_NAME,
        )

    def test_texture_scanner_command_can_exclude_active_session_overlay(self) -> None:
        command = MODULE.build_texture_scan_command(
            python_executable=Path("python.exe"),
            scanner_script=Path("scanner.py"),
            game_root=Path("game"),
            session_state=Path("sessions") / "active" / "state.json",
        )

        self.assertEqual(
            command[-2:],
            [
                "--session-state",
                str(Path("sessions") / "active" / "state.json"),
            ],
        )

    def test_active_resource_session_must_belong_to_game_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root = root / "game"
            game_root.mkdir()
            local_app_data = root / "local"
            session_root = (
                local_app_data
                / "CodexTools"
                / "dotabyss-localization"
                / "sessions"
            )
            active = session_root / "active" / "state.json"
            active.parent.mkdir(parents=True)
            active.write_text(
                json.dumps(
                    {
                        "status": "armed",
                        "entries": [
                            {
                                "target": str(
                                    game_root
                                    / MODULE.GAME_DATA_NAME
                                    / "resources.assets"
                                )
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with mock.patch.dict(
                os.environ,
                {"LOCALAPPDATA": str(local_app_data)},
            ):
                found = MODULE.find_active_resource_session_state(game_root)

            self.assertEqual(found, active)

    def test_changed_resource_scan_triggers_texture_audit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, _, _ = self.make_layout(root)
            cache_file = (
                game_root
                / MODULE.GAME_DATA_NAME
                / "Caches"
                / "bundle"
                / "__data"
            )
            cache_file.parent.mkdir(parents=True)
            cache_file.write_bytes(b"test")
            queue = root / "queue.jsonl"
            state = root / "resource-state.json"
            scanner = root / "scanner.py"
            scanner.write_text("# fixture\n", encoding="utf-8")
            details = {
                "unityBundleCount": 1,
                "narrativeTextAssetCount": 0,
                "visibleUiSourceCount": 0,
                "discoveredSourceCount": 0,
                "parseFailureCount": 0,
            }
            texture_status = {
                "candidateCount": 2,
                "failureCount": 0,
            }

            with (
                mock.patch.object(
                    MODULE,
                    "discover_downloaded_story_sources",
                    return_value=(MODULE.OrderedDict(), details),
                ),
                mock.patch.object(
                    MODULE,
                    "run_texture_candidate_scan",
                    return_value=texture_status,
                ) as texture_scan,
            ):
                first = MODULE.run_once(
                    game_root,
                    queue,
                    resource_state_path=state,
                    scan_downloaded_resources=True,
                    scan_downloaded_textures=True,
                    texture_scanner_path=scanner,
                )
                second = MODULE.run_once(
                    game_root,
                    queue,
                    resource_state_path=state,
                    scan_downloaded_resources=True,
                    scan_downloaded_textures=True,
                    texture_scanner_path=scanner,
                )

            self.assertEqual(first["textureScan"]["status"], "completed")
            self.assertEqual(first["textureScan"]["candidateCount"], 2)
            self.assertEqual(second["textureScan"]["status"], "not-run")
            self.assertEqual(texture_scan.call_count, 1)

    def test_texture_audit_failure_does_not_stop_live_text_scan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_root, _, _ = self.make_layout(root)
            cache_file = (
                game_root
                / MODULE.GAME_DATA_NAME
                / "Caches"
                / "bundle"
                / "__data"
            )
            cache_file.parent.mkdir(parents=True)
            cache_file.write_bytes(b"test")
            queue = root / "queue.jsonl"
            state = root / "resource-state.json"
            scanner = root / "scanner.py"
            scanner.write_text("# fixture\n", encoding="utf-8")
            discovered = MODULE.OrderedDict(
                [("新しい物語", ["downloaded-textasset:mas_event_2"])]
            )
            details = {
                "unityBundleCount": 1,
                "narrativeTextAssetCount": 1,
                "visibleUiSourceCount": 0,
                "discoveredSourceCount": 1,
                "parseFailureCount": 0,
            }

            with (
                mock.patch.object(
                    MODULE,
                    "discover_downloaded_story_sources",
                    return_value=(discovered, details),
                ),
                mock.patch.object(
                    MODULE,
                    "run_texture_candidate_scan",
                    side_effect=RuntimeError("fixture failure"),
                ),
            ):
                result = MODULE.run_once(
                    game_root,
                    queue,
                    resource_state_path=state,
                    scan_downloaded_resources=True,
                    scan_downloaded_textures=True,
                    texture_scanner_path=scanner,
                )

            self.assertEqual(result["addedDownloadedResourceCount"], 1)
            self.assertEqual(result["textureScan"]["status"], "failed")
            self.assertEqual(result["pendingQueueCount"], 1)


    def test_runtime_watcher_allows_eight_luna_workers(self) -> None:
        source = Path(MODULE.__file__).read_text(encoding="utf-8")

        self.assertIn("1 <= args.luna_concurrency <= 8", source)
        self.assertIn("--luna-concurrency must be between 1 and 8", source)


if __name__ == "__main__":
    unittest.main()
