from __future__ import annotations

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from rushia_rag_eval.benchmark_cli import (
    _RunProgressSink,
    _full_baseline_review_status,
    build_parser,
    command_run,
    command_score,
    load_frozen_cases,
)
from rushia_rag_eval.lightrag.crosswalk import build_crosswalk
from rushia_rag_eval.execution_log import ExecutionLogSink
from rushia_rag_eval.lightrag.lightrag_client import (
    EndpointNotAllowedError,
    LightRAGClient,
    LightRAGHTTPError,
    OpenAPISchemaError,
    PreflightBlockedError,
    QueryContract,
    error_to_dict,
    preflight,
)
from rushia_rag_eval.runner import ClientResponse, RunnerConfig, parse_answer_payload, run_cases, write_run_artifacts
import rushia_rag_eval.runner as runner


def _openapi() -> dict[str, object]:
    fields = {
        "query": {"type": "string"},
        "mode": {"type": "string", "enum": ["naive", "mix", "global"]},
        "response_type": {"type": "string"},
        "top_k": {"type": "integer"},
        "chunk_top_k": {"type": "integer"},
        "max_total_tokens": {"type": "integer"},
        "include_references": {"type": "boolean"},
        "include_chunk_content": {"type": "boolean"},
        "stream": {"type": "boolean"},
        "user_prompt": {"type": "string"},
        "only_need_prompt": {"type": "boolean"},
    }
    return {"openapi": "3.1.0", "components": {"schemas": {"QueryRequest": {"type": "object", "required": ["query"], "properties": fields}}}}


class _FakeHTTPResponse:
    def __init__(self, payload: object, status: int = 200) -> None:
        self.status = status
        self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status


class _FakeOpener:
    def __init__(self, replies: dict[tuple[str, str], list[object]]) -> None:
        self.replies = {key: list(value) for key, value in replies.items()}
        self.calls: list[tuple[str, str, bytes | None]] = []

    def __call__(self, request: object, *, timeout: float) -> _FakeHTTPResponse:
        method = request.get_method()
        path = urlsplit(request.full_url).path
        self.calls.append((method, path, request.data))
        reply = self.replies[(method, path)].pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, tuple):
            payload, status = reply
            return _FakeHTTPResponse(payload, status)
        return _FakeHTTPResponse(reply)


class _QueryClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def query_data(self, payload: dict[str, object]) -> ClientResponse:
        self.calls.append(("data", dict(payload)))
        return ClientResponse("POST", "/query/data", 200, {"references": ["retrieval-ref"], "items": [1]}, 2.0)

    def query(self, payload: dict[str, object]) -> ClientResponse:
        self.calls.append(("answer", dict(payload)))
        if payload.get("only_need_prompt"):
            return ClientResponse(
                "POST",
                "/query",
                200,
                {"prompt": f"Context:\\n{payload['query']}\\n{payload['user_prompt']}"},
                1.0,
            )
        return ClientResponse(
            "POST",
            "/query",
            200,
            {"response": "```json\n{\"answers\": []}\n```", "references": ["answer-ref"]},
            3.0,
        )


class _BenchmarkClient(_QueryClient):
    def __init__(self) -> None:
        super().__init__()
        self.openapi = _openapi()
        self.query_contract = QueryContract(
            fields=frozenset(_openapi()["components"]["schemas"]["QueryRequest"]["properties"]),
            required_fields=frozenset({"query"}),
            modes=frozenset({"naive", "mix", "global"}),
        )

    def request(self, method: str, path: str, *, payload: object | None = None) -> ClientResponse:
        replies = {
            "/health": {"status": "healthy"},
            "/documents/pipeline_status": {"busy": False, "destructive_busy": False, "pending_enqueues": 0},
            "/documents/status_counts": {"processed": 1, "all": 1},
        }
        return ClientResponse(method, path, 200, replies[path], 1.0)

    def fetch_openapi(self) -> dict[str, object]:
        return self.openapi

    def document_inventory(self, *, page_size: int, max_pages: int) -> dict[str, object]:
        return {
            "schema_version": 1,
            "page_size": page_size,
            "reported_total": 1,
            "document_count": 1,
            "pages": [],
            "documents": [{"file_path": "data://triple/note-1"}],
        }

    def query(self, payload: dict[str, object]) -> ClientResponse:
        self.calls.append(("answer", dict(payload)))
        if payload.get("only_need_prompt"):
            return ClientResponse(
                "POST",
                "/query",
                200,
                {"prompt": f"Context:\\n{payload['query']}\\n{payload['user_prompt']}"},
                1.0,
            )
        return ClientResponse(
            "POST",
            "/query",
            200,
            {
                "answer_text": "none",
                "answers": [{"slot_id": "slot-1", "values": [], "reference_ids": []}],
                "references": ["data://triple/note-1"],
            },
            1.0,
        )


