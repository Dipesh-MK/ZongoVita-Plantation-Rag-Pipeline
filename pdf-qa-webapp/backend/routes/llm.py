"""LLM connection and discovery endpoints.

This module handles:
1. Discovering local running Ollama models (http://localhost:11434/api/tags)
2. Validating connections for local Ollama, OpenRouter, or OpenAI-compatible endpoints
3. Persisting active LLM choices in SQLite via chat_store
4. Providing active LLM configuration for the chat service

Imports from ../pdf-qa-pipeline/:
- None directly in this route (all pipeline LLM usage is centralized here and in chat.py;
  this route sets up the active provider used by chat.py).
"""

import logging
import os
from typing import Any, Optional
import httpx
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from chat_store import chat_store

logger = logging.getLogger(__name__)

router = APIRouter()


def get_ollama_default_url() -> str:
    raw = os.environ.get("OLLAMA_BASE_URL") or os.environ.get("OLLAMA_HOST") or "http://localhost:11434"
    raw = raw.strip().rstrip("/")
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    return raw


OLLAMA_DEFAULT_BASE_URL = get_ollama_default_url()
OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class ConnectRequest(BaseModel):
    """Payload to configure and validate an active LLM backend."""
    provider: str = Field(
        ...,
        description="LLM provider: 'ollama', 'openrouter', or 'openai-compatible'",
        examples=["ollama", "openrouter", "openai-compatible"],
    )
    model: str = Field(
        ...,
        description="Target model name, e.g., 'qwen2.5:7b', 'llama3.2', or 'meta-llama/llama-3.3-70b-instruct'",
    )
    api_key: Optional[str] = Field(
        default=None,
        description="API key for remote providers (OpenRouter / OpenAI-compatible). Optional for Ollama.",
    )
    base_url: Optional[str] = Field(
        default=None,
        description="Base URL for the provider endpoint. Defaults to localhost:11434 for Ollama or OpenRouter default.",
    )


def mask_key(key: Optional[str]) -> Optional[str]:
    """Masks an API key for safe display in UI (e.g. sk-***1234)."""
    if not key:
        return None
    if len(key) <= 8:
        return "***"
    return f"{key[:3]}...{key[-4:]}"


async def get_current_active_llm() -> Optional[dict[str, Any]]:
    """Single source of truth for the active LLM backend.

    1. Returns persisted config from SQLite (set via POST /llm/connect).
    2. If no config is persisted, queries local Ollama tags endpoint. If reachable
       and has models, adopts and persists the first installed model so that chat
       and settings never rely on a hardcoded string.
    3. Returns None if no connection has been configured and Ollama is unreachable.
    """
    config = chat_store.get_llm_config()
    if config:
        return config

    # Dynamically probe local Ollama at request time
    ollama_url = get_ollama_default_url()
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(f"{ollama_url}/api/tags")
            if resp.status_code == 200:
                models = [m.get("name") for m in resp.json().get("models", []) if m.get("name")]
                if models:
                    return chat_store.save_llm_config(
                        provider="ollama",
                        model=models[0],
                        base_url=ollama_url,
                    )
    except Exception as e:
        logger.debug("Failed auto-probing Ollama for active LLM: %s", e)

    return None


@router.get("/available")
async def list_available_llms() -> dict[str, Any]:
    """Lists reachable LLM backends and installed models.

    Checks:
    - Queries local running Ollama instance at http://localhost:11434/api/tags.
      If running, lists all installed local models.
    - Lists supported cloud providers (OpenRouter, OpenAI-compatible).
    - Returns the currently active connection loaded from SQLite.

    Returns:
        JSON response with ollama status, installed models, and active configuration.
    """
    ollama_online = False
    ollama_models = []
    ollama_url = get_ollama_default_url()

    # 1. Probe local Ollama instance
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            resp = await client.get(f"{ollama_url}/api/tags")
            if resp.status_code == 200:
                ollama_online = True
                data = resp.json()
                ollama_models = [m.get("name") for m in data.get("models", []) if m.get("name")]
    except Exception as e:
        logger.debug("Local Ollama not reachable: %s", e)
        ollama_online = False

    # 2. Get active config from single source of truth
    active_config = await get_current_active_llm()
    masked_active = None
    if active_config:
        masked_active = {
            "provider": active_config["provider"],
            "model": active_config["model"],
            "api_key_masked": mask_key(active_config.get("api_key")),
            "base_url": active_config.get("base_url"),
            "updated_at": active_config.get("updated_at"),
        }

    return {
        "ollama": {
            "online": ollama_online,
            "base_url": ollama_url,
            "models": ollama_models,
        },
        "supported_providers": [
            {
                "id": "ollama",
                "name": "Local Ollama",
                "default_base_url": ollama_url,
                "requires_api_key": False,
            },
            {
                "id": "openrouter",
                "name": "OpenRouter",
                "default_base_url": OPENROUTER_DEFAULT_BASE_URL,
                "requires_api_key": True,
            },
            {
                "id": "openai-compatible",
                "name": "Custom OpenAI-Compatible",
                "default_base_url": "",
                "requires_api_key": False,
            },
        ],
        "active": masked_active,
    }


