"""索引各模組共用的小工具。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import stable_text_id
from rushia_memory.schemas.constants import ENTITY_ALIAS_TO_ID


def _canonical_memory_paths(memory_root: Path) -> list[Path]:
    """Return only canonical artifacts; work state is never index input."""
    return [
        path
        for path in sorted(memory_root.rglob("*.memory.json"))
        if "work" not in path.relative_to(memory_root).parts
    ]


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _append_unique(items: list[Any], value: Any) -> None:
    if value is None or value == "":
        return
    if value not in items:
        items.append(value)


def _confidence(value: Any) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    return min(1.0, max(0.0, score))


def _canonical_entity_id(value: Any) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    alias = ENTITY_ALIAS_TO_ID.get(text) or ENTITY_ALIAS_TO_ID.get(text.casefold())
    if alias:
        return alias
    normalized = text.casefold().replace("-", "_")
    if normalized.replace("_", "").isalnum() and normalized.isascii():
        return normalized
    return f"entity-{stable_text_id(text, length=12)}"


def _norm_key(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())
