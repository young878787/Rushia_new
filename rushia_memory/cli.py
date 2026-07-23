from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import requests
from tqdm import tqdm

from .indexing import (
    build_memory_index_v2,
    publish_stream_memory_with_v2_indexes,
    refresh_memory_index_v2,
    write_memory_index_v2_artifacts,
)
from .io import cleanup_stale_temp_files, now_taipei_iso, read_json, write_json
from .manifest import build_input_manifest
from .memory_tagger import build_stream_memory_artifact, organize_stream_memory
from .memory_tagger.opencode import RollingWindowMemoryError
from .resume import load_resume_state, update_resume_state
from .schemas import CONTEXT_PACK_VERSION, PROMPT_VERSION_TRANSLATION
from .translation import build_bilingual_artifact, create_client_from_env, create_memory_client_from_env
from .translation.opencode import TranslationMemoryResponseError
from .validation import validate_translation_memory_outputs
from .wiki_context import build_wiki_context_pack


DEFAULT_INPUT_DIR = "data/cleaned"
DEFAULT_TRANSLATED_DIR = "data/translated"
DEFAULT_MEMORY_DIR = "data/memory"
DEFAULT_INDEX_DIR = "data/memory/index"
DEFAULT_CONTEXT_PATH = "data/memory/context/wiki_context_pack.json"
DEFAULT_LOG_ROOT = "logs/translation_memory"
DEFAULT_INPUT_MANIFEST_PATH = f"{DEFAULT_LOG_ROOT}/input_manifest.json"
DEFAULT_STATUS_PATH = f"{DEFAULT_LOG_ROOT}/pipeline_status.json"
DEFAULT_REPORT_PATH = f"{DEFAULT_LOG_ROOT}/pipeline_report.json"
DEFAULT_EVENTS_PATH = f"{DEFAULT_LOG_ROOT}/pipeline_events.json"
DEFAULT_LLM_FAILURES_PATH = f"{DEFAULT_LOG_ROOT}/llm_failures.json"
DEFAULT_RESUME_STATE_PATH = f"{DEFAULT_LOG_ROOT}/resume_state.json"
DEFAULT_CLASSIFICATION_ISSUES_PATH = "reports/memory_index/classification_issues.json"
DEFAULT_VALIDATION_PATH = "reports/memory_index/validation.json"


