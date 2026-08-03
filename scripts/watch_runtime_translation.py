from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import update_live_dictionary as live_dictionary


CAPTURE_NAME = "_DotAbyssXZhRuntimeCaptured.txt"
LIVE_NAME = "dotabyssx.live.zh-CN.txt"
GAME_DATA_NAME = "ドットアビスX_Data"
RESOURCE_STATE_SCHEMA = 2
DEPENDENCY_DIR = Path(os.environ.get("TEMP", ".")) / "codex-dotabyss-unitypy"
KANA_RE = re.compile(
    r"[\u3041-\u3096\u30a1-\u30fa\u30fc\uff66-\uff9d]"
)
JAPANESE_SOURCE_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
STORY_COMMANDS = {
    "message",
    "dotmessage",
    "messageTextCenter",
    "messageText",
    "choice",
    "select",
}
DEFAULT_CODEX_CLI = (
    Path(os.environ.get("LOCALAPPDATA", "."))
    / "CodexTools"
    / "cli"
    / "codex.exe"
)
DEFAULT_TEXTURE_SCANNER = (
    Path(__file__).resolve().parents[2]
    / "translation-work"
    / "scripts"
    / "scan_incremental_texture_candidates.py"
)


def contains_japanese(value: str) -> bool:
    # Runtime capture deliberately keys on kana. CJK ideographs alone cannot be
    # distinguished from already translated Simplified Chinese at this stage.
    return bool(KANA_RE.search(value))


def contains_japanese_source(value: str) -> bool:
    # Downloaded TextAssets are known Japanese source resources, so ideographs
    # are safe to include here even when a string contains no kana.
    return bool(JAPANESE_SOURCE_RE.search(value))


def walk_strings(
    value: Any,
    path: tuple[str, ...] = (),
) -> Iterator[tuple[tuple[str, ...], str]]:
    if isinstance(value, str):
        yield path, value
        return
    if isinstance(value, dict):
        for key, child in value.items():
            yield from walk_strings(child, path + (str(key),))
        return
    if isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from walk_strings(child, path + (str(index),))


def classify_display_field(path: tuple[str, ...]) -> str | None:
    if not path:
        return None
    leaf = path[-1]
    if leaf == "m_text":
        return "prefab-text"
    if leaf == "_value" and "_texts" in path:
        return "localized-table"
    if leaf == "_text" and "_dataList" in path:
        return "tutorial-dialogue"
    return None


def source_id(source: str) -> str:
    return hashlib.sha1(source.encode("utf-8")).hexdigest()


def parse_capture(path: Path) -> list[str]:
    if not path.exists():
        return []
    sources: list[str] = []
    seen: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line or raw_line.startswith("#"):
            continue
        separator = live_dictionary.find_unescaped_separator(raw_line)
        encoded_source = raw_line[:separator] if separator >= 0 else raw_line
        source = live_dictionary.unescape(encoded_source)
        if source and contains_japanese(source) and source not in seen:
            sources.append(source)
            seen.add(source)
    return [
        source
        for source in sources
        if not live_dictionary.is_transient_runtime_source(source, sources)
    ]


def parse_dictionary_permissive(path: Path) -> dict[str, str]:
    mappings: dict[str, str] = {}
    if not path.exists():
        return mappings
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line or raw_line.startswith("#"):
            continue
        separator = live_dictionary.find_unescaped_separator(raw_line)
        if separator <= 0:
            continue
        source = live_dictionary.unescape(raw_line[:separator])
        target = live_dictionary.unescape(raw_line[separator + 1 :])
        if source and target:
            mappings[source] = target
    return mappings


def load_known_translations(dictionary_root: Path) -> dict[str, str]:
    mappings: dict[str, str] = {}
    for path in sorted(dictionary_root.glob("*.txt")):
        if path.name == CAPTURE_NAME or path.name.startswith("_"):
            continue
        mappings.update(parse_dictionary_permissive(path))
    return mappings


