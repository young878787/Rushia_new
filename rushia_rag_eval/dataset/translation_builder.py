from __future__ import annotations

from copy import deepcopy
import json
import time
from typing import Any, Callable, Mapping, Protocol

from rushia_model import MODEL_PROVIDER

from .dataset_builder import validate_draft_pairs


class JsonCandidateClient(Protocol):
    model: str

    def chat_json(self, messages: list[dict[str, str]], *, max_tokens: int = 4096) -> dict[str, Any]: ...


ProviderCallback = Callable[[Mapping[str, Any]], None]


def generate_question_candidate(
    client: JsonCandidateClient,
    *,
    question_pair_id: str,
    suite: str,
    evidence: list[dict[str, Any]],
    provider_callback: ProviderCallback | None = None,
) -> dict[str, Any]:
    """依原文 evidence 建立共用 pair spec 與原文題面草稿。"""

    if suite not in {"source_local", "global_cross_source"}:
        raise ValueError(f"Unsupported suite: {suite}")
    if not evidence:
        raise ValueError("Candidate generation requires source evidence")
    source_paths = {str(item.get("source_relative_path") or "") for item in evidence}
    if suite == "global_cross_source" and len(source_paths - {""}) < 2:
        raise ValueError("global_cross_source candidate requires evidence from at least two source paths")

    messages = [
            {
                "role": "system",
                "content": (
                    "你是 RAG benchmark 候選題目編輯。只能根據提供的原始 evidence 產生一個可人工審核的草稿。"
                    "回答必須是唯一 JSON object，且只能含 pair_spec、source_original_question 兩個鍵。"
                    "不要回傳任務輸入、evidence、required_schema 或型別範例。"
                    "pair_spec 必須含 intent、answer_type、slots；answer_type 只能是 "
                    "scalar、set、numeric、boolean、ordered_list。slots 必須至少有一個 slot_id、"
                    "required、accepted_values、evidence_ids 完整的 slot，並且 evidence_ids 只能引用提供的 ID。"
                    "accepted_values 是最終 gold 值，必須從 evidence 擷取並至少包含一個實際值，絕不可為 "
                    "null、空陣列、空字串或型別說明。若問題是是非題，answer_type 必須是 boolean，"
                    "accepted_values 必須是 [true] 或 [false]。"
                    "題面不得出現 accepted_values 的任何完整字詞或其可辨識片段；要改問另一個可由 evidence "
                    "直接回答的屬性，避免把答案放進引號、前提或選項。"
                    "source_original_question 必須是已填入的來源語言問題。不能推測、不能補充來源不存在的事實。"
                    "此輸出絕不是核准答案，人工審核後才能 freeze。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "question_pair_id": question_pair_id,
                        "suite": suite,
                        "allowed_evidence_ids": [item["evidence_id"] for item in evidence],
                        "task": "請先從 evidence 選出可逐字核對的事實，再輸出問題與其非空 accepted_values。",
                        "evidence": evidence,
                    },
                    ensure_ascii=False,
                ),
            },
    ]
    last_issues: list[str] = []
    for attempt in range(4):
        started = time.perf_counter()
        try:
            response = client.chat_json(messages, max_tokens=4096)
        except Exception as exc:
            if provider_callback is not None:
                provider_callback(
                    {
                        "provider": MODEL_PROVIDER,
                        "model": client.model,
                        "purpose": "source_question_candidate",
                        "attempt": attempt + 1,
                        "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                        "status": "error",
                        "error_type": exc.__class__.__name__,
                    }
                )
            raise
        if provider_callback is not None:
            provider_callback(
                {
                    "provider": MODEL_PROVIDER,
                    "model": client.model,
                    "purpose": "source_question_candidate",
                    "attempt": attempt + 1,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                    "status": "success",
                }
            )
        candidate = {
            "question_pair_id": question_pair_id,
            "suite": suite,
            "pair_spec": deepcopy(response.get("pair_spec") or {}),
            "evidence": deepcopy(evidence),
            "questions": {
                "source_original": str(response.get("source_original_question") or "").strip(),
                "translated_zh_tw": "__pending_translation_from_bilingual_source__",
            },
            "generation": {"provider": MODEL_PROVIDER, "model": client.model, "status": "draft"},
        }
        last_issues = validate_draft_pairs([candidate])
        if not last_issues:
            return candidate
        if attempt < 3:
            messages.extend(
                [
                    {"role": "assistant", "content": json.dumps(response, ensure_ascii=False)},
                    {
                        "role": "user",
                        "content": (
                            "剛才的草稿未通過機器檢查。請改寫成符合既定 JSON 輸出契約的新草稿；"
                            "尤其不得在任一題面洩漏 accepted_values。錯誤："
                            + "; ".join(last_issues)
                        ),
                    },
                ]
            )
    raise ValueError("candidate generation failed validation after three retries: " + "; ".join(last_issues))


