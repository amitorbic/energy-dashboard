import io
import os
from typing import Optional

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

# kept open between turns: a new connection costs the speaker a noticeable wait
_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"),
                      http_client=DefaultAsyncHttpxClient(limits=httpx.Limits(keepalive_expiry=120)))


async def warm_up() -> None:
    """Open the connection before the first words arrive."""
    await _client.models.retrieve("gpt-4o-transcribe")


async def transcribe(audio_bytes: bytes, filename: str, model: str = "gpt-4o-transcribe",
                     language: Optional[str] = "en", prompt: Optional[str] = None) -> str:
    """Speech-to-text. Returns "" (not an exception) when no speech is detected.
    language=None lets the model find out which language is spoken.

    Swap target: replace this function's body with a Deepgram call, keeping
    the same (audio_bytes, filename) -> str signature.
    """
    audio_file = io.BytesIO(audio_bytes)
    audio_file.name = filename or "audio.webm"

    result = await _client.audio.transcriptions.create(
        model=model,
        file=audio_file,
        **({"language": language} if language else {}),
        **({"prompt": prompt} if prompt else {}),
    )
    return (result.text or "").strip()
