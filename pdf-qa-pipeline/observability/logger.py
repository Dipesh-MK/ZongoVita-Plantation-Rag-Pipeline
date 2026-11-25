"""SQLite WAL-mode observability logger with contextvars trace propagation.

Writes structured events (llm_call | tool_call | retrieval | ingestion_step | error)
to data/logs.db with zero network dependencies, automatic secret/API-key redaction,
image payload sanitization (path + byte size only, never base64/raw bytes), and a
200KB payload cap.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Generator, Optional, Sequence

# Default SQLite database path: <repo_root>/data/logs.db
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = REPO_ROOT / "data" / "logs.db"

MAX_PAYLOAD_BYTES = 200 * 1024  # 200 KB cap
LIST_TRUNCATE_CHARS = 320

VALID_EVENT_TYPES = frozenset({
    "llm_call",
    "tool_call",
    "retrieval",
    "ingestion_step",
    "data_change",
    "state_transition",
    "error",
})

VALID_DATA_CHANGE_STORES = frozenset({
    "chunks",
    "vector_store",
    "graph_nodes",
    "graph_edges",
    "review_queue",
    "documents",
    "dedup_registry",
    "image_files",
})

VALID_DATA_CHANGE_OPERATIONS = frozenset({
    "insert",
    "update",
    "supersede",
    "delete",
    "clear",
    "restore",
})

VALID_DATA_CHANGE_ACTORS = frozenset({
    "ui",
    "cli",
    "ingestion",
    "script",
})

# Context variables for trace and span hierarchy propagation
_trace_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "observability_trace_id", default=None
)
_parent_event_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "observability_parent_event_id", default=None
)

# Sensitive key names and token patterns to redact before writing to disk
_SENSITIVE_KEY_PATTERN = re.compile(
    r"(api[-_]?key|authorization|auth[-_]?token|access[-_]?token|secret|password|x-api-key)",
    re.IGNORECASE,
)
_BEARER_PATTERN = re.compile(
    r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*",
    re.IGNORECASE,
)
_SK_KEY_PATTERN = re.compile(
    r"\b(sk-[A-Za-z0-9\-_]{12,})\b"
)
_BASE64_DATA_URI_PATTERN = re.compile(
    r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]{64,}"
)


def get_db_path() -> Path:
    """Returns the active logs.db path (overridable via OBSERVABILITY_DB_PATH)."""
    env_path = os.environ.get("OBSERVABILITY_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def get_current_trace_id() -> Optional[str]:
    """Returns the current trace_id from contextvars, if active."""
    return _trace_id_var.get()


def get_current_parent_event_id() -> Optional[str]:
    """Returns the current parent_event_id from contextvars, if active."""
    return _parent_event_id_var.get()


def set_trace_id(trace_id: Optional[str]) -> contextvars.Token:
    """Sets the trace_id in the current context."""
    return _trace_id_var.set(trace_id)


def _connect(db_path: Optional[Path] = None, readonly: bool = False) -> sqlite3.Connection:
    """Opens a SQLite connection configured with WAL mode for concurrent access."""
    target = db_path or get_db_path()
    if readonly:
        uri = f"file:{target}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    """Initializes the events table and indexes in data/logs.db."""
    with _connect(db_path=db_path, readonly=False) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                timestamp TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                parent_event_id TEXT,
                event_type TEXT NOT NULL,
                component TEXT NOT NULL,
                provider TEXT,
                model TEXT,
                input_payload TEXT,
                output_payload TEXT,
                latency_ms REAL,
                prompt_tokens INTEGER,
                completion_tokens INTEGER,
                status TEXT NOT NULL,
                error TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_events_trace_id ON events(trace_id);
            CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);
            CREATE INDEX IF NOT EXISTS idx_events_component ON events(component);
            CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);
        """)


def _redact_string(text: str) -> str:
    """Redacts Bearer tokens, sk-* keys, and inline base64 data URIs from a string."""
    text = _BEARER_PATTERN.sub(r"\1[REDACTED]", text)
    text = _SK_KEY_PATTERN.sub("[REDACTED_API_KEY]", text)
    text = _BASE64_DATA_URI_PATTERN.sub("[IMAGE_BASE64_OMITTED]", text)
    return text