def generate_translation_draft(
    client: JsonCandidateClient,
    *,
    question_pair_id: str,
    source_question: str,
    pair_spec: dict[str, Any],
    translated_evidence: list[dict[str, Any]],
    provider_callback: ProviderCallback | None = None,
) -> dict[str, Any]:
    """依翻譯後 evidence 產生繁中題面；絕不只翻譯原文題面。"""

    if not source_question.strip():
        raise ValueError("source_question is required")
    if not pair_spec:
        raise ValueError("pair_spec is required")
    if not translated_evidence:
        raise ValueError("translated_evidence is required")
    started = time.perf_counter()
    try:
        response = client.chat_json(
            [
            {
                "role": "system",
                "content": (
                    "你是繁體中文 RAG benchmark 題目編輯。只能根據提供的繁中翻譯 evidence，"
                    "以既有 pair_spec 的相同詢問事實與回答範圍，寫出一個繁中題面。"
                    "原文題面只作語意對照，不可直接翻譯後略過 evidence。"
                    "不得新增來源不存在的事實，不得洩漏 pair_spec 中 accepted_values 的完整字詞或可辨識片段。"
                    "只回傳唯一 JSON object：{\"translated_question\": \"...\"}。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "question_pair_id": question_pair_id,
                        "source_original_question": source_question,
                        "pair_spec": pair_spec,
                        "translated_evidence": translated_evidence,
                    },
                    ensure_ascii=False,
                ),
            },
            ],
            max_tokens=2048,
        )
    except Exception as exc:
        if provider_callback is not None:
            provider_callback(
                {
                    "provider": MODEL_PROVIDER,
                    "model": client.model,
                    "purpose": "translated_question_candidate",
                    "attempt": 1,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                    "status": "error",
                    "error_type": exc.__class__.__name__,
                }
            )
        raise
    if provider_callback is not None:
        provider_callback(
            {
                "provider": MODEL_PROVIDER,
                "model": client.model,
                "purpose": "translated_question_candidate",
                "attempt": 1,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                "status": "success",
            }
        )
    translated_question = str(response.get("translated_question") or "").strip()
    if not translated_question:
        raise ValueError("Translation candidate missing translated_question")
    return {
        "question_pair_id": question_pair_id,
        "track": "translated_zh_tw",
        "question": translated_question,
        "evidence_ids": [str(item.get("evidence_id") or "") for item in translated_evidence],
        "translated_evidence_sha256": {
            str(item.get("evidence_id") or ""): str(item.get("zh_tw_text_sha256") or "")
            for item in translated_evidence
        },
        "generation": {"provider": MODEL_PROVIDER, "model": client.model, "status": "draft"},
    }


def apply_translation_drafts(
    pairs: list[dict[str, Any]],
    drafts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """以 pair id 套用翻譯草稿；未知或重複草稿會 fail closed。"""

    by_pair: dict[str, dict[str, Any]] = {}
    for draft in drafts:
        pair_id = str(draft.get("question_pair_id") or "")
        if not pair_id or pair_id in by_pair:
            raise ValueError(f"Duplicate or empty translation draft pair id: {pair_id!r}")
        if str(draft.get("track") or "") != "translated_zh_tw":
            raise ValueError(f"Unsupported translation track: {draft.get('track')!r}")
        question = str(draft.get("question") or "").strip()
        if not question:
            raise ValueError(f"Translation draft has empty question: {pair_id}")
        by_pair[pair_id] = draft

    updated: list[dict[str, Any]] = []
    for pair in pairs:
        item = deepcopy(pair)
        pair_id = str(item.get("question_pair_id") or "")
        draft = by_pair.pop(pair_id, None)
        if draft is not None:
            questions = dict(item.get("questions") or {})
            questions["translated_zh_tw"] = draft["question"]
            item["questions"] = questions
        updated.append(item)
    if by_pair:
        raise ValueError(f"Translation drafts reference unknown pairs: {sorted(by_pair)}")
    return updated
