from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections import OrderedDict
from pathlib import Path


TOKEN_RE = re.compile(
    r"\{[^{}\r\n]+\}"
    r"|</?[A-Za-z][A-Za-z0-9-]*(?:\s*=[^<>]+|\s+[^<>]*)?>"
    r"|</>"
)
TYPEWRITER_ALPHA_RE = re.compile(r"<alpha\s*=", re.IGNORECASE)
SINGLE_KANA_RE = re.compile(r"^[\u3040-\u30ff]$")


def find_unescaped_separator(value: str) -> int:
    for index, character in enumerate(value):
        if character != "=":
            continue
        slash_count = 0
        cursor = index - 1
        while cursor >= 0 and value[cursor] == "\\":
            slash_count += 1
            cursor -= 1
        if slash_count % 2 == 0:
            return index
    return -1


def unescape(value: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(value):
        character = value[index]
        if character != "\\" or index + 1 >= len(value):
            result.append(character)
            index += 1
            continue
        escaped = value[index + 1]
        result.append(
            {
                "n": "\n",
                "r": "\r",
                "=": "=",
                "\\": "\\",
            }.get(escaped, escaped)
        )
        index += 2
    return "".join(result)


def escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("=", "\\=")
    )


def validate_pair(source: str, target: str) -> None:
    if not source or not target:
        raise ValueError("source and target must both be non-empty")
    if sorted(TOKEN_RE.findall(source)) != sorted(TOKEN_RE.findall(target)):
        raise ValueError("placeholder or rich-text tag mismatch")
    source_breaks = len(re.findall(r"\r\n|\r|\n", source))
    target_breaks = len(re.findall(r"\r\n|\r|\n", target))
    if source_breaks != target_breaks:
        raise ValueError("line-break count mismatch")


def is_transient_runtime_source(source: str, source_pool: list[str]) -> bool:
    """Return whether a captured source is only an intermediate typewriter frame."""
    if TYPEWRITER_ALPHA_RE.search(source):
        return True
    if SINGLE_KANA_RE.fullmatch(source.strip()):
        return True

    core = source.rstrip("\r\n")
    if core == source or not core:
        return False

    for candidate in source_pool:
        if candidate == source:
            continue
        candidate_core = candidate.rstrip("\r\n")
        if len(candidate_core) > len(core) and candidate_core.startswith(core):
            return True
    return False


def sanitize_runtime_mappings(
    mappings: OrderedDict[str, str],
    *,
    preserve_sources: set[str] | None = None,
) -> tuple[OrderedDict[str, str], int]:
    sources = list(mappings)
    preserved = preserve_sources or set()
    sanitized: OrderedDict[str, str] = OrderedDict()
    removed = 0
    for source, target in mappings.items():
        if (
            source not in preserved
            and is_transient_runtime_source(source, sources)
        ):
            removed += 1
            continue
        sanitized[source] = target
    return sanitized, removed


def load_dictionary(path: Path) -> tuple[list[str], OrderedDict[str, str]]:
    comments: list[str] = []
    mappings: OrderedDict[str, str] = OrderedDict()
    if not path.exists():
        return comments, mappings
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not raw_line or raw_line.startswith("#"):
            comments.append(raw_line)
            continue
        separator = find_unescaped_separator(raw_line)
        if separator <= 0:
            raise ValueError(f"{path}:{line_number}: invalid dictionary line")
        source = unescape(raw_line[:separator])
        target = unescape(raw_line[separator + 1 :])
        validate_pair(source, target)
        mappings[source] = target
    return comments, mappings


def load_jsonl(path: Path) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("status") not in (None, "reviewed"):
            raise ValueError(f"{path}:{line_number}: row is not reviewed")
        source = str(row.get("source") or "")
        target = str(row.get("target") or "")
        validate_pair(source, target)
        pairs.append((source, target))
    return pairs


def atomic_write(path: Path, text: str, create_backup: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if create_backup and path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        prefix=path.name + ".",
        suffix=".tmp",
        delete=False,
    ) as stream:
        stream.write(text)
        temporary_path = Path(stream.name)
    try:
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Atomically update the hot-reloaded Dot Abyss X live dictionary."
    )
    parser.add_argument("--dictionary", type=Path, required=True)
    parser.add_argument("--source")
    parser.add_argument("--target")
    parser.add_argument("--jsonl", type=Path)
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()

    if args.jsonl is None and (args.source is None or args.target is None):
        parser.error("provide either --jsonl or both --source and --target")
    if args.jsonl is not None and (args.source is not None or args.target is not None):
        parser.error("--jsonl cannot be combined with --source/--target")

    comments, mappings = load_dictionary(args.dictionary)
    pairs = (
        load_jsonl(args.jsonl)
        if args.jsonl is not None
        else [(str(args.source), str(args.target))]
    )
    for source, target in pairs:
        validate_pair(source, target)
        mappings[source] = target
    mappings, removed_transient_count = sanitize_runtime_mappings(mappings)

    if not comments:
        comments = [
            "# Live translation overrides.",
            "# Saved atomically; the running game hot-reloads this file.",
        ]
    lines = comments + [f"{escape(source)}={escape(target)}" for source, target in mappings.items()]
    text = "\n".join(lines).rstrip() + "\n"
    atomic_write(args.dictionary, text, create_backup=not args.no_backup)
    print(
        json.dumps(
            {
                "dictionary": str(args.dictionary.resolve()),
                "mappingCount": len(mappings),
                "updatedCount": len(pairs),
                "removedTransientCount": removed_transient_count,
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest().upper(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
