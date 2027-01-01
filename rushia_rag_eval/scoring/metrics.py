"""Aggregate score, mode-lift and endpoint summaries."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .slots import _metrics, _sum_counts

_GRAPH_ASSISTED_MODE_BY_SUITE = {
    "source_local": "mix",
    "global_cross_source": "global",
}


def _aggregate_variant(
    score_results: Sequence[Mapping[str, Any]],
    *,
    effective: bool,
) -> dict[str, Any]:
    if effective:
        selected = list(score_results)
        count_key = "effective_counts"
        metric_key = "effective_metrics"
    else:
        selected = [
            result
            for result in score_results
            if result.get("scoreability", {}).get("status") == "scorable"
        ]
        count_key = "conditional_counts"
        metric_key = "conditional_metrics"
    if not selected:
        return {
            "status": "not_scorable",
            "reason": "no_scorable_results",
            "case_count": 0,
            "counts": {"tp": 0, "fp": 0, "fn": 0},
            "micro": None,
            "macro": None,
            "macro_unit": "case",
        }

    counts = _sum_counts(
        result.get(count_key, {}) if isinstance(result.get(count_key), Mapping) else {}
        for result in selected
    )
    micro = _metrics(counts)
    metric_rows = [
        result.get(metric_key)
        for result in selected
        if isinstance(result.get(metric_key), Mapping)
    ]
    macro = {
        key: sum(float(row[key]) for row in metric_rows) / len(metric_rows)
        for key in ("precision", "recall", "f1")
    }
    return {
        "status": "scorable",
        "reason": None,
        "case_count": len(selected),
        "counts": counts,
        "micro": micro,
        "macro": macro,
        "macro_unit": "case",
    }


def aggregate_score_results(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate persisted per-case scores into conditional/effective metrics."""

    results = list(score_results)
    return {
        "conditional": _aggregate_variant(results, effective=False),
        "effective": _aggregate_variant(results, effective=True),
    }


def _group_key(record: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(record.get("track", "unknown")),
        str(record.get("suite", "unknown")),
        str(record.get("mode", "unknown")),
    )


