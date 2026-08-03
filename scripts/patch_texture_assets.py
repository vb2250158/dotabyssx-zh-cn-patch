from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT = PROJECT_ROOT.parent / "translation-work" / "texture-audit"
EXTRACTION_MANIFEST = WORK_ROOT / "extraction-manifest.json"
LOCALIZED_MANIFEST = WORK_ROOT / "localized-manifest.json"
GAME_ROOT = Path(r"G:\DMMGame\dotabyss_x_cl")
GAME_DATA_ROOT = GAME_ROOT / "ドットアビスX_Data"
BUILD_ROOT = PROJECT_ROOT / "build" / "texture-assets"
BUILD_REPORT = PROJECT_ROOT / "build" / "texture-assets-report.json"
BACKUP_ROOT = PROJECT_ROOT / "backups" / "texture-assets"
DEPENDENCY_DIR = Path(os.environ.get("TEMP", ".")) / "codex-dotabyss-unitypy"
if DEPENDENCY_DIR.is_dir():
    sys.path.insert(0, str(DEPENDENCY_DIR))

try:
    import UnityPy
except ImportError as exc:
    raise SystemExit(
        f"UnityPy is unavailable; expected the existing local dependency at {DEPENDENCY_DIR}"
    ) from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def rgba_sha256(image: Image.Image) -> str:
    rgba = image.convert("RGBA")
    digest = hashlib.sha256()
    digest.update(rgba.width.to_bytes(4, "little"))
    digest.update(rgba.height.to_bytes(4, "little"))
    digest.update(rgba.tobytes())
    return digest.hexdigest().upper()


def image_error(
    actual: Image.Image,
    expected: Image.Image,
) -> dict[str, Any]:
    actual_rgba = actual.convert("RGBA")
    expected_rgba = expected.convert("RGBA")
    if actual_rgba.size != expected_rgba.size:
        raise RuntimeError(
            f"Image size mismatch: actual={actual_rgba.size}, expected={expected_rgba.size}"
        )
    difference = ImageChops.difference(actual_rgba, expected_rgba)
    statistics = ImageStat.Stat(difference)
    return {
        "meanAbsoluteError": [round(value, 6) for value in statistics.mean],
        "rootMeanSquareError": [round(value, 6) for value in statistics.rms],
        "extrema": [list(value) for value in difference.getextrema()],
    }


def within_localized_texture_tolerance(error: dict[str, Any]) -> bool:
    return (
        max(error["meanAbsoluteError"]) <= 5.0
        and max(error["rootMeanSquareError"]) <= 20.0
    )


def load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected a JSON object: {path}")
    return value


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
        last_error: PermissionError | None = None
        for attempt in range(15):
            try:
                os.replace(temporary_path, destination)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                if attempt == 14:
                    break
                time.sleep(0.5)
        if last_error is not None:
            # Some DMM game files permit content writes but deny replacement
            # of the directory entry. Preserve the existing file identity and
            # ACL as a guarded fallback; the caller has already made a backup
            # and will hash-check or roll back the result.
            for attempt in range(15):
                try:
                    with temporary_path.open("rb") as source_stream:
                        with destination.open("r+b") as destination_stream:
                            destination_stream.seek(0)
                            shutil.copyfileobj(
                                source_stream,
                                destination_stream,
                                length=1024 * 1024,
                            )
                            destination_stream.truncate()
                            destination_stream.flush()
                            os.fsync(destination_stream.fileno())
                    last_error = None
                    break
                except PermissionError as exc:
                    last_error = exc
                    if attempt == 14:
                        break
                    time.sleep(0.5)
            if last_error is not None:
                raise last_error
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def find_texture_object(
    environment: Any,
    path_id: int,
    name: str,
    width: int,
    height: int,
) -> tuple[Any, Any]:
    candidates = [
        obj
        for obj in environment.objects
        if obj.path_id == path_id and obj.type.name == "Texture2D"
    ]
    for obj in candidates:
        data = obj.read()
        if (
            str(getattr(data, "m_Name", "")) == name
            and int(getattr(data, "m_Width", -1)) == width
            and int(getattr(data, "m_Height", -1)) == height
        ):
            return obj, data
    raise RuntimeError(
        f"Texture2D not found: pathId={path_id}, name={name!r}, "
        f"size={width}x{height}"
    )


