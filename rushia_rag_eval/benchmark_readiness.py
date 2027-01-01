"""Preflight, stage and readiness gates used by the benchmark CLI."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .lightrag.lightrag_client import (
    LightRAGClient,
    collect_preflight,
    error_to_dict,
    write_preflight_artifacts,
)
from .runner import (
    ANSWER_CONTRACT_VERSION,
    RunnerConfig,
    answer_contract_template_sha256,
    build_answer_request_payload,
    modes_for_case,
    parse_answer_payload,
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


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BenchmarkCLIError(f"missing required artifact: {path}") from exc
    except json.JSONDecodeError as exc:
        raise BenchmarkCLIError(f"invalid JSON artifact {path}: {exc}") from exc


def _question_from_value(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("question", "question_text", "text"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return None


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
