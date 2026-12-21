"""Which AI reads customer emails and the company's rules: a local model or OpenAI.

Each company picks one on the Rulebook page (collections_agent_settings). Both
are reached the same way: the local model runs in Ollama, which answers in
OpenAI's own format, so switching is one setting and no code changes.

The local model's address comes from the server's environment only, never
from the page. Live phone calls stay on OpenAI: a local model on this kind of
hardware answers too slowly for someone waiting on the line.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Optional

import httpx
from openai import AsyncOpenAI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

LOCAL, OPENAI = "LOCAL", "OPENAI"
PROVIDERS = (LOCAL, OPENAI)
LOCAL_URL = (os.getenv("LOCAL_AI_URL") or "http://localhost:11434/v1").rstrip("/")
DEFAULT_LOCAL_MODEL = os.getenv("LOCAL_AI_MODEL", "").strip() or "qwen2.5:7b"
DEFAULT_OPENAI_MODEL = "gpt-4.1"
_MODEL_NAME = re.compile(r"^[A-Za-z0-9._:\-/]{1,80}$")

_clients: dict[str, AsyncOpenAI] = {}


def _client(provider: str) -> AsyncOpenAI:
    if provider not in _clients:
        if provider == LOCAL:
            # a small machine can take a minute or more on a long email
            _clients[provider] = AsyncOpenAI(base_url=LOCAL_URL, api_key="local", timeout=300, max_retries=0)
        else:
            _clients[provider] = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=60)
    return _clients[provider]


async def current(db: AsyncSession) -> dict:
    """This company's choice. Without one: the server's COLLECTIONS_AI_PROVIDER, else OpenAI."""
    rows = dict((await db.execute(text(
        "SELECT setting_key, setting_value FROM collections_agent_settings "
        "WHERE setting_key IN ('ai_provider', 'ai_local_model')"))).all())
    provider = (rows.get("ai_provider") or os.getenv("COLLECTIONS_AI_PROVIDER", "") or OPENAI).strip().upper()
    if provider not in PROVIDERS:
        provider = OPENAI
    local_model = rows.get("ai_local_model") or DEFAULT_LOCAL_MODEL
    openai_model = os.getenv("COLLECTIONS_REPLY_MODEL", "").strip() or DEFAULT_OPENAI_MODEL
    return {"provider": provider, "local_model": local_model, "openai_model": openai_model,
            "model": local_model if provider == LOCAL else openai_model}


async def save(db: AsyncSession, provider: str, local_model: Optional[str], who: str) -> dict:
    provider = (provider or "").strip().upper()
    if provider not in PROVIDERS:
        raise ValueError("Pick LOCAL or OPENAI")
    pairs = [("ai_provider", provider)]
    if local_model:
        if not _MODEL_NAME.match(local_model):
            raise ValueError("That is not a model name")
        pairs.append(("ai_local_model", local_model))
    for k, v in pairs:
        await db.execute(text("""
            INSERT INTO collections_agent_settings (setting_key, setting_value, updated_by)
            VALUES (:k, :v, :w) ON DUPLICATE KEY UPDATE setting_value = :v, updated_by = :w
        """), {"k": k, "v": v, "w": who[:120]})
    await db.commit()
    return await current(db)


# what the page sees: no model or company names. SERVER = the AI on the company's own server, CLOUD = the outside one
SHOWN = {LOCAL: "SERVER", OPENAI: "CLOUD"}


def shown(cur: dict, local: dict) -> dict:
    """The setting with models numbered instead of named."""
    models = local.get("models", [])
    return {"provider": SHOWN[cur["provider"]],
            "local_model": f"Model {models.index(cur['local_model']) + 1}" if cur["local_model"] in models else "",
            "local": {"running": local.get("running", False), "models": [f"Model {i + 1}" for i in range(len(models))]}}


def unshown(provider: str, label: Optional[str], installed: list[str]) -> tuple[str, Optional[str]]:
    """The page's choice back to the real provider and model name."""
    real = {v: k for k, v in SHOWN.items()}.get((provider or "").strip().upper())
    if not real:
        raise ValueError("Pick the AI on your own server or the cloud AI")
    if not label:
        return real, None
    m = re.fullmatch(r"Model (\d+)", label.strip())
    if not m or not 1 <= int(m.group(1)) <= len(installed):
        raise ValueError("That model is not installed")
    return real, installed[int(m.group(1)) - 1]


async def local_models() -> dict:
    """Models installed in the local Ollama, or why it cannot be reached."""
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(LOCAL_URL.removesuffix("/v1") + "/api/tags")
            r.raise_for_status()
            return {"running": True, "models": sorted(m["name"] for m in r.json().get("models", []))}
    except Exception as e:                                       # not installed, not started
        logger.info("Local AI not reachable: %s", e)
        return {"running": False, "models": []}


async def chat_json(ai: dict, system: str, user: str, schema: dict, max_tokens: int = 600) -> dict:
    """One question to the chosen AI; the answer is the filled-in form (a dict)."""
    r = await _client(ai["provider"]).chat.completions.create(
        model=ai["model"], temperature=0, max_completion_tokens=max_tokens,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={"type": "json_schema", "json_schema": schema},
    )
    out = json.loads(r.choices[0].message.content or "")
    if not isinstance(out, dict):
        raise ValueError("not a form")
    return out


async def release(ai: dict) -> None:
    """Take the local model out of memory now instead of after Ollama's 5 minutes: on a laptop
    without a graphics card it holds ~5 GB and the processor while it sits there."""
    if ai.get("provider") != LOCAL:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            await c.post(LOCAL_URL.removesuffix("/v1") + "/api/generate", json={"model": ai["model"], "keep_alive": 0})
    except Exception as e:
        logger.info("Could not unload the local model: %s", e)
