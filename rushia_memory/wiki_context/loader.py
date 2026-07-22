from __future__ import annotations

from pathlib import Path
from typing import Any

from rushia_memory.io import read_json


def load_vocab(path: str | Path) -> list[dict[str, str]]:
    data = read_json(path)
    if not isinstance(data, list):
        raise ValueError(f"Expected vocab list in {path}")
    return [
        {"ja": str(item.get("ja") or "").strip(), "zh": str(item.get("zh") or "").strip()}
        for item in data
        if isinstance(item, dict) and item.get("ja") and item.get("zh")
    ]


def load_wiki(path: str | Path) -> dict[str, Any]:
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"Expected wiki object in {path}")
    return data


def _search_terms(ja: str) -> list[str]:
    terms = [ja]
    for marker in ("（", "(", " "):
        if marker in ja:
            terms.append(ja.split(marker, 1)[0].strip())
    return [term for term in dict.fromkeys(terms) if term]


def find_glossary_hits(text: str, glossary: list[dict[str, str]]) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in glossary:
        ja = item.get("ja", "")
        if not ja:
            continue
        if any(term in text for term in _search_terms(ja)):
            key = f"{item.get('ja')}|{item.get('zh')}"
            if key not in seen:
                hits.append({"ja": item.get("ja", ""), "zh": item.get("zh", "")})
                seen.add(key)
    return hits
