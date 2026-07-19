"""Strictly read-only client and preflight support for a LightRAG benchmark.

This module deliberately has a much smaller HTTP surface than the LightRAG
server.  Benchmark code can inspect health, the document inventory and query
results, but it cannot import, delete, reset, clear, or mutate graph data.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping


READ_ONLY_ENDPOINTS = frozenset(
    {
        ("GET", "/health"),
        ("GET", "/documents/pipeline_status"),
        ("GET", "/documents/status_counts"),
        ("POST", "/documents/paginated"),
        ("POST", "/query/data"),
        ("POST", "/query"),
    }
)

# OpenAPI is metadata rather than an application mutation surface.  It is kept
# private to ``fetch_openapi`` so callers cannot use it as a generic GET escape
# hatch, while preflight can still validate the current server contract.
_OPENAPI_ENDPOINT = ("GET", "/openapi.json")
DEFAULT_QUERY_MODES = frozenset({"local", "global", "hybrid", "naive", "mix", "bypass"})
_SECRET_MARKERS = ("authorization", "api_key", "apikey", "token", "secret", "password")
_VOLATILE_INVENTORY_KEYS = frozenset(
    {
        "created_at",
        "updated_at",
        "timestamp",
        "last_updated",
        "last_modified",
        "elapsed_ms",
        "processing_time",
        "processing_time_ms",
        "duration",
    }
)


class LightRAGClientError(RuntimeError):
    """Base class for typed, safe-to-persist LightRAG client errors."""


class EndpointNotAllowedError(LightRAGClientError):
    """Raised before a request would leave the read-only endpoint allowlist."""


class OpenAPISchemaError(LightRAGClientError):
    """The live OpenAPI document cannot prove a benchmark request is valid."""


class LightRAGTransportError(LightRAGClientError):
    """A connection or timeout error occurred before a valid HTTP response."""

    def __init__(self, message: str, *, path: str, retriable: bool = True) -> None:
        super().__init__(message)
        self.path = path
        self.retriable = retriable


class LightRAGHTTPError(LightRAGClientError):
    """A non-2xx response.  The saved body is recursively secret-redacted."""

    def __init__(
        self,
        message: str,
        *,
        method: str,
        path: str,
        status_code: int,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.method = method
        self.path = path
        self.status_code = status_code
        self.body = body
        self.retriable = status_code == 429 or status_code >= 500


class PreflightBlockedError(LightRAGClientError):
    """Read-only preflight observed a state that is unsafe to benchmark."""

    def __init__(self, snapshot: "PreflightSnapshot") -> None:
        super().__init__("LightRAG preflight blocked: " + ", ".join(snapshot.blockers))
        self.snapshot = snapshot
        self.retriable = True


@dataclass(frozen=True)
class ClientResponse:
    """A response trace with no request headers or full URL to leak secrets."""

    method: str
    path: str
    status_code: int
    payload: Any
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class QueryContract:
    """The relevant part of the live ``QueryRequest`` OpenAPI schema."""

    fields: frozenset[str]
    required_fields: frozenset[str]
    modes: frozenset[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "fields": sorted(self.fields),
            "required_fields": sorted(self.required_fields),
            "modes": sorted(self.modes),
        }


@dataclass(frozen=True)
class PreflightSnapshot:
    """Immutable, serialisable evidence for a single read-only preflight."""

    generated_at: str
    health: Any
    pipeline_status: Any
    status_counts: Any
    openapi: Mapping[str, Any]
    openapi_sha256: str
    query_contract: QueryContract
    document_inventory: Mapping[str, Any]
    document_inventory_sha256: str
    document_inventory_semantic_sha256: str
    live_kb_semantic_sha256: str
    blockers: tuple[str, ...]

    @property
    def ready(self) -> bool:
        return not self.blockers

    def to_dict(self, *, include_openapi: bool = True, include_inventory: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": 1,
            "generated_at": self.generated_at,
            "ready": self.ready,
            "blockers": list(self.blockers),
            "health": self.health,
            "pipeline_status": self.pipeline_status,
            "status_counts": self.status_counts,
            "openapi_sha256": self.openapi_sha256,
            "query_contract": self.query_contract.to_dict(),
            "document_inventory_sha256": self.document_inventory_sha256,
            "document_inventory_semantic_sha256": self.document_inventory_semantic_sha256,
            "live_kb_semantic_sha256": self.live_kb_semantic_sha256,
        }
        if include_openapi:
            payload["openapi"] = self.openapi
        if include_inventory:
            payload["document_inventory"] = self.document_inventory
        return payload

    def raise_if_blocked(self) -> None:
        if self.blockers:
            raise PreflightBlockedError(self)


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_json(payload: Any) -> str:
    """Return a reproducible JSON hash without exposing secrets in a filename."""

    return f"sha256:{hashlib.sha256(_json_bytes(payload)).hexdigest()}"


def redact_secrets(value: Any, *, api_key: str | None = None) -> Any:
    """Recursively remove common secret fields and exact configured key values."""

    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if any(marker in key_text.lower() for marker in _SECRET_MARKERS):
                result[key_text] = "[REDACTED]"
            else:
                result[key_text] = redact_secrets(item, api_key=api_key)
        return result
    if isinstance(value, list):
        return [redact_secrets(item, api_key=api_key) for item in value]
    if isinstance(value, tuple):
        return [redact_secrets(item, api_key=api_key) for item in value]
    if isinstance(value, str) and api_key:
        return value.replace(api_key, "[REDACTED]")
    return value


def _parse_json_body(raw: bytes | str | None, *, api_key: str | None = None) -> Any:
    if raw is None:
        return {}
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    if not text.strip():
        return {}
    try:
        return redact_secrets(json.loads(text), api_key=api_key)
    except json.JSONDecodeError:
        return redact_secrets({"raw_text": text}, api_key=api_key)


def _normalise_path(path: str) -> str:
    parsed = urllib.parse.urlsplit(path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise EndpointNotAllowedError("LightRAG endpoint must be an exact relative allowlisted path")
    if not parsed.path.startswith("/"):
        raise EndpointNotAllowedError("LightRAG endpoint path must start with '/'")
    return parsed.path


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "busy", "running", "active"}
    return False


def _as_positive_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _resolve_ref(openapi: Mapping[str, Any], schema: Any) -> Mapping[str, Any]:
    if not isinstance(schema, Mapping):
        return {}
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return schema
    target: Any = openapi
    for part in ref[2:].split("/"):
        if not isinstance(target, Mapping):
            return {}
        target = target.get(part)
    return target if isinstance(target, Mapping) else {}


def _schema_properties(openapi: Mapping[str, Any], schema: Any) -> tuple[dict[str, Any], set[str]]:
    resolved = _resolve_ref(openapi, schema)
    properties: dict[str, Any] = {}
    required: set[str] = set()
    for part in [resolved, *resolved.get("allOf", [])] if isinstance(resolved, Mapping) else []:
        branch = _resolve_ref(openapi, part)
        branch_properties = branch.get("properties") if isinstance(branch, Mapping) else None
        if isinstance(branch_properties, Mapping):
            properties.update({str(key): value for key, value in branch_properties.items()})
        branch_required = branch.get("required") if isinstance(branch, Mapping) else None
        if isinstance(branch_required, list):
            required.update(str(value) for value in branch_required)
    return properties, required


def _schema_enum(openapi: Mapping[str, Any], schema: Any) -> set[str]:
    resolved = _resolve_ref(openapi, schema)
    if not isinstance(resolved, Mapping):
        return set()
    values = resolved.get("enum")
    if isinstance(values, list):
        return {str(value) for value in values}
    for key in ("anyOf", "oneOf", "allOf"):
        options = resolved.get(key)
        if isinstance(options, list):
            found: set[str] = set()
            for option in options:
                found.update(_schema_enum(openapi, option))
            if found:
                return found
    return set()


def query_contract_from_openapi(openapi: Mapping[str, Any]) -> QueryContract:
    """Extract QueryRequest fields and modes from a live OpenAPI document.

    The function intentionally fails closed when the document does not expose a
    usable ``QueryRequest`` object.  Sending a guessed payload would make a
    benchmark result impossible to interpret.
    """

    components = openapi.get("components") if isinstance(openapi, Mapping) else None
    schemas = components.get("schemas") if isinstance(components, Mapping) else None
    query_schema = schemas.get("QueryRequest") if isinstance(schemas, Mapping) else None
    if not isinstance(query_schema, Mapping):
        raise OpenAPISchemaError("OpenAPI does not expose components.schemas.QueryRequest")
    properties, required = _schema_properties(openapi, query_schema)
    if "query" not in properties or "mode" not in properties:
        raise OpenAPISchemaError("OpenAPI QueryRequest must contain query and mode fields")
    modes = _schema_enum(openapi, properties["mode"])
    if not modes:
        raise OpenAPISchemaError("OpenAPI QueryRequest.mode has no enum")
    return QueryContract(frozenset(properties), frozenset(required), frozenset(modes))


def _semantic_inventory_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _semantic_inventory_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key).lower() not in _VOLATILE_INVENTORY_KEYS
        }
    if isinstance(value, list):
        normalised = [_semantic_inventory_value(item) for item in value]
        # Pagination order is not a KB identity.  Sort only JSON-representable
        # values, preserving a fallback order for unusual values.
        try:
            return sorted(normalised, key=lambda item: _json_bytes(item))
        except (TypeError, ValueError):
            return normalised
    return value


def semantic_inventory_sha256(inventory: Mapping[str, Any]) -> str:
    return sha256_json(_semantic_inventory_value(inventory))


def document_inventory_sha256(inventory: Mapping[str, Any]) -> str:
    """Hash document identity, excluding local pagination timing diagnostics."""

    return sha256_json(
        {
            "schema_version": inventory.get("schema_version"),
            "page_size": inventory.get("page_size"),
            "reported_total": inventory.get("reported_total"),
            "document_count": inventory.get("document_count"),
            "documents": inventory.get("documents"),
        }
    )


def _inventory_items(payload: Any) -> tuple[list[dict[str, Any]], int | None]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)], None
    if not isinstance(payload, Mapping):
        return [], None
    candidates: list[Any] = []
    for key in ("documents", "items", "data", "results"):
        value = payload.get(key)
        if isinstance(value, list):
            candidates = value
            break
        if isinstance(value, Mapping):
            for nested_key in ("documents", "items", "results"):
                nested = value.get(nested_key)
                if isinstance(nested, list):
                    candidates = nested
                    break
            if candidates:
                break
    total: int | None = None
    for container in (payload, payload.get("pagination") if isinstance(payload.get("pagination"), Mapping) else {}):
        for key in ("total", "total_count", "count"):
            if key in container:
                try:
                    total = int(container[key])
                except (TypeError, ValueError):
                    pass
                break
        if total is not None:
            break
    return [item for item in candidates if isinstance(item, dict)], total


class LightRAGClient:
    """A strict read-only LightRAG HTTP client.

    ``opener`` is an optional injectable ``urlopen`` compatible callable for
    deterministic tests.  It is deliberately not a generic transport API: all
    calls still pass through the allowlist and secret-redaction logic.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        timeout: float = 240.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("base_url must be an absolute http(s) URL without query or fragment")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = float(timeout)
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        self._opener = opener
        self._openapi: Mapping[str, Any] | None = None
        self._query_contract: QueryContract | None = None

    @property
    def query_contract(self) -> QueryContract:
        if self._query_contract is None:
            raise OpenAPISchemaError("fetch_openapi must succeed before query requests are allowed")
        return self._query_contract

    @property
    def openapi(self) -> Mapping[str, Any] | None:
        return self._openapi

    def _assert_allowed(self, method: str, path: str, *, allow_openapi: bool = False) -> tuple[str, str]:
        normalized_method = method.upper().strip()
        normalized_path = _normalise_path(path)
        endpoint = (normalized_method, normalized_path)
        if endpoint not in READ_ONLY_ENDPOINTS and not (allow_openapi and endpoint == _OPENAPI_ENDPOINT):
            raise EndpointNotAllowedError(f"read-only client rejected {normalized_method} {normalized_path}")
        return normalized_method, normalized_path

    def _request_url(self, path: str) -> str:
        url = f"{self.base_url}{path}"
        # The existing local LightRAG deployment accepts this query key.  It is
        # never persisted: response traces expose only ``path`` and request body.
        if self.api_key:
            separator = "&" if "?" in url else "?"
            return f"{url}{separator}{urllib.parse.urlencode({'api_key_header_value': self.api_key})}"
        return url

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: Any | None = None,
        _allow_openapi: bool = False,
    ) -> ClientResponse:
        method, path = self._assert_allowed(method, path, allow_openapi=_allow_openapi)
        if method == "GET" and payload is not None:
            raise EndpointNotAllowedError(f"GET {path} does not accept a request body")
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(self._request_url(path), data=data, headers=headers, method=method)
        started = time.perf_counter()
        opener = self._opener or urllib.request.urlopen
        try:
            with opener(request, timeout=self.timeout) as response:
                body = response.read()
                status = getattr(response, "status", None)
                status_code = int(status if status is not None else response.getcode())
        except urllib.error.HTTPError as exc:
            body = exc.read()
            safe_body = _parse_json_body(body, api_key=self.api_key)
            raise LightRAGHTTPError(
                f"HTTP {exc.code} from {method} {path}",
                method=method,
                path=path,
                status_code=int(exc.code),
                body=safe_body,
            ) from exc
        except TimeoutError as exc:
            raise LightRAGTransportError(f"timeout calling {method} {path}", path=path) from exc
        except urllib.error.URLError as exc:
            safe_reason = redact_secrets(str(exc.reason), api_key=self.api_key)
            raise LightRAGTransportError(f"cannot reach LightRAG for {method} {path}: {safe_reason}", path=path) from exc
        except OSError as exc:
            safe_reason = redact_secrets(str(exc), api_key=self.api_key)
            raise LightRAGTransportError(f"transport failure calling {method} {path}: {safe_reason}", path=path) from exc
        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        if status_code < 200 or status_code >= 300:
            safe_body = _parse_json_body(body, api_key=self.api_key)
            raise LightRAGHTTPError(
                f"HTTP {status_code} from {method} {path}",
                method=method,
                path=path,
                status_code=status_code,
                body=safe_body,
            )
        return ClientResponse(
            method=method,
            path=path,
            status_code=status_code,
            payload=_parse_json_body(body, api_key=self.api_key),
            elapsed_ms=elapsed_ms,
        )

    def fetch_openapi(self) -> Mapping[str, Any]:
        response = self.request(*_OPENAPI_ENDPOINT, _allow_openapi=True)
        if not isinstance(response.payload, Mapping):
            raise OpenAPISchemaError("OpenAPI endpoint did not return a JSON object")
        contract = query_contract_from_openapi(response.payload)
        self._openapi = response.payload
        self._query_contract = contract
        return self._openapi

    def validate_query_request(self, request_payload: Mapping[str, Any]) -> dict[str, Any]:
        contract = self.query_contract
        payload = dict(request_payload)
        unknown = sorted(set(payload) - set(contract.fields))
        if unknown:
            raise OpenAPISchemaError(f"QueryRequest has fields absent from current OpenAPI: {unknown}")
        missing = sorted(set(contract.required_fields) - set(payload))
        if missing:
            raise OpenAPISchemaError(f"QueryRequest is missing OpenAPI required fields: {missing}")
        query = payload.get("query")
        if not isinstance(query, str) or not query.strip():
            raise OpenAPISchemaError("QueryRequest.query must be a non-empty string")
        mode = payload.get("mode")
        if not isinstance(mode, str) or mode not in contract.modes:
            raise OpenAPISchemaError(
                f"QueryRequest.mode must be one of {sorted(contract.modes)}; got {mode!r}"
            )
        if "user_prompt" in payload:
            user_prompt = payload["user_prompt"]
            if not isinstance(user_prompt, str) or not user_prompt.strip():
                raise OpenAPISchemaError("QueryRequest.user_prompt must be a non-empty string")
        if "only_need_prompt" in payload and not isinstance(payload["only_need_prompt"], bool):
            raise OpenAPISchemaError("QueryRequest.only_need_prompt must be a boolean")
        # The validated value is sent to LightRAG.  Secret redaction belongs to
        # persisted diagnostics, not the request path: ``max_total_tokens`` is
        # a normal integer setting whose name happens to contain "token".
        return payload

    def query_data(self, request_payload: Mapping[str, Any]) -> ClientResponse:
        return self.request("POST", "/query/data", payload=self.validate_query_request(request_payload))

    def query(self, request_payload: Mapping[str, Any]) -> ClientResponse:
        return self.request("POST", "/query", payload=self.validate_query_request(request_payload))

    def document_inventory(self, *, page_size: int = 100, max_pages: int = 10_000) -> dict[str, Any]:
        """Fetch a paginated read-only inventory without assuming one response shape."""

        if page_size <= 0 or max_pages <= 0:
            raise ValueError("page_size and max_pages must be positive")
        documents: list[dict[str, Any]] = []
        page_responses: list[dict[str, Any]] = []
        expected_total: int | None = None
        for page in range(1, max_pages + 1):
            request_payload = {"page": page, "page_size": page_size}
            response = self.request("POST", "/documents/paginated", payload=request_payload)
            items, total = _inventory_items(response.payload)
            page_responses.append(
                {
                    "page": page,
                    "request": request_payload,
                    "status_code": response.status_code,
                    "elapsed_ms": response.elapsed_ms,
                    "item_count": len(items),
                    "reported_total": total,
                }
            )
            documents.extend(items)
            if total is not None:
                expected_total = total
            if not items or (expected_total is not None and len(documents) >= expected_total):
                break
        else:
            raise LightRAGClientError(f"document pagination exceeded max_pages={max_pages}")
        return {
            "schema_version": 1,
            "page_size": page_size,
            "reported_total": expected_total,
            "document_count": len(documents),
            "pages": page_responses,
            "documents": documents,
        }


