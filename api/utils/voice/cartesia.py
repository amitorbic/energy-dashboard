"""Cartesia text-to-speech (https://docs.cartesia.ai/api-reference/tts/bytes).

Needs CARTESIA_API_KEY in api/.env. CARTESIA_VOICE_ID (Siya), CARTESIA_VOICE_ID_ES (Spanish) and CARTESIA_MODEL are optional.
"""
import logging
import os
from typing import AsyncIterator

import httpx

logger = logging.getLogger(__name__)

URL = "https://api.cartesia.ai/tts/bytes"
VERSION = "2026-08-14"
DEFAULT_VOICES = {"en": "4459a9a5-69d6-4680-b970-e13dc51845b6",     # Siya
                  "es": "b4b8e2af-6139-466e-a93a-30c20d2e1fc5"}     # Fernanda, Mexican customer support
# the agents a test call can be made with: an English voice and the name the agent says
AGENTS = {"siya": {"name": "Siya", "voice": DEFAULT_VOICES["en"], "accent": "Indian English"},
          "iris": {"name": "Iris", "voice": "c894559e-d529-4d70-a6fb-3330ecf7ef6b", "accent": "American"}}
DEFAULT_AGENT = "siya"
DEFAULT_MODEL = "sonic-3.6"
SAMPLE_RATE = 24000

# kept open between replies: a new connection costs the caller a noticeable wait
_client = httpx.AsyncClient(timeout=20, limits=httpx.Limits(keepalive_expiry=120))


def is_configured() -> bool:
    return bool(os.getenv("CARTESIA_API_KEY", "").strip())


def voice_id(language: str = "en", agent: str = DEFAULT_AGENT) -> str:
    """Spanish has one voice. In English each agent has its own; CARTESIA_VOICE_ID replaces Siya's."""
    if language == "en" and agent in AGENTS and agent != DEFAULT_AGENT:
        return AGENTS[agent]["voice"]
    name = "CARTESIA_VOICE_ID" + ("" if language == "en" else f"_{language.upper()}")
    return os.getenv(name, "").strip() or DEFAULT_VOICES[language]


def model() -> str:
    return os.getenv("CARTESIA_MODEL", "").strip() or DEFAULT_MODEL


async def stream(text: str, language: str = "en", agent: str = DEFAULT_AGENT) -> AsyncIterator[bytes]:
    """The voice while it is being made: raw 16-bit mono samples at SAMPLE_RATE. Raises on any provider error."""
    async with _client.stream(
        "POST", URL,
        headers={"Authorization": f"Bearer {os.environ['CARTESIA_API_KEY'].strip()}", "Cartesia-Version": VERSION},
        json={
            "model_id": model(),
            "transcript": text,
            "voice": voice_id(language, agent),
            "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": SAMPLE_RATE},
            "language": language,
        },
    ) as r:
        if r.status_code != 200:
            # the body explains the problem and never contains the key
            logger.error("Voice service answered %s: %s", r.status_code, (await r.aread()).decode("utf-8", "replace")[:200])
            raise RuntimeError(f"The voice service answered {r.status_code}. Try again or pick the practice voice.")
        async for chunk in r.aiter_bytes():
            yield chunk
