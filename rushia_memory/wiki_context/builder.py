from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import now_taipei_iso, sha256_file
from rushia_memory.schemas import ARTIFACT_WIKI_CONTEXT_PACK, CONTEXT_PACK_VERSION, SCHEMA_VERSION
from rushia_memory.schemas.constants import ENTITY_METADATA, ENTITY_RELATIONSHIP_SEEDS

from .loader import find_glossary_hits as find_glossary_hits, load_vocab, load_wiki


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


def _normalized_glossary(glossary: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in glossary:
        normalized_item = dict(item)
        zh = str(normalized_item.get("zh") or "")
        metadata: dict[str, Any] = dict(normalized_item.get("metadata") or {})
        if "emotional=" in zh:
            zh, emotional_value = zh.split("emotional=", 1)
            emotions = [part.strip() for part in emotional_value.replace("，", ",").split(",") if part.strip()]
            if emotions:
                metadata["emotional_tags"] = emotions
        if "ASR誤辨" in zh or "誤辨" in zh:
            metadata["asr_correction"] = True
            zh = zh.replace("ASR誤辨", "").replace("誤辨", "")
        normalized_item["zh"] = zh.strip()
        if metadata:
            normalized_item["metadata"] = metadata
        normalized.append(normalized_item)
    return normalized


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


def _known_event_nodes(events: list[dict[str, str]]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for index, event in enumerate(events, start=1):
        year = str(event.get("year") or "").strip()
        text_zh = str(event.get("text_zh") or "").strip()
        if not year or not text_zh:
            continue
        nodes.append(
            {
                "event_id": f"wiki-event-{year}-{index:04d}",
                "year": year,
                "date": None,
                "title_zh_tw": _compact(text_zh, max_chars=80),
                "text_zh": text_zh,
                "participant_entity_ids": ["uruha_rushia"],
                "source_type": "wiki",
            }
        )
    return nodes


def _known_trait_triples(traits: list[dict[str, str]]) -> list[dict[str, Any]]:
    triples: list[dict[str, Any]] = []
    for index, trait in enumerate(traits, start=1):
        text_zh = str(trait.get("text_zh") or "").strip()
        if not text_zh:
            continue
        triples.append(
            {
                "triple_id": f"wiki-trait-{index:04d}",
                "subject_entity_id": "uruha_rushia",
                "predicate": "has_trait",
                "object_text_zh": text_zh,
                "source_section": trait.get("source_section"),
                "source_type": "wiki",
                "confidence_score": 0.7,
            }
        )
    return triples


def _canonical_entities(wiki: dict[str, Any]) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    wikipedia_infobox = wiki.get("wikipedia_infobox") or {}
    for entity_id, metadata in ENTITY_METADATA.items():
        entity = {
            "entity_id": entity_id,
            "display_name_zh": metadata.get("display_name_zh"),
            "display_name_ja": metadata.get("display_name_ja"),
            "aliases": list(metadata.get("aliases") or []),
            "source_type": metadata.get("source_type", "curated_static"),
            "source_fields": ["static_entity_metadata"],
        }
        if entity_id == "uruha_rushia":
            entity["source_type"] = "wiki"
            entity["source_fields"] = ["wikipedia_infobox", "moegirl_sections", "static_entity_metadata"]
            if isinstance(wikipedia_infobox, dict):
                for key in ("職業", "身高", "別稱", "相關團體", "類型"):
                    value = wikipedia_infobox.get(key)
                    if value:
                        entity.setdefault("wiki_profile", {})[key] = _compact(value)
        entities.append(entity)
    return entities


def _alias_map(entities: list[dict[str, Any]]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for entity in entities:
        entity_id = str(entity.get("entity_id") or "")
        if not entity_id:
            continue
        for alias in entity.get("aliases") or []:
            if str(alias).strip():
                aliases[str(alias)] = entity_id
    return aliases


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
    glossary = _normalized_glossary(load_vocab(vocab_path))
    wiki = load_wiki(wiki_path)

    canonical_entities = _canonical_entities(wiki)
    known_relationship_texts = _section_items(wiki, {"人際關係", "相關人物", "人際互動"}, max_items=12)
    known_relationships = [dict(item) for item in ENTITY_RELATIONSHIP_SEEDS]
    known_events = _year_events(wiki, max_items_per_year=8)
    known_traits = _section_items(wiki, {"簡介", "個人相關"}, max_items=16)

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
        "alias_map": _alias_map(canonical_entities),
        "known_events": known_events,
        "known_event_nodes": _known_event_nodes(known_events),
        "known_traits": known_traits,
        "known_trait_triples": _known_trait_triples(known_traits),
        "known_relationship_texts": known_relationship_texts,
        "known_relationships": known_relationships,
        "asr_corrections": [item for item in glossary if (item.get("metadata") or {}).get("asr_correction") is True],
    }