@router.post("/connect")
async def connect_llm(req: ConnectRequest) -> dict[str, Any]:
    """Validates an LLM connection with a test call and persists the choice in SQLite.

    Accepts:
    - provider: 'ollama', 'openrouter', or 'openai-compatible'
    - model: model identifier string
    - api_key: optional API key (required for OpenRouter)
    - base_url: optional custom endpoint URL

    Behavior:
    1. Validates connectivity via a lightweight ping or completion test.
    2. If successful, persists the active choice into SQLite (`llm_config` table).
    3. Returns success status and active settings.
    """
    provider = req.provider.strip().lower()
    model = req.model.strip()
    api_key = req.api_key.strip() if req.api_key else None
    base_url = req.base_url.strip().rstrip("/") if req.base_url else None

    # Determine default base URLs if not provided
    if provider == "ollama":
        base_url = base_url or get_ollama_default_url()
    elif provider == "openrouter":
        base_url = base_url or OPENROUTER_DEFAULT_BASE_URL
        if not api_key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="API key is required for OpenRouter provider.",
            )
    elif provider == "openai-compatible":
        if not base_url:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="base_url is required for custom OpenAI-compatible provider.",
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported provider: '{req.provider}'. Must be 'ollama', 'openrouter', or 'openai-compatible'.",
        )

    # Validate provider with a lightweight test call
    async with httpx.AsyncClient(timeout=8.0) as client:
        try:
            if provider == "ollama":
                # Test Ollama model availability
                test_resp = await client.post(
                    f"{base_url}/api/show",
                    json={"name": model},
                )
                if test_resp.status_code != 200:
                    # Fallback to test chat call if /api/show returns error
                    chat_resp = await client.post(
                        f"{base_url}/api/chat",
                        json={
                            "model": model,
                            "messages": [{"role": "user", "content": "ping"}],
                            "stream": False,
                        },
                    )
                    if chat_resp.status_code != 200:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Ollama model test failed: {chat_resp.text}",
                        )
            else:
                # OpenRouter / OpenAI-compatible endpoint test
                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                if provider == "openrouter":
                    headers["HTTP-Referer"] = "https://github.com/zongovita/pdf-qa-webapp"
                    headers["X-Title"] = "PDF QA Webapp"

                test_resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": "ping"}],
                        "max_tokens": 2,
                    },
                )
                if test_resp.status_code not in (200, 201):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Remote LLM test call failed ({test_resp.status_code}): {test_resp.text}",
                    )
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to connect to {provider} at {base_url}: {str(e)}",
            )

    # Connection succeeded -> persist in SQLite
    saved = chat_store.save_llm_config(
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
    )

    from observability import log_step
    log_step(
        component="webapp.llm",
        step_name="connect_llm",
        input_payload={"provider": provider, "model": model, "base_url": base_url, "api_key": api_key},
        output_payload={"status": "connected", "provider": saved["provider"], "model": saved["model"]},
    )

    return {
        "status": "connected",
        "message": f"Successfully connected to {provider} ({model})",
        "active": {
            "provider": saved["provider"],
            "model": saved["model"],
            "base_url": saved["base_url"],
            "api_key_masked": mask_key(saved["api_key"]),
            "updated_at": saved["updated_at"],
        },
    }


@router.get("/active")
async def get_active_llm() -> dict[str, Any]:
    """Returns the currently active configured LLM from single source of truth."""
    active = await get_current_active_llm()
    if not active:
        return {
            "configured": False,
            "message": "No active LLM connection configured yet. Please configure one in Settings.",
            "active": None,
        }

    return {
        "configured": True,
        "active": {
            "provider": active["provider"],
            "model": active["model"],
            "base_url": active.get("base_url"),
            "api_key_masked": mask_key(active.get("api_key")),
            "updated_at": active.get("updated_at"),
        },
    }
