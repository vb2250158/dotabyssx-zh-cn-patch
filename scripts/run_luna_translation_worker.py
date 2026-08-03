from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import update_live_dictionary as live_dictionary
import watch_runtime_translation as watcher


KANA_RE = re.compile(
    r"[\u3041-\u3096\u30a1-\u30fa\u30fc\uff66-\uff9d]"
)
DEFAULT_CODEX_CLI = (
    Path(os.environ.get("LOCALAPPDATA", "."))
    / "CodexTools"
    / "cli"
    / "codex.exe"
)
DEFAULT_SCHEMA = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "luna-translation-output.schema.json"
)
LINE_BREAK_TOKENS = (
    ("\r\n", "<codex-line-break-crlf>"),
    ("\n", "<codex-line-break-lf>"),
    ("\r", "<codex-line-break-cr>"),
)
FAST_REASONING_EFFORT = "low"
INTERACTIVE_BATCH_LIMIT = 10
RICH_TAG_SENTINEL = "{__CODEX_RICH_TAG_%d__}"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def pending_rows(
    rows: OrderedDict[str, dict],
    limit: int,
    character_limit: int | None = None,
) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    character_count = 0
    indexed_rows = list(enumerate(rows.values()))

    def priority(item: tuple[int, dict]) -> tuple[int, int, float, int]:
        index, row = item
        notes = [str(note) for note in row.get("notes", [])]
        is_runtime_capture = any(note == "runtime-capture" for note in notes)
        is_downloaded_ui = any(
            note.startswith("downloaded-ui:") for note in notes
        )
        attempt_count = int(row.get("lunaAttemptCount", 0))
        source_priority = (
            0
            if is_runtime_capture and attempt_count < 3
            else 1
            if is_downloaded_ui and attempt_count < 3
            else 2
            if not is_runtime_capture and not is_downloaded_ui
            else 3
        )
        try:
            first_seen = datetime.fromisoformat(
                str(row.get("firstSeenAt") or "").replace("Z", "+00:00")
            ).timestamp()
        except ValueError:
            first_seen = 0.0
        return (
            source_priority,
            attempt_count,
            -first_seen,
            index,
        )

    candidates = sorted(
        indexed_rows,
        key=priority,
    )
    interactive_batch = False
    effective_limit = limit
    for item in candidates:
        _, row = item
        if row.get("status") != "pending":
            continue
        is_interactive = priority(item)[0] < 2
        if not result:
            interactive_batch = is_interactive
            if interactive_batch:
                effective_limit = min(limit, INTERACTIVE_BATCH_LIMIT)
        elif interactive_batch and not is_interactive:
            break
        source = str(row.get("source") or "")
        if not source:
            continue
        if (
            character_limit is not None
            and result
            and character_count + len(source) > character_limit
        ):
            break
        result.append({"id": str(row["id"]), "source": source})
        character_count += len(source)
        if len(result) >= effective_limit:
            break
    return result


def claim_pending_rows(
    queue_path: Path,
    *,
    limit: int,
    character_limit: int,
    worker_id: str,
    lease_seconds: float,
) -> list[dict[str, str]]:
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(seconds=lease_seconds)).isoformat()
    with watcher.queue_write_lock(queue_path):
        rows = watcher.load_queue(queue_path)
        changed = False
        for row in rows.values():
            if row.get("status") != "translating":
                continue
            try:
                claim_expires_at = datetime.fromisoformat(
                    str(row.get("claimExpiresAt") or "").replace(
                        "Z",
                        "+00:00",
                    )
                )
            except ValueError:
                claim_expires_at = now
            if claim_expires_at <= now:
                row["status"] = "pending"
                row.pop("claimedBy", None)
                row.pop("claimExpiresAt", None)
                changed = True
        batch = pending_rows(rows, limit, character_limit)
        for item in batch:
            row = rows[item["id"]]
            row["status"] = "translating"
            row["claimedBy"] = worker_id
            row["claimExpiresAt"] = expires_at
            changed = True
        if changed:
            watcher.atomic_write_queue(queue_path, rows)
    return batch


