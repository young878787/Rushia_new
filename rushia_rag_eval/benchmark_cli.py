"""Read-only LightRAG benchmark CLI for frozen JSON datasets.

The CLI owns only run artifacts under ``reports/rag_eval`` (or an explicit
safe output directory).  It never calls question generation, translation,
memory indexing, or LightRAG document mutation endpoints.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .crosswalk import build_crosswalk, evidence_records_from_cases, write_crosswalk_artifacts
from .lightrag_client import (
    LightRAGClient,
    LightRAGClientError,
    collect_preflight,
    error_to_dict,
    write_preflight_artifacts,
)
from .path_config import (
    DEFAULT_DATASET_ROOT,
    DEFAULT_REPORT_ROOT,
    PathSafetyError,
    assert_safe_write_root,
    resolve_dataset_root,
    resolve_run_root,
)
from .progress import TerminalProgressBar
from .runner import RunnerConfig, modes_for_case, run_cases, write_run_artifacts


class BenchmarkCLIError(RuntimeError):
    """A user-facing frozen dataset or artifact contract failure."""


@dataclass(frozen=True)
class CommandResult:
    code: int
    payload: dict[str, Any]


def _emit(payload: Mapping[str, Any]) -> None:
    """stdout is intentionally one machine-readable JSON object per command."""

    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BenchmarkCLIError(f"missing required artifact: {path}") from exc
    except json.JSONDecodeError as exc:
        raise BenchmarkCLIError(f"invalid JSON artifact {path}: {exc}") from exc


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError as exc:
        raise BenchmarkCLIError(f"missing frozen JSONL: {path}") from exc
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise BenchmarkCLIError(f"invalid JSONL {path}:{line_number}: {exc}") from exc
        if not isinstance(value, Mapping):
            raise BenchmarkCLIError(f"JSONL record {path}:{line_number} must be an object")
        records.append(dict(value))
    return records


def _dataset_dir(args: argparse.Namespace) -> Path:
    if getattr(args, "dataset_dir", None):
        candidate = Path(args.dataset_dir).expanduser().resolve()
        if not candidate.is_dir():
            raise BenchmarkCLIError(f"dataset_dir is not a directory: {candidate}")
        return candidate
    if not args.dataset_id:
        raise BenchmarkCLIError("--dataset-id is required unless --dataset-dir is provided")
    candidate = resolve_dataset_root(args.dataset_id, dataset_root=args.dataset_root)
    if not candidate.is_dir():
        raise BenchmarkCLIError(f"frozen dataset directory does not exist: {candidate}")
    return candidate


def _output_dir(args: argparse.Namespace) -> Path:
    if getattr(args, "output_dir", None):
        return assert_safe_write_root(args.output_dir)
    if not args.dataset_id:
        raise BenchmarkCLIError("--dataset-id and --run-id are required when --output-dir is omitted")
    return resolve_run_root(args.dataset_id, args.run_id, report_root=args.report_root)


def _question_from_value(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("question", "question_text", "text"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return None


def _case_from_question_record(record: Mapping[str, Any], *, pair: Mapping[str, Any] | None, track: str) -> dict[str, Any]:
    pair_record = pair or {}
    pair_id = record.get("question_pair_id") or pair_record.get("question_pair_id")
    if not isinstance(pair_id, str) or not pair_id:
        raise BenchmarkCLIError("frozen question record is missing question_pair_id")
    question = _question_from_value(record)
    if question is None:
        question = _question_from_value(record.get("question"))
    if question is None:
        raise BenchmarkCLIError(f"frozen question {pair_id}:{track} is missing question text")
    return {
        "case_id": str(record.get("case_id") or f"{pair_id}:{track}"),
        "question_pair_id": pair_id,
        "track": str(record.get("track") or record.get("language_track") or track),
        "suite": record.get("suite", pair_record.get("suite")),
        "question": question,
        "pair_spec": record.get("pair_spec", pair_record.get("pair_spec")),
        "evidence": record.get("evidence", pair_record.get("evidence", [])),
        "modes": record.get("modes", pair_record.get("modes")),
    }


def _cases_from_pairs(pairs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for pair in pairs:
        pair_id = pair.get("question_pair_id")
        if not isinstance(pair_id, str) or not pair_id:
            raise BenchmarkCLIError("question_pairs.approved.jsonl record is missing question_pair_id")
        questions = pair.get("questions")
        if not isinstance(questions, Mapping):
            raise BenchmarkCLIError(f"pair {pair_id} has no questions object and no track JSONL exists")
        for track in ("source_original", "translated_zh_tw"):
            question = _question_from_value(questions.get(track))
            if question is None:
                raise BenchmarkCLIError(f"pair {pair_id} is missing {track} question text")
            cases.append(
                {
                    "case_id": f"{pair_id}:{track}",
                    "question_pair_id": pair_id,
                    "track": track,
                    "suite": pair.get("suite"),
                    "question": question,
                    "pair_spec": pair.get("pair_spec"),
                    "evidence": pair.get("evidence", []),
                    "modes": pair.get("modes"),
                }
            )
    return cases


def load_frozen_cases(
    dataset_dir: str | Path,
    *,
    cases_file: str | Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Load frozen cases from the standard pair/track files or one JSONL file."""

    root = Path(dataset_dir)
    if cases_file:
        path = Path(cases_file)
        if not path.is_absolute():
            path = root / path
        return _read_jsonl(path), _read_json(root / "benchmark_manifest.json") if (root / "benchmark_manifest.json").exists() else None
    direct_cases = root / "cases.jsonl"
    if direct_cases.exists():
        return _read_jsonl(direct_cases), _read_json(root / "benchmark_manifest.json") if (root / "benchmark_manifest.json").exists() else None

    pairs_path = root / "question_pairs.approved.jsonl"
    pairs = _read_jsonl(pairs_path)
    pair_by_id = {
        str(pair["question_pair_id"]): pair
        for pair in pairs
        if isinstance(pair.get("question_pair_id"), str) and pair.get("question_pair_id")
    }
    track_paths = {
        "source_original": root / "questions.source_original.approved.jsonl",
        "translated_zh_tw": root / "questions.translated_zh_tw.approved.jsonl",
    }
    available_tracks = {track: path for track, path in track_paths.items() if path.exists()}
    if not available_tracks:
        cases = _cases_from_pairs(pairs)
    else:
        cases = []
        for track, path in available_tracks.items():
            for record in _read_jsonl(path):
                pair_id = record.get("question_pair_id")
                pair = pair_by_id.get(str(pair_id)) if pair_id is not None else None
                cases.append(_case_from_question_record(record, pair=pair, track=track))
    if not cases:
        raise BenchmarkCLIError("frozen dataset contains no benchmark cases")
    manifest_path = root / "benchmark_manifest.json"
    manifest = _read_json(manifest_path) if manifest_path.exists() else None
    return cases, manifest if isinstance(manifest, Mapping) else None


