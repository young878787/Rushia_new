"""Append-only, redacted lifecycle logs for RAG evaluation workflows."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from .path_config import assert_safe_write_path, assert_safe_write_root, validate_identifier


EVENT_SCHEMA_VERSION = 1
_PIPELINE_DIRECTORIES = {
    "question_generation": "question_generation",
    "benchmark_run": "benchmark_runs",
}
_REDACTED_KEY_PARTS = (
    "authorization",
    "api_key",
    "apikey",
    "secret",
    "token",
    "password",
    "accepted_values",
    "evidence_excerpt",
    "raw_response",
    "provider_response",
    "prompt",
    "messages",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def redact_log_value(value: Any, *, key: str = "") -> Any:
    """Keep lifecycle metadata useful without creating a second gold/payload store."""

    normalized_key = key.casefold()
    if any(part in normalized_key for part in _REDACTED_KEY_PARTS):
        return "[redacted]"
    if isinstance(value, Mapping):
        return {str(item_key): redact_log_value(item, key=str(item_key)) for item_key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [redact_log_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class ExecutionLogSink:
    """Own one append-only execution stream and one atomic status projection."""

    def __init__(
        self,
        *,
        log_root: str | Path,
        pipeline: str,
        dataset_id: str,
        execution_id: str,
        command: str,
        invocation_id: str | None = None,
    ) -> None:
        if pipeline not in _PIPELINE_DIRECTORIES:
            raise ValueError(f"unsupported log pipeline: {pipeline!r}")
        root = assert_safe_write_root(log_root)
        pipeline_dir = _PIPELINE_DIRECTORIES[pipeline]
        self.root = assert_safe_write_path(
            root / pipeline_dir / validate_identifier(dataset_id, kind="dataset_id") / validate_identifier(execution_id, kind="execution_id"),
            root,
        )
        self.root.mkdir(parents=True, exist_ok=True)
        self.pipeline = pipeline
        self.dataset_id = dataset_id
        self.execution_id = execution_id
        self.command = command
        self.invocation_id = invocation_id or uuid4().hex
        self.events_path = self.root / "events.jsonl"
        self.status_path = self.root / "status.json"
        self.provider_calls_path = self.root / "provider_calls.jsonl"
        self._sequence = self._last_sequence()
        self._latest: dict[str, Any] | None = None

    def _last_sequence(self) -> int:
        if not self.events_path.is_file():
            return 0
        last_sequence = 0
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, Mapping) and isinstance(event.get("sequence"), int):
                last_sequence = max(last_sequence, event["sequence"])
        return last_sequence

    def emit(
        self,
        *,
        state: str,
        phase: str,
        completed: int = 0,
        total: int = 0,
        elapsed_ms: float | None = None,
        counts: Mapping[str, Any] | None = None,
        latest_item: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
        artifact_refs: Sequence[str | Path] | None = None,
    ) -> dict[str, Any]:
        self._sequence += 1
        event = redact_log_value(
            {
                "schema_version": EVENT_SCHEMA_VERSION,
                "sequence": self._sequence,
                "timestamp": _utc_now(),
                "pipeline": self.pipeline,
                "dataset_id": self.dataset_id,
                "execution_id": self.execution_id,
                "invocation_id": self.invocation_id,
                "command": self.command,
                "phase": phase,
                "state": state,
                "completed": completed,
                "total": total,
                "elapsed_ms": elapsed_ms,
                "counts": dict(counts or {}),
                "latest_item": dict(latest_item or {}),
                "error": dict(error) if isinstance(error, Mapping) else None,
                "artifact_refs": [str(path) for path in artifact_refs or ()],
            }
        )
        with self.events_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True, allow_nan=False))
            handle.write("\n")
        self._write_status(event)
        self._latest = event
        return event

    def emit_provider_call(self, **details: Any) -> dict[str, Any]:
        record = redact_log_value(
            {
                "schema_version": EVENT_SCHEMA_VERSION,
                "timestamp": _utc_now(),
                "pipeline": self.pipeline,
                "dataset_id": self.dataset_id,
                "execution_id": self.execution_id,
                "invocation_id": self.invocation_id,
                **details,
            }
        )
        with self.provider_calls_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False))
            handle.write("\n")
        return record

    def finish(
        self,
        *,
        state: str,
        phase: str,
        counts: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
        artifact_refs: Sequence[str | Path] | None = None,
    ) -> dict[str, Any]:
        event = self.emit(
            state=state,
            phase=phase,
            counts=counts,
            error=error,
            artifact_refs=artifact_refs,
        )
        self._write_summary(event)
        return event

    def _write_status(self, event: Mapping[str, Any]) -> None:
        temporary = self.status_path.with_suffix(".json.tmp")
        try:
            temporary.write_text(
                json.dumps(dict(event), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            temporary.replace(self.status_path)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _write_summary(self, terminal_event: Mapping[str, Any]) -> None:
        lines = ["# RAG evaluation execution summary", ""]
        lines.append(f"- State: `{terminal_event.get('state', 'unknown')}`")
        lines.append(f"- Pipeline: `{self.pipeline}`")
        lines.append(f"- Dataset: `{self.dataset_id}`")
        lines.append(f"- Execution: `{self.execution_id}`")
        lines.append(f"- Command: `{self.command}`")
        counts = terminal_event.get("counts")
        if isinstance(counts, Mapping) and counts:
            lines.extend(["", "## Counts", ""])
            for key, value in sorted(counts.items()):
                lines.append(f"- {key}: `{value}`")
        error = terminal_event.get("error")
        if isinstance(error, Mapping):
            lines.extend(["", "## Error", "", f"- `{error.get('type', 'unknown')}`: {error.get('message', '')}"])
        references = terminal_event.get("artifact_refs")
        if isinstance(references, Sequence) and not isinstance(references, (str, bytes)) and references:
            lines.extend(["", "## Artifacts", ""])
            lines.extend(f"- `{path}`" for path in references)
        lines.extend(["", "## Timeline", "", f"- Terminal event sequence: `{terminal_event.get('sequence')}`", ""])
        (self.root / "summary.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


__all__ = ["EVENT_SCHEMA_VERSION", "ExecutionLogSink", "redact_log_value"]