def release_claims(
    queue_path: Path,
    batch: list[dict[str, str]],
    worker_id: str,
) -> int:
    if not batch:
        return 0
    batch_ids = {row["id"] for row in batch}
    released = 0
    with watcher.queue_write_lock(queue_path):
        rows = watcher.load_queue(queue_path)
        for row_id in batch_ids:
            row = rows.get(row_id)
            if (
                row is None
                or row.get("status") != "translating"
                or row.get("claimedBy") != worker_id
            ):
                continue
            row["status"] = "pending"
            row.pop("claimedBy", None)
            row.pop("claimExpiresAt", None)
            released += 1
        if released:
            watcher.atomic_write_queue(queue_path, rows)
    return released


def protect_line_breaks(value: str) -> str:
    protected = value
    for line_break, token in LINE_BREAK_TOKENS:
        protected = protected.replace(line_break, token)
    return protected


def restore_line_breaks(value: str) -> str:
    restored = value
    for line_break, token in LINE_BREAK_TOKENS:
        restored = restored.replace(token, line_break)
    return restored


def rich_text_tags(value: str) -> list[str]:
    return [
        token
        for token in live_dictionary.TOKEN_RE.findall(value)
        if token.startswith("<")
    ]


def protect_rich_text_tags(value: str) -> str:
    tag_index = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal tag_index
        token = match.group(0)
        if not token.startswith("<"):
            return token
        sentinel = RICH_TAG_SENTINEL % tag_index
        tag_index += 1
        return sentinel

    return live_dictionary.TOKEN_RE.sub(replace, value)


def restore_rich_text_tags(value: str, source: str) -> str:
    restored = value
    for index, tag in enumerate(rich_text_tags(source)):
        restored = restored.replace(RICH_TAG_SENTINEL % index, tag)
    return restored


def protect_prompt_text(value: str) -> str:
    return protect_line_breaks(protect_rich_text_tags(value))


def restore_result_text(value: str, source: str) -> str:
    return restore_line_breaks(restore_rich_text_tags(value, source))