def load_queue(
    path: Path,
    *,
    retry_attempts: int = 8,
    retry_delay_seconds: float = 0.1,
) -> OrderedDict[str, dict]:
    rows: OrderedDict[str, dict] = OrderedDict()
    if not path.exists():
        return rows
    queue_text = ""
    for attempt in range(max(1, retry_attempts)):
        try:
            queue_text = path.read_text(encoding="utf-8")
            break
        except OSError:
            if attempt + 1 >= max(1, retry_attempts):
                raise
            time.sleep(
                min(
                    retry_delay_seconds * (2**attempt),
                    1.0,
                )
            )
    for line_number, line in enumerate(
        queue_text.splitlines(), start=1
    ):
        if not line.strip():
            continue
        row = json.loads(line)
        row_id = str(row.get("id") or "")
        source = str(row.get("source") or "")
        if not row_id or not source or row_id != source_id(source):
            raise ValueError(f"{path}:{line_number}: invalid id/source")
        if row_id in rows:
            raise ValueError(f"{path}:{line_number}: duplicate id")
        rows[row_id] = row
    return rows


def has_downloaded_resource_note(notes: Any) -> bool:
    if not isinstance(notes, list):
        return False
    return any(str(note).startswith("downloaded-") for note in notes)


def is_transient_queue_row(row: dict, source_pool: list[str]) -> bool:
    if has_downloaded_resource_note(row.get("notes")):
        return False
    source = str(row.get("source") or "")
    return live_dictionary.is_transient_runtime_source(source, source_pool)


def sanitize_queue_rows(
    rows: OrderedDict[str, dict],
    known: dict[str, str],
) -> tuple[OrderedDict[str, dict], int, int]:
    source_pool = [
        str(row.get("source") or "")
        for row in rows.values()
        if row.get("source")
    ]
    known_targets = set(known.values())
    sanitized: OrderedDict[str, dict] = OrderedDict()
    removed_transient = 0
    removed_localized_echo = 0
    for row_id, row in rows.items():
        source = str(row.get("source") or "")
        is_pending = row.get("status") == "pending"
        if is_pending and is_transient_queue_row(row, source_pool):
            removed_transient += 1
            continue
        if (
            is_pending
            and has_downloaded_resource_note(row.get("notes"))
            and source in known_targets
        ):
            removed_localized_echo += 1
            continue
        sanitized[row_id] = row
    return sanitized, removed_transient, removed_localized_echo


def atomic_write_queue(
    path: Path,
    rows: OrderedDict[str, dict],
    *,
    retry_attempts: int = 8,
    retry_delay_seconds: float = 0.1,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        for row in rows.values()
    )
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
                time.sleep(
                    min(
                        retry_delay_seconds * (2**attempt),
                        1.0,
                    )
                )
    finally:
        if temporary.exists():
            temporary.unlink()


@contextmanager
def queue_write_lock(
    queue_path: Path,
    *,
    timeout_seconds: float = 60.0,
    stale_seconds: float = 300.0,
    retry_delay_seconds: float = 0.05,
) -> Iterator[None]:
    lock_path = queue_path.with_name(queue_path.name + ".write.lock")
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.mkdir()
            break
        except FileExistsError:
            try:
                age = max(
                    0.0,
                    datetime.now().timestamp()
                    - lock_path.stat().st_mtime,
                )
                if age > stale_seconds:
                    lock_path.rmdir()
                    continue
            except (FileNotFoundError, OSError):
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"timed out waiting for queue write lock: {lock_path}"
                )
            time.sleep(retry_delay_seconds)
        except OSError as error:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"timed out opening queue write lock: {lock_path}"
                ) from error
            time.sleep(retry_delay_seconds)
    try:
        yield
    finally:
        try:
            lock_path.rmdir()
        except FileNotFoundError:
            pass


