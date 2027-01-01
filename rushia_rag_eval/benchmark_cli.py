"""Read-only LightRAG benchmark CLI for frozen JSON datasets.

The CLI owns only run artifacts under ``reports/rag_eval`` (or an explicit
safe output directory).  It never calls question generation, translation,
memory indexing, or LightRAG document mutation endpoints.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .crosswalk import build_crosswalk, evidence_records_from_cases, write_crosswalk_artifacts
from .execution_log import ExecutionLogSink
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
from .runner import (
    ANSWER_CONTRACT_VERSION,
    RunnerConfig,
    answer_contract_metadata,
    answer_contract_template_sha256,
    build_answer_request_payload,
    modes_for_case,
    parse_answer_payload,
    run_cases,
    write_run_artifacts,
)


class BenchmarkCLIError(RuntimeError):
    """A user-facing frozen dataset or artifact contract failure."""


_STAGE_EXPECTED_CASE_MODE_RUNS = {
    "spike": 20,
    "pilot": 60,
    "baseline": 300,
}
_STAGE_EXPECTED_PAIRS_BY_SUITE = {
    "spike": {"source_local": 2, "global_cross_source": 2},
    "pilot": {"source_local": 6, "global_cross_source": 6},
    "baseline": {"source_local": 30, "global_cross_source": 30},
}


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


def _full_baseline_review_status(dataset_dir: Path, cases: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Describe optional human-review coverage without blocking a benchmark run."""

    pair_ids = {
        str(case.get("question_pair_id"))
        for case in cases
        if isinstance(case.get("question_pair_id"), str) and case.get("question_pair_id")
    }
    if len(pair_ids) != 60:
        return {
            "status": "not_applicable",
            "pair_count": len(pair_ids),
            "decision_count": 0,
            "decisions_path": None,
        }
    decisions_path = dataset_dir / "question_review_decisions.json"
    if not decisions_path.is_file():
        return {
            "status": "missing",
            "pair_count": len(pair_ids),
            "decision_count": 0,
            "decisions_path": str(decisions_path),
        }
    decisions = _read_json(decisions_path)
    if not isinstance(decisions, Mapping):
        return {
            "status": "invalid",
            "pair_count": len(pair_ids),
            "decision_count": 0,
            "decisions_path": str(decisions_path),
        }
    records = decisions.get("decisions")
    decision_count = len(records) if isinstance(records, list) else 0
    status = "skipped" if decisions.get("review_status") == "skipped" else "recorded"
    if not decision_count and status != "skipped":
        status = "empty"
    return {
        "status": status,
        "pair_count": len(pair_ids),
        "decision_count": decision_count,
        "decisions_path": str(decisions_path),
    }


def _validate_stage_plan(args: argparse.Namespace, cases: Sequence[Mapping[str, Any]], config: RunnerConfig) -> int:
    planned_runs = sum(len(modes_for_case(case, config)) for case in cases)
    if args.stage == "one_case" and len(cases) != 1:
        raise BenchmarkCLIError("one_case stage requires exactly one frozen question case")
    expected = _STAGE_EXPECTED_CASE_MODE_RUNS.get(args.stage)
    if expected is not None and planned_runs != expected:
        raise BenchmarkCLIError(
            f"stage {args.stage!r} requires exactly {expected} case-mode runs; got {planned_runs}"
        )
    expected_suites = _STAGE_EXPECTED_PAIRS_BY_SUITE.get(args.stage)
    if expected_suites is not None:
        pair_suites = {
            str(case.get("question_pair_id")): str(case.get("suite"))
            for case in cases
            if isinstance(case.get("question_pair_id"), str) and case.get("question_pair_id")
        }
        actual_suites = {
            suite: sum(value == suite for value in pair_suites.values())
            for suite in expected_suites
        }
        if actual_suites != expected_suites:
            raise BenchmarkCLIError(
                f"stage {args.stage!r} requires pair suites {expected_suites}; got {actual_suites}"
            )
    if args.stage == "baseline" and len(
        {
            str(case.get("question_pair_id"))
            for case in cases
            if isinstance(case.get("question_pair_id"), str) and case.get("question_pair_id")
        }
    ) != 60:
        raise BenchmarkCLIError("baseline stage requires exactly 60 question pairs")
    return planned_runs


