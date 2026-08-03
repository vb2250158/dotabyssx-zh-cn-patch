from __future__ import annotations

import importlib.util
import json
import sys
from collections import OrderedDict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "audit_downloaded_resource_coverage.py"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location(
    "audit_downloaded_resource_coverage",
    SCRIPT,
)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def write_queue(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            for row in rows
        ),
        encoding="utf-8",
    )


def test_audit_distinguishes_installed_pending_and_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    queue = tmp_path / "queue.jsonl"
    dictionary = tmp_path / "Text"
    dictionary.mkdir()
    (dictionary / "main.txt").write_text(
        "既知の文=已知文本\n审校済み=已审校\n",
        encoding="utf-8",
    )
    write_queue(
        queue,
        [
            {
                "id": MODULE.watcher.source_id("审校済み"),
                "source": "审校済み",
                "target": "已审校",
                "status": "reviewed",
            },
            {
                "id": MODULE.watcher.source_id("翻訳待ち"),
                "source": "翻訳待ち",
                "target": "",
                "status": "pending",
            },
        ],
    )
    discovered = OrderedDict(
        (
            source,
            ["downloaded-textasset:fixture"],
        )
        for source in (
            "既知の文",
            "已知文本",
            "审校済み",
            "翻訳待ち",
            "未登録",
        )
    )
    monkeypatch.setattr(
        MODULE.watcher,
        "discover_downloaded_story_sources",
        lambda game_root: (
            discovered,
            {
                "unityBundleCount": 1,
                "narrativeTextAssetCount": 1,
                "visibleUiSourceCount": 0,
                "discoveredSourceCount": 5,
                "parseFailureCount": 0,
            },
        ),
    )

    result = MODULE.audit_coverage(
        tmp_path,
        queue,
        dictionary,
    )

    assert result["complete"] is False
    assert result["counts"] == {
        "discovered": 5,
        "installed": 2,
        "localizedEcho": 1,
        "reviewedQueueOnly": 0,
        "pending": 1,
        "translating": 0,
        "missing": 1,
        "mismatchedInstalled": 0,
    }
    assert result["missingSources"] == ["未登録"]
    assert result["untranslatedSources"] == ["翻訳待ち", "未登録"]


def test_audit_is_complete_only_when_every_source_is_installed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    queue = tmp_path / "queue.jsonl"
    dictionary = tmp_path / "Text"
    dictionary.mkdir()
    (dictionary / "main.txt").write_text(
        "一つ=一个\n二つ=两个\n",
        encoding="utf-8",
    )
    write_queue(queue, [])
    discovered = OrderedDict(
        (source, ["downloaded-ui:fixture"])
        for source in ("一つ", "二つ")
    )
    monkeypatch.setattr(
        MODULE.watcher,
        "discover_downloaded_story_sources",
        lambda game_root: (
            discovered,
            {
                "unityBundleCount": 1,
                "narrativeTextAssetCount": 0,
                "visibleUiSourceCount": 2,
                "discoveredSourceCount": 2,
                "parseFailureCount": 0,
            },
        ),
    )

    result = MODULE.audit_coverage(
        tmp_path,
        queue,
        dictionary,
    )

    assert result["complete"] is True
    assert result["counts"]["installed"] == 2
    assert result["untranslatedSources"] == []


def test_audit_can_enqueue_only_genuine_missing_sources(
    tmp_path: Path,
    monkeypatch,
) -> None:
    queue = tmp_path / "queue.jsonl"
    dictionary = tmp_path / "Text"
    dictionary.mkdir()
    (dictionary / "main.txt").write_text(
        "既知の文=已知文本\n",
        encoding="utf-8",
    )
    write_queue(queue, [])
    discovered = OrderedDict(
        [
            ("已知文本", ["downloaded-ui:fixture"]),
            ("未登録", ["downloaded-textasset:fixture"]),
        ]
    )
    monkeypatch.setattr(
        MODULE.watcher,
        "discover_downloaded_story_sources",
        lambda game_root: (
            discovered,
            {
                "unityBundleCount": 1,
                "narrativeTextAssetCount": 1,
                "visibleUiSourceCount": 1,
                "discoveredSourceCount": 2,
                "parseFailureCount": 0,
            },
        ),
    )

    result = MODULE.audit_coverage(
        tmp_path,
        queue,
        dictionary,
        enqueue_missing=True,
    )

    rows = MODULE.watcher.load_queue(queue)
    assert result["addedToQueue"] == 1
    assert result["counts"]["localizedEcho"] == 1
    assert result["counts"]["pending"] == 1
    assert list(rows) == [MODULE.watcher.source_id("未登録")]