class RushiaRagEvalRuntimeTests(unittest.TestCase):
    def test_full_baseline_review_status_is_informational(self) -> None:
        cases = [
            {"question_pair_id": f"pair-{index:03d}"}
            for index in range(60)
        ]
        with TemporaryDirectory() as temp_dir:
            dataset_dir = Path(temp_dir)
            decisions_path = dataset_dir / "question_review_decisions.json"
            decisions_path.write_text(
                json.dumps({"decisions": [], "review_status": "skipped"}),
                encoding="utf-8",
            )
            status = _full_baseline_review_status(dataset_dir, cases)

        self.assertEqual(status["status"], "skipped")
        self.assertEqual(status["pair_count"], 60)
        self.assertEqual(status["decision_count"], 0)

    def test_client_rejects_mutation_and_public_openapi_escape(self) -> None:
        opener = _FakeOpener({})
        client = LightRAGClient("http://unit.test", opener=opener)

        with self.assertRaises(EndpointNotAllowedError):
            client.request("POST", "/documents/texts", payload={"texts": ["must not write"]})
        with self.assertRaises(EndpointNotAllowedError):
            client.request("DELETE", "/documents")
        with self.assertRaises(EndpointNotAllowedError):
            client.request("GET", "/openapi.json")

        self.assertEqual(opener.calls, [])

    def test_openapi_validation_and_error_redaction(self) -> None:
        opener = _FakeOpener(
            {
                ("GET", "/openapi.json"): [_openapi()],
                ("POST", "/query/data"): [({"api_key": "super-secret", "error": "super-secret"}, 500)],
            }
        )
        client = LightRAGClient("http://unit.test", api_key="super-secret", opener=opener)
        client.fetch_openapi()

        with self.assertRaises(OpenAPISchemaError):
            client.query({"query": "q", "mode": "unknown"})
        self.assertEqual([call[:2] for call in opener.calls], [("GET", "/openapi.json")])

        with self.assertRaises(LightRAGHTTPError) as raised:
            client.query_data({"query": "q", "mode": "naive"})
        artifact_error = error_to_dict(raised.exception, api_key="super-secret")
        self.assertNotIn("super-secret", json.dumps(artifact_error, ensure_ascii=False))
        self.assertEqual(artifact_error["body"]["api_key"], "[REDACTED]")

    def test_query_sends_integer_token_limit_without_redacting_it(self) -> None:
        opener = _FakeOpener(
            {
                ("GET", "/openapi.json"): [_openapi()],
                ("POST", "/query/data"): [{"status": "success", "data": {}}],
            }
        )
        client = LightRAGClient("http://unit.test", opener=opener)
        client.fetch_openapi()

        client.query_data({"query": "q", "mode": "naive", "max_total_tokens": 4000})

        request_body = json.loads(opener.calls[-1][2].decode("utf-8"))
        self.assertEqual(request_body["max_total_tokens"], 4000)
        self.assertIsInstance(request_body["max_total_tokens"], int)

    def test_preflight_fails_closed_when_pipeline_busy_and_saves_only_reads(self) -> None:
        opener = _FakeOpener(
            {
                ("GET", "/health"): [{"status": "healthy"}],
                ("GET", "/documents/pipeline_status"): [{"busy": True, "destructive_busy": False, "pending_enqueues": 0}],
                ("GET", "/documents/status_counts"): [{"processed": 1, "all": 1}],
                ("GET", "/openapi.json"): [_openapi()],
                ("POST", "/documents/paginated"): [{"documents": [{"file_path": "data://triple/n-1"}], "total": 1}],
            }
        )
        client = LightRAGClient("http://unit.test", opener=opener)

        with self.assertRaises(PreflightBlockedError) as raised:
            preflight(client)

        self.assertIn("pipeline_busy=true", raised.exception.snapshot.blockers)
        self.assertEqual(
            [path for _method, path, _body in opener.calls],
            ["/health", "/documents/pipeline_status", "/documents/status_counts", "/openapi.json", "/documents/paginated"],
        )
        self.assertTrue(all(method in {"GET", "POST"} for method, _path, _body in opener.calls))

    def test_crosswalk_requires_exact_category_relative_handle_chain(self) -> None:
        with TemporaryDirectory() as temp_dir:
            memory_root = Path(temp_dir) / "data_memory"
            artifact_dir = memory_root / "雜談"
            artifact_dir.mkdir(parents=True)
            (artifact_dir / "stream.memory.json").write_text(
                json.dumps(
                    {
                        "artifact_type": "stream_memory",
                        "source_path": "data_cleaned\\雜談\\stream.json",
                        "input_fingerprint": "sha256:source",
                        "atomic_notes": [{"note_id": "note-1", "evidence_refs": [{"segment_index": 4}]}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            evidence = {
                "evidence_id": "ev-1",
                "case_id": "pair-1:source_original",
                "source_relative_path": "雜談/stream.json",
                "input_fingerprint": "sha256:source",
                "segment_index": 4,
            }
            result = build_crosswalk(
                [evidence],
                memory_root=memory_root,
                document_inventory={"documents": [{"file_path": "data://triple/note-1", "id": "doc-1"}]},
            )
            record = result.records[0]
            self.assertEqual(record["status"], "matched")
            self.assertEqual(record["matched_handles"], ["data://triple/note-1"])

            mismatch = build_crosswalk(
                [{**evidence, "source_relative_path": "別類/stream.json"}],
                memory_root=memory_root,
                document_inventory={"documents": [{"file_path": "data://triple/note-1"}]},
            ).records[0]
            self.assertEqual(mismatch["status"], "not_scorable")
            self.assertEqual(mismatch["breakpoint"]["stage"], "source_to_memory")

    def test_crosswalk_accepts_bare_live_triple_id_only_when_current_projection_matches(self) -> None:
        with TemporaryDirectory() as temp_dir:
            memory_root = Path(temp_dir) / "data_memory"
            artifact_dir = memory_root / "雜談"
            index_dir = memory_root / "index"
            artifact_dir.mkdir(parents=True)
            index_dir.mkdir()
            (artifact_dir / "stream.memory.json").write_text(
                json.dumps(
                    {
                        "artifact_type": "stream_memory",
                        "source_path": "data_cleaned\\雜談\\stream.json",
                        "input_fingerprint": "sha256:source",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (index_dir / "kg_triples_preview.json").write_text(
                json.dumps(
                    {
                        "items": [
                            {
                                "triple_id": "triple-1",
                                "claim_zh_tw": "可投影的明確三元組",
                                "source_path": "data_cleaned\\雜談\\stream.json",
                                "evidence_ref": {"segment_index": 4},
                                "needs_review": False,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            evidence = {
                "evidence_id": "ev-1",
                "source_relative_path": "雜談/stream.json",
                "input_fingerprint": "sha256:source",
                "segment_index": 4,
            }
            result = build_crosswalk(
                [evidence],
                memory_root=memory_root,
                document_inventory={"documents": [{"file_path": "triple-1", "id": "doc-1"}]},
            )
            self.assertEqual(result.records[0]["status"], "matched")
            self.assertEqual(result.records[0]["matched_handles"], ["data://triple/triple-1"])
            self.assertEqual(result.report["inventory_handle_count"], 1)

            nonmatching_segment = build_crosswalk(
                [{**evidence, "segment_index": 5}],
                memory_root=memory_root,
                document_inventory={"documents": [{"file_path": "triple-1"}]},
            ).records[0]
            self.assertEqual(nonmatching_segment["status"], "not_scorable")
            self.assertEqual(nonmatching_segment["breakpoint"]["stage"], "memory_to_projection")

    def test_crosswalk_uses_v2_memory_and_source_indexes_without_graph_artifacts(self) -> None:
        with TemporaryDirectory() as temp_dir:
            memory_root = Path(temp_dir) / "data_memory"
            index_dir = memory_root / "index"
            index_dir.mkdir(parents=True)
            (index_dir / "memory_index.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "artifact_type": "memory_index",
                        "items": [
                            {
                                "memory_id": "mem-1",
                                "source_id": "src-1",
                                "summary_zh_tw": "本次直播的明確記憶。",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (index_dir / "source_index.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "artifact_type": "memory_source_index",
                        "items": [
                            {
                                "source_id": "src-1",
                                "output_memory_id": "mem-1",
                                "input_fingerprint": "sha256:source",
                                "source_paths": {"transcript": "data/cleaned/雜談/stream.json"},
                                "evidence_refs": [{"note_id": "note-1", "segment_index": 4, "field": "text"}],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            evidence = {
                "evidence_id": "ev-1",
                "source_relative_path": "雜談/stream.json",
                "input_fingerprint": "sha256:source",
                "segment_index": 4,
            }

            result = build_crosswalk(
                [evidence],
                memory_root=memory_root,
                document_inventory={"documents": [{"file_path": "data://memory/mem-1", "id": "doc-1"}]},
            )

        self.assertEqual(result.records[0]["status"], "matched")
        self.assertEqual(result.records[0]["matched_handles"], ["data://memory/mem-1"])
        self.assertEqual(result.report["local_projection_handle_count"], 1)

    def test_runner_keeps_query_data_and_query_traces_separate_and_writes_jsonl(self) -> None:
        client = _QueryClient()
        progress_snapshots: list[dict[str, object]] = []
        case = {
            "case_id": "pair-1:source_original",
            "question_pair_id": "pair-1",
            "track": "source_original",
            "suite": "source_local",
            "question": "請回答封閉欄位",
            "modes": ["naive"],
            "pair_spec": {
                "answer_type": "set",
                "slots": [
                    {
                        "slot_id": "slot-1",
                        "required": True,
                        "accepted_values": ["frozen-secret"],
                        "evidence_ids": ["ev-1"],
                    }
                ],
            },
            "evidence": [{"evidence_id": "ev-1"}],
        }
        with patch.object(runner, "_load_answer_validator", return_value=None):
            run = run_cases(
                client,
                [case],
                config=RunnerConfig(concurrency=1),
                crosswalk_records=[{"case_id": "pair-1:source_original", "status": "matched"}],
                progress_callback=lambda snapshot: progress_snapshots.append(dict(snapshot)),
            )

        self.assertEqual(run.summary["success_count"], 1)
        self.assertEqual([name for name, _payload in client.calls], ["data", "answer"])
        self.assertEqual(client.calls[0][1]["query"], case["question"])
        self.assertEqual(client.calls[1][1]["query"], case["question"])
        answer_prompt = client.calls[1][1]["user_prompt"]
        self.assertIn("Return exactly one valid JSON object", answer_prompt)
        self.assertIn('"slot_id":"slot-1"', answer_prompt)
        self.assertNotIn("accepted_values", answer_prompt)
        self.assertNotIn("frozen-secret", answer_prompt)
        self.assertEqual(client.calls[1][1]["response_type"], "Valid JSON object only")
        record = run.records[0]
        self.assertEqual(record["retrieval"]["references"], ["retrieval-ref"])
        self.assertEqual(record["answer"]["references"], ["answer-ref"])
        self.assertEqual(record["answer"]["parsed_slots"], [])
        self.assertEqual(record["run_status"], "success")
        self.assertEqual(progress_snapshots[0]["state"], "running")
        self.assertEqual(progress_snapshots[0]["total_case_mode_runs"], 1)
        self.assertEqual(progress_snapshots[-1]["state"], "completed")
        self.assertEqual(progress_snapshots[-1]["completed_case_mode_runs"], 1)
        self.assertEqual(progress_snapshots[-1]["summary"]["success_count"], 1)
        self.assertEqual(record["crosswalk"]["status"], "passed")

        with TemporaryDirectory() as temp_dir:
            paths = write_run_artifacts(run, temp_dir)
            raw = Path(paths["raw_qa"]).read_text(encoding="utf-8")
            retrieval = Path(paths["retrieval_results"]).read_text(encoding="utf-8")
            answers = Path(paths["answer_results"]).read_text(encoding="utf-8")
        self.assertIn("retrieval-ref", raw)
        self.assertIn("retrieval_result", retrieval)
        self.assertIn("answer_result", answers)

    def test_runner_emits_heartbeat_while_requests_are_pending(self) -> None:
        progress_snapshots: list[dict[str, object]] = []
        case = {
            "case_id": "pair-1:source_original",
            "question_pair_id": "pair-1",
            "track": "source_original",
            "suite": "source_local",
            "question": "question",
            "modes": ["naive"],
        }

        def slow_record(*_args: object) -> dict[str, object]:
            time.sleep(0.04)
            return {
                "case_id": "pair-1:source_original",
                "question_pair_id": "pair-1",
                "track": "source_original",
                "mode": "naive",
                "run_status": "success",
                "retrieval": {"status": "success"},
                "answer": {"status": "success"},
                "errors": [],
            }

        with patch.object(runner, "_run_case_mode", side_effect=slow_record):
            run_cases(
                object(),
                [case],
                config=RunnerConfig(concurrency=1, heartbeat_interval_seconds=0.01),
                progress_callback=lambda snapshot: progress_snapshots.append(dict(snapshot)),
            )

        heartbeats = [snapshot for snapshot in progress_snapshots if snapshot["heartbeat"]]
        self.assertTrue(heartbeats)
        self.assertEqual(heartbeats[0]["completed_case_mode_runs"], 0)
        self.assertEqual(heartbeats[0]["active_case_mode_runs"], 1)
        self.assertGreaterEqual(heartbeats[0]["elapsed_seconds"], 0.0)

    def test_run_progress_sink_writes_artifact_and_stderr_bar(self) -> None:
        stream = StringIO()
        snapshot = {
            "state": "running",
            "total_case_mode_runs": 3,
            "completed_case_mode_runs": 1,
            "elapsed_seconds": 5.0,
            "heartbeat": True,
            "summary": {"success_count": 1, "partial_count": 0, "failed_count": 0},
        }
        with TemporaryDirectory() as temp_dir, patch("sys.stderr", stream):
            path = Path(temp_dir) / "run_progress.json"
            _RunProgressSink(path, enabled=True)(snapshot)
            persisted = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(persisted["completed_case_mode_runs"], 1)
        self.assertIn("RAG evaluate", stream.getvalue())
        self.assertIn("1/3", stream.getvalue())
        self.assertIn("heartbeat", stream.getvalue())

    def test_no_progress_still_writes_persistent_lifecycle_log(self) -> None:
        snapshot = {
            "state": "completed",
            "total_case_mode_runs": 1,
            "completed_case_mode_runs": 1,
            "elapsed_seconds": 1.0,
            "summary": {"success_count": 1, "partial_count": 0, "failed_count": 0},
            "latest_completed": {"case_id": "case-1", "mode": "naive", "endpoint_calls": []},
        }
        with TemporaryDirectory() as temp_dir, patch("sys.stderr", StringIO()):
            root = Path(temp_dir)
            execution_log = ExecutionLogSink(
                log_root=root / "logs",
                pipeline="benchmark_run",
                dataset_id="spike",
                execution_id="run-001",
                command="run",
            )
            _RunProgressSink(root / "run_progress.json", enabled=False, execution_log=execution_log)(snapshot)
            events = (root / "logs" / "benchmark_runs" / "spike" / "run-001" / "events.jsonl").read_text(encoding="utf-8")
            self.assertIn('"state": "completed"', events)

    def test_runner_uses_strict_json_parser_and_frozen_pair_spec(self) -> None:
        pair_spec = {
            "intent": "測試封閉欄位",
            "answer_type": "set",
            "slots": [
                {
                    "slot_id": "slot-1",
                    "required": True,
                    "accepted_values": ["value"],
                    "evidence_ids": ["ev-1"],
                }
            ],
        }
        parsed, error = parse_answer_payload(
            "```json\n{\"answer_text\":\"none\",\"answers\":[{\"slot_id\":\"slot-1\",\"values\":[],\"reference_ids\":[]}]}\n```",
            pair_spec=pair_spec,
        )
        self.assertIsNone(error)
        self.assertEqual(parsed["answers"], [{"slot_id": "slot-1", "values": [], "reference_ids": []}])

        parsed, error = parse_answer_payload(
            "{\"answer_text\":\"none\",\"answers\":[],\"answers\":[]}",
            pair_spec={"intent": "測試", "answer_type": "set", "slots": []},
        )
        self.assertIsNone(parsed)
        self.assertEqual(error["type"], "parse_error")

    def test_standard_frozen_pair_files_are_loaded_without_generation(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pair = {
                "question_pair_id": "pair-local-001",
                "suite": "source_local",
                "pair_spec": {"answer_type": "set", "slots": []},
                "evidence": [{"evidence_id": "ev-1"}],
                "questions": {"source_original": "原文題", "translated_zh_tw": "翻譯題"},
            }
            (root / "question_pairs.approved.jsonl").write_text(json.dumps(pair, ensure_ascii=False) + "\n", encoding="utf-8")
            (root / "benchmark_manifest.json").write_text(json.dumps({"dataset_id": "fixture"}), encoding="utf-8")

            cases, manifest = load_frozen_cases(root)

        self.assertEqual([case["case_id"] for case in cases], ["pair-local-001:source_original", "pair-local-001:translated_zh_tw"])
        self.assertEqual(manifest, {"dataset_id": "fixture"})

    def test_cli_run_and_score_use_frozen_dataset_and_mocked_read_only_client(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dataset_dir = root / "dataset"
            output_dir = root / "run"
            dataset_dir.mkdir()
            pair = {
                "question_pair_id": "pair-local-001",
                "suite": "source_local",
                "pair_spec": {
                    "intent": "測試",
                    "answer_type": "set",
                    "slots": [
                        {
                            "slot_id": "slot-1",
                            "required": True,
                            "accepted_values": ["value"],
                            "evidence_ids": ["ev-1"],
                        }
                    ],
                },
                "evidence": [{"evidence_id": "ev-1"}],
                "questions": {"source_original": "原文題", "translated_zh_tw": "翻譯題"},
            }
            (dataset_dir / "question_pairs.approved.jsonl").write_text(
                json.dumps(pair, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            parser = build_parser()
            run_args = parser.parse_args(
                ["run", "--dataset-dir", str(dataset_dir), "--output-dir", str(output_dir), "--memory-root", str(root / "none"), "--log-root", str(root / "logs")]
            )
            fake_client = _BenchmarkClient()
            with patch("rushia_rag_eval.benchmark_cli._client", return_value=fake_client):
                run_result = command_run(run_args)
            self.assertEqual(run_result.code, 0, run_result.payload)
            self.assertTrue((output_dir / "raw_qa.jsonl").exists())
            self.assertTrue((output_dir / "live_kb_inventory.json").exists())
            progress = json.loads((output_dir / "run_progress.json").read_text(encoding="utf-8"))
            self.assertEqual(progress["state"], "completed")
            self.assertEqual(progress["completed_case_mode_runs"], 4)
            self.assertEqual(progress["remaining_case_mode_runs"], 0)
            readiness = json.loads((output_dir / "runtime_readiness.json").read_text(encoding="utf-8"))
            self.assertTrue(readiness["ready"])
            self.assertEqual(readiness["probe_count"], 2)
            self.assertEqual(
                [name for name, _payload in fake_client.calls],
                ["data", "data", "answer", "answer", "data", "answer", "data", "answer", "data", "answer", "data", "answer"],
            )
            log_dir = root / "logs" / "benchmark_runs" / "adhoc" / "adhoc"
            events = [json.loads(line) for line in (log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([event["sequence"] for event in events], list(range(1, len(events) + 1)))
            self.assertEqual(events[-1]["state"], "succeeded")
            provider_calls = [json.loads(line) for line in (log_dir / "provider_calls.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual({call["endpoint"] for call in provider_calls}, {"/query/data", "/query"})
            self.assertNotIn("accepted_values", json.dumps(provider_calls, ensure_ascii=False))

            score_args = parser.parse_args(["score", "--output-dir", str(output_dir), "--log-root", str(root / "logs")])
            score_result = command_score(score_args)
            self.assertEqual(score_result.code, 0)
            self.assertTrue((output_dir / "score_results.jsonl").exists())

    def test_cli_run_fails_before_batch_when_retrieval_readiness_probe_fails(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dataset_dir = root / "dataset"
            output_dir = root / "run"
            dataset_dir.mkdir()
            pair = {
                "question_pair_id": "pair-local-001",
                "suite": "source_local",
                "pair_spec": {"answer_type": "set", "slots": []},
                "evidence": [],
                "questions": {"source_original": "原文題", "translated_zh_tw": "翻譯題"},
            }
            (dataset_dir / "question_pairs.approved.jsonl").write_text(
                json.dumps(pair, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            parser = build_parser()
            run_args = parser.parse_args(["run", "--dataset-dir", str(dataset_dir), "--output-dir", str(output_dir), "--log-root", str(root / "logs")])
            fake_client = _BenchmarkClient()

            def fail_retrieval(_payload: dict[str, object]) -> ClientResponse:
                raise RuntimeError("embedding provider unavailable")

            fake_client.query_data = fail_retrieval  # type: ignore[method-assign]
            with patch("rushia_rag_eval.benchmark_cli._client", return_value=fake_client):
                run_result = command_run(run_args)

            self.assertEqual(run_result.code, 2)
            self.assertFalse((output_dir / "raw_qa.jsonl").exists())
            readiness = json.loads((output_dir / "runtime_readiness.json").read_text(encoding="utf-8"))
            self.assertFalse(readiness["ready"])
            self.assertEqual(readiness["probe_count"], 2)


if __name__ == "__main__":
    unittest.main()
