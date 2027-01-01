"""Deterministic, lossless read-only execution of frozen RAG benchmark cases."""

from __future__ import annotations

import hashlib
import importlib
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .lightrag.lightrag_client import (
    ClientResponse,
    LightRAGClient,
    error_to_dict,
    sha256_json,
)
from .normalization import JSONAnswerParseError, parse_unique_json_object


DEFAULT_MODES_BY_SUITE: dict[str, tuple[str, ...]] = {
    "source_local": ("naive", "mix"),
    "global_cross_source": ("naive", "global", "mix"),
}

ANSWER_CONTRACT_VERSION = "closed_slot_json.v1"
ANSWER_RESPONSE_TYPE = "Valid JSON object only"
_ANSWER_USER_PROMPT_TEMPLATE = (
    "Return exactly one valid JSON object and no Markdown or surrounding prose. "
    'The object must have the shape {{"answer_text":"readable answer",'
    '"answers":[{{"slot_id":"declared slot id","values":[],"reference_ids":[]}}]}}. '
    "Use JSON numbers for numeric values and JSON booleans for boolean values. "
    "Include one answers[] entry for every declared slot; use an empty values array when unknown. "
    "Use the provided material to answer the user's query. "
    "Declared slots: {public_slots}"
)


@dataclass(frozen=True)
class RunnerConfig:
    """Bounded, deterministic execution settings for a benchmark run."""

    query_parameters: Mapping[str, Any] = field(
        default_factory=lambda: {
            "response_type": "Multiple Paragraphs",
            "top_k": 10,
            "chunk_top_k": 5,
            "max_total_tokens": 4000,
            "include_references": True,
            "include_chunk_content": True,
            "stream": False,
        }
    )
    modes_by_suite: Mapping[str, Sequence[str]] = field(default_factory=lambda: DEFAULT_MODES_BY_SUITE)
    concurrency: int = 1
    retries: int = 0
    retry_backoff_seconds: float = 0.0
    heartbeat_interval_seconds: float = 5.0

    def __post_init__(self) -> None:
        if self.concurrency <= 0:
            raise ValueError("concurrency must be positive")
        if self.retries < 0:
            raise ValueError("retries cannot be negative")
        if self.retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds cannot be negative")
        if self.heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds must be positive")


@dataclass(frozen=True)
class BenchmarkRun:
    records: tuple[dict[str, Any], ...]
    summary: dict[str, Any]


ProgressCallback = Callable[[Mapping[str, Any]], None]


def counterbalanced_modes(modes: Sequence[str], key: str) -> tuple[str, ...]:
    """Deterministically rotate modes per pair/case to avoid a fixed ordering bias."""

    unique_modes = tuple(dict.fromkeys(str(mode) for mode in modes if isinstance(mode, str) and mode))
    if not unique_modes:
        raise ValueError("at least one mode is required")
    offset = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) % len(unique_modes)
    return unique_modes[offset:] + unique_modes[:offset]


def _case_identifier(case: Mapping[str, Any], index: int = 0) -> str:
    candidate = case.get("case_id") or case.get("question_case_id")
    if isinstance(candidate, str) and candidate.strip():
        return candidate.strip()
    pair_id = case.get("question_pair_id")
    track = case.get("track") or case.get("language_track")
    if isinstance(pair_id, str) and pair_id.strip():
        return f"{pair_id}:{track}" if isinstance(track, str) and track else pair_id
    return f"case-{index + 1:04d}"


def _question_text(case: Mapping[str, Any]) -> str:
    for key in ("question", "question_text", "text"):
        value = case.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise ValueError(f"case {_case_identifier(case)} is missing a non-empty question")


def answer_contract_template_sha256() -> str:
    """Fingerprint the stable, public request template recorded in each run."""

    return hashlib.sha256(_ANSWER_USER_PROMPT_TEMPLATE.encode("utf-8")).hexdigest()