def _sanitize_value(value: Any, key_name: Optional[str] = None) -> Any:
    """Recursively redacts secrets and replaces raw image bytes/base64 with path/size info."""
    if key_name and _SENSITIVE_KEY_PATTERN.search(str(key_name)):
        return "[REDACTED]"

    if isinstance(value, (bytes, bytearray)):
        return {"_type": "binary_image_or_bytes", "size_bytes": len(value)}

    if isinstance(value, Path):
        try:
            size = value.stat().st_size if value.exists() else None
        except Exception:
            size = None
        return {"image_path": str(value), "size_bytes": size}

    if isinstance(value, str):
        # Check if key is 'images' or 'image' containing base64 or file path
        if key_name in ("image", "images") and len(value) > 256 and not os.path.exists(value):
            return {"_type": "image_base64_omitted", "char_length": len(value)}
        return _redact_string(value)

    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if k in ("images", "image") and isinstance(v, list):
                img_summaries = []
                for item in v:
                    if isinstance(item, (bytes, bytearray)):
                        img_summaries.append({"size_bytes": len(item)})
                    elif isinstance(item, (str, Path)) and os.path.exists(str(item)):
                        p = Path(str(item))
                        img_summaries.append({
                            "image_path": str(p),
                            "size_bytes": p.stat().st_size,
                        })
                    elif isinstance(item, str):
                        img_summaries.append({
                            "_type": "image_base64_omitted",
                            "size_bytes": len(item.encode("utf-8", errors="ignore")),
                        })
                    else:
                        img_summaries.append(_sanitize_value(item, key_name=k))
                sanitized[k] = img_summaries
            else:
                sanitized[str(k)] = _sanitize_value(v, key_name=str(k))
        return sanitized

    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, key_name=key_name) for item in value]

    return value


def _serialize_and_cap_payload(payload: Any) -> tuple[str, bool]:
    """Sanitizes, serializes to string/JSON, and caps at 200KB.

    Returns:
        (serialized_string, was_truncated)
    """
    if payload is None:
        return "", False

    sanitized = _sanitize_value(payload)
    if isinstance(sanitized, str):
        raw_str = sanitized
    else:
        try:
            raw_str = json.dumps(sanitized, ensure_ascii=False, default=str)
        except Exception:
            raw_str = _redact_string(str(sanitized))

    encoded = raw_str.encode("utf-8", errors="replace")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        capped_str = encoded[:MAX_PAYLOAD_BYTES].decode("utf-8", errors="ignore")
        return capped_str, True
    return raw_str, False


def truncate_for_list_view(payload_str: Optional[str], max_chars: int = LIST_TRUNCATE_CHARS) -> str:
    """Truncates a stored payload string for compact list/table rendering."""
    if not payload_str:
        return ""
    if len(payload_str) <= max_chars:
        return payload_str
    return payload_str[:max_chars] + "... [truncated in list view]"