def _preflight_blockers(health: Any, pipeline: Any, status_counts: Any) -> list[str]:
    blockers: list[str] = []
    if isinstance(health, Mapping):
        status = health.get("status")
        if isinstance(status, str) and status.strip().lower() not in {"healthy", "ok", "ready"}:
            blockers.append(f"health_status={status}")
        if health.get("healthy") is False:
            blockers.append("health_healthy=false")
    for prefix, payload in (("health", health), ("pipeline", pipeline), ("status_counts", status_counts)):
        if not isinstance(payload, Mapping):
            continue
        for key in ("busy", "pipeline_busy", "is_busy"):
            if _as_bool(payload.get(key)):
                blockers.append(f"{prefix}_{key}=true")
        for key in ("destructive_busy", "is_destructive_busy", "destructive_operation_active"):
            if _as_bool(payload.get(key)):
                blockers.append(f"{prefix}_{key}=true")
        for key in ("pending_enqueues", "pipeline_pending_enqueues", "pending"):
            if _as_positive_int(payload.get(key)) > 0:
                blockers.append(f"{prefix}_{key}={_as_positive_int(payload.get(key))}")
    return list(dict.fromkeys(blockers))


def collect_preflight(
    client: LightRAGClient,
    *,
    page_size: int = 100,
    max_pages: int = 10_000,
) -> PreflightSnapshot:
    """Collect all preflight evidence; callers decide whether to raise on blockers."""

    health = client.request("GET", "/health").payload
    pipeline = client.request("GET", "/documents/pipeline_status").payload
    status_counts = client.request("GET", "/documents/status_counts").payload
    openapi = client.fetch_openapi()
    inventory = client.document_inventory(page_size=page_size, max_pages=max_pages)
    blockers = tuple(_preflight_blockers(health, pipeline, status_counts))
    openapi_hash = sha256_json(openapi)
    inventory_hash = document_inventory_sha256(inventory)
    inventory_semantic_hash = semantic_inventory_sha256(inventory)
    live_kb_semantic_hash = sha256_json(
        _semantic_inventory_value(
            {
                "health": health,
                "pipeline_status": pipeline,
                "status_counts": status_counts,
                "document_inventory": inventory,
            }
        )
    )
    return PreflightSnapshot(
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        health=health,
        pipeline_status=pipeline,
        status_counts=status_counts,
        openapi=openapi,
        openapi_sha256=openapi_hash,
        query_contract=client.query_contract,
        document_inventory=inventory,
        document_inventory_sha256=inventory_hash,
        document_inventory_semantic_sha256=inventory_semantic_hash,
        live_kb_semantic_sha256=live_kb_semantic_hash,
        blockers=blockers,
    )