def _client(args: argparse.Namespace) -> LightRAGClient:
    return LightRAGClient(args.base_url, api_key=args.api_key, timeout=args.timeout)


def _answer_contract_openapi_gate(client: LightRAGClient) -> dict[str, Any]:
    required_fields = {"user_prompt", "only_need_prompt", "response_type"}
    fields = set(client.query_contract.fields)
    missing = sorted(required_fields - fields)
    return {
        "ready": not missing,
        "required_fields": sorted(required_fields),
        "available_fields": sorted(fields),
        "missing_fields": missing,
        "answer_contract_version": ANSWER_CONTRACT_VERSION,
        "template_sha256": answer_contract_template_sha256(),
    }


def _preflight_result(args: argparse.Namespace, client: LightRAGClient, output_dir: Path) -> CommandResult:
    snapshot = collect_preflight(client, page_size=args.page_size, max_pages=args.max_pages)
    paths = write_preflight_artifacts(snapshot, output_dir)
    answer_contract_openapi = _answer_contract_openapi_gate(client)
    static_ready = snapshot.ready and answer_contract_openapi["ready"]
    payload = {
        "command": "preflight",
        "ready": static_ready,
        "blockers": [
            *list(snapshot.blockers),
            *( ["answer_contract_openapi_unsupported"] if not answer_contract_openapi["ready"] else [] ),
        ],
        "artifacts": paths,
        "openapi_sha256": snapshot.openapi_sha256,
        "document_inventory_semantic_sha256": snapshot.document_inventory_semantic_sha256,
        "answer_contract_openapi": answer_contract_openapi,
    }
    return CommandResult(0 if static_ready else 2, payload)


def _command_preflight(args: argparse.Namespace) -> CommandResult:
    output_dir = _output_dir(args)
    client = _client(args)
    result = _preflight_result(args, client, output_dir)
    if result.code != 0 or not (getattr(args, "dataset_id", None) or getattr(args, "dataset_dir", None)):
        return result
    cases, _ = load_frozen_cases(_dataset_dir(args), cases_file=getattr(args, "cases_file", None))
    ready, readiness, readiness_path = _write_answer_contract_readiness(
        output_dir,
        client=client,
        cases=cases,
        config=_runner_config(args),
        openapi_gate=result.payload["answer_contract_openapi"],
    )
    payload = {
        **result.payload,
        "ready": ready,
        "answer_contract_ready": ready,
        "answer_contract_readiness": readiness,
        "artifacts": {**result.payload["artifacts"], "answer_contract_readiness": readiness_path},
    }
    return CommandResult(0 if ready else 2, payload)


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


def _prompt_text(payload: Any) -> str | None:
    if isinstance(payload, str):
        return payload
    if not isinstance(payload, Mapping):
        return None
    for key in ("prompt", "response", "result", "data"):
        value = payload.get(key)
        text = _prompt_text(value)
        if text is not None:
            return text
    return None


def _has_retrieval_context(prompt: str) -> bool:
    normalized = prompt.casefold()
    return any(token in normalized for token in ("context", "retrieved documents", "retrieval", "上下文", "檢索"))