def run_translation_memory_sample(
    *,
    input_dir: str | Path = DEFAULT_INPUT_DIR,
    translated_dir: str | Path = DEFAULT_TRANSLATED_DIR,
    memory_dir: str | Path = DEFAULT_MEMORY_DIR,
    index_dir: str | Path = DEFAULT_INDEX_DIR,
    report_path: str | Path = DEFAULT_REPORT_PATH,
    manifest_path: str | Path = DEFAULT_INPUT_MANIFEST_PATH,
    runtime_log_path: str | Path = DEFAULT_EVENTS_PATH,
    llm_failures_path: str | Path = DEFAULT_LLM_FAILURES_PATH,
    status_path: str | Path = DEFAULT_STATUS_PATH,
    context_path: str | Path = DEFAULT_CONTEXT_PATH,
    classification_issues_path: str | Path = DEFAULT_CLASSIFICATION_ISSUES_PATH,
    validation_path: str | Path = DEFAULT_VALIDATION_PATH,
    resume_state_path: str | Path = DEFAULT_RESUME_STATE_PATH,
    category: str | None = None,
    limit_files: int | None = None,
    limit_segments: int | None = None,
    limit_segments_per_file: int | None = None,
    dry_run: bool = False,
    show_progress: bool = True,
    resume: bool = False,
    reset_resume: bool = False,
) -> dict[str, Any]:
    """Run the v2 pipeline; injectable paths are reserved for internal tests only.

    When ``resume`` is True, sources whose ``source_path`` appears in
    ``resume_state_path`` with both ``bilingual.json`` and ``memory.json`` already
    on disk are skipped — the LLM calls are not re-issued. Set ``reset_resume`` to
    True to discard the previous resume state before starting the run.
    """
    paths = {
        "input_dir": Path(input_dir),
        "translated_dir": Path(translated_dir),
        "memory_dir": Path(memory_dir),
        "index_dir": Path(index_dir),
        "report": Path(report_path),
        "manifest": Path(manifest_path),
        "events": Path(runtime_log_path),
        "llm_failures": Path(llm_failures_path),
        "status": Path(status_path),
        "context": Path(context_path),
        "classification_issues": Path(classification_issues_path),
        "validation": Path(validation_path),
        "resume_state": Path(resume_state_path),
    }
    pipeline_root = _pipeline_repo_root(paths["input_dir"])

    # Best-effort cleanup of stale temp files from prior crashed runs. The new short
    # temp prefix avoids the long-filename OSError; this sweep catches leftovers
    # from the previous (long-prefix) implementation.
    for sweep_dir in (paths["translated_dir"], paths["memory_dir"], paths["index_dir"]):
        try:
            cleanup_stale_temp_files(sweep_dir)
        except OSError:
            continue

    if reset_resume and paths["resume_state"].exists():
        paths["resume_state"].unlink(missing_ok=True)

    resume_state = load_resume_state(paths["resume_state"]) if resume else load_resume_state(paths["resume_state"])
    completed_sources: set[str] = set(resume_state.completed) if resume else set()
    failed_sources: set[str] = set(resume_state.failed)

    events: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    write_json(paths["status"], {"schema_version": 2, "status": "running", "generated_at": now_taipei_iso()})
    try:
        manifest = build_input_manifest(
            paths["input_dir"],
            category=category,
            limit_files=limit_files,
            limit_segments=limit_segments,
            limit_segments_per_file=limit_segments_per_file,
        )
        write_json(paths["manifest"], manifest)
        context_pack = build_wiki_context_pack()
        write_json(paths["context"], context_pack)
        events.append(
            {
                "event": "run_started",
                "generated_at": now_taipei_iso(),
                "dry_run": dry_run,
                "resume": resume,
                "resumed_completed_count": len(completed_sources) if resume else 0,
                "resume_state_path": _repo_relative_path(paths["resume_state"], pipeline_root),
            }
        )

        translation_client = None if dry_run else create_client_from_env()
        memory_client = None if dry_run else create_memory_client_from_env()
        outputs: list[dict[str, Any]] = []
        index_artifacts: dict[str, Any] | None = None
        selected_files = list(manifest["files"])
        total_steps = manifest["summary"]["selected_count"] + len(selected_files)
        enabled_progress = bool(show_progress and sys.stderr.isatty() and total_steps > 0)
        with tqdm(total=total_steps, desc="translation memory", unit="step", disable=not enabled_progress) as progress:
            for file_item in selected_files:
                stem = file_item["source_stem"]
                bilingual_path = _artifact_path(paths["translated_dir"], file_item, f"{stem}.bilingual.json")
                memory_path = _artifact_path(paths["memory_dir"], file_item, f"{stem}.memory.json")
                source_path = file_item["source_path"]

                # Resume: when both artifacts already exist on disk and the source
                # is in the resume state, skip the LLM calls entirely.
                if (
                    resume
                    and source_path in completed_sources
                    and bilingual_path.exists()
                    and memory_path.exists()
                ):
                    try:
                        bilingual = read_json(bilingual_path)
                        memory_payload = read_json(memory_path)
                    except (OSError, ValueError, json.JSONDecodeError) as exc:
                        # Corrupt artifact on disk — fall through to full re-run.
                        events.append(
                            {
                                "event": "resume_skip_failed",
                                "generated_at": now_taipei_iso(),
                                "source_path": source_path,
                                "error_type": type(exc).__name__,
                                "error": str(exc),
                            }
                        )
                        bilingual = None
                        memory_payload = None
                    if bilingual is not None and memory_payload is not None:
                        for _ in file_item.get("selected_segments", []):
                            progress.update(1)
                        progress.update(1)
                        status_counts = _status_counts(bilingual.get("segments", []))
                        memory_status = "ok" if not dry_run else "dry_run"
                        stream_memory = build_stream_memory_artifact(
                            bilingual,
                            dry_run=dry_run,
                            memory_payload=memory_payload,
                        )
                        index_artifacts = publish_stream_memory_with_v2_indexes(
                            stream_memory,
                            memory_path=memory_path,
                            memory_dir=paths["memory_dir"],
                            index_dir=paths["index_dir"],
                            repo_root=pipeline_root,
                        )
                        output = {
                            "source_path": source_path,
                            "bilingual_path": str(bilingual_path),
                            "memory_path": str(memory_path),
                            "translation_status_counts": status_counts,
                            "memory_status": memory_status,
                            "stage_errors": [],
                            "resumed": True,
                            "counts": stream_memory["counts"],
                        }
                        outputs.append(output)
                        events.append({"event": "file_completed", "generated_at": now_taipei_iso(), "resumed": True, **output})
                        continue

                events.append({"event": "file_started", "generated_at": now_taipei_iso(), "source_path": source_path})
                reusable_bilingual = _read_reusable_bilingual(
                    bilingual_path,
                    file_item=file_item,
                    context_pack=context_pack,
                    client=translation_client,
                    dry_run=dry_run,
                )
                if reusable_bilingual is not None:
                    bilingual = reusable_bilingual
                    for _ in file_item.get("selected_segments", []):
                        progress.update(1)
                else:
                    bilingual = build_bilingual_artifact(
                        file_item,
                        context_pack,
                        client=translation_client,
                        dry_run=dry_run,
                        progress_callback=lambda _event: progress.update(1),
                    )
                _drain_client_failures(failures, translation_client, stage="translation", file_item=file_item)
                bilingual["bilingual_path"] = _repo_relative_path(bilingual_path, pipeline_root)
                status_counts = _status_counts(bilingual["segments"])
                stage_errors: list[str] = []
                memory_status = "dry_run" if dry_run else "skipped"
                memory_payload = _empty_memory_payload(bilingual)
                if not dry_run and status_counts.get("ok", 0) > 0:
                    try:
                        memory_payload = organize_stream_memory(
                            memory_client,
                            bilingual,
                            context_pack,
                            memory_artifact_path=_repo_relative_path(memory_path, pipeline_root),
                            work_dir=paths["memory_dir"] / "work",
                        )
                        memory_status = "ok"
                        _drain_client_failures(failures, memory_client, stage="memory_organizer", file_item=file_item)
                    except Exception as exc:  # noqa: BLE001 - persist a safe, per-source failure record.
                        memory_status = "failed"
                        stage_errors.append(f"memory_organizer_failed: {type(exc).__name__}: {exc}")
                        _collect_failure(failures, exc, stage="memory_organizer", file_item=file_item)
                        _drain_client_failures(failures, memory_client, stage="memory_organizer", file_item=file_item)
                elif not dry_run:
                    stage_errors.append("memory_organizer_skipped: no successful translations")

                write_json(bilingual_path, bilingual)
                stream_memory: dict[str, Any] | None = None
                if not stage_errors:
                    stream_memory = build_stream_memory_artifact(
                        bilingual,
                        dry_run=dry_run,
                        memory_payload=memory_payload,
                    )
                    index_artifacts = publish_stream_memory_with_v2_indexes(
                        stream_memory,
                        memory_path=memory_path,
                        memory_dir=paths["memory_dir"],
                        index_dir=paths["index_dir"],
                        repo_root=pipeline_root,
                    )
                progress.update(1)
                file_succeeded = not stage_errors
                if file_succeeded:
                    completed_sources.add(source_path)
                    failed_sources.discard(source_path)
                else:
                    failed_sources.add(source_path)
                try:
                    update_resume_state(
                        paths["resume_state"],
                        completed={source_path} if file_succeeded else set(),
                        failed={source_path} if not file_succeeded else set(),
                    )
                except OSError:
                    # Best-effort persistence — never abort the run for resume bookkeeping.
                    pass
                output = {
                    "source_path": file_item["source_path"],
                    "bilingual_path": str(bilingual_path),
                    "memory_path": str(memory_path),
                    "translation_status_counts": status_counts,
                    "memory_status": memory_status,
                    "stage_errors": stage_errors,
                    "counts": stream_memory["counts"] if stream_memory is not None else memory_payload_counts(memory_payload),
                }
                outputs.append(output)
                events.append({"event": "file_completed", "generated_at": now_taipei_iso(), **output})

        if index_artifacts is None:
            index_artifacts = _refresh_index_for_run(
                outputs,
                memory_dir=paths["memory_dir"],
                index_dir=paths["index_dir"],
                repo_root=pipeline_root,
                limit_files=limit_files,
            )
        classification_issues = _classification_issues(index_artifacts["source_index"])
        write_json(paths["classification_issues"], classification_issues)
        counts = _report_counts(manifest, outputs, index_artifacts)
        completed = not failures and not any(output["stage_errors"] for output in outputs) and not dry_run
        report = {
            "schema_version": 2,
            "artifact_type": "translation_memory_pipeline_report",
            "generated_at": now_taipei_iso(),
            "status": "completed" if completed else ("dry_run" if dry_run else "failed"),
            "dry_run": dry_run,
            "counts": counts,
            "artifacts": {
                "memory_index": _repo_relative_path(paths["index_dir"] / "memory_index.json", pipeline_root),
                "source_index": _repo_relative_path(paths["index_dir"] / "source_index.json", pipeline_root),
                "index_manifest": _repo_relative_path(paths["index_dir"] / "index_manifest.json", pipeline_root),
            },
            "outputs": outputs,
        }
        write_json(paths["events"], events)
        write_json(paths["llm_failures"], failures)
        write_json(paths["report"], report)
        validation = validate_translation_memory_outputs(
            report_path=paths["report"],
            translated_dir=paths["translated_dir"],
            memory_dir=paths["memory_dir"],
            index_dir=paths["index_dir"],
        )
        write_json(paths["validation"], validation)
        write_json(
            paths["status"],
            {"schema_version": 2, "status": report["status"], "generated_at": now_taipei_iso(), "issue_count": validation["issue_count"]},
        )
        events.append({"event": "run_completed", "generated_at": now_taipei_iso(), "status": report["status"]})
        write_json(paths["events"], events)
        return report
    except Exception as exc:
        events.append({"event": "run_failed", "generated_at": now_taipei_iso(), "error_type": type(exc).__name__, "error": str(exc)})
        write_json(paths["events"], events)
        write_json(paths["llm_failures"], failures)
        write_json(paths["status"], {"schema_version": 2, "status": "failed", "generated_at": now_taipei_iso()})
        raise