def _client(args: argparse.Namespace) -> LightRAGClient:
    return LightRAGClient(args.base_url, api_key=args.api_key, timeout=args.timeout)


def _preflight_result(args: argparse.Namespace, client: LightRAGClient, output_dir: Path) -> CommandResult:
    snapshot = collect_preflight(client, page_size=args.page_size, max_pages=args.max_pages)
    paths = write_preflight_artifacts(snapshot, output_dir)
    payload = {
        "command": "preflight",
        "ready": snapshot.ready,
        "blockers": list(snapshot.blockers),
        "artifacts": paths,
        "openapi_sha256": snapshot.openapi_sha256,
        "document_inventory_semantic_sha256": snapshot.document_inventory_semantic_sha256,
    }
    return CommandResult(0 if snapshot.ready else 2, payload)


def command_preflight(args: argparse.Namespace) -> CommandResult:
    return _preflight_result(args, _client(args), _output_dir(args))


def _runner_config(args: argparse.Namespace) -> RunnerConfig:
    return RunnerConfig(
        query_parameters={
            "response_type": args.response_type,
            "top_k": args.top_k,
            "chunk_top_k": args.chunk_top_k,
            "max_total_tokens": args.max_total_tokens,
            "include_references": args.include_references,
            "include_chunk_content": args.include_chunk_content,
            "stream": args.stream,
        },
        concurrency=args.concurrency,
        retries=args.retries,
        retry_backoff_seconds=args.retry_backoff_seconds,
    )


