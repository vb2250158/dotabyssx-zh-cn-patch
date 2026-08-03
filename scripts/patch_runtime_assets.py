from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT = PROJECT_ROOT.parent / "translation-work" / "runtime-assets"
SOURCE_PATH = WORK_ROOT / "source.jsonl"
TRANSLATION_PATH = WORK_ROOT / "translations.jsonl"
GAME_ROOT = Path(r"G:\DMMGame\dotabyss_x_cl")
GAME_CACHE_ROOT = GAME_ROOT / "ドットアビスX_Data" / "Caches"
BUILD_ROOT = PROJECT_ROOT / "build" / "runtime-assets"
BACKUP_ROOT = PROJECT_ROOT / "backups" / "runtime-assets"
BUILD_REPORT = PROJECT_ROOT / "build" / "runtime-assets-report.json"
DEPENDENCY_DIR = Path(os.environ.get("TEMP", ".")) / "codex-dotabyss-unitypy"
if DEPENDENCY_DIR.is_dir():
    sys.path.insert(0, str(DEPENDENCY_DIR))

try:
    import UnityPy
except ImportError as exc:
    raise SystemExit(
        f"UnityPy is unavailable; expected the existing local dependency at {DEPENDENCY_DIR}"
    ) from exc


TOKEN_RE = re.compile(r"\{[^{}\r\n]+\}|<[^<>]+>")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise RuntimeError(f"Required JSONL is missing: {path}")
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def token_multiset(value: str) -> list[str]:
    return sorted(TOKEN_RE.findall(value))


def line_break_count(value: str) -> int:
    return len(re.findall(r"\r\n|\r|\n", value))


