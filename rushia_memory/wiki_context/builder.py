from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import now_taipei_iso, sha256_file
from rushia_memory.schemas import ARTIFACT_WIKI_CONTEXT_PACK, CONTEXT_PACK_VERSION, SCHEMA_VERSION

from .loader import find_glossary_hits, load_vocab, load_wiki


DEFAULT_ALIASES = [
    "潤羽るしあ",
    "潤羽露西亞",
    "潤羽露西婭",
    "るしあ",
    "るーしー",
]


def _compact(text: object, *, max_chars: int = 180) -> str:
    value = " ".join(str(text).split())
    if len(value) <= max_chars:
        return value
    return value[: max_chars - 1] + "…"


def _section_items(wiki: dict[str, Any], section_names: set[str], *, max_items: int) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    sections = wiki.get("moegirl_sections") or {}
    if not isinstance(sections, dict):
        return items

    for section_name, lines in sections.items():
        if section_name not in section_names or not isinstance(lines, list):
            continue
        for line in lines[:max_items]:
            compacted = _compact(line)
            if compacted and compacted.lower() != "all ad加载中":
                items.append({"source_section": section_name, "text_zh": compacted})
    return items


def _year_events(wiki: dict[str, Any], *, max_items_per_year: int) -> list[dict[str, str]]:
    events: list[dict[str, str]] = []
    sections = wiki.get("moegirl_sections") or {}
    if not isinstance(sections, dict):
        return events

    for section_name, lines in sections.items():
        if not str(section_name).isdigit() or not isinstance(lines, list):
            continue
        for line in lines[:max_items_per_year]:
            compacted = _compact(line)
            if compacted and compacted.lower() != "all ad加载中":
                events.append({"year": str(section_name), "text_zh": compacted})
    return events


def build_wiki_context_pack(
    wiki_dir_or_vocab_path: str | Path = "rushia_wiki",
    wiki_path: str | Path | None = None,
    *,
    vocab_filename: str = "rushia_ja_zh_vocab.json",
    wiki_filename: str = "rushia_wiki_zh.json",
    context_pack_version: str = CONTEXT_PACK_VERSION,
) -> dict[str, Any]:
    if wiki_path is None:
        wiki_dir = Path(wiki_dir_or_vocab_path)
        vocab_path = wiki_dir / vocab_filename
        wiki_path = wiki_dir / wiki_filename
    else:
        vocab_path = Path(wiki_dir_or_vocab_path)
        wiki_path = Path(wiki_path)
    glossary = load_vocab(vocab_path)
    wiki = load_wiki(wiki_path)

    wikipedia_infobox = wiki.get("wikipedia_infobox") or {}
    canonical_entities = [
        {
            "entity_id": "uruha_rushia",
            "display_name_zh": "潤羽露西亞",
            "display_name_ja": "潤羽るしあ",
            "aliases": DEFAULT_ALIASES,
            "source_type": "wiki",
            "source_fields": ["wikipedia_infobox", "moegirl_sections"],
        }
    ]

    if isinstance(wikipedia_infobox, dict):
        for key in ("職業", "身高", "別稱", "相關團體", "類型"):
            value = wikipedia_infobox.get(key)
            if value:
                canonical_entities[0].setdefault("wiki_profile", {})[key] = _compact(value)

    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_WIKI_CONTEXT_PACK,
        "context_pack_version": context_pack_version,
        "generated_at": now_taipei_iso(),
        "sources": [
            {"path": str(vocab_path), "input_fingerprint": sha256_file(vocab_path)},
            {"path": str(wiki_path), "input_fingerprint": sha256_file(wiki_path)},
        ],
        "glossary": glossary,
        "canonical_entities": canonical_entities,
        "alias_map": {alias: "uruha_rushia" for alias in DEFAULT_ALIASES},
        "known_events": _year_events(wiki, max_items_per_year=8),
        "known_traits": _section_items(wiki, {"簡介", "個人相關"}, max_items=16),
        "known_relationships": _section_items(wiki, {"人際關係", "相關人物"}, max_items=12),
        "asr_corrections": [
            item for item in glossary if "ASR誤辨" in item.get("zh", "") or "誤辨" in item.get("zh", "")
        ],
    }
