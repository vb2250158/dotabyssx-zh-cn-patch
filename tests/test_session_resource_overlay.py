from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "session_resource_overlay.py"
)
SPEC = importlib.util.spec_from_file_location("session_resource_overlay", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class SessionResourceOverlayTests(unittest.TestCase):
    def test_default_entries_include_downloaded_story_textassets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "client-mod"
            build = project / "build"
            game = root / "game"
            local_low = root / "local-low"
            relative = Path("aa") / "bb" / "__data"
            story_overlay = build / "story-textassets" / relative
            story_overlay.parent.mkdir(parents=True)
            story_overlay.write_bytes(b"localized-story")
            (build / "master-data.zh-CN.dat").write_bytes(b"master")
            (build / "runtime-assets-report.json").write_text(
                '{"bundles":[]}\n',
                encoding="utf-8",
            )
            (build / "texture-assets-report.json").write_text(
                '{"files":[]}\n',
                encoding="utf-8",
            )
            (build / "story-textassets-report.json").write_text(
                json.dumps(
                    {
                        "bundles": [
                            {
                                "relativePath": relative.as_posix(),
                                "patchedSha256": MODULE.sha256_file(story_overlay),
                            }
                        ]
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            entries, allowed_roots = MODULE.build_default_entries(
                project_root=project,
                game_root=game,
                local_low_root=local_low,
            )

            story = next(
                entry for entry in entries if entry.layer == "story-textassets"
            )
            self.assertEqual(
                story.target,
                game / "ドットアビスX_Data" / "Caches" / relative,
            )
            self.assertEqual(story.overlay, story_overlay)
            self.assertIn(game / "ドットアビスX_Data", allowed_roots)

    def test_existing_cache_is_backed_up_once_and_restored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "game" / "Caches" / "bundle" / "__data"
            first_overlay = root / "build" / "runtime" / "__data"
            final_overlay = root / "build" / "texture" / "__data"
            target.parent.mkdir(parents=True)
            first_overlay.parent.mkdir(parents=True)
            final_overlay.parent.mkdir(parents=True)
            target.write_bytes(b"official-cache-before-session")
            first_overlay.write_bytes(b"runtime-localized")
            final_overlay.write_bytes(b"runtime-and-texture-localized")

            entries = MODULE.deduplicate_entries(
                [
                    MODULE.OverlayEntry(target, first_overlay, "runtime"),
                    MODULE.OverlayEntry(target, final_overlay, "texture"),
                ]
            )
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].overlay, final_overlay)

            state_path = MODULE.apply_session_overlay(
                entries=entries,
                state_root=root / "sessions",
                allowed_roots=[root / "game"],
                session_id="test-existing",
            )
            self.assertEqual(target.read_bytes(), b"runtime-and-texture-localized")

            state = MODULE.load_state(state_path)
            self.assertEqual(len(state["entries"]), 1)
            self.assertTrue(state["entries"][0]["hadOriginal"])

            result = MODULE.restore_session_overlay(
                state_path=state_path,
                allowed_roots=[root / "game"],
            )
            self.assertEqual(result["status"], "restored")
            self.assertEqual(target.read_bytes(), b"official-cache-before-session")

    def test_file_absent_before_session_is_removed_on_restore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "game" / "Caches" / "new" / "__data"
            overlay = root / "build" / "__data"
            overlay.parent.mkdir(parents=True)
            overlay.write_bytes(b"localized")

            state_path = MODULE.apply_session_overlay(
                entries=[MODULE.OverlayEntry(target, overlay, "runtime")],
                state_root=root / "sessions",
                allowed_roots=[root / "game"],
                session_id="test-absent",
            )
            self.assertTrue(target.exists())
            MODULE.restore_session_overlay(
                state_path=state_path,
                allowed_roots=[root / "game"],
            )
            self.assertFalse(target.exists())

    def test_external_change_during_game_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "game" / "resources.assets"
            overlay = root / "build" / "resources.assets"
            target.parent.mkdir(parents=True)
            overlay.parent.mkdir(parents=True)
            target.write_bytes(b"official-before-session")
            overlay.write_bytes(b"localized")

            state_path = MODULE.apply_session_overlay(
                entries=[MODULE.OverlayEntry(target, overlay, "texture")],
                state_root=root / "sessions",
                allowed_roots=[root / "game"],
                session_id="test-conflict",
            )
            target.write_bytes(b"official-update-during-session")
            result = MODULE.restore_session_overlay(
                state_path=state_path,
                allowed_roots=[root / "game"],
            )
            self.assertEqual(result["status"], "restored_with_conflicts")
            self.assertEqual(target.read_bytes(), b"official-update-during-session")
            self.assertEqual(result["conflictCount"], 1)

    def test_target_already_restored_by_game_is_not_a_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "game" / "resources.assets"
            overlay = root / "build" / "resources.assets"
            target.parent.mkdir(parents=True)
            overlay.parent.mkdir(parents=True)
            target.write_bytes(b"official-before-session")
            overlay.write_bytes(b"localized")

            state_path = MODULE.apply_session_overlay(
                entries=[MODULE.OverlayEntry(target, overlay, "texture")],
                state_root=root / "sessions",
                allowed_roots=[root / "game"],
                session_id="test-already-restored",
            )
            target.write_bytes(b"official-before-session")
            result = MODULE.restore_session_overlay(
                state_path=state_path,
                allowed_roots=[root / "game"],
            )
            self.assertEqual(result["status"], "restored")
            self.assertEqual(result["conflictCount"], 0)
            self.assertEqual(target.read_bytes(), b"official-before-session")

    def test_restore_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "game" / "cache.bin"
            overlay = root / "build" / "cache.bin"
            target.parent.mkdir(parents=True)
            overlay.parent.mkdir(parents=True)
            target.write_bytes(b"official")
            overlay.write_bytes(b"localized")

            state_path = MODULE.apply_session_overlay(
                entries=[MODULE.OverlayEntry(target, overlay, "runtime")],
                state_root=root / "sessions",
                allowed_roots=[root / "game"],
                session_id="test-idempotent",
            )
            first = MODULE.restore_session_overlay(
                state_path=state_path,
                allowed_roots=[root / "game"],
            )
            second = MODULE.restore_session_overlay(
                state_path=state_path,
                allowed_roots=[root / "game"],
            )
            self.assertEqual(first["status"], "restored")
            self.assertEqual(second["status"], "restored")
            self.assertEqual(target.read_bytes(), b"official")

    def test_target_outside_allowed_roots_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "outside" / "file.bin"
            overlay = root / "build" / "file.bin"
            overlay.parent.mkdir(parents=True)
            overlay.write_bytes(b"localized")
            with self.assertRaisesRegex(ValueError, "outside allowed roots"):
                MODULE.apply_session_overlay(
                    entries=[MODULE.OverlayEntry(outside, overlay, "runtime")],
                    state_root=root / "sessions",
                    allowed_roots=[root / "game"],
                    session_id="test-scope",
                )


if __name__ == "__main__":
    unittest.main()