def build_answer_user_prompt(pair_spec: Mapping[str, Any] | None) -> str:
    """Build a closed-slot contract without exposing frozen gold values."""

    slots = pair_spec.get("slots") if isinstance(pair_spec, Mapping) else None
    public_slots = []
    if isinstance(slots, list):
        for slot in slots:
            if not isinstance(slot, Mapping) or not isinstance(slot.get("slot_id"), str):
                continue
            public_slots.append(
                {
                    "slot_id": slot["slot_id"],
                    "required": bool(slot.get("required")),
                    "answer_type": slot.get("answer_type", pair_spec.get("answer_type")),
                }
            )
    if not public_slots:
        raise ValueError("frozen pair_spec must declare at least one public answer slot")
    public_contract = json.dumps(public_slots, ensure_ascii=False, separators=(",", ":"))
    return _ANSWER_USER_PROMPT_TEMPLATE.format(public_slots=public_contract)


def build_answer_request_payload(
    question: str,
    pair_spec: Mapping[str, Any] | None,
    *,
    mode: str,
    query_parameters: Mapping[str, Any],
    only_need_prompt: bool = False,
) -> dict[str, Any]:
    """Keep retrieval semantics in ``query`` and generation rules in ``user_prompt``."""

    payload = {
        **dict(query_parameters),
        "query": question,
        "mode": mode,
        "user_prompt": build_answer_user_prompt(pair_spec),
        "response_type": ANSWER_RESPONSE_TYPE,
    }
    if only_need_prompt:
        payload["only_need_prompt"] = True
    return payload


def answer_contract_metadata() -> dict[str, str]:
    return {
        "version": ANSWER_CONTRACT_VERSION,
        "template_sha256": answer_contract_template_sha256(),
    }


def modes_for_case(case: Mapping[str, Any], config: RunnerConfig) -> tuple[str, ...]:
    pair_key = case.get("question_pair_id")
    counterbalance_key = pair_key.strip() if isinstance(pair_key, str) and pair_key.strip() else _case_identifier(case)
    explicit = case.get("modes")
    if isinstance(explicit, Sequence) and not isinstance(explicit, (str, bytes)):
        return counterbalanced_modes([str(value) for value in explicit], counterbalance_key)
    suite = str(case.get("suite") or "")
    modes = config.modes_by_suite.get(suite)
    if not modes:
        raise ValueError(f"case {_case_identifier(case)} has no mode configuration for suite={suite!r}")
    return counterbalanced_modes(modes, counterbalance_key)


def _references(payload: Any) -> Any:
    """Keep an endpoint's own references without borrowing another endpoint's."""

    if not isinstance(payload, Mapping):
        return None
    for key in ("references", "refs", "citations"):
        if key in payload:
            return payload[key]
    data = payload.get("data")
    if isinstance(data, Mapping):
        for key in ("references", "refs", "citations"):
            if key in data:
                return data[key]
    return None


def _load_answer_validator() -> Callable[[Mapping[str, Any], Mapping[str, Any]], Any] | None:
    """Use the foundation validator when present, but retain a testable fallback."""

    try:
        schemas = importlib.import_module("rushia_rag_eval.schemas")
    except ImportError:
        return None
    validator = getattr(schemas, "validate_answer_payload", None)
    return validator if callable(validator) else None


def _raw_answer_candidate(payload: Any) -> Any:
    if isinstance(payload, Mapping):
        if isinstance(payload.get("answers"), list):
            # ``references`` and other endpoint metadata belong in the trace,
            # not the closed answer schema.  Keep the original wrapper as
            # ``raw_response`` while validating only the answer contract.
            return {"answer_text": payload.get("answer_text", ""), "answers": payload["answers"]}
        for key in ("response", "answer", "result", "data"):
            value = payload.get(key)
            if isinstance(value, Mapping) and isinstance(value.get("answers"), list):
                return dict(value)
            if isinstance(value, str):
                return value
    return payload if isinstance(payload, str) else None