def run_translation_memory_pipeline(
    *,
    resume: bool = False,
    reset_resume: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    return run_translation_memory_sample(resume=resume, reset_resume=reset_resume, **kwargs)


def probe_translation_memory() -> dict[str, Any]:
    try:
        client = create_memory_client_from_env()
        payload = organize_stream_memory(
            client,
            {
                "source_path": "probe.json",
                "input_fingerprint": "sha256:probe",
                "segments": [
                    {
                        "segment_index": 0,
                        "timestamp": {"start": 0, "end": 1},
                        "ja_text": "るしあはネクロマンサーです。",
                        "zh_tw_text": "露西亞是死靈法師。",
                        "translation_status": "ok",
                    }
                ],
            },
            memory_artifact_path="data/memory/probe.memory.json",
            work_dir="data/memory/work",
        )
    except requests.exceptions.HTTPError as exc:
        return {"ok": False, "stage": "organize_stream_memory", "error_type": type(exc).__name__, "status_code": exc.response.status_code if exc.response else None}
    except TranslationMemoryResponseError as exc:
        return {"ok": False, "stage": "organize_stream_memory", "error_type": type(exc).__name__, "diagnostics": exc.diagnostics}
    except Exception as exc:  # noqa: BLE001 - expose safe provider/schema diagnostics.
        return {"ok": False, "stage": "organize_stream_memory", "error_type": type(exc).__name__, "error": str(exc)}
    return {"ok": True, "item_count": len(payload["items"]), "selected_segment_count": payload["selected_segment_count"]}


def _read_reusable_bilingual(
    path: Path,
    *,
    file_item: dict[str, Any],
    context_pack: dict[str, Any],
    client: Any,
    dry_run: bool,
) -> dict[str, Any] | None:
    if dry_run or client is None or not path.exists():
        return None
    try:
        artifact = read_json(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(artifact, dict):
        return None
    if artifact.get("artifact_type") != "bilingual_transcript":
        return None
    if artifact.get("input_fingerprint") != file_item.get("input_fingerprint"):
        return None
    if artifact.get("prompt_version") != PROMPT_VERSION_TRANSLATION:
        return None
    if artifact.get("context_pack_version") != context_pack.get("context_pack_version", CONTEXT_PACK_VERSION):
        return None
    if artifact.get("model") != getattr(client, "model", None):
        return None
    if artifact.get("reasoning_mode") != getattr(client, "thinking", None):
        return None
    if artifact.get("temperature") != getattr(client, "temperature", None):
        return None

    expected_indexes = [
        segment.get("segment_index")
        for segment in file_item.get("selected_segments", [])
        if isinstance(segment, dict)
    ]
    segments = artifact.get("segments")
    if not isinstance(segments, list):
        return None
    if [segment.get("segment_index") for segment in segments if isinstance(segment, dict)] != expected_indexes:
        return None
    if len(segments) != len(expected_indexes):
        return None
    for segment in segments:
        if not isinstance(segment, dict) or segment.get("translation_status") not in {"ok", "needs_review"}:
            return None
        if not str(segment.get("zh_tw_text") or "").strip():
            return None
    return artifact


def _artifact_path(base_dir: Path, file_item: dict[str, Any], filename: str) -> Path:
    relative_dir = Path(str(file_item.get("source_relative_dir") or ""))
    parts = relative_dir.parts
    if parts and base_dir.name == parts[0]:
        parts = parts[1:]
    return base_dir.joinpath(*parts, filename)


def _repo_relative_path(path: Path, repo_root: Path | None = None) -> str:
    try:
        return path.resolve().relative_to((repo_root or Path.cwd()).resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _pipeline_repo_root(input_dir: Path) -> Path:
    resolved = input_dir.resolve()
    if resolved.name == "cleaned" and resolved.parent.name == "data":
        return resolved.parent.parent
    if resolved.name == "data_cleaned":
        return resolved.parent
    return resolved.parent


def _empty_memory_payload(bilingual: dict[str, Any]) -> dict[str, Any]:
    eligible = sum(1 for segment in bilingual.get("segments", []) if segment.get("translation_status") == "ok")
    return {"stream_summary_zh_tw": "", "items": [], "eligible_segment_count": eligible, "selected_segment_count": 0, "unprocessed_segment_count": eligible}


def memory_payload_counts(memory_payload: dict[str, Any]) -> dict[str, int]:
    return {
        "eligible_segment_count": int(memory_payload.get("eligible_segment_count") or 0),
        "selected_segment_count": int(memory_payload.get("selected_segment_count") or 0),
        "unprocessed_segment_count": int(memory_payload.get("unprocessed_segment_count") or 0),
        "item_count": 0,
        "l0_count": 0,
        "l1_count": 0,
        "l2_count": 0,
        "l3_count": 0,
        "confirmed_memory_count": 0,
    }


def _status_counts(segments: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for segment in segments:
        status = str(segment.get("translation_status") or "missing")
        counts[status] = counts.get(status, 0) + 1
    return dict(sorted(counts.items()))


def _collect_failure(failures: list[dict[str, Any]], exc: Exception, *, stage: str, file_item: dict[str, Any]) -> None:
    if isinstance(exc, TranslationMemoryResponseError):
        failures.append({"stage": stage, "source_path": file_item.get("source_path"), **exc.diagnostics})
    elif isinstance(exc, RollingWindowMemoryError):
        failures.append(
            {
                "stage": stage,
                "source_path": file_item.get("source_path"),
                "error_type": type(exc).__name__,
                "work_report": exc.work_report,
            }
        )


def _drain_client_failures(failures: list[dict[str, Any]], client: Any, *, stage: str, file_item: dict[str, Any]) -> None:
    if client is None or not hasattr(client, "drain_response_failures"):
        return
    for diagnostic in client.drain_response_failures():
        failures.append({"stage": stage, "source_path": file_item.get("source_path"), **diagnostic})


def _classification_issues(source_index: dict[str, Any]) -> dict[str, Any]:
    items = [
        item for item in source_index.get("items", [])
        if item.get("classification_status") in {"ambiguous", "invalid", "need_review", "outlier"}
    ]
    return {"schema_version": 2, "artifact_type": "memory_index_classification_issues", "generated_at": now_taipei_iso(), "item_count": len(items), "items": items}


def _report_counts(manifest: dict[str, Any], outputs: list[dict[str, Any]], index_artifacts: dict[str, Any]) -> dict[str, int]:
    level_counts = index_artifacts["index_manifest"]["outputs"]["level_counts"]
    source_count = int(index_artifacts["source_index"]["item_count"])
    retrieval_count = int(index_artifacts["memory_index"]["item_count"])
    return {
        "input_file_count": int(manifest["summary"]["file_count"]),
        "processed_file_count": len(outputs),
        "failed_file_count": int(manifest["summary"]["file_count"]) - len(outputs),
        "eligible_segment_count": sum(int(output["counts"]["eligible_segment_count"]) for output in outputs),
        "selected_segment_count": sum(int(output["counts"]["selected_segment_count"]) for output in outputs),
        "translated_ok_segment_count": sum(int(output["translation_status_counts"].get("ok", 0)) for output in outputs),
        "memory_source_item_count": source_count,
        "l0_count": int(level_counts["L0"]),
        "l1_count": int(level_counts["L1"]),
        "l2_count": int(level_counts["L2"]),
        "l3_count": int(level_counts["L3"]),
        "confirmed_memory_count": int(level_counts["L3"]),
        "retrieval_memory_count": retrieval_count,
        "classification_issue_count": len(_classification_issues(index_artifacts["source_index"])["items"]),
        "unexplained_loss_count": int(index_artifacts["index_manifest"]["reconciliation"]["unexplained_loss_count"]),
    }


def _refresh_index_for_run(
    outputs: list[dict[str, Any]],
    *,
    memory_dir: Path,
    index_dir: Path,
    repo_root: Path,
    limit_files: int | None,
) -> dict[str, Any]:
    if limit_files is None:
        return refresh_memory_index_v2(memory_dir=memory_dir, index_dir=index_dir, repo_root=repo_root)
    memory_paths = [Path(str(output["memory_path"])) for output in outputs]
    artifacts = build_memory_index_v2(
        [read_json(path) for path in memory_paths],
        memory_artifact_paths=memory_paths,
        repo_root=repo_root,
    )
    artifacts["written_paths"] = write_memory_index_v2_artifacts(artifacts, index_dir=index_dir)
    return artifacts


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-progress", action="store_true")
    parser.add_argument(
        "--limit-files",
        type=_non_negative_int,
        default=None,
        help="Only process the first N sorted files from data/cleaned; outputs still use fixed paths.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip sources whose bilingual + memory artifacts already exist and are recorded in the resume state file.",
    )
    parser.add_argument(
        "--reset-resume",
        action="store_true",
        help="Discard the previous resume state before starting the run.",
    )


def build_run_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Rushia translation/memory pipeline.")
    _add_run_arguments(parser)
    return parser


def build_validate_arg_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(description="Validate fixed Rushia memory artifacts.")


def build_probe_arg_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(description="Probe OpenCode and the v2 memory response schema.")


# Legacy CLI flags the package no longer accepts. We intercept them with a
# friendly hint instead of letting argparse emit its default
# "unrecognized arguments" message, which previously confused callers
# (e.g. running `python -m rushia_memory run --input-dir data/cleaned`).
_LEGACY_RUN_FLAGS = {
    "--input-dir": "data/cleaned is the fixed input directory — drop the flag.",
    "--run-id": "log paths are now fixed under logs/translation_memory/.",
    "--category": "category is auto-discovered by walking data/cleaned/.",
    "--report-path": "report path is fixed; use the validator instead.",
    "--manifest-path": "manifest path is fixed at logs/translation_memory/input_manifest.json.",
}

# Flags whose value is a path-like token we should NOT auto-skip. We only want
# to consume the next argv token for flags that take a value.
_LEGACY_FLAGS_TAKING_VALUE = {"--input-dir", "--run-id", "--category", "--report-path", "--manifest-path"}


def _strip_legacy_flags(argv: list[str]) -> tuple[list[str], list[str]]:
    cleaned: list[str] = []
    hits: list[str] = []
    skip_next = False
    for token in argv:
        if skip_next:
            skip_next = False
            continue
        if token in _LEGACY_RUN_FLAGS:
            hits.append(f"  {token}: {_LEGACY_RUN_FLAGS[token]}")
            # Consume the value if the flag takes one and the user didn't use
            # the inline `--flag=value` form.
            if token in _LEGACY_FLAGS_TAKING_VALUE:
                skip_next = True
            continue
        cleaned.append(token)
    return cleaned, hits


def _execute_run(args: argparse.Namespace) -> int:
    report = run_translation_memory_pipeline(
        dry_run=bool(args.dry_run),
        limit_files=args.limit_files,
        show_progress=not bool(args.no_progress),
        resume=bool(args.resume),
        reset_resume=bool(args.reset_resume),
    )
    counts = report["counts"]
    print(f"完成：files={counts['processed_file_count']}/{counts['input_file_count']} source_items={counts['memory_source_item_count']} L0={counts['l0_count']} L1={counts['l1_count']} L2={counts['l2_count']} L3={counts['l3_count']} confirmed={counts['confirmed_memory_count']} retrieval={counts['retrieval_memory_count']} issues={counts['classification_issue_count']}")
    return 0 if report["status"] in {"completed", "dry_run"} else 1


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a non-negative integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return parsed


def _execute_validate() -> int:
    result = validate_translation_memory_outputs(report_path=DEFAULT_REPORT_PATH)
    print(json.dumps({"ok": result["ok"], "issue_count": result["issue_count"]}, ensure_ascii=False))
    return 0 if result["ok"] else 1


def _execute_probe() -> int:
    result = probe_translation_memory()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


def run_main(argv: list[str] | None = None) -> int:
    args = build_run_arg_parser().parse_args(argv)
    return _execute_run(args)


def validate_main(argv: list[str] | None = None) -> int:
    build_validate_arg_parser().parse_args(argv)
    return _execute_validate()


def probe_main(argv: list[str] | None = None) -> int:
    build_probe_arg_parser().parse_args(argv)
    return _execute_probe()


def build_root_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Rushia memory workflow CLI.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run", help="Run the fixed-path translation/memory pipeline.")
    _add_run_arguments(run)
    subparsers.add_parser("validate", help="Validate fixed artifacts.")
    subparsers.add_parser("probe", help="Probe provider auth and the v2 memory response schema.")
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    cleaned_argv, legacy_hits = _strip_legacy_flags(raw_argv)
    if legacy_hits:
        sys.stderr.write(
            "rushia_memory: removed legacy flags are no longer supported:\n"
            + "\n".join(legacy_hits)
            + "\n"
        )
    args = build_root_arg_parser().parse_args(cleaned_argv)
    if args.command == "run":
        return _execute_run(args)
    if args.command == "validate":
        return _execute_validate()
    return _execute_probe()


if __name__ == "__main__":
    raise SystemExit(main())
