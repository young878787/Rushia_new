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
ARTIFACT_GRAPH_MEMORY_PUBLISHABLE = "graph_memory_publishable"
ARTIFACT_PERSONA_MEMORY_CANDIDATES = "persona_memory_candidates"
ARTIFACT_PERSONA_MEMORY_PUBLISHABLE = "persona_memory_publishable"
ARTIFACT_KG_TRIPLES_PREVIEW = "kg_triples_preview"
ARTIFACT_MERGE_DECISIONS = "merge_decisions"
ARTIFACT_CONFLICT_QUEUE = "conflict_queue"
ARTIFACT_REVIEW_QUEUE = "review_queue"
ARTIFACT_HUMAN_REVIEW_LOG = "human_review_log"
ARTIFACT_REVIEW_HIGHLIGHTS = "review_highlights"
ARTIFACT_REVIEW_DASHBOARD = "review_dashboard"

# v2 is an additive retrieval contract.  The legacy index artifacts above stay
# available while callers migrate to the three-file v2 index.
ARTIFACT_MEMORY_INDEX_V2 = "memory_index"
ARTIFACT_MEMORY_SOURCE_INDEX_V2 = "memory_source_index"
ARTIFACT_MEMORY_INDEX_MANIFEST_V2 = "memory_index_manifest"

PROMPT_VERSION_TRANSLATION = "translation-v4-context-window"
PROMPT_VERSION_STREAM_SUMMARY = "stream-summary-v1"
PROMPT_VERSION_MEMORY_TAGGER = "stream-memory-organizer-v2"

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

PRIMARY_ENTITY_ID = "uruha_rushia"
MEMORY_CONTENT_TYPES = (
    "external_content",
    "interaction_episode",
    "autobiographical_episode",
    "persona_fact",
    "preference",
    "affective_state",
    "social_relation",
    "procedural_style",
)
MEMORY_LEVELS = ("L0", "L1", "L2", "L3")
MEMORY_SUBJECT_ROLES = ("primary", "external", "unknown")
MEMORY_SPEECH_MODES = (
    "direct_self_report",
    "direct_statement",
    "quoted_external_statement",
    "paraphrase",
    "joke_or_irony",
    "hypothetical",
    "roleplay",
    "unknown",
)
MEMORY_TEMPORAL_SCOPES = (
    "this_stream",
    "current_period",
    "past",
    "historical",
    "long_term",
    "unknown",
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
    "akai_haato": "akai_haato",
    "haz_senpai": "akai_haato",
    "はあちゃま": "akai_haato",
    "赤井はあと": "akai_haato",
    "赤井心": "akai_haato",
    "haachama": "akai_haato",
    "haato": "akai_haato",
    "哈茲學姊": "akai_haato",
    "haz": "akai_haato",
    "azuki": "azuki",
    "azki": "azuki",
    "AZKi": "azuki",
    "あずき": "azuki",
    "あず": "azuki",
    "oozora_subaru": "oozora_subaru",
    "大空スバル": "oozora_subaru",
    "大空昴": "oozora_subaru",
    "昴": "oozora_subaru",
    "スバル": "oozora_subaru",
    "subaru": "oozora_subaru",
}

ENTITY_METADATA = {
    "uruha_rushia": {
        "display_name_zh": "潤羽露西亞",
        "display_name_ja": "潤羽るしあ",
        "aliases": [
            "uruha_rushia",
            "潤羽るしあ",
            "潤羽露西亞",
            "潤羽露西婭",
            "露西亞",
            "露西婭",
            "るしあ",
            "るーしー",
        ],
        "source_type": "wiki",
    },
    "houshou_marine": {
        "display_name_zh": "寶鐘瑪琳",
        "display_name_ja": "宝鐘マリン",
        "aliases": ["houshou_marine", "宝鐘マリン", "寶鐘瑪琳", "瑪琳", "マリン"],
        "source_type": "curated_static",
    },
    "usada_pekora": {
        "display_name_zh": "兔田佩克拉",
        "display_name_ja": "兎田ぺこら",
        "aliases": ["usada_pekora", "兎田ぺこら", "兔田佩克拉", "佩克拉", "pekora"],
        "source_type": "curated_static",
    },
    "akai_haato": {
        "display_name_zh": "赤井心",
        "display_name_ja": "赤井はあと",
        "aliases": [
            "akai_haato",
            "haz_senpai",
            "はあちゃま",
            "赤井はあと",
            "赤井心",
            "haachama",
            "haato",
            "哈茲學姊",
            "haz",
        ],
        "source_type": "curated_static",
    },
    "azuki": {
        "display_name_zh": "AZKi",
        "display_name_ja": "AZKi",
        "aliases": ["azuki", "azki", "AZKi", "あずき", "あず"],
        "source_type": "curated_static",
    },
    "oozora_subaru": {
        "display_name_zh": "大空昴",
        "display_name_ja": "大空スバル",
        "aliases": ["oozora_subaru", "大空スバル", "大空昴", "昴", "スバル", "subaru"],
        "source_type": "curated_static",
    },
}

