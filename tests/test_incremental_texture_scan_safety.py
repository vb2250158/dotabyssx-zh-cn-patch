from __future__ import annotations

import ast
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "translation-work"
    / "scripts"
    / "scan_incremental_texture_candidates.py"
)


class IncrementalTextureScanSafetyTests(unittest.TestCase):
    def test_known_location_does_not_bypass_current_image_hash(self) -> None:
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        main = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "main"
        )
        source = ast.get_source_segment(
            SCRIPT.read_text(encoding="utf-8"),
            main,
        )
        self.assertIsNotNone(source)
        self.assertNotIn("if location in known_locations", source)
        self.assertIn("if png_sha in known_hashes", source)

    def test_output_name_is_content_addressed_for_updated_textures(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('f"{token}__{png_sha[:12]}__{obj.path_id}__', source)

    def test_active_session_overlay_hashes_are_scoped_to_game_data(self) -> None:
        fake_unitypy = types.SimpleNamespace()
        with mock.patch.dict(sys.modules, {"UnityPy": fake_unitypy}):
            spec = importlib.util.spec_from_file_location(
                "scan_incremental_texture_candidates",
                SCRIPT,
            )
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game_data = root / "game" / "Data"
            game_data.mkdir(parents=True)
            state_path = root / "state.json"
            inside = game_data / "resources.assets"
            outside = root / "other" / "resources.assets"
            state_path.write_text(
                json.dumps(
                    {
                        "status": "armed",
                        "entries": [
                            {
                                "target": str(inside),
                                "status": "applied",
                                "appliedSha256": "AA",
                            },
                            {
                                "target": str(outside),
                                "status": "applied",
                                "appliedSha256": "BB",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            overlays = module.active_session_overlay_hashes(
                state_path,
                game_data,
            )

        self.assertEqual(overlays, {"resources.assets": "aa"})


if __name__ == "__main__":
    unittest.main()
