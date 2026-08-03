from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, NamedTuple


SCHEMA_VERSION = 1
PROCESS_NAME = "ドットアビスX.exe"
MASTER_NAME = "d20fa3bf591370e0ba62606a8b2a09ca.dat"


class OverlayEntry(NamedTuple):
    target: Path
    overlay: Path
    layer: str
    expected_sha256: str | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def atomic_write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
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
        stream.flush()
        os.fsync(stream.fileno())
        temporary = Path(stream.name)
    try:
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def atomic_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=target.parent,
        prefix=target.name + ".",
        suffix=".tmp",
        delete=False,
    ) as stream:
        temporary = Path(stream.name)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def is_within(path: Path, roots: Iterable[Path]) -> bool:
    resolved = path.resolve()
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except ValueError:
            continue
    return False


def validate_target(target: Path, allowed_roots: Iterable[Path]) -> None:
    if not is_within(target, allowed_roots):
        raise ValueError(f"target is outside allowed roots: {target}")


def deduplicate_entries(entries: Iterable[OverlayEntry]) -> list[OverlayEntry]:
    ordered_targets: list[str] = []
    by_target: dict[str, OverlayEntry] = {}
    for entry in entries:
        key = os.path.normcase(str(entry.target.resolve()))
        if key not in by_target:
            ordered_targets.append(key)
        by_target[key] = entry
    return [by_target[key] for key in ordered_targets]