def validate_jobs() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    extraction = load_json(EXTRACTION_MANIFEST)
    localized = load_json(LOCALIZED_MANIFEST)
    if int(localized.get("version", 0)) != 1:
        raise RuntimeError("Localized texture manifest version must be 1.")
    jobs = localized.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise RuntimeError("Localized texture manifest has no jobs.")

    records_by_sha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in extraction.get("records", []):
        records_by_sha[str(record["outputPngSha256"]).upper()].append(record)

    seen: set[str] = set()
    locations_by_sha: dict[str, list[dict[str, Any]]] = {}
    validated: list[dict[str, Any]] = []
    for job in jobs:
        image_sha = str(job.get("imageSha256", "")).upper()
        if not image_sha or image_sha in seen:
            raise RuntimeError(f"Duplicate or empty imageSha256 job: {image_sha}")
        seen.add(image_sha)
        locations = records_by_sha.get(image_sha)
        if not locations:
            raise RuntimeError(f"Localized image is absent from extraction manifest: {image_sha}")

        localized_png = Path(str(job["localizedPng"])).expanduser().resolve()
        report_path = Path(str(job["report"])).expanduser().resolve()
        if not localized_png.is_file():
            raise RuntimeError(f"Localized PNG is missing: {localized_png}")
        if not report_path.is_file():
            raise RuntimeError(f"Localization report is missing: {report_path}")
        report = load_json(report_path)
        if report.get("status") != "ok":
            raise RuntimeError(f"Localization report is not ok: {report_path}")
        if int(report.get("changed_outside_allowed_regions", -1)) != 0:
            raise RuntimeError(f"Pixels changed outside allowed regions: {report_path}")

        with Image.open(localized_png) as image:
            width, height = image.size
            localized_rgba_sha = rgba_sha256(image)
        expected_width = int(locations[0]["width"])
        expected_height = int(locations[0]["height"])
        if (width, height) != (expected_width, expected_height):
            raise RuntimeError(
                f"Localized size mismatch for {localized_png}: "
                f"{width}x{height}, expected {expected_width}x{expected_height}"
            )
        validated.append(
            {
                "imageSha256": image_sha,
                "localizedPng": str(localized_png),
                "localizedRgbaSha256": localized_rgba_sha,
                "report": str(report_path),
                "locationCount": len(locations),
            }
        )
        locations_by_sha[image_sha] = locations
    return validated, locations_by_sha


def save_environment(environment: Any, source_path: Path) -> bytes:
    with source_path.open("rb") as stream:
        is_unityfs = stream.read(7) == b"UnityFS"
    if is_unityfs:
        return environment.file.save(packer="lz4")
    return environment.file.save()


