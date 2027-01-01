"""Fail-closed staging/current/history lifecycle for question generations."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..path_config import (
    PathSafetyError,
    assert_safe_write_path,
    assert_safe_write_root,
    validate_generation_id,
)


GENERATION_METADATA_FILE = "generation.json"


class WorkspaceError(ValueError):
    """Raised when a generation lifecycle action would overwrite data."""


def _safe_root(root: str | Path) -> Path:
    try:
        return assert_safe_write_root(root)
    except PathSafetyError as exc:
        raise WorkspaceError(str(exc)) from exc


def _safe_child(root: Path, *parts: str) -> Path:
    target = root.joinpath(*parts)
    try:
        return assert_safe_write_path(target, root)
    except PathSafetyError as exc:
        raise WorkspaceError(str(exc)) from exc


def _metadata_path(generation_dir: Path) -> Path:
    return generation_dir / GENERATION_METADATA_FILE


def _write_json_atomically(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def _read_generation_id(generation_dir: Path) -> str:
    metadata_path = _metadata_path(generation_dir)
    if not metadata_path.is_file():
        raise WorkspaceError(f"generation metadata is missing: {metadata_path}")
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkspaceError(f"generation metadata is unreadable: {metadata_path}") from exc
    generation_id = payload.get("generation_id") if isinstance(payload, dict) else None
    try:
        return validate_generation_id(generation_id)
    except PathSafetyError as exc:
        raise WorkspaceError(f"invalid generation metadata: {metadata_path}") from exc


def initialize_workspace(root: str | Path) -> Path:
    """Create only the non-current workspace containers under a safe root."""
    safe_root = _safe_root(root)
    safe_root.mkdir(parents=True, exist_ok=True)
    _safe_child(safe_root, "staging").mkdir(exist_ok=True)
    _safe_child(safe_root, "history").mkdir(exist_ok=True)
    return safe_root


def create_staging(root: str | Path, generation_id: str) -> Path:
    """Create a new isolated staging generation without replacing any state."""
    try:
        generation_id = validate_generation_id(generation_id)
    except PathSafetyError as exc:
        raise WorkspaceError(str(exc)) from exc
    safe_root = initialize_workspace(root)
    staging_dir = _safe_child(safe_root, "staging", generation_id)
    history_dir = _safe_child(safe_root, "history", generation_id)
    current_dir = _safe_child(safe_root, "current")

    if staging_dir.exists() or history_dir.exists():
        raise WorkspaceError(f"generation already exists: {generation_id}")
    if current_dir.exists() and _read_generation_id(current_dir) == generation_id:
        raise WorkspaceError(f"generation already exists as current: {generation_id}")

    try:
        staging_dir.mkdir(parents=False, exist_ok=False)
        _write_json_atomically(
            _metadata_path(staging_dir),
            {"schema_version": "rushia_rag_eval.generation.v1", "generation_id": generation_id},
        )
    except OSError as exc:
        # Do not attempt cleanup: a partially written staging directory is a
        # useful forensic artifact and cannot affect a current generation.
        raise WorkspaceError(f"cannot create staging generation {generation_id!r}") from exc
    return staging_dir


def create_generation(root: str | Path, generation_id: str) -> Path:
    """Compatibility name for callers creating a staging generation."""
    return create_staging(root, generation_id)


def promote_generation(root: str | Path, generation_id: str) -> Path:
    """Atomically replace an absent ``current`` with a verified staging generation.

    Existing current data is never moved, removed, or overwritten.  Call
    :func:`archive_current` explicitly before promoting a later generation.
    """
    try:
        generation_id = validate_generation_id(generation_id)
    except PathSafetyError as exc:
        raise WorkspaceError(str(exc)) from exc
    safe_root = initialize_workspace(root)
    staging_dir = _safe_child(safe_root, "staging", generation_id)
    current_dir = _safe_child(safe_root, "current")
    history_dir = _safe_child(safe_root, "history", generation_id)

    if not staging_dir.is_dir():
        raise WorkspaceError(f"staging generation does not exist: {generation_id}")
    if history_dir.exists():
        raise WorkspaceError(f"generation already exists in history: {generation_id}")
    if current_dir.exists():
        raise WorkspaceError("current generation exists; refusing to overwrite it")
    if _read_generation_id(staging_dir) != generation_id:
        raise WorkspaceError("staging generation metadata does not match generation_id")

    try:
        # staging and current share a root, making os.replace an atomic rename
        # on the supported local filesystems when current is absent.
        os.replace(staging_dir, current_dir)
    except OSError as exc:
        raise WorkspaceError("atomic promotion failed; staging was left intact") from exc
    return current_dir


def promote(root: str | Path, generation_id: str) -> Path:
    """Short alias used by the question CLI."""
    return promote_generation(root, generation_id)


def load_current(root: str | Path) -> Path | None:
    """Return current generation directory, or ``None`` when none has promoted."""
    safe_root = _safe_root(root)
    current_dir = _safe_child(safe_root, "current")
    if not current_dir.exists():
        return None
    if not current_dir.is_dir():
        raise WorkspaceError("current generation path is not a directory")
    _read_generation_id(current_dir)
    return current_dir


def current_generation_id(root: str | Path) -> str | None:
    current_dir = load_current(root)
    return None if current_dir is None else _read_generation_id(current_dir)


def archive_current(root: str | Path) -> Path:
    """Move current to its immutable history location without overwriting it."""
    safe_root = initialize_workspace(root)
    current_dir = load_current(safe_root)
    if current_dir is None:
        raise WorkspaceError("no current generation exists")
    generation_id = _read_generation_id(current_dir)
    history_dir = _safe_child(safe_root, "history", generation_id)
    if history_dir.exists():
        raise WorkspaceError(f"generation already exists in history: {generation_id}")
    try:
        os.replace(current_dir, history_dir)
    except OSError as exc:
        raise WorkspaceError("atomic archive failed; current was left intact") from exc
    return history_dir


class GenerationWorkspaceManager:
    """Small object wrapper for CLI code that owns one dataset workspace root."""

    def __init__(self, root: str | Path) -> None:
        self.root = _safe_root(root)

    def initialize(self) -> Path:
        return initialize_workspace(self.root)

    def create_staging(self, generation_id: str) -> Path:
        return create_staging(self.root, generation_id)

    def create_generation(self, generation_id: str) -> Path:
        return create_generation(self.root, generation_id)

    def promote_generation(self, generation_id: str) -> Path:
        return promote_generation(self.root, generation_id)

    def promote(self, generation_id: str) -> Path:
        return promote(self.root, generation_id)

    def load_current(self) -> Path | None:
        return load_current(self.root)

    def archive_current(self) -> Path:
        return archive_current(self.root)


__all__ = [
    "GENERATION_METADATA_FILE",
    "GenerationWorkspaceManager",
    "WorkspaceError",
    "archive_current",
    "create_generation",
    "create_staging",
    "current_generation_id",
    "initialize_workspace",
    "load_current",
    "promote",
    "promote_generation",
]