def load_state(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def state_summary(state: dict) -> dict:
    return {
        "sessionId": state["sessionId"],
        "status": state["status"],
        "entryCount": len(state["entries"]),
        "conflictCount": len(state.get("conflicts", [])),
        "statePath": state.get("statePath"),
    }


def apply_session_overlay(
    *,
    entries: Iterable[OverlayEntry],
    state_root: Path,
    allowed_roots: Iterable[Path],
    session_id: str | None = None,
) -> Path:
    roots = [Path(root).resolve() for root in allowed_roots]
    unique_entries = deduplicate_entries(entries)
    if not unique_entries:
        raise ValueError("overlay contains no entries")

    for entry in unique_entries:
        validate_target(entry.target, roots)
        if not entry.overlay.is_file():
            raise FileNotFoundError(f"overlay source is missing: {entry.overlay}")
        actual_overlay_sha = sha256_file(entry.overlay)
        if (
            entry.expected_sha256
            and actual_overlay_sha.casefold() != entry.expected_sha256.casefold()
        ):
            raise ValueError(
                f"overlay hash mismatch for {entry.overlay}: "
                f"expected {entry.expected_sha256}, got {actual_overlay_sha}"
            )

    actual_session_id = session_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    session_dir = state_root.resolve() / actual_session_id
    state_path = session_dir / "state.json"
    if state_path.exists():
        existing = load_state(state_path)
        if existing.get("status") not in ("restored", "restored_with_conflicts"):
            raise RuntimeError(f"session already active: {state_path}")
        raise RuntimeError(f"session id has already been used: {actual_session_id}")

    state = {
        "schemaVersion": SCHEMA_VERSION,
        "sessionId": actual_session_id,
        "recordClass": "cache-snapshot",
        "action": "session-overlay-and-restore",
        "triggerOwner": "explicit-request/process-exit",
        "activityAt": utc_now(),
        "hotWindowHours": None,
        "triggerAfterHours": None,
        "windowOverrideReason": "process-lifetime session; restore is triggered by game exit",
        "idempotencyKey": actual_session_id,
        "sourceRetention": "pre-session bytes retained until verified restore",
        "status": "preparing",
        "statePath": str(state_path),
        "allowedRoots": [str(root) for root in roots],
        "entries": [],
        "conflicts": [],
    }
    atomic_write_json(state_path, state)

    try:
        for index, entry in enumerate(unique_entries):
            target = entry.target.resolve()
            overlay = entry.overlay.resolve()
            overlay_sha = sha256_file(overlay)
            backup_relative = Path("backups") / f"{index:04d}.bin"
            backup = session_dir / backup_relative
            had_original = target.is_file()
            original_sha = sha256_file(target) if had_original else None
            if had_original:
                backup.parent.mkdir(parents=True, exist_ok=True)
                atomic_copy(target, backup)

            record = {
                "index": index,
                "layer": entry.layer,
                "target": str(target),
                "overlay": str(overlay),
                "overlaySha256": overlay_sha,
                "hadOriginal": had_original,
                "originalSha256": original_sha,
                "backupRelativePath": (
                    str(backup_relative) if had_original else None
                ),
                "status": "backed_up",
            }
            state["entries"].append(record)
            state["activityAt"] = utc_now()
            atomic_write_json(state_path, state)

            atomic_copy(overlay, target)
            installed_sha = sha256_file(target)
            if installed_sha != overlay_sha:
                raise RuntimeError(f"overlay verification failed: {target}")
            record["status"] = "applied"
            record["appliedSha256"] = installed_sha
            state["activityAt"] = utc_now()
            atomic_write_json(state_path, state)

        state["status"] = "applied"
        state["activityAt"] = utc_now()
        atomic_write_json(state_path, state)
        return state_path
    except Exception:
        state["status"] = "apply_failed"
        state["activityAt"] = utc_now()
        atomic_write_json(state_path, state)
        restore_session_overlay(state_path=state_path, allowed_roots=roots)
        raise


def restore_session_overlay(
    *,
    state_path: Path,
    allowed_roots: Iterable[Path],
) -> dict:
    roots = [Path(root).resolve() for root in allowed_roots]
    state = load_state(state_path)
    if state.get("status") in ("restored", "restored_with_conflicts"):
        return state_summary(state)

    session_dir = state_path.parent
    conflicts: list[dict] = list(state.get("conflicts", []))
    conflict_targets = {item["target"] for item in conflicts}

    for record in reversed(state.get("entries", [])):
        if record.get("status") == "restored":
            continue
        target = Path(record["target"]).resolve()
        validate_target(target, roots)
        overlay_sha = record["overlaySha256"]
        current_exists = target.is_file()
        current_sha = sha256_file(target) if current_exists else None

        if (
            record["hadOriginal"]
            and current_exists
            and current_sha == record["originalSha256"]
        ):
            record["status"] = "restored"
            record["restoredAt"] = utc_now()
            state["activityAt"] = utc_now()
            state["conflicts"] = conflicts
            atomic_write_json(state_path, state)
            continue

        if current_exists and current_sha != overlay_sha:
            if str(target) not in conflict_targets:
                conflicts.append(
                    {
                        "target": str(target),
                        "reason": "changed_after_overlay",
                        "expectedOverlaySha256": overlay_sha,
                        "currentSha256": current_sha,
                    }
                )
                conflict_targets.add(str(target))
            record["status"] = "external_change_preserved"
            continue

        if not current_exists and record.get("status") == "applied":
            if str(target) not in conflict_targets:
                conflicts.append(
                    {
                        "target": str(target),
                        "reason": "removed_after_overlay",
                        "expectedOverlaySha256": overlay_sha,
                        "currentSha256": None,
                    }
                )
                conflict_targets.add(str(target))
            record["status"] = "external_change_preserved"
            continue

        if record["hadOriginal"]:
            backup_relative = record.get("backupRelativePath")
            if not backup_relative:
                raise RuntimeError(f"backup path missing for {target}")
            backup = session_dir / backup_relative
            if not backup.is_file():
                raise FileNotFoundError(f"session backup missing: {backup}")
            if sha256_file(backup) != record["originalSha256"]:
                raise RuntimeError(f"session backup hash mismatch: {backup}")
            atomic_copy(backup, target)
            if sha256_file(target) != record["originalSha256"]:
                raise RuntimeError(f"restore verification failed: {target}")
        elif target.exists():
            target.unlink()

        record["status"] = "restored"
        record["restoredAt"] = utc_now()
        state["activityAt"] = utc_now()
        state["conflicts"] = conflicts
        atomic_write_json(state_path, state)

    state["conflicts"] = conflicts
    state["status"] = "restored_with_conflicts" if conflicts else "restored"
    state["restoredAt"] = utc_now()
    state["activityAt"] = utc_now()
    atomic_write_json(state_path, state)
    return state_summary(state)


def read_report(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"build report is missing: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def build_default_entries(
    *,
    project_root: Path,
    game_root: Path,
    local_low_root: Path,
) -> tuple[list[OverlayEntry], list[Path]]:
    build_root = project_root / "build"
    game_data_root = game_root / "ドットアビスX_Data"
    cache_root = game_data_root / "Caches"
    download_cache = local_low_root / "DownloadCache"
    entries: list[OverlayEntry] = [
        OverlayEntry(
            download_cache / MASTER_NAME,
            build_root / "master-data.zh-CN.dat",
            "master-data",
            sha256_file(build_root / "master-data.zh-CN.dat"),
        )
    ]

    runtime_report = read_report(build_root / "runtime-assets-report.json")
    for item in runtime_report.get("bundles", []):
        relative = Path(item["relativePath"])
        entries.append(
            OverlayEntry(
                cache_root / relative,
                build_root / "runtime-assets" / relative,
                "runtime-assets",
                item["patchedSha256"],
            )
        )

    texture_report = read_report(build_root / "texture-assets-report.json")
    for item in texture_report.get("files", []):
        relative = Path(item["relativePath"])
        entries.append(
            OverlayEntry(
                game_data_root / relative,
                build_root / "texture-assets" / relative,
                "texture-assets",
                item["patchedSha256"],
            )
        )

    story_report = read_report(build_root / "story-textassets-report.json")
    for item in story_report.get("bundles", []):
        relative = Path(item["relativePath"])
        entries.append(
            OverlayEntry(
                cache_root / relative,
                build_root / "story-textassets" / relative,
                "story-textassets",
                item["patchedSha256"],
            )
        )

    return deduplicate_entries(entries), [game_data_root, download_cache]


def process_ids_by_name(process_name: str) -> list[int]:
    if os.name != "nt":
        return []

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    invalid_handle = ctypes.c_void_p(-1).value
    if snapshot == invalid_handle:
        raise OSError("CreateToolhelp32Snapshot failed")
    entry = ProcessEntry32W()
    entry.dwSize = ctypes.sizeof(ProcessEntry32W)
    result: list[int] = []
    try:
        success = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while success:
            if entry.szExeFile.casefold() == process_name.casefold():
                result.append(int(entry.th32ProcessID))
            success = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return result


def recover_incomplete_sessions(
    *,
    state_root: Path,
    allowed_roots: Iterable[Path],
) -> list[dict]:
    results: list[dict] = []
    if not state_root.exists():
        return results
    for state_path in sorted(state_root.glob("*/state.json")):
        state = load_state(state_path)
        if state.get("status") in ("restored", "restored_with_conflicts"):
            continue
        results.append(
            restore_session_overlay(
                state_path=state_path,
                allowed_roots=allowed_roots,
            )
        )
    return results


def mark_state(state_path: Path, status: str, **values: object) -> None:
    state = load_state(state_path)
    state["status"] = status
    state["activityAt"] = utc_now()
    state.update(values)
    atomic_write_json(state_path, state)


def wait_for_game_session(
    *,
    state_path: Path,
    process_name: str,
    wait_start_seconds: float,
    poll_seconds: float,
    allowed_roots: Iterable[Path],
) -> dict:
    deadline = time.monotonic() + wait_start_seconds
    while time.monotonic() < deadline:
        process_ids = process_ids_by_name(process_name)
        if process_ids:
            mark_state(
                state_path,
                "game_running",
                gameProcessIds=process_ids,
                gameStartedAt=utc_now(),
            )
            break
        time.sleep(poll_seconds)
    else:
        mark_state(state_path, "start_timeout")
        return restore_session_overlay(
            state_path=state_path,
            allowed_roots=allowed_roots,
        )

    while process_ids_by_name(process_name):
        time.sleep(poll_seconds)
    mark_state(state_path, "game_exited", gameExitedAt=utc_now())
    return restore_session_overlay(
        state_path=state_path,
        allowed_roots=allowed_roots,
    )


def default_local_low_root() -> Path:
    return (
        Path(os.environ["USERPROFILE"])
        / "AppData"
        / "LocalLow"
        / "EXNOA LLC_"
        / "ドットアビスX"
    )


def default_state_root() -> Path:
    return (
        Path(os.environ["LOCALAPPDATA"])
        / "CodexTools"
        / "dotabyss-localization"
        / "sessions"
    )


def inspect_entries(entries: Iterable[OverlayEntry]) -> dict:
    rows: list[dict] = []
    for entry in entries:
        overlay_sha = sha256_file(entry.overlay)
        target_sha = sha256_file(entry.target) if entry.target.is_file() else None
        rows.append(
            {
                "layer": entry.layer,
                "target": str(entry.target),
                "targetExists": entry.target.is_file(),
                "targetSha256": target_sha,
                "overlay": str(entry.overlay),
                "overlaySha256": overlay_sha,
                "alreadyApplied": target_sha == overlay_sha,
            }
        )
    return {
        "entryCount": len(rows),
        "alreadyAppliedCount": sum(row["alreadyApplied"] for row in rows),
        "entries": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Apply Dot Abyss X localized resources for one game process lifetime "
            "and restore the exact pre-session files after exit."
        )
    )
    parser.add_argument("mode", choices=("inspect", "arm", "recover"))
    parser.add_argument("--game-root", type=Path, required=True)
    parser.add_argument("--local-low-root", type=Path, default=default_local_low_root())
    parser.add_argument("--state-root", type=Path, default=default_state_root())
    parser.add_argument("--process-name", default=PROCESS_NAME)
    parser.add_argument("--wait-start-seconds", type=float, default=1800)
    parser.add_argument("--poll-seconds", type=float, default=1)
    args = parser.parse_args()

    project_root = Path(__file__).resolve().parents[1]
    entries, allowed_roots = build_default_entries(
        project_root=project_root,
        game_root=args.game_root.resolve(),
        local_low_root=args.local_low_root.resolve(),
    )

    if args.mode == "inspect":
        print(json.dumps(inspect_entries(entries), ensure_ascii=False, indent=2))
        return

    if process_ids_by_name(args.process_name):
        raise RuntimeError(
            f"{args.process_name} is running; session resources were not changed"
        )

    recovered = recover_incomplete_sessions(
        state_root=args.state_root,
        allowed_roots=allowed_roots,
    )
    if args.mode == "recover":
        print(json.dumps({"recovered": recovered}, ensure_ascii=False, indent=2))
        return

    state_path = apply_session_overlay(
        entries=entries,
        state_root=args.state_root,
        allowed_roots=allowed_roots,
    )
    mark_state(state_path, "armed", armedAt=utc_now())
    try:
        result = wait_for_game_session(
            state_path=state_path,
            process_name=args.process_name,
            wait_start_seconds=args.wait_start_seconds,
            poll_seconds=args.poll_seconds,
            allowed_roots=allowed_roots,
        )
    except BaseException:
        restore_session_overlay(
            state_path=state_path,
            allowed_roots=allowed_roots,
        )
        raise
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise
