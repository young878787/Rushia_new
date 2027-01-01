"""Evidence metrics and readiness gates."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .metrics import (
    _GRAPH_ASSISTED_MODE_BY_SUITE,
    _group_key,
    _group_summaries,
    aggregate_score_results,
)
from .records import _declared_error
from .slots import _metrics, _sum_counts


def _explicit_ids(value: Any) -> list[str]:
    """Read identifiers only from declared ID fields; never parse prose/text."""

    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        for key in (
            "evidence_id",
            "reference_id",
            "source_id",
            "document_id",
            "chunk_id",
            "id",
        ):
            if key in value:
                return _explicit_ids(value[key])
        return []
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        result: list[str] = []
        for item in value:
            result.extend(_explicit_ids(item))
        return result
    return []


def _ids_from_container(container: Mapping[str, Any], keys: Sequence[str]) -> list[str] | None:
    for key in keys:
        if key in container:
            return _explicit_ids(container[key])
    return None


def _crosswalk_passed(record: Mapping[str, Any]) -> bool:
    crosswalk = record.get("crosswalk")
    if isinstance(crosswalk, Mapping):
        return crosswalk.get("status") == "passed"
    return record.get("crosswalk_status") == "passed"


def _gold_live_evidence_ids(record: Mapping[str, Any]) -> list[str] | None:
    """Resolve frozen source evidence to exact live handles through crosswalk.

    The source-side ``gold_evidence`` object remains untouched.  When runtime
    crosswalk records exist, only their explicit ``matched_handles`` are valid
    retrieval/citation targets; no filename or text similarity fallback occurs.
    Synthetic artifacts that intentionally omit a crosswalk record may use
    explicitly supplied evidence IDs directly.
    """

    crosswalk = record.get("crosswalk")
    if isinstance(crosswalk, Mapping) and "records" in crosswalk:
        records = crosswalk.get("records")
        if isinstance(records, (str, bytes)) or not isinstance(records, Sequence) or not records:
            return None
        handles: list[str] = []
        for item in records:
            if not isinstance(item, Mapping) or item.get("status") != "matched":
                return None
            values = item.get("matched_handles")
            if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
                return None
            explicit = _explicit_ids(values)
            if not explicit:
                return None
            handles.extend(explicit)
        return handles
    return _explicit_ids(record.get("gold_evidence"))


def _evidence_group_metrics(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not records:
        return {"status": "not_scorable", "reason": "no_records"}
    if not all(_crosswalk_passed(record) for record in records):
        return {"status": "not_scorable", "reason": "crosswalk_not_passed"}
    if any(_declared_error(record) is not None for record in records):
        return {"status": "not_scorable", "reason": "runtime_or_endpoint_error"}

    evidence_counts = {"tp": 0, "fp": 0, "fn": 0}
    retrieval_tp = 0
    retrieval_gold = 0
    fully_covered_cases = 0
    for record in records:
        gold_ids = _gold_live_evidence_ids(record)
        if not gold_ids:
            return {"status": "not_scorable", "reason": "missing_crosswalk_live_evidence_ids"}
        gold = set(gold_ids)

        retrieval = record.get("retrieval")
        answer = record.get("answer")
        if not isinstance(retrieval, Mapping) or not isinstance(answer, Mapping):
            return {"status": "not_scorable", "reason": "missing_endpoint_artifact"}
        retrieval_ids = _ids_from_container(
            retrieval,
            ("references", "evidence_ids", "document_ids", "chunks", "results"),
        )
        citation_ids = _ids_from_container(
            answer,
            ("references", "reference_ids", "citation_ids"),
        )
        if retrieval_ids is None or citation_ids is None:
            return {"status": "not_scorable", "reason": "missing_explicit_evidence_ids"}

        retrieved = set(retrieval_ids)
        cited = set(citation_ids)
        retrieval_matches = gold.intersection(retrieved)
        citation_matches = gold.intersection(cited)
        retrieval_tp += len(retrieval_matches)
        retrieval_gold += len(gold)
        fully_covered_cases += int(gold.issubset(retrieved))
        evidence_counts["tp"] += len(citation_matches)
        evidence_counts["fp"] += len(cited - gold)
        evidence_counts["fn"] += len(gold - cited)

    evidence = _metrics(evidence_counts)
    return {
        "status": "scorable",
        "reason": None,
        "case_count": len(records),
        "evidence_counts": evidence_counts,
        "evidence_precision": evidence["precision"],
        "evidence_recall": evidence["recall"],
        "evidence_f1": evidence["f1"],
        "gold_retrieval_recall_at_k": retrieval_tp / retrieval_gold if retrieval_gold else 0.0,
        "gold_evidence_coverage": fully_covered_cases / len(records),
        "citation_alignment_rate": evidence["precision"],
        "_retrieval_tp": retrieval_tp,
        "_retrieval_gold": retrieval_gold,
        "_covered_cases": fully_covered_cases,
    }


def compute_evidence_metrics(raw_records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute evidence metrics only where the strict crosswalk gate passed."""

    records = list(raw_records)
    grouped: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        grouped[_group_key(record)].append(record)
    if not grouped:
        return {"status": "not_scorable", "reason": "no_records", "groups": [], "overall": None}

    groups: list[dict[str, Any]] = []
    for key, rows in sorted(grouped.items()):
        track, suite, mode = key
        result = _evidence_group_metrics(rows)
        groups.append({"track": track, "suite": suite, "mode": mode, **result})
    scorable = [item for item in groups if item["status"] == "scorable"]
    if len(scorable) != len(groups):
        return {
            "status": "not_scorable",
            "reason": "one_or_more_groups_not_scorable",
            "groups": groups,
            "overall": None,
        }

    counts = _sum_counts(item["evidence_counts"] for item in scorable)
    metrics = _metrics(counts)
    retrieval_tp = sum(int(item["_retrieval_tp"]) for item in scorable)
    retrieval_gold = sum(int(item["_retrieval_gold"]) for item in scorable)
    covered = sum(int(item["_covered_cases"]) for item in scorable)
    case_count = sum(int(item["case_count"]) for item in scorable)
    overall = {
        "status": "scorable",
        "reason": None,
        "case_count": case_count,
        "evidence_counts": counts,
        "evidence_precision": metrics["precision"],
        "evidence_recall": metrics["recall"],
        "evidence_f1": metrics["f1"],
        "gold_retrieval_recall_at_k": retrieval_tp / retrieval_gold if retrieval_gold else 0.0,
        "gold_evidence_coverage": covered / case_count if case_count else 0.0,
        "citation_alignment_rate": metrics["precision"],
    }
    return {"status": "scorable", "reason": None, "groups": groups, "overall": overall}


