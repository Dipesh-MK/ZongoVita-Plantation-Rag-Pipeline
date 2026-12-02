"""Chat endpoints and streaming LLM responses.

This module handles:
1. Sending a user message, appending to SQLite before calling LLM (crash-resilient)
2. Streaming token-by-token response via Server-Sent Events (SSE)
3. Persisting the full assistant reply in SQLite once complete
4. Listing and loading past sessions for the left sidebar
5. Deleting sessions

Imports from ../pdf-qa-pipeline/:
- None yet for retrieval grounding. Per specification:
  "Domain classification, embedding/vector store, knowledge graph, query router/retrieval
   synthesis — none of this exists yet. Chat responses for now should be plain LLM calls with
   NO retrieval/citation grounding — that gets wired in once those modules exist. Don't
   simulate fake citations."
"""

import asyncio
import contextvars
import json
import logging
import uuid
from typing import Any, AsyncGenerator, Optional
import httpx
from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from chat_store import chat_store

logger = logging.getLogger(__name__)

router = APIRouter()


class SendMessageRequest(BaseModel):
    """Payload to send a message to a new or existing chat session."""
    message: str = Field(..., min_length=1, description="User's prompt or question")
    session_id: Optional[str] = Field(
        default=None,
        description="Session UUID. If omitted or empty, a new session is created.",
    )
    grounded: bool = Field(
        default=True,
        description="Grounded mode (default ON): retrieve chunks + synthesize with citations. OFF: plain LLM chat.",
    )
    user_role: Optional[str] = Field(
        default=None,
        description="Active user role for RBAC scoping (e.g. 'Plantation Worker', 'Accountant', 'Admin')",
    )
    user_roles: Optional[list[str]] = Field(
        default=None,
        description="List of active user roles for multi-role scoping",
    )


class SessionTitleUpdate(BaseModel):
    """Payload to rename a session."""
    title: str = Field(..., min_length=1, description="New session title")


def _truncate_title(text: str, max_chars: int = 40) -> str:
    """Derives a concise session title from the first user message."""
    cleaned = " ".join(text.strip().split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars].rstrip() + "..."


async def _stream_ollama(
    base_url: str, model: str, messages: list[dict[str, str]]
) -> AsyncGenerator[str, None]:
    """Streams token chunks from local Ollama via /api/chat."""
    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST",
            f"{base_url}/api/chat",
            json={
                "model": model,
                "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
                "stream": True,
            },
        ) as resp:
            if resp.status_code != 200:
                err_text = await resp.aread()
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=f"Ollama streaming error: {err_text.decode('utf-8', errors='ignore')}",
                )

            async for line in resp.aiter_lines():
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                    chunk = payload.get("message", {}).get("content", "")
                    if chunk:
                        yield chunk
                    if payload.get("done", False):
                        break
                except json.JSONDecodeError:
                    continue