def run_watch_iteration(
    operation: Callable[[], dict[str, Any]],
    *,
    watch: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        return operation(), None
    except (OSError, TimeoutError) as error:
        if not watch:
            raise
        return None, {
            "status": "transient-io-error",
            "errorType": type(error).__name__,
            "message": str(error),
        }


def merge_concurrent_queue_updates(
    candidate_rows: OrderedDict[str, dict],
    latest_rows: OrderedDict[str, dict],
) -> OrderedDict[str, dict]:
    merged_rows: OrderedDict[str, dict] = OrderedDict()
    attempt_fields = (
        "lunaAttemptCount",
        "lastLunaError",
        "lastLunaAttemptAt",
    )
    for row_id, candidate in candidate_rows.items():
        latest = latest_rows.get(row_id)
        if latest is None:
            merged_rows[row_id] = candidate
            continue
        candidate_status = str(candidate.get("status") or "")
        latest_status = str(latest.get("status") or "")
        if latest_status == "reviewed":
            merged = dict(latest)
        elif (
            latest_status == "translating"
            and candidate_status == "pending"
        ):
            merged = dict(latest)
        else:
            merged = dict(candidate)
            if candidate_status != "reviewed":
                candidate_attempts = int(
                    candidate.get("lunaAttemptCount", 0)
                )
                latest_attempts = int(latest.get("lunaAttemptCount", 0))
                if latest_attempts > candidate_attempts:
                    for field in attempt_fields:
                        if field in latest:
                            merged[field] = latest[field]
        notes: list[str] = []
        for note in [
            *candidate.get("notes", []),
            *latest.get("notes", []),
        ]:
            note_text = str(note)
            if note_text not in notes:
                notes.append(note_text)
        if notes:
            merged["notes"] = notes
        merged_rows[row_id] = merged
    return merged_rows


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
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
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def resource_snapshot(game_root: Path) -> dict[str, Any]:
    cache_root = game_root / GAME_DATA_NAME / "Caches"
    if not cache_root.is_dir():
        return {"fingerprint": "", "fileCount": 0, "files": []}
    files: list[dict[str, Any]] = []
    digest = hashlib.sha256()
    for path in sorted(cache_root.rglob("__data")):
        stat = path.stat()
        relative = path.relative_to(cache_root).as_posix()
        record = f"{relative}\0{stat.st_size}\0{stat.st_mtime_ns}\n"
        digest.update(record.encode("utf-8"))
        files.append(
            {
                "relativePath": relative,
                "size": stat.st_size,
                "modifiedNs": stat.st_mtime_ns,
            }
        )
    return {
        "fingerprint": digest.hexdigest(),
        "fileCount": len(files),
        "files": files,
    }


def load_resource_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("schemaVersion") != RESOURCE_STATE_SCHEMA:
        return {}
    return state


def changed_resource_paths(
    snapshot: dict[str, Any],
    previous_state: dict[str, Any],
) -> list[str]:
    previous = {
        str(row.get("relativePath") or ""): (
            int(row.get("size", -1)),
            int(row.get("modifiedNs", -1)),
        )
        for row in previous_state.get("files", [])
        if isinstance(row, dict) and row.get("relativePath")
    }
    changed: list[str] = []
    for row in snapshot.get("files", []):
        relative = str(row.get("relativePath") or "")
        signature = (
            int(row.get("size", -1)),
            int(row.get("modifiedNs", -1)),
        )
        if relative and previous.get(relative) != signature:
            changed.append(relative)
    return changed


def read_text_asset(obj: Any) -> tuple[str, str] | None:
    try:
        data = obj.read()
    except Exception:
        return None
    name = str(getattr(data, "m_Name", "") or "")
    script = getattr(data, "m_Script", None)
    if isinstance(script, bytes):
        text = script.decode("utf-8", errors="replace")
    elif isinstance(script, str):
        text = script
    else:
        return None
    return name, text


def parse_story_sources(text: str) -> list[str]:
    sources: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        if not raw_line.strip() or "," not in raw_line:
            continue
        fields = raw_line.split(",")
        for field in fields[1:]:
            source = field.strip()
            if (
                source
                and len(source) <= 10000
                and contains_japanese_source(source)
                and source not in seen
            ):
                sources.append(source)
                seen.add(source)
    return sources


def find_unity_bundle_paths(
    candidates: list[Path],
    *,
    max_workers: int = 16,
) -> list[Path]:
    def is_unity_bundle(path: Path) -> bool:
        try:
            with path.open("rb") as stream:
                return stream.read(7) == b"UnityFS"
        except OSError:
            return False

    if not candidates:
        return []
    worker_count = min(max(1, max_workers), len(candidates))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        matches = executor.map(is_unity_bundle, candidates)
        return [
            path
            for path, matched in zip(candidates, matches)
            if matched
        ]


def discover_downloaded_story_sources(
    game_root: Path,
    bundle_relative_paths: list[str] | None = None,
) -> tuple[OrderedDict[str, list[str]], dict[str, int]]:
    if DEPENDENCY_DIR.is_dir() and str(DEPENDENCY_DIR) not in sys.path:
        sys.path.insert(0, str(DEPENDENCY_DIR))
    try:
        import UnityPy
    except ImportError as exc:
        raise RuntimeError(
            f"UnityPy is unavailable; expected local dependency at {DEPENDENCY_DIR}"
        ) from exc

    cache_root = game_root / GAME_DATA_NAME / "Caches"
    sources: OrderedDict[str, list[str]] = OrderedDict()
    bundle_count = 0
    narrative_asset_count = 0
    visible_ui_source_count = 0
    parse_failure_count = 0
    if bundle_relative_paths is None:
        candidates = sorted(cache_root.rglob("__data"))
    else:
        candidates = [
            cache_root / Path(relative)
            for relative in bundle_relative_paths
            if (cache_root / Path(relative)).is_file()
        ]
    bundle_paths = find_unity_bundle_paths(candidates)
    bundle_count = len(bundle_paths)
    ui_sources: set[str] = set()
    for bundle_index, bundle_path in enumerate(bundle_paths, start=1):
        environment = None
        try:
            # UnityPy opens path inputs through fsspec and retains the resulting
            # handles in an Environment reference cycle. A long-running watcher
            # can therefore exhaust Windows file handles after a full cache scan.
            # Reading the bundle into owned bytes keeps the OS handle inside this
            # short context and makes repeated scans deterministic.
            environment = UnityPy.load(bundle_path.read_bytes())
            for obj in environment.objects:
                if obj.type.name == "TextAsset":
                    extracted = read_text_asset(obj)
                    if extracted is not None:
                        name, text = extracted
                        if contains_japanese_source(text):
                            lower_name = name.lower()
                            looks_narrative = (
                                lower_name.startswith("mas_")
                                or "novel" in lower_name
                                or any(
                                    line.startswith(tuple(STORY_COMMANDS))
                                    for line in text.splitlines()
                                )
                            )
                            if looks_narrative:
                                narrative_asset_count += 1
                                relative = bundle_path.relative_to(
                                    cache_root
                                ).as_posix()
                                for source in parse_story_sources(text):
                                    notes = sources.setdefault(source, [])
                                    asset_note = (
                                        f"downloaded-textasset:{name}"
                                    )
                                    bundle_note = (
                                        f"downloaded-bundle:{relative}"
                                    )
                                    if asset_note not in notes:
                                        notes.append(asset_note)
                                    if bundle_note not in notes:
                                        notes.append(bundle_note)
                try:
                    tree = obj.read_typetree()
                except Exception:
                    continue
                relative = bundle_path.relative_to(cache_root).as_posix()
                for field_path, source in walk_strings(tree):
                    classification = classify_display_field(field_path)
                    if (
                        classification is None
                        or not contains_japanese_source(source)
                        or len(source) > 10000
                    ):
                        continue
                    notes = sources.setdefault(source, [])
                    field_note = f"downloaded-ui:{classification}"
                    bundle_note = f"downloaded-bundle:{relative}"
                    if field_note not in notes:
                        notes.append(field_note)
                    if bundle_note not in notes:
                        notes.append(bundle_note)
                    ui_sources.add(source)
        except Exception:
            parse_failure_count += 1
        finally:
            if environment is not None:
                # Break UnityPy's Environment <-> file cycles promptly so large
                # bundle buffers do not accumulate across repeated scans.
                for attribute in ("files", "cabs"):
                    collection = getattr(environment, attribute, None)
                    if hasattr(collection, "clear"):
                        collection.clear()
                if hasattr(environment, "file"):
                    environment.file = None
                del environment
            # Owned byte buffers and cleared Environment collections release
            # promptly. Periodic collection avoids the large per-bundle pause
            # that made a full 1,000+ bundle audit take many minutes.
            if bundle_index % 64 == 0:
                gc.collect()
    gc.collect()
    visible_ui_source_count = len(ui_sources)
    return sources, {
        "unityBundleCount": bundle_count,
        "narrativeTextAssetCount": narrative_asset_count,
        "visibleUiSourceCount": visible_ui_source_count,
        "discoveredSourceCount": len(sources),
        "parseFailureCount": parse_failure_count,
    }


def add_pending_sources(
    rows: OrderedDict[str, dict],
    known: dict[str, str],
    sources: OrderedDict[str, list[str]],
    now: str,
) -> int:
    added = 0
    known_targets = set(known.values())
    for source, notes in sources.items():
        row_id = source_id(source)
        if (
            source in known
            or row_id in rows
            or (
                has_downloaded_resource_note(notes)
                and source in known_targets
            )
        ):
            continue
        rows[row_id] = {
            "id": row_id,
            "source": source,
            "target": "",
            "status": "pending",
            "firstSeenAt": now,
            "notes": notes,
        }
        added += 1
    return added


def sync_reviewed_to_live(
    live_path: Path,
    queue_rows: OrderedDict[str, dict],
) -> int:
    comments, mappings = live_dictionary.load_dictionary(live_path)
    queue_sources = [
        str(row.get("source") or "")
        for row in queue_rows.values()
        if row.get("source")
    ]
    downloaded_sources = {
        str(row.get("source") or "")
        for row in queue_rows.values()
        if row.get("source")
        and has_downloaded_resource_note(row.get("notes"))
    }
    mappings, changed = live_dictionary.sanitize_runtime_mappings(
        mappings,
        preserve_sources=downloaded_sources,
    )
    for row in queue_rows.values():
        if row.get("status") != "reviewed":
            continue
        source = str(row.get("source") or "")
        target = str(row.get("target") or "")
        if is_transient_queue_row(row, queue_sources):
            continue
        live_dictionary.validate_pair(source, target)
        if mappings.get(source) == target:
            continue
        mappings[source] = target
        changed += 1
    if not changed:
        return 0

    if not comments:
        comments = [
            "# Live translation overrides.",
            "# Saved atomically; the running game hot-reloads this file.",
        ]
    lines = comments + [
        f"{live_dictionary.escape(source)}={live_dictionary.escape(target)}"
        for source, target in mappings.items()
    ]
    live_dictionary.atomic_write(
        live_path,
        "\n".join(lines).rstrip() + "\n",
        create_backup=True,
    )
    return changed


def build_luna_worker_command(
    *,
    python_executable: Path,
    worker_script: Path,
    game_root: Path,
    queue_path: Path,
    codex_cli: Path,
) -> list[str]:
    return [
        str(python_executable),
        str(worker_script),
        "--game-root",
        str(game_root),
        "--queue",
        str(queue_path),
        "--codex-cli",
        str(codex_cli),
        "--batch-size",
        "100",
        "--batch-character-limit",
        "12000",
        "--allow-concurrent",
        "--skip-story-build",
    ]


def start_luna_worker(command: list[str], project_root: Path) -> subprocess.Popen:
    creation_flags = (
        subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    )
    return subprocess.Popen(
        command,
        cwd=project_root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )


def build_texture_scan_command(
    *,
    python_executable: Path,
    scanner_script: Path,
    game_root: Path,
    session_state: Path | None = None,
) -> list[str]:
    command = [
        str(python_executable),
        str(scanner_script),
        "--game-data",
        str(game_root / GAME_DATA_NAME),
    ]
    if session_state is not None:
        command.extend(["--session-state", str(session_state)])
    return command


def find_active_resource_session_state(game_root: Path) -> Path | None:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    session_root = (
        Path(local_app_data)
        / "CodexTools"
        / "dotabyss-localization"
        / "sessions"
    )
    if not session_root.is_dir():
        return None
    candidates = sorted(
        session_root.glob("*/state.json"),
        key=lambda path: path.stat().st_mtime_ns,
        reverse=True,
    )
    game_root_resolved = game_root.resolve()
    for state_path in candidates:
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if state.get("status") not in {"applied", "armed", "game_running"}:
            continue
        for entry in state.get("entries", []):
            target_value = entry.get("target")
            if not target_value:
                continue
            try:
                Path(target_value).resolve().relative_to(game_root_resolved)
            except (OSError, ValueError):
                continue
            return state_path
    return None


def run_texture_candidate_scan(
    *,
    scanner_script: Path,
    game_root: Path,
    timeout_seconds: float,
) -> dict[str, Any]:
    command = build_texture_scan_command(
        python_executable=Path(sys.executable),
        scanner_script=scanner_script,
        game_root=game_root,
        session_state=find_active_resource_session_state(game_root),
    )
    completed = subprocess.run(
        command,
        cwd=Path(__file__).resolve().parents[2],
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout_seconds,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "")[-2000:]
        raise RuntimeError(
            f"texture candidate scanner exited with {completed.returncode}: {detail}"
        )
    lines = [
        line.strip()
        for line in completed.stdout.splitlines()
        if line.strip()
    ]
    if not lines:
        raise RuntimeError("texture candidate scanner returned no status")
    payload = json.loads(lines[-1])
    if not isinstance(payload, dict):
        raise ValueError("texture candidate scanner status is not an object")
    return payload


def run_once(
    game_root: Path,
    queue_path: Path,
    *,
    resource_state_path: Path | None = None,
    scan_downloaded_resources: bool = False,
    scan_downloaded_textures: bool = False,
    texture_scanner_path: Path | None = None,
    texture_scan_timeout_seconds: float = 600.0,
) -> dict:
    dictionary_root = (
        game_root / "AutoTranslator" / "Translation" / "zh-CN" / "Text"
    )
    capture_path = dictionary_root / CAPTURE_NAME
    live_path = dictionary_root / LIVE_NAME
    if not dictionary_root.is_dir():
        raise RuntimeError(f"translation directory is missing: {dictionary_root}")

    known = load_known_translations(dictionary_root)
    rows = load_queue(queue_path)
    (
        rows,
        removed_transient_queue,
        removed_localized_echo,
    ) = sanitize_queue_rows(rows, known)
    added_capture = 0
    added_resources = 0
    now = datetime.now(timezone.utc).isoformat()
    capture_sources: OrderedDict[str, list[str]] = OrderedDict(
        (source, ["runtime-capture"]) for source in parse_capture(capture_path)
    )
    added_capture = add_pending_sources(rows, known, capture_sources, now)

    resource_scan_performed = False
    texture_scan: dict[str, Any] = {"status": "not-run"}
    resource_scan: dict[str, Any] = {
        "fileCount": 0,
        "unityBundleCount": 0,
        "narrativeTextAssetCount": 0,
        "visibleUiSourceCount": 0,
        "discoveredSourceCount": 0,
        "parseFailureCount": 0,
    }
    if scan_downloaded_resources:
        if resource_state_path is None:
            raise ValueError(
                "resource_state_path is required when downloaded-resource scanning is enabled"
            )
        snapshot = resource_snapshot(game_root)
        state = load_resource_state(resource_state_path)
        resource_scan["fileCount"] = snapshot["fileCount"]
        if state.get("fingerprint") != snapshot["fingerprint"]:
            resource_scan_performed = True
            changed_paths = changed_resource_paths(snapshot, state)
            discovered, details = discover_downloaded_story_sources(
                game_root,
                bundle_relative_paths=changed_paths,
            )
            resource_scan.update(details)
            resource_scan["changedFileCount"] = len(changed_paths)
            added_resources = add_pending_sources(rows, known, discovered, now)
            if scan_downloaded_textures:
                if texture_scanner_path is None:
                    raise ValueError(
                        "texture_scanner_path is required when downloaded-texture scanning is enabled"
                    )
                try:
                    texture_scan = {
                        "status": "completed",
                        **run_texture_candidate_scan(
                            scanner_script=texture_scanner_path,
                            game_root=game_root,
                            timeout_seconds=texture_scan_timeout_seconds,
                        ),
                    }
                except Exception as exception:
                    # Texture localization is a next-session artifact pipeline.
                    # A failed audit must not interrupt live text translation.
                    texture_scan = {
                        "status": "failed",
                        "error": str(exception)[:2000],
                    }
            atomic_write_json(
                resource_state_path,
                {
                    "schemaVersion": RESOURCE_STATE_SCHEMA,
                    "scannedAt": now,
                    "fingerprint": snapshot["fingerprint"],
                    "fileCount": snapshot["fileCount"],
                    "files": snapshot["files"],
                    **details,
                },
            )
        else:
            for key in (
                "unityBundleCount",
                "narrativeTextAssetCount",
                "visibleUiSourceCount",
                "discoveredSourceCount",
                "parseFailureCount",
            ):
                if key in state:
                    resource_scan[key] = int(state[key])

    queue_changed = (
        added_capture
        or added_resources
        or removed_transient_queue
        or removed_localized_echo
    )
    with queue_write_lock(queue_path):
        latest_rows = load_queue(queue_path)
        if queue_changed:
            rows = merge_concurrent_queue_updates(rows, latest_rows)
            atomic_write_queue(queue_path, rows)
        else:
            rows = latest_rows

    synced = sync_reviewed_to_live(live_path, rows)
    pending_count = sum(
        row.get("status") in {"pending", "translating"}
        for row in rows.values()
    )
    return {
        "capturedJapaneseCount": len(parse_capture(capture_path)),
        "knownTranslationCount": len(known),
        "queueRowCount": len(rows),
        "pendingQueueCount": pending_count,
        "addedPendingCount": added_capture + added_resources,
        "addedRuntimeCaptureCount": added_capture,
        "addedDownloadedResourceCount": added_resources,
        "removedTransientQueueCount": removed_transient_queue,
        "removedLocalizedEchoCount": removed_localized_echo,
        "syncedReviewedCount": synced,
        "resourceScanPerformed": resource_scan_performed,
        "resourceScan": resource_scan,
        "textureScan": texture_scan,
        "queuePath": str(queue_path.resolve()),
        "livePath": str(live_path.resolve()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Move newly captured Japanese text into a review queue and atomically "
            "sync reviewed rows to the hot-reloaded live dictionary."
        )
    )
    parser.add_argument("--game-root", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval-seconds", type=float, default=1.0)
    parser.add_argument("--scan-downloaded-resources", action="store_true")
    parser.add_argument("--resource-state", type=Path)
    parser.add_argument("--resource-scan-interval-seconds", type=float, default=30.0)
    parser.add_argument("--scan-downloaded-textures", action="store_true")
    parser.add_argument(
        "--texture-scanner",
        type=Path,
        default=DEFAULT_TEXTURE_SCANNER,
    )
    parser.add_argument("--texture-scan-timeout-seconds", type=float, default=600.0)
    parser.add_argument("--auto-translate-with-luna", action="store_true")
    parser.add_argument("--codex-cli", type=Path, default=DEFAULT_CODEX_CLI)
    parser.add_argument(
        "--luna-worker",
        type=Path,
        default=Path(__file__).with_name("run_luna_translation_worker.py"),
    )
    parser.add_argument("--luna-retry-seconds", type=float, default=60.0)
    parser.add_argument("--luna-concurrency", type=int, default=2)
    args = parser.parse_args()
    if args.interval_seconds < 0.25:
        parser.error("--interval-seconds must be at least 0.25")
    if args.resource_scan_interval_seconds < 5:
        parser.error("--resource-scan-interval-seconds must be at least 5")
    if args.luna_retry_seconds < 15:
        parser.error("--luna-retry-seconds must be at least 15")
    if not 1 <= args.luna_concurrency <= 8:
        parser.error("--luna-concurrency must be between 1 and 8")
    if args.texture_scan_timeout_seconds < 30:
        parser.error("--texture-scan-timeout-seconds must be at least 30")

    if args.scan_downloaded_resources and args.resource_state is None:
        parser.error("--resource-state is required with --scan-downloaded-resources")
    if args.scan_downloaded_textures:
        if not args.scan_downloaded_resources:
            parser.error(
                "--scan-downloaded-textures requires --scan-downloaded-resources"
            )
        if not args.texture_scanner.is_file():
            parser.error(f"texture scanner is missing: {args.texture_scanner}")
    if args.auto_translate_with_luna:
        if not args.codex_cli.is_file():
            parser.error(f"Codex CLI is missing: {args.codex_cli}")
        if not args.luna_worker.is_file():
            parser.error(f"Luna worker is missing: {args.luna_worker}")

    last_report_signature: tuple[Any, ...] | None = None
    next_resource_scan_at = 0.0
    last_resource_scan: dict[str, Any] | None = None
    luna_processes: list[subprocess.Popen] = []
    next_luna_trigger_at = 0.0
    project_root = Path(__file__).resolve().parents[2]
    while True:
        now_monotonic = time.monotonic()
        scan_resources_now = (
            args.scan_downloaded_resources
            and now_monotonic >= next_resource_scan_at
        )
        result, transient_warning = run_watch_iteration(
            lambda: run_once(
                args.game_root.resolve(),
                args.queue.resolve(),
                resource_state_path=(
                    args.resource_state.resolve() if args.resource_state else None
                ),
                scan_downloaded_resources=scan_resources_now,
                scan_downloaded_textures=(
                    scan_resources_now and args.scan_downloaded_textures
                ),
                texture_scanner_path=(
                    args.texture_scanner.resolve()
                    if args.scan_downloaded_textures
                    else None
                ),
                texture_scan_timeout_seconds=args.texture_scan_timeout_seconds,
            ),
            watch=args.watch,
        )
        if result is None:
            print(json.dumps(transient_warning, ensure_ascii=True), flush=True)
            time.sleep(max(args.interval_seconds, 0.25))
            continue
        if scan_resources_now:
            last_resource_scan = result["resourceScan"]
            next_resource_scan_at = (
                now_monotonic + args.resource_scan_interval_seconds
            )
        elif last_resource_scan is not None:
            result["resourceScan"] = last_resource_scan
        luna_trigger_status = "disabled"
        if args.auto_translate_with_luna:
            active_processes: list[subprocess.Popen] = []
            exit_codes: list[int] = []
            for process in luna_processes:
                if process.poll() is None:
                    active_processes.append(process)
                else:
                    exit_codes.append(int(process.returncode))
            luna_processes = active_processes
            if exit_codes:
                result["lastLunaExitCodes"] = exit_codes
            pending_queue_count = int(result["pendingQueueCount"])
            started_count = 0
            if (
                pending_queue_count > 0
                and len(luna_processes) < args.luna_concurrency
                and now_monotonic >= next_luna_trigger_at
            ):
                command = build_luna_worker_command(
                    python_executable=Path(
                        getattr(sys, "_base_executable", sys.executable)
                    ),
                    worker_script=args.luna_worker.resolve(),
                    game_root=args.game_root.resolve(),
                    queue_path=args.queue.resolve(),
                    codex_cli=args.codex_cli.resolve(),
                )
                while len(luna_processes) < args.luna_concurrency:
                    luna_processes.append(
                        start_luna_worker(command, project_root)
                    )
                    started_count += 1
                next_luna_trigger_at = (
                    now_monotonic + args.luna_retry_seconds
                )
            if started_count:
                luna_trigger_status = "started"
            elif luna_processes:
                luna_trigger_status = "running"
            elif pending_queue_count > 0:
                luna_trigger_status = "retry-wait"
            else:
                luna_trigger_status = "idle"
            result["lunaWorkerCount"] = len(luna_processes)
        result["lunaTriggerStatus"] = luna_trigger_status
        report_signature = (
            int(result["capturedJapaneseCount"]),
            int(result["knownTranslationCount"]),
            int(result["queueRowCount"]),
            int(result["pendingQueueCount"]),
            int(result["addedPendingCount"]),
            int(result["removedTransientQueueCount"]),
            int(result["removedLocalizedEchoCount"]),
            int(result["syncedReviewedCount"]),
            int(result["resourceScan"]["fileCount"]),
            int(result["resourceScan"]["narrativeTextAssetCount"]),
            int(result["resourceScan"]["discoveredSourceCount"]),
            int(result["resourceScan"]["parseFailureCount"]),
            str(result["textureScan"].get("status") or ""),
            int(result["textureScan"].get("candidateCount", 0)),
            int(result["textureScan"].get("failureCount", 0)),
            int(result.get("lunaWorkerCount", 0)),
            luna_trigger_status,
        )
        if not args.watch or report_signature != last_report_signature:
            # The watcher may be launched by a hidden Windows process whose stdout
            # encoding is the legacy GBK code page. ASCII JSON keeps paths and
            # Japanese text lossless through escapes and prevents the long-running
            # watcher from terminating on an unencodable character.
            print(json.dumps(result, ensure_ascii=True), flush=True)
            last_report_signature = report_signature
        if not args.watch:
            return
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