def preflight(
    client: LightRAGClient,
    *,
    page_size: int = 100,
    max_pages: int = 10_000,
    fail_closed: bool = True,
) -> PreflightSnapshot:
    snapshot = collect_preflight(client, page_size=page_size, max_pages=max_pages)
    if fail_closed:
        snapshot.raise_if_blocked()
    return snapshot


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_preflight_artifacts(snapshot: PreflightSnapshot, output_dir: str | Path) -> dict[str, str]:
    """Persist read-only snapshots under a caller-owned run output directory."""

    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    paths = {
        "preflight": root / "preflight.json",
        "openapi": root / "openapi.json",
        "inventory": root / "live_kb_inventory.json",
        "fingerprint": root / "live_kb_fingerprint.json",
    }
    _write_json(paths["preflight"], snapshot.to_dict(include_openapi=False, include_inventory=False))
    _write_json(paths["openapi"], snapshot.openapi)
    _write_json(paths["inventory"], snapshot.document_inventory)
    _write_json(
        paths["fingerprint"],
        {
            "schema_version": 1,
            "generated_at": snapshot.generated_at,
            "openapi_sha256": snapshot.openapi_sha256,
            "document_inventory_sha256": snapshot.document_inventory_sha256,
            "document_inventory_semantic_sha256": snapshot.document_inventory_semantic_sha256,
            "live_kb_semantic_sha256": snapshot.live_kb_semantic_sha256,
        },
    )
    return {key: str(value) for key, value in paths.items()}


