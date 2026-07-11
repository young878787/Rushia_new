from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from tqdm import tqdm

from .indexing import INDEX_FILENAMES, refresh_global_index_artifacts
from .io import read_json, write_json
from .manifest import build_input_manifest
from .memory_tagger import (
    build_stream_memory_artifact,
    build_stream_summary_artifact,
    summarize_stream,
    tag_stream_memory,
)
from .review import (
    approve_all_pending_memory_reviews,
    build_review_dashboard,
    build_review_decisions_template,
    write_review_dashboard_json,
    write_review_dashboard_markdown,
    write_review_highlights,
)
from .translation import (
    build_bilingual_artifact,
    create_client_from_env,
    translate_segment,
)
from .translation.opencode import TranslationMemoryResponseError
from .validation import validate_translation_memory_outputs
from .wiki_context import build_wiki_context_pack


DEFAULT_INPUT_DIR = "data_cleaned"
DEFAULT_TRANSLATED_DIR = "data_translated"
DEFAULT_MEMORY_DIR = "data_memory"
DEFAULT_INDEX_DIR = "data_memory/index"
DEFAULT_REVIEW_DASHBOARD_JSON_FILENAME = "review_queue_dashboard.json"
DEFAULT_REVIEW_DASHBOARD_MD_FILENAME = "review_queue_dashboard.md"
DEFAULT_REVIEW_DECISIONS_TEMPLATE_FILENAME = "review_decisions.template.json"
DEFAULT_LOG_ROOT = "logs/translation_memory"
DEFAULT_REPORT_FILENAME = "translation_memory_sample_report.json"
DEFAULT_MANIFEST_FILENAME = "input_manifest.json"
DEFAULT_REVIEW_HIGHLIGHTS_JSON_FILENAME = "review_highlights.json"
DEFAULT_REVIEW_HIGHLIGHTS_MD_FILENAME = "review_highlights.md"
DEFAULT_RUNTIME_LOG_FILENAME = "pipeline_log.jsonl"
DEFAULT_LLM_FAILURE_LOG_FILENAME = "llm_response_failures.jsonl"
DEFAULT_RETRY_CANDIDATES_FILENAME = "retry_candidates.json"
DEFAULT_PROBE_TEXT = "るしあはネクロマンサーです。"
DEFAULT_PROBE_GLOSSARY_HITS = [{"ja": "ネクロマンサー", "zh": "死靈法師"}]