def parse_answer_payload(
    payload: Any,
    *,
    pair_spec: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Parse only a standalone structured answer; never mine facts from prose."""

    candidate = _raw_answer_candidate(payload)
    if isinstance(candidate, Mapping):
        # Endpoint wrappers are decoded JSON already.  Re-serialising gives the
        # same strict object-root rule as raw text; genuine model text still
        # reaches the parser verbatim below, where duplicate keys are rejected.
        candidate = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
    if isinstance(candidate, str):
        try:
            candidate = parse_unique_json_object(candidate)
        except JSONAnswerParseError as exc:
            return None, {"type": "parse_error", "category": "non_json_format", "message": str(exc)}
    if not isinstance(candidate, Mapping):
        return None, {
            "type": "parse_error",
            "category": "non_json_format",
            "message": "answer has no standalone JSON object",
        }
    parsed = dict(candidate)
    if not isinstance(parsed.get("answers"), list):
        return None, {"type": "schema_error", "message": "answer JSON is missing answers[]"}
    validator = _load_answer_validator()
    if validator is not None:
        if not isinstance(pair_spec, Mapping):
            return None, {"type": "schema_error", "message": "frozen pair_spec is required to validate answer slots"}
        try:
            validated = validator(parsed, pair_spec)
            if isinstance(validated, Mapping):
                parsed = dict(validated)
        except Exception as exc:  # SchemaValidationError is intentionally optional at this boundary.
            message = str(exc)
            category = "closed_slot_schema"
            if "unknown slot_id" in message:
                category = "unknown_slot"
            elif "repeats slot_id" in message:
                category = "duplicate_slot"
            return None, {"type": "schema_error", "category": category, "message": message}
    return parsed, None


def _trace_success(endpoint: str, request_payload: Mapping[str, Any], response: ClientResponse | Any, attempts: int) -> dict[str, Any]:
    if isinstance(response, ClientResponse):
        raw_response = response.payload
        status_code = response.status_code
        elapsed_ms = response.elapsed_ms
    elif isinstance(response, Mapping):
        raw_response = dict(response)
        status_code = 200
        elapsed_ms = None
    else:
        raw_response = response
        status_code = 200
        elapsed_ms = None
    return {
        "endpoint": endpoint,
        "status": "success",
        "request": dict(request_payload),
        "request_sha256": sha256_json(request_payload),
        "status_code": status_code,
        "elapsed_ms": elapsed_ms,
        "attempts": attempts,
        "raw_response": raw_response,
        "references": _references(raw_response),
        "error": None,
    }


def _trace_failure(
    endpoint: str,
    request_payload: Mapping[str, Any],
    error: BaseException,
    attempts: int,
    *,
    api_key: str | None = None,
) -> dict[str, Any]:
    details = error_to_dict(error, api_key=api_key)
    return {
        "endpoint": endpoint,
        "status": "error",
        "request": dict(request_payload),
        "request_sha256": sha256_json(request_payload),
        "status_code": details.get("status_code"),
        "elapsed_ms": None,
        "attempts": attempts,
        "raw_response": details.pop("body", None),
        "references": None,
        "error": details,
    }


def _call_endpoint(
    call: Callable[[Mapping[str, Any]], ClientResponse],
    endpoint: str,
    request_payload: Mapping[str, Any],
    config: RunnerConfig,
) -> dict[str, Any]:
    attempts = 0
    for attempts in range(1, config.retries + 2):
        started = time.perf_counter()
        try:
            return _trace_success(endpoint, request_payload, call(request_payload), attempts)
        except Exception as exc:  # Persist unexpected runtime errors too; one case must not end the batch.
            owner = getattr(call, "__self__", None)
            trace = _trace_failure(endpoint, request_payload, exc, attempts, api_key=getattr(owner, "api_key", None))
            trace["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
            retriable = bool((trace.get("error") or {}).get("retriable"))
            if attempts > config.retries or not retriable:
                return trace
            if config.retry_backoff_seconds:
                time.sleep(config.retry_backoff_seconds * attempts)
    raise AssertionError("unreachable: the last attempt always returns")


def _crosswalk_for_case(case: Mapping[str, Any], crosswalk_records: Mapping[str, Sequence[Mapping[str, Any]]] | None) -> dict[str, Any]:
    if not crosswalk_records:
        return {"status": "not_available", "evidence_metrics_scorable": False, "records": []}
    case_id = _case_identifier(case)
    records = [dict(record) for record in crosswalk_records.get(case_id, ())]
    if not records:
        return {"status": "not_scorable", "evidence_metrics_scorable": False, "records": []}
    scorable = all(record.get("status") == "matched" for record in records)
    return {
        "status": "passed" if scorable else "not_scorable",
        "raw_status": "matched" if scorable else "not_scorable",
        "evidence_metrics_scorable": scorable,
        "records": records,
    }


def _run_case_mode(
    client: LightRAGClient,
    case: Mapping[str, Any],
    mode: str,
    mode_order: int,
    config: RunnerConfig,
    crosswalk_records: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> dict[str, Any]:
    case_id = _case_identifier(case)
    try:
        question = _question_text(case)
        request_payload = {**dict(config.query_parameters), "query": question, "mode": mode}
        pair_spec = case.get("pair_spec") if isinstance(case.get("pair_spec"), Mapping) else None
        answer_payload = build_answer_request_payload(
            question,
            pair_spec,
            mode=mode,
            query_parameters=config.query_parameters,
        )
    except Exception as exc:
        request_payload = {"mode": mode}
        api_key = getattr(client, "api_key", None)
        retrieval = _trace_failure("/query/data", request_payload, exc, attempts=0, api_key=api_key)
        answer = _trace_failure("/query", request_payload, exc, attempts=0, api_key=api_key)
        parsed_output = None
        parse_error = {"type": "schema_error", "message": str(exc)}
    else:
        # Do not short-circuit: each endpoint is an independent probe and both
        # traces are necessary even if one endpoint fails.
        retrieval = _call_endpoint(client.query_data, "/query/data", request_payload, config)
        answer = _call_endpoint(client.query, "/query", answer_payload, config)
        parsed_output = None
        parse_error = None
        if answer["status"] == "success":
            parsed_output, parse_error = parse_answer_payload(
                answer.get("raw_response"),
                pair_spec=pair_spec,
            )

    answer["answer_contract"] = answer_contract_metadata()
    answer["parsed_output"] = parsed_output
    answer["parsed_slots"] = parsed_output.get("answers") if isinstance(parsed_output, Mapping) else None
    answer["parse_error"] = parse_error
    errors = [trace["error"] for trace in (retrieval, answer) if trace.get("error")]
    if parse_error:
        errors.append(parse_error)
    endpoint_successes = sum(trace["status"] == "success" for trace in (retrieval, answer))
    if endpoint_successes == 2 and parse_error is None:
        run_status = "success"
    elif endpoint_successes == 0:
        run_status = "failed"
    else:
        run_status = "partial"

    pair_spec = case.get("pair_spec") if isinstance(case.get("pair_spec"), Mapping) else None
    evidence = case.get("evidence", case.get("gold_evidence", []))
    return {
        "record_type": "raw_qa",
        "schema_version": 1,
        "case_id": case_id,
        "question_pair_id": case.get("question_pair_id"),
        "track": case.get("track", case.get("language_track")),
        "suite": case.get("suite"),
        "question": question if "question" in locals() else None,
        "mode": mode,
        "mode_order": mode_order,
        "query_parameters": dict(config.query_parameters),
        "answer_contract": answer_contract_metadata(),
        "pair_spec": dict(pair_spec) if pair_spec is not None else None,
        "gold_evidence": evidence if isinstance(evidence, list) else [],
        "retrieval": retrieval,
        "answer": answer,
        "crosswalk": _crosswalk_for_case(case, crosswalk_records),
        "run_status": run_status,
        "errors": errors,
    }


def _crosswalk_index(records: Iterable[Mapping[str, Any]] | None) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if records is None:
        return {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        case_id = record.get("case_id")
        if isinstance(case_id, str) and case_id:
            index[case_id].append(dict(record))
    return dict(index)


def _invalid_mode_record(
    case: Mapping[str, Any],
    error: BaseException,
    config: RunnerConfig,
    crosswalk_records: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> dict[str, Any]:
    """Persist a schema/configuration failure without sending any HTTP request."""

    request_payload: dict[str, Any] = {}
    details = error_to_dict(error)
    endpoint_traces = []
    for endpoint in ("/query/data", "/query"):
        endpoint_traces.append(
            {
                "endpoint": endpoint,
                "status": "error",
                "request": request_payload,
                "request_sha256": sha256_json(request_payload),
                "status_code": None,
                "elapsed_ms": None,
                "attempts": 0,
                "raw_response": None,
                "references": None,
                "error": details,
            }
        )
    retrieval, answer = endpoint_traces
    answer["parsed_output"] = None
    answer["parsed_slots"] = None
    answer["parse_error"] = {"type": "schema_error", "message": details["message"]}
    pair_spec = case.get("pair_spec") if isinstance(case.get("pair_spec"), Mapping) else None
    evidence = case.get("evidence", case.get("gold_evidence", []))
    return {
        "record_type": "raw_qa",
        "schema_version": 1,
        "case_id": _case_identifier(case),
        "question_pair_id": case.get("question_pair_id"),
        "track": case.get("track", case.get("language_track")),
        "suite": case.get("suite"),
        "question": case.get("question", case.get("question_text")),
        "mode": "invalid_mode",
        "mode_order": 0,
        "query_parameters": dict(config.query_parameters),
        "answer_contract": answer_contract_metadata(),
        "pair_spec": dict(pair_spec) if pair_spec is not None else None,
        "gold_evidence": evidence if isinstance(evidence, list) else [],
        "retrieval": retrieval,
        "answer": answer,
        "crosswalk": _crosswalk_for_case(case, crosswalk_records),
        "run_status": "failed",
        "errors": [details, answer["parse_error"]],
    }


def run_cases(
    client: LightRAGClient,
    cases: Iterable[Mapping[str, Any]],
    *,
    config: RunnerConfig | None = None,
    crosswalk_records: Iterable[Mapping[str, Any]] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> BenchmarkRun:
    """Run all frozen cases with bounded concurrency, progress, and stable output order."""

    active_config = config or RunnerConfig()
    case_list = [dict(case) for case in cases if isinstance(case, Mapping)]
    crosswalk_index = _crosswalk_index(crosswalk_records)
    plan: list[tuple[Mapping[str, Any], str, int]] = []
    invalid_records: list[dict[str, Any]] = []
    for case in case_list:
        try:
            ordered_modes = modes_for_case(case, active_config)
        except Exception as exc:
            invalid_records.append(_invalid_mode_record(case, exc, active_config, crosswalk_index))
            continue
        for mode_order, mode in enumerate(ordered_modes):
            plan.append((case, mode, mode_order))

    def execute(item: tuple[Mapping[str, Any], str, int]) -> dict[str, Any]:
        return _run_case_mode(client, item[0], item[1], item[2], active_config, crosswalk_index)

    total = len(plan) + len(invalid_records)
    completed_records: list[dict[str, Any]] = list(invalid_records)

    started_at = time.monotonic()

    def emit_progress(
        state: str,
        latest: Mapping[str, Any] | None = None,
        *,
        heartbeat: bool = False,
    ) -> None:
        if progress_callback is None:
            return
        summary = summarize_run(completed_records)
        endpoint_status_counts: dict[str, Counter[str]] = {
            "retrieval": Counter(),
            "answer": Counter(),
        }
        for record in completed_records:
            for endpoint in endpoint_status_counts:
                trace = record.get(endpoint)
                if isinstance(trace, Mapping):
                    endpoint_status_counts[endpoint][str(trace.get("status", "unknown"))] += 1
        progress_callback(
            {
                "schema_version": 1,
                "state": state,
                "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "total_case_mode_runs": total,
                "completed_case_mode_runs": len(completed_records),
                "remaining_case_mode_runs": total - len(completed_records),
                "active_case_mode_runs": min(
                    active_config.concurrency,
                    max(total - len(completed_records), 0),
                ),
                "concurrency": active_config.concurrency,
                "elapsed_seconds": round(time.monotonic() - started_at, 1),
                "heartbeat": heartbeat,
                "summary": summary,
                "endpoint_status_counts": {
                    endpoint: dict(sorted(counts.items()))
                    for endpoint, counts in endpoint_status_counts.items()
                },
                "latest_completed": (
                    {
                        "case_id": latest.get("case_id"),
                        "question_pair_id": latest.get("question_pair_id"),
                        "track": latest.get("track"),
                        "mode": latest.get("mode"),
                        "run_status": latest.get("run_status"),
                        "endpoint_calls": [
                            {
                                "endpoint": endpoint,
                                "status": trace.get("status"),
                                "attempt": trace.get("attempts"),
                                "latency_ms": trace.get("elapsed_ms"),
                                "http_status": trace.get("status_code"),
                            }
                            for endpoint, trace in (
                                ("/query/data", latest.get("retrieval")),
                                ("/query", latest.get("answer")),
                            )
                            if isinstance(trace, Mapping)
                        ],
                    }
                    if latest is not None
                    else None
                ),
            }
        )

    emit_progress("running")
    records: list[dict[str, Any]] = []
    if plan:
        with ThreadPoolExecutor(max_workers=active_config.concurrency, thread_name_prefix="rag-eval") as executor:
            futures = {executor.submit(execute, item): index for index, item in enumerate(plan)}
            completed_by_index: dict[int, dict[str, Any]] = {}
            pending = set(futures)
            while pending:
                done, pending = wait(
                    pending,
                    timeout=active_config.heartbeat_interval_seconds,
                    return_when=FIRST_COMPLETED,
                )
                if not done:
                    emit_progress("running", heartbeat=True)
                    continue
                for future in done:
                    record = future.result()
                    completed_by_index[futures[future]] = record
                    completed_records.append(record)
                    emit_progress("running", record)
            records = [completed_by_index[index] for index in range(len(plan))]
    records.extend(invalid_records)
    emit_progress("completed")
    return BenchmarkRun(records=tuple(records), summary=summarize_run(records))


def summarize_run(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    records_list = [record for record in records if isinstance(record, Mapping)]
    status_counts = Counter(str(record.get("run_status", "unknown")) for record in records_list)
    error_counts: Counter[str] = Counter()
    for record in records_list:
        for error in record.get("errors", []):
            if isinstance(error, Mapping):
                error_counts[str(error.get("type", "unknown"))] += 1
    return {
        "schema_version": 1,
        "total_case_mode_runs": len(records_list),
        "success_count": status_counts.get("success", 0),
        "partial_count": status_counts.get("partial", 0),
        "failed_count": status_counts.get("failed", 0),
        "complete": not status_counts.get("partial") and not status_counts.get("failed"),
        "status_counts": dict(sorted(status_counts.items())),
        "error_counts": dict(sorted(error_counts.items())),
    }


def _write_jsonl(path: Path, records: Iterable[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")


def write_run_artifacts(
    run: BenchmarkRun,
    output_dir: str | Path,
    *,
    run_manifest: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Persist lossless raw, retrieval, and answer artifacts for re-scoring."""

    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    raw_path = root / "raw_qa.jsonl"
    retrieval_path = root / "retrieval_results.jsonl"
    answer_path = root / "answer_results.jsonl"
    summary_path = root / "run_summary.json"
    _write_jsonl(raw_path, run.records)
    retrieval_records = []
    answer_records = []
    for record in run.records:
        common = {
            key: record.get(key)
            for key in ("schema_version", "case_id", "question_pair_id", "track", "suite", "question", "mode", "mode_order", "run_status", "answer_contract")
        }
        retrieval_records.append({"record_type": "retrieval_result", **common, "retrieval": record.get("retrieval")})
        answer_records.append({"record_type": "answer_result", **common, "answer": record.get("answer")})
    _write_jsonl(retrieval_path, retrieval_records)
    _write_jsonl(answer_path, answer_records)
    summary_path.write_text(json.dumps(run.summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    paths = {
        "raw_qa": raw_path,
        "retrieval_results": retrieval_path,
        "answer_results": answer_path,
        "run_summary": summary_path,
    }
    if run_manifest is not None:
        manifest_path = root / "run_manifest.json"
        manifest = dict(run_manifest)
        manifest["run_summary"] = run.summary
        manifest["artifacts"] = {key: path.name for key, path in paths.items()}
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths["run_manifest"] = manifest_path
    return {key: str(path) for key, path in paths.items()}


__all__ = [
    "ANSWER_CONTRACT_VERSION",
    "ANSWER_RESPONSE_TYPE",
    "BenchmarkRun",
    "DEFAULT_MODES_BY_SUITE",
    "RunnerConfig",
    "answer_contract_metadata",
    "answer_contract_template_sha256",
    "build_answer_request_payload",
    "build_answer_user_prompt",
    "counterbalanced_modes",
    "modes_for_case",
    "parse_answer_payload",
    "run_cases",
    "summarize_run",
    "write_run_artifacts",
]