def error_to_dict(error: BaseException, *, api_key: str | None = None) -> dict[str, Any]:
    """Convert any runtime failure into a safe, typed JSON artifact value."""

    if isinstance(error, EndpointNotAllowedError):
        error_type = "endpoint_not_allowed"
    elif isinstance(error, OpenAPISchemaError):
        error_type = "schema_error"
    elif isinstance(error, LightRAGHTTPError):
        error_type = "http_error"
    elif isinstance(error, LightRAGTransportError):
        error_type = "transport_error"
    elif isinstance(error, PreflightBlockedError):
        error_type = "preflight_blocked"
    else:
        error_type = "runtime_error"
    payload: dict[str, Any] = {
        "type": error_type,
        "message": redact_secrets(str(error), api_key=api_key),
        "retriable": bool(getattr(error, "retriable", False)),
    }
    for key in ("method", "path", "status_code", "body"):
        if hasattr(error, key):
            payload[key] = redact_secrets(getattr(error, key), api_key=api_key)
    return payload


__all__ = [
    "ClientResponse",
    "DEFAULT_QUERY_MODES",
    "EndpointNotAllowedError",
    "LightRAGClient",
    "LightRAGClientError",
    "LightRAGHTTPError",
    "LightRAGTransportError",
    "OpenAPISchemaError",
    "PreflightBlockedError",
    "PreflightSnapshot",
    "QueryContract",
    "READ_ONLY_ENDPOINTS",
    "collect_preflight",
    "document_inventory_sha256",
    "error_to_dict",
    "preflight",
    "query_contract_from_openapi",
    "redact_secrets",
    "semantic_inventory_sha256",
    "sha256_json",
    "write_preflight_artifacts",
]
