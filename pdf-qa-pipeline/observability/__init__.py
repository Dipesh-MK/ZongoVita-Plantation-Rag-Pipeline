"""Observability layer for pdf-qa-pipeline.

Provides SQLite WAL-mode structured event logging (`data/logs.db`), `contextvars`
trace propagation, and a unified logged LLM client (`llm_client`).

IMPORTANT: `observability.log_server` is intentionally NOT imported here. It is a
standalone read-only viewer launched exclusively via:
    python -m observability.log_server

-------------------------------------------------------------------------------
Integration Contract for Future Retrieval & Query Router Modules
-------------------------------------------------------------------------------
No fake retrieval or tool events are emitted while retrieval is unbuilt. When
implementing `query/retriever.py` and `query/router.py`, wire them as follows:

1. Future Retriever (`query/retriever.py`):
   Inside your retrieval function (which runs inside the active chat turn's
   `trace_context`), measure elapsed latency and call `log_retrieval()`:

   ```python
   import time
   from observability.logger import log_retrieval

   def retrieve_chunks(query: str, filters: dict | None = None, top_k: int = 5):
       t0 = time.perf_counter()
       try:
           results = vector_store.search(query=query, filters=filters, k=top_k)
           chunk_ids = [r.chunk_id for r in results]
           scores = [float(r.score) for r in results]
           log_retrieval(
               query=query,
               filters=filters or {"top_k": top_k},
               returned_chunk_ids=chunk_ids,
               scores=scores,
               component="query.retriever",
               latency_ms=(time.perf_counter() - t0) * 1000.0,
               status="ok",
           )
           return results
       except Exception as exc:
           log_retrieval(
               query=query,
               filters=filters or {"top_k": top_k},
               returned_chunk_ids=[],
               scores=[],
               component="query.retriever",
               latency_ms=(time.perf_counter() - t0) * 1000.0,
               status="error",
               error=f"{type(exc).__name__}: {exc}",
           )
           raise
   ```

2. Future Query Router / Tool Executor (`query/router.py`, `query/graph_traversal.py`):
   Use `log_tool_call()` or the `@traced(component="query.router", event_type="tool_call")`
   decorator whenever routing decisions, metadata filters, or graph traversals run:

   ```python
   import time
   from observability.logger import log_tool_call

   def route_query(user_query: str) -> dict:
       t0 = time.perf_counter()
       decision = {"route": "hybrid_rag", "RequiredModality": ["text", "table"]}
       log_tool_call(
           component="query.router",
           tool_name="route_query",
           input_payload={"query": user_query},
           output_payload=decision,
           latency_ms=(time.perf_counter() - t0) * 1000.0,
           status="ok",
       )
       return decision
   ```
   Because `trace_id` and `parent_event_id` propagate automatically via `contextvars`,
   all `log_tool_call()`, `log_retrieval()`, and `llm_client.chat()` calls executed
   within a single chat message request will automatically share the same `trace_id`.
"""

from observability import llm_client
from observability.logger import (
    get_current_parent_event_id,
    get_current_trace_id,
    get_db_path,
    init_db,
    log_data_change,
    log_error,
    log_llm_call,
    log_retrieval,
    log_step,
    log_tool_call,
    set_trace_id,
    timed_step,
    trace_context,
    traced,
    truncate_for_list_view,
    write_event,
)

__all__ = [
    "llm_client",
    "get_current_parent_event_id",
    "get_current_trace_id",
    "get_db_path",
    "init_db",
    "log_data_change",
    "log_error",
    "log_llm_call",
    "log_retrieval",
    "log_step",
    "log_tool_call",
    "set_trace_id",
    "timed_step",
    "trace_context",
    "traced",
    "truncate_for_list_view",
    "write_event",
]
