"""Question-dataset workflow for the isolated LightRAG benchmark.

The CLI deliberately stops at a human-approved frozen dataset.  It never runs
the translation-memory pipeline, writes canonical indexes, or calls LightRAG.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
from typing import Any, Callable, Mapping

from rushia_model import MODEL_PROVIDER

from .dataset.dataset_builder import (
    QUESTION_TRACKS,
    apply_review_decisions,
    build_generation_manifest,
    build_review_decision_template,
    read_json,
    read_jsonl,
    validate_draft_pairs,
    validate_evidence_provenance,
    write_frozen_dataset,
    write_json,
    write_jsonl,
)
from .execution_log import ExecutionLogSink
from .dataset.llm_client import create_question_client_from_env
from .path_config import DEFAULT_DATASET_ROOT, DEFAULT_WORKSPACE_ROOT, EvaluationPaths
from .progress import TerminalProgressBar
from .dataset.source_sampler import create_source_snapshot, write_source_snapshot
from .dataset.translation_builder import (
    apply_translation_drafts,
    generate_question_candidate,
    generate_translation_draft,
)
from .dataset.workspace_manager import GenerationWorkspaceManager, WorkspaceError


CURRENT_MANIFEST_FILENAME = "generation_manifest.json"
DRAFT_PAIRS_FILENAME = "question_pairs.draft.jsonl"
DRAFT_TRANSLATIONS_FILENAME = "translations.draft.jsonl"
VALIDATION_REPORT_FILENAME = "validation_report.json"
FEASIBILITY_REPORT_FILENAME = "feasibility_report.json"
REVIEW_TEMPLATE_FILENAME = "question_review_decisions.template.json"
REVIEW_DECISIONS_FILENAME = "question_review_decisions.json"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create, validate, and freeze a human-approved RAG evaluation question dataset."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    new_parser = subparsers.add_parser("new", help="Create and promote a frozen bilingual-source generation.")
    _add_generation_arguments(new_parser, include_generation_id=True)
    new_parser.add_argument("--question-pairs", type=int, required=True, help="Target pair count, e.g. 4 for spike.")
    new_parser.add_argument(
        "--archive-current",
        action="store_true",
        help="Explicitly move the existing current generation to history before promoting this one.",
    )

    source_parser = subparsers.add_parser("source", help="Read-only preview of the canonical source sampler.")
    _add_source_arguments(source_parser)

    build_parser = subparsers.add_parser("build", help="Write candidate pair drafts into the current generation.")
    _add_workspace_arguments(build_parser)
    build_parser.add_argument(
        "--pair-drafts",
        help="JSONL drafts supplied by a human/editor; must include both language tracks and evidence.",
    )
    build_parser.add_argument(
        "--generate-candidates",
        action="store_true",
        help="Use the model only to create candidate drafts from the frozen source snapshot.",
    )
    build_parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing current draft explicitly; otherwise accidental overwrites fail closed.",
    )
    build_parser.add_argument(
        "--no-progress",
        action="store_true",
        help="Disable terminal progress output during candidate generation.",
    )

    validate_parser = subparsers.add_parser("validate", help="Validate current drafts without calling AI.")
    _add_workspace_arguments(validate_parser)

    freeze_parser = subparsers.add_parser("freeze", help="Materialize an approved frozen dataset.")
    _add_workspace_arguments(freeze_parser, include_dataset_root=True)
    freeze_parser.add_argument(
        "--decisions-path",
        default=None,
        help=(
            f"Optional structured human decisions; defaults to current/{REVIEW_DECISIONS_FILENAME}. "
            "When omitted and the default file is absent, freeze uses current drafts unchanged."
        ),
    )

    return parser


def _add_source_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input-dir", required=True)
    parser.add_argument(
        "--translated-input-dir",
        required=True,
        help="Root containing matching <category>/<source_stem>.bilingual.json artifacts.",
    )
    parser.add_argument("--category", default=None)
    parser.add_argument("--limit-files", type=int, default=None)
    parser.add_argument("--limit-segments-per-file", type=int, default=None)
    parser.add_argument("--limit-segments", type=int, default=None)


def _add_workspace_arguments(parser: argparse.ArgumentParser, *, include_dataset_root: bool = False) -> None:
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--workspace-root", default=str(DEFAULT_WORKSPACE_ROOT))
    if include_dataset_root:
        parser.add_argument("--dataset-root", default=str(DEFAULT_DATASET_ROOT))
    parser.add_argument("--log-root", default="logs/rag_eval", help="Persistent question-generation lifecycle log root")


def _add_generation_arguments(parser: argparse.ArgumentParser, *, include_generation_id: bool) -> None:
    parser.add_argument("--dataset-id", required=True)
    if include_generation_id:
        parser.add_argument("--generation-id", required=True)
    parser.add_argument("--workspace-root", default=str(DEFAULT_WORKSPACE_ROOT))
    parser.add_argument("--log-root", default="logs/rag_eval", help="Persistent question-generation lifecycle log root")
    _add_source_arguments(parser)


def _source_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "input_dir": args.input_dir,
        "translated_input_dir": args.translated_input_dir,
        "category": args.category,
        "limit_files": args.limit_files,
        "limit_segments_per_file": args.limit_segments_per_file,
        "limit_segments": args.limit_segments,
    }


def _paths_for_args(args: argparse.Namespace, *, include_dataset_root: bool = False) -> EvaluationPaths:
    return EvaluationPaths.from_roots(
        dataset_root=getattr(args, "dataset_root", str(DEFAULT_DATASET_ROOT)) if include_dataset_root else DEFAULT_DATASET_ROOT,
        workspace_root=args.workspace_root,
    )


def _current_workspace(args: argparse.Namespace) -> tuple[EvaluationPaths, GenerationWorkspaceManager, Path]:
    paths = _paths_for_args(args)
    workspace = paths.workspace_for(args.dataset_id)
    manager = GenerationWorkspaceManager(workspace)
    current = manager.load_current()
    if current is None:
        raise WorkspaceError("no promoted current generation; run question_cli new first")
    return paths, manager, current


def _load_current_manifest(current: Path) -> dict[str, Any]:
    path = current / CURRENT_MANIFEST_FILENAME
    if not path.is_file():
        raise ValueError(f"current generation is missing {CURRENT_MANIFEST_FILENAME}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def _load_current_snapshot(current: Path) -> dict[str, Any]:
    path = current / "source_snapshot" / "source_snapshot.json"
    if not path.is_file():
        raise ValueError("current generation has no source snapshot")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise ValueError("source snapshot must be a JSON object")
    return payload


def _preview_source(args: argparse.Namespace) -> dict[str, Any]:
    snapshot = create_source_snapshot(**_source_kwargs(args))
    manifest = snapshot["input_manifest"]
    return {
        "ok": True,
        "source_semantic_hash": snapshot["source_semantic_hash"],
        "input_manifest_sha256": snapshot["input_manifest_sha256"],
        "file_count": (manifest.get("summary") or {}).get("file_count"),
        "selected_count": (manifest.get("summary") or {}).get("selected_count"),
        "limits": (snapshot.get("source_semantic_material") or {}).get("limits"),
    }


def _new_generation(args: argparse.Namespace) -> dict[str, Any]:
    if args.question_pairs <= 0:
        raise ValueError("--question-pairs must be positive")
    paths = _paths_for_args(args)
    workspace = paths.workspace_for(args.dataset_id)
    manager = GenerationWorkspaceManager(workspace)
    if manager.load_current() is not None:
        if not args.archive_current:
            raise WorkspaceError("current generation exists; use --archive-current explicitly before creating another")
        manager.archive_current()
    staging = manager.create_staging(args.generation_id)
    try:
        snapshot = create_source_snapshot(**_source_kwargs(args))
        manifest = build_generation_manifest(
            dataset_id=args.dataset_id,
            generation_id=args.generation_id,
            source_snapshot=snapshot,
            requested_pair_count=args.question_pairs,
        )
        snapshot = {**snapshot, "generation_manifest": manifest}
        write_source_snapshot(snapshot, staging / "source_snapshot", allowed_root=staging)
        write_json(staging / CURRENT_MANIFEST_FILENAME, manifest)
        write_jsonl(staging / DRAFT_PAIRS_FILENAME, [])
        write_jsonl(staging / DRAFT_TRANSLATIONS_FILENAME, [])
        write_json(staging / REVIEW_TEMPLATE_FILENAME, build_review_decision_template([]))
        write_json(
            staging / FEASIBILITY_REPORT_FILENAME,
            _feasibility_report(snapshot, [], requested_pair_count=args.question_pairs),
        )
        current = manager.promote_generation(args.generation_id)
    except Exception:
        # A failed staging directory is intentionally retained for diagnosis;
        # it is never visible as current.
        raise
    return {
        "ok": True,
        "dataset_id": args.dataset_id,
        "generation_id": args.generation_id,
        "current_workspace": str(current),
        "source_semantic_hash": snapshot["source_semantic_hash"],
        "selected_count": (snapshot["input_manifest"].get("summary") or {}).get("selected_count"),
    }


def _evidence_candidates(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    translated_by_identity: dict[tuple[str, str], dict[str, Any]] = {}
    translation_snapshot = snapshot.get("translation_snapshot")
    if not isinstance(translation_snapshot, dict):
        raise ValueError(
            "current source snapshot has no frozen translated evidence; create a new generation with --translated-input-dir"
        )
    for file_item in translation_snapshot.get("files", []):
        if not isinstance(file_item, dict):
            continue
        source_relative_path = str(file_item.get("source_relative_path") or "")
        for segment in file_item.get("segments", []):
            if not isinstance(segment, dict):
                continue
            segment_uid = str(segment.get("segment_uid") or "")
            translated_text = str(segment.get("zh_tw_text") or "")
            if source_relative_path and segment_uid and translated_text:
                translated_by_identity[(source_relative_path, segment_uid)] = segment

    candidates: list[dict[str, Any]] = []
    for file_item in snapshot.get("input_manifest", {}).get("files", []):
        if not isinstance(file_item, dict):
            continue
        relative_path = str(file_item.get("source_relative_path") or "")
        fingerprint = str(file_item.get("input_fingerprint") or "")
        for segment in file_item.get("selected_segments", []):
            if not isinstance(segment, dict):
                continue
            source_cleaning = segment.get("source_cleaning") or {}
            memory_guard = source_cleaning.get("memory_guard") or segment.get("memory_guard") or {}
            if bool(memory_guard.get("skip_for_memory")):
                continue
            segment_uid = str(segment.get("segment_uid") or "")
            text = str(segment.get("text") or "")
            if not relative_path or not fingerprint or not segment_uid or not text:
                continue
            translated_segment = translated_by_identity.get((relative_path, segment_uid))
            if translated_segment is None:
                continue
            candidates.append(
                {
                    "evidence_id": f"ev-{len(candidates) + 1:04d}",
                    "source_relative_path": relative_path,
                    "input_fingerprint": fingerprint,
                    "segment_index": segment.get("segment_index"),
                    "segment_uid": segment_uid,
                    "text_sha256": _sha256_text(text),
                    "text": text,
                    "zh_tw_text": translated_segment["zh_tw_text"],
                    "zh_tw_text_sha256": translated_segment["zh_tw_text_sha256"],
                }
            )
    return candidates


def _round_robin_local_evidence(
    by_path: dict[str, list[dict[str, Any]]], *, count: int
) -> list[dict[str, Any]]:
    """Spread local drafts across selected source paths before reusing a path."""

    paths = sorted(path for path, items in by_path.items() if items)
    selected: list[dict[str, Any]] = []
    offset = 0
    while len(selected) < count:
        added = False
        for path in paths:
            items = by_path[path]
            if offset >= len(items):
                continue
            selected.append(items[offset])
            added = True
            if len(selected) == count:
                return selected
        if not added:
            break
        offset += 1
    return selected


def _balanced_source_pairs(paths: list[str], *, count: int) -> list[tuple[str, str]]:
    """Select distinct source-path pairs while distributing path participation."""

    if count < 0:
        raise ValueError("count must not be negative")
    ordered = sorted(paths)
    selected: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for distance in range(1, len(ordered)):
        for index, left_path in enumerate(ordered):
            right_path = ordered[(index + distance) % len(ordered)]
            pair = tuple(sorted((left_path, right_path)))
            if pair in seen:
                continue
            seen.add(pair)
            selected.append(pair)
            if len(selected) == count:
                return selected
    return selected


def _generated_candidate_pairs(
    snapshot: dict[str, Any],
    *,
    requested_pair_count: int,
    progress_enabled: bool = True,
    provider_callback: Callable[[Mapping[str, Any]], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate drafts only; global packs are candidates until human evidence-link review."""

    client = create_question_client_from_env()
    evidence = _evidence_candidates(snapshot)
    by_path: dict[str, list[dict[str, Any]]] = {}
    for item in evidence:
        by_path.setdefault(item["source_relative_path"], []).append(item)
    local_count = requested_pair_count // 2
    global_count = requested_pair_count - local_count
    if len(evidence) < local_count:
        raise ValueError("not enough selected source segments for local candidate drafts")
    if len(by_path) < 2 and global_count:
        raise ValueError("not enough distinct source paths for global candidate drafts")

    drafts: list[dict[str, Any]] = []
    translation_drafts: list[dict[str, Any]] = []
    progress = TerminalProgressBar(
        total=requested_pair_count,
        label="產生候選題",
        enabled=progress_enabled,
    )
    local_evidence = _round_robin_local_evidence(by_path, count=local_count)
    if len(local_evidence) != local_count:
        raise ValueError("source feasibility shortfall for balanced local candidate drafts")
    try:
        progress.update(0, phase=f"local 0/{local_count}")
        for index, item in enumerate(local_evidence, start=1):
            draft = generate_question_candidate(
                client,
                question_pair_id=f"pair-local-{index:03d}",
                suite="source_local",
                evidence=[item],
                provider_callback=provider_callback,
            )
            drafts.append(draft)
            translation_drafts.append(
                generate_translation_draft(
                    client,
                    question_pair_id=draft["question_pair_id"],
                    source_question=draft["questions"]["source_original"],
                    pair_spec=draft["pair_spec"],
                    translated_evidence=[item],
                    provider_callback=provider_callback,
                )
            )
            progress.update(index, phase=f"local {index}/{local_count}")
        source_pairs = _balanced_source_pairs(list(by_path), count=global_count)
        if len(source_pairs) != global_count:
            raise ValueError("source feasibility shortfall for balanced global candidate drafts")
        for index, (left_path, right_path) in enumerate(source_pairs[:global_count], start=1):
            evidence_pack = [by_path[left_path][0], by_path[right_path][0]]
            draft = generate_question_candidate(
                client,
                question_pair_id=f"pair-global-{index:03d}",
                suite="global_cross_source",
                evidence=evidence_pack,
                provider_callback=provider_callback,
            )
            drafts.append(draft)
            translation_drafts.append(
                generate_translation_draft(
                    client,
                    question_pair_id=draft["question_pair_id"],
                    source_question=draft["questions"]["source_original"],
                    pair_spec=draft["pair_spec"],
                    translated_evidence=evidence_pack,
                    provider_callback=provider_callback,
                )
            )
            progress.update(local_count + index, phase=f"global {index}/{global_count}")
    finally:
        progress.close()
    if len(drafts) != requested_pair_count or len(translation_drafts) != requested_pair_count:
        raise ValueError("source feasibility shortfall; candidate generation was not retried with relaxed evidence")
    return apply_translation_drafts(drafts, translation_drafts), translation_drafts


