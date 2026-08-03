from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "patch_texture_assets.py"
)
SPEC = importlib.util.spec_from_file_location("patch_texture_assets", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class TextureSourceRebaseTests(unittest.TestCase):
    def make_operation(self, source: Path) -> dict:
        return {
            "sourcePng": str(source),
            "localizedPng": str(source),
            "pathId": 7,
            "name": "fixture",
            "width": 4,
            "height": 4,
        }

    def test_identical_target_pixels_allow_container_rebase(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            expected = Image.new("RGBA", (4, 4), (10, 20, 30, 255))
            expected.save(source)
            data = SimpleNamespace(image=expected.copy())

            with mock.patch.object(
                MODULE,
                "find_texture_object",
                return_value=(object(), data),
            ):
                comparisons = MODULE.validate_rebased_texture_sources(
                    object(),
                    [self.make_operation(source)],
                )

            self.assertEqual(len(comparisons), 1)
            self.assertEqual(
                comparisons[0]["sourceError"]["meanAbsoluteError"],
                [0.0, 0.0, 0.0, 0.0],
            )
            self.assertEqual(comparisons[0]["matchedBaseline"], "source")

    def test_already_localized_pixels_allow_container_rebase(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.png"
            localized = root / "localized.png"
            Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(source)
            expected = Image.new("RGBA", (4, 4), (40, 50, 60, 255))
            expected.save(localized)
            operation = self.make_operation(source)
            operation["localizedPng"] = str(localized)
            data = SimpleNamespace(image=expected.copy())

            with mock.patch.object(
                MODULE,
                "find_texture_object",
                return_value=(object(), data),
            ):
                comparisons = MODULE.validate_rebased_texture_sources(
                    object(),
                    [operation],
                )

            self.assertEqual(
                comparisons[0]["matchedBaseline"],
                "already-localized",
            )

    def test_small_lossy_gpu_texture_error_is_accepted(self) -> None:
        error = {
            "meanAbsoluteError": [0.4, 0.2, 0.5, 0.4],
            "rootMeanSquareError": [0.9, 0.8, 1.0, 1.1],
        }
        self.assertTrue(MODULE.within_localized_texture_tolerance(error))

    def test_large_gpu_texture_error_is_rejected(self) -> None:
        error = {
            "meanAbsoluteError": [6.0, 0.0, 0.0, 0.0],
            "rootMeanSquareError": [10.0, 0.0, 0.0, 0.0],
        }
        self.assertFalse(MODULE.within_localized_texture_tolerance(error))

    def test_changed_target_pixels_require_fresh_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(source)
            localized = Path(directory) / "localized.png"
            Image.new("RGBA", (4, 4), (40, 50, 60, 255)).save(localized)
            changed = Image.new("RGBA", (4, 4), (11, 20, 30, 255))
            data = SimpleNamespace(image=changed)
            operation = self.make_operation(source)
            operation["localizedPng"] = str(localized)

            with mock.patch.object(
                MODULE,
                "find_texture_object",
                return_value=(object(), data),
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "Texture source pixels changed",
                ):
                    MODULE.validate_rebased_texture_sources(
                        object(),
                        [operation],
                    )


if __name__ == "__main__":
    unittest.main()