ENTITY_RELATIONSHIP_SEEDS = [
    {
        "subject_entity_id": "uruha_rushia",
        "object_entity_id": "houshou_marine",
        "relationship_type": "generation_peer",
        "text_zh": "潤羽露西亞與寶鐘瑪琳同屬 hololive 三期生。",
        "source_type": "curated_static",
        "confidence_score": 0.8,
    },
    {
        "subject_entity_id": "uruha_rushia",
        "object_entity_id": "usada_pekora",
        "relationship_type": "generation_peer",
        "text_zh": "潤羽露西亞與兔田佩克拉同屬 hololive 三期生。",
        "source_type": "curated_static",
        "confidence_score": 0.8,
    },
]

RELATION_PREDICATE_ALIASES = {
    "表示": "mentions",
    "表達": "mentions",
    "展現": "mentions",
    "提到": "mentions",
    "提及": "mentions",
    "談到": "mentions",
    "評論": "mentions",
    "吐槽": "mentions",
    "描述": "mentions",
    "記住": "mentions",
    "回顧": "mentions",
    "回憶": "mentions",
    "承認": "mentions",
    "強調": "mentions",
    "透露": "mentions",
    "自我評價": "self_description",
    "自嘲": "self_description",
    "進行自我介紹": "self_description",
    "平常不出門": "self_description",
    "覺得自己演唱會表現比去年進步": "self_description",
    "觀察到": "mentions",
    "觀看": "mentions",
    "認為": "mentions",
    "談論": "mentions",
    "mentions": "mentions",
    "mention": "mentions",
    "感到": "emotional_state",
    "覺得": "emotional_state",
    "關心": "emotional_state",
    "擔心": "emotional_state",
    "感到害怕": "emotional_state",
    "感到困惑": "emotional_state",
    "感到開心": "emotional_state",
    "感嘆": "emotional_state",
    "讚嘆": "emotional_state",
    "為自己打氣": "emotional_state",
    "對「強陣組」稱呼感到不滿": "emotional_state",
    "對遊戲機制感到困惑": "emotional_state",
    "對遊戲角色死亡感到驚訝": "emotional_state",
    "對遊戲場景感到興奮": "emotional_state",
    "對遊戲旁白感到不滿": "emotional_state",
    "對蟲子有": "emotional_state",
    "患有": "health_state",
    "喜歡": "preference",
    "likes": "preference",
    "like": "preference",
    "favorite": "preference",
    "preference": "preference",
    "likes_food": "preference",
    "喜歡赤井心的舞蹈": "preference",
    "想去老鼠的國度（迪士尼）": "preference",
    "關係": "relationship",
    "與": "relationship",
    "被稱為": "relationship",
    "共鳴": "relationship",
    "與赤井心組成雙人組合": "relationship",
    "邀約赤井心去星巴克約會": "relationship",
    "relationship": "relationship",
    "friend": "relationship",
    "role": "role",
    "has_role": "role",
    "identity": "role",
    "job": "role",
    "自我介紹": "self_description",
    "表達自信": "self_description",
    "感謝": "fan_interaction",
    "稱讚": "fan_interaction",
    "演唱": "performance",
    "開始": "event_action",
    "調整": "event_action",
    "發生": "event_action",
    "分享": "event_action",
    "選擇": "event_action",
    "收集": "event_action",
    "刻意壓低": "event_action",
    "決定": "event_action",
    "公布": "event_action",
    "忘記": "event_action",
    "展示": "event_action",
    "舉辦": "event_action",
    "收到": "event_action",
    "預告": "event_action",
    "計劃": "event_action",
    "送": "event_action",
    "誤稱": "event_action",
    "逐漸習慣": "event_action",
    "使用": "event_action",
    "吃了赤井心的料理後身體不適": "health_state",
    "被營運告知": "event_action",
    "做了關於": "event_action",
    "進行": "event_action",
    "遊玩": "event_action",
    "遭遇": "event_action",
    "鑑賞": "event_action",
    "被遊戲旁白貶低": "event_action",
    "請求遊戲顯示遠方物體": "event_action",
    "推測": "speculation",
    "猶豫是否": "speculation",
    "時間": "temporal",
    "長時間": "temporal",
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
