#!/usr/bin/env python3
"""
Rushia translation/memory pipeline convenience entrypoint.

Canonical package CLI:
    python -m rushia_memory run ...

Repo-root convenience wrapper:
    python translation_memory_pipeline.py ...
"""

from __future__ import annotations

import sys

from rushia_memory.cli import run_main


if __name__ == "__main__":
    raise SystemExit(run_main(sys.argv[1:]))