def _group_summaries(score_results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for result in score_results:
        grouped[_group_key(result)].append(result)
    summaries: list[dict[str, Any]] = []
    for (track, suite, mode), results in sorted(grouped.items()):
        summaries.append(
            {
                "track": track,
                "suite": suite,
                "mode": mode,
                "answer": aggregate_score_results(results),
            }
        )
    return summaries


def calculate_mode_lift(score_results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compute paired graph-assisted minus naive *effective* F1 by suite/track."""

    grouped: dict[tuple[str, str], dict[str, list[Mapping[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for result in score_results:
        track, suite, mode = _group_key(result)
        grouped[(track, suite)][mode].append(result)

    lifts: list[dict[str, Any]] = []
    for (track, suite), by_mode in sorted(grouped.items()):
        comparison_mode = _GRAPH_ASSISTED_MODE_BY_SUITE.get(suite)
        base = by_mode.get("naive", [])
        comparison = by_mode.get(comparison_mode, []) if comparison_mode else []
        item: dict[str, Any] = {
            "track": track,
            "suite": suite,
            "baseline_mode": "naive",
            "comparison_mode": comparison_mode,
            "metric": "effective_f1",
            "status": "not_scorable",
            "reason": None,
            "paired_case_count": 0,
            "baseline_effective_f1": None,
            "comparison_effective_f1": None,
            "mode_lift": None,
            "baseline_answer_contract": None,
            "comparison_answer_contract": None,
        }
        if comparison_mode is None:
            item["reason"] = "suite_has_no_primary_graph_assisted_mode"
            lifts.append(item)
            continue
        if not base or not comparison:
            item["reason"] = "missing_required_mode"
            lifts.append(item)
            continue

        def as_case_map(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]] | None:
            mapped: dict[str, Mapping[str, Any]] = {}
            for row in rows:
                case_id = row.get("case_id")
                if not isinstance(case_id, str) or not case_id:
                    return None
                if case_id in mapped:
                    return None
                mapped[case_id] = row
            return mapped

        base_map = as_case_map(base)
        comparison_map = as_case_map(comparison)
        if base_map is None or comparison_map is None:
            item["reason"] = "missing_or_duplicate_case_id"
            lifts.append(item)
            continue
        shared = sorted(set(base_map).intersection(comparison_map))
        if not shared:
            item["reason"] = "no_paired_case_results"
            lifts.append(item)
            continue
        base_contract = _answer_contract_summary([base_map[case_id] for case_id in shared])
        comparison_contract = _answer_contract_summary(
            [comparison_map[case_id] for case_id in shared]
        )
        item["paired_case_count"] = len(shared)
        item["baseline_answer_contract"] = base_contract
        item["comparison_answer_contract"] = comparison_contract
        if base_contract["status"] != "passed" or comparison_contract["status"] != "passed":
            item["reason"] = "answer_contract_failure"
            lifts.append(item)
            continue
        base_summary = aggregate_score_results([base_map[case_id] for case_id in shared])
        comparison_summary = aggregate_score_results(
            [comparison_map[case_id] for case_id in shared]
        )
        baseline_f1 = base_summary["effective"]["micro"]["f1"]
        comparison_f1 = comparison_summary["effective"]["micro"]["f1"]
        item.update(
            {
                "status": "scorable",
                "baseline_effective_f1": baseline_f1,
                "comparison_effective_f1": comparison_f1,
                "mode_lift": comparison_f1 - baseline_f1,
            }
        )
        lifts.append(item)
    return lifts


def _error_taxonomy(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    for result in score_results:
        error = result.get("error")
        if isinstance(error, Mapping):
            counts[str(error.get("type", "runtime_error"))] += 1
            category = error.get("source_category")
            if isinstance(category, str) and category:
                categories[category] += 1
    return {
        "total": sum(counts.values()),
        "counts": dict(sorted(counts.items())),
        "categories": dict(sorted(categories.items())),
    }


def _answer_scoreability(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total = len(score_results)
    scorable = sum(
        result.get("scoreability", {}).get("status") == "scorable"
        for result in score_results
    )
    if not total or not scorable:
        status = "not_scorable"
    elif scorable == total:
        status = "scorable"
    else:
        status = "partial"
    return {"status": status, "total": total, "scorable": scorable, "not_scorable": total - scorable}


def _answer_contract_summary(score_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Separate endpoint/format/schema availability from semantic F1."""

    total = len(score_results)
    scorable = sum(
        result.get("scoreability", {}).get("status") == "scorable"
        for result in score_results
    )
    error_types = Counter(
        str(error.get("type", "runtime_error"))
        for result in score_results
        for error in [result.get("error")]
        if isinstance(error, Mapping)
    )
    parse_errors = error_types.get("parse_error", 0)
    schema_errors = error_types.get("schema_error", 0)
    if not total:
        status = "not_scorable"
        reason = "no_case_results"
    elif scorable == total:
        status = "passed"
        reason = None
    elif scorable == 0 and parse_errors + schema_errors == total:
        status = "failed"
        reason = "answer_contract_failure"
    else:
        status = "partial"
        reason = "one_or_more_answer_contract_failures"
    return {
        "status": status,
        "reason": reason,
        "total": total,
        "parse_success": total - parse_errors,
        "schema_success": scorable,
        "format_error": parse_errors,
        "schema_error": schema_errors,
    }


def _endpoint_summary(raw_records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Reconcile persisted transport traces without inferring semantic quality."""

    result: dict[str, Any] = {}
    for field in ("retrieval", "answer"):
        statuses: Counter[str] = Counter()
        for record in raw_records:
            trace = record.get(field)
            if isinstance(trace, Mapping):
                statuses[str(trace.get("status", "unknown"))] += 1
        total = sum(statuses.values())
        result[field] = {
            "total": total,
            "success": statuses.get("success", 0),
            "error": statuses.get("error", 0),
            "status_counts": dict(sorted(statuses.items())),
        }
    return result