def run_translation_memory_sample(
    *,
    input_dir: str | Path = DEFAULT_INPUT_DIR,
    translated_dir: str | Path = DEFAULT_TRANSLATED_DIR,
    memory_dir: str | Path = DEFAULT_MEMORY_DIR,
    index_dir: str | Path = DEFAULT_INDEX_DIR,
    report_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
    review_highlights_json_path: str | Path | None = None,
    review_highlights_md_path: str | Path | None = None,
    runtime_log_path: str | Path | None = None,
    log_root: str | Path = DEFAULT_LOG_ROOT,
    run_id: str | None = None,
    category: str | None = None,
    limit_files: int | None = None,
    limit_segments: int | None = None,
    limit_segments_per_file: int | None = None,
    dry_run: bool = False,
    show_progress: bool = True,
) -> dict[str, Any]:
    run_id = run_id or _make_run_id()
    log_dir = Path(log_root) / run_id
    report_path = _coalesce_path(report_path, log_dir / DEFAULT_REPORT_FILENAME)
    manifest_path = _coalesce_path(manifest_path, log_dir / DEFAULT_MANIFEST_FILENAME)
    review_highlights_json_path = _coalesce_path(
        review_highlights_json_path,
        log_dir / DEFAULT_REVIEW_HIGHLIGHTS_JSON_FILENAME,
    )
    review_highlights_md_path = _coalesce_path(
        review_highlights_md_path,
        log_dir / DEFAULT_REVIEW_HIGHLIGHTS_MD_FILENAME,
    )
    runtime_log_path = _coalesce_path(runtime_log_path, log_dir / DEFAULT_RUNTIME_LOG_FILENAME)
    llm_failure_log_path = log_dir / DEFAULT_LLM_FAILURE_LOG_FILENAME
    retry_candidates_path = log_dir / DEFAULT_RETRY_CANDIDATES_FILENAME

    manifest = build_input_manifest(
        input_dir,
        category=category,
        limit_files=limit_files,
        limit_segments=limit_segments,
        limit_segments_per_file=limit_segments_per_file,
    )
    context_pack = build_wiki_context_pack()
    write_json(manifest_path, manifest)
    write_json(Path(index_dir) / "wiki_context_pack.json", context_pack)
    _append_jsonl(
        runtime_log_path,
        {
            "event": "run_started",
            "run_id": run_id,
            "input_dir": str(input_dir),
            "category": category,
            "dry_run": dry_run,
            "summary": manifest["summary"],
            "translated_dir": str(translated_dir),
            "memory_dir": str(memory_dir),
            "index_dir": str(index_dir),
        },
    )

    client = None if dry_run else create_client_from_env()
    outputs: list[dict[str, Any]] = []
    llm_diagnostic_count = 0
    selected_files = [file_item for file_item in manifest["files"] if file_item["selected_count"] > 0]
    total_progress_units = manifest["summary"]["selected_count"] + (len(selected_files) * 2)
    enable_progress = bool(show_progress and sys.stderr.isatty() and total_progress_units > 0)

    with tqdm(
        total=total_progress_units,
        desc="🧠 translation memory",
        unit="step",
        disable=not enable_progress,
    ) as progress_bar:
        for file_item in manifest["files"]:
            if file_item["selected_count"] <= 0:
                continue

            stem = file_item["source_stem"]
            bilingual_path = _artifact_path(translated_dir, file_item, f"{stem}.bilingual.json")
            summary_path = _artifact_path(memory_dir, file_item, f"{stem}.stream_summary.json")
            memory_path = _artifact_path(memory_dir, file_item, f"{stem}.memory.json")
            progress_bar.set_postfix_str(f"{stem} | translate")
            _append_jsonl(
                runtime_log_path,
                {
                    "event": "file_started",
                    "run_id": run_id,
                    "source_path": file_item["source_path"],
                    "source_stem": stem,
                    "selected_count": file_item["selected_count"],
                },
            )

            bilingual = build_bilingual_artifact(
                file_item,
                context_pack,
                client=client,
                dry_run=dry_run,
                progress_callback=lambda _event: progress_bar.update(1),
            )
            file_llm_diagnostic_count = 0
            if client is not None:
                file_llm_diagnostic_count += _write_client_failures(
                    client,
                    llm_failure_log_path,
                    run_id=run_id,
                    stage="translation",
                    file_item=file_item,
                )
            summary_payload = None
            memory_payload = None
            stage_errors: list[str] = []
            summary_status = "dry_run" if dry_run else "skipped"
            memory_status = "dry_run" if dry_run else "skipped"
            ok_translation_count = sum(
                1 for segment in bilingual["segments"] if segment.get("translation_status") == "ok"
            )
            progress_bar.set_postfix_str(f"{stem} | summary")
            if not dry_run and ok_translation_count > 0:
                try:
                    summary_payload = summarize_stream(client, bilingual, context_pack)
                    summary_status = "ok"
                except Exception as exc:  # noqa: BLE001 - report provider/schema failure without hiding it.
                    summary_status = "failed"
                    stage_errors.append(f"stream_summary_failed: {type(exc).__name__}: {exc}")
                    file_llm_diagnostic_count += _write_exception_diagnostic(
                        exc,
                        llm_failure_log_path,
                        run_id=run_id,
                        stage="stream_summary",
                        file_item=file_item,
                    )
            elif not dry_run:
                stage_errors.append("stream_summary_skipped: no successful translations")
            progress_bar.update(1)

            stream_summary = build_stream_summary_artifact(
                bilingual,
                output_path=str(bilingual_path),
                dry_run=dry_run,
                summary_payload=summary_payload,
            )
            progress_bar.set_postfix_str(f"{stem} | memory")
            if not dry_run and ok_translation_count > 0 and summary_payload is not None:
                try:
                    memory_payload = tag_stream_memory(client, bilingual, stream_summary, context_pack)
                    memory_status = "ok"
                except Exception as exc:  # noqa: BLE001 - report provider/schema failure without hiding it.
                    memory_status = "failed"
                    stage_errors.append(f"memory_tagger_failed: {type(exc).__name__}: {exc}")
                    file_llm_diagnostic_count += _write_exception_diagnostic(
                        exc,
                        llm_failure_log_path,
                        run_id=run_id,
                        stage="memory_tagger",
                        file_item=file_item,
                    )
            elif not dry_run:
                stage_errors.append("memory_tagger_skipped: missing successful summary")
            progress_bar.update(1)

            stream_memory = build_stream_memory_artifact(
                {**bilingual, "bilingual_path": str(bilingual_path)},
                str(summary_path),
                dry_run=dry_run,
                memory_payload=memory_payload,
            )
            stream_memory["bilingual_path"] = str(bilingual_path)
            if memory_status == "ok":
                stream_summary["event_candidate_ids"] = [
                    str(item.get("event_id") or "").strip()
                    for item in stream_memory.get("event_items", [])
                    if str(item.get("event_id") or "").strip()
                ]
            else:
                stream_summary["event_candidate_ids"] = []
            if stage_errors:
                bilingual["stage_errors"] = stage_errors
                stream_summary["stage_errors"] = stage_errors
                stream_memory["stage_errors"] = stage_errors
                stream_summary["needs_review"] = True
                stream_memory["needs_review"] = True

            write_json(bilingual_path, bilingual)
            write_json(summary_path, stream_summary)
            write_json(memory_path, stream_memory)
            output_record = {
                "source_path": file_item["source_path"],
                "bilingual_path": str(bilingual_path),
                "stream_summary_path": str(summary_path),
                "memory_path": str(memory_path),
                "selected_count": file_item["selected_count"],
                "translation_status_counts": _status_counts(bilingual["segments"]),
                "summary_status": summary_status,
                "memory_status": memory_status,
                "llm_diagnostic_count": file_llm_diagnostic_count,
                "stage_errors": stage_errors,
            }
            output_record["ready_for_downstream"] = _ready_for_downstream(output_record, dry_run=dry_run)
            output_record["retry_recommended"] = _retry_recommended(output_record, dry_run=dry_run)
            if output_record["ready_for_downstream"]:
                output_record["readiness"] = "ready"
            elif output_record["retry_recommended"]:
                output_record["readiness"] = "retry_recommended"
            else:
                output_record["readiness"] = "not_ready"
            llm_diagnostic_count += file_llm_diagnostic_count
            outputs.append(output_record)
            _append_jsonl(
                runtime_log_path,
                {
                    "event": "file_completed",
                    "run_id": run_id,
                    "source_path": file_item["source_path"],
                    "source_stem": stem,
                    "selected_count": file_item["selected_count"],
                    "translation_status_counts": output_record["translation_status_counts"],
                    "summary_status": summary_status,
                    "memory_status": memory_status,
                    "ready_for_downstream": output_record["ready_for_downstream"],
                    "retry_recommended": output_record["retry_recommended"],
                    "readiness": output_record["readiness"],
                    "llm_diagnostic_count": file_llm_diagnostic_count,
                    "stage_errors": stage_errors,
                    "bilingual_path": str(bilingual_path),
                    "stream_summary_path": str(summary_path),
                    "memory_path": str(memory_path),
                },
            )

    coverage_summary = _translation_coverage_summary(outputs)
    index_artifacts = refresh_global_index_artifacts(
        memory_dir=memory_dir,
        index_dir=index_dir,
        translation_coverage_summary=coverage_summary,
    )
    review_highlights = write_review_highlights(
        index_artifacts["conflict_queue"],
        index_artifacts["human_review_log"],
        json_path=review_highlights_json_path,
        md_path=review_highlights_md_path,
    )
    retry_candidates = _build_retry_candidates(
        outputs,
        run_id=run_id,
        retry_candidates_path=retry_candidates_path,
    )
    write_json(retry_candidates_path, retry_candidates)
    overall_status = _overall_status(outputs, dry_run=dry_run)
    memory_index_items = index_artifacts["memory_index"]["memory_index"]
    graph_publishable_items = index_artifacts["graph_memory_publishable"]["items"]
    persona_candidate_items = index_artifacts["persona_memory_candidates"]["items"]
    persona_publishable_items = index_artifacts["persona_memory_publishable"]["items"]
    kg_triples_items = index_artifacts["kg_triples_preview"]["items"]
    skipped_atomic_notes = index_artifacts["kg_triples_preview"].get("skipped_atomic_notes") or {}
    translation_status_counts = _aggregate_translation_status_counts(outputs)
    relation_quality = _relation_quality_summary(kg_triples_items)
    review_items = index_artifacts["review_queue"]["items"]
    human_review_items = index_artifacts["human_review_log"]["items"]
    index_summary = {
        "entity_count": len(index_artifacts["entity_index"]["entities"]),
        "event_count": len(index_artifacts["event_index"]["event_index"]),
        "memory_count": len(memory_index_items),
        "graph_ready_memory_count": sum(1 for item in memory_index_items if item.get("graph_ready") is True),
        "graph_publishable_count": len(graph_publishable_items),
        "persona_candidate_count": len(persona_candidate_items),
        "persona_ready_memory_count": sum(1 for item in memory_index_items if item.get("persona_ready") is True),
        "persona_publishable_count": len(persona_publishable_items),
        "kg_triple_count": len(kg_triples_items),
        "related_to_count": relation_quality["related_to_count"],
        "related_to_ratio": relation_quality["related_to_ratio"],
        "unknown_predicate_count": relation_quality["unknown_predicate_count"],
        "object_entity_link_count": relation_quality["object_entity_link_count"],
        "object_entity_link_ratio": relation_quality["object_entity_link_ratio"],
        "skipped_atomic_note_count": int(skipped_atomic_notes.get("count") or 0),
        "conflict_count": len(index_artifacts["conflict_queue"]["items"]),
        "review_count": len(review_items),
        "pending_review_count": sum(1 for item in review_items if item.get("review_status") == "pending"),
        "human_review_decision_count": len(human_review_items),
        "review_highlight_count": len(review_highlights["items"]),
        "llm_diagnostic_count": llm_diagnostic_count,
        "retry_candidate_count": len(retry_candidates["items"]),
        "translation_status_counts": translation_status_counts,
        "non_ok_segment_count": coverage_summary["non_ok_segment_count"],
        "memory_coverage_loss_reasons": coverage_summary["memory_coverage_loss_reasons"],
        "source_files_with_translation_gaps": coverage_summary["source_files_with_translation_gaps"],
    }
    ready_for_downstream = _report_ready_for_downstream(outputs, dry_run=dry_run)
    retry_recommended = any(output.get("retry_recommended") is True for output in outputs)
    report = {
        "schema_version": 1,
        "artifact_type": "translation_memory_sample_report",
        "overall_status": overall_status,
        "dry_run": dry_run,
        "preflight_ready": bool(dry_run and outputs),
        "ready_for_downstream": ready_for_downstream,
        "retry_recommended": retry_recommended,
        "run_id": run_id,
        "log_dir": str(log_dir),
        "runtime_log_path": str(runtime_log_path),
        "llm_failure_log_path": str(llm_failure_log_path),
        "retry_candidates_path": str(retry_candidates_path),
        "input_dir": str(input_dir),
        "category": category,
        "limit_segments_per_file": limit_segments_per_file,
        "translated_dir": str(translated_dir),
        "memory_dir": str(memory_dir),
        "manifest_path": str(manifest_path),
        "review_highlights_json_path": str(review_highlights_json_path),
        "review_highlights_md_path": str(review_highlights_md_path),
        "context_pack_path": str(Path(index_dir) / "wiki_context_pack.json"),
        "index_artifact_paths": {
            key: str(Path(index_dir) / filename) for key, filename in sorted(INDEX_FILENAMES.items())
        },
        "summary": manifest["summary"],
        "index_summary": index_summary,
        "semantic_readiness": _semantic_readiness(
            outputs,
            index_summary,
            dry_run=dry_run,
            ready_for_downstream=ready_for_downstream,
            retry_recommended=retry_recommended,
        ),
        "outputs": outputs,
    }
    write_json(report_path, report)
    _append_jsonl(
        runtime_log_path,
        {
            "event": "run_completed",
            "run_id": run_id,
            "overall_status": report["overall_status"],
            "ready_for_downstream": report["ready_for_downstream"],
            "retry_recommended": report["retry_recommended"],
            "output_count": len(outputs),
            "report_path": str(report_path),
            "retry_candidates_path": str(retry_candidates_path),
            "review_highlights_json_path": str(review_highlights_json_path),
            "review_highlights_md_path": str(review_highlights_md_path),
        },
    )
    return report