def write_event(
    *,
    event_type: str,
    component: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    input_payload: Any = None,
    output_payload: Any = None,
    latency_ms: Optional[float] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    status: str = "ok",
    error: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    trace_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
    event_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Writes a single observability event to data/logs.db and returns the stored record."""
    if event_type not in VALID_EVENT_TYPES:
        raise ValueError(f"Invalid event_type '{event_type}'. Must be one of {sorted(VALID_EVENT_TYPES)}")

    init_db(db_path=db_path)

    eid = event_id or str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    resolved_trace_id = trace_id or _trace_id_var.get() or str(uuid.uuid4())
    resolved_parent_id = (
        parent_event_id if parent_event_id is not None else _parent_event_id_var.get()
    )

    in_str, in_trunc = _serialize_and_cap_payload(input_payload)
    out_str, out_trunc = _serialize_and_cap_payload(output_payload)
    err_str = _redact_string(str(error)) if error is not None else None

    meta_dict: dict[str, Any] = {}
    if metadata:
        meta_dict.update(_sanitize_value(metadata))
    if in_trunc or out_trunc:
        meta_dict["truncated"] = True
        meta_dict["input_truncated"] = in_trunc
        meta_dict["output_truncated"] = out_trunc
    else:
        meta_dict.setdefault("truncated", False)

    meta_json = json.dumps(meta_dict, ensure_ascii=False, default=str)
    rounded_latency = round(float(latency_ms), 3) if latency_ms is not None else None

    with _connect(db_path=db_path, readonly=False) as conn:
        conn.execute(
            """
            INSERT INTO events (
                event_id, timestamp, trace_id, parent_event_id, event_type,
                component, provider, model, input_payload, output_payload,
                latency_ms, prompt_tokens, completion_tokens, status, error,
                metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                eid,
                now_iso,
                resolved_trace_id,
                resolved_parent_id,
                event_type,
                component,
                provider,
                model,
                in_str,
                out_str,
                rounded_latency,
                prompt_tokens,
                completion_tokens,
                status,
                err_str,
                meta_json,
            ),
        )

    return {
        "event_id": eid,
        "timestamp": now_iso,
        "trace_id": resolved_trace_id,
        "parent_event_id": resolved_parent_id,
        "event_type": event_type,
        "component": component,
        "provider": provider,
        "model": model,
        "input_payload": in_str,
        "output_payload": out_str,
        "latency_ms": rounded_latency,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "status": status,
        "error": err_str,
        "metadata_json": meta_json,
    }


