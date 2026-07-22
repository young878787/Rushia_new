"""Small stderr-only progress helper for benchmark commands."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO


_SENSITIVE_KEY_PARTS = ("authorization", "api_key", "apikey", "secret", "token", "password")


def _redact(value: Any, *, key: str = "") -> Any:
    """Remove likely credentials before a progress event can reach a terminal."""

    normalized_key = key.casefold()
    if any(part in normalized_key for part in _SENSITIVE_KEY_PARTS):
        return "[redacted]"
    if isinstance(value, Mapping):
        return {str(item_key): _redact(item, key=str(item_key)) for item_key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_redact(item) for item in value]
    return value


class ProgressReporter:
    """Emit compact machine-readable status lines to stderr when enabled."""

    def __init__(self, *, enabled: bool = True, stream: TextIO | None = None) -> None:
        self.enabled = enabled
        self._stream = sys.stderr if stream is None else stream

    def emit(self, event: str, **details: Any) -> None:
        if not self.enabled:
            return
        payload = {"event": str(event), **_redact(details)}
        self._stream.write(
            "[rushia-rag-eval] "
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            + "\n"
        )
        self._stream.flush()


class TerminalProgressBar:
    """Render one compact global progress bar for an interactive terminal."""

    def __init__(
        self,
        *,
        total: int,
        label: str,
        enabled: bool = True,
        stream: TextIO | None = None,
        interactive: bool | None = None,
    ) -> None:
        if total <= 0:
            raise ValueError("total must be positive")
        self.total = total
        self.label = label
        self.enabled = enabled
        self._stream = sys.stderr if stream is None else stream
        self._interactive = bool(getattr(self._stream, "isatty", lambda: False)()) if interactive is None else interactive
        self._active = False

    def update(self, completed: int, *, phase: str) -> None:
        if not self.enabled:
            return
        bounded = min(max(completed, 0), self.total)
        width = 24
        filled = round(width * bounded / self.total)
        bar = "#" * filled + "-" * (width - filled)
        percent = round(100 * bounded / self.total)
        line = f"{self.label} [{bar}] {bounded}/{self.total} ({percent:3d}%) {phase}"
        if self._interactive:
            self._stream.write("\r" + line)
            self._active = True
        else:
            self._stream.write(line + "\n")
        self._stream.flush()

    def close(self) -> None:
        if self.enabled and self._interactive and self._active:
            self._stream.write("\n")
            self._stream.flush()
            self._active = False


def emit_progress(event: str, *, enabled: bool = True, **details: Any) -> None:
    """One-off stderr progress emission used by non-interactive CLI paths."""

    ProgressReporter(enabled=enabled).emit(event, **details)
