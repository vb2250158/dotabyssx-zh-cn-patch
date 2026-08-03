from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import update_live_dictionary as live_dictionary
import watch_runtime_translation as watcher


KANA_RE = re.compile(
    r"[\u3041-\u3096\u30a1-\u30fa\u30fc\uff66-\uff9d]"
)
REPLACEMENT_GLYPHS = frozenset({"\ufffd", "\u25a1", "\u25af"})
DEFAULT_QUEUE = (
    Path(__file__).resolve().parents[2]
    / "translation-work"
    / "runtime-live"
    / "queue.jsonl"
)


def issue(
    issues: list[dict[str, str]],
    code: str,
    row: dict[str, Any],
    detail: str,
) -> None:
    issues.append(
        {
            "code": code,
            "id": str(row.get("id") or ""),
            "source": str(row.get("source") or "")[:500],
            "detail": detail[:1000],
        }
    )


def load_translation_mappings(dictionary_path: Path) -> dict[str, str]:
    if dictionary_path.is_dir():
        return watcher.load_known_translations(dictionary_path)
    return watcher.parse_dictionary_permissive(dictionary_path)


def audit(queue_path: Path, dictionary_path: Path) -> dict[str, Any]:
    rows = watcher.load_queue(queue_path)
    live = load_translation_mappings(dictionary_path)
    counts: Counter[str] = Counter()
    note_counts: Counter[str] = Counter()
    issues: list[dict[str, str]] = []
    reviewed_rows: list[dict[str, Any]] = []

    for row_id, row in rows.items():
        status = str(row.get("status") or "pending")
        counts[status] += 1
        for note in row.get("notes", []):
            note_text = str(note)
            category = note_text.split(":", 1)[0]
            note_counts[category] += 1

        source = str(row.get("source") or "")
        target = str(row.get("target") or "")
        if row_id != watcher.source_id(source):
            issue(
                issues,
                "invalid-id",
                row,
                "row id does not match the source hash",
            )
        if status not in {"pending", "translating", "reviewed"}:
            issue(issues, "invalid-status", row, f"unexpected status: {status}")
        if status != "reviewed":
            continue

        reviewed_rows.append(row)
        try:
            live_dictionary.validate_pair(source, target)
        except Exception as exc:
            issue(issues, "reviewed-validation", row, str(exc))
        visible_target = live_dictionary.TOKEN_RE.sub("", target)
        if KANA_RE.search(visible_target):
            issue(issues, "target-kana", row, "target still contains kana")
        found_replacements = sorted(set(target) & REPLACEMENT_GLYPHS)
        if found_replacements:
            issue(
                issues,
                "target-replacement-glyph",
                row,
                "target contains replacement glyph(s): "
                + "".join(found_replacements),
            )
        if source == target and KANA_RE.search(source):
            issue(
                issues,
                "target-untranslated",
                row,
                "kana source and target are identical",
            )

    missing_live = 0
    mismatched_live = 0
    excluded_transient_reviewed = 0
    source_pool = [
        str(row.get("source") or "") for row in rows.values()
    ]
    for row in reviewed_rows:
        source = str(row.get("source") or "")
        target = str(row.get("target") or "")
        if watcher.is_transient_queue_row(row, source_pool):
            excluded_transient_reviewed += 1
            continue
        live_target = live.get(source)
        if live_target is None:
            missing_live += 1
            issue(
                issues,
                "live-missing-reviewed",
                row,
                "reviewed source is absent from the live dictionary",
            )
        elif live_target != target:
            mismatched_live += 1
            issue(
                issues,
                "live-mismatch-reviewed",
                row,
                "live dictionary target differs from the reviewed target",
            )

    normalized_counts = {
        status: counts.get(status, 0)
        for status in ("reviewed", "pending", "translating")
    }
    other_status_count = sum(
        count
        for status, count in counts.items()
        if status not in normalized_counts
    )
    complete = (
        normalized_counts["pending"] == 0
        and normalized_counts["translating"] == 0
        and other_status_count == 0
        and not issues
    )
    return {
        "schemaVersion": 1,
        "complete": complete,
        "queuePath": str(queue_path),
        "dictionaryPath": str(dictionary_path),
        "counts": {
            "total": len(rows),
            **normalized_counts,
            "other": other_status_count,
        },
        "sourceCategories": dict(sorted(note_counts.items())),
        "liveDictionary": {
            "mappingCount": len(live),
            "missingReviewed": missing_live,
            "mismatchedReviewed": mismatched_live,
            "excludedTransientReviewed": excluded_transient_reviewed,
        },
        "issueCount": len(issues),
        "issues": issues,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Audit Dot Abyss X translation completion, structural validity, "
            "Japanese residue, replacement glyphs, and live-dictionary sync."
        )
    )
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument(
        "--dictionary",
        "--live-dictionary",
        dest="dictionary",
        type=Path,
        required=True,
        help=(
            "Translation Text directory or one live dictionary file. "
            "A directory audit combines every installed *.txt dictionary."
        ),
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()

    report = audit(args.queue, args.dictionary)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True, indent=2))
    if args.require_complete and not report["complete"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