def run_translation_memory_pipeline(**kwargs: Any) -> dict[str, Any]:
    return run_translation_memory_sample(**kwargs)


def probe_translation_memory(*, text: str = DEFAULT_PROBE_TEXT) -> dict[str, Any]:
    try:
        client = create_client_from_env()
    except Exception as exc:  # noqa: BLE001 - command reports env/config status.
        return {
            "ok": False,
            "stage": "create_client",
            "error_type": type(exc).__name__,
            "error": str(exc),
        }

    try:
        result = translate_segment(
            client,
            {"text": text, "raw_text": text},
            glossary_hits=DEFAULT_PROBE_GLOSSARY_HITS,
        )
    except requests.exceptions.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        return {
            "ok": False,
            "stage": "translate_segment",
            "error_type": type(exc).__name__,
            "status_code": status_code,
            "model": client.model,
            "url": client.url,
        }
    except TranslationMemoryResponseError as exc:
        return {
            "ok": False,
            "stage": "translate_segment",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "diagnostics": exc.diagnostics,
            "model": client.model,
            "url": client.url,
        }
    except Exception as exc:  # noqa: BLE001 - command reports provider/schema status.
        return {
            "ok": False,
            "stage": "translate_segment",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "model": client.model,
            "url": client.url,
        }

    return {
        "ok": True,
        "translation_status": result.get("translation_status"),
        "has_zh_tw_text": bool(result.get("zh_tw_text")),
        "zh_tw_text_length": len(result.get("zh_tw_text", "")),
        "model": client.model,
        "url": client.url,
    }