def validate_translations(
    sources: list[dict[str, Any]],
    translations: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    source_by_id = {str(row["id"]): row for row in sources}
    if len(source_by_id) != len(sources):
        raise RuntimeError("Runtime asset source IDs are not unique.")
    translation_by_id = {str(row["id"]): row for row in translations}
    if len(translation_by_id) != len(translations):
        raise RuntimeError("Runtime asset translation IDs are not unique.")
    if set(source_by_id) != set(translation_by_id):
        missing = sorted(set(source_by_id) - set(translation_by_id))
        extra = sorted(set(translation_by_id) - set(source_by_id))
        raise RuntimeError(
            f"Runtime asset translation/source ID mismatch; missing={len(missing)}, extra={len(extra)}"
        )

    issues: list[str] = []
    for row_id, source_row in source_by_id.items():
        row = translation_by_id[row_id]
        source = str(source_row["source"])
        target = str(row.get("target") or "")
        status = str(row.get("status") or "pending")
        if str(row.get("source")) != source:
            issues.append(f"{row_id}: source changed")
        if status != "reviewed":
            issues.append(f"{row_id}: status is {status}, expected reviewed")
        if not target:
            issues.append(f"{row_id}: target is empty")
        if token_multiset(source) != token_multiset(target):
            issues.append(f"{row_id}: placeholder/rich-text token mismatch")
        if line_break_count(source) != line_break_count(target):
            issues.append(f"{row_id}: line-break count mismatch")
    if issues:
        preview = "\n".join(issues[:50])
        raise RuntimeError(
            f"Runtime asset translation validation failed with {len(issues)} issue(s):\n{preview}"
        )
    return translation_by_id


def get_field(tree: Any, path: list[str]) -> Any:
    value = tree
    for segment in path:
        if isinstance(value, dict):
            value = value[segment]
        elif isinstance(value, list):
            value = value[int(segment)]
        else:
            raise TypeError(f"Cannot descend through {type(value).__name__} at {segment}")
    return value


def set_field(tree: Any, path: list[str], replacement: str) -> None:
    value = tree
    for segment in path[:-1]:
        if isinstance(value, dict):
            value = value[segment]
        elif isinstance(value, list):
            value = value[int(segment)]
        else:
            raise TypeError(f"Cannot descend through {type(value).__name__} at {segment}")
    leaf = path[-1]
    if isinstance(value, dict):
        value[leaf] = replacement
    elif isinstance(value, list):
        value[int(leaf)] = replacement
    else:
        raise TypeError(f"Cannot replace through {type(value).__name__} at {leaf}")


def build(source_ids: set[str] | None = None) -> dict[str, Any]:
    sources = load_jsonl(SOURCE_PATH)
    translations = load_jsonl(TRANSLATION_PATH)
    translation_by_id = validate_translations(sources, translations)
    selected_sources = (
        [row for row in sources if str(row["id"]) in source_ids]
        if source_ids
        else sources
    )
    if source_ids:
        selected_ids = {str(row["id"]) for row in selected_sources}
        missing_ids = sorted(source_ids - selected_ids)
        if missing_ids:
            raise RuntimeError(
                f"Requested runtime-asset source IDs were not found: {missing_ids}"
            )

    operations_by_bundle: dict[str, list[dict[str, Any]]] = defaultdict(list)
    expected_hash_by_bundle: dict[str, str] = {}
    for source_row in selected_sources:
        target = str(translation_by_id[str(source_row["id"])]["target"])
        for location in source_row["locations"]:
            relative = str(location["bundleRelativePath"])
            expected_hash = str(location["bundleSha256"]).upper()
            previous = expected_hash_by_bundle.setdefault(relative, expected_hash)
            if previous != expected_hash:
                raise RuntimeError(f"Conflicting source hashes for bundle: {relative}")
            operations_by_bundle[relative].append(
                {
                    "id": str(source_row["id"]),
                    "source": str(source_row["source"]),
                    "target": target,
                    "pathId": int(location["pathId"]),
                    "fieldPath": list(location["fieldPath"]),
                }
            )

    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    bundle_reports: list[dict[str, Any]] = []
    total_occurrences = 0
    for relative in sorted(operations_by_bundle):
        source_path = GAME_CACHE_ROOT / relative
        if not source_path.exists():
            raise RuntimeError(f"Source bundle is missing: {source_path}")
        current_hash = sha256(source_path).upper()
        expected_hash = expected_hash_by_bundle[relative]
        if current_hash != expected_hash:
            raise RuntimeError(
                f"Source bundle changed; re-extract runtime assets before building: {relative}"
            )

        environment = UnityPy.load(str(source_path))
        objects_by_path_id = {obj.path_id: obj for obj in environment.objects}
        operations_by_object: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for operation in operations_by_bundle[relative]:
            operations_by_object[operation["pathId"]].append(operation)

        for path_id, operations in operations_by_object.items():
            obj = objects_by_path_id.get(path_id)
            if obj is None:
                raise RuntimeError(f"Object {path_id} is missing from {relative}")
            tree = obj.read_typetree()
            for operation in operations:
                current = get_field(tree, operation["fieldPath"])
                if current != operation["source"]:
                    raise RuntimeError(
                        f"Source mismatch in {relative}, object {path_id}, "
                        f"{'/'.join(operation['fieldPath'])}"
                    )
                set_field(tree, operation["fieldPath"], operation["target"])
                total_occurrences += 1
            obj.save_typetree(tree)

        output_path = BUILD_ROOT / relative
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(environment.file.save(packer="lz4"))

        verification = UnityPy.load(str(output_path))
        verification_objects = {obj.path_id: obj for obj in verification.objects}
        verified_trees: dict[int, Any] = {}
        for operation in operations_by_bundle[relative]:
            path_id = operation["pathId"]
            tree = verified_trees.get(path_id)
            if tree is None:
                obj = verification_objects.get(path_id)
                if obj is None:
                    raise RuntimeError(
                        f"Patched object {path_id} is missing from {relative}"
                    )
                tree = obj.read_typetree()
                verified_trees[path_id] = tree
            if get_field(tree, operation["fieldPath"]) != operation["target"]:
                raise RuntimeError(
                    f"Patched value verification failed in {relative}, object {path_id}"
                )

        bundle_reports.append(
            {
                "relativePath": relative,
                "sourceSha256": current_hash,
                "patchedSha256": sha256(output_path).upper(),
                "sourceSize": source_path.stat().st_size,
                "patchedSize": output_path.stat().st_size,
                "changedOccurrenceCount": len(operations_by_bundle[relative]),
            }
        )

    report = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "packageKind": (
            "runtime-assets-incremental" if source_ids else "runtime-assets-full"
        ),
        "sourceRowCount": len(selected_sources),
        "reviewedTranslationCount": len(selected_sources),
        "patchedBundleCount": len(bundle_reports),
        "changedOccurrenceCount": total_occurrences,
        "bundles": bundle_reports,
    }
    BUILD_REPORT.parent.mkdir(parents=True, exist_ok=True)
    BUILD_REPORT.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=destination.parent,
        prefix=f"{destination.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        shutil.copy2(source, temporary_path)
        os.replace(temporary_path, destination)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def install(source_ids: set[str] | None = None) -> dict[str, Any]:
    if is_game_running():
        raise RuntimeError("ドットアビスX is still running; exit the game before installation.")
    report = build(source_ids)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = BACKUP_ROOT / timestamp
    file_records: list[dict[str, Any]] = []
    for bundle in report["bundles"]:
        relative = str(bundle["relativePath"])
        source = GAME_CACHE_ROOT / relative
        patched = BUILD_ROOT / relative
        backup = backup_dir / "files" / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, backup)
        atomic_copy(patched, source)
        installed_hash = sha256(source).upper()
        if installed_hash != bundle["patchedSha256"]:
            raise RuntimeError(f"Installed hash verification failed: {relative}")
        file_records.append(
            {
                "relativePath": relative,
                "backupRelativePath": str(Path("files") / relative),
                "sourceSha256": bundle["sourceSha256"],
                "installedSha256": installed_hash,
            }
        )
    manifest = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "gameCacheRoot": str(GAME_CACHE_ROOT),
        "buildReport": str(BUILD_REPORT),
        "fileCount": len(file_records),
        "files": file_records,
    }
    manifest_path = backup_dir / "install-manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"installed": str(GAME_CACHE_ROOT), "manifest": str(manifest_path), **report}


