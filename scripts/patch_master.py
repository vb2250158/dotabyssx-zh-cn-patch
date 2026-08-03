from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import msgpack


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def discover_source() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("LOCALAPPDATA is unavailable; pass --source explicitly.")

    cache_dir = (
        Path(local_app_data).parent
        / "LocalLow"
        / "EXNOA LLC_"
        / "ドットアビスX"
        / "DownloadCache"
    )
    candidates = sorted(cache_dir.glob("*.dat"), key=lambda item: item.stat().st_mtime, reverse=True)
    valid: list[Path] = []
    for candidate in candidates:
        try:
            unpacked = msgpack.unpackb(candidate.read_bytes(), raw=False, strict_map_key=False)
        except Exception:
            continue
        if isinstance(unpacked, dict) and "m_characters" in unpacked:
            valid.append(candidate)

    if not valid:
        raise FileNotFoundError(f"No Dot Abyss X master data was found under {cache_dir}")
    if len(valid) > 1:
        names = ", ".join(str(item) for item in valid)
        raise RuntimeError(f"Multiple master data candidates were found; pass --source explicitly: {names}")
    return valid[0]


def load_translations(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schemaVersion") != 1:
        raise ValueError("Unsupported translation schemaVersion.")
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise ValueError("translations.entries must be an array.")
    return payload


def read_at_path(root: Any, path: list[Any]) -> Any:
    value = root
    for segment in path:
        value = value[segment]
    return value


def write_at_path(root: Any, path: list[Any], value: Any) -> None:
    if not path:
        raise ValueError("Translation path cannot be empty.")
    parent = root
    for segment in path[:-1]:
        parent = parent[segment]
    parent[path[-1]] = value


def build_patched(source_bytes: bytes, translation_payload: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    master = msgpack.unpackb(source_bytes, raw=False, strict_map_key=False)
    if not isinstance(master, dict):
        raise ValueError("Master data top-level value is not a map.")

    roundtrip = msgpack.packb(master, use_bin_type=True)
    if roundtrip != source_bytes:
        raise ValueError(
            "Unmodified MessagePack did not round-trip byte-for-byte; refusing to build an unsafe patch."
        )

    changes: list[dict[str, Any]] = []
    skipped_runtime_only: list[str] = []
    for entry in translation_payload["entries"]:
        entry_id = entry.get("id", "<unnamed>")
        path = entry.get("path")
        if path is None:
            skipped_runtime_only.append(entry_id)
            continue
        if not isinstance(path, list):
            raise ValueError(f"{entry_id}: path must be an array or null.")

        actual = read_at_path(master, path)
        expected = entry.get("source")
        target = entry.get("target")
        if actual != expected:
            raise ValueError(
                f"{entry_id}: source mismatch at {path!r}; expected {expected!r}, got {actual!r}."
            )
        if not isinstance(target, str):
            raise ValueError(f"{entry_id}: target must be a string.")

        write_at_path(master, path, target)
        changes.append(
            {
                "id": entry_id,
                "path": path,
                "source": expected,
                "target": target,
            }
        )

    patched = msgpack.packb(master, use_bin_type=True)
    verify = msgpack.unpackb(patched, raw=False, strict_map_key=False)
    for change in changes:
        actual = read_at_path(verify, change["path"])
        if actual != change["target"]:
            raise AssertionError(f"Post-build verification failed for {change['id']}.")

    report = {
        "schemaVersion": 1,
        "locale": translation_payload.get("locale"),
        "scope": translation_payload.get("scope"),
        "sourceSha256": sha256(source_bytes),
        "patchedSha256": sha256(patched),
        "sourceSize": len(source_bytes),
        "patchedSize": len(patched),
        "roundtripMatchesSource": True,
        "changedEntryCount": len(changes),
        "runtimeOnlyEntryCount": len(skipped_runtime_only),
        "runtimeOnlyEntries": skipped_runtime_only,
        "changes": changes,
    }
    return patched, report


def atomic_write(path: Path, data: bytes, source_stat: os.stat_result | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if source_stat is not None:
            os.utime(path, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
    finally:
        if temporary.exists():
            temporary.unlink()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build or install a reversible Dot Abyss X master-data patch.")
    parser.add_argument("--source", type=Path, help="Path to the source MessagePack .dat file.")
    parser.add_argument("--translations", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--apply", action="store_true", help="Back up and replace the source file.")
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--restore", type=Path, help="Restore this backup over --source.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    source = args.source.resolve() if args.source else discover_source().resolve()

    if args.restore:
        backup = args.restore.resolve()
        if not backup.is_file():
            raise FileNotFoundError(backup)
        source_stat = source.stat() if source.exists() else None
        atomic_write(source, backup.read_bytes(), source_stat)
        print(json.dumps({"restored": str(source), "backup": str(backup)}, ensure_ascii=False))
        return 0

    translation_payload = load_translations(args.translations.resolve())
    source_bytes = source.read_bytes()
    patched, report = build_patched(source_bytes, translation_payload)
    report["source"] = str(source)

    if args.apply:
        if not args.backup_dir:
            raise ValueError("--apply requires --backup-dir.")
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = args.backup_dir.resolve() / timestamp
        backup_dir.mkdir(parents=True, exist_ok=False)
        backup = backup_dir / source.name
        shutil.copy2(source, backup)
        report["backup"] = str(backup)
        source_stat = source.stat()
        atomic_write(source, patched, source_stat)
        report["installed"] = str(source)
    else:
        if not args.output:
            raise ValueError("Build mode requires --output.")
        output = args.output.resolve()
        atomic_write(output, patched)
        report["output"] = str(output)

    if args.report:
        report_path = args.report.resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