def _artifact_path(base_dir: str | Path, file_item: dict[str, Any], filename: str) -> Path:
    relative_dir = Path(str(file_item.get("source_relative_dir") or ""))
    base_path = Path(base_dir)
    parts = relative_dir.parts
    if parts and base_path.name == parts[0]:
        parts = parts[1:]
    return base_path.joinpath(*parts, filename)


def _status_counts(segments: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for segment in segments:
        status = str(segment.get("translation_status") or "missing")
        counts[status] = counts.get(status, 0) + 1
    return dict(sorted(counts.items()))


def _aggregate_translation_status_counts(outputs: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for output in outputs:
        for status, count in (output.get("translation_status_counts") or {}).items():
            key = str(status or "missing")
            counts[key] = counts.get(key, 0) + int(count or 0)
    return dict(sorted(counts.items()))


def _translation_coverage_summary(outputs: list[dict[str, Any]]) -> dict[str, Any]:
    reason_counts: dict[str, int] = {}
    source_paths: list[str] = []
    non_ok_count = 0
    for output in outputs:
        status_counts = output.get("translation_status_counts") or {}
        source_has_gap = False
        for status, count in status_counts.items():
            status_key = str(status or "missing")
            count_value = int(count or 0)
            if status_key == "ok" or count_value <= 0:
                continue
            non_ok_count += count_value
            reason_counts[status_key] = reason_counts.get(status_key, 0) + count_value
            source_has_gap = True
        if source_has_gap:
            source_path = str(output.get("source_path") or "").strip()
            if source_path and source_path not in source_paths:
                source_paths.append(source_path)
    return {
        "non_ok_segment_count": non_ok_count,
        "memory_coverage_loss_reasons": dict(sorted(reason_counts.items())),
        "source_files_with_translation_gaps": source_paths,
    }


def _relation_quality_summary(kg_triples: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(kg_triples)
    related_to_count = sum(1 for item in kg_triples if item.get("relation_type") == "related_to")
    unknown_predicate_count = sum(
        1
        for item in kg_triples
        if item.get("relation_type") == "related_to"
        and str(item.get("predicate_raw") or item.get("predicate") or "").strip()
        and str(item.get("predicate_raw") or item.get("predicate") or "").strip() != "related_to"
    )
    linked_count = sum(1 for item in kg_triples if item.get("object_entity_id"))
    return {
        "related_to_count": related_to_count,
        "related_to_ratio": round(related_to_count / total, 4) if total else 0.0,
        "unknown_predicate_count": unknown_predicate_count,
        "object_entity_link_count": linked_count,
        "object_entity_link_ratio": round(linked_count / total, 4) if total else 0.0,
    }


def _overall_status(outputs: list[dict[str, Any]], *, dry_run: bool) -> str:
    if dry_run:
        return "dry_run_ready"
    for output in outputs:
        if output.get("stage_errors"):
            return "partial"
        status_counts = output.get("translation_status_counts") or {}
        if status_counts.get("failed") or status_counts.get("needs_review"):
            return "partial"
    return "ready"


def _ready_for_downstream(output: dict[str, Any], *, dry_run: bool) -> bool:
    if dry_run:
        return False
    status_counts = output.get("translation_status_counts") or {}
    return (
        output.get("summary_status") == "ok"
        and output.get("memory_status") == "ok"
        and not output.get("stage_errors")
        and not status_counts.get("failed")
        and not status_counts.get("needs_review")
    )


def _report_ready_for_downstream(outputs: list[dict[str, Any]], *, dry_run: bool) -> bool:
    if dry_run:
        return False
    if not outputs:
        return False
    return all(output.get("ready_for_downstream") is True for output in outputs)


def _semantic_readiness(
    outputs: list[dict[str, Any]],
    index_summary: dict[str, Any],
    *,
    dry_run: bool,
    ready_for_downstream: bool,
    retry_recommended: bool,
) -> dict[str, Any]:
    graph_reasons: list[str] = []
    if dry_run:
        graph_reasons.append("dry_run")
    if not outputs:
        graph_reasons.append("no_outputs")
    if not ready_for_downstream:
        graph_reasons.append("not_ready_for_downstream")
    if retry_recommended:
        graph_reasons.append("retry_recommended")
    if int(index_summary.get("memory_count") or 0) <= 0:
        graph_reasons.append("empty_memory_index")
    if int(index_summary.get("kg_triple_count") or 0) <= 0:
        graph_reasons.append("empty_kg_triples")
    if int(index_summary.get("entity_count") or 0) <= 0:
        graph_reasons.append("empty_entity_index")
    if int(index_summary.get("graph_publishable_count") or 0) <= 0:
        graph_reasons.append("empty_graph_publishable_memory")
    if float(index_summary.get("related_to_ratio") or 0.0) > 0.2:
        graph_reasons.append("high_related_to_ratio")
    if int(index_summary.get("unknown_predicate_count") or 0) > 0:
        graph_reasons.append("unknown_relation_predicates")
    if (
        int(index_summary.get("kg_triple_count") or 0) > 0
        and float(index_summary.get("object_entity_link_ratio") or 0.0) < 0.2
    ):
        graph_reasons.append("low_object_entity_link_ratio")
    if int(index_summary.get("non_ok_segment_count") or 0) > 0:
        graph_reasons.append("translation_coverage_loss")

    persona_reasons = list(graph_reasons)
    if int(index_summary.get("pending_review_count") or 0) > 0:
        persona_reasons.append("pending_review_queue")
    if (
        int(index_summary.get("persona_candidate_count") or 0) > 0
        and int(index_summary.get("human_review_decision_count") or 0) <= 0
    ):
        persona_reasons.append("empty_human_review_log")
    if int(index_summary.get("persona_ready_memory_count") or 0) <= 0:
        persona_reasons.append("empty_persona_ready_memory")
    if int(index_summary.get("persona_publishable_count") or 0) <= 0:
        persona_reasons.append("empty_persona_publishable_memory")

    return {
        "graph_rag_ready": not graph_reasons,
        "graph_rag_blockers": graph_reasons,
        "persona_memory_ready": not persona_reasons,
        "persona_memory_blockers": persona_reasons,
    }


def _retry_recommended(output: dict[str, Any], *, dry_run: bool) -> bool:
    if dry_run:
        return False
    status_counts = output.get("translation_status_counts") or {}
    return bool(
        output.get("stage_errors")
        or output.get("summary_status") == "failed"
        or output.get("memory_status") == "failed"
        or status_counts.get("failed")
        or status_counts.get("needs_review")
    )


def _build_retry_candidates(
    outputs: list[dict[str, Any]],
    *,
    run_id: str,
    retry_candidates_path: str | Path,
) -> dict[str, Any]:
    items = []
    for output in outputs:
        if output.get("retry_recommended") is not True:
            continue
        items.append(
            {
                "source_path": output.get("source_path"),
                "bilingual_path": output.get("bilingual_path"),
                "stream_summary_path": output.get("stream_summary_path"),
                "memory_path": output.get("memory_path"),
                "failed_stages": _failed_stages(output),
                "reason": _retry_reason(output),
                "translation_status_counts": output.get("translation_status_counts") or {},
                "summary_status": output.get("summary_status"),
                "memory_status": output.get("memory_status"),
                "llm_diagnostic_count": output.get("llm_diagnostic_count", 0),
                "stage_errors": output.get("stage_errors") or [],
            }
        )
    return {
        "schema_version": 1,
        "artifact_type": "translation_memory_retry_candidates",
        "run_id": run_id,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "retry_candidate_count": len(items),
        "path": str(retry_candidates_path),
        "items": items,
    }


def _failed_stages(output: dict[str, Any]) -> list[str]:
    stages = []
    status_counts = output.get("translation_status_counts") or {}
    if status_counts.get("failed") or status_counts.get("needs_review"):
        stages.append("translation")
    if output.get("summary_status") == "failed":
        stages.append("stream_summary")
    if output.get("memory_status") == "failed":
        stages.append("memory_tagger")
    for error in output.get("stage_errors") or []:
        error_text = str(error)
        if error_text.startswith("stream_summary_failed") and "stream_summary" not in stages:
            stages.append("stream_summary")
        if error_text.startswith("memory_tagger_failed") and "memory_tagger" not in stages:
            stages.append("memory_tagger")
    return stages


def _retry_reason(output: dict[str, Any]) -> str:
    status_counts = output.get("translation_status_counts") or {}
    if status_counts.get("failed"):
        return "translation_failed"
    if status_counts.get("needs_review"):
        return "translation_needs_review"
    stage_errors = output.get("stage_errors") or []
    for error in stage_errors:
        error_text = str(error)
        if "_failed" in error_text:
            return error_text
    if output.get("summary_status") == "failed":
        return "stream_summary_failed"
    if output.get("memory_status") == "failed":
        return "memory_tagger_failed"
    return "retry_recommended"


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input-dir", default=DEFAULT_INPUT_DIR)
    parser.add_argument("--translated-dir", default=DEFAULT_TRANSLATED_DIR)
    parser.add_argument("--memory-dir", default=DEFAULT_MEMORY_DIR)
    parser.add_argument("--index-dir", default=DEFAULT_INDEX_DIR)
    parser.add_argument("--log-root", default=DEFAULT_LOG_ROOT)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--report-path", default=None)
    parser.add_argument("--manifest-path", default=None)
    parser.add_argument("--review-highlights-json-path", default=None)
    parser.add_argument("--review-highlights-md-path", default=None)
    parser.add_argument("--runtime-log-path", default=None)
    parser.add_argument("--category", default=None, help="Optional category under input-dir, e.g. 雜談.")
    parser.add_argument("--limit-files", type=int, default=None)
    parser.add_argument("--limit-segments", type=int, default=None)
    parser.add_argument(
        "--limit-segments-per-file",
        type=int,
        default=None,
        help="Optional per-file selected segment cap for human-friendly sampling.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Do not call OpenCode; write skipped artifacts.")
    parser.add_argument("--no-progress", action="store_true", help="Disable visible tqdm progress output.")


def _add_validate_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--log-root", default=DEFAULT_LOG_ROOT)
    parser.add_argument("--run-id", default="latest")
    parser.add_argument("--report-path", default=None)
    parser.add_argument("--translated-dir", default=DEFAULT_TRANSLATED_DIR)
    parser.add_argument("--memory-dir", default=DEFAULT_MEMORY_DIR)
    parser.add_argument("--index-dir", default=DEFAULT_INDEX_DIR)
    parser.add_argument("--review-highlights-path", default=None)


def _add_probe_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--text",
        default=DEFAULT_PROBE_TEXT,
        help="Short Japanese text to translate for the probe.",
    )


def build_run_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Rushia translation/memory pipeline.")
    _add_run_arguments(parser)
    return parser


def build_validate_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate generated translation/memory artifacts.")
    _add_validate_arguments(parser)
    return parser


def build_probe_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Probe OpenCode auth and translation JSON contract.")
    _add_probe_arguments(parser)
    return parser


def build_root_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Rushia memory workflow CLI.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run the translation/memory pipeline.")
    _add_run_arguments(run_parser)

    validate_parser = subparsers.add_parser("validate", help="Validate generated translation/memory artifacts.")
    _add_validate_arguments(validate_parser)

    probe_parser = subparsers.add_parser("probe", help="Probe OpenCode auth and translation JSON contract.")
    _add_probe_arguments(probe_parser)

    review_parser = subparsers.add_parser("review", help="Export or inspect the human review dashboard.")
    review_subparsers = review_parser.add_subparsers(dest="review_command", required=True)
    export_parser = review_subparsers.add_parser("export", help="Write dashboard JSON, Markdown, and template.")
    _add_review_common_arguments(export_parser)
    export_parser.add_argument("--output-dir", default=None)
    export_parser.add_argument("--status", choices=("pending", "decided", "stale", "orphaned"))
    export_parser.add_argument("--priority", choices=("high", "medium", "low"))
    export_parser.add_argument("--review-type")
    export_parser.add_argument("--target-type", choices=("memory", "conflict"))
    status_parser = review_subparsers.add_parser("status", help="Print the complete dashboard summary as JSON.")
    _add_review_common_arguments(status_parser)
    approve_all_parser = review_subparsers.add_parser(
        "approve-all-memory",
        help="Append approval decisions for every pending memory review target.",
    )
    _add_review_common_arguments(approve_all_parser)
    approve_all_parser.add_argument("--reviewer", required=True)
    approve_all_parser.add_argument(
        "--note",
        default="Reviewer confirmed all current memory review targets.",
    )
    approve_all_parser.add_argument("--yes", action="store_true", help="Required to append human review decisions.")

    return parser


def _execute_run(args: argparse.Namespace) -> int:
    kwargs = _namespace_to_kwargs(args, skip={"command"})
    kwargs["show_progress"] = not bool(kwargs.pop("no_progress", False))
    report = run_translation_memory_pipeline(**kwargs)
    print(
        "完成 translation memory pipeline："
        f"status={report['overall_status']} "
        f"files={report['summary']['file_count']} "
        f"selected={report['summary']['selected_count']} "
        f"dry_run={report['dry_run']} "
        f"log_dir={report['log_dir']}"
    )
    return 0


def _execute_validate(args: argparse.Namespace) -> int:
    kwargs = _namespace_to_kwargs(args, skip={"command"})
    log_root = Path(str(kwargs.pop("log_root")))
    run_id = kwargs.pop("run_id", "latest")
    report_path = kwargs.get("report_path")
    review_highlights_path = kwargs.get("review_highlights_path")
    if report_path is None or review_highlights_path is None:
        latest_run_dir = _resolve_existing_run_dir(log_root, run_id)
        kwargs["report_path"] = report_path or latest_run_dir / DEFAULT_REPORT_FILENAME
        kwargs["review_highlights_path"] = (
            review_highlights_path or latest_run_dir / DEFAULT_REVIEW_HIGHLIGHTS_JSON_FILENAME
        )
    result = validate_translation_memory_outputs(**kwargs)
    print(json.dumps({"ok": result["ok"], "issue_count": result["issue_count"]}, ensure_ascii=False))
    if not result["ok"]:
        print(json.dumps(result["issues"], ensure_ascii=False, indent=2))
        return 1
    return 0


def _execute_probe(args: argparse.Namespace) -> int:
    result = probe_translation_memory(text=args.text)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def _add_review_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--index-dir", default=DEFAULT_INDEX_DIR)


def _load_review_dashboard(index_dir: str | Path) -> dict[str, Any]:
    root = Path(index_dir)
    required = {
        "review_queue": "review_queue.json",
        "conflict_queue": "conflict_queue.json",
        "human_review_log": "human_review_log.json",
        "memory_index": "memory_index.json",
        "graph_memory_publishable": "graph_memory_publishable.json",
        "persona_memory_candidates": "persona_memory_candidates.json",
        "persona_memory_publishable": "persona_memory_publishable.json",
    }
    payloads = {key: read_json(root / filename) for key, filename in required.items()}
    return build_review_dashboard(**payloads)


def _execute_review(args: argparse.Namespace) -> int:
    dashboard = _load_review_dashboard(args.index_dir)
    if args.review_command == "status":
        print(json.dumps(dashboard["summary"], ensure_ascii=False))
        return 1 if dashboard["summary"].get("orphaned") else 0
    if args.review_command == "export":
        output_dir = Path(args.output_dir or args.index_dir)
        json_path = output_dir / DEFAULT_REVIEW_DASHBOARD_JSON_FILENAME
        md_path = output_dir / DEFAULT_REVIEW_DASHBOARD_MD_FILENAME
        template_path = output_dir / DEFAULT_REVIEW_DECISIONS_TEMPLATE_FILENAME
        write_review_dashboard_json(json_path, dashboard)
        write_review_dashboard_markdown(
            md_path,
            dashboard,
            status=args.status,
            priority=args.priority,
            review_type=args.review_type,
            target_type=args.target_type,
        )
        write_json(template_path, build_review_decisions_template(dashboard))
        print(json.dumps({"summary": dashboard["summary"], "json_path": str(json_path), "md_path": str(md_path), "template_path": str(template_path)}, ensure_ascii=False))
        return 1 if dashboard["summary"].get("orphaned") else 0
    if args.review_command == "approve-all-memory":
        pending_count = sum(
            item.get("target_type") == "memory" and item.get("status") == "pending"
            for item in dashboard.get("items", [])
            if isinstance(item, dict)
        )
        if not args.yes:
            print(json.dumps({"pending_memory_review_count": pending_count, "dry_run": True}, ensure_ascii=False))
            return 0
        index_dir = Path(args.index_dir)
        appended = approve_all_pending_memory_reviews(
            index_dir / "human_review_log.json",
            dashboard,
            reviewer=args.reviewer,
            decision_note=args.note,
        )
        existing_graph_view = read_json(index_dir / "graph_memory_publishable.json")
        refreshed = refresh_global_index_artifacts(
            memory_dir=DEFAULT_MEMORY_DIR,
            index_dir=index_dir,
            translation_coverage_summary=existing_graph_view.get("translation_coverage_summary"),
        )
        print(
            json.dumps(
                {
                    "approved_memory_review_count": len(appended),
                    "review_summary": refreshed["review_dashboard"]["summary"],
                },
                ensure_ascii=False,
            )
        )
        return 0
    raise ValueError(f"Unsupported review command: {args.review_command}")


def _namespace_to_kwargs(args: argparse.Namespace, *, skip: set[str] | None = None) -> dict[str, Any]:
    skip = skip or set()
    return {key: value for key, value in vars(args).items() if key not in skip}


def _make_run_id() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H%M%S")


def _coalesce_path(path: str | Path | None, default_path: Path) -> Path:
    if path is None:
        return default_path
    return Path(path)


def _append_jsonl(path: str | Path, payload: dict[str, Any]) -> None:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("a", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False)
        fh.write("\n")


def _write_client_failures(
    client: Any,
    path: str | Path,
    *,
    run_id: str,
    stage: str,
    file_item: dict[str, Any],
) -> int:
    failures = []
    if hasattr(client, "drain_response_failures"):
        failures = client.drain_response_failures()
    count = 0
    for failure in failures:
        _append_jsonl(path, _build_llm_failure_record(failure, run_id=run_id, stage=stage, file_item=file_item))
        count += 1
    return count


def _write_exception_diagnostic(
    exc: Exception,
    path: str | Path,
    *,
    run_id: str,
    stage: str,
    file_item: dict[str, Any],
) -> int:
    if not isinstance(exc, TranslationMemoryResponseError):
        return 0
    _append_jsonl(path, _build_llm_failure_record(exc.diagnostics, run_id=run_id, stage=stage, file_item=file_item))
    return 1


def _build_llm_failure_record(
    diagnostics: dict[str, Any],
    *,
    run_id: str,
    stage: str,
    file_item: dict[str, Any],
) -> dict[str, Any]:
    return {
        "event": "llm_response_failure",
        "run_id": run_id,
        "stage": stage,
        "source_path": file_item.get("source_path"),
        "source_stem": file_item.get("source_stem"),
        **diagnostics,
    }


def _resolve_existing_run_dir(log_root: str | Path, run_id: str | None) -> Path:
    root = Path(log_root)
    if run_id not in {None, "", "latest"}:
        run_dir = root / str(run_id)
        if (run_dir / DEFAULT_REPORT_FILENAME).exists():
            return run_dir
        raise FileNotFoundError(f"找不到 translation memory run：{run_dir}")

    if not root.exists():
        raise FileNotFoundError(f"找不到 translation memory logs：{root}")

    candidates = [path for path in root.iterdir() if path.is_dir() and (path / DEFAULT_REPORT_FILENAME).exists()]
    if not candidates:
        raise FileNotFoundError(f"找不到任何 translation memory report：{root}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def run_main(argv: list[str] | None = None) -> int:
    args = build_run_arg_parser().parse_args(argv)
    return _execute_run(args)


def validate_main(argv: list[str] | None = None) -> int:
    args = build_validate_arg_parser().parse_args(argv)
    return _execute_validate(args)


def probe_main(argv: list[str] | None = None) -> int:
    args = build_probe_arg_parser().parse_args(argv)
    return _execute_probe(args)


def main(argv: list[str] | None = None) -> int:
    args = build_root_arg_parser().parse_args(argv)
    if args.command == "run":
        return _execute_run(args)
    if args.command == "validate":
        return _execute_validate(args)
    if args.command == "probe":
        return _execute_probe(args)
    if args.command == "review":
        return _execute_review(args)
    raise ValueError(f"Unsupported command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
