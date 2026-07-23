from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
from typing import Any

from .io import now_taipei_iso


RESUME_STATE_VERSION = 1
RESUME_STATE_ARTIFACT = "translation_memory_resume_state"


@dataclass(frozen=True)
class ResumeState:
    completed: frozenset[str]
    failed: frozenset[str]
    generated_at: str | None

    def is_completed(self, source_path: str) -> bool:
        return source_path in self.completed

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": RESUME_STATE_VERSION,
            "artifact_type": RESUME_STATE_ARTIFACT,
            "generated_at": self.generated_at or now_taipei_iso(),
            "completed": sorted(self.completed),
            "failed": sorted(self.failed),
        }


def empty_resume_state() -> ResumeState:
    return ResumeState(completed=frozenset(), failed=frozenset(), generated_at=None)


def load_resume_state(path: str | Path) -> ResumeState:
    state_path = Path(path)
    if not state_path.exists():
        return empty_resume_state()
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_resume_state()
    if not isinstance(data, dict) or data.get("artifact_type") != RESUME_STATE_ARTIFACT:
        return empty_resume_state()
    completed = {str(item) for item in data.get("completed", []) if isinstance(item, str)}
    failed = {str(item) for item in data.get("failed", []) if isinstance(item, str)}
    return ResumeState(
        completed=frozenset(completed),
        failed=frozenset(failed),
        generated_at=str(data.get("generated_at")) if data.get("generated_at") else None,
    )


def write_resume_state(
    path: str | Path,
    *,
    completed: set[str] | frozenset[str],
    failed: set[str] | frozenset[str],
) -> Path:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = ResumeState(
        completed=frozenset(completed),
        failed=frozenset(failed),
        generated_at=now_taipei_iso(),
    )
    state_path.write_text(
        json.dumps(state.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return state_path


def update_resume_state(
    path: str | Path,
    *,
    completed: set[str] | None = None,
    failed: set[str] | None = None,
) -> ResumeState:
    """Load the state, merge in the new entries, and persist it.

    Re-marking a previously-failed source as ``completed`` clears the failure
    entry, and vice versa. This mirrors how the CLI tracks each source's most
    recent terminal state.
    """
    current = load_resume_state(path)
    next_completed = set(current.completed)
    next_failed = set(current.failed)
    if completed:
        next_completed.update(completed)
        # Promotion to "completed" wins over the prior failure record.
        next_failed.difference_update(completed)
    if failed:
        next_failed.update(failed)
        next_completed.difference_update(failed)
    write_resume_state(
        path,
        completed=next_completed,
        failed=next_failed,
    )
    return ResumeState(
        completed=frozenset(next_completed),
        failed=frozenset(next_failed),
        generated_at=now_taipei_iso(),
    )