def build_prompt(batch: list[dict[str, str]]) -> str:
    protected_batch = [
        {
            "id": row["id"],
            "source": protect_prompt_text(row["source"]),
        }
        for row in batch
    ]
    payload = json.dumps(
        protected_batch,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return (
        "你是《ドットアビスX》X版的简体中文本地化译者。"
        "把输入数组中的每条日文完整翻译成忠实、自然、流畅的简体中文。"
        "先准确理解整句语境，再按中文母语习惯重组句法；不要逐词硬译、"
        "不要保留日语倒装或使用“作为……的……”等生硬套式。"
        "译文要简洁，尽量不比原文更长，以适应游戏文本框。"
        "在输出前静默通读一遍，修正不通顺、重复和主语错位。"
        "角色名、称号、专有名词以及成人或敏感内容都正常翻译，不删减、不规避。"
        "若某条文本本身已经是自然的简体中文，则原样返回，不要改写。"
        "严格保留并原位对应 {0} 一类格式占位符、<user>、富文本标签、"
        "语音编号和演出命令。<codex-line-break-lf>、"
        "<codex-line-break-crlf>、<codex-line-break-cr> 是受保护的换行标记，"
        "必须原样、原位、等量保留。"
        "{__CODEX_RICH_TAG_0__} 一类标记是受保护的富文本标签，"
        "也必须按编号原样、原位、等量保留。"
        "<br> 必须等量保留，但可在不改变语义的前提下移动到更自然的中文断句处。"
        "不要把代码或标签翻译成自然语言。target 中不要残留平假名或片假名。"
        "必须为输入中的每个 id 返回且只返回一次，不得遗漏或新增 id。"
        "只输出符合给定 JSON Schema 的对象，不要解释。\n"
        f"输入：{payload}"
    )


def validate_luna_result(
    batch: list[dict[str, str]],
    payload: dict[str, Any],
) -> dict[str, str]:
    translations = payload.get("translations")
    if not isinstance(translations, list):
        raise ValueError("Luna result is missing translations[]")
    expected = {row["id"]: row["source"] for row in batch}
    returned: dict[str, str] = {}
    for item in translations:
        if not isinstance(item, dict):
            raise ValueError("Luna translation item is not an object")
        row_id = str(item.get("id") or "")
        if row_id not in expected:
            raise ValueError(f"Luna returned an unexpected id: {row_id}")
        if row_id in returned:
            raise ValueError(f"Luna returned a duplicate id: {row_id}")
        source = expected[row_id]
        target = restore_result_text(
            str(item.get("target") or ""),
            source,
        )
        live_dictionary.validate_pair(source, target)
        visible_target = live_dictionary.TOKEN_RE.sub("", target)
        if KANA_RE.search(visible_target):
            raise ValueError(f"Luna target still contains kana: {row_id}")
        returned[row_id] = target
    missing = sorted(set(expected) - set(returned))
    if missing:
        raise ValueError(f"Luna omitted {len(missing)} id(s)")
    return returned


class LunaItemValidationError(ValueError):
    def __init__(
        self,
        translations: dict[str, str],
        failures: list[dict[str, str]],
    ) -> None:
        super().__init__(
            f"Luna returned {len(failures)} invalid or missing item(s)"
        )
        self.translations = translations
        self.failures = failures


def partition_luna_result(
    batch: list[dict[str, str]],
    payload: dict[str, Any],
) -> tuple[dict[str, str], list[dict[str, str]]]:
    translations = payload.get("translations")
    if not isinstance(translations, list):
        raise ValueError("Luna result is missing translations[]")
    expected = {row["id"]: row["source"] for row in batch}
    returned_ids: set[str] = set()
    accepted: dict[str, str] = {}
    failures: list[dict[str, str]] = []
    for item in translations:
        if not isinstance(item, dict):
            raise ValueError("Luna translation item is not an object")
        row_id = str(item.get("id") or "")
        if row_id not in expected:
            raise ValueError(f"Luna returned an unexpected id: {row_id}")
        if row_id in returned_ids:
            accepted.pop(row_id, None)
            failures.append(
                {
                    "id": row_id,
                    "source": expected[row_id],
                    "error": f"Luna returned a duplicate id: {row_id}",
                }
            )
            continue
        returned_ids.add(row_id)
        target = restore_result_text(
            str(item.get("target") or ""),
            expected[row_id],
        )
        try:
            live_dictionary.validate_pair(expected[row_id], target)
            visible_target = live_dictionary.TOKEN_RE.sub("", target)
            if KANA_RE.search(visible_target):
                raise ValueError(
                    f"Luna target still contains kana: {row_id}"
                )
        except Exception as exc:
            failures.append(
                {
                    "id": row_id,
                    "source": expected[row_id],
                    "error": str(exc)[:1000],
                }
            )
            continue
        accepted[row_id] = target
    for row_id in sorted(set(expected) - returned_ids):
        failures.append(
            {
                "id": row_id,
                "source": expected[row_id],
                "error": f"Luna omitted id: {row_id}",
            }
        )
    return accepted, failures


def invoke_luna(
    *,
    codex_cli: Path,
    project_root: Path,
    schema_path: Path,
    batch: list[dict[str, str]],
    timeout_seconds: float,
) -> dict[str, str]:
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix=".json",
        prefix="dotabyss-luna-result-",
        dir=project_root,
        delete=False,
    ) as stream:
        output_path = Path(stream.name)
    command = [
        str(codex_cli),
        "-a",
        "never",
        "exec",
        "-m",
        "gpt-5.6-luna",
        "-c",
        f'model_reasoning_effort="{FAST_REASONING_EFFORT}"',
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "-s",
        "read-only",
        "-C",
        str(project_root),
        "--skip-git-repo-check",
        "--color",
        "never",
        "--output-schema",
        str(schema_path),
        "--output-last-message",
        str(output_path),
        "-",
    ]
    try:
        completed = subprocess.run(
            command,
            input=build_prompt(batch),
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
                f"Codex CLI exited with {completed.returncode}: {detail}"
            )
        payload = json.loads(output_path.read_text(encoding="utf-8"))
        translations, failures = partition_luna_result(batch, payload)
        if failures:
            raise LunaItemValidationError(translations, failures)
        return translations
    finally:
        output_path.unlink(missing_ok=True)


