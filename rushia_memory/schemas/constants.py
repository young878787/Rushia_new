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

PROMPT_VERSION_TRANSLATION = "translation-v3"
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

ENTITY_ALIAS_TO_ID = {
    "uruha_rushia": "uruha_rushia",
    "潤羽るしあ": "uruha_rushia",
    "潤羽露西亞": "uruha_rushia",
    "潤羽露西婭": "uruha_rushia",
    "露西亞": "uruha_rushia",
    "露西婭": "uruha_rushia",
    "るしあ": "uruha_rushia",
    "るーしー": "uruha_rushia",
    "houshou_marine": "houshou_marine",
    "宝鐘マリン": "houshou_marine",
    "寶鐘瑪琳": "houshou_marine",
    "瑪琳": "houshou_marine",
    "マリン": "houshou_marine",
    "usada_pekora": "usada_pekora",
    "兎田ぺこら": "usada_pekora",
    "兔田佩克拉": "usada_pekora",
    "佩克拉": "usada_pekora",
    "pekora": "usada_pekora",
}

RELATION_PREDICATE_ALIASES = {
    "表示": "mentions",
    "提到": "mentions",
    "提及": "mentions",
    "談到": "mentions",
    "評論": "mentions",
    "mentions": "mentions",
    "mention": "mentions",
    "感到": "emotional_state",
    "覺得": "emotional_state",
    "關心": "emotional_state",
    "擔心": "emotional_state",
    "喜歡": "preference",
    "likes": "preference",
    "like": "preference",
    "favorite": "preference",
    "preference": "preference",
    "likes_food": "preference",
    "關係": "relationship",
    "relationship": "relationship",
    "friend": "relationship",
    "role": "role",
    "has_role": "role",
    "identity": "role",
    "job": "role",
    "時間": "temporal",
    "time": "temporal",
    "date": "temporal",
    "before": "temporal",
    "after": "temporal",
}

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