def _validate_bilingual_draft_completeness(
    pairs: list[dict[str, Any]],
    translation_drafts: list[dict[str, Any]],
    *,
    requested_pair_count: int,
) -> list[str]:
    """Ensure both language tracks have exactly one usable question per pair."""

    issues: list[str] = []
    pair_ids = [str(pair.get("question_pair_id") or "") for pair in pairs]
    if len(pairs) != requested_pair_count:
        issues.append(f"source_original count {len(pairs)} does not equal requested_pair_count {requested_pair_count}")
    if len(translation_drafts) != requested_pair_count:
        issues.append(
            f"translated_zh_tw count {len(translation_drafts)} does not equal requested_pair_count {requested_pair_count}"
        )
    if len(set(pair_ids)) != len(pair_ids) or not all(pair_ids):
        issues.append("source_original pairs have missing or duplicate question_pair_id")

    by_translation_id: dict[str, dict[str, Any]] = {}
    for draft in translation_drafts:
        pair_id = str(draft.get("question_pair_id") or "")
        if not pair_id or pair_id in by_translation_id:
            issues.append(f"translated_zh_tw has missing or duplicate question_pair_id {pair_id!r}")
            continue
        if str(draft.get("track") or "") != "translated_zh_tw":
            issues.append(f"translated_zh_tw draft {pair_id!r} has an invalid track")
        if not str(draft.get("question") or "").strip():
            issues.append(f"translated_zh_tw draft {pair_id!r} has an empty question")
        by_translation_id[pair_id] = draft
    if set(pair_ids) != set(by_translation_id):
        issues.append("source_original and translated_zh_tw question_pair_id sets differ")

    for pair in pairs:
        pair_id = str(pair.get("question_pair_id") or "")
        questions = pair.get("questions") or {}
        if not str(questions.get("source_original") or "").strip():
            issues.append(f"source_original draft {pair_id!r} has an empty question")
        if not str(questions.get("translated_zh_tw") or "").strip():
            issues.append(f"translated_zh_tw pair {pair_id!r} has an empty question")
    return issues