async def _stream_openai_compatible(
    base_url: str,
    model: str,
    api_key: Optional[str],
    messages: list[dict[str, str]],
    is_openrouter: bool = False,
) -> AsyncGenerator[str, None]:
    """Streams token chunks from OpenAI-compatible or OpenRouter API via /chat/completions."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if is_openrouter:
        headers["HTTP-Referer"] = "https://github.com/zongovita/pdf-qa-webapp"
        headers["X-Title"] = "PDF QA Webapp"

    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
        "stream": True,
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream("POST", endpoint, headers=headers, json=payload) as resp:
            if resp.status_code != 200:
                err_text = await resp.aread()
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=f"Remote LLM streaming error: {err_text.decode('utf-8', errors='ignore')}",
                )

            async for line in resp.aiter_lines():
                if not line or not line.startswith("data: "):
                    continue
                data_str = line[len("data: "):].strip()
                if data_str == "[DONE]":
                    break
                try:
                    data = json.loads(data_str)
                    choices = data.get("choices", [])
                    if choices:
                        delta = choices[0].get("delta", {})
                        chunk = delta.get("content", "")
                        if chunk:
                            yield chunk
                except json.JSONDecodeError:
                    continue


@router.post("/send")
async def send_chat_message(req: SendMessageRequest) -> StreamingResponse:
    """Sends a message, persists to SQLite BEFORE LLM invocation, and streams response."""
    user_prompt = req.message.strip()
    if not user_prompt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message content cannot be empty.",
        )

    # 1. Resolve or create chat session
    session_id = req.session_id
    is_new_session = False

    if not session_id:
        session_id = str(uuid.uuid4())
        initial_title = _truncate_title(user_prompt)
        chat_store.create_session(title=initial_title, session_id=session_id)
        is_new_session = True
    else:
        existing = chat_store.get_session(session_id)
        if not existing:
            initial_title = _truncate_title(user_prompt)
            chat_store.create_session(title=initial_title, session_id=session_id)
            is_new_session = True

    # 2. PERSIST USER MESSAGE BEFORE CALLING LLM (Crash-resilience requirement)
    user_msg_record = chat_store.add_message(session_id=session_id, role="user", content=user_prompt)
    user_msg_id = user_msg_record["message_id"]

    # 3. Retrieve active LLM config dynamically from single source of truth
    from routes.llm import get_current_active_llm, get_ollama_default_url
    active_llm = await get_current_active_llm()
    if not active_llm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active LLM connection configured. Please select an installed Ollama model or connect an API key in Settings.",
        )

    provider = active_llm["provider"].lower()
    model = active_llm["model"]
    base_url = active_llm.get("base_url") or get_ollama_default_url()
    api_key = active_llm.get("api_key")

    # 4. Fetch session history for context
    session_data = chat_store.get_session(session_id)
    history_messages = session_data["messages"] if session_data else []

    # 5. Define streaming generator with observability trace per chat message
    from observability import llm_client, trace_context
    from conversation.engine import converse

    async def event_generator() -> AsyncGenerator[str, None]:
        with trace_context(
            component="webapp.chat",
            step_name="chat_message",
            input_payload={"session_id": session_id, "message": user_prompt, "grounded": req.grounded},
            metadata={"session_id": session_id, "is_new_session": is_new_session, "grounded": req.grounded},
            log_root_step=True,
        ) as trace_id:
            # Send initial event with session metadata
            yield f"data: {json.dumps({'type': 'session_info', 'session_id': session_id, 'is_new': is_new_session, 'trace_id': trace_id, 'grounded': req.grounded})}\n\n"

            try:
                if req.grounded:
                    step_queue: asyncio.Queue[str] = asyncio.Queue()
                    loop = asyncio.get_running_loop()

                    def on_step(msg: str) -> None:
                        loop.call_soon_threadsafe(step_queue.put_nowait, msg)

                    ctx = contextvars.copy_context()

                    def run_converse():
                        return converse(
                            session_id=session_id,
                            message_id=user_msg_id,
                            user_message=user_prompt,
                            step_callback=on_step,
                            user_role=req.user_role,
                            user_roles=req.user_roles,
                        )

                    converse_task = asyncio.create_task(asyncio.to_thread(ctx.run, run_converse))

                    # Yield step events dynamically while converse runs in thread
                    last_ping = asyncio.get_running_loop().time()
                    while not converse_task.done():
                        try:
                            step_msg = await asyncio.wait_for(step_queue.get(), timeout=1.0)
                            yield f"data: {json.dumps({'type': 'step', 'step': step_msg})}\n\n"
                            last_ping = asyncio.get_running_loop().time()
                        except asyncio.TimeoutError:
                            now = asyncio.get_running_loop().time()
                            if now - last_ping >= 2.0:
                                # Keep connection alive with periodic heartbeat
                                yield f"data: {json.dumps({'type': 'ping'})}\n\n"
                                last_ping = now

                    # Drain any pending step messages
                    while not step_queue.empty():
                        step_msg = step_queue.get_nowait()
                        yield f"data: {json.dumps({'type': 'step', 'step': step_msg})}\n\n"

                    conv_res = await converse_task
                    full_text = conv_res.answer
                    citations = conv_res.citations
                    state_summary = conv_res.state_summary
                    outcome_type = conv_res.outcome_type

                    # Stream tokens smoothly to UI
                    words = full_text.split(" ")
                    for idx, w in enumerate(words):
                        piece = w if idx == 0 else " " + w
                        yield f"data: {json.dumps({'type': 'token', 'token': piece})}\n\n"
                        await asyncio.sleep(0.005)

                    saved_msg = chat_store.add_message(
                        session_id=session_id,
                        role="assistant",
                        content=full_text,
                        citations=citations,
                    )

                    yield f"data: {json.dumps({'type': 'done', 'session_id': session_id, 'message_id': saved_msg['message_id'], 'citations': citations, 'state_summary': state_summary, 'outcome_type': outcome_type, 'grounded': True})}\n\n"

                else:
                    assistant_full_response = []
                    token_stream = llm_client.stream_chat(
                        history_messages,
                        model=model,
                        provider=provider,
                        base_url=base_url,
                        api_key=api_key,
                        component="webapp.chat",
                        metadata={"session_id": session_id, "grounded": False},
                    )

                    async for token in token_stream:
                        assistant_full_response.append(token)
                        yield f"data: {json.dumps({'type': 'token', 'token': token})}\n\n"

                    full_text = "".join(assistant_full_response)
                    saved_msg = chat_store.add_message(
                        session_id=session_id,
                        role="assistant",
                        content=full_text,
                        citations=[],
                    )

                    yield f"data: {json.dumps({'type': 'done', 'session_id': session_id, 'message_id': saved_msg['message_id'], 'citations': [], 'grounded': False})}\n\n"

            except Exception as e:
                logger.exception("Error during chat generation: %s", e)
                yield f"data: {json.dumps({'type': 'error', 'detail': str(e)})}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/sessions")
async def list_chat_sessions() -> dict[str, Any]:
    """Returns list of past chat sessions for the sidebar, most recent first.

    Guaranteed persistence across app restarts via SQLite.
    """
    sessions = chat_store.list_sessions()
    return {"sessions": sessions}


@router.get("/sessions/{session_id}")
async def get_chat_session(session_id: str) -> dict[str, Any]:
    """Retrieves full conversation history for a specific session."""
    session = chat_store.get_session(session_id)
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session with ID '{session_id}' not found.",
        )
    return {"session": session}


@router.delete("/sessions/{session_id}")
async def delete_chat_session(session_id: str) -> dict[str, Any]:
    """Deletes a chat session and all its messages."""
    from observability import log_step

    deleted = chat_store.delete_session(session_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session with ID '{session_id}' not found.",
        )
    log_step(
        component="webapp.chat",
        step_name="delete_chat_session",
        input_payload={"session_id": session_id},
        output_payload={"status": "deleted"},
    )
    return {"status": "deleted", "session_id": session_id}


@router.patch("/sessions/{session_id}")
async def rename_chat_session(session_id: str, req: SessionTitleUpdate) -> dict[str, Any]:
    """Renames an existing chat session."""
    from observability import log_step

    updated = chat_store.update_session_title(session_id, req.title.strip())
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session with ID '{session_id}' not found.",
        )
    log_step(
        component="webapp.chat",
        step_name="rename_chat_session",
        input_payload={"session_id": session_id, "title": req.title.strip()},
        output_payload={"status": "updated"},
    )
    return {"status": "updated", "session_id": session_id, "title": req.title.strip()}