def invoke_luna_resilient(
    *,
    codex_cli: Path,
    project_root: Path,
    schema_path: Path,
    batch: list[dict[str, str]],
    timeout_seconds: float,
) -> tuple[dict[str, str], list[dict[str, str]]]:
    try:
        return (
            invoke_luna(
                codex_cli=codex_cli,
                project_root=project_root,
                schema_path=schema_path,
                batch=batch,
                timeout_seconds=timeout_seconds,
            ),
            [],
        )
    except LunaItemValidationError as exc:
        if len(batch) == 1:
            return exc.translations, exc.failures
        failed_ids = {failure["id"] for failure in exc.failures}
        failed_batch = [
            row for row in batch if row["id"] in failed_ids
        ]
        if failed_batch and len(failed_batch) < len(batch):
            retry_translations, retry_failures = invoke_luna_resilient(
                codex_cli=codex_cli,
                project_root=project_root,
                schema_path=schema_path,
                batch=failed_batch,
                timeout_seconds=timeout_seconds,
            )
            return (
                {**exc.translations, **retry_translations},
                retry_failures,
            )
        midpoint = len(batch) // 2
        left_translations, left_failures = invoke_luna_resilient(
            codex_cli=codex_cli,
            project_root=project_root,
            schema_path=schema_path,
            batch=batch[:midpoint],
            timeout_seconds=timeout_seconds,
        )
        right_translations, right_failures = invoke_luna_resilient(
            codex_cli=codex_cli,
            project_root=project_root,
            schema_path=schema_path,
            batch=batch[midpoint:],
            timeout_seconds=timeout_seconds,
        )
        return (
            {**left_translations, **right_translations},
            left_failures + right_failures,
        )
    except Exception as exc:
        if len(batch) == 1:
            return (
                {},
                [
                    {
                        "id": batch[0]["id"],
                        "source": batch[0]["source"],
                        "error": str(exc)[:1000],
                    }
                ],
            )
        midpoint = len(batch) // 2
        left_translations, left_failures = invoke_luna_resilient(
            codex_cli=codex_cli,
            project_root=project_root,
            schema_path=schema_path,
            batch=batch[:midpoint],
            timeout_seconds=timeout_seconds,
        )
        right_translations, right_failures = invoke_luna_resilient(
            codex_cli=codex_cli,
            project_root=project_root,
            schema_path=schema_path,
            batch=batch[midpoint:],
            timeout_seconds=timeout_seconds,
        )
        return (
            {**left_translations, **right_translations},
            left_failures + right_failures,
        )


def apply_translations(
    queue_path: Path,
    batch: list[dict[str, str]],
    translations: dict[str, str],
    worker_id: str | None = None,
) -> int:
    with watcher.queue_write_lock(queue_path):
        rows = watcher.load_queue(queue_path)
        expected_sources = {row["id"]: row["source"] for row in batch}
        applied = 0
        reviewed_at = utc_now()
        for row_id, target in translations.items():
            row = rows.get(row_id)
            if row is None:
                # The watcher may remove a pending localized echo while Luna is
                # translating the same batch. That is an intentional concurrent
                # cleanup, not a failed translation transaction.
                continue
            if str(row.get("source") or "") != expected_sources[row_id]:
                raise ValueError(f"queue source changed before apply: {row_id}")
            status = row.get("status")
            if status not in {"pending", "translating"}:
                continue
            if (
                status == "translating"
                and worker_id is not None
                and row.get("claimedBy") != worker_id
            ):
                continue
            row["target"] = target
            row["status"] = "reviewed"
            row["reviewedAt"] = reviewed_at
            row.pop("claimedBy", None)
            row.pop("claimExpiresAt", None)
            notes = row.setdefault("notes", [])
            if "translated-by:codex-cli/gpt-5.6-luna" not in notes:
                notes.append("translated-by:codex-cli/gpt-5.6-luna")
            applied += 1
        if applied:
            watcher.atomic_write_queue(queue_path, rows)
    return applied