def validate_rebased_texture_sources(
    environment: Any,
    operations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    comparisons: list[dict[str, Any]] = []
    for operation in operations:
        _, data = find_texture_object(
            environment,
            operation["pathId"],
            operation["name"],
            operation["width"],
            operation["height"],
        )
        with Image.open(operation["sourcePng"]) as source_image:
            source_error = image_error(data.image, source_image)
        with Image.open(operation["localizedPng"]) as localized_image:
            localized_error = image_error(data.image, localized_image)
        matches_source = all(
            value == 0 for value in source_error["meanAbsoluteError"]
        )
        # Previously installed BC7/ASTC textures are decompressed from a lossy
        # GPU format, so they need the same bounded comparison used by the
        # post-build verifier rather than bit-exact RGBA equality.
        matches_localized = within_localized_texture_tolerance(localized_error)
        if not matches_source and not matches_localized:
            raise RuntimeError(
                "Texture source pixels changed; re-extract before building: "
                f"{operation['name']}, pathId={operation['pathId']}, "
                f"sourceError={source_error}, localizedError={localized_error}"
            )
        comparisons.append(
            {
                "name": operation["name"],
                "pathId": operation["pathId"],
                "matchedBaseline": (
                    "source" if matches_source else "already-localized"
                ),
                "sourceError": source_error,
                "localizedError": localized_error,
            }
        )
    return comparisons


def build() -> dict[str, Any]:
    jobs, locations_by_sha = validate_jobs()
    operations_by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    source_hash_by_file: dict[str, str] = {}
    job_by_sha = {job["imageSha256"]: job for job in jobs}

    for image_sha, locations in locations_by_sha.items():
        for location in locations:
            relative = str(location["sourceRelativeFile"])
            source_sha = str(location["sourceSha256"]).upper()
            previous = source_hash_by_file.setdefault(relative, source_sha)
            if previous != source_sha:
                raise RuntimeError(f"Conflicting source hashes for {relative}")
            operations_by_file[relative].append(
                {
                    "imageSha256": image_sha,
                    "sourcePng": str(Path(location["outputPng"]).resolve()),
                    "localizedPng": job_by_sha[image_sha]["localizedPng"],
                    "localizedRgbaSha256": job_by_sha[image_sha][
                        "localizedRgbaSha256"
                    ],
                    "pathId": int(location["pathId"]),
                    "name": str(location["name"]),
                    "width": int(location["width"]),
                    "height": int(location["height"]),
                }
            )

    file_reports: list[dict[str, Any]] = []
    patched_locations = 0
    for relative in sorted(operations_by_file):
        source_path = GAME_DATA_ROOT / Path(relative)
        if not source_path.is_file():
            raise RuntimeError(f"Texture source file is missing: {source_path}")
        source_sha = sha256_file(source_path)
        environment = UnityPy.load(str(source_path))
        manifest_source_sha = source_hash_by_file[relative]
        source_rebased = source_sha != manifest_source_sha
        rebase_verification: list[dict[str, Any]] = []
        if source_rebased:
            # DMM updates can rewrite a UnityFS container while leaving the
            # localized Texture2D objects byte-for-byte identical. Rebase only
            # after comparing every target texture against its extracted source
            # PNG. A real texture change still requires a fresh audit.
            rebase_verification = validate_rebased_texture_sources(
                environment,
                operations_by_file[relative],
            )
        for operation in operations_by_file[relative]:
            _, data = find_texture_object(
                environment,
                operation["pathId"],
                operation["name"],
                operation["width"],
                operation["height"],
            )
            with Image.open(operation["localizedPng"]) as localized:
                data.image = localized.convert("RGBA")
            data.save()
            patched_locations += 1

        output_path = BUILD_ROOT / Path(relative)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(save_environment(environment, source_path))

        verification = UnityPy.load(str(output_path))
        verification_errors: list[dict[str, Any]] = []
        for operation in operations_by_file[relative]:
            _, data = find_texture_object(
                verification,
                operation["pathId"],
                operation["name"],
                operation["width"],
                operation["height"],
            )
            with Image.open(operation["localizedPng"]) as expected_image:
                error = image_error(data.image, expected_image)
            if not within_localized_texture_tolerance(error):
                raise RuntimeError(
                    f"Patched texture verification failed: {relative}, "
                    f"{operation['name']}, pathId={operation['pathId']}, "
                    f"error={error}"
                )
            verification_errors.append(
                {
                    "name": operation["name"],
                    "pathId": operation["pathId"],
                    **error,
                }
            )

        file_reports.append(
            {
                "relativePath": relative,
                "sourceSha256": source_sha,
                "manifestSourceSha256": manifest_source_sha,
                "sourceRebased": source_rebased,
                "rebaseVerification": rebase_verification,
                "patchedSha256": sha256_file(output_path),
                "sourceSize": source_path.stat().st_size,
                "patchedSize": output_path.stat().st_size,
                "patchedTextureCount": len(operations_by_file[relative]),
                "verificationErrors": verification_errors,
            }
        )

    report = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "packageKind": "localized-texture-assets",
        "localizedImageCount": len(jobs),
        "patchedFileCount": len(file_reports),
        "patchedTextureLocationCount": patched_locations,
        "files": file_reports,
    }
    BUILD_REPORT.parent.mkdir(parents=True, exist_ok=True)
    BUILD_REPORT.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def running_process_names() -> list[str]:
    try:
        import psutil
    except ImportError as exc:
        raise RuntimeError("psutil is required for the game-running safety check.") from exc
    names: list[str] = []
    for process in psutil.process_iter(["name"]):
        try:
            name = process.info.get("name") or ""
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        names.append(Path(name).stem)
    return names


