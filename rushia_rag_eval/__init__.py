"""Contracts and helpers for the isolated LightRAG benchmark workspace.

The package intentionally keeps benchmark generation separate from the
translation-memory and LightRAG mutation pipelines.
"""

from .dataset.source_sampler import create_source_snapshot

__all__ = ["create_source_snapshot"]