def log_llm_call(
    *,
    component: str,
    provider: str,
    model: str,
    input_payload: Any,
    output_payload: Any = None,
    latency_ms: Optional[float] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    status: str = "ok",
    error: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    image_paths: Optional[Sequence[str | Path]] = None,
    trace_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Logs an LLM invocation (including failures and 404s)."""
    effective_input = input_payload
    if image_paths and isinstance(input_payload, dict):
        effective_input = dict(input_payload)
        effective_input["images"] = [Path(p) for p in image_paths]
    return write_event(
        event_type="llm_call",
        component=component,
        provider=provider,
        model=model,
        input_payload=effective_input,
        output_payload=output_payload,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        status=status,
        error=error,
        metadata=metadata,
        trace_id=trace_id,
        parent_event_id=parent_event_id,
        db_path=db_path,
    )


def log_tool_call(
    *,
    component: str,
    tool_name: str,
    input_payload: Any = None,
    output_payload: Any = None,
    latency_ms: Optional[float] = None,
    status: str = "ok",
    error: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    trace_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Logs a tool or router action invocation."""
    meta = dict(metadata or {})
    meta["tool_name"] = tool_name
    return write_event(
        event_type="tool_call",
        component=component,
        input_payload=input_payload,
        output_payload=output_payload,
        latency_ms=latency_ms,
        status=status,
        error=error,
        metadata=meta,
        trace_id=trace_id,
        parent_event_id=parent_event_id,
        db_path=db_path,
    )


def log_retrieval(
    query: str,
    filters: Optional[dict[str, Any]] = None,
    returned_chunk_ids: Optional[list[str]] = None,
    scores: Optional[list[float]] = None,
    *,
    component: str = "retriever",
    latency_ms: Optional[float] = None,
    status: str = "ok",
    error: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    trace_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Logs a vector/hybrid retrieval query and its returned chunk IDs and scores."""
    input_data = {
        "query": query,
        "filters": filters or {},
    }
    output_data = {
        "returned_chunk_ids": returned_chunk_ids or [],
        "scores": scores or [],
        "count": len(returned_chunk_ids or []),
    }
    return write_event(
        event_type="retrieval",
        component=component,
        input_payload=input_data,
        output_payload=output_data,
        latency_ms=latency_ms,
        status=status,
        error=error,
        metadata=metadata,
        trace_id=trace_id,
        parent_event_id=parent_event_id,
        db_path=db_path,
    )


def log_step(
    *,
    component: str,
    step_name: str,
    input_payload: Any = None,
    output_payload: Any = None,
    latency_ms: Optional[float] = None,
    status: str = "ok",
    error: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    trace_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
    event_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Logs an ingestion or pipeline processing step."""
    meta = dict(metadata or {})
    meta["step_name"] = step_name
    return write_event(
        event_type="ingestion_step",
        component=component,
        input_payload=input_payload,
        output_payload=output_payload,
        latency_ms=latency_ms,
        status=status,
        error=error,
        metadata=meta,
        trace_id=trace_id,
        parent_event_id=parent_event_id,
        event_id=event_id,
        db_path=db_path,
    )


def log_error(
    *,
    component: str,
    error: str,
    input_payload: Any = None,
    metadata: Optional[dict[str, Any]] = None,
    trace_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Logs a standalone error event."""
    return write_event(
        event_type="error",
        component=component,
        input_payload=input_payload,
        status="error",
        error=error,
        metadata=metadata,
        trace_id=trace_id,
        parent_event_id=parent_event_id,
        db_path=db_path,
    )


def log_data_change(
    *,
    store: Optional[str] = None,
    operation: Optional[str] = None,
    count_before: int = 0,
    count_after: int = 0,
    affected_count: int = 0,
    affected_ids_sample: Optional[Sequence[Any]] = None,
    actor: str = "ingestion",
    reason: str = "",
    backup_path: Optional[str] = None,
    component: str = "storage",
    status: str = "ok",
    error: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    trace_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
    db_path: Optional[Path] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    action: Optional[str] = None,
    details: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Logs a batch data mutation across any store (one event per batch, never per row)."""
    effective_store = store or entity_type or "general"
    effective_operation = operation or action or "mutate"
    sample_ids = [str(x) for x in list(affected_ids_sample or ([entity_id] if entity_id else []))[:20]]
    effective_trace_id = trace_id or _trace_id_var.get() or str(uuid.uuid4())
    meta: dict[str, Any] = dict(metadata or {})
    if details:
        meta.update(details)
    if kwargs:
        meta.update(kwargs)
    meta.update(
        {
            "store": effective_store,
            "operation": effective_operation,
            "count_before": int(count_before),
            "count_after": int(count_after),
            "delta": int(count_after) - int(count_before),
            "affected_count": int(affected_count) or (1 if entity_id else 0),
            "affected_ids_sample": sample_ids,
            "actor": actor,
            "reason": reason,
            "backup_path": backup_path,
            "trace_id": effective_trace_id,
        }
    )
    input_payload = {
        "store": store,
        "operation": operation,
        "actor": actor,
        "reason": reason,
        "count_before": int(count_before),
    }
    output_payload = {
        "store": store,
        "operation": operation,
        "count_before": int(count_before),
        "count_after": int(count_after),
        "delta": int(count_after) - int(count_before),
        "affected_count": int(affected_count),
        "affected_ids_sample": sample_ids,
        "backup_path": backup_path,
    }
    return write_event(
        event_type="data_change",
        component=component,
        input_payload=input_payload,
        output_payload=output_payload,
        status=status,
        error=error,
        metadata=meta,
        trace_id=effective_trace_id,
        parent_event_id=parent_event_id,
        db_path=db_path,
    )


def log_state_transition(
    *,
    session_id: str,
    from_state: str,
    to_state: str,
    reason: str,
    intent: str,
    turn_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    component: str = "conversation_engine",
    metadata: Optional[dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Logs a conversation state transition event."""
    effective_trace_id = trace_id or _trace_id_var.get() or str(uuid.uuid4())
    meta = dict(metadata or {})
    meta.update({
        "session_id": session_id,
        "from": from_state,
        "to": to_state,
        "reason": reason,
        "intent": intent,
        "turn": turn_id,
        "trace_id": effective_trace_id,
    })
    return write_event(
        event_type="state_transition",
        component=component,
        input_payload={"session_id": session_id, "from": from_state, "intent": intent},
        output_payload={"session_id": session_id, "to": to_state, "reason": reason},
        status="ok",
        metadata=meta,
        trace_id=effective_trace_id,
        db_path=db_path,
    )


@contextmanager

def trace_context(
    trace_id: Optional[str] = None,
    component: Optional[str] = None,
    step_name: Optional[str] = None,
    input_payload: Any = None,
    metadata: Optional[dict[str, Any]] = None,
    log_root_step: bool = False,
) -> Generator[str, None, None]:
    """Context manager that sets or inherits a trace_id and optionally logs a root span.

    If a trace_id is already active in contextvars and none is explicitly passed,
    it reuses the active trace_id and nests under the current parent_event_id.
    """
    existing_trace = _trace_id_var.get()
    active_trace_id = trace_id or existing_trace or str(uuid.uuid4())
    trace_token = _trace_id_var.set(active_trace_id)

    parent_id = _parent_event_id_var.get()
    this_event_id = str(uuid.uuid4()) if log_root_step else parent_id
    parent_token = _parent_event_id_var.set(this_event_id)

    start = time.perf_counter()
    err_msg: Optional[str] = None
    status_val = "ok"
    try:
        yield active_trace_id
    except Exception as exc:
        status_val = "error"
        err_msg = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if log_root_step and component:
            log_step(
                component=component,
                step_name=step_name or component,
                input_payload=input_payload,
                latency_ms=elapsed_ms,
                status=status_val,
                error=err_msg,
                metadata=metadata,
                trace_id=active_trace_id,
                parent_event_id=parent_id,
                event_id=this_event_id,
            )
        _parent_event_id_var.reset(parent_token)
        _trace_id_var.reset(trace_token)


@contextmanager
def timed_step(
    component: str,
    step_name: str,
    event_type: str = "ingestion_step",
    input_payload: Any = None,
    metadata: Optional[dict[str, Any]] = None,
) -> Generator[dict[str, Any], None, None]:
    """Context manager for timing a block of code and writing an event on exit.

    Yields a mutable state dict where callers can set `state["output"]` or `state["metadata"]`.
    Also sets this span's `event_id` as `parent_event_id` for any inner calls.
    """
    existing_trace = _trace_id_var.get()
    active_trace_id = existing_trace or str(uuid.uuid4())
    trace_token = _trace_id_var.set(active_trace_id)

    parent_id = _parent_event_id_var.get()
    this_event_id = str(uuid.uuid4())
    parent_token = _parent_event_id_var.set(this_event_id)

    state: dict[str, Any] = {"output": None, "metadata": dict(metadata or {})}
    start = time.perf_counter()
    status_val = "ok"
    err_msg: Optional[str] = None
    try:
        yield state
    except Exception as exc:
        status_val = "error"
        err_msg = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        state["metadata"]["step_name"] = step_name
        write_event(
            event_id=this_event_id,
            trace_id=active_trace_id,
            parent_event_id=parent_id,
            event_type=event_type,
            component=component,
            input_payload=input_payload,
            output_payload=state.get("output"),
            latency_ms=elapsed_ms,
            status=status_val,
            error=err_msg,
            metadata=state.get("metadata"),
        )
        _parent_event_id_var.reset(parent_token)
        _trace_id_var.reset(trace_token)


def traced(
    component: str,
    event_type: str = "ingestion_step",
    step_name: Optional[str] = None,
) -> Callable:
    """Decorator that wraps a sync or async function in a timed trace span."""
    def decorator(func: Callable) -> Callable:
        span_label = step_name or func.__name__

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                with timed_step(
                    component=component,
                    step_name=span_label,
                    event_type=event_type,
                    input_payload={"args": args, "kwargs": kwargs},
                ) as span:
                    result = await func(*args, **kwargs)
                    span["output"] = result
                    return result
            return async_wrapper

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            with timed_step(
                component=component,
                step_name=span_label,
                event_type=event_type,
                input_payload={"args": args, "kwargs": kwargs},
            ) as span:
                result = func(*args, **kwargs)
                span["output"] = result
                return result
        return sync_wrapper

    return decorator