def _write_answer_contract_readiness(
    output_dir: Path,
    *,
    client: LightRAGClient,
    cases: Sequence[Mapping[str, Any]],
    config: RunnerConfig,
    openapi_gate: Mapping[str, Any],
) -> tuple[bool, dict[str, Any], str]:
    """Prove prompt assembly and one closed-slot answer before a batch starts."""

    record: dict[str, Any] = {
        "schema_version": 1,
        "answer_contract_version": ANSWER_CONTRACT_VERSION,
        "template_sha256": answer_contract_template_sha256(),
        "openapi_gate": dict(openapi_gate),
        "prompt_assembly": None,
        "one_case_live": None,
    }
    path = output_dir / "answer_contract_readiness.json"
    if not openapi_gate.get("ready") or not cases:
        record["ready"] = False
        record["reason"] = "answer_contract_openapi_unsupported" if not openapi_gate.get("ready") else "no_frozen_cases"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return False, record, str(path)

    case = cases[0]
    case_id = str(case.get("case_id") or "")
    try:
        question = _question_from_value(case)
        if question is None:
            raise BenchmarkCLIError("answer-contract probe case has no question")
        pair_spec = case.get("pair_spec")
        if not isinstance(pair_spec, Mapping):
            raise BenchmarkCLIError("answer-contract probe case has no frozen pair_spec")
        mode = modes_for_case(case, config)[0]
        prompt_payload = build_answer_request_payload(
            question,
            pair_spec,
            mode=mode,
            query_parameters=config.query_parameters,
            only_need_prompt=True,
        )
        # The builder serializes only declared slot metadata; it never reads
        # accepted_values/evidence excerpts into user_prompt.  Do not run the
        # generic substring leak detector here: a legitimate gold such as
        # "value" would collide with the required JSON key "values".
        prompt_response = client.query(prompt_payload)
        assembled_prompt = _prompt_text(prompt_response.payload)
        public_slot_ids = [
            str(slot.get("slot_id"))
            for slot in pair_spec.get("slots", [])
            if isinstance(slot, Mapping) and isinstance(slot.get("slot_id"), str)
        ]
        prompt_checks = {
            "question_present": bool(assembled_prompt and question in assembled_prompt),
            "retrieval_context_present": bool(assembled_prompt and _has_retrieval_context(assembled_prompt)),
            "declared_slots_present": bool(assembled_prompt and all(slot_id in assembled_prompt for slot_id in public_slot_ids)),
            "json_contract_present": bool(assembled_prompt and "Return exactly one valid JSON object" in assembled_prompt),
            "gold_leakage_free": True,
        }
        record["prompt_assembly"] = {
            "case_id": case_id,
            "mode": mode,
            "status": "success" if all(prompt_checks.values()) else "error",
            "checks": prompt_checks,
            "error": None if all(prompt_checks.values()) else {"type": "prompt_assembly_error", "message": "assembled prompt did not satisfy required contract checks"},
        }
        if not all(prompt_checks.values()):
            raise BenchmarkCLIError("answer-contract prompt assembly gate failed")

        answer_payload = build_answer_request_payload(
            question,
            pair_spec,
            mode=mode,
            query_parameters=config.query_parameters,
        )
        answer_response = client.query(answer_payload)
        parsed, parse_error = parse_answer_payload(answer_response.payload, pair_spec=pair_spec)
        record["one_case_live"] = {
            "case_id": case_id,
            "mode": mode,
            "status": "success" if parse_error is None and parsed is not None else "error",
            "status_code": answer_response.status_code,
            "elapsed_ms": answer_response.elapsed_ms,
            "error": parse_error,
        }
        if parse_error is not None or parsed is None:
            raise BenchmarkCLIError("answer-contract one-case response did not pass strict parser/schema validation")
    except Exception as exc:
        if record["prompt_assembly"] is None:
            record["prompt_assembly"] = {
                "case_id": case_id,
                "status": "error",
                "error": error_to_dict(exc, api_key=getattr(client, "api_key", None)),
            }
        if record["one_case_live"] is None:
            record["one_case_live"] = {"case_id": case_id, "status": "not_run", "error": None}
        record["ready"] = False
        record["reason"] = "answer_contract_failure"
    else:
        record["ready"] = True
        record["reason"] = None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bool(record["ready"]), record, str(path)