def _build_drafts(
    args: argparse.Namespace,
    *,
    provider_callback: Callable[[Mapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    _, _, current = _current_workspace(args)
    manifest = _load_current_manifest(current)
    target = current / DRAFT_PAIRS_FILENAME
    existing = read_jsonl(target)
    if existing and not args.replace:
        raise ValueError(f"current draft already exists; use --replace explicitly: {target}")
    if bool(args.pair_drafts) == bool(args.generate_candidates):
        raise ValueError("provide exactly one of --pair-drafts or --generate-candidates")
    if args.pair_drafts:
        drafts = read_jsonl(args.pair_drafts)
        translation_drafts = [
            {
                "question_pair_id": str(pair.get("question_pair_id") or ""),
                "track": "translated_zh_tw",
                "question": str((pair.get("questions") or {}).get("translated_zh_tw") or ""),
                "generation": {"provider": "external", "status": "supplied"},
            }
            for pair in drafts
        ]
    else:
        drafts, translation_drafts = _generated_candidate_pairs(
            _load_current_snapshot(current),
            requested_pair_count=int(manifest["requested_pair_count"]),
            progress_enabled=not args.no_progress,
            provider_callback=provider_callback,
        )
    issues = validate_draft_pairs(drafts)
    issues.extend(validate_evidence_provenance(drafts, _load_current_snapshot(current)))
    issues.extend(
        _validate_bilingual_draft_completeness(
            drafts,
            translation_drafts,
            requested_pair_count=int(manifest["requested_pair_count"]),
        )
    )
    if issues:
        raise ValueError(json.dumps({"draft_valid": False, "issues": issues}, ensure_ascii=False))
    write_jsonl(target, drafts)
    write_jsonl(current / DRAFT_TRANSLATIONS_FILENAME, translation_drafts)
    write_json(current / REVIEW_TEMPLATE_FILENAME, build_review_decision_template(drafts))
    feasibility = _feasibility_report(
        _load_current_snapshot(current),
        drafts,
        requested_pair_count=int(manifest["requested_pair_count"]),
    )
    write_json(current / FEASIBILITY_REPORT_FILENAME, feasibility)
    return {
        "ok": True,
        "dataset_id": manifest["dataset_id"],
        "draft_pair_count": len(drafts),
        "draft_path": str(target),
        "review_template_path": str(current / REVIEW_TEMPLATE_FILENAME),
        "feasibility_status": feasibility["status"],
    }


def _validate_current(args: argparse.Namespace) -> dict[str, Any]:
    _, _, current = _current_workspace(args)
    manifest = _load_current_manifest(current)
    drafts = read_jsonl(current / DRAFT_PAIRS_FILENAME)
    translation_drafts = read_jsonl(current / DRAFT_TRANSLATIONS_FILENAME)
    issues = validate_draft_pairs(drafts)
    issues.extend(
        _validate_bilingual_draft_completeness(
            drafts,
            translation_drafts,
            requested_pair_count=int(manifest["requested_pair_count"]),
        )
    )
    issues.extend(validate_evidence_provenance(drafts, _load_current_snapshot(current)))
    feasibility = _feasibility_report(
        _load_current_snapshot(current),
        drafts,
        requested_pair_count=int(manifest["requested_pair_count"]),
    )
    report = {
        "ok": not issues,
        "dataset_id": manifest["dataset_id"],
        "generation_id": manifest["generation_id"],
        "requested_pair_count": manifest["requested_pair_count"],
        "draft_pair_count": len(drafts),
        "source_original_question_count": len(drafts),
        "translated_zh_tw_question_count": len(translation_drafts),
        "issues": issues,
        "feasibility": feasibility,
        "ai_called": False,
    }
    write_json(current / VALIDATION_REPORT_FILENAME, report)
    write_json(current / FEASIBILITY_REPORT_FILENAME, feasibility)
    write_json(current / REVIEW_TEMPLATE_FILENAME, build_review_decision_template(drafts))
    return report


def _freeze_current(args: argparse.Namespace) -> dict[str, Any]:
    paths, _, current = _current_workspace(args)
    # Build a separate EvaluationPaths with the requested legal dataset root;
    # the workspace root remains the already-validated current location.
    paths = EvaluationPaths.from_roots(dataset_root=args.dataset_root, workspace_root=paths.workspace_root)
    manifest = _load_current_manifest(current)
    if manifest.get("dataset_id") != args.dataset_id:
        raise ValueError("current generation dataset_id does not match --dataset-id")
    drafts = read_jsonl(current / DRAFT_PAIRS_FILENAME)
    validation = _validate_current(args)
    if not validation["ok"]:
        raise ValueError("current drafts failed validation; inspect validation_report.json")
    feasibility = validation["feasibility"]
    if feasibility["status"] != "passed":
        raise ValueError("global suite feasibility did not pass; inspect feasibility_report.json")
    if len(drafts) != int(manifest["requested_pair_count"]):
        raise ValueError(
            "cannot freeze incomplete pair count: "
            f"expected {manifest['requested_pair_count']}, got {len(drafts)}"
        )
    decisions_path = Path(args.decisions_path) if args.decisions_path else current / REVIEW_DECISIONS_FILENAME
    if decisions_path.is_file():
        decisions = read_json(decisions_path)
        frozen_pairs, review_report = apply_review_decisions(drafts, decisions)
    elif args.decisions_path:
        raise ValueError(f"human review decision file does not exist: {decisions_path}")
    else:
        frozen_pairs = deepcopy(drafts)
        decisions = build_review_decision_template([])
        decisions["review_status"] = "skipped"
        decisions["review_note"] = "Question review decisions were not supplied; current drafts were frozen unchanged."
        review_report = {
            "ok": True,
            "status": "skipped",
            "pair_count": len(drafts),
            "approved_pair_count": len(frozen_pairs),
            "errors": [],
        }
    frozen_dataset = paths.dataset_for(args.dataset_id)
    snapshot = _load_current_snapshot(current)
    snapshot["generation_manifest"] = manifest
    artifact_paths = write_frozen_dataset(
        frozen_dataset,
        manifest=manifest,
        source_snapshot=snapshot,
        pairs=frozen_pairs,
        decisions=decisions,
    )
    return {
        "ok": True,
        "dataset_id": args.dataset_id,
        "pair_count": len(frozen_pairs),
        "case_count": len(frozen_pairs) * len(QUESTION_TRACKS),
        "review": review_report,
        "dataset_dir": str(frozen_dataset),
        "artifacts": {key: str(value) for key, value in artifact_paths.items()},
    }


def _feasibility_report(
    snapshot: dict[str, Any], pairs: list[dict[str, Any]], *, requested_pair_count: int
) -> dict[str, Any]:
    evidence = _evidence_candidates(snapshot)
    paths = sorted({item["source_relative_path"] for item in evidence})
    requested_global = requested_pair_count - (requested_pair_count // 2)
    global_pairs = [pair for pair in pairs if pair.get("suite") == "global_cross_source"]
    global_with_distinct_source_evidence = 0
    for pair in global_pairs:
        source_paths = {
            str(item.get("source_relative_path") or "")
            for item in pair.get("evidence", [])
            if isinstance(item, dict) and item.get("source_relative_path")
        }
        if len(source_paths) >= 2:
            global_with_distinct_source_evidence += 1
    potential = len(paths) * (len(paths) - 1) // 2
    shortfall = max(0, requested_global - global_with_distinct_source_evidence)
    return {
        "schema_version": "rushia_rag_eval.feasibility.v1",
        "requested_pair_count": requested_pair_count,
        "requested_global_pair_count": requested_global,
        "selected_segment_count": len(evidence),
        "distinct_source_path_count": len(paths),
        "potential_cross_source_combinations": potential,
        "global_pairs_with_distinct_source_evidence": global_with_distinct_source_evidence,
        "shortfall": shortfall,
        "status": "passed" if shortfall == 0 else "shortfall",
        "note": (
            "A global pair counts when its evidence includes at least two distinct source paths. "
            "cross_source_link is optional metadata and is not required to freeze the dataset."
        ),
    }


def _sha256_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _question_execution_log(args: argparse.Namespace) -> ExecutionLogSink | None:
    if args.command == "source":
        return None
    dataset_id = str(getattr(args, "dataset_id", "") or "adhoc")
    generation_id = str(getattr(args, "generation_id", "") or "unknown")
    if args.command != "new":
        try:
            _, _, current = _current_workspace(args)
            generation_id = str(_load_current_manifest(current).get("generation_id") or generation_id)
        except Exception:
            pass
    return ExecutionLogSink(
        log_root=args.log_root,
        pipeline="question_generation",
        dataset_id=dataset_id,
        execution_id=generation_id,
        command=args.command,
    )


def execute(args: argparse.Namespace) -> dict[str, Any]:
    execution_log = _question_execution_log(args)
    if execution_log is not None:
        execution_log.emit(state="started", phase=args.command)
        if args.command == "build" and getattr(args, "generate_candidates", False):
            execution_log.emit_provider_call(
                provider=MODEL_PROVIDER,
                purpose="candidate_generation",
                attempt=1,
                status="started",
            )
    try:
        if args.command == "new":
            result = _new_generation(args)
        elif args.command == "source":
            result = _preview_source(args)
        elif args.command == "build":
            result = _build_drafts(
                args,
                provider_callback=execution_log.emit_provider_call if execution_log is not None else None,
            )
        elif args.command == "validate":
            result = _validate_current(args)
        elif args.command == "freeze":
            result = _freeze_current(args)
        else:
            raise ValueError(f"Unsupported command: {args.command}")
    except Exception as exc:
        if execution_log is not None:
            execution_log.finish(
                state="failed",
                phase=args.command,
                error={"type": exc.__class__.__name__, "message": str(exc)},
            )
        raise
    if execution_log is not None:
        counts = {
            key: result[key]
            for key in ("selected_count", "draft_pair_count", "pair_count", "case_count")
            if key in result
        }
        if args.command == "build" and getattr(args, "generate_candidates", False):
            execution_log.emit_provider_call(
                provider=MODEL_PROVIDER,
                purpose="candidate_generation",
                attempt=1,
                status="succeeded",
            )
        references = [str(value) for value in result.get("artifacts", {}).values()] if isinstance(result.get("artifacts"), dict) else []
        for key in ("current_workspace", "draft_path", "review_template_path", "dataset_dir"):
            if isinstance(result.get(key), str):
                references.append(result[key])
        execution_log.finish(
            state="succeeded" if result.get("ok") else "blocked",
            phase=args.command,
            counts=counts,
            artifact_refs=references,
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        result = execute(args)
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error_type": exc.__class__.__name__, "error": str(exc)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