def is_game_running() -> bool:
    expected = "ドットアビスx".casefold()
    return any(name.casefold() == expected for name in running_process_names())


def install() -> dict[str, Any]:
    if is_game_running():
        raise RuntimeError("ドットアビスX is still running; exit before texture installation.")
    report = build()
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = BACKUP_ROOT / timestamp
    records: list[dict[str, Any]] = []
    try:
        for file_report in report["files"]:
            relative = str(file_report["relativePath"])
            destination = GAME_DATA_ROOT / Path(relative)
            patched = BUILD_ROOT / Path(relative)
            backup = backup_dir / "files" / Path(relative)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, backup)
            atomic_copy(patched, destination)
            installed_sha = sha256_file(destination)
            if installed_sha != file_report["patchedSha256"]:
                raise RuntimeError(f"Installed texture file hash mismatch: {relative}")
            records.append(
                {
                    "relativePath": relative,
                    "backupRelativePath": str(Path("files") / Path(relative)),
                    "sourceSha256": file_report["sourceSha256"],
                    "installedSha256": installed_sha,
                }
            )
    except Exception as install_error:
        rollback_errors: list[str] = []
        for record in reversed(records):
            relative = str(record["relativePath"])
            destination = GAME_DATA_ROOT / Path(relative)
            backup = backup_dir / Path(record["backupRelativePath"])
            try:
                atomic_copy(backup, destination)
                if sha256_file(destination) != record["sourceSha256"]:
                    raise RuntimeError("restored hash mismatch")
            except Exception as rollback_error:
                rollback_errors.append(f"{relative}: {rollback_error}")
        failure_manifest = {
            "schemaVersion": 1,
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "status": "rolled-back" if not rollback_errors else "rollback-failed",
            "installError": f"{type(install_error).__name__}: {install_error}",
            "rolledBackFileCount": len(records) - len(rollback_errors),
            "rollbackErrors": rollback_errors,
        }
        failure_path = backup_dir / "failed-install.json"
        failure_path.parent.mkdir(parents=True, exist_ok=True)
        failure_path.write_text(
            json.dumps(failure_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if rollback_errors:
            raise RuntimeError(
                f"Texture install failed and rollback was incomplete: {failure_path}"
            ) from install_error
        raise RuntimeError(
            f"Texture install failed; all changed files were rolled back: {failure_path}"
        ) from install_error

    manifest = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "gameDataRoot": str(GAME_DATA_ROOT),
        "buildReport": str(BUILD_REPORT),
        "fileCount": len(records),
        "files": records,
    }
    manifest_path = backup_dir / "install-manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"manifest": str(manifest_path), **report}


def restore(manifest_path: Path) -> dict[str, Any]:
    if is_game_running():
        raise RuntimeError("ドットアビスX is still running; exit before texture restore.")
    manifest = load_json(manifest_path)
    if Path(manifest["gameDataRoot"]) != GAME_DATA_ROOT:
        raise RuntimeError("Manifest gameDataRoot does not match this X-edition game.")
    for record in manifest["files"]:
        destination = GAME_DATA_ROOT / Path(record["relativePath"])
        if sha256_file(destination) != record["installedSha256"]:
            raise RuntimeError(
                f"Installed file changed; refusing restore: {record['relativePath']}"
            )
    for record in manifest["files"]:
        destination = GAME_DATA_ROOT / Path(record["relativePath"])
        backup = manifest_path.parent / Path(record["backupRelativePath"])
        if sha256_file(backup) != record["sourceSha256"]:
            raise RuntimeError(f"Backup hash mismatch: {backup}")
        atomic_copy(backup, destination)
    return {
        "manifest": str(manifest_path),
        "restoredFileCount": len(manifest["files"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("build", "install", "restore"))
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    if args.mode == "build":
        result = build()
    elif args.mode == "install":
        result = install()
    else:
        if args.manifest is None:
            parser.error("restore requires --manifest")
        result = restore(args.manifest.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