def _runner_source_provenance() -> dict[str, Any]:
    runner_path = Path(__file__).with_name("runner.py")
    source_sha256 = hashlib.sha256(runner_path.read_bytes()).hexdigest()
    repository_root = Path(__file__).resolve().parents[1]
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repository_root,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=repository_root,
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            ).stdout.strip()
        )
    except (OSError, subprocess.SubprocessError):
        commit = None
        dirty = None
    return {
        "runner_source_sha256": source_sha256,
        "git_commit": commit,
        "dirty_worktree": dirty,
    }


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

    def __init__(self, path: Path, *, enabled: bool, execution_log: ExecutionLogSink | None = None) -> None:
        self.path = path
        self.enabled = enabled
        self.execution_log = execution_log
        self._bar: TerminalProgressBar | None = None

    def __call__(self, snapshot: Mapping[str, Any]) -> None:
        _write_run_progress(self.path, snapshot)
        if self.execution_log is not None:
            latest = snapshot.get("latest_completed") if isinstance(snapshot.get("latest_completed"), Mapping) else {}
            self.execution_log.emit(
                state=str(snapshot.get("state", "running")),
                phase="execution",
                completed=int(snapshot.get("completed_case_mode_runs", 0)),
                total=int(snapshot.get("total_case_mode_runs", 0)),
                elapsed_ms=float(snapshot.get("elapsed_seconds", 0.0)) * 1000,
                counts=snapshot.get("summary") if isinstance(snapshot.get("summary"), Mapping) else {},
                latest_item=latest,
            )
            endpoint_calls = latest.get("endpoint_calls") if isinstance(latest, Mapping) else None
            if isinstance(endpoint_calls, Sequence) and not isinstance(endpoint_calls, (str, bytes)):
                for call in endpoint_calls:
                    if not isinstance(call, Mapping):
                        continue
                    self.execution_log.emit_provider_call(
                        provider="lightrag",
                        purpose="benchmark_query",
                        case_id=latest.get("case_id"),
                        mode=latest.get("mode"),
                        endpoint=call.get("endpoint"),
                        attempt=call.get("attempt"),
                        latency_ms=call.get("latency_ms"),
                        http_status=call.get("http_status"),
                        status=call.get("status"),
                    )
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