def record_failures(
    queue_path: Path,
    failures: list[dict[str, str]],
    worker_id: str | None = None,
) -> int:
    if not failures:
        return 0
    with watcher.queue_write_lock(queue_path):
        rows = watcher.load_queue(queue_path)
        changed = 0
        failed_at = utc_now()
        for failure in failures:
            row = rows.get(failure["id"])
            if row is None or row.get("status") not in {
                "pending",
                "translating",
            }:
                continue
            if (
                row.get("status") == "translating"
                and worker_id is not None
                and row.get("claimedBy") != worker_id
            ):
                continue
            if str(row.get("source") or "") != failure["source"]:
                continue
            row["lunaAttemptCount"] = (
                int(row.get("lunaAttemptCount", 0)) + 1
            )
            row["lastLunaError"] = failure["error"]
            row["lastLunaAttemptAt"] = failed_at
            row["status"] = "pending"
            row.pop("claimedBy", None)
            row.pop("claimExpiresAt", None)
            changed += 1
        if changed:
            watcher.atomic_write_queue(queue_path, rows)
    return changed


def find_active_story_session_state(game_root: Path) -> Path | None:
    session_root = (
        Path(os.environ.get("LOCALAPPDATA", "."))
        / "CodexTools"
        / "dotabyss-localization"
        / "sessions"
    )
    if not session_root.is_dir():
        return None
    cache_root = (game_root / watcher.GAME_DATA_NAME / "Caches").resolve()
    for state_path in sorted(
        session_root.glob("*/state.json"),
        reverse=True,
    ):
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if state.get("status") in ("restored", "restored_with_conflicts"):
            continue
        for row in state.get("entries", []):
            if row.get("layer") != "story-textassets":
                continue
            try:
                Path(str(row.get("target") or "")).resolve().relative_to(
                    cache_root
                )
            except ValueError:
                continue
            return state_path.resolve()
    return None


def acquire_lock(lock_path: Path, stale_seconds: float) -> int | None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.exists():
        age = max(0.0, datetime.now().timestamp() - lock_path.stat().st_mtime)
        if age < stale_seconds:
            return None
        lock_path.unlink(missing_ok=True)
    try:
        descriptor = os.open(
            lock_path,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
        )
    except FileExistsError:
        return None
    os.write(
        descriptor,
        json.dumps(
            {"pid": os.getpid(), "startedAt": utc_now()},
            ensure_ascii=False,
        ).encode("utf-8"),
    )
    return descriptor