def _write_runtime_readiness(
    output_dir: Path,
    *,
    client: LightRAGClient,
    cases: Sequence[Mapping[str, Any]],
    config: RunnerConfig,
) -> tuple[bool, dict[str, Any], str]:
    """Probe the retrieval endpoint once per actual benchmark mode.

    Static preflight proves that the server and its document inventory are
    reachable.  It cannot prove that the embedding provider needed by
    ``/query/data`` is configured.  This read-only probe prevents a known
    runtime dependency failure from being multiplied across the full batch.
    """

    probes: dict[str, Mapping[str, Any]] = {}
    for case in cases:
        for mode in modes_for_case(case, config):
            probes.setdefault(mode, case)

    records: list[dict[str, Any]] = []
    for mode in sorted(probes):
        case = probes[mode]
        request_payload = {**dict(config.query_parameters), "query": _question_from_value(case) or "", "mode": mode}
        try:
            response = client.query_data(request_payload)
            records.append(
                {
                    "mode": mode,
                    "case_id": case.get("case_id"),
                    "endpoint": "/query/data",
                    "status": "success",
                    "status_code": response.status_code,
                    "elapsed_ms": response.elapsed_ms,
                    "error": None,
                }
            )
        except Exception as exc:  # Keep a typed failure artifact; the full batch must not start.
            records.append(
                {
                    "mode": mode,
                    "case_id": case.get("case_id"),
                    "endpoint": "/query/data",
                    "status": "error",
                    "status_code": getattr(exc, "status_code", None),
                    "elapsed_ms": None,
                    "error": error_to_dict(exc, api_key=getattr(client, "api_key", None)),
                }
            )

    ready = bool(records) and all(record["status"] == "success" for record in records)
    payload = {
        "schema_version": 1,
        "ready": ready,
        "probe_count": len(records),
        "records": records,
    }
    path = output_dir / "runtime_readiness.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ready, payload, str(path)


