from __future__ import annotations

SCHEMA_VERSION = 1
CONTEXT_PACK_VERSION = "wiki-pack-v1"

ARTIFACT_INPUT_MANIFEST = "input_manifest"
ARTIFACT_WIKI_CONTEXT_PACK = "wiki_context_pack"
ARTIFACT_BILINGUAL_TRANSCRIPT = "bilingual_transcript"
ARTIFACT_STREAM_SUMMARY = "stream_summary"
ARTIFACT_STREAM_MEMORY = "stream_memory"
ARTIFACT_ENTITY_INDEX = "entity_index"
ARTIFACT_EVENT_INDEX = "event_index"
ARTIFACT_GLOBAL_MEMORY_INDEX = "global_memory_index"
ARTIFACT_KG_TRIPLES_PREVIEW = "kg_triples_preview"
ARTIFACT_MERGE_DECISIONS = "merge_decisions"
ARTIFACT_CONFLICT_QUEUE = "conflict_queue"
ARTIFACT_REVIEW_QUEUE = "review_queue"
ARTIFACT_HUMAN_REVIEW_LOG = "human_review_log"
ARTIFACT_REVIEW_HIGHLIGHTS = "review_highlights"

PROMPT_VERSION_TRANSLATION = "translation-v1"
PROMPT_VERSION_STREAM_SUMMARY = "stream-summary-v1"
PROMPT_VERSION_MEMORY_TAGGER = "memory-tagger-v1"

SOURCE_TYPES = ("transcript", "wiki", "mixed")
SUPPORT_LEVELS = ("explicit", "contextual", "inferred")
STABILITY_LEVELS = ("stable", "event_scoped", "session_scoped")
TRANSLATION_STATUSES = ("ok", "skipped", "failed", "needs_review")
CONFIDENCE_LABELS = ("low", "medium", "high")
MEMORY_CATEGORIES = (
    "stable_profile",
    "preference",
    "trait",
    "habit",
    "special_event",
    "relationship",
    "quote",
    "uncertain",
)

CONFLICT_TYPES = (
    "alias_conflict",
    "role_conflict",
    "preference_conflict",
    "temporal_conflict",
    "relationship_conflict",
    "wiki_transcript_conflict",
    "support_conflict",
    "granularity_conflict",
)

REVIEW_STATUSES = ("pending", "approved", "rejected")
RESOLVERS = ("deterministic", "llm_assisted", "human")
