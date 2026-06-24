from __future__ import annotations

from typing import Any

Segment = dict[str, Any]
VllmQueueItem = tuple[int, "Segment", "Path", int]
PunctuationQueueItem = tuple[int, "Segment", str, int]
WriteQueueItem = dict[str, Any]