def _summary_by_group(
    group_summaries: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    return {
        (str(item["track"]), str(item["suite"]), str(item["mode"])): item
        for item in group_summaries
    }


def _evidence_by_group(
    evidence: Mapping[str, Any],
) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    groups = evidence.get("groups", [])
    if not isinstance(groups, Sequence):
        return {}
    return {
        (str(item["track"]), str(item["suite"]), str(item["mode"])): item
        for item in groups
        if isinstance(item, Mapping)
    }


def calculate_readiness(
    score_results: Sequence[Mapping[str, Any]],
    evidence_metrics: Mapping[str, Any],
) -> dict[str, Any]:
    """Calculate the readiness index only for a fully scorable 60-pair run."""

    results = list(score_results)
    pair_ids = {
        str(result["question_pair_id"])
        for result in results
        if isinstance(result.get("question_pair_id"), str) and result["question_pair_id"]
    }
    group_summaries = _group_summaries(results)
    group_map = _summary_by_group(group_summaries)
    evidence_map = _evidence_by_group(evidence_metrics)

    track_names = sorted({str(result.get("track", "unknown")) for result in results})
    components: dict[str, dict[str, Any]] = {}
    graph_answer_results: list[Mapping[str, Any]] = []
    graph_evidence_groups: list[Mapping[str, Any]] = []
    global_answer_results: list[Mapping[str, Any]] = []

    for track in track_names:
        for suite, mode in _GRAPH_ASSISTED_MODE_BY_SUITE.items():
            group = group_map.get((track, suite, mode))
            evidence_group = evidence_map.get((track, suite, mode))
            if group is None or group["answer"]["effective"]["status"] != "scorable":
                continue
            graph_answer_results.extend(
                [
                    result
                    for result in results
                    if _group_key(result) == (track, suite, mode)
                ]
            )
            if suite == "global_cross_source":
                global_answer_results.extend(
                    [
                        result
                        for result in results
                        if _group_key(result) == (track, suite, mode)
                    ]
                )
            if evidence_group is not None and evidence_group.get("status") == "scorable":
                graph_evidence_groups.append(evidence_group)

    expected_graph_group_count = len(track_names) * len(_GRAPH_ASSISTED_MODE_BY_SUITE)
    actual_graph_group_count = len(
        {
            _group_key(result)
            for result in graph_answer_results
        }
    )
    if actual_graph_group_count == expected_graph_group_count and graph_answer_results:
        graph_answer = aggregate_score_results(graph_answer_results)["effective"]
        components["graph_assisted_effective_answer_f1"] = {
            "status": "scorable",
            "value": graph_answer["micro"]["f1"],
        }
    else:
        components["graph_assisted_effective_answer_f1"] = {
            "status": "not_scorable",
            "value": None,
        }

    if len(graph_evidence_groups) == expected_graph_group_count and graph_evidence_groups:
        evidence_counts = _sum_counts(
            group["evidence_counts"] for group in graph_evidence_groups
        )
        evidence_stats = _metrics(evidence_counts)
        retrieval_tp = sum(int(group["_retrieval_tp"]) for group in graph_evidence_groups)
        retrieval_gold = sum(
            int(group["_retrieval_gold"]) for group in graph_evidence_groups
        )
        components["graph_assisted_effective_evidence_f1"] = {
            "status": "scorable",
            "value": evidence_stats["f1"],
        }
        components["gold_retrieval_recall_at_k"] = {
            "status": "scorable",
            "value": retrieval_tp / retrieval_gold if retrieval_gold else 0.0,
        }
    else:
        components["graph_assisted_effective_evidence_f1"] = {
            "status": "not_scorable",
            "value": None,
        }
        components["gold_retrieval_recall_at_k"] = {
            "status": "not_scorable",
            "value": None,
        }

    expected_global_group_count = len(track_names)
    actual_global_group_count = len(
        {_group_key(result) for result in global_answer_results}
    )
    if actual_global_group_count == expected_global_group_count and global_answer_results:
        global_answer = aggregate_score_results(global_answer_results)["effective"]
        components["global_cross_source_effective_answer_f1"] = {
            "status": "scorable",
            "value": global_answer["micro"]["f1"],
        }
    else:
        components["global_cross_source_effective_answer_f1"] = {
            "status": "not_scorable",
            "value": None,
        }

    reasons: list[str] = []
    if len(pair_ids) != 60:
        reasons.append("requires_exactly_60_pairs")
    if not components or any(value["status"] != "scorable" for value in components.values()):
        reasons.append("required_component_not_scorable")
    if reasons:
        return {
            "status": "not_scorable",
            "reason_codes": reasons,
            "pair_count": len(pair_ids),
            "components": components,
            "index": None,
        }

    index = (
        0.35 * components["graph_assisted_effective_answer_f1"]["value"]
        + 0.25 * components["graph_assisted_effective_evidence_f1"]["value"]
        + 0.20 * components["gold_retrieval_recall_at_k"]["value"]
        + 0.20 * components["global_cross_source_effective_answer_f1"]["value"]
    )
    return {
        "status": "scorable",
        "reason_codes": [],
        "pair_count": len(pair_ids),
        "components": components,
        "index": index,
    }