def running_process_names() -> list[str]:
    try:
        import psutil
    except ImportError as exc:
        raise RuntimeError(
            "psutil is required for the game-running safety check."
        ) from exc
    names: list[str] = []
    for process in psutil.process_iter(["name"]):
        try:
            name = process.info.get("name") or ""
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        names.append(Path(name).stem)
    return names


def process_name() -> str:
    return "ドットアビスX"


def is_game_running() -> bool:
    expected_name = process_name().casefold()
    return any(name.casefold() == expected_name for name in running_process_names())


def restore(manifest_path: Path) -> dict[str, Any]:
    if is_game_running():
        raise RuntimeError("ドットアビスX is still running; exit the game before restore.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if Path(manifest["gameCacheRoot"]) != GAME_CACHE_ROOT:
        raise RuntimeError("Manifest gameCacheRoot does not match this X-edition cache.")
    for record in manifest["files"]:
        destination = GAME_CACHE_ROOT / record["relativePath"]
        if sha256(destination).upper() != record["installedSha256"]:
            raise RuntimeError(
                f"Installed bundle changed after patch; refusing restore: {record['relativePath']}"
            )
    for record in manifest["files"]:
        destination = GAME_CACHE_ROOT / record["relativePath"]
        backup = manifest_path.parent / record["backupRelativePath"]
        if sha256(backup).upper() != record["sourceSha256"]:
            raise RuntimeError(f"Backup hash mismatch: {backup}")
        atomic_copy(backup, destination)
    return {
        "restored": str(GAME_CACHE_ROOT),
        "manifest": str(manifest_path),
        "fileCount": len(manifest["files"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("build", "install", "restore"))
    parser.add_argument("--manifest", type=Path)
    parser.add_argument(
        "--source-id",
        action="append",
        default=[],
        help="Build/install only the named reviewed source ID; repeat as needed.",
    )
    args = parser.parse_args()
    source_ids = set(args.source_id) or None
    if args.mode == "build":
        result = build(source_ids)
    elif args.mode == "install":
        result = install(source_ids)
    else:
        if args.manifest is None:
            parser.error("restore requires --manifest")
        result = restore(args.manifest.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