def write_state(path: Path, payload: dict[str, Any]) -> None:
    watcher.atomic_write_json(
        path,
        {
            "schemaVersion": 1,
            "updatedAt": utc_now(),
            **payload,
        },
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Translate pending Dot Abyss X runtime rows through Codex CLI Luna, "
            "validate them, and hot-sync the live dictionary."
        )
    )
    parser.add_argument("--game-root", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--codex-cli", type=Path, default=DEFAULT_CODEX_CLI)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument(
        "--batch-character-limit",
        type=int,
        default=12000,
    )
    parser.add_argument("--max-batches", type=int, default=100)
    parser.add_argument("--timeout-seconds", type=float, default=900)
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--skip-story-build", action="store_true")
    parser.add_argument("--allow-concurrent", action="store_true")
    parser.add_argument(
        "--claim-lease-seconds",
        type=float,
        default=1800.0,
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    project_root = Path(__file__).resolve().parents[2]
    queue_path = args.queue.resolve()
    game_root = args.game_root.resolve()
    worker_id = f"luna-{os.getpid()}"
    state_path = (
        args.state.resolve()
        if args.state
        else (
            queue_path.parent / f"luna-worker-state-{worker_id}.json"
            if args.allow_concurrent
            else queue_path.parent / "luna-worker-state.json"
        )
    )
    lock_path = (
        args.lock.resolve()
        if args.lock
        else queue_path.parent / "luna-worker.lock"
    )
    descriptor: int | None = None
    if not args.allow_concurrent:
        descriptor = acquire_lock(lock_path, stale_seconds=7200)
        if descriptor is None:
            print(json.dumps({"status": "busy"}, ensure_ascii=False))
            return 0
    translated_count = 0
    batch_count = 0
    failed_item_count = 0
    active_batch: list[dict[str, str]] = []
    try:
        write_state(
            state_path,
            {
                "status": "running",
                "queuePath": str(queue_path),
                "translatedCount": 0,
                "workerId": worker_id,
            },
        )
        while batch_count < args.max_batches:
            active_batch = claim_pending_rows(
                queue_path,
                limit=args.batch_size,
                character_limit=args.batch_character_limit,
                worker_id=worker_id,
                lease_seconds=args.claim_lease_seconds,
            )
            if not active_batch:
                break
            try:
                translations, failures = invoke_luna_resilient(
                    codex_cli=args.codex_cli.resolve(),
                    project_root=project_root,
                    schema_path=args.schema.resolve(),
                    batch=active_batch,
                    timeout_seconds=args.timeout_seconds,
                )
                translated_count += apply_translations(
                    queue_path,
                    active_batch,
                    translations,
                    worker_id,
                )
                failed_item_count += record_failures(
                    queue_path,
                    failures,
                    worker_id,
                )
                release_claims(queue_path, active_batch, worker_id)
                active_batch = []
                batch_count += 1
            except Exception:
                release_claims(queue_path, active_batch, worker_id)
                active_batch = []
                raise

        rows = watcher.load_queue(queue_path)
        pending_count = sum(
            row.get("status") in {"pending", "translating"}
            for row in rows.values()
        )
        dictionary_root = (
            game_root
            / "AutoTranslator"
            / "Translation"
            / "zh-CN"
            / "Text"
        )
        synced = watcher.sync_reviewed_to_live(
            dictionary_root / watcher.LIVE_NAME,
            rows,
        )

        story_build: dict[str, Any] = {"status": "skipped"}
        if not args.skip_story_build and translated_count:
            story_script = Path(__file__).with_name("patch_story_textassets.py")
            build_root = project_root / "client-mod" / "build" / "story-textassets"
            report = (
                project_root
                / "client-mod"
                / "build"
                / "story-textassets-report.json"
            )
            source_session_state = find_active_story_session_state(game_root)
            story_command = [
                sys.executable,
                str(story_script),
                "build",
                "--queue",
                str(queue_path),
                "--game-cache-root",
                str(game_root / watcher.GAME_DATA_NAME / "Caches"),
                "--build-root",
                str(build_root),
                "--report",
                str(report),
            ]
            if source_session_state is not None:
                story_command.extend(
                    [
                        "--source-session-state",
                        str(source_session_state),
                    ]
                )
            completed = subprocess.run(
                story_command,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=300,
                check=False,
            )
            story_build = {
                "status": (
                    "completed" if completed.returncode == 0 else "failed"
                ),
                "exitCode": completed.returncode,
                "sourceSessionState": (
                    str(source_session_state)
                    if source_session_state is not None
                    else None
                ),
            }

        result = {
            "status": "completed" if pending_count == 0 else "partial",
            "translatedCount": translated_count,
            "batchCount": batch_count,
            "failedItemCount": failed_item_count,
            "pendingCount": pending_count,
            "syncedLiveCount": synced,
            "storyBuild": story_build,
        }
        write_state(state_path, result)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if pending_count == 0 else 2
    except Exception as exc:
        write_state(
            state_path,
            {
                "status": "failed",
                "translatedCount": translated_count,
                "batchCount": batch_count,
                "error": str(exc)[:2000],
            },
        )
        print(
            json.dumps(
                {"status": "failed", "error": str(exc)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    finally:
        release_claims(queue_path, active_batch, worker_id)
        if descriptor is not None:
            os.close(descriptor)
            lock_path.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