def _write_run_progress(path: Path, snapshot: Mapping[str, Any]) -> None:
    """Atomically refresh the single global execution-progress snapshot."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(dict(snapshot), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary_path.replace(path)


class _RunProgressSink:
    """Persist progress and mirror it to one compact stderr progress bar."""

    def __init__(self, path: Path, *, enabled: bool) -> None:
        self.path = path
        self.enabled = enabled
        self._bar: TerminalProgressBar | None = None

    def __call__(self, snapshot: Mapping[str, Any]) -> None:
        _write_run_progress(self.path, snapshot)
        total = int(snapshot.get("total_case_mode_runs", 0))
        if self.enabled and self._bar is None and total > 0:
            self._bar = TerminalProgressBar(total=total, label="RAG evaluate")
        if self._bar is None:
            return

        completed = int(snapshot.get("completed_case_mode_runs", 0))
        summary = snapshot.get("summary") if isinstance(snapshot.get("summary"), Mapping) else {}
        elapsed = float(snapshot.get("elapsed_seconds", 0.0))
        phase = (
            f"{snapshot.get('state', 'running')} elapsed={elapsed:.0f}s "
            f"ok={summary.get('success_count', 0)} "
            f"partial={summary.get('partial_count', 0)} "
            f"failed={summary.get('failed_count', 0)}"
        )
        if snapshot.get("heartbeat"):
            phase += " heartbeat"
        self._bar.update(completed, phase=phase)
        if snapshot.get("state") == "completed":
            self._bar.close()


def command_run(args: argparse.Namespace) -> CommandResult:
    output_dir = _output_dir(args)
    dataset_dir = _dataset_dir(args)
    client = _client(args)
    preflight_result = _preflight_result(args, client, output_dir)
    if preflight_result.code != 0:
        return CommandResult(preflight_result.code, {**preflight_result.payload, "command": "run", "queried": False})

    cases, benchmark_manifest = load_frozen_cases(dataset_dir, cases_file=args.cases_file)
    runner_config = _runner_config(args)
    runtime_ready, runtime_readiness, runtime_readiness_path = _write_runtime_readiness(
        output_dir,
        client=client,
        cases=cases,
        config=runner_config,
    )
    if not runtime_ready:
        return CommandResult(
            2,
            {
                "command": "run",
                "queried": False,
                "preflight": preflight_result.payload,
                "runtime_readiness": runtime_readiness,
                "artifacts": {**preflight_result.payload["artifacts"], "runtime_readiness": runtime_readiness_path},
            },
        )
    crosswalk = build_crosswalk(
        evidence_records_from_cases(cases),
        document_inventory=client.openapi and _read_json(output_dir / "live_kb_inventory.json"),
        memory_root=args.memory_root,
    )
    crosswalk_paths = write_crosswalk_artifacts(crosswalk, output_dir)
    progress_path = output_dir / "run_progress.json"
    progress_sink = _RunProgressSink(progress_path, enabled=not args.no_progress)
    run = run_cases(
        client,
        cases,
        config=runner_config,
        crosswalk_records=crosswalk.records,
        progress_callback=progress_sink,
    )
    run_manifest = {
        "schema_version": 1,
        "dataset_id": args.dataset_id,
        "run_id": args.run_id,
        "dataset_dir": str(dataset_dir),
        "case_count": len(cases),
        "query_parameters": dict(runner_config.query_parameters),
        "concurrency": args.concurrency,
        "retries": args.retries,
        "preflight": {
            "openapi_sha256": preflight_result.payload["openapi_sha256"],
            "document_inventory_semantic_sha256": preflight_result.payload["document_inventory_semantic_sha256"],
        },
        "frozen_benchmark_manifest": benchmark_manifest,
        "crosswalk_report": crosswalk.report,
        "runtime_readiness": runtime_readiness,
    }
    run_paths = write_run_artifacts(run, output_dir, run_manifest=run_manifest)
    code = 0 if run.summary["complete"] else 1
    return CommandResult(
        code,
        {
            "command": "run",
            "complete": run.summary["complete"],
            "summary": run.summary,
            "artifacts": {
                **preflight_result.payload["artifacts"],
                "runtime_readiness": runtime_readiness_path,
                "run_progress": str(progress_path),
                **crosswalk_paths,
                **run_paths,
            },
            "crosswalk": crosswalk.report,
        },
    )


def _load_module_function(module_name: str, function_name: str) -> Any:
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise BenchmarkCLIError(f"{module_name} is not available for this benchmark stage") from exc
    function = getattr(module, function_name, None)
    if not callable(function):
        raise BenchmarkCLIError(f"{module_name}.{function_name} is not available")
    return function


def _write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(dict(row), ensure_ascii=False, sort_keys=True))
            handle.write("\n")


def _compact_summary(summary: Any) -> Any:
    if not isinstance(summary, Mapping):
        return summary
    return {key: value for key, value in summary.items() if key != "score_results"}


def command_score(args: argparse.Namespace) -> CommandResult:
    output_dir = _output_dir(args)
    raw_path = output_dir / "raw_qa.jsonl"
    score_path = output_dir / "score_results.jsonl"
    scoring = importlib.import_module("rushia_rag_eval.scoring")
    rescore_jsonl = getattr(scoring, "rescore_jsonl", None)
    if callable(rescore_jsonl):
        summary = rescore_jsonl(raw_path, score_path)
    else:
        score_records = getattr(scoring, "score_records", None) or getattr(scoring, "score_run", None)
        if not callable(score_records):
            raise BenchmarkCLIError("rushia_rag_eval.scoring has no rescore_jsonl or score_records entrypoint")
        summary = score_records(_read_jsonl(raw_path))
        if not isinstance(summary, Mapping):
            raise BenchmarkCLIError("scoring entrypoint did not return an object summary")
        score_results = summary.get("score_results")
        if not isinstance(score_results, list):
            raise BenchmarkCLIError("scoring summary is missing score_results")
        _write_jsonl(score_path, [row for row in score_results if isinstance(row, Mapping)])
    return CommandResult(
        0,
        {
            "command": "score",
            "artifacts": {"raw_qa": str(raw_path), "score_results": str(score_path)},
            "summary": _compact_summary(summary),
        },
    )


def command_report(args: argparse.Namespace) -> CommandResult:
    output_dir = _output_dir(args)
    write_run_reports = _load_module_function("rushia_rag_eval.reporting", "write_run_reports")
    summary = write_run_reports(output_dir)
    return CommandResult(0, {"command": "report", "output_dir": str(output_dir), "summary": summary})


def command_evaluate(args: argparse.Namespace) -> CommandResult:
    run_result = command_run(args)
    if run_result.code == 2:
        return CommandResult(2, {"command": "evaluate", "run": run_result.payload, "score": None, "report": None})
    score_result = command_score(args)
    report_result = command_report(args)
    return CommandResult(
        run_result.code,
        {
            "command": "evaluate",
            "complete": run_result.code == 0,
            "run": run_result.payload,
            "score": score_result.payload,
            "report": report_result.payload,
        },
    )


def _add_location_args(parser: argparse.ArgumentParser, *, needs_dataset: bool) -> None:
    parser.add_argument("--dataset-id", required=needs_dataset, help="Frozen dataset identifier")
    parser.add_argument("--dataset-root", default=str(DEFAULT_DATASET_ROOT), help="Root holding frozen datasets")
    parser.add_argument("--dataset-dir", default=None, help="Explicit frozen dataset directory (read-only)")
    parser.add_argument("--run-id", default="adhoc", help="Run identifier when deriving the default output path")
    parser.add_argument("--report-root", default=str(DEFAULT_REPORT_ROOT), help="Default report root")
    parser.add_argument("--output-dir", default=None, help="Explicit safe run output directory")


def _add_api_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", default="http://127.0.0.1:9621", help="LightRAG API base URL")
    parser.add_argument("--api-key", default=None, help="Optional API key; it is never written to artifacts")
    parser.add_argument("--timeout", type=float, default=240.0, help="Per-request timeout seconds")
    parser.add_argument("--page-size", type=int, default=100, help="Read-only document inventory page size")
    parser.add_argument("--max-pages", type=int, default=10_000, help="Maximum document inventory pages")


def _add_run_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cases-file", default=None, help="Optional JSONL filename/path within frozen dataset")
    parser.add_argument("--memory-root", default="data_memory", help="Read-only data_memory artifact root for crosswalk")
    parser.add_argument("--concurrency", type=int, default=1, help="Bounded query concurrency")
    parser.add_argument("--retries", type=int, default=0, help="Retry count after an initial retriable failure")
    parser.add_argument("--retry-backoff-seconds", type=float, default=0.0, help="Deterministic retry delay multiplier")
    parser.add_argument("--response-type", default="Multiple Paragraphs")
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--chunk-top-k", type=int, default=5)
    parser.add_argument("--max-total-tokens", type=int, default=4000)
    parser.add_argument("--include-references", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--include-chunk-content", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--stream", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--no-progress", action="store_true", help="Disable stderr progress; JSON artifacts remain enabled")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight_parser = subparsers.add_parser("preflight", help="Save a read-only live KB snapshot")
    _add_location_args(preflight_parser, needs_dataset=False)
    _add_api_args(preflight_parser)
    preflight_parser.set_defaults(handler=command_preflight)

    run_parser = subparsers.add_parser("run", help="Preflight then query frozen cases read-only")
    _add_location_args(run_parser, needs_dataset=False)
    _add_api_args(run_parser)
    _add_run_args(run_parser)
    run_parser.set_defaults(handler=command_run)

    score_parser = subparsers.add_parser("score", help="Re-score existing raw run artifacts without querying")
    _add_location_args(score_parser, needs_dataset=False)
    score_parser.set_defaults(handler=command_score)

    report_parser = subparsers.add_parser("report", help="Build a report from existing raw/score artifacts")
    _add_location_args(report_parser, needs_dataset=False)
    report_parser.set_defaults(handler=command_report)

    evaluate_parser = subparsers.add_parser("evaluate", help="Run then score/report a frozen dataset")
    _add_location_args(evaluate_parser, needs_dataset=False)
    _add_api_args(evaluate_parser)
    _add_run_args(evaluate_parser)
    evaluate_parser.set_defaults(handler=command_evaluate)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.handler(args)
    except (BenchmarkCLIError, PathSafetyError, LightRAGClientError, ValueError) as exc:
        payload = {"command": args.command, "ok": False, "error": error_to_dict(exc, api_key=getattr(args, "api_key", None))}
        _emit(payload)
        return 2
    _emit({"ok": result.code == 0, **result.payload})
    return result.code


if __name__ == "__main__":  # pragma: no cover - exercised through main() tests.
    raise SystemExit(main())


__all__ = [
    "BenchmarkCLIError",
    "CommandResult",
    "build_parser",
    "load_frozen_cases",
    "main",
]
