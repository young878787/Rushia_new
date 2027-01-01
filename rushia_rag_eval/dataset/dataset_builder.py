from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable


QUESTION_TRACKS = ("source_original", "translated_zh_tw")
REVIEW_TARGET_TYPES = ("pair_spec", *QUESTION_TRACKS)
REVIEW_ACTIONS = ("approve", "edit", "reject")
DATASET_SCHEMA_VERSION = "rushia_rag_eval.dataset.v1"


def read_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: str | Path, payload: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    source = Path(path)
    if not source.exists():
        return records
    for line_number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSONL at {source}:{line_number}: {exc}") from exc
        if not isinstance(item, dict):
            raise ValueError(f"JSONL record at {source}:{line_number} must be an object")
        records.append(item)
    return records


def write_jsonl(path: str | Path, records: Iterable[dict[str, Any]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    temporary.replace(target)


def build_generation_manifest(
    *,
    dataset_id: str,
    generation_id: str,
    source_snapshot: dict[str, Any],
    requested_pair_count: int,
) -> dict[str, Any]:
    if requested_pair_count <= 0:
        raise ValueError("requested_pair_count must be positive")
    return {
        "schema_version": DATASET_SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "generation_id": generation_id,
        "created_at": _utc_now(),
        "requested_pair_count": requested_pair_count,
        "source_semantic_hash": str(source_snapshot.get("source_semantic_hash") or ""),
        "source_raw_manifest_sha256": _canonical_hash(source_snapshot.get("input_manifest") or {}),
        "status": "draft",
    }


def build_review_decision_template(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    decisions: list[dict[str, Any]] = []
    for pair in pairs:
        pair_id = _pair_id(pair)
        for target_type in REVIEW_TARGET_TYPES:
            decisions.append(
                {
                    "question_pair_id": pair_id,
                    "target_type": target_type,
                    "decision": "",
                    "replacement": None,
                    "reviewer": "",
                    "reviewed_at": "",
                    "note": "",
                }
            )
    return {
        "schema_version": DATASET_SCHEMA_VERSION,
        "decision_contract": {
            "target_types": list(REVIEW_TARGET_TYPES),
            "actions": list(REVIEW_ACTIONS),
            "edit_requires_replacement": True,
            "reject_blocks_freeze": True,
        },
        "decisions": decisions,
    }


def validate_draft_pairs(pairs: list[dict[str, Any]]) -> list[str]:
    """驗證草稿的 closed-slot / provenance 基本契約；回傳可讀 errors。"""

    errors: list[str] = []
    seen_ids: set[str] = set()
    for index, pair in enumerate(pairs):
        prefix = f"pair[{index}]"
        try:
            pair_id = _pair_id(pair)
        except ValueError as exc:
            errors.append(f"{prefix}: {exc}")
            continue
        if pair_id in seen_ids:
            errors.append(f"{prefix}: duplicate question_pair_id {pair_id!r}")
        seen_ids.add(pair_id)
        suite = str(pair.get("suite") or "")
        if suite not in {"source_local", "global_cross_source"}:
            errors.append(f"{prefix}: unsupported suite {suite!r}")
        questions = pair.get("questions")
        if not isinstance(questions, dict):
            errors.append(f"{prefix}: questions must be an object")
        else:
            for track in QUESTION_TRACKS:
                if not str(questions.get(track) or "").strip():
                    errors.append(f"{prefix}: missing question for {track}")
        evidence = pair.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            errors.append(f"{prefix}: evidence must be a non-empty list")
        else:
            evidence_ids: set[str] = set()
            source_paths: set[str] = set()
            for evidence_index, item in enumerate(evidence):
                evidence_prefix = f"{prefix}.evidence[{evidence_index}]"
                if not isinstance(item, dict):
                    errors.append(f"{evidence_prefix}: must be an object")
                    continue
                evidence_id = str(item.get("evidence_id") or "").strip()
                if not evidence_id:
                    errors.append(f"{evidence_prefix}: missing evidence_id")
                elif evidence_id in evidence_ids:
                    errors.append(f"{evidence_prefix}: duplicate evidence_id {evidence_id!r}")
                else:
                    evidence_ids.add(evidence_id)
                for field in ("source_relative_path", "input_fingerprint", "segment_uid", "text_sha256"):
                    if not str(item.get(field) or "").strip():
                        errors.append(f"{evidence_prefix}: missing {field}")
                source_path = str(item.get("source_relative_path") or "").strip()
                if source_path:
                    source_paths.add(source_path)
            slots = (pair.get("pair_spec") or {}).get("slots")
            if isinstance(slots, list):
                for slot_index, slot in enumerate(slots):
                    if not isinstance(slot, dict):
                        continue
                    for evidence_id in slot.get("evidence_ids") or []:
                        if str(evidence_id) not in evidence_ids:
                            errors.append(
                                f"{prefix}.pair_spec.slots[{slot_index}]: references unknown evidence_id {evidence_id!r}"
                            )
            if suite == "global_cross_source" and len(source_paths) < 2:
                errors.append(f"{prefix}: global_cross_source needs evidence from at least two source paths")
        errors.extend(_schema_errors(pair, prefix=prefix))
    return errors


def validate_evidence_provenance(
    pairs: list[dict[str, Any]], source_snapshot: dict[str, Any]
) -> list[str]:
    """Require every gold evidence record to map exactly to frozen selected source."""

    manifest = source_snapshot.get("input_manifest") if isinstance(source_snapshot, dict) else None
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(files, list):
        return ["source snapshot has no input_manifest.files"]
    source_index: dict[tuple[str, str, str], tuple[str, str]] = {}
    for file_item in files:
        if not isinstance(file_item, dict):
            continue
        source_path = str(file_item.get("source_relative_path") or "")
        fingerprint = str(file_item.get("input_fingerprint") or "")
        for segment in file_item.get("selected_segments") or []:
            if not isinstance(segment, dict):
                continue
            segment_uid = str(segment.get("segment_uid") or "")
            text = segment.get("text")
            if not source_path or not fingerprint or not segment_uid or not isinstance(text, str):
                continue
            source_index[(source_path, fingerprint, segment_uid)] = (
                hashlib.sha256(text.encode("utf-8")).hexdigest(),
                text,
            )

    translated_index: dict[tuple[str, str], str] = {}
    translation_snapshot = source_snapshot.get("translation_snapshot") if isinstance(source_snapshot, dict) else None
    if isinstance(translation_snapshot, dict):
        for file_item in translation_snapshot.get("files", []):
            if not isinstance(file_item, dict):
                continue
            source_path = str(file_item.get("source_relative_path") or "")
            for segment in file_item.get("selected_segments", []):
                if not isinstance(segment, dict):
                    continue
                segment_uid = str(segment.get("segment_uid") or "")
                translated_text = segment.get("zh_tw_text")
                if source_path and segment_uid and isinstance(translated_text, str):
                    translated_index[(source_path, segment_uid)] = translated_text

    errors: list[str] = []
    for pair_index, pair in enumerate(pairs):
        pair_id = str(pair.get("question_pair_id") or f"pair[{pair_index}]")
        evidence = pair.get("evidence")
        if not isinstance(evidence, list):
            continue
        for evidence_index, item in enumerate(evidence):
            if not isinstance(item, dict):
                continue
            key = (
                str(item.get("source_relative_path") or ""),
                str(item.get("input_fingerprint") or ""),
                str(item.get("segment_uid") or ""),
            )
            source_entry = source_index.get(key)
            actual_text_hash = str(item.get("text_sha256") or "")
            evidence_id = str(item.get("evidence_id") or evidence_index)
            if source_entry is None:
                errors.append(f"{pair_id}.evidence[{evidence_id}]: not found in frozen source snapshot")
            elif actual_text_hash != source_entry[0]:
                errors.append(f"{pair_id}.evidence[{evidence_id}]: text_sha256 does not match frozen source segment")
        questions = pair.get("questions")
        if not isinstance(questions, dict) or not isinstance(evidence, list):
            continue
        for track, question in questions.items():
            if track not in QUESTION_TRACKS or not isinstance(question, str):
                continue
            for item in evidence:
                if not isinstance(item, dict):
                    continue
                source_entry = source_index.get(
                    (
                        str(item.get("source_relative_path") or ""),
                        str(item.get("input_fingerprint") or ""),
                        str(item.get("segment_uid") or ""),
                    )
                )
                evidence_text = source_entry[1] if source_entry is not None else None
                if track == "source_original" and evidence_text is not None and question == evidence_text:
                    errors.append(
                        f"{pair_id}.{track}: question exactly equals frozen evidence text {item.get('evidence_id', '')!r}"
                    )
                translated_text = translated_index.get(
                    (str(item.get("source_relative_path") or ""), str(item.get("segment_uid") or ""))
                )
                if track == "translated_zh_tw" and translated_text is not None and question == translated_text:
                    errors.append(
                        f"{pair_id}.{track}: question exactly equals frozen translated evidence text {item.get('evidence_id', '')!r}"
                    )
    return errors


def apply_review_decisions(
    pairs: list[dict[str, Any]],
    decisions_payload: dict[str, Any] | list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """套用結構化人工決策；缺決策、reject 或無 replacement 的 edit 都不會 freeze。"""

    decisions = decisions_payload.get("decisions") if isinstance(decisions_payload, dict) else decisions_payload
    if not isinstance(decisions, list):
        raise ValueError("review decisions must be a list or an object with decisions")

    decision_map: dict[tuple[str, str], dict[str, Any]] = {}
    errors: list[str] = []
    for index, decision in enumerate(decisions):
        if not isinstance(decision, dict):
            errors.append(f"decision[{index}] must be an object")
            continue
        pair_id = str(decision.get("question_pair_id") or "").strip()
        target_type = str(decision.get("target_type") or "").strip()
        action = str(decision.get("decision") or "").strip()
        key = (pair_id, target_type)
        if not pair_id or target_type not in REVIEW_TARGET_TYPES:
            errors.append(f"decision[{index}] has invalid target")
            continue
        if action not in REVIEW_ACTIONS:
            errors.append(f"decision[{index}] has invalid decision {action!r}")
            continue
        if key in decision_map:
            errors.append(f"duplicate decision for {pair_id}/{target_type}")
            continue
        if action == "edit" and decision.get("replacement") in (None, ""):
            errors.append(f"edit decision needs replacement for {pair_id}/{target_type}")
            continue
        if not str(decision.get("reviewer") or "").strip():
            errors.append(f"decision missing reviewer for {pair_id}/{target_type}")
            continue
        decision_map[key] = decision

    known_pair_ids = {_pair_id(pair) for pair in pairs}
    for pair_id, target_type in decision_map:
        if pair_id not in known_pair_ids:
            errors.append(f"review decision targets unknown pair {pair_id}/{target_type}")

    frozen_pairs: list[dict[str, Any]] = []
    for pair in pairs:
        item = deepcopy(pair)
        pair_id = _pair_id(item)
        for target_type in REVIEW_TARGET_TYPES:
            decision = decision_map.get((pair_id, target_type))
            if decision is None:
                errors.append(f"missing review decision for {pair_id}/{target_type}")
                continue
            action = decision["decision"]
            if action == "reject":
                errors.append(f"review rejected {pair_id}/{target_type}")
                continue
            if action == "edit":
                replacement = deepcopy(decision["replacement"])
                if target_type == "pair_spec":
                    if not isinstance(replacement, dict):
                        errors.append(f"pair_spec edit must be object for {pair_id}")
                    else:
                        item["pair_spec"] = replacement
                elif not isinstance(replacement, str) or not replacement.strip():
                    errors.append(f"question edit must be non-empty string for {pair_id}/{target_type}")
                else:
                    questions = dict(item.get("questions") or {})
                    questions[target_type] = replacement.strip()
                    item["questions"] = questions
        item["review"] = {
            "status": "approved",
            "decision_hash": _canonical_hash(
                [decision_map.get((pair_id, target_type)) for target_type in REVIEW_TARGET_TYPES]
            ),
        }
        frozen_pairs.append(item)

    errors.extend(validate_draft_pairs(frozen_pairs))
    report = {
        "ok": not errors,
        "pair_count": len(pairs),
        "approved_pair_count": len(frozen_pairs) if not errors else 0,
        "errors": errors,
    }
    if errors:
        raise ValueError(json.dumps(report, ensure_ascii=False))
    return frozen_pairs, report


def build_cases(pairs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for pair in pairs:
        pair_id = _pair_id(pair)
        for track in QUESTION_TRACKS:
            cases.append(
                {
                    "case_id": f"{pair_id}--{track}",
                    "question_pair_id": pair_id,
                    "track": track,
                    "suite": pair.get("suite"),
                    "question": (pair.get("questions") or {}).get(track),
                    "pair_spec": deepcopy(pair.get("pair_spec") or {}),
                    "evidence": deepcopy(pair.get("evidence") or []),
                    "review": deepcopy(pair.get("review") or {}),
                }
            )
    return cases


def write_frozen_dataset(
    dataset_dir: str | Path,
    *,
    manifest: dict[str, Any],
    source_snapshot: dict[str, Any],
    pairs: list[dict[str, Any]],
    decisions: dict[str, Any] | list[dict[str, Any]],
) -> dict[str, Path]:
    """寫入被允許的 evaluation dataset root；呼叫端必須先做 containment 驗證。"""

    target = Path(dataset_dir)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"Frozen dataset destination already exists: {target}")
    target.mkdir(parents=True, exist_ok=False)
    manifest = {**deepcopy(manifest), "status": "frozen", "frozen_at": _utc_now(), "pair_count": len(pairs)}
    cases = build_cases(pairs)
    paths = {
        "manifest": target / "benchmark_manifest.json",
        "input_manifest": target / "source_snapshot" / "input_manifest.json",
        "generation_manifest": target / "source_snapshot" / "generation_manifest.json",
        "pairs": target / "question_pairs.approved.jsonl",
        "source_questions": target / "questions.source_original.approved.jsonl",
        "translated_questions": target / "questions.translated_zh_tw.approved.jsonl",
        "decisions": target / "question_review_decisions.json",
    }
    write_json(paths["manifest"], manifest)
    write_json(paths["input_manifest"], source_snapshot.get("input_manifest") or {})
    write_json(paths["generation_manifest"], source_snapshot.get("generation_manifest") or {})
    write_jsonl(paths["pairs"], pairs)
    write_jsonl(paths["source_questions"], [case for case in cases if case["track"] == "source_original"])
    write_jsonl(paths["translated_questions"], [case for case in cases if case["track"] == "translated_zh_tw"])
    write_json(paths["decisions"], decisions)
    return paths


def _schema_errors(pair: dict[str, Any], *, prefix: str) -> list[str]:
    """接上 foundation validator，但讓 CLI 對 validator 版本保持明確且可讀的錯誤。"""

    try:
        from .. import schemas
    except ImportError:
        return [f"{prefix}: schemas module unavailable"]
    validator = getattr(schemas, "validate_question_pair", None)
    if validator is None:
        return [f"{prefix}: schemas.validate_question_pair is unavailable"]
    try:
        result = validator(pair)
    except ValueError as exc:
        return [f"{prefix}: {exc}"]
    if result is None:
        return []
    if isinstance(result, list):
        return [f"{prefix}: {item}" for item in result]
    return []


def _pair_id(pair: dict[str, Any]) -> str:
    pair_id = str(pair.get("question_pair_id") or "").strip()
    if not pair_id:
        raise ValueError("question_pair_id is required")
    return pair_id


def _canonical_hash(payload: Any) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
