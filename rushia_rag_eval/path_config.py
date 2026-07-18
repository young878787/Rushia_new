"""Safe path resolution for isolated RAG evaluation artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re


DEFAULT_DATASET_ROOT = Path("data_memory") / "evaluation"
DEFAULT_WORKSPACE_ROOT = Path("rushia_rag_eval") / "workspace"
DEFAULT_REPORT_ROOT = Path("reports") / "rag_eval"

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_PROHIBITED_ROOT_PARTS = (
    ("data_memory", "index"),
    ("data_cleaned",),
    ("data_translated",),
    ("rag_storage",),
)


class PathSafetyError(ValueError):
    """Raised when a benchmark artifact path would escape its safe boundary."""


def validate_identifier(value: str, *, kind: str = "identifier") -> str:
    """Validate a single path-component identifier used in artifact locations."""
    if not isinstance(value, str):
        raise PathSafetyError(f"{kind} must be a string")
    if not value or value in {".", ".."}:
        raise PathSafetyError(f"{kind} must not be empty, '.' or '..'")
    if not _IDENTIFIER_RE.fullmatch(value):
        raise PathSafetyError(
            f"{kind} must contain only letters, digits, '.', '_' or '-': {value!r}"
        )
    return value


def validate_dataset_id(dataset_id: str) -> str:
    return validate_identifier(dataset_id, kind="dataset_id")


def validate_generation_id(generation_id: str) -> str:
    return validate_identifier(generation_id, kind="generation_id")


def validate_run_id(run_id: str) -> str:
    return validate_identifier(run_id, kind="run_id")


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def assert_within_root(path: str | Path, root: str | Path) -> Path:
    """Return a resolved path only when it is contained by *root*."""
    resolved_root = _resolved(root)
    resolved_path = _resolved(path)
    if not _is_within(resolved_path, resolved_root):
        raise PathSafetyError(f"path escapes allowed root: {path!s}")
    return resolved_path


def _parts_lower(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts if part not in {path.anchor, "."})


def is_prohibited_write_path(path: str | Path) -> bool:
    """Whether a path is in a canonical source/read-model root.

    The check deliberately uses path components rather than string prefixes, so
    a harmless directory such as ``data_cleaned_backup`` is not rejected.
    """
    parts = _parts_lower(_resolved(path))
    for prohibited in _PROHIBITED_ROOT_PARTS:
        lowered = tuple(part.casefold() for part in prohibited)
        width = len(lowered)
        if any(parts[index : index + width] == lowered for index in range(len(parts) - width + 1)):
            return True
    return False


def assert_safe_write_root(root: str | Path) -> Path:
    """Resolve a writable root and reject canonical data/read-model locations."""
    resolved_root = _resolved(root)
    if is_prohibited_write_path(resolved_root):
        raise PathSafetyError(f"canonical root is not a benchmark write target: {root!s}")
    return resolved_root


def assert_safe_write_path(path: str | Path, allowed_root: str | Path) -> Path:
    """Validate both containment and the no-canonical-write policy."""
    resolved_root = assert_safe_write_root(allowed_root)
    resolved_path = assert_within_root(path, resolved_root)
    if is_prohibited_write_path(resolved_path):
        raise PathSafetyError(f"canonical root is not a benchmark write target: {path!s}")
    return resolved_path


@dataclass(frozen=True)
class EvaluationPaths:
    """Base roots for all dataset and transient generation workspaces.

    ``dataset_root`` is normally ``data_memory/evaluation`` and is explicitly
    permitted.  It is a benchmark-only dataset root, not the canonical index.
    ``workspace_root`` is normally ``rushia_rag_eval/workspace``.
    """

    dataset_root: Path
    workspace_root: Path
    report_root: Path = DEFAULT_REPORT_ROOT

    @classmethod
    def from_roots(
        cls,
        dataset_root: str | Path = DEFAULT_DATASET_ROOT,
        workspace_root: str | Path = DEFAULT_WORKSPACE_ROOT,
        report_root: str | Path = DEFAULT_REPORT_ROOT,
    ) -> "EvaluationPaths":
        return cls(
            dataset_root=_safe_dataset_root(dataset_root),
            workspace_root=assert_safe_write_root(workspace_root),
            report_root=assert_safe_write_root(report_root),
        )

    def dataset_for(self, dataset_id: str) -> Path:
        return assert_safe_write_path(
            self.dataset_root / validate_dataset_id(dataset_id), self.dataset_root
        )

    def workspace_for(self, dataset_id: str) -> Path:
        return assert_safe_write_path(
            self.workspace_root / validate_dataset_id(dataset_id), self.workspace_root
        )

    def run_for(self, dataset_id: str, run_id: str) -> Path:
        dataset = validate_dataset_id(dataset_id)
        run = validate_run_id(run_id)
        return assert_safe_write_path(self.report_root / dataset / run, self.report_root)


def _safe_dataset_root(root: str | Path) -> Path:
    """Allow only the dedicated ``data_memory/evaluation`` canonical subroot."""
    resolved_root = _resolved(root)
    if is_prohibited_write_path(resolved_root):
        raise PathSafetyError(f"canonical root is not a benchmark write target: {root!s}")

    # ``data_memory/evaluation`` is intentionally legal.  It does not match
    # the forbidden ``data_memory/index`` rule above.
    return resolved_root


def resolve_dataset_root(
    dataset_id: str,
    *,
    dataset_root: str | Path = DEFAULT_DATASET_ROOT,
) -> Path:
    return EvaluationPaths.from_roots(dataset_root=dataset_root).dataset_for(dataset_id)


def resolve_workspace_root(
    dataset_id: str,
    *,
    workspace_root: str | Path = DEFAULT_WORKSPACE_ROOT,
) -> Path:
    return EvaluationPaths.from_roots(workspace_root=workspace_root).workspace_for(dataset_id)


def resolve_run_root(
    dataset_id: str,
    run_id: str,
    *,
    report_root: str | Path = DEFAULT_REPORT_ROOT,
) -> Path:
    return EvaluationPaths.from_roots(report_root=report_root).run_for(dataset_id, run_id)


__all__ = [
    "DEFAULT_DATASET_ROOT",
    "DEFAULT_REPORT_ROOT",
    "DEFAULT_WORKSPACE_ROOT",
    "EvaluationPaths",
    "PathSafetyError",
    "assert_safe_write_path",
    "assert_safe_write_root",
    "assert_within_root",
    "is_prohibited_write_path",
    "resolve_dataset_root",
    "resolve_run_root",
    "resolve_workspace_root",
    "validate_dataset_id",
    "validate_generation_id",
    "validate_identifier",
    "validate_run_id",
]
