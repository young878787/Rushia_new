"""Lossless artifact writing and concise human-facing RAG score reports."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .scoring import score_records


def write_lossless_json(path: str | Path, value: Any) -> Path:
    """Write Unicode JSON without shortening raw fields or replacing newlines."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
    return target


def write_lossless_jsonl(path: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    """Write every input row verbatim as JSON values; no preview/truncation path."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            json.dump(row, handle, ensure_ascii=False, allow_nan=False)
            handle.write("\n")
    return target


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    """Load a JSONL artifact exactly enough to re-score it without a live run."""

    source = Path(path)
    rows: list[dict[str, Any]] = []
    with source.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL at {source}:{line_number}") from exc
            if not isinstance(value, dict):
                raise ValueError(f"JSONL row at {source}:{line_number} must be an object")
            rows.append(value)
    return rows


def _metric_text(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.4f}"


def _summary_metrics(summary: Mapping[str, Any], variant: str) -> Mapping[str, Any] | None:
    answer = summary.get("answer")
    if not isinstance(answer, Mapping):
        return None
    value = answer.get(variant)
    if not isinstance(value, Mapping) or value.get("status") != "scorable":
        return None
    return value


def render_summary_markdown(summary: Mapping[str, Any]) -> str:
    """Render only aggregate status/metrics; raw records remain in JSONL artifacts."""

    conditional = _summary_metrics(summary, "conditional")
    effective = _summary_metrics(summary, "effective")
    lines = ["# LightRAG RAG benchmark summary", ""]
    lines.append(f"- Case results: {summary.get('case_result_count', 0)}")
    if isinstance(summary.get("evaluation_scope"), str):
        lines.append(f"- Evaluation scope: `{summary['evaluation_scope']}`")
    lines.append(
        "- Answer scoreability: "
        f"`{summary.get('scoreability', {}).get('answer', {}).get('status', 'not_scorable')}`"
    )
    answer_contract = summary.get("answer_contract")
    if isinstance(answer_contract, Mapping):
        lines.append(
            "- Answer contract: "
            f"`{answer_contract.get('status', 'not_scorable')}`"
            + (
                f" ({answer_contract.get('reason')})"
                if answer_contract.get("reason")
                else ""
            )
        )
    lines.append(
        "- Evidence scoreability: "
        f"`{summary.get('scoreability', {}).get('evidence', {}).get('status', 'not_scorable')}`"
    )
    lines.append(
        "- Readiness: "
        f"`{summary.get('readiness', {}).get('status', 'not_scorable')}`"
    )
    lines.extend(["", "## Answer metrics", "", "| Metric | Conditional | Effective |", "|---|---:|---:|"])
    for metric in ("precision", "recall", "f1"):
        conditional_value = conditional.get("micro", {}).get(metric) if conditional else None
        effective_value = effective.get("micro", {}).get(metric) if effective else None
        lines.append(
            f"| {metric} | {_metric_text(conditional_value)} | {_metric_text(effective_value)} |"
        )

    endpoints = summary.get("endpoint_status")
    if isinstance(endpoints, Mapping):
        lines.extend(["", "## Endpoint and answer-contract gates", ""])
        for endpoint in ("retrieval", "answer"):
            value = endpoints.get(endpoint)
            if isinstance(value, Mapping):
                lines.append(
                    f"- {endpoint}: `{value.get('success', 0)}/{value.get('total', 0)}` endpoint success"
                )
        if isinstance(answer_contract, Mapping):
            lines.append(
                "- Answer parse success: "
                f"`{answer_contract.get('parse_success', 0)}/{answer_contract.get('total', 0)}`"
            )
            lines.append(
                "- Answer schema success: "
                f"`{answer_contract.get('schema_success', 0)}/{answer_contract.get('total', 0)}`"
            )

    evidence = summary.get("evidence")
    if isinstance(evidence, Mapping):
        lines.extend(["", "## Evidence", ""])
        if evidence.get("status") == "scorable" and isinstance(evidence.get("overall"), Mapping):
            overall = evidence["overall"]
            lines.append(
                "- Evidence F1: "
                f"`{_metric_text(overall.get('evidence_f1'))}`; gold retrieval Recall@K: "
                f"`{_metric_text(overall.get('gold_retrieval_recall_at_k'))}`"
            )
        else:
            lines.append(f"- not_scorable: `{evidence.get('reason', 'unknown')}`")

    lifts = summary.get("mode_lift")
    if isinstance(lifts, Sequence) and not isinstance(lifts, (str, bytes)):
        lines.extend(["", "## Mode lift", "", "| Track | Suite | Comparison | Effective F1 lift | Status | Reason |", "|---|---|---|---:|---|---|"])
        for lift in lifts:
            if not isinstance(lift, Mapping):
                continue
            lines.append(
                "| {track} | {suite} | {comparison} | {value} | {status} | {reason} |".format(
                    track=lift.get("track", "unknown"),
                    suite=lift.get("suite", "unknown"),
                    comparison=lift.get("comparison_mode", "n/a"),
                    value=_metric_text(lift.get("mode_lift")),
                    status=lift.get("status", "not_scorable"),
                    reason=lift.get("reason") or "",
                )
            )

    taxonomy = summary.get("error_taxonomy")
    if isinstance(taxonomy, Mapping):
        lines.extend(["", "## Error taxonomy", ""])
        counts = taxonomy.get("counts")
        if isinstance(counts, Mapping) and counts:
            for error_type, count in counts.items():
                lines.append(f"- `{error_type}`: {count}")
            categories = taxonomy.get("categories")
            if isinstance(categories, Mapping) and categories:
                lines.append("- categories: " + ", ".join(f"`{name}`={count}" for name, count in categories.items()))
        else:
            lines.append("- none")

    readiness = summary.get("readiness")
    if isinstance(readiness, Mapping):
        lines.extend(["", "## Readiness", ""])
        if readiness.get("status") == "scorable":
            lines.append(f"- Index: `{_metric_text(readiness.get('index'))}`")
        else:
            reasons = ", ".join(str(value) for value in readiness.get("reason_codes", []))
            lines.append(f"- not_scorable: `{reasons or 'unknown'}`")

    lines.extend(
        [
            "",
            "Raw requests/responses and parsed payloads are preserved losslessly in `raw_qa.jsonl`; "
            "per-case deterministic counts are in `score_results.jsonl`.",
            "",
        ]
    )
    return "\n".join(lines)


def load_and_rescore(run_dir: str | Path) -> dict[str, Any]:
    """Recalculate a summary solely from persisted raw artifacts."""

    root = Path(run_dir)
    return score_records(read_jsonl(root / "raw_qa.jsonl"))


def write_run_reports(
    run_dir: str | Path,
    *,
    raw_records: Iterable[Mapping[str, Any]] | None = None,
    score_results: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist raw/scored artifacts and produce ``summary.json`` plus Markdown.

    ``score_results`` is accepted for callers that have already scored records,
    but the canonical report always re-scores the persisted raw records.  This
    catches stale or manually edited scores and proves reports need no live RAG
    server to be regenerated.
    """

    root = Path(run_dir)
    root.mkdir(parents=True, exist_ok=True)
    raw_path = root / "raw_qa.jsonl"
    if raw_records is None:
        rows = read_jsonl(raw_path)
    else:
        rows = [dict(row) for row in raw_records]
        write_lossless_jsonl(raw_path, rows)

    summary = score_records(rows)
    manifest_path = root / "run_manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = None
        if isinstance(manifest, Mapping) and isinstance(manifest.get("evaluation_scope"), str):
            summary["evaluation_scope"] = manifest["evaluation_scope"]
    computed_scores = summary.get("score_results", [])
    # Do not trust caller-provided scores as a report truth source.  Keeping the
    # parameter lets the runner stream work while this function remains a pure
    # persisted-artifact verifier.
    if score_results is not None:
        list(score_results)
    write_lossless_jsonl(root / "score_results.jsonl", computed_scores)
    write_lossless_json(root / "summary.json", summary)
    markdown_path = root / "summary.md"
    markdown_path.write_text(render_summary_markdown(summary), encoding="utf-8", newline="\n")
    return summary


# Friendly aliases for CLI integration.
report_run = write_run_reports
rescore_run = load_and_rescore
