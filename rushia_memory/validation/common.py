"""驗證各模組共用的讀取與問題記錄工具。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import read_json
from rushia_memory.schemas import SCHEMA_VERSION


def _read_required_json(path: str | Path, issues: list[dict[str, str]], artifact_type: str) -> dict[str, Any] | None:
    input_path = Path(path)
    if not input_path.exists():
        _issue(issues, str(input_path), f"missing {artifact_type} artifact")
        return None
    data = read_json(input_path)
    if not isinstance(data, dict):
        _issue(issues, str(input_path), "artifact must be a JSON object")
        return None
    return data


def _validate_root(data: dict[str, Any], artifact_type: str, path: str, issues: list[dict[str, str]]) -> None:
    # v1 artifacts remain readable during the additive v2 migration.  New v2
    # formal index files use _validate_v2_root and therefore still require 2.
    if data.get("schema_version") not in {1, SCHEMA_VERSION}:
        _issue(issues, path, f"schema_version must be 1 or {SCHEMA_VERSION}")
    if data.get("artifact_type") != artifact_type:
        _issue(issues, path, f"artifact_type must be {artifact_type}")


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _resolve_reference_path(base_path: Path, reference: str) -> str:
    reference_path = Path(reference)
    if reference_path.is_absolute():
        return str(reference_path.resolve())
    if reference_path.exists():
        return str(reference_path.resolve())
    return str((base_path.parent / reference_path).resolve())


def _issue(issues: list[dict[str, str]], path: str, message: str) -> None:
    issues.append({"path": path, "message": message})
