from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import unittest

import msgpack


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("patch_master", ROOT / "scripts" / "patch_master.py")
assert SPEC and SPEC.loader
PATCH_MASTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PATCH_MASTER)


class PatchMasterTests(unittest.TestCase):
    def test_build_changes_only_selected_field(self) -> None:
        source = {
            "m_characters": [[1, "ウィステリア"]],
            "unrelated": [[99, "保持"]],
        }
        source_bytes = msgpack.packb(source, use_bin_type=True)
        translations = {
            "schemaVersion": 1,
            "locale": "zh-CN",
            "scope": "test",
            "entries": [
                {
                    "id": "name",
                    "path": ["m_characters", 0, 1],
                    "source": "ウィステリア",
                    "target": "薇斯特莉娅",
                    "runtime": True,
                },
                {
                    "id": "runtime-only",
                    "path": None,
                    "source": "スタンス",
                    "target": "站位",
                    "runtime": True,
                },
            ],
        }

        patched_bytes, report = PATCH_MASTER.build_patched(source_bytes, translations)
        patched = msgpack.unpackb(patched_bytes, raw=False, strict_map_key=False)

        self.assertEqual("薇斯特莉娅", patched["m_characters"][0][1])
        self.assertEqual(source["unrelated"], patched["unrelated"])
        self.assertEqual(1, report["changedEntryCount"])
        self.assertEqual(1, report["runtimeOnlyEntryCount"])
        self.assertTrue(report["roundtripMatchesSource"])

    def test_source_mismatch_stops_build(self) -> None:
        source_bytes = msgpack.packb({"m_characters": [[1, "新名字"]]}, use_bin_type=True)
        translations = {
            "schemaVersion": 1,
            "entries": [
                {
                    "id": "name",
                    "path": ["m_characters", 0, 1],
                    "source": "旧名字",
                    "target": "译名",
                }
            ],
        }

        with self.assertRaisesRegex(ValueError, "source mismatch"):
            PATCH_MASTER.build_patched(source_bytes, translations)


if __name__ == "__main__":
    unittest.main()
