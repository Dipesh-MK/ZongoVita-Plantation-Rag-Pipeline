"""Unified logged LLM client for Ollama and OpenAI-compatible / OpenRouter APIs.

Reads the active provider/model from runtime configuration (SQLite llm_config,
environment variables, or local Ollama discovery — never hardcoded), logs every
call (sync, async, and streaming — including 404s and network/model errors) to
data/logs.db via observability.logger, and returns the underlying response unchanged.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Optional

import httpx
import ollama

from observability.logger import log_llm_call

REPO_ROOT = Path(__file__).resolve().parents[2]
WEBAPP_DB_PATH = REPO_ROOT / "pdf-qa-webapp" / "backend" / "data" / "webapp.db"
def _resolve_default_ollama_url() -> str:
    raw = os.environ.get("OLLAMA_BASE_URL") or os.environ.get("OLLAMA_HOST") or "http://localhost:11434"
    raw = raw.strip().rstrip("/")
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    return raw


DEFAULT_OLLAMA_URL = _resolve_default_ollama_url()
DEFAULT_OPENROUTER_URL = "https://openrouter.ai/api/v1"
DEFAULT_GROQ_URL = "https://api.groq.com/openai/v1"

# Multi-Account Key Pool & Adaptive Controller for Free Tier APIs
import threading
_rate_lock = threading.Lock()
# Groq keys pool: prioritize environment variables, fallback to empty list
env_keys = os.environ.get("GROQ_API_KEYS")
if env_keys:
    GROQ_API_KEYS = [k.strip() for k in env_keys.split(",") if k.strip()]
elif os.environ.get("GROQ_API_KEY"):
    GROQ_API_KEYS = [os.environ["GROQ_API_KEY"].strip()]
elif os.environ.get("LLM_API_KEY"):
    GROQ_API_KEYS = [os.environ["LLM_API_KEY"].strip()]
else:
    GROQ_API_KEYS = []
_groq_key_index = 0

# Separate free-tier model quota pool on Groq
GROQ_MODEL_POOL = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]
_adaptive_state = {
    "min_gap": 0.8,         # Fast 0.8s gap when distributing across dual accounts and 3 models
    "min_gap_floor": 0.4,   # Fastest floor
    "min_gap_ceiling": 10.0,
    "last_request_time": 0.0,
    "consecutive_success": 0,
    "token_reset_deadlines": {}, # (key_idx, model) specific reset deadlines
}
_token_history: dict[tuple[int, str], list[tuple[float, int]]] = {}

# Optional custom config resolver hook
_custom_config_resolver: Optional[Callable[[], Optional[dict[str, Any]]]] = None


def set_config_resolver(resolver: Optional[Callable[[], Optional[dict[str, Any]]]]) -> None:
    """Allows applications or tests to register a custom active-LLM config resolver."""
    global _custom_config_resolver
    _custom_config_resolver = resolver


def get_active_llm_config() -> dict[str, Any]:
    """Resolves the active LLM configuration dynamically (never hardcoded).

    Resolution order:
    1. Custom resolver registered via set_config_resolver()
    2. Environment variables (LLM_PROVIDER, LLM_MODEL, LLM_BASE_URL, LLM_API_KEY)
    3. Webapp SQLite database (pdf-qa-webapp/backend/data/webapp.db -> llm_config table)
    4. Live local Ollama discovery (/api/tags)
    """
    if _custom_config_resolver is not None:
        cfg = _custom_config_resolver()
        if cfg and cfg.get("model"):
            return cfg

    env_model = os.environ.get("LLM_MODEL")
    if env_model:
        provider = os.environ.get("LLM_PROVIDER", "ollama").lower()
        if provider == "groq":
            default_url = DEFAULT_GROQ_URL
        elif provider == "openrouter":
            default_url = DEFAULT_OPENROUTER_URL
        else:
            default_url = _resolve_default_ollama_url()
        base_url = os.environ.get("LLM_BASE_URL") or default_url
        return {
            "provider": provider,
            "model": env_model,
            "base_url": base_url,
            "api_key": os.environ.get("LLM_API_KEY") or os.environ.get("GROQ_API_KEY"),
        }

    # Check webapp SQLite single-source-of-truth table if present
    db_file = Path(os.environ.get("WEBAPP_DB_PATH", str(WEBAPP_DB_PATH)))
    if db_file.is_file():
        try:
            conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT provider, model, api_key, base_url FROM llm_config WHERE id = 1"
            ).fetchone()
            conn.close()
            if row and row["model"]:
                return {
                    "provider": (row["provider"] or "ollama").lower(),
                    "model": row["model"],
                    "api_key": row["api_key"],
                    "base_url": row["base_url"] or _resolve_default_ollama_url(),
                }
        except Exception:
            pass

    # Fallback: query local Ollama /api/tags dynamically
    base_url = _resolve_default_ollama_url()
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(f"{base_url.rstrip('/')}/api/tags")
            if resp.status_code == 200:
                models = [
                    m.get("name")
                    for m in resp.json().get("models", [])
                    if m.get("name")
                ]
                if models:
                    return {
                        "provider": "ollama",
                        "model": models[0],
                        "base_url": base_url,
                        "api_key": None,
                    }
    except Exception:
        pass

    raise RuntimeError(
        "No active LLM configuration found in SQLite, environment, or local Ollama."
    )


def _prepare_logged_messages(
    messages: list[dict[str, Any]],
    image_paths: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """Builds a copy of messages suitable for logging where raw image bytes/base64
    are replaced with image path and byte size metadata.
    """
    sanitized_msgs: list[dict[str, Any]] = []
    for msg in messages:
        msg_copy = dict(msg)
        if "images" in msg_copy and isinstance(msg_copy["images"], list):
            logged_images = []
            for idx, img in enumerate(msg_copy["images"]):
                path_str = (
                    image_paths[idx]
                    if image_paths and idx < len(image_paths)
                    else None
                )
                if isinstance(img, (bytes, bytearray)):
                    entry: dict[str, Any] = {"size_bytes": len(img)}
                    if path_str:
                        entry["image_path"] = str(path_str)
                    logged_images.append(entry)
                elif isinstance(img, (str, Path)) and os.path.exists(str(img)):
                    p = Path(str(img))
                    logged_images.append({
                        "image_path": str(p),
                        "size_bytes": p.stat().st_size,
                    })
                elif isinstance(img, str):
                    entry = {
                        "size_bytes": len(img.encode("utf-8", errors="ignore")),
                        "encoding": "base64_omitted",
                    }
                    if path_str:
                        entry["image_path"] = str(path_str)
                    logged_images.append(entry)
                else:
                    logged_images.append({"image_path": path_str, "size_bytes": None})
            msg_copy["images"] = logged_images
        sanitized_msgs.append(msg_copy)
    return sanitized_msgs


def _extract_ollama_output_and_tokens(
    response: Any,
) -> tuple[Any, Optional[int], Optional[int]]:
    """Extracts response payload and token usage from an Ollama response object or dict."""
    if isinstance(response, dict):
        msg = response.get("message", {})
        prompt_tokens = response.get("prompt_eval_count")
        completion_tokens = response.get("eval_count")
        return {"message": msg, "done": response.get("done", True)}, prompt_tokens, completion_tokens

    # ollama.ChatResponse object (supports both dict-style and attribute access)
    msg_content = None
    msg_role = "assistant"
    try:
        msg_obj = getattr(response, "message", None) or response["message"]
        msg_content = (
            getattr(msg_obj, "content", None)
            if not isinstance(msg_obj, dict)
            else msg_obj.get("content")
        )
        msg_role = (
            getattr(msg_obj, "role", "assistant")
            if not isinstance(msg_obj, dict)
            else msg_obj.get("role", "assistant")
        )
    except Exception:
        msg_content = str(response)

    prompt_tokens = getattr(response, "prompt_eval_count", None)
    completion_tokens = getattr(response, "eval_count", None)
    return (
        {"message": {"role": msg_role, "content": msg_content}},
        prompt_tokens,
        completion_tokens,
    )


def chat(
    messages: list[dict[str, Any]],
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    component: str = "llm_client",
    image_paths: Optional[list[str]] = None,
    metadata: Optional[dict[str, Any]] = None,
    db_path: Optional[Path] = None,
    **kwargs: Any,
) -> Any:
    """Synchronous LLM chat wrapper for Ollama and OpenAI-compatible providers.

    Reads active model/provider from config when not explicitly passed, logs every
    call (including errors/404s) to data/logs.db, and returns the response unchanged.
    """
    active_cfg: dict[str, Any] = {}
    try:
        active_cfg = get_active_llm_config()
    except Exception:
        active_cfg = {}

    resolved_provider = (provider or active_cfg.get("provider") or "ollama").lower()
    resolved_model = model or active_cfg.get("model") or ""
    if base_url:
        resolved_base_url = base_url
    elif provider and provider.lower() == "groq":
        resolved_base_url = DEFAULT_GROQ_URL
    elif provider and provider.lower() == "openrouter":
        resolved_base_url = DEFAULT_OPENROUTER_URL
    elif active_cfg.get("base_url") and not provider:
        resolved_base_url = active_cfg["base_url"]
    elif resolved_provider == "groq":
        resolved_base_url = DEFAULT_GROQ_URL
    elif resolved_provider == "openrouter":
        resolved_base_url = DEFAULT_OPENROUTER_URL
    else:
        resolved_base_url = active_cfg.get("base_url") or _resolve_default_ollama_url()
    resolved_api_key = api_key if api_key is not None else (
        active_cfg.get("api_key") or os.environ.get("LLM_API_KEY") or os.environ.get("GROQ_API_KEY")
    )

    logged_input = {
        "messages": _prepare_logged_messages(messages, image_paths=image_paths),
        "options": {k: v for k, v in kwargs.items() if k not in ("api_key", "headers")},
    }

    start = time.perf_counter()
    try:
        if not resolved_model:
            raise ValueError("No active LLM model configured.")

        if resolved_provider == "ollama":
            # Use ollama client (supports custom host if base_url differs from default)
            if resolved_base_url and resolved_base_url != "http://localhost:11434":
                client = ollama.Client(host=resolved_base_url)
                response = client.chat(model=resolved_model, messages=messages, **kwargs)
            else:
                response = ollama.chat(model=resolved_model, messages=messages, **kwargs)

            elapsed_ms = (time.perf_counter() - start) * 1000.0
            out_payload, p_tokens, c_tokens = _extract_ollama_output_and_tokens(response)
            log_llm_call(
                component=component,
                provider=resolved_provider,
                model=resolved_model,
                input_payload=logged_input,
                output_payload=out_payload,
                latency_ms=elapsed_ms,
                prompt_tokens=p_tokens,
                completion_tokens=c_tokens,
                status="ok",
                metadata=metadata,
                db_path=db_path,
            )
            return response

        # OpenAI-compatible / OpenRouter / Groq synchronous call
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if resolved_api_key:
            headers["Authorization"] = f"Bearer {resolved_api_key}"
        if resolved_provider == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline"
            headers["X-Title"] = "ZongoVita RAG Pipeline"

        endpoint = f"{resolved_base_url.rstrip('/')}/chat/completions"
        call_kwargs = dict(kwargs)
        fmt = call_kwargs.pop("format", None)
        options = call_kwargs.pop("options", None) or {}
        req_body = {
            "model": resolved_model,
            "messages": messages,
            "stream": False,
            **call_kwargs,
        }
        if fmt == "json" and "response_format" not in req_body:
            req_body["response_format"] = {"type": "json_object"}
        if "temperature" in options:
            req_body["temperature"] = options["temperature"]
        if "max_tokens" in options:
            req_body["max_tokens"] = options["max_tokens"]

        with httpx.Client(timeout=120.0) as http_client:
            max_retries = 20
            current_model = resolved_model
            active_key = resolved_api_key
            for attempt in range(max_retries):
                # Multi-Account & Multi-Model Adaptive Controller
                if resolved_provider == "groq":
                    global _groq_key_index
                    with _rate_lock:
                        now = time.monotonic()
                        # If a specific model was requested, stick to it; only rotate across pool if unconfigured
                        models_to_try = [resolved_model] if (model or resolved_model) else GROQ_MODEL_POOL
                        groq_keys = GROQ_API_KEYS if GROQ_API_KEYS else ([resolved_api_key] if resolved_api_key else [""])
                        # Select (key, model) pair with available capacity
                        available_pairs = []
                        for k_idx, k_val in enumerate(groq_keys):
                            for m in models_to_try:
                                pair = (k_idx, m)
                                deadline = _adaptive_state["token_reset_deadlines"].get(pair, 0.0)
                                if now >= deadline:
                                    # Calculate tokens used in the last 60 seconds
                                    hist = _token_history.get(pair, [])
                                    tok_60 = sum(tok for (t, tok) in hist if now - t < 60.0)
                                    available_pairs.append((tok_60, k_idx, k_val, m))

                        if available_pairs:
                            available_pairs.sort(key=lambda x: x[0])
                            _, sel_k_idx, active_key, current_model = available_pairs[0]
                        else:
                            # All pairs cooling down; brief sleep until earliest resets
                            earliest_reset = min(_adaptive_state["token_reset_deadlines"].values()) if _adaptive_state["token_reset_deadlines"] else now + 2.0
                            sleep_needed = max(0.5, min(15.0, earliest_reset - now + 0.2))
                            time.sleep(sleep_needed)
                            now = time.monotonic()
                            sel_k_idx = _groq_key_index % len(groq_keys)
                            active_key = groq_keys[sel_k_idx]
                            current_model = models_to_try[0]

                        req_body["model"] = current_model
                        headers["Authorization"] = f"Bearer {active_key}"

                        # Clean history
                        p_hist = _token_history.setdefault((sel_k_idx, current_model), [])
                        p_hist[:] = [(t, tok) for (t, tok) in p_hist if now - t < 60.0]

                        elapsed = now - _adaptive_state["last_request_time"]
                        curr_gap = _adaptive_state["min_gap"]
                        if elapsed < curr_gap:
                            time.sleep(curr_gap - elapsed)
                        _adaptive_state["last_request_time"] = time.monotonic()

                resp = http_client.post(endpoint, headers=headers, json=req_body)

                if resp.status_code == 429:
                    wait_sec = 8.0
                    retry_after = resp.headers.get("retry-after")
                    if retry_after:
                        try:
                            wait_sec = float(retry_after) + 0.5
                        except Exception:
                            pass
                    else:
                        reset_tokens_hdr = resp.headers.get("x-ratelimit-reset-tokens")
                        if reset_tokens_hdr:
                            m_hdr = re.search(r"([\d\.]+)s", reset_tokens_hdr)
                            if m_hdr:
                                wait_sec = float(m_hdr.group(1)) + 0.5
                            elif "ms" in reset_tokens_hdr:
                                m_ms = re.search(r"([\d\.]+)ms", reset_tokens_hdr)
                                if m_ms:
                                    wait_sec = (float(m_ms.group(1)) / 1000.0) + 0.5
                        else:
                            try:
                                err_msg = resp.json().get("error", {}).get("message", "")
                                m = re.search(r"try again in ([\d\.]+)s", err_msg)
                                if m:
                                    wait_sec = float(m.group(1)) + 0.8
                            except Exception:
                                wait_sec = min(60.0, 4.0 * (attempt + 1))

                    if resolved_provider == "groq":
                        with _rate_lock:
                            k_idx = groq_keys.index(active_key) if active_key in groq_keys else 0
                            pair = (k_idx, current_model)
                            _adaptive_state["token_reset_deadlines"][pair] = time.monotonic() + wait_sec
                            _adaptive_state["consecutive_success"] = 0

                    time.sleep(0.3)
                    continue

                if resp.status_code in (500, 502, 503, 504):
                    time.sleep(min(15.0, 1.5 * (attempt + 1)))
                    continue

                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and "choices" in data and data["choices"] and "message" not in data:
                    data["message"] = data["choices"][0].get("message") or {}

                # On success: Record token usage & recover gap
                if resolved_provider == "groq":
                    with _rate_lock:
                        u = data.get("usage") or {}
                        c_tok = u.get("completion_tokens", 50)
                        now_m = time.monotonic()
                        k_idx = groq_keys.index(active_key) if active_key in groq_keys else 0
                        pair = (k_idx, current_model)
                        _token_history.setdefault(pair, []).append((now_m, c_tok))

                        _adaptive_state["consecutive_success"] += 1
                        if _adaptive_state["consecutive_success"] >= 4:
                            _adaptive_state["min_gap"] = max(
                                _adaptive_state["min_gap_floor"],
                                _adaptive_state["min_gap"] - 0.1,
                            )
                            _adaptive_state["consecutive_success"] = 0
                resolved_model = current_model
                break
            else:
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and "choices" in data and data["choices"] and "message" not in data:
                    data["message"] = data["choices"][0].get("message") or {}

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        usage = data.get("usage") or {}
        log_llm_call(
            component=component,
            provider=resolved_provider,
            model=resolved_model,
            input_payload=logged_input,
            output_payload=data,
            latency_ms=elapsed_ms,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            status="ok",
            metadata=metadata,
            db_path=db_path,
        )
        return data

    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        log_llm_call(
            component=component,
            provider=resolved_provider,
            model=resolved_model or "unconfigured",
            input_payload=logged_input,
            output_payload=None,
            latency_ms=elapsed_ms,
            status="error",
            error=f"{type(exc).__name__}: {exc}",
            metadata=metadata,
            db_path=db_path,
        )
        raise


async def stream_chat(
    messages: list[dict[str, Any]],
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    component: str = "chat",
    metadata: Optional[dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> AsyncGenerator[str, None]:
    """Async streaming LLM wrapper for Ollama and OpenAI-compatible/OpenRouter endpoints.

    Yields token strings unchanged while recording total latency, tokens, and full
    input/output payloads in data/logs.db once the stream completes or errors.
    """
    active_cfg: dict[str, Any] = {}
    if not model or not provider:
        try:
            active_cfg = get_active_llm_config()
        except Exception:
            active_cfg = {}

    resolved_provider = (provider or active_cfg.get("provider") or "ollama").lower()
    resolved_model = model or active_cfg.get("model") or ""
    resolved_base_url = base_url or active_cfg.get("base_url") or _resolve_default_ollama_url()
    resolved_api_key = api_key if api_key is not None else active_cfg.get("api_key")

    logged_input = {
        "messages": _prepare_logged_messages(messages),
        "stream": True,
    }

    start = time.perf_counter()
    collected_tokens: list[str] = []
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    status_val = "ok"
    error_msg: Optional[str] = None

    try:
        if not resolved_model:
            raise ValueError("No active LLM model configured.")

        if resolved_provider == "ollama":
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream(
                    "POST",
                    f"{resolved_base_url.rstrip('/')}/api/chat",
                    json={
                        "model": resolved_model,
                        "messages": [
                            {"role": m["role"], "content": m["content"]}
                            for m in messages
                        ],
                        "stream": True,
                    },
                ) as resp:
                    if resp.status_code != 200:
                        err_bytes = await resp.aread()
                        err_text = err_bytes.decode("utf-8", errors="ignore")
                        raise RuntimeError(
                            f"Ollama HTTP {resp.status_code}: {err_text}"
                        )

                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        try:
                            payload = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        chunk = payload.get("message", {}).get("content", "")
                        if chunk:
                            collected_tokens.append(chunk)
                            yield chunk
                        if payload.get("done", False):
                            prompt_tokens = payload.get("prompt_eval_count")
                            completion_tokens = payload.get("eval_count")
                            break
        else:
            headers = {"Content-Type": "application/json"}
            if resolved_api_key:
                headers["Authorization"] = f"Bearer {resolved_api_key}"
            if resolved_provider == "openrouter":
                headers["HTTP-Referer"] = "https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline"
                headers["X-Title"] = "ZongoVita RAG Pipeline"

            endpoint = f"{resolved_base_url.rstrip('/')}/chat/completions"
            req_payload = {
                "model": resolved_model,
                "messages": [
                    {"role": m["role"], "content": m["content"]}
                    for m in messages
                ],
                "stream": True,
            }

            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream(
                    "POST", endpoint, headers=headers, json=req_payload
                ) as resp:
                    if resp.status_code != 200:
                        err_bytes = await resp.aread()
                        err_text = err_bytes.decode("utf-8", errors="ignore")
                        raise RuntimeError(
                            f"Remote LLM HTTP {resp.status_code}: {err_text}"
                        )

                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data: "):
                            continue
                        data_str = line[len("data: "):].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            data = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        usage = data.get("usage")
                        if usage:
                            prompt_tokens = usage.get("prompt_tokens", prompt_tokens)
                            completion_tokens = usage.get("completion_tokens", completion_tokens)
                        choices = data.get("choices", [])
                        if choices:
                            delta = choices[0].get("delta", {})
                            chunk = delta.get("content", "")
                            if chunk:
                                collected_tokens.append(chunk)
                                yield chunk

    except Exception as exc:
        status_val = "error"
        error_msg = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        full_output = "".join(collected_tokens)
        log_llm_call(
            component=component,
            provider=resolved_provider,
            model=resolved_model or "unconfigured",
            input_payload=logged_input,
            output_payload={"content": full_output} if full_output else None,
            latency_ms=elapsed_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            status=status_val,
            error=error_msg,
            metadata=metadata,
            db_path=db_path,
        )
