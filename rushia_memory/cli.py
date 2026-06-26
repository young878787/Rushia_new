from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from .indexing import INDEX_FILENAMES, refresh_global_index_artifacts
from .io import write_json
from .manifest import build_input_manifest
from .memory_tagger import (
    build_stream_memory_artifact,
    build_stream_summary_artifact,
    summarize_stream,
    tag_stream_memory,
)
from .review import write_review_highlights
from .translation import build_bilingual_artifact, create_client_from_env
from .wiki_context import build_wiki_context_pack


def run_translation_memory_sample(
    *,
    input_dir: str | Path = "data_cleaned/雜談",
    translated_dir: str | Path = "data_translated/雜談",
    memory_dir: str | Path = "data_memory/雜談",
    index_dir: str | Path = "data_memory/index",
    report_path: str | Path = "reports/translation_memory_sample_report.json",
    manifest_path: str | Path = "reports/translation_memory_plan/input_manifest.json",
    limit_files: int | None = None,
    limit_segments: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    manifest = build_input_manifest(input_dir, limit_files=limit_files, limit_segments=limit_segments)
    context_pack = build_wiki_context_pack()
    write_json(manifest_path, manifest)
    write_json(Path(index_dir) / "wiki_context_pack.json", context_pack)

    client = None if dry_run else create_client_from_env()
    outputs: list[dict[str, Any]] = []

    for file_item in manifest["files"]:
        if file_item["selected_count"] <= 0:
            continue

        stem = file_item["source_stem"]
        bilingual_path = Path(translated_dir) / f"{stem}.bilingual.json"
        summary_path = Path(memory_dir) / f"{stem}.stream_summary.json"
        memory_path = Path(memory_dir) / f"{stem}.memory.json"

        bilingual = build_bilingual_artifact(file_item, context_pack, client=client, dry_run=dry_run)
        summary_payload = None
        memory_payload = None
        stage_errors: list[str] = []
        ok_translation_count = sum(
            1 for segment in bilingual["segments"] if segment.get("translation_status") == "ok"
        )
        if not dry_run and ok_translation_count > 0:
            try:
                summary_payload = summarize_stream(client, bilingual, context_pack)
            except Exception as exc:  # noqa: BLE001 - report provider/schema failure without hiding it.
                stage_errors.append(f"stream_summary_failed: {type(exc).__name__}: {exc}")
        elif not dry_run:
            stage_errors.append("stream_summary_skipped: no successful translations")

        stream_summary = build_stream_summary_artifact(
            bilingual,
            output_path=str(bilingual_path),
            dry_run=dry_run,
            summary_payload=summary_payload,
        )
        if not dry_run and ok_translation_count > 0 and summary_payload is not None:
            try:
                memory_payload = tag_stream_memory(client, bilingual, stream_summary, context_pack)
            except Exception as exc:  # noqa: BLE001 - report provider/schema failure without hiding it.
                stage_errors.append(f"memory_tagger_failed: {type(exc).__name__}: {exc}")
        elif not dry_run:
            stage_errors.append("memory_tagger_skipped: missing successful summary")

        stream_memory = build_stream_memory_artifact(
            {**bilingual, "bilingual_path": str(bilingual_path)},
            str(summary_path),
            dry_run=dry_run,
            memory_payload=memory_payload,
        )
        stream_memory["bilingual_path"] = str(bilingual_path)
        if stage_errors:
            bilingual["stage_errors"] = stage_errors
            stream_summary["stage_errors"] = stage_errors
            stream_memory["stage_errors"] = stage_errors
            stream_summary["needs_review"] = True
            stream_memory["needs_review"] = True

        write_json(bilingual_path, bilingual)
        write_json(summary_path, stream_summary)
        write_json(memory_path, stream_memory)
        outputs.append(
            {
                "source_path": file_item["source_path"],
                "bilingual_path": str(bilingual_path),
                "stream_summary_path": str(summary_path),
                "memory_path": str(memory_path),
                "selected_count": file_item["selected_count"],
                "translation_status_counts": _status_counts(bilingual["segments"]),
                "stage_errors": stage_errors,
            }
        )

    index_artifacts = refresh_global_index_artifacts(memory_dir=memory_dir, index_dir=index_dir)
    review_highlights = write_review_highlights(
        index_artifacts["conflict_queue"],
        index_artifacts["human_review_log"],
    )
    report = {
        "schema_version": 1,
        "artifact_type": "translation_memory_sample_report",
        "overall_status": _overall_status(outputs, dry_run=dry_run),
        "dry_run": dry_run,
        "input_dir": str(input_dir),
        "manifest_path": str(manifest_path),
        "context_pack_path": str(Path(index_dir) / "wiki_context_pack.json"),
        "index_artifact_paths": {
            key: str(Path(index_dir) / filename)
            for key, filename in sorted(INDEX_FILENAMES.items())
        },
        "summary": manifest["summary"],
        "index_summary": {
            "entity_count": len(index_artifacts["entity_index"]["entities"]),
            "event_count": len(index_artifacts["event_index"]["event_index"]),
            "memory_count": len(index_artifacts["memory_index"]["memory_index"]),
            "kg_triple_count": len(index_artifacts["kg_triples_preview"]["items"]),
            "conflict_count": len(index_artifacts["conflict_queue"]["items"]),
            "review_count": len(index_artifacts["review_queue"]["items"]),
            "review_highlight_count": len(review_highlights["items"]),
        },
        "outputs": outputs,
    }
    write_json(report_path, report)
    return report


def _status_counts(segments: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for segment in segments:
        status = str(segment.get("translation_status") or "missing")
        counts[status] = counts.get(status, 0) + 1
    return dict(sorted(counts.items()))


def _overall_status(outputs: list[dict[str, Any]], *, dry_run: bool) -> str:
    if dry_run:
        return "ready"
    for output in outputs:
        if output.get("stage_errors"):
            return "partial"
        status_counts = output.get("translation_status_counts") or {}
        if status_counts.get("failed") or status_counts.get("needs_review"):
            return "partial"
    return "ready"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Rushia translation/memory sample workflow.")
    parser.add_argument("--input-dir", default="data_cleaned/雜談")
    parser.add_argument("--translated-dir", default="data_translated/雜談")
    parser.add_argument("--memory-dir", default="data_memory/雜談")
    parser.add_argument("--index-dir", default="data_memory/index")
    parser.add_argument("--report-path", default="reports/translation_memory_sample_report.json")
    parser.add_argument("--manifest-path", default="reports/translation_memory_plan/input_manifest.json")
    parser.add_argument("--limit-files", type=int, default=None)
    parser.add_argument("--limit-segments", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true", help="Do not call OpenCode; write skipped artifacts.")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_arg_parser().parse_args(argv)
    report = run_translation_memory_sample(**vars(args))
    print(
        "完成 translation memory sample："
        f"status={report['overall_status']} "
        f"files={report['summary']['file_count']} "
        f"selected={report['summary']['selected_count']} "
        f"dry_run={report['dry_run']}"
    )


if __name__ == "__main__":
    main()
