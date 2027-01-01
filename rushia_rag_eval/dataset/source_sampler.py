"""Read-only source sampling for the RAG evaluation dataset.

This module is the only benchmark module that calls
``rushia_memory.manifest.build_input_manifest``.  It deliberately does not
import the translation-memory CLI, so creating a source snapshot cannot start
translation, indexing, or canonical artifact writes.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from rushia_memory.manifest import build_input_manifest

from ..path_config import PathSafetyError, assert_safe_write_path


SOURCE_SNAPSHOT_SCHEMA_VERSION = "rushia_rag_eval.source_snapshot.v1"
SOURCE_SNAPSHOT_ARTIFACT_TYPE = "rag_eval_source_snapshot"
TRANSLATION_SNAPSHOT_SCHEMA_VERSION = "rushia_rag_eval.translation_snapshot.v1"


class SourceSnapshotError(ValueError):
    """Raised when a selected manifest cannot provide stable provenance."""


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256_text(_canonical_json(value))


def _validate_limit(value: int | None, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SourceSnapshotError(f"{name} must be a non-negative integer or null")
    return value


def _normalise_category(category: str | None) -> str | None:
    if category is None:
        return None
    if not isinstance(category, str) or not category.strip():
        raise SourceSnapshotError("category must be a non-empty string or null")
    candidate = category.replace("\\", "/")
    path = PurePosixPath(candidate)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise SourceSnapshotError("category must be a safe relative path")
    return path.as_posix()


def _relative_path(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SourceSnapshotError("source manifest file is missing source_relative_path")
    candidate = PurePosixPath(value.replace("\\", "/"))
    if candidate.is_absolute() or ".." in candidate.parts or "." in candidate.parts:
        raise SourceSnapshotError(f"unsafe source_relative_path: {value!r}")
    return candidate.as_posix()


def _input_identity(input_dir: str | Path, category: str | None) -> dict[str, str | None]:
    """Return a portable logical identity without recording an absolute path."""
    raw = Path(input_dir)
    if raw.is_absolute():
        # The leaf distinguishes named logical sources (for example
        # ``data/cleaned``) while remaining independent from a workstation's
        # absolute path.  A relative CLI value can retain its full logical
        # hierarchy because it is already portable.
        logical_input_dir = raw.name or "."
    else:
        relative = PurePosixPath(str(raw).replace("\\", "/"))
        if relative.is_absolute() or ".." in relative.parts:
            raise SourceSnapshotError("input_dir must not use relative traversal")
        logical_input_dir = relative.as_posix()
    return {
        "input_dir": logical_input_dir,
        "category": category,
    }


def _translated_artifact_path(translated_input_dir: Path, source_relative_path: str) -> Path:
    relative = PurePosixPath(source_relative_path)
    if relative.suffix != ".json":
        raise SourceSnapshotError(
            f"source path must end with .json to resolve bilingual artifact: {source_relative_path!r}"
        )
    return translated_input_dir.joinpath(*relative.parts).with_suffix(".bilingual.json")


def _translation_snapshot(
    manifest: Mapping[str, Any], *, translated_input_dir: str | Path, category: str | None
) -> dict[str, Any]:
    """Freeze the translated text matched to each selected source segment.

    The benchmark must form its ``translated_zh_tw`` questions from the
    bilingual transcript, not by translating an already-written source question.
    """

    root = Path(translated_input_dir)
    if not root.is_dir():
        raise SourceSnapshotError(f"translated_input_dir does not exist or is not a directory: {root}")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise SourceSnapshotError("input manifest files must be a list")

    frozen_files: list[dict[str, Any]] = []
    status_counts: dict[str, int] = {}
    for source_file in files:
        if not isinstance(source_file, Mapping):
            raise SourceSnapshotError("input manifest file entry must be an object")
        source_relative_path = _relative_path(source_file.get("source_relative_path"))
        artifact_path = _translated_artifact_path(root, source_relative_path)
        if not artifact_path.is_file():
            raise SourceSnapshotError(
                f"missing bilingual artifact for selected source {source_relative_path!r}: {artifact_path}"
            )
        try:
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SourceSnapshotError(f"unreadable bilingual artifact: {artifact_path}") from exc
        if not isinstance(artifact, Mapping):
            raise SourceSnapshotError(f"bilingual artifact must be an object: {artifact_path}")
        source_fingerprint = str(source_file.get("input_fingerprint") or "")
        if str(artifact.get("input_fingerprint") or "") != source_fingerprint:
            raise SourceSnapshotError(
                f"bilingual artifact fingerprint does not match selected source: {source_relative_path!r}"
            )
        translated_by_uid: dict[str, Mapping[str, Any]] = {}
        for item in artifact.get("segments") or []:
            if not isinstance(item, Mapping):
                continue
            segment_uid = item.get("segment_uid")
            if isinstance(segment_uid, str) and segment_uid:
                translated_by_uid[segment_uid] = item

        frozen_segments: list[dict[str, Any]] = []
        for source_segment in source_file.get("selected_segments") or []:
            if not isinstance(source_segment, Mapping):
                raise SourceSnapshotError("selected segment must be an object")
            segment_uid = str(source_segment.get("segment_uid") or "")
            source_text = source_segment.get("text")
            translated_segment = translated_by_uid.get(segment_uid)
            if not segment_uid or not isinstance(source_text, str) or translated_segment is None:
                raise SourceSnapshotError(
                    f"bilingual artifact is missing selected segment {segment_uid!r}: {source_relative_path!r}"
                )
            translation_status = str(translated_segment.get("translation_status") or "missing")
            status_counts[translation_status] = status_counts.get(translation_status, 0) + 1
            if translation_status != "ok":
                continue
            if str(translated_segment.get("ja_text") or "") != source_text:
                raise SourceSnapshotError(
                    f"bilingual source text does not match selected segment: {source_relative_path!r} {segment_uid!r}"
                )
            translated_text = translated_segment.get("zh_tw_text")
            if not isinstance(translated_text, str) or not translated_text.strip():
                raise SourceSnapshotError(
                    f"selected segment has empty zh_tw_text: {source_relative_path!r} {segment_uid!r}"
                )
            frozen_segments.append(
                {
                    "segment_uid": segment_uid,
                    "zh_tw_text": translated_text,
                    "zh_tw_text_sha256": _sha256_text(translated_text),
                }
            )
        frozen_files.append(
            {
                "source_relative_path": source_relative_path,
                "input_fingerprint": source_fingerprint,
                "translated_relative_path": artifact_path.relative_to(root).as_posix(),
                "artifact_sha256": _sha256_text(artifact_path.read_text(encoding="utf-8")),
                "segments": frozen_segments,
            }
        )
    return {
        "schema_version": TRANSLATION_SNAPSHOT_SCHEMA_VERSION,
        "input_identity": _input_identity(translated_input_dir, category),
        "status_counts": status_counts,
        "eligible_segment_count": sum(len(item["segments"]) for item in frozen_files),
        "files": frozen_files,
    }


def _semantic_material(
    manifest: Mapping[str, Any],
    *,
    input_dir: str | Path,
    category: str | None,
    limit_files: int | None,
    limit_segments_per_file: int | None,
    limit_segments: int | None,
) -> dict[str, Any]:
    files = manifest.get("files")
    if not isinstance(files, list):
        raise SourceSnapshotError("input manifest files must be a list")
    manifest_category = manifest.get("category")
    if category is None and isinstance(manifest_category, str) and manifest_category.strip():
        resolved_category = _normalise_category(manifest_category)
    else:
        resolved_category = category

    ordered_files: list[dict[str, Any]] = []
    for file_item in files:
        if not isinstance(file_item, Mapping):
            raise SourceSnapshotError("input manifest file entry must be an object")
        source_relative_path = _relative_path(file_item.get("source_relative_path"))
        if resolved_category is not None and not (
            source_relative_path == resolved_category
            or source_relative_path.startswith(f"{resolved_category}/")
        ):
            raise SourceSnapshotError(
                "selected source path does not preserve the requested category: "
                f"{source_relative_path!r}"
            )
        fingerprint = file_item.get("input_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            raise SourceSnapshotError(
                f"source {source_relative_path!r} is missing input_fingerprint"
            )
        selected_segments = file_item.get("selected_segments")
        if not isinstance(selected_segments, list):
            raise SourceSnapshotError(
                f"source {source_relative_path!r} selected_segments must be a list"
            )

        segments: list[dict[str, str]] = []
        for segment in selected_segments:
            if not isinstance(segment, Mapping):
                raise SourceSnapshotError("selected segment must be an object")
            segment_uid = segment.get("segment_uid")
            text = segment.get("text")
            if not isinstance(segment_uid, str) or not segment_uid:
                raise SourceSnapshotError("selected segment is missing segment_uid")
            if not isinstance(text, str):
                raise SourceSnapshotError(
                    f"selected segment {segment_uid!r} text must be a string"
                )
            segments.append(
                {"segment_uid": segment_uid, "text_sha256": _sha256_text(text)}
            )

        ordered_files.append(
            {
                "source_relative_path": source_relative_path,
                "source_relative_dir": str(PurePosixPath(source_relative_path).parent)
                if str(PurePosixPath(source_relative_path).parent) != "."
                else "",
                "source_stem": PurePosixPath(source_relative_path).stem,
                "input_fingerprint": fingerprint,
                "segments": segments,
            }
        )

    return {
        "schema_version": SOURCE_SNAPSHOT_SCHEMA_VERSION,
        "manifest_schema_version": manifest.get("schema_version"),
        "input_identity": _input_identity(input_dir, resolved_category),
        "limits": {
            "limit_files": limit_files,
            "limit_segments_per_file": limit_segments_per_file,
            "limit_segments": limit_segments,
        },
        "files": ordered_files,
    }


def source_semantic_hash(
    input_manifest: Mapping[str, Any],
    *,
    input_dir: str | Path,
    category: str | None = None,
    limit_files: int | None = None,
    limit_segments_per_file: int | None = None,
    limit_segments: int | None = None,
) -> str:
    """Hash portable source provenance, not volatile manifest serialization."""
    category = _normalise_category(category)
    return _sha256_json(
        _semantic_material(
            input_manifest,
            input_dir=input_dir,
            category=category,
            limit_files=_validate_limit(limit_files, "limit_files"),
            limit_segments_per_file=_validate_limit(
                limit_segments_per_file, "limit_segments_per_file"
            ),
            limit_segments=_validate_limit(limit_segments, "limit_segments"),
        )
    )


def create_source_snapshot(
    input_dir: str | Path,
    category: str | None = None,
    limit_files: int | None = None,
    limit_segments_per_file: int | None = None,
    limit_segments: int | None = None,
    translated_input_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build an immutable source-snapshot description using one manifest call.

    This is intentionally read-only.  Callers that want files must use
    :func:`write_source_snapshot` with an isolated evaluation/staging root.
    """
    category = _normalise_category(category)
    limit_files = _validate_limit(limit_files, "limit_files")
    limit_segments_per_file = _validate_limit(
        limit_segments_per_file, "limit_segments_per_file"
    )
    limit_segments = _validate_limit(limit_segments, "limit_segments")

    # Keep this as the sole call to the canonical sampler.  In particular, do
    # not call rushia_memory.cli.run_translation_memory_sample here.
    input_manifest = build_input_manifest(
        input_dir,
        category=category,
        limit_files=limit_files,
        limit_segments=limit_segments,
        limit_segments_per_file=limit_segments_per_file,
    )
    if not isinstance(input_manifest, Mapping):
        raise SourceSnapshotError("build_input_manifest returned a non-object manifest")

    manifest_copy = copy.deepcopy(dict(input_manifest))
    semantic_material = _semantic_material(
        manifest_copy,
        input_dir=input_dir,
        category=category,
        limit_files=limit_files,
        limit_segments_per_file=limit_segments_per_file,
        limit_segments=limit_segments,
    )
    translation_snapshot = None
    if translated_input_dir is not None:
        translation_snapshot = _translation_snapshot(
            manifest_copy,
            translated_input_dir=translated_input_dir,
            category=category,
        )
        semantic_material = {**semantic_material, "translation_snapshot": translation_snapshot}
    raw_manifest_sha256 = _sha256_json(manifest_copy)
    return {
        "schema_version": SOURCE_SNAPSHOT_SCHEMA_VERSION,
        "artifact_type": SOURCE_SNAPSHOT_ARTIFACT_TYPE,
        "input_manifest": manifest_copy,
        "input_manifest_sha256": raw_manifest_sha256,
        "raw_manifest_sha256": raw_manifest_sha256,
        "source_semantic_material": semantic_material,
        "source_semantic_hash": _sha256_json(semantic_material),
        "translation_snapshot": translation_snapshot,
    }


