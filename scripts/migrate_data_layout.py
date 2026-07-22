"""Safely migrate repository data directories into the consolidated ``data/`` tree."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class LayoutMigrationError(RuntimeError):
    """Raised when the filesystem is not in a safe layout-migration state."""


@dataclass(frozen=True)
class DirectoryMove:
    source: Path
    target: Path


_NEW_DATA_CHILDREN = frozenset({"raw", "cleaned", "translated", "memory", "audio", "rag_eval"})


def _pre_moves(root: Path) -> tuple[DirectoryMove, ...]:
    return (
        DirectoryMove(root / "data" / "雜談", root / "data" / "raw" / "雜談"),
        DirectoryMove(root / "data_cleaned", root / "data" / "cleaned"),
        DirectoryMove(root / "data_translated", root / "data" / "translated"),
        DirectoryMove(root / "data_memory", root / "data" / "memory"),
        DirectoryMove(root / "wav", root / "data" / "audio" / "wav"),
        DirectoryMove(root / "temp_wav", root / "data" / "audio" / "temp_wav"),
        DirectoryMove(
            root / "rushia_rag_eval" / "workspace",
            root / "data" / "rag_eval" / "workspace",
        ),
    )


def _dataset_move(root: Path) -> DirectoryMove:
    return DirectoryMove(
        root / "data" / "memory" / "evaluation",
        root / "data" / "rag_eval" / "datasets",
    )


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _move_state(move: DirectoryMove) -> str:
    source_exists = move.source.exists()
    target_exists = move.target.exists()
    if source_exists and target_exists:
        raise LayoutMigrationError(
            f"來源與目標同時存在，拒絕覆寫：{move.source} -> {move.target}"
        )
    if source_exists:
        if not move.source.is_dir():
            raise LayoutMigrationError(f"預期目錄但得到檔案：{move.source}")
        return "pending"
    if target_exists:
        if not move.target.is_dir():
            raise LayoutMigrationError(f"預期目錄但得到檔案：{move.target}")
        return "complete"
    raise LayoutMigrationError(f"找不到來源與目標：{move.source} -> {move.target}")


def _validate_pre_moves(moves: tuple[DirectoryMove, ...]) -> list[str]:
    return [_move_state(move) for move in moves]


def _move_directory(move: DirectoryMove) -> str:
    state = _move_state(move)
    if state == "complete":
        return state
    move.target.parent.mkdir(parents=True, exist_ok=True)
    move.source.rename(move.target)
    return "moved"


def _initial_dataset_state(root: Path) -> str:
    final_move = _dataset_move(root)
    if final_move.source.exists() or final_move.target.exists():
        return _move_state(final_move)

    legacy_source = root / "data_memory" / "evaluation"
    if legacy_source.is_dir():
        return "pending"
    raise LayoutMigrationError(
        f"找不到 evaluation dataset：{legacy_source} 或 {final_move.source}"
    )


def _artifact_roots(root: Path) -> tuple[Path, ...]:
    candidates = (
        root / "data" / "translated",
        root / "data" / "memory",
        root / "data" / "rag_eval",
        root / "data_translated",
        root / "data_memory",
        root / "rushia_rag_eval" / "workspace",
    )
    return tuple(path for path in candidates if path.is_dir())


def _artifact_paths(root: Path) -> list[Path]:
    paths: set[Path] = set()
    for artifact_root in _artifact_roots(root):
        paths.update(path for path in artifact_root.rglob("*.json") if path.is_file())
        paths.update(path for path in artifact_root.rglob("*.jsonl") if path.is_file())
    return sorted(paths)


def _prefix_mappings(root: Path) -> tuple[tuple[str, str], ...]:
    relative_mappings = (
        ("data_memory/evaluation", "data/rag_eval/datasets"),
        ("rushia_rag_eval/workspace", "data/rag_eval/workspace"),
        ("data_cleaned", "data/cleaned"),
        ("data_translated", "data/translated"),
        ("data_memory", "data/memory"),
        ("temp_wav", "data/audio/temp_wav"),
        ("wav", "data/audio/wav"),
    )
    absolute_mappings = tuple(
        (source.resolve().as_posix(), target.resolve().as_posix())
        for source, target in (
            (root / "data_memory" / "evaluation", root / "data" / "rag_eval" / "datasets"),
            (root / "rushia_rag_eval" / "workspace", root / "data" / "rag_eval" / "workspace"),
            (root / "data_cleaned", root / "data" / "cleaned"),
            (root / "data_translated", root / "data" / "translated"),
            (root / "data_memory", root / "data" / "memory"),
            (root / "temp_wav", root / "data" / "audio" / "temp_wav"),
            (root / "wav", root / "data" / "audio" / "wav"),
        )
    )
    return (*absolute_mappings, *relative_mappings)


def _replace_prefix(value: str, mappings: tuple[tuple[str, str], ...]) -> str:
    normalized = value.replace("\\", "/")
    candidate = normalized[2:] if normalized.startswith("./") else normalized
    lower = candidate.casefold()

    for source, target in mappings:
        source_lower = source.casefold()
        if lower == source_lower:
            return target
        if lower.startswith(f"{source_lower}/"):
            return f"{target}{candidate[len(source):]}"

    if lower.startswith("data/"):
        child = lower.split("/", 2)[1]
        if child not in _NEW_DATA_CHILDREN:
            return f"data/raw/{candidate[len('data/'):] }"
    return value


def _rewrite_value(value: Any, mappings: tuple[tuple[str, str], ...]) -> tuple[Any, int]:
    if isinstance(value, dict):
        rewritten: dict[str, Any] = {}
        changes = 0
        for key, nested in value.items():
            replacement, nested_changes = _rewrite_value(nested, mappings)
            rewritten[key] = replacement
            changes += nested_changes
        return rewritten, changes
    if isinstance(value, list):
        rewritten_items: list[Any] = []
        changes = 0
        for nested in value:
            replacement, nested_changes = _rewrite_value(nested, mappings)
            rewritten_items.append(replacement)
            changes += nested_changes
        return rewritten_items, changes
    if isinstance(value, str):
        replacement = _replace_prefix(value, mappings)
        return replacement, int(replacement != value)
    return value, 0


def _read_artifact(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        return json.loads(text)
    records: list[Any] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise LayoutMigrationError(f"無法解析 JSONL：{path}:{line_number}: {exc}") from exc
    return records


def _serialize_artifact(path: Path, value: Any) -> str:
    if path.suffix == ".json":
        return json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    return "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in value)


def _write_atomically(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.data-layout-tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _rewrite_artifacts(root: Path, *, apply: bool) -> tuple[int, int, int]:
    checked = 0
    changed_files = 0
    changed_values = 0
    mappings = _prefix_mappings(root)
    for path in _artifact_paths(root):
        checked += 1
        value = _read_artifact(path)
        replacement, changes = _rewrite_value(value, mappings)
        if not changes:
            continue
        changed_files += 1
        changed_values += changes
        if apply:
            _write_atomically(path, _serialize_artifact(path, replacement))
    return checked, changed_files, changed_values


def migrate(root: Path, *, apply: bool) -> dict[str, Any]:
    root = root.resolve()
    pre_moves = _pre_moves(root)
    pre_states = _validate_pre_moves(pre_moves)
    dataset_state = _initial_dataset_state(root)

    # Parse every candidate artifact before moving any data. This makes malformed
    # JSON/JSONL a no-write failure instead of discovering it mid-migration.
    checked_before, changed_files_before, changed_values_before = _rewrite_artifacts(
        root, apply=False
    )

    move_records = [
        {
            "source": _relative(move.source, root),
            "target": _relative(move.target, root),
            "status": state,
        }
        for move, state in zip(pre_moves, pre_states, strict=True)
    ]
    move_records.append(
        {
            "source": "data/memory/evaluation",
            "target": "data/rag_eval/datasets",
            "status": dataset_state,
        }
    )

    if not apply:
        return {
            "apply": False,
            "moves": move_records,
            "artifact_files_checked": checked_before,
            "artifact_files_with_path_updates": changed_files_before,
            "path_values_with_updates": changed_values_before,
        }

    for move, record in zip(pre_moves, move_records[:-1], strict=True):
        record["status"] = _move_directory(move)

    dataset_move = _dataset_move(root)
    move_records[-1]["status"] = _move_directory(dataset_move)
    checked_after, changed_files_after, changed_values_after = _rewrite_artifacts(root, apply=True)
    return {
        "apply": True,
        "moves": move_records,
        "artifact_files_checked": checked_after,
        "artifact_files_with_path_updates": changed_files_after,
        "path_values_with_updates": changed_values_after,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="repository root（預設為目前目錄）",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="實際搬遷並重寫 structured artifact；未指定時只輸出 dry-run 計劃",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        report = migrate(args.root, apply=args.apply)
    except LayoutMigrationError as exc:
        print(f"資料目錄遷移已中止：{exc}")
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