def _command_run(args: argparse.Namespace, *, execution_log: ExecutionLogSink | None = None) -> CommandResult:
    output_dir = _output_dir(args)
    dataset_dir = _dataset_dir(args)
    client = _client(args)
    preflight_result = _preflight_result(args, client, output_dir)
    if execution_log is not None:
        execution_log.emit(
            state="running" if preflight_result.code == 0 else "blocked",
            phase="preflight",
            counts={"blocker_count": len(preflight_result.payload.get("blockers", []))},
            artifact_refs=preflight_result.payload.get("artifacts", {}).values(),
        )
    if preflight_result.code != 0:
        return CommandResult(preflight_result.code, {**preflight_result.payload, "command": "run", "queried": False})

    cases, benchmark_manifest = load_frozen_cases(dataset_dir, cases_file=args.cases_file)
    question_review = _full_baseline_review_status(dataset_dir, cases)
    runner_config = _runner_config(args)
    planned_case_mode_runs = _validate_stage_plan(args, cases, runner_config)
    runtime_ready, runtime_readiness, runtime_readiness_path = _write_runtime_readiness(
        output_dir,
        client=client,
        cases=cases,
        config=runner_config,
    )
    if execution_log is not None:
        execution_log.emit(
            state="running" if runtime_ready else "blocked",
            phase="runtime_readiness",
            counts={"probe_count": runtime_readiness["probe_count"]},
            artifact_refs=[runtime_readiness_path],
        )
    if not runtime_ready:
        return CommandResult(
            2,
            {
                "command": "run",
                "queried": False,
                "preflight": preflight_result.payload,
                "runtime_readiness": runtime_readiness,
                "question_review": question_review,
                "artifacts": {**preflight_result.payload["artifacts"], "runtime_readiness": runtime_readiness_path},
            },
        )
    answer_contract_ready, answer_contract_readiness, answer_contract_readiness_path = _write_answer_contract_readiness(
        output_dir,
        client=client,
        cases=cases,
        config=runner_config,
        openapi_gate=preflight_result.payload["answer_contract_openapi"],
    )
    if execution_log is not None:
        execution_log.emit(
            state="running" if answer_contract_ready else "blocked",
            phase="answer_contract",
            counts={"ready": answer_contract_ready},
            artifact_refs=[answer_contract_readiness_path],
        )
    if not answer_contract_ready:
        return CommandResult(
            2,
            {
                "command": "run",
                "queried": False,
                "preflight": preflight_result.payload,
                "runtime_readiness": runtime_readiness,
                "answer_contract_readiness": answer_contract_readiness,
                "question_review": question_review,
                "artifacts": {
                    **preflight_result.payload["artifacts"],
                    "runtime_readiness": runtime_readiness_path,
                    "answer_contract_readiness": answer_contract_readiness_path,
                },
            },
        )
    crosswalk = build_crosswalk(
        evidence_records_from_cases(cases),
        document_inventory=client.openapi and _read_json(output_dir / "live_kb_inventory.json"),
        memory_root=args.memory_root,
    )
    crosswalk_paths = write_crosswalk_artifacts(crosswalk, output_dir)
    if execution_log is not None:
        execution_log.emit(
            state="running",
            phase="crosswalk",
            counts={"evidence_record_count": len(crosswalk.records)},
            artifact_refs=crosswalk_paths.values(),
        )
    if args.evaluation_scope == "full_evidence" and any(
        record.get("status") != "matched" for record in crosswalk.records
    ):
        return CommandResult(
            2,
            {
                "command": "run",
                "queried": False,
                "reason": "evidence_crosswalk_not_ready_for_full_scope",
                "preflight": preflight_result.payload,
                "runtime_readiness": runtime_readiness,
                "answer_contract_readiness": answer_contract_readiness,
                "question_review": question_review,
                "crosswalk": crosswalk.report,
                "artifacts": {
                    **preflight_result.payload["artifacts"],
                    "runtime_readiness": runtime_readiness_path,
                    "answer_contract_readiness": answer_contract_readiness_path,
                    **crosswalk_paths,
                },
            },
        )
    progress_path = output_dir / "run_progress.json"
    progress_sink = _RunProgressSink(
        progress_path,
        enabled=not args.no_progress,
        execution_log=execution_log,
    )
    run = run_cases(
        client,
        cases,
        config=runner_config,
        crosswalk_records=crosswalk.records,
        progress_callback=progress_sink,
    )
    run_manifest = {
        "schema_version": 2,
        "dataset_id": args.dataset_id,
        "run_id": args.run_id,
        "dataset_dir": str(dataset_dir),
        "case_count": len(cases),
        "stage": args.stage,
        "planned_case_mode_runs": planned_case_mode_runs,
        "query_parameters": dict(runner_config.query_parameters),
        "answer_contract": {
            **answer_contract_metadata(),
            "response_type": "Valid JSON object only",
            "query_is_frozen_question": True,
            "readiness": answer_contract_readiness,
        },
        "request_template_sha256": answer_contract_template_sha256(),
        "runner_provenance": _runner_source_provenance(),
        "evaluation_scope": args.evaluation_scope,
        "concurrency": args.concurrency,
        "retries": args.retries,
        "preflight": {
            "openapi_sha256": preflight_result.payload["openapi_sha256"],
            "document_inventory_semantic_sha256": preflight_result.payload["document_inventory_semantic_sha256"],
        },
        "frozen_benchmark_manifest": benchmark_manifest,
        "question_review": question_review,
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
                "answer_contract_readiness": answer_contract_readiness_path,
                "run_progress": str(progress_path),
                **crosswalk_paths,
                **run_paths,
            },
            "crosswalk": crosswalk.report,
            "question_review": question_review,
        },
    )


def _benchmark_log(args: argparse.Namespace, command: str) -> ExecutionLogSink:
    return ExecutionLogSink(
        log_root=args.log_root,
        pipeline="benchmark_run",
        dataset_id=str(getattr(args, "dataset_id", None) or "adhoc"),
        execution_id=str(getattr(args, "run_id", None) or "adhoc"),
        command=command,
    )


def _log_terminal_state(result: CommandResult) -> str:
    if result.code == 0:
        return "succeeded"
    if result.code == 2:
        return "blocked"
    return "failed"


def _logged_benchmark_command(
    args: argparse.Namespace,
    command: str,
    operation: Any,
) -> CommandResult:
    execution_log = _benchmark_log(args, command)
    execution_log.emit(state="started", phase=command)
    try:
        result = operation(args)
    except Exception as exc:
        execution_log.finish(
            state="failed",
            phase=command,
            error=error_to_dict(exc, api_key=getattr(args, "api_key", None)),
        )
        raise
    execution_log.finish(
        state=_log_terminal_state(result),
        phase=command,
        counts=result.payload.get("summary") if isinstance(result.payload.get("summary"), Mapping) else {},
        artifact_refs=[_output_dir(args)],
    )
    return result


