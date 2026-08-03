from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
QUEUE_PATH = (
    PROJECT_ROOT.parent
    / "translation-work"
    / "runtime-live"
    / "queue.jsonl"
)
GAME_ROOT = Path(r"G:\DMMGame\dotabyss_x_cl")
GAME_CACHE_ROOT = GAME_ROOT / "ドットアビスX_Data" / "Caches"
BUILD_ROOT = PROJECT_ROOT / "build" / "story-textassets"
BUILD_REPORT = PROJECT_ROOT / "build" / "story-textassets-report.json"
DEPENDENCY_DIR = Path(os.environ.get("TEMP", ".")) / "codex-dotabyss-unitypy"
if DEPENDENCY_DIR.is_dir():
    sys.path.insert(0, str(DEPENDENCY_DIR))

try:
    import UnityPy
except ImportError:
    UnityPy = None


TOKEN_RE = re.compile(r"\{[^{}\r\n]+\}|<[^<>]+>")
TEXT_ASSET_PREFIX = "downloaded-textasset:"
BUNDLE_PREFIX = "downloaded-bundle:"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def token_multiset(value: str) -> list[str]:
    return sorted(TOKEN_RE.findall(value))


def line_break_count(value: str) -> int:
    return len(re.findall(r"\r\n|\r|\n", value))


def note_values(notes: list[str], prefix: str) -> list[str]:
    return [
        note[len(prefix) :]
        for note in notes
        if isinstance(note, str) and note.startswith(prefix)
    ]


def validate_story_pair(source: str, target: str, row_id: str) -> None:
    if not source or not target:
        raise RuntimeError(f"{row_id}: story source and target must be non-empty")
    if "<alpha" in source.casefold():
        raise RuntimeError(f"{row_id}: transient typewriter frame is not patchable")
    if token_multiset(source) != token_multiset(target):
        raise RuntimeError(f"{row_id}: story placeholder/rich-text token mismatch")
    if line_break_count(source) != line_break_count(target):
        raise RuntimeError(f"{row_id}: story line-break count mismatch")


