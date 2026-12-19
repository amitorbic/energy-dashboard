import os
from typing import AsyncIterator

from openai import AsyncOpenAI

_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))


async def synthesize(text: str) -> bytes:
    """Text-to-speech. Returns MP3 audio bytes.

    Swap target: replace this function's body with a Cartesia call, keeping
    the same (text: str) -> bytes signature.
    """
    response = await _client.audio.speech.create(
        model="gpt-4o-mini-tts",
        voice="shimmer",
        input=text,
        response_format="mp3",
    )
    return response.content


async def stream(text: str) -> AsyncIterator[bytes]:
    """The same voice while it is being made: raw 16-bit mono samples at 24 kHz."""
    async with _client.audio.speech.with_streaming_response.create(
        model="gpt-4o-mini-tts", voice="shimmer", input=text, response_format="pcm",
    ) as r:
        async for chunk in r.iter_bytes():
            yield chunk
