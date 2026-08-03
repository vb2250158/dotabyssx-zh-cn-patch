from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import watch_runtime_translation as watcher


def load_installed_mappings(path: Path) -> dict[str, str]:
    if path.is_dir():
        return watcher.load_known_translations(path)
    return watcher.parse_dictionary_permissive(path)


def atomic_write_json(
    path: Path,
    payload: dict[str, Any],
    *,
    retry_attempts: int = 8,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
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
        temporary = Path(stream.name)
    try:
        for attempt in range(max(1, retry_attempts)):
            try:
                os.replace(temporary, path)
                break
            except OSError:
                if attempt + 1 >= max(1, retry_attempts):
                    raise
                time.sleep(min(0.1 * (2**attempt), 1.0))
    finally:
        if temporary.exists():
            temporary.unlink()


def audit_coverage(
    game_root: Path,
    queue_path: Path,
    dictionary_path: Path,
    *,
    sample_limit: int = 200,
    enqueue_missing: bool = False,
) -> dict[str, Any]:
    discovered, scan = watcher.discover_downloaded_story_sources(game_root)
    installed = load_installed_mappings(dictionary_path)
    added_to_queue = 0
    if enqueue_missing:
        with watcher.queue_write_lock(queue_path):
            queue_rows = watcher.load_queue(queue_path)
            added_to_queue = watcher.add_pending_sources(
                queue_rows,
                installed,
                discovered,
                datetime.now(timezone.utc).isoformat(),
            )
            if added_to_queue:
                watcher.atomic_write_queue(queue_path, queue_rows)
    else:
        queue_rows = watcher.load_queue(queue_path)
    queue_by_source = {
        str(row.get("source") or ""): row
        for row in queue_rows.values()
        if row.get("source")
    }
    installed_targets = set(installed.values())

    counts = {
        "discovered": len(discovered),
        "installed": 0,
        "localizedEcho": 0,
        "reviewedQueueOnly": 0,
        "pending": 0,
        "translating": 0,
        "missing": 0,
        "mismatchedInstalled": 0,
    }
    missing_sources: list[str] = []
    untranslated_sources: list[str] = []
    mismatched_sources: list[str] = []
    reviewed_queue_only: list[str] = []

    for source in discovered:
        row = queue_by_source.get(source)
        installed_target = installed.get(source)
        if installed_target:
            counts["installed"] += 1
            if (
                row is not None
                and row.get("status") == "reviewed"
                and row.get("target")
                and str(row["target"]) != installed_target
            ):
                counts["mismatchedInstalled"] += 1
                mismatched_sources.append(source)
            continue
        if source in installed_targets:
            counts["localizedEcho"] += 1
            continue

        if row is None:
            counts["missing"] += 1
            missing_sources.append(source)
            untranslated_sources.append(source)
            continue

        status = str(row.get("status") or "pending")
        if status == "reviewed" and row.get("target"):
            counts["reviewedQueueOnly"] += 1
            reviewed_queue_only.append(source)
        elif status == "translating":
            counts["translating"] += 1
        else:
            counts["pending"] += 1
        untranslated_sources.append(source)

    parse_failures = int(scan.get("parseFailureCount", 0))
    complete = (
        parse_failures == 0
        and counts["missing"] == 0
        and counts["reviewedQueueOnly"] == 0
        and counts["pending"] == 0
        and counts["translating"] == 0
        and counts["mismatchedInstalled"] == 0
    )
    return {
        "schemaVersion": 1,
        "complete": complete,
        "gameRoot": str(game_root.resolve()),
        "queuePath": str(queue_path.resolve()),
        "dictionaryPath": str(dictionary_path.resolve()),
        "scan": scan,
        "counts": counts,
        "addedToQueue": added_to_queue,
        "sampleLimit": sample_limit,
        "missingSources": missing_sources[:sample_limit],
        "untranslatedSources": untranslated_sources[:sample_limit],
        "reviewedQueueOnlySources": reviewed_queue_only[:sample_limit],
        "mismatchedInstalledSources": mismatched_sources[:sample_limit],
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Re-scan every downloaded UnityFS resource and prove that each "
            "discovered Japanese display string is installed or accounted for "
            "by the translation queue."
        )
    )
    parser.add_argument("--game-root", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--dictionary", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--sample-limit", type=int, default=200)
    parser.add_argument(
        "--enqueue-missing",
        action="store_true",
        help=(
            "Atomically add every genuinely missing downloaded source to the "
            "translation queue while excluding installed translation echoes."
        ),
    )
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    if args.sample_limit < 1:
        parser.error("--sample-limit must be at least 1")

    result = audit_coverage(
        args.game_root,
        args.queue,
        args.dictionary,
        sample_limit=args.sample_limit,
        enqueue_missing=args.enqueue_missing,
    )
    if args.output:
        atomic_write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if args.require_complete and not result["complete"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
