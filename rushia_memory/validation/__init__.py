"""翻譯與記憶產物的驗證。"""

from __future__ import annotations

from .index_v2 import (
    V2_CLASSIFICATION_STATUSES,
    V2_CONTENT_TYPES,
    V2_INDEX_FILENAMES,
    V2_MODEL_FORBIDDEN_FIELDS,
    V2_RETRIEVAL_LEVELS,
)
from .index_views import REQUIRED_INDEX_ARTIFACTS
from .pipeline import (
    CANONICAL_DISPLAY_NAME_ZH,
    NON_CANONICAL_PRIMARY_ENTITY_NAMES,
    validate_translation_memory_outputs,
)

__all__ = [
    "CANONICAL_DISPLAY_NAME_ZH",
    "NON_CANONICAL_PRIMARY_ENTITY_NAMES",
    "REQUIRED_INDEX_ARTIFACTS",
    "V2_CLASSIFICATION_STATUSES",
    "V2_CONTENT_TYPES",
    "V2_INDEX_FILENAMES",
    "V2_MODEL_FORBIDDEN_FIELDS",
    "V2_RETRIEVAL_LEVELS",
    "validate_translation_memory_outputs",
]