def load_story_groups(
    queue_path: Path,
) -> tuple[
    dict[str, dict[str, dict[str, str]]],
    dict[str, Any],
]:
    groups: dict[str, dict[str, dict[str, str]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    pending_by_asset: dict[str, dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    reviewed_ids: set[str] = set()
    pending_ids: set[str] = set()

    for line_number, line in enumerate(
        queue_path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        if not line.strip():
            continue
        row = json.loads(line)
        row_id = str(row.get("id") or f"line-{line_number}")
        source = str(row.get("source") or "")
        target = str(row.get("target") or "")
        status = str(row.get("status") or "pending")
        notes = list(row.get("notes") or [])
        assets = note_values(notes, TEXT_ASSET_PREFIX)
        bundles = note_values(notes, BUNDLE_PREFIX)
        if not assets or not bundles:
            continue

        if status != "reviewed":
            pending_ids.add(row_id)
            for bundle in bundles:
                for asset in assets:
                    pending_by_asset[bundle][asset] += 1
            continue

        validate_story_pair(source, target, row_id)
        reviewed_ids.add(row_id)
        for bundle in bundles:
            for asset in assets:
                existing = groups[bundle][asset].get(source)
                if existing is not None and existing != target:
                    raise RuntimeError(
                        f"{row_id}: conflicting target for {bundle}/{asset}: {source}"
                    )
                groups[bundle][asset][source] = target

    return (
        {
            bundle: {
                asset: dict(replacements)
                for asset, replacements in assets.items()
            }
            for bundle, assets in groups.items()
        },
        {
            "reviewedSourceCount": len(reviewed_ids),
            "pendingSourceCount": len(pending_ids),
            "pendingByAsset": {
                bundle: dict(assets)
                for bundle, assets in pending_by_asset.items()
            },
        },
    )


def apply_exact_replacements(
    text: str,
    replacements: dict[str, str],
) -> tuple[str, dict[str, int]]:
    result = text
    counts: dict[str, int] = {}
    for source in sorted(replacements, key=len, reverse=True):
        count = result.count(source)
        if count <= 0:
            raise RuntimeError(f"reviewed story source was not found: {source}")
        result = result.replace(source, replacements[source])
        counts[source] = count
    return result, counts


def decode_script(raw: bytes | str) -> tuple[str, bool, bool]:
    if isinstance(raw, str):
        return raw.lstrip("\ufeff"), raw.startswith("\ufeff"), False
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    return raw.decode("utf-8-sig"), has_bom, True


def encode_script(text: str, has_bom: bool, was_bytes: bool) -> bytes | str:
    if not was_bytes:
        return ("\ufeff" if has_bom else "") + text
    encoded = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + encoded) if has_bom else encoded


def read_text_asset_script(data: Any) -> tuple[str, bool, bool]:
    raw = getattr(data, "m_Script", None)
    if not isinstance(raw, (bytes, str)):
        raise RuntimeError("TextAsset m_Script is neither bytes nor text")
    return decode_script(raw)


def load_session_source_overrides(
    state_path: Path | None,
    game_cache_root: Path,
) -> dict[Path, Path]:
    if state_path is None:
        return {}
    state = json.loads(state_path.read_text(encoding="utf-8"))
    session_dir = state_path.parent
    cache_root = game_cache_root.resolve()
    overrides: dict[Path, Path] = {}
    for row in state.get("entries", []):
        if row.get("layer") != "story-textassets" or not row.get("hadOriginal"):
            continue
        target = Path(str(row.get("target") or "")).resolve()
        try:
            relative = target.relative_to(cache_root)
        except ValueError:
            continue
        backup_relative = str(row.get("backupRelativePath") or "")
        if not backup_relative:
            raise RuntimeError(f"session story backup path is missing: {target}")
        backup = (session_dir / Path(backup_relative)).resolve()
        if not backup.is_file():
            raise FileNotFoundError(f"session story backup is missing: {backup}")
        expected = str(row.get("originalSha256") or "").upper()
        if not expected or sha256_file(backup) != expected:
            raise RuntimeError(f"session story backup hash mismatch: {backup}")
        overrides[relative] = backup
    return overrides


def build(
    *,
    queue_path: Path = QUEUE_PATH,
    game_cache_root: Path = GAME_CACHE_ROOT,
    build_root: Path = BUILD_ROOT,
    report_path: Path = BUILD_REPORT,
    selected_assets: set[str] | None = None,
    source_session_state: Path | None = None,
) -> dict[str, Any]:
    if UnityPy is None:
        raise RuntimeError(
            f"UnityPy is unavailable; expected local dependency at {DEPENDENCY_DIR}"
        )

    groups, queue_summary = load_story_groups(queue_path)
    pending_by_asset = queue_summary["pendingByAsset"]
    bundle_reports: list[dict[str, Any]] = []
    total_assets = 0
    total_sources = 0
    total_occurrences = 0
    source_overrides = load_session_source_overrides(
        source_session_state,
        game_cache_root,
    )

    for relative, asset_groups in sorted(groups.items()):
        selected_group = {
            asset: replacements
            for asset, replacements in asset_groups.items()
            if selected_assets is None or asset in selected_assets
        }
        if not selected_group:
            continue

        incomplete = [
            asset
            for asset in selected_group
            if pending_by_asset.get(relative, {}).get(asset, 0) > 0
        ]
        if incomplete:
            raise RuntimeError(
                "refusing partial story asset patch; pending translations remain: "
                + ", ".join(sorted(incomplete))
            )

        target_source_path = game_cache_root / Path(relative)
        if not target_source_path.is_file():
            raise FileNotFoundError(
                f"downloaded story bundle is missing: {target_source_path}"
            )
        source_path = source_overrides.get(Path(relative), target_source_path)
        source_sha = sha256_file(source_path)
        environment = UnityPy.load(str(source_path))
        found_assets: set[str] = set()
        asset_reports: list[dict[str, Any]] = []

        for obj in environment.objects:
            if obj.type.name != "TextAsset":
                continue
            data = obj.read()
            asset_name = str(getattr(data, "m_Name", "") or "")
            replacements = selected_group.get(asset_name)
            if not replacements:
                continue

            text, had_bom, was_bytes = read_text_asset_script(data)
            patched, counts = apply_exact_replacements(text, replacements)
            data.m_Script = encode_script(patched, had_bom, was_bytes)
            data.save()
            found_assets.add(asset_name)
            changed_occurrences = sum(counts.values())
            total_assets += 1
            total_sources += len(replacements)
            total_occurrences += changed_occurrences
            asset_reports.append(
                {
                    "name": asset_name,
                    "pathId": int(obj.path_id),
                    "sourceCount": len(replacements),
                    "changedOccurrenceCount": changed_occurrences,
                }
            )

        missing_assets = sorted(set(selected_group) - found_assets)
        if missing_assets:
            raise RuntimeError(
                f"TextAsset(s) missing from {relative}: {missing_assets}"
            )
        if sha256_file(source_path) != source_sha:
            raise RuntimeError(
                f"downloaded story bundle changed during build: {relative}"
            )

        output_path = build_root / Path(relative)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(environment.file.save(packer="lz4"))
        patched_sha = sha256_file(output_path)

        verification = UnityPy.load(str(output_path))
        verified_assets: dict[str, str] = {}
        for obj in verification.objects:
            if obj.type.name != "TextAsset":
                continue
            data = obj.read()
            asset_name = str(getattr(data, "m_Name", "") or "")
            if asset_name not in selected_group:
                continue
            text, _, _ = read_text_asset_script(data)
            verified_assets[asset_name] = text
        for asset_name, replacements in selected_group.items():
            verified = verified_assets.get(asset_name)
            if verified is None:
                raise RuntimeError(
                    f"patched TextAsset verification missing: {asset_name}"
                )
            for target in replacements.values():
                if target not in verified:
                    raise RuntimeError(
                        f"patched story target verification failed: {asset_name}"
                    )

        bundle_reports.append(
            {
                "relativePath": relative,
                "sourceSha256": source_sha,
                "patchedSha256": patched_sha,
                "sourceSize": source_path.stat().st_size,
                "patchedSize": output_path.stat().st_size,
                "textAssets": asset_reports,
            }
        )

    if selected_assets:
        built_assets = {
            item["name"]
            for bundle in bundle_reports
            for item in bundle["textAssets"]
        }
        missing_selected = sorted(selected_assets - built_assets)
        if missing_selected:
            raise RuntimeError(
                f"requested story TextAsset(s) were not built: {missing_selected}"
            )

    report = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "packageKind": "downloaded-story-textassets",
        "queuePath": str(queue_path.resolve()),
        "reviewedSourceCount": queue_summary["reviewedSourceCount"],
        "pendingSourceCount": queue_summary["pendingSourceCount"],
        "patchedBundleCount": len(bundle_reports),
        "patchedTextAssetCount": total_assets,
        "patchedSourceCount": total_sources,
        "changedOccurrenceCount": total_occurrences,
        "sourceOverrideCount": len(source_overrides),
        "sourceSessionState": (
            str(source_session_state.resolve())
            if source_session_state is not None
            else None
        ),
        "bundles": bundle_reports,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Build localized overlays for downloaded Dot Abyss X story TextAssets. "
            "This command never writes to the running game."
        )
    )
    parser.add_argument("mode", choices=("build",))
    parser.add_argument("--queue", type=Path, default=QUEUE_PATH)
    parser.add_argument("--game-cache-root", type=Path, default=GAME_CACHE_ROOT)
    parser.add_argument("--build-root", type=Path, default=BUILD_ROOT)
    parser.add_argument("--report", type=Path, default=BUILD_REPORT)
    parser.add_argument("--asset", action="append", default=[])
    parser.add_argument("--source-session-state", type=Path)
    args = parser.parse_args()
    result = build(
        queue_path=args.queue.resolve(),
        game_cache_root=args.game_cache_root.resolve(),
        build_root=args.build_root.resolve(),
        report_path=args.report.resolve(),
        selected_assets=set(args.asset) or None,
        source_session_state=(
            args.source_session_state.resolve()
            if args.source_session_state
            else None
        ),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