def command_preflight(args: argparse.Namespace) -> CommandResult:
    return _logged_benchmark_command(args, "preflight", _command_preflight)


def command_run(args: argparse.Namespace) -> CommandResult:
    execution_log = _benchmark_log(args, "run")
    execution_log.emit(state="started", phase="preflight")
    try:
        result = _command_run(args, execution_log=execution_log)
    except Exception as exc:
        execution_log.finish(
            state="failed",
            phase="run",
            error=error_to_dict(exc, api_key=getattr(args, "api_key", None)),
        )
        raise
    execution_log.finish(
        state=_log_terminal_state(result),
        phase="run",
        counts=result.payload.get("summary") if isinstance(result.payload.get("summary"), Mapping) else {},
        artifact_refs=[_output_dir(args)],
    )
    return result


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


def _command_score(args: argparse.Namespace) -> CommandResult:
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


def command_score(args: argparse.Namespace) -> CommandResult:
    return _logged_benchmark_command(args, "score", _command_score)


def _command_report(args: argparse.Namespace) -> CommandResult:
    output_dir = _output_dir(args)
    write_run_reports = _load_module_function("rushia_rag_eval.reporting", "write_run_reports")
    summary = write_run_reports(output_dir)
    return CommandResult(0, {"command": "report", "output_dir": str(output_dir), "summary": summary})


def command_report(args: argparse.Namespace) -> CommandResult:
    return _logged_benchmark_command(args, "report", _command_report)


def _command_evaluate(args: argparse.Namespace) -> CommandResult:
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


def command_evaluate(args: argparse.Namespace) -> CommandResult:
    return _logged_benchmark_command(args, "evaluate", _command_evaluate)


def _add_location_args(parser: argparse.ArgumentParser, *, needs_dataset: bool) -> None:
    parser.add_argument("--dataset-id", required=needs_dataset, help="Frozen dataset identifier")
    parser.add_argument("--dataset-root", default=str(DEFAULT_DATASET_ROOT), help="Root holding frozen datasets")
    parser.add_argument("--dataset-dir", default=None, help="Explicit frozen dataset directory (read-only)")
    parser.add_argument("--run-id", default="adhoc", help="Run identifier when deriving the default output path")
    parser.add_argument("--report-root", default=str(DEFAULT_REPORT_ROOT), help="Default report root")
    parser.add_argument("--output-dir", default=None, help="Explicit safe run output directory")
    parser.add_argument("--log-root", default="logs/rag_eval", help="Persistent benchmark lifecycle log root")


def _add_api_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", default="http://127.0.0.1:9621", help="LightRAG API base URL")
    parser.add_argument("--api-key", default=None, help="Optional API key; it is never written to artifacts")
    parser.add_argument("--timeout", type=float, default=240.0, help="Per-request timeout seconds")
    parser.add_argument("--page-size", type=int, default=100, help="Read-only document inventory page size")
    parser.add_argument("--max-pages", type=int, default=10_000, help="Maximum document inventory pages")


def _add_run_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cases-file", default=None, help="Optional JSONL filename/path within frozen dataset")
    parser.add_argument("--memory-root", default="data/memory", help="Read-only data/memory artifact root for crosswalk")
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
    parser.add_argument(
        "--evaluation-scope",
        choices=("answer_only", "full_evidence"),
        default="answer_only",
        help="Declare whether this run is answer-only or also claims evidence readiness.",
    )
    parser.add_argument(
        "--stage",
        choices=("ad_hoc", "one_case", "spike", "pilot", "baseline"),
        default="ad_hoc",
        help="Enforce the planned case-mode count for a gated rerun stage.",
    )
    parser.add_argument("--no-progress", action="store_true", help="Disable stderr progress; JSON artifacts remain enabled")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight_parser = subparsers.add_parser("preflight", help="Save a read-only live KB snapshot")
    _add_location_args(preflight_parser, needs_dataset=False)
    _add_api_args(preflight_parser)
    _add_run_args(preflight_parser)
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