def write_source_snapshot(
    snapshot: Mapping[str, Any],
    snapshot_dir: str | Path,
    *,
    allowed_root: str | Path | None = None,
) -> dict[str, Path]:
    """Persist a snapshot only under an explicitly safe evaluation workspace."""
    if not isinstance(snapshot, Mapping):
        raise SourceSnapshotError("snapshot must be an object")
    target_dir = Path(snapshot_dir)
    root = Path(allowed_root) if allowed_root is not None else target_dir
    try:
        safe_dir = assert_safe_write_path(target_dir, root)
    except PathSafetyError as exc:
        raise SourceSnapshotError(str(exc)) from exc
    safe_dir.mkdir(parents=True, exist_ok=True)

    paths = {
        "input_manifest": safe_dir / "input_manifest.json",
        "source_snapshot": safe_dir / "source_snapshot.json",
    }
    _write_json_atomically(paths["input_manifest"], snapshot.get("input_manifest"))
    _write_json_atomically(paths["source_snapshot"], dict(snapshot))
    return paths


def _write_json_atomically(path: Path, payload: Any) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(path)


__all__ = [
    "SOURCE_SNAPSHOT_ARTIFACT_TYPE",
    "SOURCE_SNAPSHOT_SCHEMA_VERSION",
    "TRANSLATION_SNAPSHOT_SCHEMA_VERSION",
    "SourceSnapshotError",
    "create_source_snapshot",
    "source_semantic_hash",
    "write_source_snapshot",
]
