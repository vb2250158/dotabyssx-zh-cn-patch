from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def encode(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace("=", "\\=")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate an XUnity manual translation file.")
    parser.add_argument("--translations", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    payload = json.loads(args.translations.read_text(encoding="utf-8"))
    pairs: dict[str, str] = {}
    for entry in payload["entries"]:
        if not entry.get("runtime"):
            continue
        source = entry["source"]
        target = entry["target"]
        if source == target:
            continue
        previous = pairs.get(source)
        if previous is not None and previous != target:
            raise ValueError(f"Conflicting runtime translations for {source!r}.")
        pairs[source] = target

    lines = [
        "# Generated from the selected offline zh-CN translation package.",
        "# Offline manual translations only; no machine-translation endpoint is required.",
        "#set exe ドットアビスX",
    ]
    lines.extend(f"{encode(source)}={encode(target)}" for source, target in pairs.items())

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {len(pairs)} runtime translations to {args.output}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
