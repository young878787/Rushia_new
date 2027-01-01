"""Sync Rushia memory artifacts into a local LightRAG server.

The source of truth remains data/memory/index/*.json. This script only creates
read-model documents for LightRAG and can reset LightRAG before re-importing.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rushia_memory.schemas.constants import ENTITY_ALIAS_TO_ID, ENTITY_METADATA


DEFAULT_BASE_URL = "http://127.0.0.1:9621"
DEFAULT_OUTPUT = Path("reports/lightrag_import/memory_docs_payload.json")
VALIDATE_TIMEOUT_SECONDS = 600
RUSHIA_ENTITY_ID = "uruha_rushia"
RUSHIA_CANONICAL_DISPLAY_NAME = str(ENTITY_METADATA[RUSHIA_ENTITY_ID]["display_name_zh"])
RUSHIA_DISPLAY_ALIASES = tuple(
    sorted(
        (alias for alias, entity_id in ENTITY_ALIAS_TO_ID.items() if entity_id == RUSHIA_ENTITY_ID),
        key=len,
        reverse=True,
    )
)
RUSHIA_ALIAS_PATTERN = re.compile("|".join(re.escape(alias) for alias in RUSHIA_DISPLAY_ALIASES))


class ProjectionBlocked(RuntimeError):
    """Raised before any mutation when the projection contract is not met."""


@dataclass(frozen=True)
class Projection:
    payload: dict[str, Any]
    summary: dict[str, Any]


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def first_existing_list(payload: Any, *keys: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _has_evidence(item: dict[str, Any]) -> bool:
    return bool(item.get("atomic_note_ids") or item.get("source_paths") or item.get("evidence_refs"))


def _memory_text(item: dict[str, Any]) -> str:
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary_zh_tw") or item.get("summary") or "").strip()
    return _canonicalize_projection_text("\n".join(part for part in (title, summary) if part))


def _canonicalize_projection_text(text: str) -> str:
    return RUSHIA_ALIAS_PATTERN.sub(RUSHIA_CANONICAL_DISPLAY_NAME, text)


def _supporting_documents(index_dir: Path) -> tuple[list[tuple[str, str, str]], int]:
    documents: list[tuple[str, str, str]] = []
    candidate_count = 0

    triple_items = first_existing_list(read_json(index_dir / "kg_triples_preview.json"), "items", "triples")
    candidate_count += len(triple_items)
    for item in triple_items:
        if item.get("needs_review") is True:
            continue
        triple_id = str(item.get("triple_id") or "").strip()
        claim = _canonicalize_projection_text(str(item.get("claim_zh_tw") or "").strip())
        if triple_id and claim:
            documents.append(("triple", claim, f"data://triple/{triple_id}"))

    entity_items = first_existing_list(
        read_json(index_dir / "entity_index.json"), "entities", "entity_index", "items"
    )
    candidate_count += len(entity_items)
    for item in entity_items:
        entity_id = str(item.get("entity_id") or item.get("canonical_entity_id") or "").strip()
        display_name = str(
            item.get("display_name_zh") or item.get("display_name") or item.get("display_name_ja") or ""
        ).strip()
        display_name = _canonicalize_projection_text(display_name)
        if entity_id and display_name:
            documents.append(("entity", display_name, f"data://entity/{entity_id}"))

    event_items = first_existing_list(read_json(index_dir / "event_index.json"), "event_index", "events", "items")
    candidate_count += len(event_items)
    for item in event_items:
        if item.get("needs_review") is True:
            continue
        event_id = str(item.get("event_id") or "").strip()
        text = _memory_text(item)
        if event_id and text:
            documents.append(("event", text, f"data://event/{event_id}"))

    return documents, candidate_count


def build_projection(index_dir: Path, *, mode: str, poc_limit: int | None) -> Projection:
    if mode == "memory":
        memory_index = read_json(index_dir / "memory_index.json")
        # The v2 model index deliberately exposes only ``items``.  Do not fall
        # back to the legacy ``memory_index`` collection here: doing so would
        # silently put graph/review-era fields back on the default import path.
        memory_candidates = first_existing_list(memory_index, "items")
        if not memory_candidates:
            raise ProjectionBlocked("memory_index.items contains no memory documents")
        memory_selected = memory_candidates
    elif mode == "publish":
        view = read_json(index_dir / "graph_memory_publishable.json")
        memory_candidates = first_existing_list(view, "items")
        invalid = [item for item in memory_candidates if item.get("graph_publishable") is not True]
        if invalid:
            raise ProjectionBlocked("publishable view contains graph_publishable != true items")
        if not memory_candidates:
            blockers = view.get("graph_quality_blockers", []) if isinstance(view, dict) else []
            raise ProjectionBlocked(
                "publishable view is empty; "
                f"blockers={blockers}. "
                "Production publish remains blocked. To explicitly rebuild the local "
                "LightRAG PoC from reviewed, evidence-backed graph-ready memories, use "
                "--projection-mode poc. Add --poc-limit N only when a smaller sample is needed."
            )
        memory_selected = memory_candidates
    elif mode == "poc":
        if poc_limit is not None and poc_limit <= 0:
            raise ProjectionBlocked("--poc-limit must be positive when provided")
        memory_index = read_json(index_dir / "memory_index.json")
        memory_candidates = first_existing_list(memory_index, "memory_index", "items")
        memory_selected = [
            item
            for item in memory_candidates
            if item.get("graph_ready") is True
            and item.get("needs_review") is not True
            and _has_evidence(item)
        ]
        if not memory_selected:
            raise ProjectionBlocked("no graph-ready, reviewed, evidence-backed memories are eligible for PoC")
    else:
        raise ValueError(f"unsupported projection mode: {mode}")

    docs: list[tuple[str, str, str]] = []
    for item in memory_selected:
        memory_id = str(
            item.get("memory_id") if mode == "memory" else item.get("canonical_memory_id") or ""
        ).strip()
        text = _memory_text(item)
        if not memory_id or not text:
            identifier = "memory_id" if mode == "memory" else "canonical_memory_id"
            raise ProjectionBlocked(f"selected memory is missing {identifier} or natural-language text")
        docs.append(("memory", text, f"data://memory/{memory_id}"))

    supporting_candidate_count = 0
    if mode != "memory":
        supporting_docs, supporting_candidate_count = _supporting_documents(index_dir)
        docs.extend(supporting_docs)
    eligible_count = len(docs)
    if mode == "poc" and poc_limit is not None:
        docs = docs[:poc_limit]

    selected_by_type = {
        kind: sum(1 for doc_kind, _text, _source in docs if doc_kind == kind)
        for kind in ("memory", "triple", "entity", "event")
    }
    total_candidate_count = len(memory_candidates) + supporting_candidate_count

    payload = {
        "texts": [text for _kind, text, _source in docs],
        "file_sources": [source for _kind, _text, source in docs],
        "chunking": {
            "strategy": "recursive_character",
            "params": {
                "chunk_token_size": 1000,
            },
        },
    }
    return Projection(
        payload=payload,
        summary={
            "mode": mode,
            "selected": len(docs),
            "selected_by_type": selected_by_type,
            "eligible": eligible_count,
            "limit": poc_limit,
            "skipped": max(0, total_candidate_count - len(docs)),
            "blocked": max(0, total_candidate_count - eligible_count),
            "file_sources": payload["file_sources"],
        },
    )


def build_projection_from_args(args: argparse.Namespace) -> Projection:
    projection = build_projection(
        Path(args.index_dir),
        mode=args.projection_mode,
        poc_limit=args.poc_limit,
    )
    projection.payload["chunking"] = {
        "strategy": args.chunking_strategy,
        "params": {"chunk_token_size": args.chunk_token_size},
    }
    return projection


def api_url(base_url: str, path: str, api_key: str | None = None) -> str:
    url = base_url.rstrip("/") + path
    if not api_key:
        return url
    query = urllib.parse.urlencode({"api_key_header_value": api_key})
    return f"{url}?{query}"


def request_json(
    method: str,
    base_url: str,
    path: str,
    *,
    payload: Any | None = None,
    api_key: str | None = None,
    timeout: int = 60,
) -> Any:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(
        api_url(base_url, path, api_key),
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {method} {path}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot reach LightRAG at {base_url}: {exc}") from exc


def print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def run_validate(skip_validate: bool) -> None:
    if skip_validate:
        return
    try:
        result = subprocess.run(
            [sys.executable, "-m", "rushia_memory", "validate"],
            check=False,
            text=True,
            capture_output=True,
            timeout=VALIDATE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(f"rushia_memory validate did not finish within {VALIDATE_TIMEOUT_SECONDS}s") from exc
    if result.stdout.strip():
        print(result.stdout.strip())
    if result.returncode != 0:
        if result.stderr.strip():
            print(result.stderr.strip(), file=sys.stderr)
        raise SystemExit(result.returncode)


def command_export(args: argparse.Namespace) -> int:
    projection = build_projection_from_args(args)
    write_projection(args, projection)
    print(f"wrote {args.output} docs={len(projection.payload['texts'])}")
    return 0


def write_projection(args: argparse.Namespace, projection: Projection) -> None:
    output_path = Path(args.output)
    write_json(output_path, projection.payload)
    manifest_path = output_path.with_name(f"{output_path.stem}.manifest.json")
    write_json(manifest_path, projection.summary)
    print_json(projection.summary)


def import_projection(args: argparse.Namespace, projection: Projection) -> int:
    write_projection(args, projection)
    print(f"prepared {args.output} docs={len(projection.payload['texts'])}")
    if args.dry_run:
        print("dry-run: did not send documents to LightRAG")
        return 0
    response = request_json(
        "POST",
        args.base_url,
        "/documents/texts",
        payload=projection.payload,
        api_key=args.api_key,
        timeout=args.timeout,
    )
    print_json(response)
    if args.wait:
        wait_until_idle(args)
    return 0


def command_import(args: argparse.Namespace) -> int:
    run_validate(args.skip_validate)
    projection = build_projection_from_args(args)
    return import_projection(args, projection)


def command_reset(args: argparse.Namespace) -> int:
    if not args.yes:
        print("refusing to reset LightRAG without --yes", file=sys.stderr)
        return 2
    response = request_json(
        "DELETE",
        args.base_url,
        "/documents",
        api_key=args.api_key,
        timeout=args.timeout,
    )
    print_json(response)
    status = response.get("status") if isinstance(response, dict) else None
    if status not in ("success", "partial_success"):
        return 1
    if args.clear_cache:
        cache_response = request_json(
            "POST",
            args.base_url,
            "/documents/clear_cache",
            payload={},
            api_key=args.api_key,
            timeout=args.timeout,
        )
        print_json(cache_response)
    if args.wait:
        wait_until_idle(args)
    return 0


def command_refresh(args: argparse.Namespace) -> int:
    run_validate(args.skip_validate)
    projection = build_projection_from_args(args)
    if args.dry_run:
        return import_projection(args, projection)
    reset_code = command_reset(args)
    if reset_code != 0:
        return reset_code
    return import_projection(args, projection)


def command_status(args: argparse.Namespace) -> int:
    health = request_json("GET", args.base_url, "/health", api_key=args.api_key, timeout=args.timeout)
    counts = request_json(
        "GET",
        args.base_url,
        "/documents/status_counts",
        api_key=args.api_key,
        timeout=args.timeout,
    )
    pipeline = request_json(
        "GET",
        args.base_url,
        "/documents/pipeline_status",
        api_key=args.api_key,
        timeout=args.timeout,
    )
    print_json(
        {
            "health": {
                "status": health.get("status") if isinstance(health, dict) else health,
                "working_directory": health.get("working_directory") if isinstance(health, dict) else None,
                "input_directory": health.get("input_directory") if isinstance(health, dict) else None,
                "pipeline_busy": health.get("pipeline_busy") if isinstance(health, dict) else None,
                "pipeline_pending_enqueues": health.get("pipeline_pending_enqueues")
                if isinstance(health, dict)
                else None,
            },
            "status_counts": counts,
            "pipeline_status": pipeline,
        }
    )
    return 0


def wait_until_idle(args: argparse.Namespace) -> None:
    deadline = time.monotonic() + args.wait_timeout
    while True:
        pipeline = request_json(
            "GET",
            args.base_url,
            "/documents/pipeline_status",
            api_key=args.api_key,
            timeout=args.timeout,
        )
        busy = bool(pipeline.get("busy")) if isinstance(pipeline, dict) else False
        pending = int(pipeline.get("pending_enqueues") or 0) if isinstance(pipeline, dict) else 0
        latest = pipeline.get("latest_message", "") if isinstance(pipeline, dict) else ""
        print(f"pipeline busy={busy} pending_enqueues={pending} latest={latest}")
        if not busy and pending == 0:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"LightRAG pipeline did not become idle within {args.wait_timeout}s")
        # LightRAG 是外部伺服器，只提供狀態端點可輪詢；總時限由上面的 deadline（--wait-timeout）控制。
        # ast-grep-ignore: no-sleep-polling
        time.sleep(args.poll_interval)


def add_common_api_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="LightRAG API base URL")
    parser.add_argument("--api-key", default=None, help="Optional LightRAG API key query value")
    parser.add_argument("--timeout", type=int, default=120, help="HTTP timeout seconds")
    parser.add_argument("--wait", action="store_true", help="Poll pipeline status until idle")
    parser.add_argument("--wait-timeout", type=int, default=1800, help="Max seconds to wait for idle")
    parser.add_argument("--poll-interval", type=float, default=5.0, help="Pipeline polling interval seconds")


def add_payload_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--index-dir", default="data/memory/index", help="Path to data/memory index artifacts")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Where to write the generated payload")
    parser.add_argument(
        "--projection-mode",
        choices=("memory", "publish", "poc"),
        default="memory",
        help="memory imports only v2 memory_index.items; publish and poc are explicit graph-derived workflows",
    )
    parser.add_argument(
        "--poc-limit",
        type=int,
        default=None,
        help="Optional positive PoC document limit; omit to process all eligible artifact types",
    )
    parser.add_argument("--chunking-strategy", default="recursive_character", help="LightRAG chunking strategy")
    parser.add_argument("--chunk-token-size", type=int, default=1000, help="LightRAG chunk token size")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    export_parser = subparsers.add_parser("export", help="Build LightRAG JSON payload only")
    add_payload_args(export_parser)
    export_parser.set_defaults(func=command_export)

    import_parser = subparsers.add_parser("import", help="Import data/memory projection into LightRAG")
    add_common_api_args(import_parser)
    add_payload_args(import_parser)
    import_parser.add_argument("--dry-run", action="store_true", help="Build payload without API import")
    import_parser.add_argument("--skip-validate", action="store_true", help="Skip python -m rushia_memory validate")
    import_parser.set_defaults(func=command_import)

    reset_parser = subparsers.add_parser("reset", help="Clear all LightRAG documents/entities/relations")
    add_common_api_args(reset_parser)
    reset_parser.add_argument("--yes", action="store_true", help="Required for destructive reset")
    reset_parser.add_argument("--clear-cache", action="store_true", help="Also clear LightRAG LLM cache")
    reset_parser.set_defaults(func=command_reset)

    refresh_parser = subparsers.add_parser("refresh", help="Reset LightRAG, then import data/memory projection")
    add_common_api_args(refresh_parser)
    add_payload_args(refresh_parser)
    refresh_parser.add_argument("--yes", action="store_true", help="Required for destructive reset")
    refresh_parser.add_argument("--clear-cache", action="store_true", help="Also clear LightRAG LLM cache")
    refresh_parser.add_argument("--dry-run", action="store_true", help="Reset is skipped; only builds payload")
    refresh_parser.add_argument("--skip-validate", action="store_true", help="Skip python -m rushia_memory validate")
    refresh_parser.set_defaults(func=command_refresh)

    status_parser = subparsers.add_parser("status", help="Show LightRAG health and document status")
    add_common_api_args(status_parser)
    status_parser.set_defaults(func=command_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ProjectionBlocked as exc:
        print(f"projection blocked: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
