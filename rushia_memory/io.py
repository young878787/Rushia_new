from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any


TAIPEI_TZ = timezone(timedelta(hours=8))


def now_taipei_iso() -> str:
    return datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")


def generated_at() -> str:
    return now_taipei_iso()


timestamp = generated_at


# Filesystem name length budget (Linux/ext4 default). Keep the temp prefix short so we
# never collide with PC_NAME_MAX even for very long CJK source filenames.
_MAX_FILENAME_BYTES = 200
_TEMP_PREFIX = ".rushia."
_TEMP_SUFFIX = ".tmp"
_ROLLBACK_SUFFIX = ".rbak"


def _safe_temp_name(output_path: Path) -> str:
    """Return a short, filesystem-safe temp filename anchored next to ``output_path``.

    The original implementation reused ``{name}.{ext}.`` as the NamedTemporaryFile
    prefix, which can easily exceed the 255-byte ``PC_NAME_MAX`` limit for
    multi-byte (e.g. CJK) source filenames. We instead use a short, deterministic
    prefix and suffix so the temp file always fits within the budget regardless of
    how long the destination filename is.
    """
    del output_path  # we deliberately keep the prefix small and uniform
    return f"{_TEMP_PREFIX}{os.getpid()}"


def read_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str | Path, data: Any) -> None:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = _safe_temp_name(output_path)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=output_path.parent,
        prefix=prefix,
        suffix=_TEMP_SUFFIX,
        delete=False,
    ) as fh:
        temporary_path = Path(fh.name)
        try:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary_path, output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def restore_file_bytes(path: str | Path, previous: bytes | None) -> None:
    """Restore a captured artifact byte-for-byte after a failed multi-file publish."""
    output_path = Path(path)
    if previous is None:
        output_path.unlink(missing_ok=True)
        return
    output_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = _safe_temp_name(output_path)
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=output_path.parent,
        prefix=prefix,
        suffix=_ROLLBACK_SUFFIX,
        delete=False,
    ) as fh:
        temporary_path = Path(fh.name)
        try:
            fh.write(previous)
            fh.flush()
            os.fsync(fh.fileno())
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary_path, output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


# Match the suspicious leftover patterns from the old implementation so callers can
# sweep stale temp files on startup. The new short prefix still falls under this.
_LEGACY_TEMP_PATTERN = re.compile(r"^\.[^/]+\.(?:tmp|rbak|rollback|[0-9a-zA-Z_]+\.tmp)$")
_NEW_TEMP_PATTERN = re.compile(r"^\.rushia\.\d+\.(?:tmp|rbak)$")


def cleanup_stale_temp_files(directory: str | Path) -> list[str]:
    """Best-effort cleanup of stale atomic-write temp files under ``directory``.

    Returns the list of files removed. Safe to call repeatedly; missing directories
    are not an error.
    """
    removed: list[str] = []
    directory_path = Path(directory)
    if not directory_path.is_dir():
        return removed
    for entry in directory_path.iterdir():
        if not entry.is_file():
            continue
        name = entry.name
        if _NEW_TEMP_PATTERN.match(name) or _LEGACY_TEMP_PATTERN.match(name):
            try:
                entry.unlink(missing_ok=True)
                removed.append(name)
            except OSError:
                continue
    return removed


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def stable_text_id(*parts: object, length: int = 16) -> str:
    raw = "\x1f".join(str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]
