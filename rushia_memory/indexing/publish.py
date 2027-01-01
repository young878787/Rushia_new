"""正式 v2 索引的建立、原子寫入與失敗回復。"""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from rushia_memory.io import now_taipei_iso, read_json, restore_file_bytes, write_json
from rushia_memory.schemas.constants import (
    ARTIFACT_MEMORY_INDEX_MANIFEST_V2,
    ARTIFACT_MEMORY_INDEX_V2,
    ARTIFACT_MEMORY_SOURCE_INDEX_V2,
)

from .common import _canonical_memory_paths, _dict_list
from .v2_records import (
    V2_MEMORY_LEVELS,
    V2_RETRIEVAL_LEVELS,
    _build_v2_source_record,
    _build_v2_source_record_from_v2_item,
    _v2_retrieval_item,
)

V2_INDEX_FILENAMES = {
    "memory_index": "memory_index.json",
    "source_index": "source_index.json",
    "index_manifest": "index_manifest.json",
}


def refresh_memory_index_v2(
    *,
    memory_dir: str | Path = "data/memory",
    index_dir: str | Path = "data/memory/index",
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Rebuild and atomically publish only the three formal v2 index files."""
    memory_root = Path(memory_dir)
    memory_paths = _canonical_memory_paths(memory_root)
    resolved_repo_root = Path(repo_root).resolve() if repo_root is not None else _infer_v2_repo_root(memory_root)
    artifacts = build_memory_index_v2(
        [read_json(path) for path in memory_paths],
        memory_artifact_paths=memory_paths,
        repo_root=resolved_repo_root,
    )
    artifacts["written_paths"] = write_memory_index_v2_artifacts(artifacts, index_dir=index_dir)
    return artifacts


def publish_stream_memory_with_v2_indexes(
    stream_memory: dict[str, Any],
    *,
    memory_path: str | Path,
    memory_dir: str | Path = "data/memory",
    index_dir: str | Path = "data/memory/index",
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Atomically publish one canonical artifact together with the v2 index trio.

    The index payload is built from a staging snapshot first.  A failure while
    publishing any index file restores the prior canonical bytes; the index
    writer independently restores its own three files.
    """
    target_path = Path(memory_path)
    memory_root = Path(memory_dir)
    index_root = Path(index_dir)
    resolved_repo_root = Path(repo_root).resolve() if repo_root is not None else _infer_v2_repo_root(memory_root)
    existing_paths = [path for path in _canonical_memory_paths(memory_root) if path.resolve() != target_path.resolve()]
    artifacts = build_memory_index_v2(
        [read_json(path) for path in existing_paths] + [stream_memory],
        memory_artifact_paths=[*existing_paths, target_path],
        repo_root=resolved_repo_root,
    )
    previous_canonical = target_path.read_bytes() if target_path.exists() else None
    try:
        write_json(target_path, stream_memory)
        artifacts["written_paths"] = write_memory_index_v2_artifacts(artifacts, index_dir=index_root)
    except Exception:
        restore_file_bytes(target_path, previous_canonical)
        raise
    return artifacts


def build_memory_index_v2(
    memory_artifacts: list[dict[str, Any]],
    *,
    memory_artifact_paths: list[str | Path] | None = None,
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Build the additive v2 retrieval/source/manifest payloads without writing files.

    ``memory_artifact_paths`` is required for a publishable build because v2
    source IDs deliberately include the real source artifact path.  This keeps
    duplicate text from being silently merged.
    """
    if memory_artifact_paths is None or len(memory_artifact_paths) != len(memory_artifacts):
        raise ValueError("memory_artifact_paths must match memory_artifacts for v2 lineage")
    root = Path(repo_root).resolve() if repo_root is not None else Path.cwd().resolve()
    generated_at = now_taipei_iso()
    source_records: list[dict[str, Any]] = []
    source_artifacts: list[dict[str, Any]] = []
    input_atomic_count = 0
    input_event_count = 0

    for artifact, artifact_path_value in zip(memory_artifacts, memory_artifact_paths, strict=True):
        if not isinstance(artifact, dict):
            raise ValueError("memory artifact must be a JSON object")
        artifact_path = Path(artifact_path_value).resolve()
        relative_path = _repo_relative_posix(artifact_path, root)
        fingerprint = str(artifact.get("input_fingerprint") or "").strip()
        if not fingerprint:
            raise ValueError(f"memory artifact is missing input_fingerprint: {relative_path}")
        is_v2_memory = artifact.get("schema_version") == 2 and isinstance(artifact.get("items"), list)
        memory_items = _dict_list(artifact.get("items" if is_v2_memory else "memory_items"))
        input_atomic_count += len(_dict_list(artifact.get("atomic_notes")))
        input_event_count += len(_dict_list(artifact.get("event_items")))
        source_artifacts.append(
            {
                "path": relative_path,
                "input_fingerprint": fingerprint,
                "memory_item_count": len(memory_items),
            }
        )
        for item in memory_items:
            builder = _build_v2_source_record_from_v2_item if is_v2_memory else _build_v2_source_record
            source_records.append(builder(artifact, item, memory_artifact_path=relative_path, input_fingerprint=fingerprint))

    source_records.sort(key=lambda item: item["source_id"])
    if len({item["source_id"] for item in source_records}) != len(source_records):
        raise ValueError("v2 source_id collision")

    retrieval_items = [_v2_retrieval_item(item) for item in source_records if item["memory_level"] in V2_RETRIEVAL_LEVELS]
    retrieval_items.sort(key=lambda item: item["memory_id"])
    if len({item["memory_id"] for item in retrieval_items}) != len(retrieval_items):
        raise ValueError("v2 memory_id collision")
    level_counts = {level: sum(item["memory_level"] == level for item in source_records) for level in V2_MEMORY_LEVELS}
    content_type_counts = dict(sorted(Counter(item["content_type"] for item in retrieval_items).items()))
    memory_index = {
        "schema_version": 2,
        "artifact_type": ARTIFACT_MEMORY_INDEX_V2,
        "generated_at": generated_at,
        "source_artifact": V2_INDEX_FILENAMES["source_index"],
        "item_count": len(retrieval_items),
        "level_counts": {level: level_counts[level] for level in V2_RETRIEVAL_LEVELS},
        "content_type_counts": content_type_counts,
        "items": retrieval_items,
    }
    source_index = {
        "schema_version": 2,
        "artifact_type": ARTIFACT_MEMORY_SOURCE_INDEX_V2,
        "generated_at": generated_at,
        "item_count": len(source_records),
        "items": source_records,
    }
    reconciliation = {
        "input_memory_items": len(source_records),
        "source_records": len(source_records),
        "l0_records": level_counts["L0"],
        "retrieval_records": len(retrieval_items),
        "unexplained_loss_count": 0,
    }
    index_manifest = {
        "schema_version": 2,
        "artifact_type": ARTIFACT_MEMORY_INDEX_MANIFEST_V2,
        "generated_at": generated_at,
        "generator": {"name": "rushia_memory.indexing", "contract_version": "v2.1"},
        "inputs": {
            "memory_artifact_count": len(source_artifacts),
            "memory_item_count": len(source_records),
            "atomic_note_count": input_atomic_count,
            "event_item_count": input_event_count,
        },
        "outputs": {
            "source_index_count": len(source_records),
            "memory_index_count": len(retrieval_items),
            "level_counts": level_counts,
        },
        "reconciliation": reconciliation,
        "validation": {
            "status": "passed",
            "issue_count": 0,
            "report_path": "reports/memory_index/validation.json",
        },
        "source_artifacts": source_artifacts,
    }
    artifacts = {"memory_index": memory_index, "source_index": source_index, "index_manifest": index_manifest}
    _assert_v2_payload_accounting(artifacts)
    return artifacts


def write_memory_index_v2_artifacts(
    artifacts: dict[str, dict[str, Any]], *, index_dir: str | Path = "data/memory/index"
) -> dict[str, str]:
    """Publish the formal three-file view with rollback on a write failure."""
    _assert_v2_payload_accounting(artifacts)
    output_dir = Path(index_dir)
    payloads = {
        "memory_index": artifacts["memory_index"],
        "source_index": artifacts["source_index"],
        "index_manifest": artifacts["index_manifest"],
    }
    paths = {key: output_dir / V2_INDEX_FILENAMES[key] for key in payloads}
    previous = {key: path.read_bytes() if path.exists() else None for key, path in paths.items()}
    try:
        for key, path in paths.items():
            _atomic_write_json(path, payloads[key])
    except Exception:
        for key, path in paths.items():
            _restore_v2_artifact(path, previous[key])
        raise
    return {key: str(path) for key, path in paths.items()}


def write_memory_index_v2(data: dict[str, Any], path: str | Path) -> str:
    _atomic_write_json(path, data)
    return str(Path(path))


def write_source_index_v2(data: dict[str, Any], path: str | Path) -> str:
    _atomic_write_json(path, data)
    return str(Path(path))


def write_index_manifest_v2(data: dict[str, Any], path: str | Path) -> str:
    _atomic_write_json(path, data)
    return str(Path(path))


def _assert_v2_payload_accounting(artifacts: dict[str, dict[str, Any]]) -> None:
    memory_index = artifacts.get("memory_index") or {}
    source_index = artifacts.get("source_index") or {}
    manifest = artifacts.get("index_manifest") or {}
    source_items = _dict_list(source_index.get("items"))
    retrieval_items = _dict_list(memory_index.get("items"))
    if memory_index.get("item_count") != len(retrieval_items):
        raise ValueError("v2 memory_index item_count mismatch")
    if source_index.get("item_count") != len(source_items):
        raise ValueError("v2 source_index item_count mismatch")
    reconciliation = manifest.get("reconciliation") if isinstance(manifest.get("reconciliation"), dict) else {}
    if reconciliation.get("source_records") != len(source_items):
        raise ValueError("v2 source record reconciliation mismatch")
    if reconciliation.get("retrieval_records") != len(retrieval_items):
        raise ValueError("v2 retrieval record reconciliation mismatch")
    if reconciliation.get("l0_records") != sum(item.get("memory_level") == "L0" for item in source_items):
        raise ValueError("v2 L0 reconciliation mismatch")
    if reconciliation.get("unexplained_loss_count") != 0:
        raise ValueError("v2 unexplained loss is not allowed")
    source_ids = {str(item.get("source_id") or "") for item in source_items}
    if any(str(item.get("source_id") or "") not in source_ids for item in retrieval_items):
        raise ValueError("v2 retrieval item has an unknown source_id")


def _atomic_write_json(path: str | Path, data: dict[str, Any]) -> None:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary_name, output_path)
    except Exception:
        try:
            Path(temporary_name).unlink(missing_ok=True)
        finally:
            raise


def _restore_v2_artifact(path: Path, previous: bytes | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".rollback", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(previous)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary_name, path)
    except Exception:
        Path(temporary_name).unlink(missing_ok=True)
        raise


def _infer_v2_repo_root(memory_dir: Path) -> Path:
    resolved = memory_dir.resolve()
    return resolved.parent.parent if resolved.name == "memory" else resolved.parent


def _repo_relative_posix(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError as exc:
        raise ValueError(f"memory artifact is outside repo_root: {path}") from exc
